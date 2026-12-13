"""One OpenRouter client for govonboard (PLAN.md sections 7 and 8).

    ask(step="classifier", model=..., system=..., user=..., schema=..., settings=..., budgets=[site, run])

Every call:
- answers in a JSON schema (structured outputs; only providers that honour every parameter are used), and the answer
  is checked against the schema here too; a malformed answer is asked again (at most `retries` more times)
- sends the fixed prompt first so it is cached: Anthropic models get a cache mark; OpenAI, DeepSeek, Qwen and Gemini
  models cache a repeated prefix by themselves
- uses the step's reasoning effort and output cap from settings.json; Anthropic models get no thinking at low effort
- is refused before it is sent when its worst case would pass a money limit (Budget: one per site, one per run)
- writes one line to <GOVONBOARD_DIR>/calls.csv: site, step, model, tokens (cached, reasoning), the cost OpenRouter
  reports, seconds, ok or the error

The key is OPENROUTER_API_KEY from the environment, else from company-finder/.env. It is never printed or written.
Prices for the money check come from OpenRouter's public model list, cached for a week in <GOVONBOARD_DIR>/cache.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

import requests

from . import core

API = "https://openrouter.ai/api/v1/chat/completions"
MODELS_API = "https://openrouter.ai/api/v1/models"
CALL_FIELDS = ["at", "run", "site", "step", "model", "provider", "prompt_tokens", "cached_tokens", "completion_tokens",
               "reasoning_tokens", "cost", "seconds", "ok", "error"]
TRANSPORT = None          # tests put a stand-in here: function(payload) -> an OpenRouter-shaped answer
BACKOFF = 3.0             # seconds before a retry, times the attempt number
_models: dict | None = None
_models_lock = threading.Lock()


class LLMError(RuntimeError):
    def __init__(self, msg: str, retry: bool = False):
        super().__init__(msg)
        self.retry = retry


class BudgetReached(LLMError):
    pass


class Budget:
    """A money limit in dollars, shared by every call that names it (one per site, one per run)."""

    def __init__(self, limit: float, name: str):
        self.limit, self.name, self.spent = float(limit), name, 0.0
        self.held = 0.0                          # worst cases of calls under way (reserve -> settle or release)
        self._lock = threading.Lock()

    def _refuse(self, worst: float) -> None:
        if self.spent + self.held + worst > self.limit:
            raise BudgetReached(f"{self.name}: money limit reached (${self.spent:.4f} of ${self.limit:.2f} spent"
                                + (f", ${self.held:.4f} held by calls under way" if self.held else "")
                                + f"; the next call could cost ${worst:.4f})")

    def check(self, worst: float) -> None:
        with self._lock:
            self._refuse(worst)

    def reserve(self, worst: float) -> None:
        """Hold the worst case of a call before it is sent, so calls made at the same time cannot all pass the limit."""
        with self._lock:
            self._refuse(worst)
            self.held += worst

    def settle(self, worst: float, cost: float) -> None:
        with self._lock:
            self.held = max(0.0, self.held - worst)
            self.spent += cost

    def release(self, worst: float) -> None:
        self.settle(worst, 0.0)

    def add(self, cost: float) -> None:
        with self._lock:
            self.spent += cost


def api_key() -> str:
    k = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not k and core.ENV_FILE.exists():
        for line in core.ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*(?:export\s+)?OPENROUTER_API_KEY\s*=\s*(.*)$", line)
            if m:
                k = m.group(1).strip().strip("'\"")
    if not k:
        raise LLMError("OPENROUTER_API_KEY is not set (environment or company-finder/.env)")
    return k


def set_models(models: list[dict]) -> None:
    """Use this model list instead of OpenRouter's (tests)."""
    global _models
    with _models_lock:
        _models = {m["id"]: m for m in models}


def model_info(model: str) -> dict:
    """Prices ($ per token) and the parameters OpenRouter supports for the model."""
    global _models
    with _models_lock:
        if _models is None:
            f = core.ROOT / "cache" / "openrouter_models.json"
            d = core.read_json(f) if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400 else None
            if not d:
                try:
                    r = requests.get(MODELS_API, timeout=30)
                    r.raise_for_status()
                    d = r.json()
                except (requests.RequestException, ValueError) as e:
                    raise LLMError(f"OpenRouter's model list not reached ({type(e).__name__})", retry=True) from None
                if not isinstance(d, dict):
                    raise LLMError("OpenRouter's model list is not a JSON object", retry=True)
                core.write_json(f, d)
            _models = {m["id"]: m for m in d.get("data", [])}
        m = _models.get(model)
    if m is None:
        raise LLMError(f"OpenRouter has no model {model!r}")
    p = m.get("pricing") or {}

    def num(v) -> float | None:
        """A price in $ per token; None when missing, not a number or negative (OpenRouter gives -1 for routers)."""
        try:
            x = float(v)
        except (TypeError, ValueError):
            return None
        return x if x >= 0 else None
    cached = num(p.get("input_cache_read"))
    return {"in": num(p.get("prompt")), "out": num(p.get("completion")),
            "cached": cached if cached is not None else num(p.get("prompt")),
            "params": set(m.get("supported_parameters") or [])}


def reasoning_for(model: str, effort: str, params: set) -> dict | None:
    """OpenRouter's reasoning setting for a step's effort. Always sent to models that reason: Claude 5.5 models think
    by default on several providers (2026-12-11: all of a 400-token cap went to thinking, no answer), so a step that
    wants no thinking says effort "none"."""
    if "reasoning" not in params or not effort or effort == "default":
        return None
    if effort == "none":
        return {"effort": "none"}
    return {"effort": effort, "exclude": True}


def ask(*, step: str, model: str, system: str, user: str, schema: dict, settings: dict, budgets=(), site: str = "",
        run: str = "", retries: int = 2) -> dict:
    """One answer, checked against schema["schema"]. Returns {"data", "cost" (every try), "model", "provider", "usage",
    "seconds"}. Raises BudgetReached before a call that could pass a money limit, LLMError when no good answer came."""
    info = model_info(model)
    budgets = [b for b in budgets or () if b is not None]
    if info["in"] is None or info["out"] is None:     # an unknown price would pass every limit below as $0
        raise LLMError(f"{model}: OpenRouter gives no usable price for it (a router or a missing price), so the "
                       f"low-cost and money limits cannot be checked")
    cap_price = settings.get("max_model_price") or {}
    if cap_price and (info["in"] * 1e6 > cap_price["input"] or info["out"] * 1e6 > cap_price["output"]):
        raise LLMError(f"{model} costs ${info['in'] * 1e6:.2f}/${info['out'] * 1e6:.2f} per million tokens, above the "
                       f"low-cost limit ${cap_price['input']}/${cap_price['output']} (settings max_model_price)")
    if not info["params"] & {"structured_outputs", "response_format"}:
        raise LLMError(f"{model} cannot answer in a JSON schema on OpenRouter")
    effort = settings.get("effort", {}).get(step, "low")
    cap = int(settings.get("max_output_tokens", {}).get(step, 800))
    reasoning = reasoning_for(model, effort, info["params"])
    if reasoning and effort != "none":
        cap += int(settings.get("reasoning_allowance", {}).get(effort, 2000))
    sys_part = {"type": "text", "text": system}
    if model.startswith("anthropic/"):
        sys_part["cache_control"] = {"type": "ephemeral"}
    payload = {"model": model,
               "messages": [{"role": "system", "content": [sys_part]}, {"role": "user", "content": user}],
               "response_format": {"type": "json_schema",
                                   "json_schema": {"name": schema["name"], "strict": True, "schema": schema["schema"]}},
               "max_tokens": cap, "provider": {"require_parameters": True}, "usage": {"include": True}}
    if reasoning:
        payload["reasoning"] = reasoning
    elif "temperature" in info["params"]:
        payload["temperature"] = 0
    worst = (len(system) + len(user)) / 3.0 * info["in"] + cap * info["out"]
    t0, spent, last = time.monotonic(), 0.0, ""
    for attempt in range(retries + 1):
        held = []
        try:
            for b in budgets:
                b.reserve(worst)
                held.append(b)
        except BudgetReached:
            for b in held:
                b.release(worst)
            raise
        row = {"at": core.now(), "run": run, "site": site, "step": step, "model": model, "ok": 0}
        try:
            resp = (TRANSPORT or _post)(payload)
        except BaseException as e:
            for b in held:
                b.release(worst)
            if not isinstance(e, LLMError):
                raise
            last = str(e)
            _log({**row, "error": last[:200], "seconds": round(time.monotonic() - t0, 1)})
            if e.retry and attempt < retries:
                time.sleep(BACKOFF * (attempt + 1))
                continue
            raise
        try:
            cost, usage = _cost(resp, info)
        except (TypeError, ValueError):
            for b in held:
                b.release(worst)
            raise
        spent += cost
        for b in held:
            b.settle(worst, cost)
        row.update(usage, cost=round(cost, 7), provider=resp.get("provider", ""), seconds=round(time.monotonic() - t0, 1))
        try:
            data = _content(resp)
            bad = validate(data, schema["schema"])
            if bad:
                raise ValueError("; ".join(bad[:3]))
        except ValueError as e:
            last = f"bad answer: {e}"
            _log({**row, "error": last[:200]})
            continue
        _log({**row, "ok": 1, "error": ""})
        return {"data": data, "cost": spent, "model": model, "provider": resp.get("provider", ""), "usage": usage,
                "seconds": row["seconds"]}
    raise LLMError(f"{model}: no valid answer after {retries + 1} tries ({last})")


def _post(payload: dict) -> dict:
    try:
        r = requests.post(API, json=payload, timeout=(15, 240), headers={"Authorization": f"Bearer {api_key()}"})
    except requests.RequestException as e:
        raise LLMError(f"OpenRouter not reached ({type(e).__name__})", retry=True) from None
    if r.status_code != 200:
        raise LLMError(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}",
                       retry=r.status_code in (408, 409, 429, 500, 502, 503, 504)) from None
    try:
        d = r.json()
    except ValueError:
        raise LLMError("OpenRouter answered without JSON", retry=True) from None
    if d.get("error"):
        raise LLMError(f"OpenRouter error: {json.dumps(d['error'])[:300]}", retry=True)
    return d


def _cost(resp: dict, info: dict) -> tuple[float, dict]:
    u = resp.get("usage") or {}
    pt, ct = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    rt = int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
    cost = u.get("cost")
    if cost is None:
        cost = (pt - cached) * info["in"] + cached * info["cached"] + ct * info["out"]
    return float(cost), {"prompt_tokens": pt, "cached_tokens": cached, "completion_tokens": ct, "reasoning_tokens": rt}


def _content(resp: dict) -> dict:
    try:
        choice = resp["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("no message in the answer") from None
    c = msg.get("content")
    if isinstance(c, list):
        c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
    if isinstance(c, dict):
        return c
    if not c:
        raise ValueError(f"empty answer (finish: {choice.get('finish_reason')})")
    d = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", c.strip()))
    if not isinstance(d, dict):
        raise ValueError("the answer is not a JSON object")
    return d


def validate(x, s: dict, path: str = "$") -> list[str]:
    """The part of JSON Schema our schemas use: type, enum, properties, required, additionalProperties, items."""
    if "enum" in s and x not in s["enum"]:
        return [f"{path}: {str(x)[:40]!r} is not one of the allowed values"]
    t = s.get("type")
    types = t if isinstance(t, list) else [t]
    checks = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
              "string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
              "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool), "null": lambda v: v is None}
    if t and not any(checks.get(tt, lambda v: True)(x) for tt in types):
        return [f"{path}: not {t}"]
    errs = []
    if isinstance(x, dict) and "object" in types:
        props = s.get("properties", {})
        errs += [f"{path}.{k}: missing" for k in s.get("required", []) if k not in x]
        if s.get("additionalProperties") is False:
            errs += [f"{path}.{k}: not allowed" for k in x if k not in props]
        for k, ps in props.items():
            if k in x:
                errs += validate(x[k], ps, f"{path}.{k}")
    if isinstance(x, list) and "items" in s:
        for i, v in enumerate(x):
            errs += validate(v, s["items"], f"{path}[{i}]")
    return errs


def _log(row: dict) -> None:
    core.append_csv(core.ROOT / "calls.csv", row, CALL_FIELDS)

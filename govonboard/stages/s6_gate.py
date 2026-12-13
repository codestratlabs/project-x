"""Step 6, the gate: code decides whether a tested and judged spec goes live (PLAN.md section 6). No model.

    decide(site, try_no, spec_obj, tests, verdict, settings, max_tries=3, family="")
                        -> {"decision": "live" | "retry" | "park", "reason": str}
                        live: tests passed (step 4) and the judge (step 5) said records_real = yes,
                        name_field_correct = yes and terms != forbid ("unclear" only when settings
                        judge.terms_unclear is "allow_if_robots" and robots.txt allowed the spec's paths, test T6).
                        Not live either when the judge was unsure (its result says "unsure", or its confidence is
                        below thresholds.judge_escalate_below and no second judge was asked).
                        retry: tries left and the failure can be fixed by another spec. park: the rest.
                        On live: 6_live/<site>.json, 6_live/live.json rebuilt, and the spec saved as a recipe when a
                        family is given. A form spec without "form" or "submit" gets the ones the tests used
                        (tests["form_used"]), so govportal runs the same form. Every decision is a line in
                        6_live/gate.csv.
    rebuild_live()      6_live/live.json from the 6_live/<site>.json files (also used by step 7)
    live_sites()        {site: live record}

A blocked answer (robots, refusal, CAPTCHA, login, needs key; in the tests or on the terms page the judge read) or terms
that forbid scripts is never retried: another spec would not change it.
"""
from __future__ import annotations

from .. import core

SOURCE = "auto-added (govonboard)"
GATE_FIELDS = ["site", "try", "decision", "reason", "at"]
NEEDED = ("T1", "T2", "T4", "T5", "T6", "T7")       # must be ok; T3 must only not be False
INDEX = "live.json"


def _unwrap(verdict):
    """The judge's full result or only its verdict: both are accepted."""
    if isinstance(verdict, dict) and "records_real" not in verdict and isinstance(verdict.get("verdict"), dict):
        return verdict["verdict"], verdict
    if isinstance(verdict, dict) and verdict.get("records_real"):
        return verdict, {}
    return None, verdict if isinstance(verdict, dict) else {}


def _failed_tests(tests: dict) -> list[str]:
    t = tests.get("tests") or {}
    out = [f"{n} {(t.get(n) or {}).get('why') or 'not run'}".strip() for n in NEEDED if (t.get(n) or {}).get("ok") is not True]
    if (t.get("T3") or {}).get("ok") is False:
        out.append(f"T3 {t['T3'].get('why') or ''}".strip())
    return out


def _judge(tests, verdict, settings) -> tuple[bool, str, bool]:
    """(live, reason, fixable)"""
    if not tests:
        return False, "no test result", True
    if tests.get("blocked"):
        return False, "blocked: " + str(tests["blocked"]), False
    failed = _failed_tests(tests)
    if not tests.get("passed") or failed:
        return False, "tests failed: " + "; ".join(failed or ["passed is not true"])[:600], True
    v, full = _unwrap(verdict)
    if not v and full.get("blocked"):
        return False, "blocked: " + str(full["blocked"]), False
    if not v:
        why = (full.get("verdict") or {}).get("reason") if isinstance(full.get("verdict"), dict) else full.get("reason")
        return False, "no judge verdict" + (f" ({why})" if why else ""), True
    why = str(v.get("reason") or "")[:300]
    terms = v.get("terms")
    if terms == "forbid":
        return False, "terms forbid automated access" + (f": {why}" if why else ""), False
    bad = [k for k in ("records_real", "name_field_correct") if v.get(k) != "yes"]
    if bad:
        return False, "judge: " + ", ".join(f"{k} = {v.get(k)}" for k in bad) + (f" ({why})" if why else ""), True
    try:
        conf = float(v.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.0
    low = conf < float((settings.get("thresholds") or {}).get("judge_escalate_below", 0.8))
    if full.get("unsure") or (low and not full.get("escalated")):
        return False, f"judge unsure (confidence {conf:.2f}, no second judge answered)" + (f" ({why})" if why else ""), True
    if terms == "unclear":
        rule = (settings.get("judge") or {}).get("terms_unclear", "allow_if_robots")
        if rule != "allow_if_robots":
            return False, f"terms unclear and settings judge.terms_unclear is {rule!r}", False
        if ((tests.get("tests") or {}).get("T6") or {}).get("ok") is not True:
            return False, "terms unclear and robots.txt did not allow the spec's paths", False
        return True, "tests passed; judge yes; terms unclear, robots.txt allows the paths", False
    if terms != "allow":
        return False, f"judge: terms = {terms!r}", True
    return True, "tests passed; judge yes; terms allow", False


def decide(site: str, try_no: int, spec_obj: dict, tests: dict | None, verdict: dict | None, settings: dict,
           max_tries: int = 3, family: str = "") -> dict:
    live, reason, fixable = _judge(tests, verdict, settings)
    if live:
        out = {"decision": "live", "reason": reason}
        rec = _write_live(site, try_no, spec_obj, tests, verdict)
        out["spec_version"] = rec["spec_version"]
        if family:
            out["recipe"] = _save_recipe(spec_obj, family)
    elif fixable and try_no < max_tries:
        out = {"decision": "retry", "reason": reason}
    else:
        out = {"decision": "park", "reason": reason if not fixable else f"{reason} (after {try_no} tries)"}
    core.append_csv(core.folder("6_live") / "gate.csv",
                    {"site": site, "try": try_no, "decision": out["decision"], "reason": out["reason"], "at": core.now()},
                    GATE_FIELDS)
    return out


def _save_recipe(spec_obj: dict, family: str) -> str:
    try:
        from . import s3_recipes
        s3_recipes.save(spec_obj, family)
        return f"saved as {family}"
    except Exception as e:                      # a recipe that cannot be saved does not stop a site going live
        return f"not saved: {type(e).__name__}: {str(e)[:160]}"


def _tests_summary(tests: dict) -> dict:
    return {"passed": bool(tests.get("passed")),
            "tests": {n: {"ok": (t or {}).get("ok"), "why": str((t or {}).get("why") or "")[:300]}
                      for n, t in sorted((tests.get("tests") or {}).items())},
            "terms": list(tests.get("terms") or []), "requests": tests.get("requests", 0),
            "samples": list(tests.get("samples") or [])[:3]}


def _with_form_used(spec_obj: dict, tests: dict) -> dict:
    """A form spec with the form and submit button the tests used filled in where the spec left them out: govportal's
    form connector takes the first form and sends no button by default."""
    used = tests.get("form_used")
    if spec_obj.get("kind") != "form" or not isinstance(used, dict):
        return spec_obj
    inner = dict(spec_obj.get("spec") or {})
    if not inner.get("form"):
        pick = {k: used[k] for k in ("id", "action_contains", "index") if used.get(k) not in (None, "")}
        if pick:
            k = next(iter(pick))
            inner["form"] = {k: pick[k]}
    if not inner.get("submit") and isinstance(used.get("submit"), dict) and used["submit"]:
        inner["submit"] = dict(used["submit"])
    return {**spec_obj, "spec": inner}


def _write_live(site: str, try_no: int, spec_obj: dict, tests: dict, verdict) -> dict:
    d = core.folder("6_live")
    spec_obj = _with_form_used(spec_obj, tests)
    old = (core.read_json(d / f"{site}.json") or core.read_json(d / "broken" / f"{site}.json")
           or core.read_json(d / "blocked" / f"{site}.json") or {})
    version = int(old.get("spec_version") or 0)
    if old.get("spec") != spec_obj:
        version += 1
    v, full = _unwrap(verdict)
    now = core.now()
    rec = {"site": site, "kind": spec_obj.get("kind", ""), "title": spec_obj.get("title", ""),
           "hosts": list(spec_obj.get("hosts") or []), "spec": spec_obj,
           "test_terms": list(tests.get("terms") or spec_obj.get("test_terms") or []),
           "tests": _tests_summary(tests), "verdict": v,
           "judge": {k: full.get(k) for k in ("by", "escalated", "spot_check", "agree", "cost") if k in full},
           "date": now, "live_since": old.get("live_since") if version == old.get("spec_version") else now,
           "spec_version": version, "try": try_no, "from": spec_obj.get("from", ""), "source": SOURCE,
           "last_test": now, "fails_in_row": 0}
    core.write_json(d / f"{site}.json", rec)
    for sub in ("broken", "blocked"):           # a broken or blocked site that is live again is no longer either
        (d / sub / f"{site}.json").unlink(missing_ok=True)
    rebuild_live()
    return rec


def live_sites() -> dict:
    d = core.folder("6_live")
    out = {}
    for f in sorted(d.glob("*.json")):
        if f.name == INDEX:
            continue
        rec = core.read_json(f)
        if isinstance(rec, dict) and rec.get("site"):
            out[rec["site"]] = rec
    return out


def rebuild_live() -> dict:
    sites = live_sites()
    index = {"updated": core.now(), "count": len(sites), "source": SOURCE, "sites": list(sites.values())}
    core.write_json(core.folder("6_live") / INDEX, index)
    return index

"""Shared parts of the government-portal connector: settings and switches, API keys, the company being searched,
the polite HTTP client (per-host pacing, retries, disk cache, robots.txt) and record matching.

Nothing here is imported by the main pipeline; the pipeline only starts `python -m govportal run <company>` when the
switch is on (see settings.json and README.md).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import string
import sys
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "pipeline"))
import paths as px  # noqa: E402  every data folder of the pipeline (PX_DATA, PX_WORK, PX_CONFIG_DIR ...)
sys.path.append(str(REPO / "pipeline" / "evidence"))
try:                         # the main pipeline's look-alike rules, imported (not copied). Isolation: if that code is
    import finder_verdicts as fv  # noqa: E402   missing or broken, govportal still runs, without these rules
    FV_ERROR = ""
except Exception as e:       # noqa: BLE001
    fv, FV_ERROR = None, f"{type(e).__name__}: {str(e)[:200]}"

SETTINGS_FILE = Path(os.environ.get("PX_GOV_SETTINGS", HERE / "settings.json"))
CACHE = Path(os.environ.get("PX_GOV_CACHE", px.DATA / "govportal_cache"))
KEY_NAMES = ("API_DATA_GOV_KEY", "SAM_API_KEY", "USPTO_API_KEY", "CH_API_KEY", "ABR_GUID", "TRADE_GOV_KEY",
             "DOL_API_KEY", "SOCRATA_APP_TOKEN", "SEC_USER_AGENT", "NVD_API_KEY")


# ----------------------------------------------------------------------------------------------- settings and switch
def load_settings() -> dict:
    s = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    env = os.environ.get("PX_GOV_PORTALS", "").strip().lower()
    if env in ("1", "on", "true", "yes"):
        s["enabled"] = True
    elif env in ("0", "off", "false", "no"):
        s["enabled"] = False
    only = os.environ.get("PX_GOV_CONNECTORS", "").strip()
    if only:                                                     # e.g. PX_GOV_CONNECTORS=rest,socrata
        keep = {x.strip() for x in only.split(",") if x.strip()}
        s["connectors"] = {k: (k in keep) for k in s["connectors"]}
    if os.environ.get("PX_GOV_WORKERS", "").isdigit():
        s["http"]["workers"] = int(os.environ["PX_GOV_WORKERS"])
    return s


def switch_state(s: dict | None = None) -> str:
    s = s or load_settings()
    on = [k for k, v in s["connectors"].items() if v]
    return (f"govportal is {'ON' if s['enabled'] else 'OFF'} for the pipeline "
            f"(settings: {SETTINGS_FILE}; env PX_GOV_PORTALS overrides); connector types on: {', '.join(on) or 'none'}")


# ----------------------------------------------------------------------------------------------- keys
_keys: dict = {}


def key(name: str) -> str:
    """An API key from the environment or company-finder/.env (never printed, never written to an output file)."""
    if name not in _keys:
        v = os.environ.get(name, "").strip()
        if not v and px.ENV_FILE.exists():
            for line in px.ENV_FILE.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith(name + "="):
                    v = line.split("=", 1)[1].strip().strip("\"'")
        _keys[name] = v
    return _keys[name]


def redact(text: str) -> str:
    """Hide key values in anything that is logged."""
    text = re.sub(r"(?i)((?:api_key|apikey|guid|subscription-key|token|key)=)[^&\s]+", r"\1***", text or "")
    for n in KEY_NAMES:
        v = key(n)
        if v and len(v) > 6 and n != "SEC_USER_AGENT":
            text = text.replace(v, "***")
    return text


# ----------------------------------------------------------------------------------------------- company
@dataclass
class Company:
    key: str                     # config name, e.g. databricks
    name: str                    # e.g. Databricks
    regex: re.Pattern            # the config's name_regex: a record is the company's when one of its texts matches
    terms: list                  # search terms sent to the portals
    ids: dict = field(default_factory=dict)   # cik, cik10, ein [..], uei [..], lei [..]
    others: list = field(default_factory=list)   # longer names company-finder judged other organisations (main pipeline)

    def matches(self, text: str) -> bool:
        return bool(text) and bool(self.regex.search(text))

    def id_values(self) -> set:
        out = set()
        for k in ("cik10", "ein", "uei", "lei"):
            for v in (self.ids.get(k) or []):
                out.add(str(v).upper())
        return out


def load_company(co: str, terms: list | None = None, max_terms: int = 2) -> Company:
    p = px.config_path(co)
    if not p.exists():
        raise SystemExit(f"no company config: {p}")
    cfg = json.loads(p.read_text(encoding="utf-8"))
    c = cfg.get("company", {})
    name = cfg.get("name") or co
    rx = c.get("name_regex") or re.escape(name)
    cands = terms or [name, *(c.get("aliases") or [])]
    seen, out = set(), []
    for t in cands:
        k = re.sub(r"[^a-z0-9]", "", t.lower())
        if t and k not in seen:
            seen.add(k)
            out.append(t)
    cik = (c.get("cik") or "").lstrip("0")
    ids = {"cik": [cik] if cik else [], "cik10": [cik.zfill(10)] if cik else [], "ein": [], "uei": [], "lei": []}
    for k in ("ein", "uei", "lei"):                     # given in the config (no SEC call: the main pipeline makes those)
        v = c.get(k) or []
        for x in ([v] if isinstance(v, str) else v):
            x = re.sub(r"[^0-9A-Za-z]", "", str(x)) if k == "ein" else str(x).strip()
            if x and x not in ids[k]:
                ids[k].append(x)
    return Company(co, name, re.compile(rx, re.I), out[:max_terms] if not terms else out, ids,
                   other_orgs(co, {name, cfg.get("legal_name") or "", *(c.get("aliases") or [])}))


def other_orgs(co: str, own: set) -> list:
    """The longer names that company-finder's look-alike check (main pipeline, string-match step) judged to be other
    organisations in the company's filings, e.g. "Horizon3 Investment Management LLP" for Horizon3 AI; the company's own
    name and aliases never. Read with the main pipeline's finder_verdicts.verdicts (empty without finder output)."""
    mine = {re.sub(r"[^a-z0-9]", "", n.lower()) for n in own if n}
    names = set()
    try:                                                # isolation: a failure here only means no names
        for v in (fv.verdicts([co, f"{co}_ncsr", f"{co}_delta"]).values() if fv else []):
            names.update(n for n in v["names"] if re.sub(r"[^a-z0-9]", "", n.lower()) not in mine)
    except Exception:                                   # noqa: BLE001
        return []
    return sorted(names, key=len, reverse=True)


def set_aside(text: str, company: "Company") -> str:
    """Why a record's text is not the company, by the main pipeline's rules (finder_verdicts): the name printed with a
    trademark mark (another company's brand), the name only as letters inside an ordinary word, or every mention of it
    inside a name company-finder judged to be another organisation. "" when the text names the company."""
    if not text or fv is None:
        return ""
    try:                                                # isolation: the main pipeline's rule failing on one text
        k, q = fv.row_reason(company.regex.pattern, text)   # never stops govportal
    except Exception:                                   # noqa: BLE001
        k, q = "", ""
    if k == "brand":
        return fv.BRAND.format(q).replace("the filing", "the record")
    if k == "split":
        return fv.SPLIT.format(q).replace("the filing's", "the record's")
    spans = [m.span() for n in company.others for m in re.finditer(re.escape(n), text, re.I)]
    hits = [m.span() for m in company.regex.finditer(text)]
    if spans and hits and all(any(a <= x and y <= b for a, b in spans) for x, y in hits):
        inside = next(n for n in company.others if re.search(re.escape(n), text, re.I))
        return f'look-alike name: company-finder judged "{inside}" to be another organisation'
    return ""


# ----------------------------------------------------------------------------------------------- records
def walk_strings(obj, limit: int = 4000):
    """Every string (and number) inside a JSON value, depth first, at most `limit` of them."""
    stack, n = [obj], 0
    while stack and n < limit:
        o = stack.pop()
        if isinstance(o, dict):
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
        elif isinstance(o, (str, int, float)) and not isinstance(o, bool):
            n += 1
            yield str(o)


def dig(obj, path: str, default=None):
    """a.b.0.c into nested dicts/lists; '' or '$' is the object itself."""
    if path in ("", "$", None):
        return obj
    for part in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.lstrip("-").isdigit():
            i = int(part)
            obj = obj[i] if -len(obj) <= i < len(obj) else None
        else:
            return default
        if obj is None:
            return default
    return obj


def snippet(text: str, rx: re.Pattern, width: int = 160) -> str:
    m = rx.search(text or "")
    if not m:
        return ""
    a, b = max(0, m.start() - width), min(len(text), m.end() + width)
    return re.sub(r"\s+", " ", ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")).strip()


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def starts_with_name(text: str, company: Company) -> bool:
    """The text is the company's own name (DATABRICKS FEDERAL LLC, Databricks, Inc.), not a name that only contains it
    (YIELDMAX DATABRICKS OPTION INCOME ETF, a fund or SPV named after the company)."""
    t = norm(text)
    return bool(t) and company.matches(text) and any(t.startswith(norm(n)) for n in {company.name, *company.terms} if norm(n))


def judge(rec, company: Company, trust_api: bool = False) -> tuple[str, str]:
    """('id match' | 'name match' | 'mentions name' | 'full-text hit' | '', matched text).
    name match: a field starts with the company's name; mentions name: the name only appears inside a field.
    trust_api: the portal searched full text that the record does not carry (EDGAR full-text search, Federal Register
    ...), so a returned record is a hit."""
    ids = company.id_values()
    texts = list(walk_strings(rec))
    if ids:
        idn = {re.sub(r"[^0-9A-Z]", "", i) for i in ids}
        for t in texts:
            if re.sub(r"[^0-9A-Z]", "", t.upper()) in idn:
                return "id match", t[:300]
    mention = ""
    for t in texts:
        if company.matches(t):
            if starts_with_name(t, company):
                return "name match", t[:300]
            mention = mention or (snippet(t, company.regex) or t[:300])
    if mention:
        return "mentions name", mention
    if trust_api:
        return "full-text hit", ""
    return "", ""


# ----------------------------------------------------------------------------------------------- HTTP
@dataclass
class Resp:
    url: str
    status: int                  # 0: no answer (network error)
    content: bytes = b""
    ctype: str = ""
    error: str = ""
    from_cache: bool = False
    ms: int = 0

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        t = self.text.strip()
        m = re.match(r"^[\w$.]+\((.*)\)\s*;?\s*$", t, re.S)       # JSONP callback(...)
        try:
            return json.loads(m.group(1) if m else t)
        except ValueError:
            return None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class Http:
    """requests.Session with: one request at a time per host and a minimum gap between them, retries with backoff on
    429/5xx/network errors (Retry-After honoured, capped), a disk cache of answers (2xx and 404) for cache_ttl_days,
    a robots.txt check for page scraping, and a log of every request (keys redacted)."""

    def __init__(self, settings: dict, use_cache: bool = True):
        h = settings["http"]
        self.timeout, self.retries = h["timeout"], h["retries"]
        self.gap, self.host_gap = h["per_host_interval"], h.get("per_host_interval_overrides", {})
        self.ttl = h["cache_ttl_days"] * 86400
        self.use_cache = use_cache
        self.ua = settings["user_agent"]
        self.s = requests.Session()
        self.locks, self.next = defaultdict(threading.Lock), defaultdict(float)
        self.log, self._log_lock = [], threading.Lock()
        self.robots, self._robots_lock = {}, threading.Lock()

    # -- cache
    def _cache_file(self, method: str, url: str, body) -> Path:
        k = hashlib.sha1(f"{method} {url} {json.dumps(body, sort_keys=True) if body is not None else ''}".encode()).hexdigest()
        return CACHE / "http" / (urlparse(url).hostname or "x") / f"{k}.json"

    def _cached(self, f: Path):
        if not (self.use_cache and f.exists()) or time.time() - f.stat().st_mtime > self.ttl:
            return None
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            return Resp(d["url"], d["status"], bytes.fromhex(d["hex"]) if "hex" in d else d["text"].encode("utf-8"),
                        d.get("ctype", ""), from_cache=True)
        except (ValueError, KeyError):
            return None

    def _store(self, f: Path, r: Resp) -> None:
        f.parent.mkdir(parents=True, exist_ok=True)
        try:
            d = {"url": redact(r.url), "status": r.status, "ctype": r.ctype, "text": r.content.decode("utf-8")}
        except UnicodeDecodeError:
            d = {"url": redact(r.url), "status": r.status, "ctype": r.ctype, "hex": r.content.hex()}
        tmp = f.with_suffix(".part")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(f)

    # -- robots.txt (page scraping only)
    def allowed(self, url: str) -> bool:
        from urllib.robotparser import RobotFileParser
        host = urlparse(url).scheme + "://" + urlparse(url).netloc
        with self._robots_lock:
            rp = self.robots.get(host)
        if rp is None:
            rp = RobotFileParser()
            r = self.request("GET", host + "/robots.txt", label="robots.txt", cache_ok=True)
            if r.status in (401, 403):
                rp.disallow_all = True
            elif r.ok:
                rp.parse(r.text.splitlines())
            else:
                rp.allow_all = True
            with self._robots_lock:
                self.robots[host] = rp
        return rp.can_fetch(self.ua, url)

    # -- request
    def request(self, method: str, url: str, *, body=None, headers=None, auth=None, label: str = "",
                cache_ok: bool = True, max_bytes: int = 25_000_000, timeout: float | None = None,
                form: dict | None = None, raw: str | None = None) -> Resp:
        """A read timeout is not retried (a slow full-text search stays slow); refusals, 429/5xx and connection
        errors are. body: JSON body; form: form-encoded body (replayed search forms)."""
        host = urlparse(url).hostname or ""
        f = self._cache_file(method, url, {"raw": raw} if raw is not None else (body if form is None else {"form": form}))
        if cache_ok:
            r = self._cached(f)
            if r:
                self._note(method, url, r, label)
                return r
        hd = {"User-Agent": self.ua, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
        hd.update(headers or {})
        gap = self.host_gap.get(host, self.gap)
        r = Resp(url, 0)
        for i in range(self.retries + 1):
            with self.locks[host]:
                wait = self.next[host] - time.time()
                if wait > 0:
                    time.sleep(wait)
                t0 = time.time()
                timed_out = False
                try:
                    data = raw.encode("utf-8") if raw is not None else form
                    rr = self.s.request(method, url, json=body if (form is None and raw is None) else None, data=data,
                                        headers=hd, auth=auth, timeout=timeout or self.timeout, stream=True)
                    content = rr.raw.read(max_bytes + 1, decode_content=True)
                    r = Resp(url, rr.status_code, content[:max_bytes], rr.headers.get("Content-Type", ""),
                             error="truncated" if len(content) > max_bytes else "", ms=int((time.time() - t0) * 1000))
                    retry_after = rr.headers.get("Retry-After", "")
                    rr.close()
                except requests.RequestException as e:
                    timed_out = isinstance(e, (requests.Timeout,)) or "timed out" in str(e).lower()
                    r = Resp(url, 0, error=type(e).__name__ + ": " + str(e)[:160], ms=int((time.time() - t0) * 1000))
                    retry_after = ""
                self.next[host] = time.time() + gap
            if timed_out:
                break
            if r.status in (429, 500, 502, 503, 504) or r.status == 0:
                if i < self.retries:
                    time.sleep(min(30.0, float(retry_after) if retry_after.isdigit() else 2 ** (i + 1)))
                    continue
            break
        if cache_ok and (r.ok or r.status == 404) and not r.error:
            self._store(f, r)
        self._note(method, url, r, label)
        return r

    def download(self, url: str, dest: Path, *, ttl_days: float, max_bytes: int, label: str = "",
                 headers=None) -> tuple[Path | None, str]:
        """A bulk file to disk (kept ttl_days, shared by every company). (path, '') or (None, reason)."""
        if dest.exists() and time.time() - dest.stat().st_mtime < ttl_days * 86400:
            self._note("GET", url, Resp(url, 200, b"", from_cache=True), label)
            return dest, ""
        host = urlparse(url).hostname or ""
        hd = {"User-Agent": self.ua, **(headers or {})}
        with self.locks[host]:
            wait = self.next[host] - time.time()
            if wait > 0:
                time.sleep(wait)
            t0, n = time.time(), 0
            try:
                with self.s.get(url, headers=hd, timeout=self.timeout, stream=True) as rr:
                    size = int(rr.headers.get("Content-Length") or 0)
                    if not rr.ok or (size and size > max_bytes):
                        reason = f"HTTP {rr.status_code}" if not rr.ok else f"file is {size / 1e6:.0f} MB (limit {max_bytes / 1e6:.0f})"
                        self._note("GET", url, Resp(url, rr.status_code, error=reason, ms=int((time.time() - t0) * 1000)), label)
                        return None, reason
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_name(dest.name + ".part")
                    with open(tmp, "wb") as fh:
                        for chunk in rr.iter_content(1 << 20):
                            n += len(chunk)
                            if n > max_bytes:
                                fh.close()
                                tmp.unlink(missing_ok=True)
                                self._note("GET", url, Resp(url, rr.status_code, error="over size limit"), label)
                                return None, f"file over {max_bytes / 1e6:.0f} MB"
                            fh.write(chunk)
                    tmp.replace(dest)
                    self._note("GET", url, Resp(url, rr.status_code, b"x" * 0, rr.headers.get("Content-Type", ""),
                                                ms=int((time.time() - t0) * 1000)), label)
            except requests.RequestException as e:
                self._note("GET", url, Resp(url, 0, error=type(e).__name__ + ": " + str(e)[:160]), label)
                return None, type(e).__name__
            finally:
                self.next[host] = time.time() + self.host_gap.get(host, self.gap)
        return dest, ""

    def _note(self, method: str, url: str, r: Resp, label: str) -> None:
        with self._log_lock:
            self.log.append({"method": method, "url": redact(url), "status": r.status, "bytes": len(r.content),
                             "ms": r.ms, "cache": r.from_cache, "label": label, "error": redact(r.error)})


def outcome_of_status(statuses: list) -> str:
    """The website's status when nothing matched: blocked if every answer was a refusal."""
    if statuses and all(s in (401, 403, 406, 429) for s in statuses):
        return "blocked"
    if statuses and all(s == 0 or s >= 500 for s in statuses):
        return "unreachable"
    return "no data"


def control_token() -> str:
    """A random word for the echo check of search pages (how often a page repeats any query)."""
    return "zq" + "".join(random.choice(string.ascii_lowercase) for _ in range(8))


def q(v: str) -> str:
    return quote(str(v), safe="")

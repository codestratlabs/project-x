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
import urllib3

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
    countries: list = field(default_factory=list)   # the company's country codes, when known (runner.run)
    card_names: list = field(default_factory=list)  # its own and its group entities' names in the company card
    card: dict = field(default_factory=dict)        # location.read_card's answer (for the model review)

    def own_entity(self, name: str) -> bool:
        """The name is one of the company's or its group entities' registered names in the company card (legal forms
        ignored). Only the card's names that carry a legal form count: "Horizon3 A/S" is not the alias "Horizon3"."""
        base = norm(LEGAL_FORM.sub("", name or ""))
        return bool(base) and any(base == norm(LEGAL_FORM.sub("", n)) for n in self.card_names if LEGAL_FORM.search(n))

    def short_names(self) -> list:
        """Search terms that are only the beginning of the company's name ("Horizon3" of "Horizon3 AI"): other
        organisations can carry them too."""
        full = norm(self.name)
        return [t for t in self.terms if norm(t) and norm(t) != full and full.startswith(norm(t))]

    def matches(self, text: str) -> bool:
        return bool(text) and bool(self.regex.search(text))

    def id_values(self) -> set:
        out = set()
        for k in ("cik10", "ein", "uei", "lei"):
            for v in (self.ids.get(k) or []):
                out.add(str(v).upper())
        return out


def terms_of(names: list, max_names: int | None = None) -> list:
    """The search terms: the first max_names different names, each with its other spellings. "Horizon3 AI" and
    "Horizon 3 AI" are one name, but both are searched: a portal that matches whole words (USPTO trademark owners,
    TTABVUE parties) finds only the spelling it holds. "Kalshi Inc" and "Kalshi, Inc." are the same words: once."""
    groups = {}                                         # letters and digits only -> {words: the name as given}
    for t in names:
        if norm(t):
            groups.setdefault(norm(t), {}).setdefault(tuple(re.findall(r"[a-z0-9]+", t.lower())), t)
    return [t for g in list(groups.values())[:max_names] for t in g.values()]


def load_company(co: str, terms: list | None = None, max_terms: int = 2) -> Company:
    p = px.config_path(co)
    if not p.exists():
        raise SystemExit(f"no company config: {p}")
    cfg = json.loads(p.read_text(encoding="utf-8"))
    c = cfg.get("company", {})
    name = cfg.get("name") or co
    rx = c.get("name_regex") or re.escape(name)
    cands = terms or [name, *(c.get("aliases") or [])]
    out = terms_of(cands, None if terms else max_terms)
    cik = str(c.get("cik") or "").strip().lstrip("0")          # a number in the JSON is fine too
    ids = {"cik": [cik] if cik else [], "cik10": [cik.zfill(10)] if cik else [], "ein": [], "uei": [], "lei": []}
    for k in ("ein", "uei", "lei"):                     # given in the config (no SEC call: the main pipeline makes those)
        v = c.get(k) or []
        for x in (v if isinstance(v, (list, tuple)) else [v]):
            x = re.sub(r"[^0-9A-Za-z]", "", str(x)) if k == "ein" else str(x).strip()
            if x and x not in ids[k]:
                ids[k].append(x)
    return Company(co, name, re.compile(rx, re.I), out, ids,
                   other_orgs(co, {name, c.get("legal_name") or "", cfg.get("legal_name") or "", *(c.get("aliases") or [])}))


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


# words that end a registered organisation name
LEGAL_FORM = re.compile(r"[\s,]+(?:l\.?l\.?c|l\.?l\.?p|l\.?p|p\.?l\.?c|inc|incorporated|corp|corporation|ltd|limited|"
                        r"b\.?v|n\.?v|a/s|a\.?g|s\.?a|s\.?a\.?r\.?l|gmbh|pty|kft|k\.?l|oy|a\.?b)\.?\)?$", re.I)


def other_name(text: str, company: "Company") -> str:
    """The longer word the name is only the beginning of, when every mention in the text is one: a name that ends in a
    digit followed by more letters or digits (HORIZON3D, horizon365ems.com for Horizon3 AI). "" otherwise. Names that
    end in a letter are left alone (KalshiEX is Kalshi's)."""
    full, found = norm(company.name), ""
    for m in company.regex.finditer(text):
        nxt = text[m.end(): m.end() + 1]
        if not (m.group(0)[-1:].isdigit() and nxt.isalnum()) or (full and norm(text[m.start():]).startswith(full)):
            return ""
        found = found or m.group(0) + re.match(r"\w+", text[m.end():]).group(0)
    return found


def other_org(name: str, company: "Company", registered: bool = False, country: str = "") -> str:
    """Why an organisation's name is another organisation's: it shares only the short form of the company's name and
    goes on with other words ("Horizon3 Investment Management LLP" for Horizon3 AI). "" when it can be the company.
    registered: the text is an organisation name for certain (a register's name field); else it must read like one:
    start with the short name and end with a legal form. country: where that organisation is registered."""
    name = re.sub(r"\s+", " ", name or "").strip()
    if company.own_entity(name):                        # the card says it is the company's (HORIZON3 AI UK LTD)
        return ""
    short = company.short_names()
    if not short or not name or len(name) > 120 or norm(company.name) in norm(name) or not company.matches(name):
        return ""
    base = LEGAL_FORM.sub("", name)
    if not registered and (base == name or not any(norm(name).startswith(norm(s)) for s in short)):
        return ""
    if norm(company.regex.sub(" ", base)):
        return f'other organisation: "{name}" shares only the short name with {company.name}'
    if registered and company.card_names:              # the card lists the company's entities: this is not one
        return f'other organisation: "{name}" is not one of the entities of {company.name} in its company card'
    if country and company.countries and country.upper()[:2] not in company.countries:
        return f'other organisation: "{name}" is registered in {country}, not a country of {company.name}'
    return ""


def _row_reason(text: str, company: "Company") -> tuple:
    """finder_verdicts.row_reason, but a trademark only when no plain mention of the name is left in the text: the
    main pipeline uses the brand reason to reword filings already set aside; here it decides, so "DATABRICKS INC -
    Databricks(R) platform" stays the company's."""
    pat = company.regex.pattern
    k, q = fv.row_reason(pat, text)
    rest, cur = text, q
    for _ in range(10):
        if k != "brand" or not cur:
            break
        rest = rest.replace(cur, " ")
        if not company.matches(rest):
            break                                       # every mention carries the mark
        k2, cur = fv.row_reason(pat, rest)
        if k2 == "":
            return "", ""                               # a plain mention is left: the company
        if k2 != "brand":
            break
    return k, q


def set_aside(text: str, company: "Company") -> str:
    """Why a text is not the company, by the main pipeline's rules (finder_verdicts): the name printed only with a
    trademark mark (another company's brand), the name only as letters inside an ordinary word, or every mention of it
    inside a name company-finder judged to be another organisation. "" when the text names the company."""
    if not text:
        return ""
    longer = other_name(text, company)
    if longer:
        return f'look-alike name: "{longer}" is another word, not {company.name}'
    org = other_org(text, company)
    if org:
        return org
    if fv is None:
        return ""
    try:                                                # isolation: the main pipeline's rule failing on one text
        k, q = _row_reason(text, company)               # never stops govportal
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
        return f'look-alike name: "{inside}" is another organisation (company card or company-finder)'
    return ""


def set_aside_record(rec: dict, company: "Company") -> str:
    """set_aside over a whole record: every field that names the company (structured records), or the text around the
    mention (page, list and form records, whose `matched` is only the name). A record is set aside only when none of
    its mentions is plainly the company; identifier matches never are."""
    if rec.get("match") == "id match":
        return ""
    raw = rec.get("raw")
    texts = [t for t in walk_strings(raw, 400) if company.matches(t)] if raw is not None else []
    if rec.get("org_name") and not any(norm(company.name) in norm(t) for t in texts):      # a register's own record
        why = other_org(rec["org_name"], company, True, rec.get("org_country") or "")
        if why:
            return why
    if not texts:
        texts = [t for t in (rec.get("title"), rec.get("matched")) if t and company.matches(t)][:1]
    reasons = [set_aside(t, company) for t in texts]
    if not reasons or any(r == "" for r in reasons):
        return ""
    return reasons[0]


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


def apply_card(company: Company, card: dict, add_terms: bool = True) -> str:
    """What the company card adds to the company (location.read_card): its identifiers; the other spellings of names
    already searched ("Horizon 3 AI" of the legal name "Horizon 3 AI, Inc." when "Horizon3 AI" is searched: the
    search-term limit counts names, so no new name is added); the names it says are not the company, as look-alikes
    (only those that contain the company's name, "Horizon 3 Healthcare"); its own and group entities' names, never set
    aside as other organisations. Returns one line for the log, "" when the card adds nothing."""
    names, anti, ids = card.get("names") or [], card.get("anti") or [], card.get("ids") or {}
    company.card = card
    if not (names or anti or any(ids.values())):
        return ""
    added = {}
    for k, vals in ids.items():
        for v in vals:
            if k == "cik":
                for kk, vv in (("cik", v.lstrip("0")), ("cik10", v.zfill(10))):
                    if vv not in company.ids.setdefault(kk, []):
                        company.ids[kk].append(vv)
                        added[k] = added.get(k, 0) + (kk == "cik")
            elif v not in company.ids.setdefault(k, []):
                company.ids[k].append(v)
                added[k] = added.get(k, 0) + 1
    spell = []
    if add_terms:
        searched = {norm(t) for t in company.terms}
        for n in names:
            for cand in (n, LEGAL_FORM.sub("", n).strip(" ,.")):
                if norm(cand) in searched and company.matches(cand):
                    spell.append(cand)
        before = list(company.terms)
        company.terms = terms_of([*company.terms, *spell])
        spell = [t for t in company.terms if t not in before]
    company.card_names = list(dict.fromkeys([*company.card_names, *names]))
    looks = [a for a in anti if company.matches(a) and a not in company.others]
    company.others = [*company.others, *looks]
    return (f"company card: {len(names)} names of the company and its group entities"
            + (f"; also searched: {', '.join(spell)}" if spell else "")
            + (f"; not the company: {', '.join(looks)}" if looks else "")
            + (f"; identifiers added: {', '.join(f'{k} {n}' for k, n in added.items())}" if added else ""))


def own_full_name(text: str, company: Company) -> bool:
    """The text starts with a name only the company carries, not just its short form ("Horizon3 A/S" for Horizon3 AI):
    what an identifier (LEI, UEI, EIN) is taken from."""
    short = {norm(s) for s in company.short_names()}
    t = norm(text)
    return starts_with_name(text, company) and any(t.startswith(norm(n)) for n in (company.name, *company.terms)
                                                   if norm(n) and norm(n) not in short)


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
class Robots:
    """robots.txt read as RFC 9309 says: groups by user agent (our product token, else *), rules kept across blank
    lines, * and $ in paths, the longest matching rule wins (Allow on a tie), a leading BOM ignored, Crawl-delay kept."""

    def __init__(self, text: str = "", allow_all: bool = False, disallow_all: bool = False, why: str = ""):
        self.allow_all, self.disallow_all, self.why = allow_all, disallow_all, why
        self.groups = []
        if text:
            self._parse(text)

    def _parse(self, text: str) -> None:
        cur, in_rules = None, False
        for line in text.lstrip("\ufeff").splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if cur is None or in_rules:
                    cur, in_rules = {"agents": set(), "rules": [], "delay": None}, False
                    self.groups.append(cur)
                cur["agents"].add(v.lower())
            elif cur is not None and k in ("allow", "disallow"):
                in_rules = True
                if v:
                    cur["rules"].append((k == "allow", v))
            elif cur is not None and k == "crawl-delay":
                in_rules = True
                try:
                    cur["delay"] = float(v)
                except ValueError:
                    pass

    def _mine(self, ua: str) -> list:
        token = ua.split("/")[0].strip().lower()
        own = [g for g in self.groups if token in g["agents"]]
        return own or [g for g in self.groups if "*" in g["agents"]]

    @staticmethod
    def _hit(pattern: str, path: str) -> bool:
        rx = re.escape(pattern).replace(r"\*", ".*")
        if rx.endswith(r"\$"):
            rx = rx[:-2] + "$"
        return re.match(rx, path) is not None

    def can_fetch(self, ua: str, url: str) -> bool:
        if self.disallow_all:
            return False
        if self.allow_all:
            return True
        u = urlparse(url)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        if path == "/robots.txt":
            return True
        best = (-1, True)
        for g in self._mine(ua):
            for allow, pat in g["rules"]:
                if self._hit(pat, path) and (len(pat) > best[0] or (len(pat) == best[0] and allow)):
                    best = (len(pat), allow)
        return best[1]

    def delay(self, ua: str) -> float:
        return max([g["delay"] for g in self._mine(ua) if g["delay"]] or [0.0])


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
        self.crawl = {}                                  # host -> Crawl-delay from its robots.txt (seconds)
        self.disabled = set(settings.get("disabled_hosts", []))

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
        tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.part")   # own name: runs share the cache
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(f)

    # -- robots.txt (every page, form and file that is not a published API)
    MAX_CRAWL_DELAY = 120.0

    def allowed(self, url: str) -> bool:
        """robots.txt by RFC 9309. Unreachable (no answer, 429, 5xx): nothing is fetched from that site in this run;
        401/403: nothing either (cautious); another 4xx: no rules. A Crawl-delay becomes the gap between requests to
        the host; above MAX_CRAWL_DELAY seconds the site is not scraped."""
        u = urlparse(url)
        site = f"{u.scheme}://{u.netloc}"
        with self._robots_lock:
            rb = self.robots.get(site)
        if rb is None:
            r = self.request("GET", site + "/robots.txt", label="robots.txt", cache_ok=True)
            if r.status in (401, 403):
                rb = Robots(disallow_all=True, why=f"robots.txt answered {r.status}")
            elif r.ok:
                rb = Robots(r.text)
            elif 400 <= r.status < 500:
                rb = Robots(allow_all=True)
            else:
                rb = Robots(disallow_all=True, why=f"robots.txt unreachable ({r.status or r.error[:60]})")
            d = rb.delay(self.ua)
            if d > self.MAX_CRAWL_DELAY:
                rb = Robots(disallow_all=True, why=f"Crawl-delay {d:.0f} s")
            elif d:
                self.crawl[u.hostname or ""] = d
            with self._robots_lock:
                self.robots[site] = rb
        return rb.can_fetch(self.ua, url)

    def _gap(self, host: str) -> float:
        return max(self.host_gap.get(host, self.gap), self.crawl.get(host, 0.0))

    # -- request
    def request(self, method: str, url: str, *, body=None, headers=None, auth=None, label: str = "",
                cache_ok: bool = True, max_bytes: int = 25_000_000, timeout: float | None = None,
                form: dict | None = None, raw: str | None = None) -> Resp:
        """A read timeout is not retried (a slow full-text search stays slow); refusals, 429/5xx and connection
        errors are. body: JSON body; form: form-encoded body (replayed search forms)."""
        host = urlparse(url).hostname or ""
        if host in self.disabled:                       # settings.json disabled_hosts: never called, whatever spec asks
            r = Resp(url, 0, error="host disabled in settings.json")
            self._note(method, url, r, label)
            return r
        f = self._cache_file(method, url, {"raw": raw} if raw is not None else (body if form is None else {"form": form}))
        if cache_ok:
            r = self._cached(f)
            if r:
                self._note(method, url, r, label)
                return r
        hd = {"User-Agent": self.ua, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
        hd.update(headers or {})
        r = Resp(url, 0)
        for i in range(self.retries + 1):
            gap = self._gap(host)
            with self.locks[host]:
                wait = self.next[host] - time.time()
                if wait > 0:
                    time.sleep(wait)
                t0 = time.time()
                timed_out, rr = False, None
                try:
                    data = raw.encode("utf-8") if raw is not None else form
                    rr = self.s.request(method, url, json=body if (form is None and raw is None) else None, data=data,
                                        headers=hd, auth=auth, timeout=timeout or self.timeout, stream=True)
                    content = rr.raw.read(max_bytes + 1, decode_content=True)
                    r = Resp(url, rr.status_code, content[:max_bytes], rr.headers.get("Content-Type", ""),
                             error="truncated" if len(content) > max_bytes else "", ms=int((time.time() - t0) * 1000))
                    retry_after = rr.headers.get("Retry-After", "")
                except (requests.RequestException, urllib3.exceptions.HTTPError, OSError) as e:
                    # the body is read from urllib3 directly: its errors (IncompleteRead, a read timeout, bad gzip)
                    # are not requests exceptions
                    timed_out = isinstance(e, (requests.Timeout, urllib3.exceptions.TimeoutError, TimeoutError)) \
                        or "timed out" in str(e).lower()
                    r = Resp(url, 0, error=type(e).__name__ + ": " + str(e)[:160], ms=int((time.time() - t0) * 1000))
                    retry_after = ""
                finally:
                    if rr is not None:
                        rr.close()
                self.next[host] = time.time() + gap
            if timed_out:
                break
            if r.status in (428, 429, 500, 502, 503, 504) or r.status == 0:   # 428: Socrata under load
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
        """A bulk file to disk (kept ttl_days, shared by every company; --no-cache fetches it again).
        (path, '') or (None, reason)."""
        if self.use_cache and dest.exists() and time.time() - dest.stat().st_mtime < ttl_days * 86400:
            self._note("GET", url, Resp(url, 200, b"", from_cache=True), label)
            return dest, ""
        host = urlparse(url).hostname or ""
        if host in self.disabled:
            self._note("GET", url, Resp(url, 0, error="host disabled in settings.json"), label)
            return None, "host disabled in settings.json"
        hd = {"User-Agent": self.ua, **(headers or {})}
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.part")   # runs share the cache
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
            except (requests.RequestException, urllib3.exceptions.HTTPError, OSError) as e:
                tmp.unlink(missing_ok=True)
                self._note("GET", url, Resp(url, 0, error=type(e).__name__ + ": " + str(e)[:160]), label)
                return None, type(e).__name__
            finally:
                self.next[host] = time.time() + self._gap(host)
        return dest, ""

    def _note(self, method: str, url: str, r: Resp, label: str) -> None:
        with self._log_lock:
            self.log.append({"method": method, "url": redact(url), "status": r.status, "bytes": len(r.content),
                             "ms": r.ms, "cache": r.from_cache, "label": label, "error": redact(r.error)})


def read_cache_json(f: Path, ttl_s: float, use_cache: bool = True):
    """A cached catalog, or None when missing, stale, --no-cache, or unreadable (a half-written file is not fatal)."""
    if not (use_cache and f.exists()) or time.time() - f.stat().st_mtime >= ttl_s:
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def write_cache_json(f: Path, data) -> None:
    """Written whole or not at all (a temp file of this process, then replaced): runs share the cache."""
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.part")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(f)


def outcome_of_status(statuses: list) -> str:
    """The website's status when nothing matched: blocked if every answer was a refusal."""
    if statuses and all(s in (401, 403, 406, 429) for s in statuses):
        return "blocked"
    if statuses and all(s == 0 or s >= 500 for s in statuses):
        return "unreachable"
    return "no data"


def failed_requests(statuses: list, expected=()) -> list:
    """The answers that were no answer: refused (401, 403, 428, 429 ...), server errors, timeouts (0). A 404 and the
    statuses an API uses for "no match" (expected) are answers; 999 is robots.txt, reported on its own."""
    return [s for s in statuses if not (200 <= s < 300 or s in (404, 999) or s in expected)]


def control_token() -> str:
    """A random word for the echo check of search pages (how often a page repeats any query)."""
    return "zq" + "".join(random.choice(string.ascii_lowercase) for _ in range(8))


def q(v: str) -> str:
    return quote(str(v), safe="")

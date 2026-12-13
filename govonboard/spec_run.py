"""Run one spec for one search term (PLAN.md sections 5 and 6): what steps 3-7 use to try, test and re-test a spec.

    run(spec_obj, term, fetcher, scope, settings) -> {"ok", "records", "count", "error", "blocked", "echo", "requests",
                                                      "seconds", "form_used"}
                                    form_used: {"index", "submit"} of the form a form search used ({} for other kinds)
    blocked_of(answer, page=None) -> ""  or  "robots: ..." | "refused: ..." | "needs key: ..." | "captcha: ..." |
                                             "login: ..."
    fold(text)                      case and accent folding, for matching names

Kinds: rest (JSON, XML or CSV lines from an API), html (a search page read as text, against a control search for a
random word so that a page repeating the query is not taken for results), form (a search form: hidden fields kept,
posted or sent as a query, read like html; only a search form, never a contact form), bulk (CSV, TSV or JSON files), platform (Socrata, CKAN, Opendatasoft,
ArcGIS Hub catalogs: data sets) and code (AI-written search(query, fetch), run in sandbox.py).

Every request goes through fetch.Fetcher with the site's Scope. A refusal (401/403/407/429/451), a bot check or
CAPTCHA, a login wall or robots.txt makes the result `blocked`: the search stops there and nothing is tried another way.
A spec that needs a key or credentials is refused before any request ("needs key").
"""
from __future__ import annotations

import csv
import io
import hashlib
import json
import random
import re
import string
import time
import unicodedata
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

from . import fetch, sandbox
from .stages import s2_probe

MAX_RECORDS = 200
WINDOW = 160                 # characters kept on each side of a mention on a result page
ECHO_WIDTH = 30
MAX_FILES = 3                # bulk: files taken from one page
REFUSING = (401, 403, 407, 429, 451)
PH = re.compile(r"\{(term|TERM)\}")
OTHER_PH = re.compile(r"\{(cik|cik10|ein|uei|lei|ids)\}")
KEY_PARAM = re.compile(r"^(api[_-]?key|apikey|key|token|access[_-]?token|auth|authorization|subscription[_-]?key|"
                       r"client[_-]?(id|secret)|app[_-]?token|\$\$app_token|password|pwd)$", re.I)
OK_HEADERS = {"accept", "content-type"}
TAGS = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<!--.*?-->", re.S | re.I)
FACET = re.compile(r"^[\w .,&'’-]{0,40}?\s*\((?!(?:19|20)\d\d\))\d{1,4}\)")
CAPTCHA_CLASS = re.compile(r"g-recaptcha|h-captcha|cf-turnstile", re.I)
CAPTCHA_FIELD = re.compile(r"recaptcha|hcaptcha|turnstile|captcha", re.I)
ID_COL = re.compile(r"(^|[\W_])(id|no|number|num|licen[cs]e|registration|reg|code|abn|ein|uei|lei|cik)([\W_]|$)", re.I)
DATE_COL = re.compile(r"date|_at$|updated|created|issued|registered", re.I)


# ------------------------------------------------------------------ small helpers
def fold(text) -> str:
    """Lower case without accents: 'Société' -> 'societe'."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()


def _fold_map(text: str) -> tuple[str, list[int]]:
    """The folded text and, for each of its characters, the position in the original (folding can change lengths)."""
    out, pos = [], []
    for i, ch in enumerate(text):
        f = fold(ch)
        out.append(f)
        pos.extend([i] * len(f))
    return "".join(out), pos


def words_of(term: str) -> list[str]:
    return re.findall(r"\w+", fold(term))


def has_words(text: str, words: list[str]) -> bool:
    """Every word is in the text; a short word (3 letters or fewer, 'IBM', 'A & B') only as a whole word."""
    t = fold(text)
    return bool(words) and all((re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t) is not None) if len(w) <= 3 else w in t
                               for w in words)


def term_rx(term: str) -> re.Pattern | None:
    """The term as a phrase in folded text: its words in order, any punctuation or spaces between them."""
    w = words_of(term)
    return re.compile(r"(?<!\w)" + r"[\W_]+".join(map(re.escape, w)) + r"(?!\w)") if w else None


def control_word() -> str:
    return "zq" + "".join(random.choice(string.ascii_lowercase) for _ in range(8))


def dig(obj, path: str, default=None):
    """a.b.0.c into nested dicts and lists; '' or '$' is the object itself."""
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


def first(rec, paths: str) -> str:
    """The first of "a|b|c" present in the record, as text."""
    for p in (paths or "").split("|"):
        v = dig(rec, p.strip()) if p.strip() else None
        if v not in (None, "", [], {}):
            return v if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False)[:200]
    return ""


def fill_link(tpl: str, rec) -> str:
    """The record's own page: the template with {dot.path} of the record; empty when a part is missing."""
    if not tpl:
        return ""
    missing = []

    def sub(m):
        v = first(rec, m.group(1))
        if v in ("", None):
            missing.append(m.group(1))
        return str(v)
    out = re.sub(r"\{([^{}]+)\}", sub, tpl)
    return "" if missing else out


def walk_strings(obj, limit: int = 4000):
    """Every string (and number) inside a JSON value, at most `limit` of them."""
    stack, n = [obj], 0
    while stack and n < limit:
        o = stack.pop()
        if isinstance(o, dict):
            stack.extend(reversed(list(o.values())))
        elif isinstance(o, list):
            stack.extend(reversed(o))
        elif isinstance(o, (str, int, float)) and not isinstance(o, bool):
            n += 1
            yield str(o)


def _clean(v, n: int = 300) -> str:
    return re.sub(r"\s+", " ", unescape(str(v if v is not None else ""))).strip()[:n]


def record(title="", rid="", date="", link="", text="") -> dict:
    return {"title": _clean(title), "id": _clean(rid, 200), "date": _clean(date, 60), "link": _clean(link, 500),
            "text": _clean(text, 500)}


def fill(obj, term: str, quote_it: bool):
    if isinstance(obj, str):
        def sub(m):
            t = term.upper() if m.group(1) == "TERM" else term
            return quote(t, safe="") if quote_it else t
        return PH.sub(sub, obj)
    if isinstance(obj, list):
        return [fill(x, term, quote_it) for x in obj]
    if isinstance(obj, dict):
        return {k: fill(v, term, quote_it) for k, v in obj.items()}
    return obj


def page_text(html: str) -> str:
    """A page as the browser shows it, as govportal's html connector reads it (the search box value left out)."""
    t = TAGS.sub(" ", html)
    t = re.sub(r"<input[^>]*>", " ", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = unescape(t).replace("\xa0", " ").replace("‑", "-")
    return re.sub(r"\s+", " ", t)


# ------------------------------------------------------------------ blocked
def blocked_of(answer: fetch.Answer, page: dict | None = None) -> str:
    """'' when the answer may be read; else why the site refuses scripts: robots / refused / needs key / captcha /
    login. page: s2_probe.parse_html of the answer (parsed here for an HTML answer when not given)."""
    err = answer.error or ""
    if err.startswith("robots.txt"):
        return "robots: " + err
    if answer.status in REFUSING:
        if answer.status in (401, 403) and (s2_probe.NEEDS_KEY.search(answer.text[:20000]) if answer.body else False):
            return f"needs key: HTTP {answer.status}, the answer asks for a key"
        return f"refused: HTTP {answer.status}"
    if page is None:
        page = s2_probe.parse_html(answer.text, answer.final_url or answer.url) if answer.kind == "html" else {}
    mk = s2_probe.markers(answer, page, answer.url)
    if mk.get("challenge"):
        return "captcha: " + mk["challenge"]
    if mk.get("captcha_widget"):
        forms = s2_probe.forms_summary(page, {"max_forms": 99})
        if any(f["captcha"] and f["search_like"] for f in forms):
            return "captcha: the search form has a CAPTCHA"
        if page.get("text_chars", 0) < 1500:             # a near-empty page with a CAPTCHA is a gate, not results
            return "captcha: " + mk["captcha_widget"]
    if mk.get("login_wall"):
        return "login: " + mk["login_wall"]
    return ""


# ------------------------------------------------------------------ one search
class _Search:
    """The result being built, and the requests made for it."""

    def __init__(self, fetcher: fetch.Fetcher, scope: fetch.Scope, label: str):
        self.fx, self.scope, self.label = fetcher, scope, label
        self.res = {"ok": False, "records": [], "count": 0, "error": "", "blocked": "", "echo": False, "requests": 0,
                    "seconds": 0.0, "form_used": {}}

    def _count(self, a: fetch.Answer) -> None:
        local = a.error.startswith(("robots.txt", "another site", "request budget", "credentials", "not an http"))
        if a.status or not local:
            self.res["requests"] += 1

    def get(self, url: str, what: str = "", max_bytes: int | None = None) -> fetch.Answer:
        a = self.fx.get(url, self.scope, label=f"{self.label} {what}".strip(), max_bytes=max_bytes)
        self._count(a)
        return a

    def post(self, url: str, what: str = "", data=None, json_body=None) -> fetch.Answer:
        a = self.fx.post(url, self.scope, data=data, json_body=json_body, label=f"{self.label} {what}".strip())
        self._count(a)
        return a

    def check(self, a: fetch.Answer, page: dict | None = None, empty_ok=()) -> bool:
        """True when the answer can be read. Sets blocked or error otherwise."""
        b = blocked_of(a, page)
        if b:
            self.res["blocked"] = b
            self.res["error"] = self.res["error"] or b
            return False
        if a.status in empty_ok:
            return True
        if a.error:
            self.res["error"] = a.error
            return False
        if not a.ok:
            self.res["error"] = f"HTTP {a.status} from {a.final_url or a.url}"[:300]
            return False
        return True

    def add(self, rec: dict) -> None:
        if len(self.res["records"]) < MAX_RECORDS:
            self.res["records"].append(rec)


def run(spec_obj: dict, term: str, fetcher: fetch.Fetcher, scope: fetch.Scope, settings: dict) -> dict:
    """Run a spec object for one term. Never raises: a broken spec is an error in the result."""
    t0 = time.monotonic()
    kind = (spec_obj or {}).get("kind", "")
    s = _Search(fetcher, scope, f"spec {kind}")
    spec = (spec_obj or {}).get("spec") or {}
    runner = {"rest": _rest, "html": _html, "form": _form, "bulk": _bulk, "platform": _platform, "code": _code}.get(kind)
    try:
        if runner is None:
            s.res["error"] = f"unknown kind: {kind!r}"
        elif not isinstance(spec, dict):
            s.res["error"] = "spec is not an object"
        elif not str(term or "").strip():
            s.res["error"] = "empty search term"
        elif key_problems(spec_obj):
            s.res["blocked"] = key_problems(spec_obj)
        else:
            runner(spec, str(term).strip(), s, settings)
    except Exception as e:  # noqa: BLE001  a spec that breaks is a failed search, not a crash of the step
        s.res["ok"], s.res["error"] = False, f"{type(e).__name__}: {str(e)[:200]}"
    r = s.res
    if r["blocked"]:
        r["ok"] = False
    r["records"] = r["records"][:MAX_RECORDS]
    r["count"] = len(r["records"])
    r["seconds"] = round(time.monotonic() - t0, 2)
    return r


# ------------------------------------------------------------------ rest
SPEC_URL_KEYS = ("url", "link", "form_url", "from_page", "base", "api")


def _spec_urls(obj):
    """Every address in a spec (any kind), walked recursively."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in SPEC_URL_KEYS and isinstance(v, str):
                yield v
            else:
                yield from _spec_urls(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _spec_urls(v)


def _dict_keys(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _dict_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _dict_keys(v)


NESTED_QUANT = re.compile(r"\([^)]*[+*][^)]*\)\s*[+*{]")


def safe_pattern(pattern: str) -> str:
    """Why a model-written regex (bulk link_pattern) is not safe to run, or '': too long, nested quantifiers, broken."""
    if not isinstance(pattern, str) or len(pattern) > 200:
        return "link_pattern is not a string of at most 200 characters"
    if NESTED_QUANT.search(pattern):
        return "link_pattern has nested quantifiers (slow to match)"
    try:
        re.compile(pattern)
    except re.error as e:
        return f"link_pattern is not a valid regex ({e})"
    return ""


def key_problems(spec_obj: dict) -> str:
    """Why a spec of any kind needs a key or credentials, or '': auth, a {key} placeholder, a key-like query parameter
    in any address, a key-like name in a JSON body or form fields, credentials in an address, other headers."""
    kind, spec = (spec_obj or {}).get("kind"), (spec_obj or {}).get("spec") or {}
    if kind == "rest":
        why = needs_key(spec)
        if why:
            return why
    if spec.get("auth"):
        return "needs key: the spec asks for authentication"
    if kind != "code" and "{key}" in json.dumps(spec):
        return "needs key: the spec has a {key} placeholder"
    for u in _spec_urls(spec):
        try:
            s = urlsplit(u)
        except ValueError:
            continue
        if s.username or s.password:
            return "needs key: credentials in the address"
        for k, _ in parse_qsl(s.query, keep_blank_values=True):
            if KEY_PARAM.match(k):
                return f"needs key: the address has a '{k}' parameter"
    bodies = [rq.get("body") for rq in spec.get("requests") or [] if isinstance(rq, dict)] + [spec.get("fields")]
    for k in _dict_keys(bodies):
        if KEY_PARAM.match(k):
            return f"needs key: the request sends a '{k}' value"
    return ""


def needs_key(spec: dict) -> str:
    """Why a rest spec needs a key or credentials, or ''."""
    if spec.get("auth"):
        return "needs key: the spec asks for authentication"
    for rq in spec.get("requests") or []:
        if not isinstance(rq, dict):
            continue
        if rq.get("auth"):
            return "needs key: a request asks for authentication"
        for h in {**(spec.get("headers") or {}), **(rq.get("headers") or {})}:
            if h.lower() not in OK_HEADERS:
                return f"needs key: header {h} (only Accept and Content-Type are allowed)"
        url = str(rq.get("url") or "")
        if "{key}" in url or "{key}" in json.dumps(rq.get("body") or ""):
            return "needs key: the request has a {key} placeholder"
        try:
            u = urlsplit(url)
        except ValueError:
            continue
        if u.username or u.password:
            return "needs key: credentials in the address"
        for k, _ in parse_qsl(u.query, keep_blank_values=True):
            if KEY_PARAM.match(k):
                return f"needs key: the address has a '{k}' parameter"
    return ""


def xml_to_obj(el):
    tag = el.tag.split("}")[-1]
    kids = list(el)
    if not kids:
        v = (el.text or "").strip()
        attrs = {"@" + k.split("}")[-1]: a for k, a in el.attrib.items()}
        return tag, ({**attrs, "#text": v} if attrs else v)
    d = {"@" + k.split("}")[-1]: a for k, a in el.attrib.items()}
    for k in kids:
        t, v = xml_to_obj(k)
        if t in d:
            d[t] = d[t] if isinstance(d[t], list) else [d[t]]
            d[t].append(v)
        else:
            d[t] = v
    return tag, d


def parse_body(a: fetch.Answer, fmt: str):
    """(data, error). json, jsonp, xml, atom: an object; csv_scan: the text."""
    if fmt == "json":
        d = a.json()
        return (d, "") if d is not None or a.text.strip() == "null" else (None, "the answer is not JSON")
    if fmt == "jsonp":
        m = re.search(r"^[\s\w$.]*\((.*)\)[\s;]*$", a.text, re.S)
        try:
            return json.loads(m.group(1) if m else a.text), ""
        except ValueError:
            return None, "the answer is not JSON(P)"
    if fmt in ("xml", "atom"):
        try:
            root = ET.fromstring(a.body)
        except ET.ParseError as e:
            return None, f"the answer is not XML ({str(e)[:60]})"
        tag, obj = xml_to_obj(root)
        if fmt == "atom":
            entries = obj.get("entry", []) if isinstance(obj, dict) else []
            return {"entry": entries if isinstance(entries, list) else [entries]}, ""
        return {tag: obj}, ""
    if fmt == "csv_scan":
        return a.text, ""
    return None, f"format {fmt!r} is not supported"


def _rest(spec: dict, term: str, s: _Search, settings: dict) -> None:
    why = needs_key(spec)
    if why:
        s.res["blocked"], s.res["error"] = why, why
        return
    reqs = [rq for rq in spec.get("requests") or [] if isinstance(rq, dict)]
    if not reqs:
        s.res["error"] = "the spec has no requests"
        return
    words, oks, errors = words_of(term), 0, []
    for rq in reqs:
        raw = str(rq.get("url") or "") + json.dumps(rq.get("body") or "")
        other = OTHER_PH.search(raw)
        if other:
            errors.append(f"the request needs an identifier ({{{other.group(1)}}}), not a name")
            continue
        if rq.get("body_raw") is not None:
            errors.append("body_raw requests are not supported by govonboard")
            continue
        url = fill(str(rq.get("url") or ""), term, True)
        method = (rq.get("method") or "GET").upper()
        if method == "POST":
            body = fill(rq.get("body"), term, False) if rq.get("body") is not None else None
            a = s.post(url, rq.get("label", ""), json_body=body)
        elif method == "GET":
            a = s.get(url, rq.get("label", ""))
        else:
            errors.append(f"method {method} is not allowed")
            continue
        s.res["error"] = ""
        empty = tuple(rq.get("empty_status") or ())
        if not s.check(a, empty_ok=empty):
            if s.res["blocked"]:
                return                                  # a refusal stops the whole search
            errors.append(s.res["error"])
            continue
        if a.status in empty:
            oks += 1
            continue
        data, err = parse_body(a, rq.get("format", "json"))
        if err:
            errors.append(err)
            continue
        oks += 1
        if rq.get("format") == "csv_scan":
            _csv_scan(data, rq, words, url, s)
            continue
        items = None
        for path in str(rq.get("items", "")).split("|"):
            items = dig(data, path.strip())
            if items is not None:
                break
        items = [] if items is None else (items if isinstance(items, list) else [items])
        api = rq.get("match") == "api"
        for it in items:
            texts = list(walk_strings(it, 400))
            if not api and not any(has_words(t, words) for t in texts):
                continue
            title = first(it, rq.get("title", "")) or next((t for t in texts if has_words(t, words)), "")
            s.add(record(title, first(it, rq.get("id", "")), first(it, rq.get("date", "")),
                         fill_link(rq.get("link", ""), it), json.dumps(it, ensure_ascii=False)[:500]
                         if isinstance(it, (dict, list)) else it))
    s.res["ok"] = oks > 0
    s.res["error"] = "; ".join(dict.fromkeys(e for e in errors if e))[:500] if not oks or errors else ""


def _csv_scan(text: str, rq: dict, words: list[str], url: str, s: _Search) -> None:
    for row in csv.reader(io.StringIO(text)):
        if not any(has_words(c, words) for c in row):
            continue
        rec = {"row": row}
        title = first(rec, rq.get("title", "")) or next((c for c in row if has_words(c, words)), "")
        s.add(record(title, first(rec, rq.get("id", "")), first(rec, rq.get("date", "")),
                     fill_link(rq.get("link", ""), rec) or url, " | ".join(row)))


# ------------------------------------------------------------------ html and form result pages
def _window(text: str, start: int, rx: re.Pattern) -> str:
    """The text just before a position, the query written as <q>, digits out (result counts change)."""
    seg = rx.sub("<q>", text[max(0, start - 3 * ECHO_WIDTH): start])
    return re.sub(r"\s+", " ", re.sub(r"\d", "", seg)).strip().lower()[-ECHO_WIDTH:]


class _Control:
    """What a result page looks like for a random word: how often and where it repeats any query."""

    def __init__(self, html: str, word: str):
        text, _ = _fold_map(page_text(html))
        rx = re.compile(re.escape(word))
        self.count = len(rx.findall(text))
        self.contexts = {_window(text, m.start(), rx) for m in rx.finditer(text)} - {""}


def read_results(html: str, term: str, control: _Control, link: str, s: _Search) -> None:
    """Records from a result page: text windows around the term's mentions that are not the page's echo of the query
    nor a filter-list entry. Sets echo when the page shows nothing beyond the echo."""
    orig = page_text(html)
    text, pos = _fold_map(orig)
    rx = term_rx(term)
    hits = list(rx.finditer(text)) if rx else []
    real = [m for m in hits if _window(text, m.start(), rx) not in control.contexts
            and not FACET.match(text[m.end(): m.end() + 48])]
    seen = set()
    if len(hits) > control.count and real:
        for m in real:
            a = pos[max(0, m.start() - WINDOW)] if text else 0
            b = pos[min(len(pos) - 1, m.end() - 1 + WINDOW)] + 1 if pos else 0
            snip = orig[a:b].strip()
            if snip in seen:
                continue
            seen.add(snip)
            s.add(record(title=snip, link=link, text=snip))
    s.res["echo"] = control.count > 0 and not s.res["records"]
    s.res["ok"] = True


def _html(spec: dict, term: str, s: _Search, settings: dict) -> None:
    tpl = str(spec.get("url") or "")
    if not PH.search(tpl):
        s.res["error"] = "the search url has no {term}"
        return
    word = control_word()
    url_c = fill(tpl, word, True)
    a = s.get(url_c, "control")
    if not s.check(a):
        if not s.res["blocked"]:
            s.res["error"] = "control search failed: " + s.res["error"]
        return
    control = _Control(a.text, word)
    url = fill(tpl, term, True)
    a = s.get(url, "search")
    if not s.check(a):
        return
    read_results(a.text, term, control, a.final_url or url, s)


class Forms(HTMLParser):
    """Forms of a page with every field's value (hidden fields kept), submit buttons, and what makes a form unsafe."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self.cur, self.select = [], None, None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "form":
            self.cur = {"attrs": a, "fields": {}, "submits": [], "password": False, "file": False, "captcha": False,
                        "info": []}
            self.forms.append(self.cur)
            return
        if self.cur is None:
            return
        if CAPTCHA_CLASS.search(a.get("class", "")) or "data-sitekey" in a:
            self.cur["captcha"] = True
        name = a.get("name", "")
        if tag in ("input", "select", "textarea"):         # every field as s2_probe sees it, for is_search_form
            typ = (a.get("type") or "text").lower() if tag == "input" else tag
            self.cur["info"].append({"name": name or a.get("id", ""), "type": typ,
                                     "hint": a.get("placeholder") or a.get("aria-label") or a.get("title") or ""})
        if tag == "input":
            t = (a.get("type") or "text").lower()
            if t == "password":
                self.cur["password"] = True
            elif t == "file":
                self.cur["file"] = True
            if name and CAPTCHA_FIELD.search(name):
                self.cur["captcha"] = True
            if not name or t in ("button", "image", "reset", "file") or (t in ("checkbox", "radio") and "checked" not in a):
                return
            if t == "submit":
                self.cur["submits"].append((name, a.get("value", "")))
                return
            self.cur["fields"][name] = a.get("value", "")
        elif tag == "button" and name and (a.get("type") or "submit").lower() == "submit":
            self.cur["submits"].append((name, a.get("value", "")))
        elif tag == "select" and name:
            self.select = name
            self.cur["fields"].setdefault(name, "")
        elif tag == "option" and self.select:
            if "selected" in a or not self.cur["fields"].get(self.select):
                self.cur["fields"][self.select] = a.get("value", "")
        elif tag == "textarea" and name:
            self.cur["fields"][name] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None
        elif tag == "form":
            self.cur = None


def not_search_form(f: dict, spec_fields=None) -> str:
    """Why a form is not a search form, or '' (the rule of s2_probe.forms_summary): it needs a search-like field, a
    search-like action or "search" in its id/class/role, and no contact field (email, textarea, message, phone ...).
    Field names the spec sets count as contact fields too."""
    fields = [x for x in f["info"] if x["type"] not in ("hidden", "submit", "button", "image", "reset")]
    contact = [x["name"] or x["type"] for x in fields
               if x["type"] in ("email", "textarea") or s2_probe.CONTACT_FIELD.search(x["name"])]
    contact += [k for k in (spec_fields or {}) if s2_probe.CONTACT_FIELD.search(str(k))]
    if contact:
        return "a contact form (fields " + ", ".join(contact[:4]) + ")"
    a = f["attrs"]
    tag = f"{a.get('id', '')} {a.get('class', '')} {a.get('role', '')}"
    if (any(x["type"] == "search" or s2_probe.SEARCH_FIELD.search(x["name"]) or "search" in x["hint"].lower()
            for x in fields)
            or s2_probe.SEARCH_ACTION.search(urlsplit(a.get("action", "")).path) or "search" in tag.lower()):
        return ""
    return "no search field, search action or search id/class"


def pick(forms: list, how: dict, fields: dict):
    """The form the spec names (id, action_contains, index); else the first search form holding the spec's fields,
    else the first search form. Never falls back to a form that is not a search form."""
    if not forms:
        return None
    how = how or {}
    if "id" in how:
        return next((f for f in forms if f["attrs"].get("id") == how["id"]), None)
    if "action_contains" in how:
        return next((f for f in forms if how["action_contains"] in f["attrs"].get("action", "")), None)
    if "index" in how:
        i = how["index"]
        return forms[i] if isinstance(i, int) and 0 <= i < len(forms) else None
    names = set(fields or {})
    ok = [f for f in forms if not not_search_form(f, fields)]
    return next((f for f in ok if names and names <= set(f["fields"])), ok[0] if ok else None)


def _form(spec: dict, term: str, s: _Search, settings: dict) -> None:
    form_url = str(spec.get("form_url") or "")
    if not form_url:
        s.res["error"] = "the spec has no form_url"
        return
    a = s.get(form_url, "form page")
    if not s.check(a):
        return
    p = Forms()
    try:
        p.feed(a.text)
    except Exception:  # noqa: BLE001  a broken page: keep what was read
        pass
    how = spec.get("form") or {}
    f = pick(p.forms, how, spec.get("fields") or {})
    if f is None:
        named = isinstance(how, dict) and set(how) & {"id", "action_contains", "index"}
        s.res["error"] = ("form not found on the page" if not p.forms or named
                          else "not a search form: no form on the page is a search form")
        return
    if f["password"]:
        s.res["blocked"] = s.res["error"] = "login: the form has a password field"
        return
    if f["captcha"]:
        s.res["blocked"] = s.res["error"] = "captcha: the form has a CAPTCHA"
        return
    if f["file"]:
        s.res["error"] = "the form uploads a file: not submitted"
        return
    why = not_search_form(f, spec.get("fields") or {})
    if why:
        s.res["error"] = "not a search form: " + why
        return
    page_url = a.final_url or form_url
    action = urljoin(page_url, f["attrs"].get("action") or page_url).split("#")[0]
    method = (spec.get("method") or f["attrs"].get("method") or "post").lower()
    submit = spec.get("submit") or (dict(f["submits"][:1]) if f["submits"] else {})
    # the exact form and button, so the gate can write them into the live spec (govportal takes forms[0], no submit)
    s.res["form_used"] = {"index": next(i for i, x in enumerate(p.forms) if x is f), "submit": dict(submit)}

    def send(value: str, what: str) -> fetch.Answer:
        data = dict(f["fields"])
        for k, v in (spec.get("fields") or {}).items():
            data[k] = PH.sub(lambda m: value.upper() if m.group(1) == "TERM" else value, str(v))
        data.update(submit)
        if method == "get":
            u = action.split("?")[0] + "?" + urlencode(list(parse_qsl(urlsplit(action).query)) + list(data.items()))
            return s.get(u, what)
        return s.post(action, what, data=data)

    word = control_word()
    a = send(word, "control")
    if not s.check(a):
        if not s.res["blocked"]:
            s.res["error"] = "control search failed: " + s.res["error"]
        return
    control = _Control(a.text, word)
    a = send(term, "search")
    if not s.check(a):
        return
    link = (a.final_url or action) if method == "get" else form_url
    read_results(a.text, term, control, link, s)


# ------------------------------------------------------------------ bulk
def rows_csv(text: str, delim: str = ","):
    rd = csv.reader(io.StringIO(text), delimiter=delim)
    head = next(rd, None) or []
    for row in rd:
        yield dict(zip(head, row)) if head and len(head) >= len(row) else {f"col{i}": v for i, v in enumerate(row)}


def rows_json(data):
    items = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [data]) \
        if isinstance(data, dict) else []
    for it in items:
        yield it if isinstance(it, dict) else {"value": it}


def _files(spec: dict, s: _Search, errors: list) -> list:
    """The spec's files; {"from_page", "link_pattern"}: links on that page matching the pattern (at most 3)."""
    out = []
    for f in spec.get("files") or []:
        if not isinstance(f, dict):
            continue
        if "from_page" not in f:
            if f.get("url"):
                out.append(f)
            continue
        a = s.get(f["from_page"], "file list")
        if not s.check(a):
            if s.res["blocked"]:
                return []
            errors.append(f"{f['from_page']}: {s.res['error']}")
            continue
        links = []
        for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", a.text, re.I):
            u = urljoin(a.final_url or f["from_page"], unescape(href)).split("#")[0]
            if re.search(f.get("link_pattern") or r"\.(csv|tsv|json)(\?|$)", u, re.I) and u not in links:
                links.append(u)
        if not links:
            errors.append(f"{f['from_page']}: no link matches {f.get('link_pattern')!r}")
        keep = {k: v for k, v in f.items() if k not in ("from_page", "link_pattern", "max_links")}
        out += [{**keep, "url": u} for u in links[:MAX_FILES]]
    return out


def _bulk(spec: dict, term: str, s: _Search, settings: dict) -> None:
    cap = float((settings.get("spec_run") or {}).get("bulk_max_mb", 20))
    words, errors, read = words_of(term), [], 0
    for f in spec.get("files") or []:              # a model-written regex is checked before any request
        why = safe_pattern(f["link_pattern"]) if isinstance(f, dict) and f.get("link_pattern") else ""
        if why:
            s.res["error"] = why
            return
    for f in _files(spec, s, errors):
        if s.res["blocked"]:
            return
        url = f["url"]
        fmt = (f.get("format") or (re.search(r"\.(\w{3,4})(\?|$)", urlsplit(url).path + "?") or [None, ""])[1]).lower()
        if fmt not in ("csv", "tsv", "json"):
            errors.append(f"{url}: format {fmt or '?'} not supported by govonboard")
            continue
        mb = min(float(f.get("max_mb", cap)), cap)
        s.res["error"] = ""
        a = s.get(url, "file", max_bytes=int(mb * 1e6))
        if not s.check(a):
            if s.res["blocked"]:
                return
            errors.append(f"{url}: {s.res['error']}")
            continue
        if a.truncated:
            errors.append(f"{url}: bigger than {mb:g} MB, not read")
            continue
        text = a.text.lstrip("﻿")
        try:
            if fmt == "json":
                rows = rows_json(json.loads(text))
            else:
                rows = rows_csv(text, "\t" if fmt == "tsv" else ",")
            for row in rows:
                texts = list(walk_strings(row, 300))
                if not has_words(" ".join(texts), words):
                    continue
                title = next((t for t in texts if has_words(t, words)), "") or next((t for t in texts if t.strip()), "")
                keys = list(row) if isinstance(row, dict) else []
                rid = next((str(row[k]) for k in keys if ID_COL.search(str(k)) and str(row[k]).strip()), "")
                date = next((str(row[k]) for k in keys if DATE_COL.search(str(k)) and str(row[k]).strip()), "")
                s.add(record(title, rid, date, url, " | ".join(texts)))
            read += 1
        except (ValueError, csv.Error) as e:
            errors.append(f"{url}: {type(e).__name__}: {str(e)[:80]}")
    if not read and not errors:
        errors.append("the spec has no files")
    s.res["ok"] = read > 0
    s.res["error"] = "; ".join(errors)[:500]


# ------------------------------------------------------------------ platform
def _platform(spec: dict, term: str, s: _Search, settings: dict) -> None:
    name = (spec.get("platform") or "").lower()
    base = str(spec.get("base") or "").rstrip("/")
    host = fetch.host_of(base)
    if not host:
        s.res["error"] = "the spec has no base address"
        return
    q = quote(term, safe="")
    if name == "legistar":
        s.res["ok"], s.res["error"] = True, "platform search not by name"
        return
    n = int((settings.get("spec_run") or {}).get("platform_datasets", 3))
    if name == "arcgis_hub":
        a = s.get(f"{base}/api/search/v1/collections/dataset/items?q={q}", name)
        if not s.check(a):
            return
        d = a.json()
        items = d.get("features") if isinstance(d, dict) else None
        if not isinstance(items, list):
            s.res["error"] = "not an arcgis_hub answer (no list of data sets)"
            return
        for x in items:
            pr = x.get("properties") or {}
            link = pr.get("url") or next((ln.get("href") for ln in x.get("links") or []
                                          if isinstance(ln, dict) and ln.get("rel") in ("alternate", "self")), "")
            s.add(record(pr.get("title") or pr.get("name"), x.get("id") or pr.get("id"), pr.get("modified"),
                         link or (f"{base}/datasets/{x.get('id')}" if x.get("id") else ""), pr.get("description")))
        s.res["ok"] = True
        return
    if name not in ("socrata", "ckan", "ods"):
        s.res["error"] = f"unknown platform: {name!r}"
        return
    # Like govportal's connectors: rows inside the portal's data sets, not the names of data sets.
    datasets = {"socrata": _socrata_sets, "ckan": _ckan_sets, "ods": _ods_sets}[name](spec, base, host, term, s, n)
    if datasets is None:
        return
    words = words_of(term)
    for ds_id, ds_name, url, rows_of in datasets:
        a = s.get(url, f"{name} {ds_id}")
        if not s.check(a, empty_ok=(404,)) or a.status == 404:
            if s.res["blocked"]:
                return
            s.res["error"] = ""                  # one data set that fails (404, timeout) does not fail the search
            continue
        rows = rows_of(a.json())
        if not isinstance(rows, list):
            continue
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            vals = [str(v) for v in row.values() if isinstance(v, (str, int, float)) and str(v).strip()]
            title = next((v for v in vals if has_words(v, words)), "")
            if not title:                       # full-text search is fuzzy: keep a row only when a value names the term
                continue
            rid = row.get(":id") or row.get("_id") or hashlib.sha1(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()[:12]
            s.add(record(title, f"{ds_id}:{rid}", "",
                         _platform_link(name, base, ds_id), f"{ds_name}: " + " | ".join(vals[:12])))
    s.res["ok"] = True


NAME_COL = re.compile(r"vendor|payee|supplier|contractor|compan|business|corporat|entity|firm|organi[sz]ation|employer|"
                      r"recipient|grantee|awardee|licensee|applicant|owner|registrant|lobby|client|bidder|merchant|"
                      r"\bdba\b|doing_business|legal_?name|name_of|seller|manufacturer|sponsor|payer|dealer|provider|"
                      r"respondent|defendant|plaintiff|party|filer", re.I)      # the same words as govportal's socrata.py
SUBJECT = re.compile(r"payment|vendor|contract|procure|purchas|spend|expend|checkbook|grant|award|licen[cs]|business|"
                     r"corporat|entit|registr|lobby|campaign|contribut|tax|incentive|subsid|bid|solicit|permit|"
                     r"inspection|violation|enforcement|complaint|lawsuit|settlement|warn|layoff", re.I)


def _platform_link(name: str, base: str, ds_id: str) -> str:
    return {"socrata": f"{base}/d/{ds_id}", "ckan": f"{base}/dataset/{ds_id}", "ods": f"{base}/explore/dataset/{ds_id}/"}[name]


def _ranked(sets: list) -> list:
    """Data sets with an organisation-name column first, then subject words (govportal's rank)."""
    scored = []
    for ds_id, ds_name, cols, about in sets:
        ncol = len(NAME_COL.findall(" ".join(map(str, cols))))
        if ncol:
            scored.append((-(ncol * 3 + len(SUBJECT.findall(f"{ds_name} {about}")) * 2), ds_id, ds_name))
    return [(i, nm) for _, i, nm in sorted(scored)]


def _socrata_sets(spec, base, host, term, s, n):
    a = s.get(f"{base}/api/catalog/v1?domains={host}&search_context={host}&only=datasets&limit=100", "socrata catalog")
    if not s.check(a):
        return None
    res = (a.json() or {}).get("results") if isinstance(a.json(), dict) else None
    if not isinstance(res, list):
        s.res["error"] = "not a socrata answer (no list of data sets)"
        return None
    sets = [((x.get("resource") or {}).get("id"), (x.get("resource") or {}).get("name", ""),
             ((x.get("resource") or {}).get("columns_field_name") or []) + ((x.get("resource") or {}).get("columns_name") or []),
             f"{(x.get('classification') or {}).get('domain_category') or ''} {((x.get('resource') or {}).get('description') or '')[:300]}")
            for x in res if (x.get("resource") or {}).get("id")]
    q = quote(term, safe="")
    return [(i, nm, f"{base}/resource/{i}.json?$q={q}&$limit=200", lambda d: d) for i, nm in _ranked(sets)[:n]]


def _ckan_sets(spec, base, host, term, s, n):
    api = str(spec.get("api") or base + "/api/3/action").rstrip("/")
    a = s.get(f"{api}/package_search?q={quote(chr(34) + term + chr(34), safe='')}&rows=50", "ckan package_search")
    if not s.check(a):
        return None
    d = a.json()
    if not isinstance(d, dict) or d.get("success") is not True:
        s.res["error"] = "not a ckan answer (success is not true)"
        return None
    for p in (d.get("result") or {}).get("results") or []:     # data sets that name the company: records too (govportal)
        if has_words(f"{p.get('title', '')} {p.get('notes', '')}", words_of(term)):
            s.add(record(p.get("title") or p.get("name"), p.get("name") or p.get("id"), p.get("metadata_modified"),
                         f"{base}/dataset/{p.get('name')}", p.get("notes")))
    a = s.get(f"{api}/package_search?q={quote('vendor OR contract OR payment OR business OR licence OR license', safe='')}"
              f"&rows=50", "ckan catalog")
    pk = (a.json() or {}).get("result", {}).get("results", []) if s.check(a) and isinstance(a.json(), dict) else []
    sets = [(r["id"], f"{p.get('title', '')} / {r.get('name') or ''}", [p.get("title", ""), r.get("name") or "",
             r.get("description") or "", "business vendor"], p.get("notes") or "")   # the catalog query chose them by subject
            for p in pk for r in p.get("resources") or [] if r.get("datastore_active") and r.get("id")]
    q = quote(term, safe="")
    return [(i, nm, f"{api}/datastore_search?resource_id={i}&q={q}&limit=100",
             lambda d: ((d or {}).get("result") or {}).get("records") if isinstance(d, dict) else None)
            for i, nm in _ranked(sets)[:n]]


def _ods_sets(spec, base, host, term, s, n):
    a = s.get(f"{base}/api/explore/v2.1/catalog/datasets?limit=100", "ods catalog")
    if not s.check(a):
        return None
    res = a.json().get("results") if isinstance(a.json(), dict) else None
    if not isinstance(res, list):
        s.res["error"] = "not an ods answer (no list of data sets)"
        return None
    sets = [(x.get("dataset_id"), ((x.get("metas") or {}).get("default") or {}).get("title", ""),
             [f.get("name", "") + " " + str(f.get("label", "")) for f in x.get("fields") or []],
             str(((x.get("metas") or {}).get("default") or {}).get("description") or "")[:300])
            for x in res if x.get("dataset_id")]
    where = quote(f'search(*,{json.dumps(term)})', safe="")
    return [(i, nm, f"{base}/api/explore/v2.1/catalog/datasets/{i}/records?where={where}&limit=100",
             lambda d: d.get("results") if isinstance(d, dict) else None) for i, nm in _ranked(sets)[:n]]


# ------------------------------------------------------------------ code
def _code(spec: dict, term: str, s: _Search, settings: dict) -> None:
    code = spec.get("code")
    if not isinstance(code, str) or not code.strip():
        s.res["error"] = "the spec has no code"
        return
    cs = settings.get("code") or {}
    r = sandbox.run(code, term, s.fx, s.scope, post_ok=spec.get("post_ok") or [], max_fetches=cs.get("max_fetches", 6),
                    timeout=cs.get("timeout_seconds", 90), cpu=cs.get("cpu_seconds", 15),
                    mem=cs.get("memory_mb", 768) * 2**20)
    fetches = r.get("fetches") or []
    s.res["requests"] = sum(1 for x in fetches if "status" in x)          # refused ones never reached fetch.py
    if r.get("blocked"):
        s.res["blocked"] = "captcha: " + r["blocked"]
    else:                                   # a refusal or robots.txt seen by the code also blocks: strict, as elsewhere
        for x in fetches:
            if x.get("status") in REFUSING:
                s.res["blocked"] = f"refused: HTTP {x['status']} (fetched by the code)"
                break
            if str(x.get("error") or "").startswith("robots.txt"):
                s.res["blocked"] = "robots: " + x["error"]
                break
    s.res["error"] = s.res["blocked"] or r.get("error") or ""
    if s.res["blocked"]:
        return
    for row in r.get("rows") or []:
        if not isinstance(row, dict):
            continue
        rest = {k: v for k, v in row.items() if k not in ("name", "url", "id", "date")}
        s.add(record(row.get("name"), row.get("id"), row.get("date"), row.get("url"),
                     " | ".join(f"{k}: {v}" for k, v in rest.items())))
    s.res["ok"] = bool(r.get("ok"))

"""Step 4, the tests: code runs a spec against the live site and decides whether it works (PLAN.md section 6). No model.

    run(site, try_no, spec_obj, ev, fetcher, settings, terms=None)
        -> {"passed", "tests": {"T1".."T7": {"ok": True | False | None, "why"}}, "terms", "samples", "requests", "blocked",
            "form_used"}
        file: 4_tests/<site>.try<N>.json (the result, every search made and the request log)

    T1 format       the spec fits its kind: required fields, {term} where needed, every address in the site's scope,
                    no auth or key (spec_run.key_problems, any kind), a safe bulk link_pattern (spec_run.safe_pattern)
    T2 round trip   a real name from the site (terms, else the spec's test_terms, else a record title from a search for
                    a broad word) is searched; a record whose title holds that name comes back
    T3 known        names listed for this host in settings tests.panel are found; None ("n/a") when none are listed
    T4 fake word    a made-up name (tests.fake_term) finds nothing; a page that only repeats the query counts as nothing
    T5 stable       the T2 search again, without the disk cache, gives the same record ids; records without ids are
                    compared by a short key (see _stable_key): the name searched and 40 letters on each side, digits,
                    spaces and punctuation out, so changing text further away on a result page does not fail T5
    T6 polite       nothing blocked, no 403/429 (or other refusal), no robots.txt stop, within the request budget
    T7 fields       title filled on >= 80% of the records, id or link on >= 80% (date only reported), and the records
                    that hold the name searched hold it in the title

passed = T1, T2, T4, T5, T6, T7 ok and T3 not False. A blocked answer anywhere (robots, refusal, CAPTCHA, login,
needs key) stops the tests at once: passed False, blocked set, the tests not run are None. Nothing is retried.
form_used is the form a form search really used ({"index", "submit"}, from the T2 search; {} when none), so the gate
can write it into the live spec.
"""
from __future__ import annotations

import copy
import json
import re

from .. import core, fetch, sandbox, spec_run

KINDS = ("rest", "html", "form", "bulk", "platform", "code")
REST_FORMATS = ("json", "xml", "csv_scan", "jsonp", "atom")
BULK_FORMATS = ("csv", "tsv", "json")
PLATFORMS = ("socrata", "ckan", "ods", "legistar", "arcgis_hub")
BROAD = ["services", "construction", "inc", "llc", "company"]
FAKE = "Zqvx Holdings 4417"
NAMES = ("T1", "T2", "T3", "T4", "T5", "T6", "T7")
NEEDED = ("T1", "T2", "T4", "T5", "T6", "T7")


def _ts(settings: dict) -> dict:
    return settings.get("tests") or {}


def _t(ok, why: str = "") -> dict:
    return {"ok": ok, "why": why}


def _host(ev: dict, spec_obj: dict) -> str:
    """The site's host: the probe's, else the spec's first host, else the host of the spec's first address."""
    h = (ev or {}).get("host") or fetch.host_of((ev or {}).get("final_url") or (ev or {}).get("url") or "")
    if h:
        return h
    hosts = [x for x in (spec_obj or {}).get("hosts") or [] if isinstance(x, str) and x]
    if hosts:
        return hosts[0].lower()
    urls = _urls((spec_obj or {}).get("kind", ""), (spec_obj or {}).get("spec") or {})
    return fetch.host_of(urls[0]) if urls else ""


def _urls(kind: str, spec: dict) -> list[str]:
    """Every address a spec names (with {term} still in), for the scope check."""
    if not isinstance(spec, dict):
        return []
    out = []
    if kind == "rest":
        out = [rq.get("url") for rq in spec.get("requests") or [] if isinstance(rq, dict)]
    elif kind == "html":
        out = [spec.get("url")]
    elif kind == "form":
        out = [spec.get("form_url")]
    elif kind == "bulk":
        for f in spec.get("files") or []:
            if isinstance(f, dict):
                out += [f.get("url"), f.get("from_page")]
    elif kind == "platform":
        out = [spec.get("base"), spec.get("api")]
    elif kind == "code":
        out = list(spec.get("post_ok") or [])
    return [str(u) for u in out if u]


def _has_auth(obj) -> bool:
    if isinstance(obj, dict):
        return any(str(k).lower() in ("auth", "authentication", "api_key", "apikey") and v for k, v in obj.items()) \
            or any(_has_auth(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_auth(v) for v in obj)
    return False


def check_format(spec_obj: dict, scope: fetch.Scope) -> tuple[list[str], str]:
    """T1: (problems, needs-key reason). [] and '' = the spec fits its kind."""
    if not isinstance(spec_obj, dict):
        return ["the spec object is not an object"], ""
    kind, spec = spec_obj.get("kind"), spec_obj.get("spec")
    if kind not in KINDS:
        return [f"unknown kind {kind!r}"], ""
    if not isinstance(spec, dict):
        return ["spec is not an object"], ""
    p = []
    key = spec_run.key_problems(spec_obj)
    if not key and _has_auth(spec):
        key = "needs key: the spec asks for authentication"
    if key:
        p.append(key)
    if kind == "rest":
        reqs = spec.get("requests")
        if not isinstance(reqs, list) or not reqs or not all(isinstance(rq, dict) for rq in reqs):
            p.append("rest: requests must be a non-empty list of objects")
            reqs = []
        for i, rq in enumerate(reqs):
            url, body = str(rq.get("url") or ""), json.dumps(rq.get("body") or "")
            if not url:
                p.append(f"rest request {i}: no url")
            if not spec_run.PH.search(url + body):
                p.append(f"rest request {i}: no {{term}} in the url or body")
            if spec_run.OTHER_PH.search(url + body):
                p.append(f"rest request {i}: needs an identifier, not a name")
            if (rq.get("method") or "GET").upper() not in ("GET", "POST"):
                p.append(f"rest request {i}: method {rq.get('method')!r} (GET or POST only)")
            if rq.get("format", "json") not in REST_FORMATS:
                p.append(f"rest request {i}: format {rq.get('format')!r} not supported")
            if rq.get("body_raw") is not None:
                p.append(f"rest request {i}: body_raw is not supported")
            if not isinstance(rq.get("items", ""), str):
                p.append(f"rest request {i}: items must be a dot path")
    elif kind == "html":
        if not spec_run.PH.search(str(spec.get("url") or "")):
            p.append("html: the url has no {term}")
    elif kind == "form":
        if not spec.get("form_url"):
            p.append("form: no form_url")
        fields = spec.get("fields")
        if not isinstance(fields, dict) or not fields:
            p.append("form: fields must be a non-empty object")
        elif not any(spec_run.PH.search(str(v)) for v in fields.values()):
            p.append("form: no field takes {term}")
        if str(spec.get("method") or "post").lower() not in ("post", "get"):
            p.append(f"form: method {spec.get('method')!r} (post or get only)")
        if spec.get("form") is not None and not isinstance(spec.get("form"), dict):
            p.append("form: 'form' must be an object (id, action_contains or index)")
    elif kind == "bulk":
        files = spec.get("files")
        if not isinstance(files, list) or not files or not all(isinstance(f, dict) for f in files):
            p.append("bulk: files must be a non-empty list of objects")
            files = []
        for i, f in enumerate(files):
            if not f.get("url") and not (f.get("from_page") and f.get("link_pattern")):
                p.append(f"bulk file {i}: needs url, or from_page with link_pattern")
            if f.get("link_pattern"):
                why = spec_run.safe_pattern(f["link_pattern"])
                if why:
                    p.append(f"bulk file {i}: {why}")
            fmt = str(f.get("format") or "").lower()
            if fmt and fmt not in BULK_FORMATS:
                p.append(f"bulk file {i}: format {fmt} not supported by govonboard")
    elif kind == "platform":
        if str(spec.get("platform") or "").lower() not in PLATFORMS:
            p.append(f"platform: unknown platform {spec.get('platform')!r}")
        if not fetch.host_of(str(spec.get("base") or "")):
            p.append("platform: no base address")
    elif kind == "code":
        p += ["code: " + x for x in sandbox.check(spec.get("code"))]
        if not isinstance(spec.get("post_ok", []), list):
            p.append("code: post_ok must be a list")
    for u in _urls(kind, spec):
        if not re.match(r"https?://", u, re.I):
            p.append(f"not an http(s) address: {u[:80]}")
        elif not scope.allows(u):
            p.append(f"another site: {fetch.host_of(u)} (the site is {scope.host})")
    for h in spec_obj.get("hosts") or []:
        if not isinstance(h, str) or not scope.allows("https://" + h + "/"):
            p.append(f"host {h!r} is not the site's")
    return list(dict.fromkeys(p)), key


def _holds(title: str, term: str) -> bool:
    """The title holds the name: its words in order (case, accents and punctuation folded)."""
    rx = spec_run.term_rx(term)
    return bool(rx and rx.search(spec_run.fold(title)))


SIDE = 40                    # T5: letters kept on each side of the name in a record without an id


def _letters(text: str) -> str:
    """Folded letters only: digits, spaces and punctuation out (counts, dates and layout change between visits)."""
    return re.sub(r"[\W\d_]+", "", spec_run.fold(text))


def _stable_key(title: str, term: str) -> str:
    """T5 key of a record without an id. On html/form pages the title is a 320-character text window around a
    mention, and text near its edges can change between two visits. So the key is the matched phrase plus 40 folded
    letters on each side (digits, spaces, punctuation out), taken around the first mention in the window (the window
    starts at a fixed distance before its mention, so the same one is found both times). A title without the name
    (a rest record) is keyed by all its letters."""
    t = spec_run.fold(title)
    rx = spec_run.term_rx(term) if term else None
    m = rx.search(t) if rx else None
    if not m:
        return _letters(t)
    return _letters(t[:m.start()])[-SIDE:] + "<" + _letters(m.group()) + ">" + _letters(t[m.end():])[:SIDE]


def _ids(r: dict, term: str = "") -> list[str]:
    recs = r.get("records") or []
    if any(x["id"] for x in recs):
        return sorted(x["id"] for x in recs)
    return sorted(_stable_key(x["title"], term) for x in recs)


def _fresh(fetcher):
    """The same fetcher (shared robots.txt, rate limit, request log) that does not read the disk cache, so a second
    search really asks the site again."""
    f = copy.copy(fetcher)
    if hasattr(f, "use_cache"):
        f.use_cache = False
    return f


class _Runner:
    """Runs searches for the tests; stops everything at the first blocked answer."""

    def __init__(self, spec_obj, fetcher, scope, settings):
        self.spec_obj, self.fx, self.scope, self.settings = spec_obj, fetcher, scope, settings
        self.searches, self.blocked = [], ""
        self.form_used = {}

    def search(self, test: str, term: str, fresh: bool = False) -> dict:
        r = spec_run.run(self.spec_obj, term, _fresh(self.fx) if fresh else self.fx, self.scope, self.settings)
        self.searches.append({"test": test, "term": term, "fresh": fresh,
                              **{k: r[k] for k in ("ok", "count", "error", "blocked", "echo", "requests", "seconds")},
                              "titles": [x["title"][:120] for x in r["records"][:3]]})
        if r["blocked"] and not self.blocked:
            self.blocked = r["blocked"]
        # the form a form search really used; T2 stops at the search that found the name, so the last T2 one counts
        used = r.get("form_used")
        if test == "T2" and isinstance(used, dict) and used:
            self.form_used = dict(used)
        return r


def _names_from(r: dict, broad: str, n: int) -> list[str]:
    """Record titles that look like a name (short, has letters), for T2 when the spec gave no test terms."""
    out = []
    for x in r.get("records") or []:
        t = x["title"].strip()
        if 4 <= len(t) <= 80 and re.search(r"[^\W\d_]{2}", t) and spec_run.fold(t) != spec_run.fold(broad) and t not in out:
            out.append(t)
        if len(out) >= n:
            break
    return out


def _fields(recs: list, term: str, share: float) -> dict:
    """T7 on the records of the T2 search (and the broad search when there was one)."""
    if not recs:
        return _t(False, "no records to check")
    n = len(recs)
    title = sum(1 for x in recs if x["title"]) / n
    idl = sum(1 for x in recs if x["id"] or x["link"]) / n
    date = sum(1 for x in recs if x["date"]) / n
    nums = f"title {title:.0%}, id or link {idl:.0%}, date {date:.0%} of {n} records"
    probs = []
    if title < share:
        probs.append(f"title filled on {title:.0%} (needs {share:.0%})")
    if idl < share:
        probs.append(f"id or link filled on {idl:.0%} (needs {share:.0%})")
    if term:
        words = spec_run.words_of(term)
        hits = [x for x in recs if spec_run.has_words(x["title"] + " " + x["text"], words)]
        if not hits:
            probs.append(f"no record holds {term!r}")
        else:
            named = sum(1 for x in hits if spec_run.has_words(x["title"], words)) / len(hits)
            nums += f"; {named:.0%} of the {len(hits)} records holding the name have it in the title"
            if named < share:
                probs.append(f"the name searched is in the title of only {named:.0%} of the records holding it "
                             "(wrong title field?)")
    return _t(not probs, "; ".join(probs) + (" (" + nums + ")" if probs else "") if probs else nums)


def run(site: str, try_no: int, spec_obj: dict, ev: dict, fetcher: fetch.Fetcher, settings: dict, terms=None) -> dict:
    """Run T1-T7 for one spec in its own Scope and write 4_tests/<site>.try<N>.json. Never raises for a bad spec."""
    ts = _ts(settings)
    share = float(ts.get("min_share", 0.8))
    host = _host(ev, spec_obj)
    scope = fetch.Scope(host or "invalid.invalid", max_requests=int(ts.get("max_requests", 40)))
    tests = {n: _t(None, "not run") for n in NAMES}
    out = {"passed": False, "tests": tests, "terms": [], "samples": [], "requests": 0, "blocked": "", "form_used": {}}
    rn = _Runner(spec_obj, fetcher, scope, settings)
    t2_recs, broad_recs, t2_term = [], [], ""

    def stop() -> bool:
        """After a blocked answer nothing more is asked of the site."""
        if rn.blocked:
            for n in NAMES:
                if tests[n]["ok"] is None and tests[n]["why"] == "not run":
                    tests[n] = _t(None, "not run: blocked")
        return bool(rn.blocked)

    # T1 format, before any request
    probs, key = check_format(spec_obj, scope)
    if not host:
        probs.insert(0, "no host for the site")
    tests["T1"] = _t(not probs, "; ".join(probs)[:600] if probs else f"fits kind {spec_obj.get('kind')}")
    if key:
        rn.blocked = key
    if probs:
        for n in NAMES[1:]:
            tests[n] = _t(None, "not run: the spec failed T1")
        if key:
            tests["T6"] = _t(False, key)
        return _finish(site, try_no, spec_obj, out, rn, scope, [], [])

    # T2 round trip: the terms given, else the spec's test terms, else names from a broad search
    max_terms = int(ts.get("max_terms", 3))
    cands = [str(x).strip() for x in (terms if terms else (spec_obj.get("test_terms") or [])) if str(x or "").strip()]
    source = "given terms" if terms else "the spec's test_terms"
    if not cands:
        source = "a broad search"
        for b in ts.get("broad_terms") or BROAD:
            r = rn.search("T2 broad", b)
            if stop():
                break
            cands = _names_from(r, b, max_terms)
            if cands:
                broad_recs = r["records"]
                source = f"titles from a search for {b!r}"
                break
    first_r = None
    if not rn.blocked:
        for term in cands[:max_terms]:
            r = rn.search("T2", term)
            if stop():
                break
            first_r = first_r or (term, r)
            if any(_holds(x["title"], term) for x in r["records"]):
                t2_term, t2_recs = term, r["records"]
                break
        if not rn.blocked:
            if t2_term:
                tests["T2"] = _t(True, f"{t2_term!r} (from {source}) found a record with that title")
            elif not cands:
                tests["T2"] = _t(False, "no test term: no test_terms and no name-like title from a broad search")
            else:
                term, r = first_r
                tests["T2"] = _t(False, f"no record title holds the name searched ({', '.join(map(repr, cands[:max_terms]))}"
                                        f", from {source}); {term!r}: {r['count']} records"
                                 + (f", error {r['error']}" if r["error"] else ""))
                t2_recs = r["records"]
    out["terms"] = ([t2_term] if t2_term else []) + [c for c in cands[:max_terms] if c != t2_term]

    # T4 fake word
    if not stop():
        fake = str(ts.get("fake_term") or FAKE)
        r = rn.search("T4", fake)
        if not stop():
            if not r["ok"]:
                tests["T4"] = _t(False, f"the search for {fake!r} failed: {r['error']}")
            elif r["count"]:
                tests["T4"] = _t(False, f"{fake!r} found {r['count']} records (the page repeats the query or the search "
                                        f"matches anything): {r['records'][0]['title'][:80]!r}")
            else:
                tests["T4"] = _t(True, f"{fake!r} found nothing" + (" (the page only repeats the query)" if r["echo"] else ""))

    # T5 stable: the T2 search again, from the site itself
    if not stop():
        term = t2_term or (first_r[0] if first_r else "")
        if not term or not t2_recs:
            tests["T5"] = _t(False, "no search with records to repeat")
        else:
            r = rn.search("T5", term, fresh=True)
            if not stop():
                a, b = _ids({"records": t2_recs}, term), _ids(r, term)
                what = "ids" if any(x["id"] for x in t2_recs) else "titles (the name and 40 letters around it)"
                if not r["ok"]:
                    tests["T5"] = _t(False, f"the second search failed: {r['error']}")
                elif a == b:
                    tests["T5"] = _t(True, f"the same {len(a)} record {what} twice")
                else:
                    diff = len(set(a) ^ set(b))
                    tests["T5"] = _t(False, f"record {what} changed between two searches for {term!r} "
                                            f"({len(a)} then {len(b)} records, {diff} differ)")

    # T3 known companies, only where the panel lists names for this host
    if not stop():
        panel = ts.get("panel") or {}
        names = next((panel[k] for k in (host, fetch.twin(host), site) if panel.get(k)), [])
        if not names:
            tests["T3"] = _t(None, "n/a: no panel names for this host")
        else:
            missing = []
            for name in names[:3]:
                r = rn.search("T3", str(name))
                if stop():
                    break
                if not any(_holds(x["title"], str(name)) for x in r["records"]):
                    missing.append(str(name))
            if not rn.blocked:
                tests["T3"] = _t(not missing, f"not found: {', '.join(missing)}" if missing
                                 else f"found {len(names[:3])} panel names")

    # T6 polite: the request log of this scope
    refused = [x for x in scope.log if x.get("status") in spec_run.REFUSING]
    robots = [x for x in scope.log if str(x.get("error", "")).startswith("robots.txt")]
    budget = [x for x in scope.log if str(x.get("error", "")).startswith("request budget")]
    probs = []
    if rn.blocked:
        probs.append("blocked: " + rn.blocked)
    if refused:
        probs.append(f"HTTP {refused[0]['status']} from {refused[0]['url'][:120]}")
    if robots:
        probs.append("robots.txt refused " + robots[0]["url"][:120])
    if budget:
        probs.append(f"request budget reached ({scope.max})")
    tests["T6"] = _t(not probs, "; ".join(probs) if probs else f"{scope.used} of {scope.max} requests, nothing refused")

    # T7 fields
    if not rn.blocked:
        tests["T7"] = _fields(t2_recs + broad_recs, t2_term or (first_r[0] if first_r else ""), share)
    else:
        stop()
    return _finish(site, try_no, spec_obj, out, rn, scope, t2_recs, broad_recs, t2_term)


def _finish(site, try_no, spec_obj, out, rn, scope, t2_recs, broad_recs, t2_term="") -> dict:
    tests = out["tests"]
    out["blocked"] = rn.blocked
    out["form_used"] = dict(rn.form_used)
    out["passed"] = (not rn.blocked and all(tests[n]["ok"] is True for n in NEEDED) and tests["T3"]["ok"] is not False)
    hits = [x for x in t2_recs if t2_term and _holds(x["title"], t2_term)]
    seen, samples = set(), []
    for x in hits + t2_recs + broad_recs:
        k = (x["title"], x["id"], x["link"])
        if k not in seen:
            seen.add(k)
            samples.append(x)
        if len(samples) >= 10:
            break
    out["samples"] = samples
    out["requests"] = scope.used
    sp = spec_obj if isinstance(spec_obj, dict) else {}
    core.write_json(core.folder("4_tests") / f"{site}.try{try_no}.json",
                    {"site": site, "try": try_no, "at": core.now(), "kind": sp.get("kind"), "from": sp.get("from"),
                     **out, "spec": spec_obj, "searches": rn.searches,
                     "scope": {"host": scope.host, "max_requests": scope.max, "used": scope.used}, "log": scope.log})
    return out

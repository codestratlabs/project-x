"""Offline checks for stages/s4_tests.py (no internet, no model): a good spec passes T1-T7, and specs that fail each
test fail it (bad format T1, no round trip T2, a missing panel name T3, an echo page T4, unstable ids T5, a 403 T6 with
blocked set, empty titles T7), against a stand-in server. Also: needs key and an unsafe link_pattern for every kind
(T1), result pages whose text changes away from the name stay stable (T5), and form_used comes back from the T2 search.

    python govonboard/tests/test_s4_tests.py
"""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ["GOVONBOARD_DIR"] = tempfile.mkdtemp(prefix="govonboard_s4_tests_test_")      # never the real data folder
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govonboard import core, fetch, spec_run  # noqa: E402
from govonboard.stages import s4_tests  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ a stand-in web server
NAMES = ["Acme Builders Ltd", "Acme Holdings", "Beta Services Pty", "Gamma Construction", "Société Générale Services"]
H = "text/html; charset=utf-8"


def matches(q):
    q = spec_run.fold(q)
    words = q.split()
    return [(i, n) for i, n in enumerate(NAMES) if words and all(w in spec_run.fold(n) for w in words)]


def results_page(q, rows, extra="", after=""):
    lis = "".join(f"<tr><td><a href='/rec/{i}'>{n}</a></td><td>Licence L-{i}</td></tr>" for i, n in rows)
    return (f"<html><head><title>Results for {q}</title></head><body><h1>Search results for: {q}</h1>{extra}"
            f"<p>{len(rows)} records found</p><table>{lis}</table>{after}"
            f"<p>{'Footer text about the register and its many records. ' * 40}</p></body></html>")


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status, ctype, body):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}.get("q", "")
        js = "application/json"
        if u.path == "/robots.txt":
            return self._reply(200, "text/plain", "User-agent: *\nDisallow: /private\n")
        if u.path == "/api/search":                                   # a good API
            rows = [{"legalName": n, "number": f"L-{i}", "registered": f"2020-0{i + 1}-01"} for i, n in matches(q)]
            return self._reply(200, js, json.dumps({"data": {"items": rows}}))
        if u.path == "/api/unstable":                                 # new ids on every call
            rows = [{"legalName": n, "number": f"R-{random.randrange(10**9)}"} for _, n in matches(q)]
            return self._reply(200, js, json.dumps({"data": {"items": rows}}))
        if u.path == "/api/sparse":                                   # one named record, then rows without names
            rows = [{"legalName": n, "number": f"L-{i}"} for i, n in matches(q)]
            rows += [{"number": f"X-{i}"} for i in range(5)] if rows else []
            return self._reply(200, js, json.dumps({"data": {"items": rows}}))
        if u.path == "/api/refused":
            return self._reply(403, js, '{"error": "forbidden"}')
        if u.path == "/search":
            return self._reply(200, H, results_page(q, matches(q)))
        if u.path == "/changing-search":        # text that changes on every visit, more than 40 letters after the name
            word = "".join(random.choice("abcdefghij") for _ in range(10))
            after = f"<p>Results are refreshed every night from the register office. Served by {word} now</p>"
            return self._reply(200, H, results_page(q, matches(q), after=after))
        if u.path == "/form":
            return self._reply(200, H, "<html><body><form action='/search' method='get'><input name='q'>"
                                       "<input type='submit' name='go' value='Search'></form></body></html>")
        if u.path == "/echo-search":            # for a query of several words it repeats each word: a hidden echo
            words = q.split()
            extra = f"<p>Also showing matches for each word: {', '.join(words)}</p>" if len(words) > 1 else ""
            return self._reply(200, H, results_page(q, matches(q), extra))
        self._reply(404, H, "no page")

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"

ST = core.load_settings()
ST["http"].update(per_host_interval=0, retries=0, connect_timeout=2, read_timeout=5)
FX = fetch.Fetcher(ST, core.ROOT / "cache", use_cache=False)
FX.backoff = 0.0
EV = {"host": "127.0.0.1", "url": BASE + "/", "final_url": BASE + "/"}
KEYS = {"passed", "tests", "terms", "samples", "requests", "blocked", "form_used"}


def rest(path, title="legalName", test_terms=("Acme Builders Ltd",), match=None):
    rq = {"url": BASE + path + "?q={term}", "items": "data.items", "title": title, "id": "number",
          "date": "registered", "link": BASE + "/rec/{number}"}
    if match:
        rq["match"] = match
    return {"site": "test", "kind": "rest", "title": "t", "hosts": ["127.0.0.1"], "spec": {"requests": [rq]},
            "from": "recipe:test", "test_terms": list(test_terms), "created": core.now()}


def go(spec_obj, site="test", try_no=1, settings=None, fetcher=None, **kw):
    return s4_tests.run(site, try_no, spec_obj, EV, fetcher or FX, settings or ST, **kw)


def shape_ok(t):
    return (set(t) == KEYS and set(t["tests"]) == set(s4_tests.NAMES) and isinstance(t["passed"], bool)
            and all(set(x) == {"ok", "why"} and x["ok"] in (True, False, None) and isinstance(x["why"], str)
                    for x in t["tests"].values())
            and isinstance(t["samples"], list) and len(t["samples"]) <= 10 and isinstance(t["requests"], int)
            and isinstance(t["blocked"], str) and isinstance(t["terms"], list) and isinstance(t["form_used"], dict))


ALL = []


def G(*a, **kw):
    t = go(*a, **kw)
    ALL.append(t)
    return t


def oks(t):
    return {n: x["ok"] for n, x in t["tests"].items()}


# ------------------------------------------------------------------ a good spec passes
t = G(rest("/api/search"))
check("good rest spec: passed, T1 T2 T4 T5 T6 T7 ok, T3 n/a", t["passed"] and oks(t) == {
    "T1": True, "T2": True, "T3": None, "T4": True, "T5": True, "T6": True, "T7": True})
check("good rest spec: terms (the round-trip term first), samples, requests counted",
      t["terms"] == ["Acme Builders Ltd"] and t["samples"][0]["title"] == "Acme Builders Ltd" and t["requests"] == 3
      and not t["blocked"])
f = core.ROOT / "4_tests" / "test.try1.json"
d = core.read_json(f, {})
check("the step leaves 4_tests/<site>.try<N>.json with the searches and the log",
      d.get("passed") is True and len(d.get("searches", [])) == 3 and d["searches"][0]["test"] == "T2" and d.get("log"))

t = G(rest("/api/search", test_terms=()), site="noterms")
check("no test_terms: a broad word gives a real name, which round-trips",
      t["passed"] and t["terms"][0] == "Beta Services Pty" and "broad" not in t["tests"]["T2"]["why"]
      and "services" in t["tests"]["T2"]["why"])
t = G(rest("/api/search", test_terms=("Nobody Real",)), terms=["Gamma Construction"], site="given")
check("terms given (re-test) win over the spec's test_terms", t["passed"] and t["terms"] == ["Gamma Construction"])
t = G(rest("/api/search", test_terms=("Nobody Real", "Acme Holdings")), site="second")
check("the second test term is used when the first finds nothing", t["passed"] and t["terms"][0] == "Acme Holdings")

HTML = {"site": "test", "kind": "html", "hosts": ["127.0.0.1"], "spec": {"url": BASE + "/search?q={term}"},
        "from": "planner:x/y", "test_terms": ["Gamma Construction"]}
t = G(HTML, site="html")
check("good html spec passes (an echo of the fake word counts as nothing)", t["passed"]
      and "repeats the query" in t["tests"]["T4"]["why"] and "titles" in t["tests"]["T5"]["why"])

# ------------------------------------------------------------------ T1 format
bad = dict(HTML, spec={"url": BASE + "/search?q=acme"})
t = G(bad, site="t1")
check("T1: an html url without {term} fails T1, nothing is requested",
      oks(t)["T1"] is False and "{term}" in t["tests"]["T1"]["why"] and t["requests"] == 0 and not t["passed"]
      and all(oks(t)[n] is None for n in s4_tests.NAMES[1:]))
other = rest("/api/search")
other["spec"]["requests"][0]["url"] = "https://www.example.com/api?q={term}"
t = G(other, site="t1b")
check("T1: an address on another site fails T1", oks(t)["T1"] is False and "another site" in t["tests"]["T1"]["why"])
auth = rest("/api/search")
auth["spec"]["requests"][0]["auth"] = {"type": "bearer"}
t = G(auth, site="t1c")
check("T1: auth = needs key: T1 and T6 fail, blocked set, no request",
      oks(t)["T1"] is False and t["blocked"].startswith("needs key") and oks(t)["T6"] is False and t["requests"] == 0)
key = rest("/api/search")
key["spec"]["requests"][0]["url"] = BASE + "/api/search?q={term}&api_key=abc"
t = G(key, site="t1d")
check("T1: a key parameter in the address = needs key", t["blocked"].startswith("needs key") and not t["passed"])
SC = fetch.Scope("127.0.0.1")
t = G(dict(HTML, spec={"url": BASE + "/search?q={term}&apikey=abc"}), site="t1e")
check("T1: a key parameter in an html address = needs key (not only rest)",
      t["blocked"].startswith("needs key") and oks(t)["T1"] is False and t["requests"] == 0)
probs, key = s4_tests.check_format({"kind": "form", "hosts": ["127.0.0.1"], "spec": {
    "form_url": BASE + "/form", "fields": {"q": "{term}", "token": "abc"}}}, SC)
check("T1: a form that sends a token field = needs key", key.startswith("needs key") and key in probs)
probs, key = s4_tests.check_format({"kind": "bulk", "spec": {"files": [{"url": BASE + "/f.csv?access_token=x"}]}}, SC)
check("T1: a key parameter in a bulk file address = needs key", key.startswith("needs key"))
probs, key = s4_tests.check_format({"kind": "platform", "spec": {"platform": "ckan", "base": BASE, "auth": "x"}}, SC)
check("T1: auth on a platform spec = needs key", key.startswith("needs key"))
probs, _ = s4_tests.check_format({"kind": "bulk", "spec": {"files": [
    {"from_page": BASE + "/data", "link_pattern": r"(\w+)+\.csv"}]}}, SC)
check("T1: a bulk link_pattern with nested quantifiers fails (spec_run.safe_pattern)",
      any("nested quantifiers" in p for p in probs))
probs, _ = s4_tests.check_format({"kind": "bulk", "spec": {"files": [
    {"from_page": BASE + "/data", "link_pattern": "a" * 201}]}}, SC)
check("T1: a very long bulk link_pattern fails", any("200 characters" in p for p in probs))
probs, _ = s4_tests.check_format({"kind": "bulk", "spec": {"files": [
    {"from_page": BASE + "/data", "link_pattern": r"\.csv$"}]}}, SC)
check("T1: a plain bulk link_pattern fits", probs == [])
probs, _ = s4_tests.check_format({"kind": "form", "spec": {"form_url": BASE + "/form", "fields": {"name": "x"}}},
                                 fetch.Scope("127.0.0.1"))
check("T1: a form whose fields never take {term} fails", any("{term}" in p for p in probs))
probs, _ = s4_tests.check_format({"kind": "bulk", "spec": {"files": [{"url": BASE + "/f.xlsx", "format": "xlsx"}]}},
                                 fetch.Scope("127.0.0.1"))
check("T1: a bulk xlsx file is not supported", any("not supported" in p for p in probs))
probs, _ = s4_tests.check_format({"kind": "code", "spec": {"code": "import os\ndef search(query, fetch):\n    return []"}},
                                 fetch.Scope("127.0.0.1"))
check("T1: code the sandbox check refuses fails T1", any(p.startswith("code:") for p in probs))
probs, _ = s4_tests.check_format({"kind": "platform", "spec": {"platform": "socrata", "base": BASE}}, fetch.Scope("127.0.0.1"))
check("T1: a good platform spec fits", probs == [])

# ------------------------------------------------------------------ T2 round trip
t = G(rest("/api/search", test_terms=("Nobody Real Corp",)), site="t2")
check("T2: a name the site does not have fails T2", oks(t)["T2"] is False and "Nobody Real Corp" in t["tests"]["T2"]["why"]
      and not t["passed"])

# ------------------------------------------------------------------ T3 panel
st = json.loads(json.dumps(ST))
st["tests"] = {"panel": {"127.0.0.1": ["Gamma Construction"]}}
t = G(rest("/api/search"), site="t3", settings=st)
check("T3: a panel name on the site is found", oks(t)["T3"] is True and t["passed"])
st["tests"] = {"panel": {"127.0.0.1": ["Missing Widgets Inc"]}}
t = G(rest("/api/search"), site="t3b", settings=st)
check("T3: a panel name not found fails T3 and the spec", oks(t)["T3"] is False and not t["passed"]
      and "Missing Widgets Inc" in t["tests"]["T3"]["why"])

# ------------------------------------------------------------------ T4 fake word
ECHO = dict(HTML, spec={"url": BASE + "/echo-search?q={term}"})
t = G(ECHO, site="t4")
check("T4: a page that echoes the fake term where the control word cannot see it fails T4",
      oks(t)["T4"] is False and oks(t)["T2"] is True and not t["passed"] and "Zqvx" in t["tests"]["T4"]["why"])
st = json.loads(json.dumps(ST))
st["tests"] = {"fake_term": "Acme"}                  # a 'fake' word the site has: records -> T4 fails
t = G(rest("/api/search"), site="t4c", settings=st)
check("T4: a fake term that finds records fails T4 (settings tests.fake_term)", oks(t)["T4"] is False)

# ------------------------------------------------------------------ T5 stable
t = G(rest("/api/unstable"), site="t5")
check("T5: ids that change between two searches fail T5", oks(t)["T5"] is False and oks(t)["T2"] is True
      and "changed" in t["tests"]["T5"]["why"] and not t["passed"])
CFX = fetch.Fetcher(ST, core.ROOT / "cache", use_cache=True)
CFX.backoff = 0.0
t = G(rest("/api/unstable"), site="t5b", fetcher=CFX)
check("T5: the second search skips the disk cache (a cached answer would hide the change)", oks(t)["T5"] is False)
check("T5: the fetcher given is left as it was (cache still on)", CFX.use_cache is True)

CHANGING = dict(HTML, spec={"url": BASE + "/changing-search?q={term}"})
a = spec_run.run(CHANGING, "Gamma Construction", FX, fetch.Scope("127.0.0.1"), ST)
b = spec_run.run(CHANGING, "Gamma Construction", FX, fetch.Scope("127.0.0.1"), ST)
check("T5 setup: the changing page gives different window titles on two visits",
      a["count"] == b["count"] == 1 and a["records"][0]["title"] != b["records"][0]["title"])
t = G(CHANGING, site="t5c")
check("T5: text that changes more than 40 letters from the name does not fail T5 (records without ids)",
      oks(t)["T5"] is True and t["passed"] and "40 letters" in t["tests"]["T5"]["why"])
k = s4_tests._stable_key
NEAR_L, NEAR_R = "the public register of companies shows these entries: ", " records found in the register of companies today "
check("T5 key: digits, spaces and text more than 40 letters away do not count",
      k("x" * 60 + NEAR_L + "Acme Ltd, 12" + NEAR_R + "y" * 60, "Acme Ltd")
      == k("z" * 60 + NEAR_L.upper() + "ACME  Ltd - 345" + NEAR_R + "w" * 60, "Acme Ltd"))
check("T5 key: a change within 40 letters of the name counts",
      k("Acme Ltd status active", "Acme Ltd") != k("Acme Ltd status struck off", "Acme Ltd"))
check("T5 key: a title without the name is keyed by all its letters",
      k("Beta 2020 Pty", "Acme") == k("beta pty", "Acme") != k("Gamma Pty", "Acme"))

# ------------------------------------------------------------------ form_used
FORM = {"site": "test", "kind": "form", "hosts": ["127.0.0.1"], "from": "planner:x/y", "test_terms": ["Gamma Construction"],
        "spec": {"form_url": BASE + "/form", "fields": {"q": "{term}"}, "method": "get"}}
t = G(FORM, site="form")
want = spec_run.run(FORM, "Gamma Construction", FX, fetch.Scope("127.0.0.1"), ST).get("form_used") or {}
check("form spec: passes, form_used is what spec_run reports ({} when it reports none)",
      t["passed"] and t["form_used"] == want)
real_run = spec_run.run


def with_form_used(spec_obj, term, *a, **kw):
    r = real_run(spec_obj, term, *a, **kw)
    if spec_obj.get("kind") == "form":
        r["form_used"] = {"index": 0, "submit": {"go": "Search"}}
    return r


spec_run.run = with_form_used
try:
    t = G(FORM, site="form2")
    check("form_used from the T2 search comes back in the result",
          t["form_used"] == {"index": 0, "submit": {"go": "Search"}} and t["passed"])
    t = G(rest("/api/search"), site="form3")
    check("form_used is {} for a spec that is not a form", t["form_used"] == {})
finally:
    spec_run.run = real_run
check("form_used is {} when T1 fails", G(bad, site="form4")["form_used"] == {})

# ------------------------------------------------------------------ T6 polite
t = G(rest("/api/refused"), site="t6")
check("T6: a 403 fails T6, sets blocked, stops the tests", oks(t)["T6"] is False and t["blocked"].startswith("refused")
      and not t["passed"] and t["requests"] == 1 and oks(t)["T4"] is None and "blocked" in t["tests"]["T4"]["why"])
t = G(rest("/private"), site="t6b")
check("T6: robots.txt refusal = blocked robots", t["blocked"].startswith("robots") and oks(t)["T6"] is False)
st = json.loads(json.dumps(ST))
st["tests"] = {"max_requests": 2}
t = G(rest("/api/search"), site="t6c", settings=st)
check("T6: over the request budget fails T6 (not blocked)", oks(t)["T6"] is False and "budget" in t["tests"]["T6"]["why"]
      and not t["blocked"] and t["requests"] == 2)

# ------------------------------------------------------------------ T7 fields
t = G(rest("/api/sparse", match="api", test_terms=("Acme Holdings",)), site="t7")
check("T7: mostly empty titles fail T7 (T2 still passes)", oks(t)["T7"] is False and oks(t)["T2"] is True
      and "title filled" in t["tests"]["T7"]["why"] and not t["passed"])
t = G(rest("/api/search", title="number"), site="t7b")
check("T7/T2: the wrong title field (an id) fails", oks(t)["T2"] is False and oks(t)["T7"] is False)
r7 = s4_tests._fields([{"title": "Acme Ltd", "id": "", "link": "", "date": "", "text": "Acme Ltd"}] * 5, "Acme", 0.8)
check("T7: no id and no link fails", r7["ok"] is False and "id or link" in r7["why"])

# ------------------------------------------------------------------ always
check(f"every result has the contract shape ({len(ALL)} runs)", all(shape_ok(x) for x in ALL))
check("a blocked result never passes", all(not x["passed"] for x in ALL if x["blocked"]))
t = s4_tests.run("none", 1, None, {}, FX, ST)
check("a missing spec object is a T1 failure, not a crash", oks(t)["T1"] is False and not t["passed"])

srv.shutdown()
print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)

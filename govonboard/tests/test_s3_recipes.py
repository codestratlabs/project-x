"""Offline checks for stages/s3_recipes.py (no internet, no model): the family of a site, every source of candidates
against a stand-in server, the order and the cap, strict stops for blocked sites and refusals, and saved recipes moved
to a new host.

    python govonboard/tests/test_s3_recipes.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ["GOVONBOARD_DIR"] = tempfile.mkdtemp(prefix="govonboard_s3_recipes_test_")      # never the real data folder
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govonboard import core, fetch, spec_run  # noqa: E402
from govonboard.stages import s3_recipes  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ a stand-in web server
NAMES = ["Acme Builders Ltd", "Acme Services LLC", "Beta Services Pty", "Gamma Construction", "Delta Holdings"]
H = "text/html; charset=utf-8"
J = "application/json"
HITS = []


def matches(q):
    q = spec_run.fold(q)
    return [(i, n) for i, n in enumerate(NAMES) if q and all(w in spec_run.fold(n) for w in q.split())]


def rows(found):
    return [{"legalName": n, "entityId": f"E-{i}", "registeredDate": f"2020-0{i + 1}-01"} for i, n in found]


OPENAPI = {
    "openapi": "3.0.1", "info": {"title": "Entity register"}, "servers": [{"url": "/api/v1"}],
    "paths": {
        "/entities": {"get": {"summary": "Search entities by name",
                              "parameters": [{"name": "name", "in": "query", "schema": {"type": "string"}}],
                              "responses": {"200": {"content": {"application/json": {"schema": {
                                  "type": "object", "properties": {"data": {"type": "object", "properties": {
                                      "results": {"type": "array", "items": {"type": "object"}}}}}}}}}}}},
        "/entities/find": {"post": {"summary": "Find entities (POST)",
                                    "parameters": [{"name": "name", "in": "query", "schema": {"type": "string"}}]}},
        "/private": {"get": {"summary": "Needs a key", "security": [{"apiKey": []}],
                             "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]}},
    }}
FRONT = "<html><body><h1>Register</h1></body></html>"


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
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        HITS.append(self.path)
        if u.path == "/robots.txt":
            return self._reply(200, "text/plain", "User-agent: *\nDisallow: /private\n")
        if u.path == "/openapi.json":
            return self._reply(200, J, json.dumps(OPENAPI))
        if u.path == "/api/v1/entities":
            found = rows(matches(qs.get("name", "")))
            return self._reply(200, J, json.dumps({"data": {"total": len(found), "results": found}}))
        if u.path == "/api/lookup":                  # searches by 'search'; any other parameter is ignored (full list)
            found = rows(matches(qs["search"])) if "search" in qs else rows(enumerate(NAMES))
            return self._reply(200, J, json.dumps({"items": found}))
        if u.path == "/api/all":                     # ignores every parameter
            return self._reply(200, J, json.dumps(rows(enumerate(NAMES))))
        if u.path == "/api/maybe":                   # 404 when nothing matches
            found = rows(matches(qs.get("q", "")))
            return self._reply(200 if found else 404, J, json.dumps({"results": found}))
        if u.path == "/api/refused":
            return self._reply(403, J, '{"error": "forbidden"}')
        if u.path == "/search":
            lis = "".join(f"<li>{n}</li>" for _, n in matches(qs.get("q", "")))
            return self._reply(200, H, f"<html><body><h1>Results</h1><ul>{lis}</ul>{'<p>Footer text. </p>' * 50}</body></html>")
        if u.path == "/files/vendors.csv":
            return self._reply(200, "text/csv", "name,vendor_id\n" + "".join(f"{n},V{i}\n" for i, n in enumerate(NAMES)))
        if u.path in ("/", ""):
            return self._reply(200, H, FRONT)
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


def evidence(**over):
    ev = {"site": "127.0.0.1", "url": BASE + "/", "final_url": BASE + "/", "host": "127.0.0.1",
          "answer": {"status": 200, "kind": "html"}, "robots": {"refused": False}, "markers": {},
          "page": {"title": "Register", "generator": ""},
          "forms": [{"action": BASE + "/search", "method": "get", "search_like": True, "password": False, "captcha": False,
                     "hidden": 0, "fields": ["q:text (Search by name)"]},
                    {"action": BASE + "/form/results", "method": "post", "search_like": True, "password": False,
                     "captcha": False, "hidden": 2, "fields": ["ctl00$Type:select", "ctl00$Name:text (Entity name)"]},
                    {"action": BASE + "/login", "method": "post", "search_like": True, "password": True, "captcha": False,
                     "hidden": 0, "fields": ["user:text", "pw:password"]},
                    {"action": BASE + "/contact", "method": "post", "search_like": False, "password": False,
                     "captcha": False, "hidden": 0, "fields": ["email:email"]}],
          "links": [{"text": "Vendor list (CSV)", "href": BASE + "/files/vendors.csv", "kinds": ["data"]},
                    {"text": "Annual report", "href": BASE + "/files/report.pdf", "kinds": ["data"]},
                    {"text": "Calendar", "href": BASE + "/files/events.json", "kinds": ["data"]}],
          "files": {"csv": 1, "pdf": 1, "json": 1},
          "platforms": {"socrata": {"url": BASE + "/api/catalog/v1?limit=1", "status": 200, "ok": True, "note": "Socrata, 3"},
                        "ckan": {"url": BASE + "/api/3/action/status_show", "status": 404, "ok": False, "note": "HTTP 404"}},
          "api_in_code": {"endpoints": [{"url": BASE + "/api/all", "how": "call", "method": "GET", "record": False},
                                        {"url": BASE + "/api/lookup", "how": "call", "method": "GET", "record": True},
                                        {"url": BASE + "/api/items/:id", "how": "call", "method": "GET", "record": True},
                                        {"url": BASE + "/api/save", "how": "call", "method": "POST", "record": True}],
                          "openapi": BASE + "/openapi.json"},
          "search_link": {}}
    ev.update(over)
    return ev


CLASS = {"final": {"site_type": "api", "search_entry": BASE + "/api/maybe", "api_docs": "", "blocked_reason": ""},
         "group": "api"}


def scope(n=60):
    return fetch.Scope("127.0.0.1", max_requests=n)


def file_of(site):
    return core.read_json(core.ROOT / "3_spec" / f"{site}.recipes.json")


# ------------------------------------------------------------------ family_of
check("family: a confirmed platform", s3_recipes.family_of(evidence()) == "socrata")
ev_np = evidence(platforms={})
check("family: no platform, no generator, no vendor -> the URL shape of the search form",
      s3_recipes.family_of(ev_np) == "shape_search")
check("family: the generator tag ('Drupal 10 (https://www.drupal.org)' -> drupal)",
      s3_recipes.family_of(evidence(platforms={}, page={"generator": "Drupal 10 (https://www.drupal.org)"})) == "drupal")
check("family: a two-word generator ('Microsoft SharePoint')",
      s3_recipes.family_of(evidence(platforms={}, page={"generator": "Microsoft SharePoint 16.0"})) == "microsoft_sharepoint")
check("family: an API vendor in the site's code (ArcGIS REST services)",
      s3_recipes.family_of(evidence(platforms={}, api_in_code={"endpoints": [
          {"url": BASE + "/arcgis/rest/services/Licences/MapServer/0/query"}]})) == "arcgis")
check("family: a platform the probe did not confirm is not the family",
      s3_recipes.family_of(evidence(platforms={"ckan": {"ok": False}})) == "shape_search")
check("family: nothing known -> ''", s3_recipes.family_of({"url": BASE + "/", "final_url": BASE + "/"}) == "")

# ------------------------------------------------------------------ candidates: every source
HITS.clear()
sc = scope()
cands = s3_recipes.candidates("site-a", evidence(), CLASS, FX, sc, ST)
kinds = [c["kind"] for c in cands]
froms = [c["from"] for c in cands]
check("candidates: at most 8, best first", len(cands) == 8)
check("candidates: order platform, openapi, forms, endpoints, files",
      froms[:1] == ["recipe:platform_socrata"] and froms[1] == "recipe:openapi"
      and froms.index("recipe:search_form") < froms.index("recipe:endpoint") < froms.index("recipe:data_file"))
check("candidates: every one has the spec object shape",
      all(set(c) == {"site", "kind", "title", "hosts", "spec", "from", "test_terms", "created"} and c["site"] == "site-a"
          and c["hosts"][0] == "127.0.0.1" for c in cands))
check("candidates: no duplicates", len({json.dumps([c["kind"], c["spec"]], sort_keys=True) for c in cands}) == len(cands))
plat = cands[0]
check("platform: socrata spec with the site's base", plat["kind"] == "platform" and plat["spec"] == {"platform": "socrata", "base": BASE})
api = next(c for c in cands if c["from"] == "recipe:openapi")
rq = api["spec"]["requests"][0]
check("openapi: the name operation with {term}, items path and title from the probe answer",
      rq["url"] == BASE + "/api/v1/entities?name={term}" and rq["items"] == "data.results" and rq["title"] == "legalName"
      and rq.get("id") == "entityId" and rq.get("date") == "registeredDate" and rq["match"] == "fields")
check("openapi: the operation that needs a key is left out", all("/private" not in json.dumps(c["spec"]) for c in cands))
check("openapi: test terms are real names seen in the probe answer", api["test_terms"] == ["Acme Services LLC", "Beta Services Pty"])
html = next(c for c in cands if c["kind"] == "html")
check("form GET -> html spec with the search field as {term}", html["spec"] == {"url": BASE + "/search?q={term}"})
form = next(c for c in cands if c["kind"] == "form")
check("form POST -> form spec (form page, the text field, post)",
      form["spec"] == {"form_url": BASE + "/", "fields": {"ctl00$Name": "{term}"}, "method": "post"})
check("forms: the password form is never a candidate", all("/login" not in json.dumps(c["spec"]) and "pw" not in
                                                           json.dumps(c["spec"].get("fields", {})) for c in cands))
eps = [c for c in cands if c["from"] == "recipe:endpoint"]
urls = [c["spec"]["requests"][0]["url"] for c in eps]
check("endpoints: the classifier's search_entry first, 404 for a random word -> empty_status",
      urls[0] == BASE + "/api/maybe?q={term}" and eps[0]["spec"]["requests"][0].get("empty_status") == [404])
check("endpoints: the parameter that searches is found (lookup?search=), ignored ones skipped",
      BASE + "/api/lookup?search={term}" in urls)
check("endpoints: an API that ignores every parameter is not a candidate", not any("/api/all" in u for u in urls))
check("endpoints: templated (:id) and POST endpoints are not tried",
      not any("/api/items" in h or "/api/save" in h for h in HITS))
lk = next(c for c in eps if "/api/lookup" in c["spec"]["requests"][0]["url"])["spec"]["requests"][0]
check("endpoints: items and title paths from digest.json_summary", lk["items"] == "items" and lk["title"] == "legalName")
bulk = [c for c in cands if c["kind"] == "bulk"]
check("files: the CSV link -> bulk spec (pdf left out)", bulk and bulk[0]["spec"]["files"][0]["url"] == BASE + "/files/vendors.csv"
      and bulk[0]["spec"]["files"][0]["format"] == "csv" and not any(".pdf" in json.dumps(c["spec"]) for c in cands))
rec = file_of("site-a")
check("file 3_spec/<site>.recipes.json: candidates with why, skipped, requests, family",
      rec and len(rec["candidates"]) == 8 and all(x["why"] for x in rec["candidates"]) and rec["family"] == "socrata"
      and rec["requests"] == sc.used and rec["requests"] > 0 and not rec["blocked"])
check("file: the ignoring API is listed with why", any("/api/all" in x["what"] for x in rec["skipped"]))
check("openapi: a POST operation is never a recipe, listed as left to the planner",
      not any(rq.get("method") == "POST" or "/entities/find" in rq.get("url", "")
              for c in cands if c["kind"] == "rest" for rq in c["spec"]["requests"])
      and any("/entities/find" in x["what"] and "POST" in x["why"] for x in rec["skipped"]))

# each candidate the stand-in server can answer really runs
for c in [api, eps[0], html, bulk[0]] + [e for e in eps if "/api/lookup" in json.dumps(e["spec"])]:
    r = spec_run.run(c, "acme", FX, scope(), ST)
    check(f"spec_run runs the {c['from']} {c['kind']} candidate (finds Acme)", r["ok"] and r["count"] >= 1
          and any("Acme" in x["title"] for x in r["records"]))

# ------------------------------------------------------------------ the cap and the request limit
st2 = json.loads(json.dumps(ST))
st2["recipes"] = {"max_candidates": 3}
c3 = s3_recipes.candidates("site-b", evidence(), CLASS, FX, scope(), st2)
check("settings recipes.max_candidates is kept; the rest listed as left out", len(c3) == 3
      and sum("more than 3" in x["why"] for x in file_of("site-b")["skipped"]) == 5)
st3 = json.loads(json.dumps(ST))
st3["recipes"] = {"max_requests": 1}
sc = scope()
c1 = s3_recipes.candidates("site-c", evidence(), CLASS, FX, sc, st3)
check("settings recipes.max_requests is kept (request-free candidates still made)",
      sc.used == 1 and file_of("site-c")["requests"] == 1 and any(c["kind"] == "html" for c in c1))

# ------------------------------------------------------------------ never for blocked sites
for name, ev, cl in (
        ("step 2 says blocked", evidence(), {"final": {"site_type": "blocked", "blocked_reason": "captcha"}}),
        ("step 2 says not_government", evidence(), {"final": {"site_type": "not_government"}}),
        ("a bot check marker", evidence(markers={"challenge": "Cloudflare"}), CLASS),
        ("robots.txt refuses", evidence(robots={"refused": True}), CLASS)):
    sc = scope()
    out = s3_recipes.candidates("site-x", ev, cl, FX, sc, ST)
    check(f"no candidate, no request: {name}", out == [] and sc.used == 0 and file_of("site-x")["not_made"])
check("classification may be the final answer itself",
      s3_recipes.candidates("site-x", evidence(), {"site_type": "blocked"}, FX, scope(), ST) == [])

# ------------------------------------------------------------------ a refusal stops every request after it
HITS.clear()
ev = evidence(platforms={}, links=[], forms=[], api_in_code={"endpoints": [
    {"url": BASE + "/api/refused", "method": "GET", "record": True}, {"url": BASE + "/api/lookup", "method": "GET"}]})
sc = scope()
out = s3_recipes.candidates("site-r", ev, {"final": {"site_type": "api"}}, FX, sc, ST)
rec = file_of("site-r")
check("a 403 is blocked: recorded, no candidate from it, nothing asked after it",
      rec["blocked"].startswith("refused") and out == [] and sc.used == 1 and not any("/api/lookup" in h for h in HITS))
HITS.clear()
ev = evidence(platforms={}, links=[], forms=[], api_in_code={"endpoints": [
    {"url": BASE + "/private/search", "method": "GET", "record": True}, {"url": BASE + "/api/lookup", "method": "GET"}]})
out = s3_recipes.candidates("site-p", ev, {"final": {"site_type": "api"}}, FX, scope(), ST)
check("robots.txt on one address skips that address only",
      any("/api/lookup" in json.dumps(c["spec"]) for c in out) and not file_of("site-p")["blocked"]
      and any(x["why"].startswith("robots") for x in file_of("site-p")["skipped"]))

# ------------------------------------------------------------------ saved recipes
check("save: no family -> None", s3_recipes.save({"kind": "html", "spec": {"url": "x"}}, "") is None)
old = {"site": "www.old.gov", "kind": "html", "title": "old", "hosts": ["www.old.gov", "api.old.gov"],
       "spec": {"url": "https://www.old.gov:8443/search/node?keys={term}", "x": "https://api.old.gov/v1?q={term}",
                "y": "see https://www.old.gov.evil.com/"}, "from": "planner:m", "test_terms": ["Old Co"]}
moved = s3_recipes.adapt(old, "www.new.gov")
check("adapt: the host and its API sub-host move to the new organisation; look-alike hosts untouched",
      moved["url"] == "https://www.new.gov:8443/search/node?keys={term}" and moved["x"] == "https://api.new.gov/v1?q={term}"
      and moved["y"] == "see https://www.old.gov.evil.com/")
p = s3_recipes.save(old, "drupal")
saved = core.read_json(p)
check("save: recipes/<family>.json with the spec, without the old site's test terms",
      p == core.ROOT / "recipes" / "drupal.json" and saved["recipes"][0]["spec"] == old["spec"]
      and "test_terms" not in saved["recipes"][0])
s3_recipes.save(dict(old, site="www.other.gov", hosts=["www.other.gov"],
                     spec={"url": "https://www.other.gov:8443/search/node?keys={term}", "x": "https://api.old.gov/v1?q={term}",
                           "y": "see https://www.old.gov.evil.com/"}), "drupal")
check("save: another site, other spec shape -> both kept, newest first",
      [r["site"] for r in core.read_json(p)["recipes"]] == ["www.other.gov", "www.old.gov"])
s3_recipes.save(dict(old, site="www.third.gov", hosts=["www.third.gov", "api.third.gov"],
                     spec={"url": "https://www.third.gov:8443/search/node?keys={term}", "x": "https://api.third.gov/v1?q={term}",
                           "y": "see https://www.old.gov.evil.com/"}), "drupal")
check("save: the same shape on another host replaces the older one",
      [r["site"] for r in core.read_json(p)["recipes"]] == ["www.third.gov", "www.other.gov"])
for i in range(7):
    s3_recipes.save({"site": f"s{i}.gov", "kind": "html", "hosts": [f"s{i}.gov"], "spec": {"url": f"https://s{i}.gov/p{i}?q={{term}}"}},
                    "drupal")
check("save: at most 5 recipes per family", len(core.read_json(p)["recipes"]) == 5)

# a saved recipe moved to this host is tried first
port = srv.server_address[1]
core.write_json(core.ROOT / "recipes" / "drupal.json", {"family": "drupal", "recipes": [
    {"site": "www.old.gov", "kind": "html", "hosts": ["www.old.gov"], "spec": {"url": f"http://www.old.gov:{port}/search?q={{term}}"}},
    {"site": "www.x.gov", "kind": "html", "hosts": ["www.x.gov"], "spec": {"url": "https://data.elsewhere.org/search?q={term}"}}]})
ev = evidence(platforms={}, page={"generator": "Drupal 10"})
out = s3_recipes.candidates("site-d", ev, CLASS, FX, scope(), ST)
check("recipe: the saved spec of the family comes first, moved to this host",
      out[0]["from"] == "recipe:drupal" and out[0]["spec"] == {"url": BASE + "/search?q={term}"} and out[0]["hosts"] == ["127.0.0.1"])
check("recipe: one pointing to another organisation is left out, with why",
      not any("elsewhere" in json.dumps(c["spec"]) for c in out)
      and any("outside this site" in x["why"] for x in file_of("site-d")["skipped"]))
check("recipe: the same spec found again (the GET form) is not repeated",
      sum(1 for c in out if c["spec"] == {"url": BASE + "/search?q={term}"}) == 1)
r = spec_run.run(out[0], "acme", FX, scope(), ST)
check("recipe: the moved spec runs on this site", r["ok"] and r["count"] >= 1)

# ------------------------------------------------------------------ robots.txt and keys on every candidate
check("addresses: platform search API, html url, form page, bulk url and page, rest url; {term} = test",
      s3_recipes.addresses({"kind": "platform", "spec": {"platform": "socrata", "base": BASE}})
      == [BASE + "/api/catalog/v1?q=test&domains=127.0.0.1"]
      and s3_recipes.addresses({"kind": "platform", "spec": {"platform": "ckan", "base": BASE}})
      == [BASE + "/api/3/action/package_search?q=test"]
      and s3_recipes.addresses({"kind": "html", "spec": {"url": BASE + "/s?q={term}"}}) == [BASE + "/s?q=test"]
      and s3_recipes.addresses({"kind": "form", "spec": {"form_url": BASE + "/f"}}) == [BASE + "/f"]
      and s3_recipes.addresses({"kind": "bulk", "spec": {"files": [{"url": BASE + "/a.csv"}, {"from_page": BASE + "/p"}]}})
      == [BASE + "/a.csv", BASE + "/p"]
      and s3_recipes.addresses({"kind": "rest", "spec": {"requests": [{"url": BASE + "/api?n={term}"}]}}) == [BASE + "/api?n=test"]
      and s3_recipes.addresses({"kind": "platform", "spec": {"platform": "legistar", "base": BASE}}) == [])
core.write_json(core.ROOT / "recipes" / "joomla.json", {"family": "joomla", "recipes": [
    {"site": "www.a.gov", "kind": "html", "hosts": ["www.a.gov"], "spec": {"url": f"http://www.a.gov:{port}/private/find?q={{term}}"}},
    {"site": "www.b.gov", "kind": "html", "hosts": ["www.b.gov"], "spec": {"url": f"http://www.b.gov:{port}/search?q={{term}}&api_key=abc"}}]})
ev = evidence(platforms={}, page={"generator": "Joomla! 4"}, api_in_code={},
              forms=[{"action": BASE + "/private/list", "method": "get", "search_like": True, "password": False,
                      "captcha": False, "hidden": 0, "fields": ["q:text"]}],
              search_link={"url": BASE + "/private/page", "final_url": BASE + "/private/page",
                           "forms": [{"action": BASE + "/private/page", "method": "post", "search_like": True, "password": False,
                                      "captcha": False, "hidden": 0, "fields": ["Name:text"]}]},
              links=[{"text": "Vendors", "href": BASE + "/private/vendors.csv"}, {"text": "Vendors", "href": BASE + "/files/vendors.csv"}])
out = s3_recipes.candidates("site-rb", ev, {"final": {"site_type": "html_search"}}, FX, scope(), ST)
sk = file_of("site-rb")["skipped"]
blob = json.dumps([c["spec"] for c in out])
check("robots: a saved recipe, GET form, POST form page and data file on a refused path are dropped",
      "/private" not in blob and sum(x["why"].startswith("robots.txt refuses /private") for x in sk) == 4)
check("robots: the allowed data file is still a candidate", any(c["kind"] == "bulk" and "/files/vendors.csv" in json.dumps(c["spec"])
                                                               for c in out))
check("keys: a saved recipe that sends an api_key is dropped, with why",
      "api_key" not in blob and any(x["why"].startswith("needs key") for x in sk))
FX2 = fetch.Fetcher(ST, core.ROOT / "cache", use_cache=False)
FX2.robots = lambda u: fetch.Robots("User-agent: *\nDisallow: /api/catalog\n")      # the platform's search API refused
out = s3_recipes.candidates("site-pr", evidence(api_in_code={}, links=[], forms=[]), {"final": {"site_type": "html_search"}},
                            FX2, scope(), ST)
check("robots: a platform whose search API robots.txt refuses is dropped",
      not any(c["kind"] == "platform" for c in out)
      and any("/api/catalog/v1" in x["why"] for x in file_of("site-pr")["skipped"]))
check("refused: another site is refused without reading its robots.txt",
      s3_recipes.refused({"kind": "html", "spec": {"url": "https://elsewhere.org/s?q={term}"}}, FX, scope()).startswith("another site"))

srv.shutdown()
print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)

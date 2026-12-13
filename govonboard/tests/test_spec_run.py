"""Offline checks for spec_run.py (no internet, no model): every kind of spec run against a stand-in server, the
result shape, the echo control of search pages and forms, and strict blocked handling.

    python govonboard/tests/test_spec_run.py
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

os.environ["GOVONBOARD_DIR"] = tempfile.mkdtemp(prefix="govonboard_spec_run_test_")      # never the real data folder
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govonboard import core, fetch, spec_run  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ a stand-in web server
NAMES = ["Acme Builders Ltd", "Acme Holdings", "Beta Services Pty", "Gamma Construction", "Société Générale Services"]
H = "text/html; charset=utf-8"
POSTS = []


def matches(q):
    q = spec_run.fold(q)
    return [(i, n) for i, n in enumerate(NAMES) if q and all(w in spec_run.fold(n) for w in q.split())]


def results_page(q, rows, title="Search"):
    """A result page that echoes the query twice (title and heading), like many real ones."""
    lis = "".join(f"<tr><td><a href='/rec/{i}'>{n}</a></td><td>Licence L-{i}</td></tr>" for i, n in rows)
    return (f"<html><head><title>{title} results for {q}</title></head><body><h1>Search results for: {q}</h1>"
            f"<input name=q value='{q}'><p>{len(rows)} records found</p><table>{lis}</table>"
            "<div><h2>Filter by type</h2><ul><li>Companies (3)</li></ul></div>"
            f"<p>{'Footer text about the register and its many records. ' * 40}</p></body></html>")


FORM_PAGE = """<html><head><title>Entity search</title></head><body>
<form id="other" action="/newsletter" method="post"><input name="email" type="email"></form>
<form id="form1" action="/form/results" method="post">
<input type="hidden" name="__VIEWSTATE" value="vs123"><input type="hidden" name="__EVENTVALIDATION" value="ev9">
<input name="ctl00$Name" placeholder="Entity name"><select name="ctl00$Type"><option value="ALL" selected>All</option>
<option value="LLC">LLC</option></select><input type="checkbox" name="active" value="1">
<input type="submit" name="ctl00$Search" value="Search"></form></body></html>"""
FORM_GET = """<html><body><form action="/search" method="get"><input name="q"><input type="submit" value="Go"></form>
</body></html>"""
LOGIN_FORM = """<html><head><title>Records search</title></head><body><p>Search the register.</p>
<form action="/form/results" method="post"><input name="user"><input type="password" name="pw"><input name="name">
</form></body></html>"""
CAPTCHA_FORM = """<html><head><title>Records search</title></head><body><p>Search the register.</p>
<form action="/form/results" method="post"><input name="name"><div class="g-recaptcha" data-sitekey="k"></div>
</form></body></html>"""
CONTACT_FORM = """<html><head><title>Contact us</title></head><body>
<form id="contact" action="/contact/send" method="post"><input name="name"><input name="email" type="email">
<textarea name="message"></textarea><input type="submit" name="send" value="Send"></form></body></html>"""
PLAIN_FORM = """<html><body><form action="/subscribe" method="post"><input name="zip"><input type="submit" value="Go">
</form></body></html>"""
CHALLENGE = ("<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={}</script>"
             "</body></html>")
CSV = "name,licence_no,issue_date\n" + "".join(f'"{n}",L-{i},2024-01-0{i + 1}\n' for i, n in enumerate(NAMES))
BIG_CSV = "name,licence_no\n" + "".join(f"Acme Branch {i},B-{i}\n" for i in range(300))
XML = ("<?xml version='1.0'?><response><total>2</total><entities>"
       "<entity id='1'><name>Acme Builders Ltd</name><date>2023-05-01</date></entity>"
       "<entity id='2'><name>Acme Holdings</name><date>2022-01-01</date></entity>"
       "<entity id='3'><name>Beta Services Pty</name><date>2021-01-01</date></entity></entities></response>")
FILES_PAGE = ("<html><body><a href='/files/licensees.csv'>Licensees (CSV)</a> <a href='/files/old.tsv'>old (TSV)</a>"
              "<a href='/files/list.xlsx'>Excel</a> <a href='/files/people.json'>JSON</a></body></html>")
TSV = "name\tcity\nAcme Holdings\tSpringfield\nGamma Construction\tShelbyville\n"
PAGES = {
    "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow: /private\n", {}),
    "/api/refused": (403, "application/json", '{"error": "forbidden"}', {}),
    "/api/needkey": (401, "application/json", '{"error": "an API key is required: register for an API key"}', {}),
    "/api/slow-down": (429, "application/json", "{}", {}),
    "/api/broken": (500, "text/plain", "oops", {}),
    "/api/lines.csv": (200, "text/csv", CSV, {}),
    "/api/entities.xml": (200, "application/xml", XML, {}),
    "/form": (200, H, FORM_PAGE, {}),
    "/form-get": (200, H, FORM_GET, {}),
    "/contact-form": (200, H, CONTACT_FORM, {}),
    "/plain-form": (200, H, PLAIN_FORM, {}),
    "/login-form": (200, H, LOGIN_FORM, {}),
    "/captcha-form": (200, H, CAPTCHA_FORM, {}),
    "/bot": (503, H, CHALLENGE, {}),
    "/to-login": (302, H, "", {"Location": "/account/login"}),
    "/account/login": (200, H, "<html><title>Sign in</title><form method=post><input name=u><input type=password name=p>"
                               "</form></html>", {}),
    "/files": (200, H, FILES_PAGE, {}),
    "/files/licensees.csv": (200, "text/csv", "﻿" + CSV, {}),
    "/files/old.tsv": (200, "text/tab-separated-values", TSV, {}),
    "/files/list.xlsx": (200, "application/vnd.ms-excel", "x", {}),
    "/files/big.csv": (200, "text/csv", BIG_CSV, {}),
    "/files/people.json": (200, "application/json", json.dumps({"meta": {"n": 2}, "rows": [
        {"org": "Acme Holdings", "id": "J1"}, {"org": "Delta Ltd", "id": "J2"}]}), {}),
    "/private/search": (200, H, "<html>secret</html>", {}),
}


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status, ctype, body, hd=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (hd or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        u = urlsplit(self.path)
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        q = qs.get("q", "")
        if u.path == "/api/search":
            rows = [{"legalName": n, "number": f"L-{i}", "registered": f"2020-0{i + 1}-01", "extra": {"city": "X"}}
                    for i, n in matches(q)]
            if q == "fuzzy":                                         # an API that answers rows not holding the word
                rows = [{"legalName": n, "number": f"L-{i}"} for i, n in enumerate(NAMES[:2])]
            return self._reply(200, "application/json", json.dumps({"data": {"total": len(rows), "items": rows}}))
        if u.path == "/api/maybe-empty":                                 # openFDA style: 404 means no match
            rows = [{"name": n} for _, n in matches(q)]
            return self._reply(200 if rows else 404, "application/json", json.dumps({"results": rows}))
        if u.path == "/search":
            return self._reply(200, H, results_page(q, matches(q)))
        if u.path == "/echo-only":                                       # repeats the query, never lists records
            return self._reply(200, H, results_page(q, []))
        if u.path == "/api/catalog/v1":                                  # Socrata catalog: two data sets, one with names
            res = [{"resource": {"name": "Vendor payments", "id": "abcd-1234", "columns_field_name": ["vendor_name", "amount"],
                                 "description": "Payments"}, "classification": {"domain_category": "Finance"}},
                   {"resource": {"name": "Tree census", "id": "tree-0001", "columns_field_name": ["species", "height"]}}]
            return self._reply(200, "application/json", json.dumps({"results": res, "resultSetSize": 2}))
        if u.path == "/resource/abcd-1234.json":                         # SoQL $q is fuzzy: a near miss comes back too
            term = (qs.get("$q") or "").lower()
            rows = [{":id": "row-1", "vendor_name": "ACME Builders Ltd", "amount": "100"},
                    {":id": "row-2", "vendor_name": "Acmi Paving", "amount": "5"}] if term else []
            return self._reply(200, "application/json", json.dumps(rows))
        if u.path == "/api/3/action/package_search":
            if qs.get("q", "").startswith('"'):                          # data sets that name the company
                res = [{"title": f"{qs['q'].strip(chr(34))} licences", "name": "licences-2024", "metadata_modified": "2024-03-01",
                        "notes": "x"}]
            else:                                                        # the subject catalog: one datastore table
                res = [{"title": "Contract awards", "name": "awards", "notes": "awards to vendors",
                        "resources": [{"id": "res-9", "name": "awards.csv", "datastore_active": True}]}]
            return self._reply(200, "application/json", json.dumps({"success": True, "result": {"count": len(res), "results": res}}))
        if u.path == "/api/3/action/datastore_search":
            recs = [{"_id": 7, "awardee": "Acme Holdings", "value": "9"}] if qs.get("resource_id") == "res-9" else []
            return self._reply(200, "application/json", json.dumps({"success": True, "result": {"records": recs}}))
        if u.path == "/api/explore/v2.1/catalog/datasets":
            res = [{"dataset_id": "vendors", "metas": {"default": {"title": "Vendors"}},
                    "fields": [{"name": "supplier", "label": "Supplier"}]}]
            return self._reply(200, "application/json", json.dumps({"total_count": len(res), "results": res}))
        if u.path == "/api/explore/v2.1/catalog/datasets/vendors/records":
            ok = qs.get("where", "").startswith('search(*,"')
            res = [{"supplier": "Acme Supply Co"}] if ok else []
            return self._reply(200, "application/json", json.dumps({"total_count": len(res), "results": res}))
        if u.path == "/api/search/v1/collections/dataset/items":
            feats = [{"id": "f1", "properties": {"title": f"{q} permits", "modified": 1700000000000},
                      "links": [{"rel": "self", "href": "https://hub.example.gov/datasets/f1"}]}]
            return self._reply(200, "application/json", json.dumps({"type": "FeatureCollection", "features": feats}))
        status, ctype, body, hd = PAGES.get(u.path, (404, H, "no page", {}))
        self._reply(status, ctype, body, hd)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode()
        ctype = self.headers.get("Content-Type", "")
        if self.path == "/api/post-search":
            body = json.loads(raw or "{}")
            POSTS.append(body)
            rows = [{"entityName": n, "entityId": i} for i, n in matches(body.get("filter", {}).get("name", ""))]
            return self._reply(200, "application/json", json.dumps({"hits": rows}))
        if self.path == "/form/results":
            data = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            POSTS.append(data)
            if data.get("__VIEWSTATE") != "vs123" or "form-urlencoded" not in ctype:
                return self._reply(500, H, "<html>Server error: invalid viewstate</html>")
            q = data.get("ctl00$Name", "")
            return self._reply(200, H, results_page(q, matches(q), title="Entity"))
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
KEYS = {"ok", "records", "count", "error", "blocked", "echo", "requests", "seconds", "form_used"}
REC_KEYS = {"title", "id", "date", "link", "text"}


def go(kind, spec, term, max_requests=40):
    sc = fetch.Scope("127.0.0.1", max_requests=max_requests)
    r = spec_run.run({"site": "test", "kind": kind, "spec": spec, "hosts": ["127.0.0.1"]}, term, FX, sc, ST)
    return r, sc


def shape_ok(r):
    return (set(r) == KEYS and isinstance(r["ok"], bool) and isinstance(r["records"], list) and r["count"] == len(r["records"])
            and isinstance(r["error"], str) and isinstance(r["blocked"], str) and isinstance(r["echo"], bool)
            and isinstance(r["requests"], int) and isinstance(r["seconds"], float) and len(r["records"]) <= 200
            and isinstance(r["form_used"], dict)
            and all(set(x) == REC_KEYS and all(isinstance(v, str) for v in x.values()) for x in r["records"]))


ALL = []                                     # every result, for the shape check at the end


def G(kind, spec, term, **kw):
    r, sc = go(kind, spec, term, **kw)
    ALL.append(r)
    return r, sc


# ------------------------------------------------------------------ helpers
check("fold: case and accents", spec_run.fold("Société GÉNÉRALE") == "societe generale")
check("fold: ß and ligatures", spec_run.fold("Straße ﬁnance") == "strasse finance")
check("dig and first: dot paths, list index, 'a|b'", spec_run.first({"a": {"b": [{"c": "x"}]}}, "z|a.b.0.c") == "x")
check("fill_link: empty when a part is missing", spec_run.fill_link("https://x/{id}", {"name": "a"}) == ""
      and spec_run.fill_link("https://x/{a.id}", {"a": {"id": 7}}) == "https://x/7")

# ------------------------------------------------------------------ rest: json
REST = {"requests": [{"url": BASE + "/api/search?q={term}", "items": "data.items", "title": "name|legalName",
                      "id": "number", "date": "registered", "link": BASE + "/rec/{number}", "label": "search"}]}
r, sc = G("rest", REST, "acme")
check("rest json: records from the items path", r["ok"] and r["count"] == 2 and r["records"][0]["title"] == "Acme Builders Ltd")
check("rest json: id, date and link template filled", r["records"][0]["id"] == "L-0" and r["records"][0]["date"] == "2020-01-01"
      and r["records"][0]["link"] == BASE + "/rec/L-0")
check("rest: form_used is {} for kinds other than form", r["form_used"] == {})
check("rest json: one request counted, logged in the scope", r["requests"] == 1 and len(sc.log) == 1 and not r["error"])
r, _ = G("rest", REST, "Acme Builders")
check("rest: the term is URL-quoted ('Acme Builders' finds one)", r["ok"] and [x["title"] for x in r["records"]] == ["Acme Builders Ltd"])
r, _ = G("rest", REST, "societe generale")
check("rest: matching folds case and accents", r["count"] == 1 and r["records"][0]["title"].startswith("Société"))
r, _ = G("rest", REST, "zqvx holdings 4417")
check("rest: nothing found is ok with 0 records", r["ok"] and r["count"] == 0 and not r["error"])
r, _ = G("rest", REST, "fuzzy")
check("rest match=fields: records without every word of the term are dropped", r["ok"] and r["count"] == 0)
api = json.loads(json.dumps(REST))
api["requests"][0]["match"] = "api"
r, _ = G("rest", api, "fuzzy")
check("rest match=api: every returned record is kept", r["ok"] and r["count"] == 2)
r, _ = G("rest", {"requests": [{"url": BASE + "/api/maybe-empty?q={term}", "items": "results", "title": "name",
                                "empty_status": [404]}]}, "zqvx")
check("rest: an empty_status answer is ok with 0 records", r["ok"] and r["count"] == 0 and not r["error"])
r, _ = G("rest", {"requests": [{"url": BASE + "/api/maybe-empty?q={term}", "items": "results", "title": "name"}]}, "zqvx")
check("rest: 404 without empty_status is an error", not r["ok"] and "404" in r["error"] and not r["blocked"])
r, _ = G("rest", {"requests": [{"url": BASE + "/api/broken?q={term}", "items": ""}]}, "acme")
check("rest: a 500 is an error, not blocked", not r["ok"] and "500" in r["error"] and not r["blocked"])
r, _ = G("rest", {"requests": [{"url": BASE + "/api/lines.csv?q={term}", "items": ""}]}, "acme")
check("rest: an answer that is not JSON is an error", not r["ok"] and "not JSON" in r["error"])
r, _ = G("rest", {"requests": [{"method": "POST", "url": BASE + "/api/post-search", "body": {"filter": {"name": "{term}"}},
                                "items": "hits", "title": "entityName", "id": "entityId"}]}, "Acme Holdings")
check("rest POST: JSON body with the raw term (not URL-quoted)", r["ok"] and r["count"] == 1 and r["records"][0]["id"] == "1"
      and POSTS[-1] == {"filter": {"name": "Acme Holdings"}})

# ------------------------------------------------------------------ rest: xml, csv_scan
r, _ = G("rest", {"requests": [{"url": BASE + "/api/entities.xml?q={term}", "format": "xml",
                                "items": "response.entities.entity", "title": "name", "id": "@id", "date": "date"}]}, "acme")
check("rest xml: elements read like govportal's xml_to_obj (attributes as @id)", r["ok"] and r["count"] == 2
      and r["records"][1] == {**r["records"][1], "title": "Acme Holdings", "id": "2", "date": "2022-01-01"})
r, _ = G("rest", {"requests": [{"url": BASE + "/api/lines.csv?q={term}", "format": "csv_scan", "id": "row.1",
                                "date": "row.2"}]}, "acme")
check("rest csv_scan: lines holding the term, title = the cell with it", r["ok"] and r["count"] == 2
      and r["records"][0]["title"] == "Acme Builders Ltd" and r["records"][0]["id"] == "L-0" and r["records"][0]["link"])

# ------------------------------------------------------------------ rest: refused before any request
for name, spec in {
    "auth at spec level": {"auth": {"type": "query", "env": "X"}, "requests": [{"url": BASE + "/api/search?q={term}"}]},
    "auth in a request": {"requests": [{"url": BASE + "/api/search?q={term}", "auth": {"type": "header"}}]},
    "an api_key parameter": {"requests": [{"url": BASE + "/api/search?q={term}&api_key=abc"}]},
    "a {key} placeholder": {"requests": [{"url": BASE + "/api/search?q={term}&k={key}"}]},
    "an Authorization header": {"requests": [{"url": BASE + "/api/search?q={term}", "headers": {"Authorization": "x"}}]},
}.items():
    r, sc = G("rest", spec, "acme")
    check(f"rest: needs key, refused without a request: {name}", r["blocked"].startswith("needs key") and not r["ok"]
          and r["requests"] == 0 and not sc.log)
r, _ = G("rest", {"requests": [{"url": BASE + "/api/search?q={term}", "headers": {"Accept": "application/json"},
                                "items": "data.items", "title": "legalName"}]}, "acme")
check("rest: an Accept header is allowed (and ignored)", r["ok"] and r["count"] == 2)
r, _ = G("rest", {"requests": [{"url": BASE + "/api/search?cik={cik}", "items": ""}]}, "acme")
check("rest: a request that needs an identifier is an error, no request", not r["ok"] and "identifier" in r["error"]
      and r["requests"] == 0)

# ------------------------------------------------------------------ blocked: strict
for path, want in (("/api/refused", "refused: HTTP 403"), ("/api/slow-down", "refused: HTTP 429"),
                   ("/api/needkey", "needs key: HTTP 401")):
    r, _ = G("rest", {"requests": [{"url": BASE + path + "?q={term}", "items": ""}]}, "acme")
    check(f"blocked: {path} -> {want}", r["blocked"].startswith(want) and not r["ok"] and r["error"])
r, _ = G("rest", {"requests": [{"url": BASE + "/api/refused?q={term}", "items": ""},
                               {"url": BASE + "/api/search?q={term}", "items": "data.items", "title": "legalName"}]}, "acme")
check("blocked: a refusal stops the search, the next request is not tried", r["blocked"].startswith("refused")
      and r["requests"] == 1 and not r["records"])
r, sc = G("html", {"url": BASE + "/private/search?q={term}"}, "acme")
check("blocked: robots.txt -> robots, nothing fetched", r["blocked"].startswith("robots") and not r["ok"] and r["requests"] == 0)
r, _ = G("html", {"url": BASE + "/bot?q={term}"}, "acme")
check("blocked: a bot check -> captcha", r["blocked"] == "captcha: Cloudflare check" and not r["ok"])
r, _ = G("html", {"url": BASE + "/to-login?q={term}"}, "acme")
check("blocked: a redirect to a login page -> login", r["blocked"].startswith("login") and not r["ok"])
a = fetch.Answer(BASE + "/x", final_url=BASE + "/x", status=200, ctype=H, body=b"<html><body><p>" + b"Results " * 300
                 + b"</p><form action='/contact' method=post><input name=email type=email><textarea name=message>"
                 b"</textarea><div class='g-recaptcha'></div></form></body></html>")
check("blocked_of: a CAPTCHA on a contact form under real results is not a block", spec_run.blocked_of(a) == "")
a = fetch.Answer(BASE + "/x", final_url=BASE + "/x", status=200, ctype=H, body=b"<html><body><p>" + b"Results " * 300
                 + b"</p><form action='/search'><input name=q><div class='g-recaptcha'></div></form></body></html>")
check("blocked_of: a CAPTCHA on the search form is a block", spec_run.blocked_of(a).startswith("captcha"))
check("blocked_of: 407 and 451 are refusals", spec_run.blocked_of(fetch.Answer("u", status=407)) == "refused: HTTP 407"
      and spec_run.blocked_of(fetch.Answer("u", status=451)) == "refused: HTTP 451")
check("blocked_of: a plain 200 JSON answer is fine", spec_run.blocked_of(
    fetch.Answer("u", status=200, ctype="application/json", body=b'{"a": 1}')) == "")
check("blocked_of: another site is an error, not a block", spec_run.blocked_of(
    fetch.Answer("u", error="another site: other.example.org")) == "")

# ------------------------------------------------------------------ html with the echo control
r, sc = G("html", {"url": BASE + "/search?q={term}"}, "Acme")
check("html: records are text windows around real mentions", r["ok"] and r["count"] == 2 and not r["echo"]
      and all("Acme" in x["title"] for x in r["records"]))
check("html: 4 mentions on the page, the 2 echoes of the query (title, heading; the search box is not text) are not records",
      len({x["title"] for x in r["records"]}) == 2 and all("Licence L-" in x["text"] for x in r["records"]))
check("html: a control search and the real search, two requests", r["requests"] == 2 and len(sc.log) == 2
      and "zq" in sc.log[0]["url"] and sc.log[0]["label"].endswith("control"))
check("html: link is the search page of the term", r["records"][0]["link"] == BASE + "/search?q=Acme")
r, _ = G("html", {"url": BASE + "/search?q={term}"}, "Zqvx Holdings 4417")
check("html: a fake name finds nothing beyond the echo -> echo True, 0 records", r["ok"] and r["count"] == 0 and r["echo"])
r, _ = G("html", {"url": BASE + "/echo-only?q={term}"}, "Acme")
check("html: a page that only repeats the query -> echo True, 0 records", r["ok"] and r["count"] == 0 and r["echo"])
r, _ = G("html", {"url": BASE + "/search?q={term}"}, "societe generale")
check("html: accent-folded mention, window keeps the original text", r["count"] == 1 and "Société Générale" in r["records"][0]["title"])
r, _ = G("html", {"url": BASE + "/search?q={term}"}, "Companies")
check("html: a filter-list entry with a count (facet) is not a record", r["ok"] and r["count"] == 0)
r, _ = G("html", {"url": BASE + "/search"}, "acme")
check("html: a url without {term} is an error", not r["ok"] and "{term}" in r["error"] and r["requests"] == 0)
r, _ = G("html", {"url": BASE + "/nowhere?q={term}"}, "acme")
check("html: a failed control search is an error (results cannot be told from an echo)", not r["ok"]
      and r["error"].startswith("control search failed") and r["requests"] == 1)

# ------------------------------------------------------------------ form
FORM = {"form_url": BASE + "/form", "form": {"id": "form1"}, "fields": {"ctl00$Name": "{term}"},
        "submit": {"ctl00$Search": "Search"}, "method": "post"}
POSTS.clear()
r, sc = G("form", FORM, "Acme")
check("form: hidden fields kept, term set, posted, results read like html", r["ok"] and r["count"] == 2 and not r["echo"])
check("form: the post carried __VIEWSTATE, __EVENTVALIDATION, the select's value and the button",
      POSTS[-1].get("__EVENTVALIDATION") == "ev9" and POSTS[-1].get("ctl00$Type") == "ALL"
      and POSTS[-1].get("ctl00$Search") == "Search" and POSTS[-1].get("ctl00$Name") == "Acme" and "active" not in POSTS[-1])
check("form: a control search too (form page once, control post, real post)", r["requests"] == 3
      and POSTS[0]["ctl00$Name"].startswith("zq") and [x["method"] for x in sc.log] == ["GET", "POST", "POST"])
check("form: POST records link to the form page", r["records"][0]["link"] == BASE + "/form")
check("form: form_used gives the index of the form on the page and the submit sent",
      r["form_used"] == {"index": 1, "submit": {"ctl00$Search": "Search"}})
r, _ = G("form", FORM, "Zqvx Holdings 4417")
check("form: a fake name -> echo True, 0 records", r["ok"] and r["count"] == 0 and r["echo"])
nosub = {k: v for k, v in FORM.items() if k not in ("submit", "form")}
POSTS.clear()
r, _ = G("form", nosub, "Gamma")
check("form: without form/submit in the spec, the form holding the fields and its submit button are used",
      r["count"] == 1 and POSTS[-1].get("ctl00$Search") == "Search")
check("form: form_used names the form and button picked by code (index 1, not forms[0])",
      r["form_used"] == {"index": 1, "submit": {"ctl00$Search": "Search"}})
r, _ = G("form", {"form_url": BASE + "/form-get", "fields": {"q": "{term}"}, "method": "get"}, "Beta")
check("form GET: sent as a query string", r["ok"] and r["count"] == 1 and r["records"][0]["link"].startswith(BASE + "/search?q=Beta"))
check("form GET: form_used index 0, no submit (the button has no name)", r["form_used"] == {"index": 0, "submit": {}})

# only search forms are sent, never a contact or other form
POSTS.clear()
r, _ = G("form", {"form_url": BASE + "/contact-form", "fields": {"name": "{term}"}}, "acme")
check("form: no search form on the page -> error, nothing posted (no fallback to forms[0])", not r["ok"]
      and r["error"].startswith("not a search form") and not r["blocked"] and r["requests"] == 1 and not POSTS)
r, _ = G("form", {"form_url": BASE + "/contact-form", "form": {"id": "contact"}, "fields": {"name": "{term}"}}, "acme")
check("form: a contact form named by id -> error 'not a search form: a contact form', nothing posted",
      r["error"].startswith("not a search form: a contact form") and r["requests"] == 1 and r["form_used"] == {})
r, _ = G("form", {"form_url": BASE + "/plain-form", "form": {"index": 0}, "fields": {"zip": "{term}"}}, "acme")
check("form: a form with no search field, action or id -> error, nothing sent", r["error"].startswith("not a search form")
      and "no search field" in r["error"] and r["requests"] == 1)
r, _ = G("form", {**FORM, "fields": {"ctl00$Name": "{term}", "email": "x@example.org"}}, "acme")
check("form: a spec that sets a contact field (email) -> error, nothing posted", r["error"].startswith("not a search form")
      and "email" in r["error"] and r["requests"] == 1)
fp = spec_run.Forms()
fp.feed(FORM_PAGE)
check("pick: with fields on no form, falls back to the first search form, not forms[0] (a newsletter form)",
      spec_run.pick(fp.forms, {}, {"nothing": "{term}"}) is fp.forms[1])
fp = spec_run.Forms()
fp.feed(CONTACT_FORM + PLAIN_FORM)
check("pick: no search form on the page -> None", spec_run.pick(fp.forms, {}, {"name": "{term}"}) is None)
fp = spec_run.Forms()
fp.feed("<form class='site-search' action='/go'><input name='x'></form><form action='/go'><input name='x' type='search'>"
        "</form><form action='/go'><input name='x' placeholder='Search records'></form>"
        "<form action='/go'><input name='x'><input name='phone'></form><form action='/go'><input name='x'></form>")
check("not_search_form: search class, type search or a search hint make a search form; a phone field or nothing does not",
      [bool(spec_run.not_search_form(f)) for f in fp.forms] == [False, False, False, True, True])
POSTS.clear()
r, sc = G("form", {"form_url": BASE + "/login-form", "fields": {"name": "{term}"}}, "acme")
check("form: a password field -> blocked login, nothing posted", r["blocked"].startswith("login") and not r["ok"]
      and not POSTS and r["requests"] == 1)
r, sc = G("form", {"form_url": BASE + "/captcha-form", "fields": {"name": "{term}"}}, "acme")
check("form: a CAPTCHA on the form -> blocked captcha, nothing posted", r["blocked"].startswith("captcha") and not r["ok"]
      and not POSTS)
r, _ = G("form", {**FORM, "form": {"id": "missing"}}, "acme")
check("form: a form that is not on the page is an error", not r["ok"] and "not found" in r["error"])
r, _ = G("form", {**FORM, "form_url": BASE + "/bot"}, "acme")
check("form: a bot check on the form page -> blocked", r["blocked"].startswith("captcha"))

# ------------------------------------------------------------------ bulk
r, _ = G("bulk", {"files": [{"url": BASE + "/files/licensees.csv", "format": "csv", "max_mb": 20}]}, "acme")
check("bulk csv: rows holding every word of the term", r["ok"] and r["count"] == 2 and r["records"][0]["title"] == "Acme Builders Ltd")
check("bulk csv: id and date from their columns, link = the file", r["records"][0]["id"] == "L-0"
      and r["records"][0]["date"] == "2024-01-01" and r["records"][0]["link"] == BASE + "/files/licensees.csv")
r, _ = G("bulk", {"files": [{"url": BASE + "/files/licensees.csv", "format": "csv"}]}, "acme holdings")
check("bulk: a two-word term keeps only rows with both words", r["count"] == 1 and r["records"][0]["title"] == "Acme Holdings")
r, sc = G("bulk", {"files": [{"from_page": BASE + "/files", "link_pattern": r"\.(csv|tsv|json)$", "format": "csv"}]}, "acme")
check("bulk from_page: linked files matching the pattern, at most 3", r["requests"] == 4 and r["ok"]
      and not any("xlsx" in x["url"] for x in sc.log))
r, _ = G("bulk", {"files": [{"from_page": BASE + "/files", "link_pattern": r"(a+)+$", "format": "csv"}]}, "acme")
check("bulk from_page: an unsafe link_pattern (nested quantifiers) -> error, no request", not r["ok"]
      and "nested quantifiers" in r["error"] and r["requests"] == 0 and not r["blocked"])
r, _ = G("bulk", {"files": [{"url": BASE + "/files/licensees.csv", "format": "csv"},
                            {"from_page": BASE + "/files", "link_pattern": "([", "format": "csv"}]}, "acme")
check("bulk from_page: a broken link_pattern -> error, no request (not even for the other files)", not r["ok"]
      and "not a valid regex" in r["error"] and r["requests"] == 0)
r, _ = G("bulk", {"files": [{"url": BASE + "/files/old.tsv", "format": "tsv"}]}, "gamma")
check("bulk tsv", r["ok"] and r["count"] == 1 and r["records"][0]["title"] == "Gamma Construction")
r, _ = G("bulk", {"files": [{"url": BASE + "/files/people.json", "format": "json"}]}, "acme")
check("bulk json: rows of the first list", r["ok"] and r["count"] == 1 and r["records"][0]["id"] == "J1")
r, _ = G("bulk", {"files": [{"url": BASE + "/files/list.xlsx", "format": "xlsx"}]}, "acme")
check("bulk: xlsx is not run here", not r["ok"] and "format xlsx not supported by govonboard" in r["error"] and r["requests"] == 0)
r, _ = G("bulk", {"files": [{"url": BASE + "/files/big.csv", "format": "csv"}]}, "acme")
check("bulk: at most 200 records", r["ok"] and r["count"] == 200)
r, _ = G("bulk", {"files": [{"url": BASE + "/files/big.csv", "format": "csv", "max_mb": 0.001}]}, "acme")
check("bulk: a file over max_mb is not read", not r["ok"] and "bigger than" in r["error"])
r, _ = G("bulk", {"files": [{"url": BASE + "/private/x.csv", "format": "csv"}]}, "acme")
check("bulk: robots.txt -> blocked", r["blocked"].startswith("robots"))

# ------------------------------------------------------------------ platform
r, sc = G("platform", {"platform": "socrata", "base": BASE}, "acme")
check("platform socrata: rows of the data set with a name column (like govportal), a fuzzy near miss dropped",
      r["ok"] and r["count"] == 1 and r["records"][0]["title"] == "ACME Builders Ltd" and r["records"][0]["id"] == "abcd-1234:row-1"
      and r["records"][0]["link"] == BASE + "/d/abcd-1234" and "/api/catalog/v1?domains=127.0.0.1" in sc.log[0]["url"]
      and not any("tree-0001" in x["url"] for x in sc.log))
r, sc = G("platform", {"platform": "ckan", "base": BASE}, "acme")
check("platform ckan: data sets naming the company, and datastore rows of a subject table",
      r["ok"] and [x["id"] for x in r["records"]] == ["licences-2024", "res-9:7"]
      and r["records"][0]["link"] == BASE + "/dataset/licences-2024" and "package_search?q=%22acme%22" in sc.log[0]["url"])
r, _ = G("platform", {"platform": "ods", "base": BASE}, "acme")
check("platform ods: records of a data set with a name field, where=search(*,\"term\")",
      r["ok"] and r["count"] == 1 and r["records"][0]["title"] == "Acme Supply Co" and r["records"][0]["link"] == BASE + "/explore/dataset/vendors/")
r, _ = G("platform", {"platform": "arcgis_hub", "base": BASE}, "acme")
check("platform arcgis_hub: dataset items", r["ok"] and r["records"][0]["link"] == "https://hub.example.gov/datasets/f1")
r, _ = G("platform", {"platform": "legistar", "base": BASE}, "acme")
check("platform legistar: not searched by name (ok, 0 records, no request)", r["ok"] and r["count"] == 0
      and r["error"] == "platform search not by name" and r["requests"] == 0)
r, _ = G("platform", {"platform": "wordpress", "base": BASE}, "acme")
check("platform: an unknown platform is an error", not r["ok"] and "unknown platform" in r["error"])

# ------------------------------------------------------------------ code (sandbox)
CODE = f"""
def search(query, fetch):
    a = fetch("{BASE}/api/search", params={{"q": query}})
    if not a.ok:
        return []
    return [{{"name": r["legalName"], "id": r["number"], "url": "{BASE}/rec/" + r["number"], "city": "X"}}
            for r in a.json()["data"]["items"]]
"""
r, sc = G("code", {"code": CODE, "post_ok": []}, "acme")
check("code: rows from the sandbox become records (title = name, link = url)", r["ok"] and r["count"] == 2
      and r["records"][0]["title"] == "Acme Builders Ltd" and r["records"][0]["link"] == BASE + "/rec/L-0"
      and r["records"][0]["id"] == "L-0" and "city: X" in r["records"][0]["text"])
check("code: its fetch went through fetch.py and was counted", r["requests"] == 1 and any("/api/search" in x["url"] for x in sc.log))
r, _ = G("code", {"code": f"def search(query, fetch):\n    fetch('{BASE}/bot')\n    return [{{'name': 'x'}}]"}, "acme")
check("code: a bot check seen by the code -> blocked captcha", r["blocked"].startswith("captcha") and not r["ok"] and not r["records"])
r, _ = G("code", {"code": f"def search(query, fetch):\n    a = fetch('{BASE}/api/refused')\n    return []"}, "acme")
check("code: a 403 seen by the code -> blocked refused", r["blocked"].startswith("refused") and not r["ok"])
r, _ = G("code", {"code": f"def search(query, fetch):\n    a = fetch('{BASE}/private/x')\n    return []"}, "acme")
check("code: robots.txt seen by the code -> blocked robots", r["blocked"].startswith("robots"))
r, _ = G("code", {"code": "import os\ndef search(query, fetch):\n    return []"}, "acme")
check("code: code the check refuses is an error", not r["ok"] and r["error"].startswith("code check:") and not r["blocked"])

# ------------------------------------------------------------------ the result shape, always
r, _ = G("nonsense", {}, "acme")
check("an unknown kind is an error, not a crash", not r["ok"] and "unknown kind" in r["error"])
r, _ = G("rest", {"requests": [{"url": BASE + "/api/search?q={term}", "items": "data.items", "title": "legalName"}]}, "  ")
check("an empty term is an error", not r["ok"] and r["error"] == "empty search term")
r, _ = G("rest", {"requests": [{"url": BASE + "/api/search?q={term}", "items": 5}]}, "acme")
check("a broken spec is an error in the result, never an exception", isinstance(r, dict) and set(r) == KEYS)
r, _ = G("rest", REST, "acme", max_requests=0)
check("the request budget is kept (error, not blocked)", not r["ok"] and "budget" in r["error"] and not r["blocked"])
check(f"every result has the exact Search shape ({len(ALL)} results)", all(shape_ok(x) for x in ALL))
check("blocked results are never ok", all(not x["ok"] for x in ALL if x["blocked"]))

srv.shutdown()
print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)

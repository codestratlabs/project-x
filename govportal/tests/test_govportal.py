"""Government-portal connector, offline (canned answers, no network): countries, the company card, matching,
the switch, connector assignment, the REST spec engine, the search-page echo check.

    python govportal/tests/test_govportal.py
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govportal import core, location, runner  # noqa: E402
from govportal.connectors import html, rest  # noqa: E402
from govportal.core import Company, Resp, judge  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


# 1. country of a website (master Level + Jurisdiction)
for lv, j, host, want in [("Federal (US)", "US", "sam.gov", ("US", "")), ("State (US)", "NY", "data.ny.gov", ("US", "NY")),
                          ("City / county (US)", "CA - Berkeley", "x", ("US", "CA")),
                          ("Foreign state/province", "Canada - BC", "orgbook.gov.bc.ca", ("CA", "BC")),
                          ("Foreign national", "UK", "x", ("GB", "")), ("Foreign national", "France", "x", ("FR", "")),
                          ("International body", "EU", "ted.europa.eu", ("EU", "")),
                          ("International body", "Europe / global", "epo.org", ("INTL", "")),
                          ("International body", "Global", "api.gleif.org", ("INTL", ""))]:
    check(f"site_country {j}", location.site_country(lv, j, host), want)

# 2. allowed countries: the company's, international bodies, EU institutions only for EU members
s = {"include_international": True, "include_eu": True}
check("allowed US", location.allowed_countries(["US"], s), {"US", "INTL"})
check("allowed FR", location.allowed_countries(["FR"], s), {"FR", "INTL", "EU"})
check("allowed no intl", location.allowed_countries(["US"], {"include_international": False}), {"US"})

# 3. the company card: incorporation country + principal place of business
import openpyxl  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    p = Path(d) / "cards.xlsx"
    wb = openpyxl.Workbook()
    v = wb.active
    v.title = "Company_Card_View"
    v.append(["company_id", "CIKs", "fd_principal_place_of_business_latest"])
    v.append(["C1", "0001708893", "8602 COMMERCE COURT, BURNABY, BRITISH COLUMBIA V5A 4N6, CANADA [S1, 2020-01-01]"])
    v.append(["C2", "0001587468", "160 SPEAR STREET, SAN FRANCISCO, CALIFORNIA 94105, UNITED STATES [S2, 2026-01-01]"])
    cl = wb.create_sheet("Company_Legal_Entities")
    cl.append(["company_id", "legal_entity_id"])
    cl.append(["C1", "L1"])
    cl.append(["C2", "L2"])
    le = wb.create_sheet("Legal_Entities")
    le.append(["legal_entity_id", "legal_name", "jurisdiction_country", "jurisdiction_state"])
    le.append(["L1", "Lungpacer Medical, Inc.", "CANADA", "BRITISH COLUMBIA"])
    le.append(["L2", "Databricks, Inc.", "UNITED STATES", "DELAWARE"])
    ad = wb.create_sheet("Addresses")
    ad.append(["subject_id", "address_type", "state", "country"])
    ad.append(["L1", "principal_place_of_business", "PENNSYLVANIA", "UNITED STATES"])
    wb.save(p)
    lp = location.company_location("1708893", str(p))
    check("card lungpacer countries", lp["countries"], ["CA", "US"])
    db = location.company_location("0001587468", str(p))
    check("card databricks countries", db["countries"], ["US"])
    check("card databricks states", db["states"], ["US/DE", "US/CA"])
    check("card unknown", location.company_location("999", str(p))["countries"], [])
    # the card wins over the config's "countries"; the config is the fallback when the card lacks the CIK
    import argparse as _ap
    import govportal.__main__ as _gm
    _cfgp = Path(d) / "c.json"
    from govportal.core import px as _px
    _orig_cp = _px.config_path
    try:
        _cfgp.write_text(json.dumps({"countries": ["US"], "company": {"cik": "0001708893"}}))
        _px.config_path = lambda co: _cfgp
        _a = _ap.Namespace(company="lungpacer", all_countries=False, country="", card=str(p))
        _l = _gm.location_of(_a)
        check("card wins over config", (_l["countries"], _l["source"].startswith("company card")), (["CA", "US"], True))
        _cfgp.write_text(json.dumps({"countries": ["US"], "company": {"cik": "999"}}))
        check("config when the card lacks the CIK", _gm.location_of(_a)["source"], "company config")
        _a.country = "FR"
        check("--country wins", _gm.location_of(_a)["countries"], ["FR"])
    finally:
        _px.config_path = _orig_cp

# 4. matching: own name, a name that only contains it, identifiers
co = Company("databricks", "Databricks", re.compile("data ?bricks?", re.I), ["Databricks"],
             {"cik10": ["0001587468"], "ein": ["462972184"], "uei": [], "lei": []})
check("judge own name", judge({"name": "DATABRICKS FEDERAL LLC"}, co)[0], "name match")
check("judge look-alike", judge({"name": "YIELDMAX DATABRICKS OPTION INCOME ETF"}, co)[0], "mentions name")
check("judge EIN", judge({"ein": "46-2972184", "name": "x"}, co)[0], "id match")
check("judge none", judge({"name": "Snowflake Inc."}, co), ("", ""))
check("judge full text", judge({"title": "Rule"}, co, trust_api=True)[0], "full-text hit")

# 5. switch: settings.json, overridden by PX_GOV_PORTALS
os.environ["PX_GOV_PORTALS"] = "1"
check("switch env on", core.load_settings()["enabled"], True)
os.environ["PX_GOV_PORTALS"] = "0"
check("switch env off", core.load_settings()["enabled"], False)
del os.environ["PX_GOV_PORTALS"]
os.environ["PX_GOV_CONNECTORS"] = "rest"
check("connector switch", core.load_settings()["connectors"]["socrata"], False)
del os.environ["PX_GOV_CONNECTORS"]

# 6. which connector serves a website
st = core.load_settings()
specs = {"api.gleif.org": ("rest", "gleif")}
for site, want in [({"host": "data.ny.gov", "api": "Yes", "api_endpoint": "https://data.ny.gov/resource/<id>.json?$q=",
                     "access_plan": "API + bulk download"}, "socrata"),
                   ({"host": "cabq.legistar.com", "api": "Yes", "api_endpoint": "", "access_plan": "API"}, "legistar"),
                   ({"host": "api.gleif.org", "api": "Yes", "api_endpoint": "", "access_plan": "API"}, "rest"),
                   ({"host": "x.gov", "government": "No", "access_plan": "Skip: not government"}, "skip"),
                   ({"host": "y.gov", "api": "No", "access_plan": "Not automatable: CAPTCHA, bot check or login"}, "manual"),
                   ({"host": "z.gov", "api": "Yes", "api_endpoint": "x", "access_plan": "API"}, "manual")]:
    check(f"assign {site['host']}", runner.assign(site, st, specs)[0], want)

# 6b. enabled_hosts: only the listed websites are searched; empty = all; --only is not narrowed by it
_all = {s["host"]: c for s, c, *_ in runner.plan_sites({**st, "enabled_hosts": []})}
_one = {s["host"]: (c, w) for s, c, _, w in runner.plan_sites({**st, "enabled_hosts": ["api.gleif.org"]})}
check("enabled_hosts: listed site as before", _one["api.gleif.org"][0], _all["api.gleif.org"])
check("enabled_hosts: every other site skipped", {v for h, v in _one.items() if h != "api.gleif.org"},
      {("skip", "not in settings.json enabled_hosts")})
check("enabled_hosts: --only wins", [c for _, c, *_ in runner.plan_sites({**st, "enabled_hosts": ["api.gleif.org"]},
                                                                        {"data.ny.gov"})], [_all["data.ny.gov"]])
check("enabled_hosts: every name is in sites.json", set(st.get("enabled_hosts") or []) - set(_all), set())


# 7. REST spec engine with canned answers
class FakeHttp:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def request(self, method, url, body=None, **kw):
        self.calls.append((method, url, body))
        for k, (status, payload) in self.answers.items():
            if k in url:
                data = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
                return Resp(url, status, data.encode() if isinstance(data, str) else data, "application/json")
        return Resp(url, 404, b"{}")

    def allowed(self, url):
        return True


class Ctx:
    def __init__(self, http, company):
        self.http, self.company, self.settings = http, company, st


rest.SPECS["t_lei"] = {"title": "t", "hosts": [], "requests": [
    {"url": "https://x.test/lei?q={term}", "items": "data", "title": "attributes.name", "id": "id",
     "provides": {"lei": "id"}}]}
co.ids["lei"] = []
http = FakeHttp({"x.test/lei": (200, {"data": [{"id": "LEI_ETF", "attributes": {"name": "YIELDMAX DATABRICKS ETF"}},
                                               {"id": "LEI_OWN", "attributes": {"name": "Databricks, Inc."}},
                                               {"id": "LEI_OTHER", "attributes": {"name": "Snowflake Inc."}}]})})
o = rest.run_spec("t_lei", Ctx(http, co))
check("rest kept", len(o.records), 2)
check("rest provides only own name", co.ids["lei"], ["LEI_OWN"])
check("rest url quoted", http.calls[0][1], "https://x.test/lei?q=Databricks")

rest.SPECS["t_need"] = {"title": "t", "hosts": [], "requests": [{"url": "https://x.test/uei/{uei}", "items": ""}]}
check("rest needs identifier", rest.run_spec("t_need", Ctx(FakeHttp({}), co)).status, "needs identifier")
rest.SPECS["t_key"] = {"title": "t", "hosts": [], "auth": {"type": "query", "env": "PX_TEST_NO_SUCH_KEY"},
                       "requests": [{"url": "https://x.test/k?api_key={key}", "items": ""}]}
check("rest needs key", rest.run_spec("t_key", Ctx(FakeHttp({}), co)).status, "needs key")
rest.SPECS["t_rows"] = {"title": "t", "hosts": [], "requests": [
    {"method": "POST", "url": "https://x.test/rows", "body": {"SEARCH_VALUE": "{term}"}, "items": "rows",
     "dict_items": True, "title": "TITLE.0", "id": "ID"}]}
h = FakeHttp({"x.test/rows": (200, {"rows": {"1": {"TITLE": ["Databricks, Inc. (4698905)"], "ID": 1}}})})
o = rest.run_spec("t_rows", Ctx(h, co))
check("rest dict rows", [r["id"] for r in o.records], ["1"])
check("rest POST body filled", h.calls[0][2], {"SEARCH_VALUE": "Databricks"})
rest.SPECS["t_page"] = {"title": "t", "hosts": [], "requests": [
    {"url": "https://x.test/feed?q={term}", "items": "", "title": "n", "paginate": {"param": "start", "step": 2, "max_pages": 5}}]}
pages = {"start=2": (200, [{"n": "Databricks 3"}]), "x.test/feed": (200, [{"n": "Databricks 1"}, {"n": "Databricks 2"}])}
o = rest.run_spec("t_page", Ctx(FakeHttp(pages), co))
check("rest pagination", len(o.records), 3)
rest.SPECS["t_404"] = {"title": "t", "hosts": [], "requests": [{"url": "https://x.test/none", "items": "", "empty_status": [404]}]}
check("rest 404 is no data", rest.run_spec("t_404", Ctx(FakeHttp({}), co)).status, "no data")
check("efts link", rest.efts_link({"_id": "0001213900-26-088459:ea0301670.htm", "_source": {"ciks": ["0001884021"]}}),
      "https://www.sec.gov/Archives/edgar/data/1884021/000121390026088459/ea0301670.htm")

# 8. search page: data only when the name appears more often than the page echoes a query
html.SPECS["t_html"] = {"title": "t", "hosts": [], "url": "https://x.test/search?q={term}"}


class EchoHttp(FakeHttp):
    def __init__(self, extra):
        super().__init__({})
        self.extra = extra

    def request(self, method, url, body=None, **kw):
        term = url.split("q=")[1]
        page = f"<html><title>Results for {term}</title><input value='{term}'><p>You searched {term}</p>{self.extra}</html>"
        return Resp(url, 200, page.encode(), "text/html")


check("html echo only", html.run_spec("t_html", Ctx(EchoHttp(""), co)).status, "no data")
check("html real mention", html.run_spec("t_html", Ctx(EchoHttp("<td>DATABRICKS INC, contract 42</td>"), co)).status, "data")

for k in [k for k in rest.SPECS if k.startswith("t_")]:
    del rest.SPECS[k]
print("\n".join(fails) if fails else "all govportal checks passed")


# 9. list pages, replayed search forms and bulk files (new connector types)
from govportal.connectors import bulk as bulk_mod, form as form_mod  # noqa: E402

fails2 = []
html.SPECS["t_list"] = {"title": "WARN list", "hosts": [], "list": True, "url": "https://x.test/warn"}


class ListHttp(FakeHttp):
    def request(self, method, url, body=None, **kw):
        return Resp(url, 200, b"<table><tr><td>Acme</td></tr><tr><td>Databricks, Inc.</td><td>120 layoffs</td></tr></table>",
                    "text/html")


o = html.run_spec("t_list", Ctx(ListHttp({}), co))
if (o.status, len(o.records)) != ("data", 1):
    fails2.append(f"list page: {o.status} {len(o.records)}")
del html.SPECS["t_list"]

form_mod.SPECS["t_form"] = {"title": "t", "hosts": [], "form_url": "https://x.test/search.aspx",
                            "fields": {"txtName": "{term}"}, "submit": {"btnSearch": "Search"}}


class FormHttp(FakeHttp):
    def request(self, method, url, body=None, form=None, **kw):
        self.calls.append((method, url, form))
        if method == "GET":
            return Resp(url, 200, b"<form id='f' method='post' action='results.aspx'><input type='hidden' name='__VIEWSTATE'"
                                  b" value='VS1'><input name='txtName' value=''><input type='submit' name='btnSearch'></form>",
                        "text/html")
        term = form["txtName"]
        rows = "<td>DATABRICKS, INC. - Active</td>" if term == "Databricks" else ""
        return Resp(url, 200, f"<h1>Results for {term}</h1><input value='{term}'>{rows}".encode(), "text/html")


fh = FormHttp({})
o = form_mod.run_spec("t_form", Ctx(fh, co))
posts = [c for c in fh.calls if c[0] == "POST"]
if o.status != "data":
    fails2.append(f"form replay status {o.status}")
if not posts or posts[-1][2].get("__VIEWSTATE") != "VS1" or posts[-1][1] != "https://x.test/results.aspx":
    fails2.append(f"form replay request {posts[-1] if posts else None}")
del form_mod.SPECS["t_form"]

with tempfile.TemporaryDirectory() as d:
    csvf = Path(d) / "warn.csv"
    csvf.write_text("Company,City,Date\nAcme Corp,Reno,2026-01-02\nDATABRICKS INC,San Francisco,2026-02-03\n", encoding="utf-8")

    class BulkHttp(FakeHttp):
        def download(self, url, dest, **kw):
            return csvf, ""

    bulk_mod.SPECS["t_bulk"] = {"title": "t", "hosts": [], "files": [{"url": "https://x.test/warn.csv", "format": "csv"}]}
    o = bulk_mod.run_spec("t_bulk", Ctx(BulkHttp({}), co))
    if (o.status, len(o.records), o.records[0]["raw"].get("City") if o.records else None) != ("data", 1, "San Francisco"):
        fails2.append(f"bulk csv: {o.status} {[r['raw'] for r in o.records]}")
    del bulk_mod.SPECS["t_bulk"]

print("\n".join(fails2) if fails2 else "list / form / bulk checks passed")

# ---------------------------------------------------------------- isolation from the main pipeline
import re as _re  # noqa: E402
import sys as _sys  # noqa: E402
from govportal import core as _core, mainlib as _ml  # noqa: E402

fails3 = []
_repo = Path(__file__).resolve().parents[2]
for _f in list((_repo / "pipeline").rglob("*.py")) + list((_repo / "tools").rglob("*.py")):     # the pipeline never imports govportal
    if _re.search(r"^\s*(import govportal|from govportal)", _f.read_text(encoding="utf-8", errors="replace"), _re.M):
        fails3.append(f"isolation: {_f.relative_to(_repo)} imports govportal")
_argv = list(_sys.argv)
_va = _ml.load("evidence/validate_all")                       # the script part of a step never runs in govportal
if hasattr(_va, "E") or hasattr(_va, "co") or _sys.argv != _argv or "dates_of" not in vars(_va):
    fails3.append("isolation: loading validate_all ran its script part (or lost its helpers)")
_gone = _ml.load("evidence/no_such_step")                     # a missing pipeline file gives an empty module
if not _gone.error:
    fails3.append("isolation: a missing pipeline file did not give an empty module")
_co = _core.Company("x", "Arize", _re.compile(r"\barize\b", _re.I), ["Arize"], {}, ["Swift Ventures Arize"])
check3 = [("trademark", _core.set_aside("Arize® products", _co).startswith("trademark")),
          ("other organisation", _core.set_aside("Swift Ventures Arize LLC", _co).startswith("look-alike")),
          ("the company", _core.set_aside("Arize AI, Inc.", _co) == "")]
for _n, _ok in check3:
    if not _ok:
        fails3.append(f"look-alike rule: {_n}")
_saved, _core.fv = _core.fv, None                             # the main pipeline's rules unavailable: govportal runs on
try:
    if _core.set_aside("Arize® products", _co) != "" or _core.other_orgs("x", set()) != []:
        fails3.append("isolation: without the main pipeline's rules govportal did not run on")
finally:
    _core.fv = _saved
print("\n".join(fails3) if fails3 else "isolation checks passed")

# ---------------------------------------------------------------- review fixes (PR #11): each a reviewer's failure case
import io as _io  # noqa: E402
import urllib3 as _u3  # noqa: E402
from govportal import report as _report  # noqa: E402
from govportal.connectors import form as _form, socrata as _soc  # noqa: E402

fails4 = []


def check4(name, got, want):
    if got != want:
        fails4.append(f"{name}: got {got!r}, want {want!r}")


UA = "project-x-govportal/0.1 (public-records research)"
R = core.Robots
eeoc = R("User-agent: *\nDisallow: /admin\n\n# news\n\nDisallow: /newsroom/search\n")       # rules after blank lines
check4("robots blank lines", R.can_fetch(eeoc, UA, "https://x/newsroom/search?keywords=Kalshi"), False)
dod = R("User-agent: *\nDisallow: /*/Term/*\n")                                             # wildcard
check4("robots wildcard", dod.can_fetch(UA, "https://x/Search-Results/Term/2586/Databricks/"), False)
lng = R("User-agent: *\nAllow: /\nDisallow: /search\n")                                     # longest match wins
check4("robots longest match", lng.can_fetch(UA, "https://x/search?q=a"), False)
check4("robots allow elsewhere", lng.can_fetch(UA, "https://x/about"), True)
bom = R("﻿User-agent: *\nDisallow: /q\n")                                               # BOM before the first line
check4("robots BOM", bom.can_fetch(UA, "https://x/q?x=1"), False)
dol = R("User-agent: *\nDisallow: /*.pdf$\n")
check4("robots $ end", (dol.can_fetch(UA, "https://x/a.pdf"), dol.can_fetch(UA, "https://x/a.pdf?x")), (False, True))
own = R("User-agent: project-x-govportal\nDisallow: /\n\nUser-agent: *\nAllow: /\n")         # our own group first
check4("robots own group", own.can_fetch(UA, "https://x/a"), False)
check4("robots crawl-delay", R("User-agent: *\nCrawl-delay: 10\n").delay(UA), 10.0)


class _Sess:
    """A requests.Session stand-in: answers by URL part, or raises while the body is read."""
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def request(self, method, url, **kw):
        self.calls.append(url)
        for k, v in self.answers.items():
            if k in url:
                return v(url) if callable(v) else v
        return _Raw(404, b"")


class _Raw:
    def __init__(self, status, body=b"", exc=None):
        self.status_code, self.headers, self._b, self._exc = status, {}, body, exc
        self.raw = self

    def read(self, n, decode_content=True):
        if self._exc:
            raise self._exc
        return self._b

    def close(self):
        pass


def _http(answers, disabled=()):
    stt = json.loads(json.dumps(st))
    stt["http"]["retries"] = 0
    stt["disabled_hosts"] = list(disabled)
    h = core.Http(stt, use_cache=False)
    h.s = _Sess(answers)
    return h


h = _http({"robots.txt": _Raw(503)})                                                         # unreachable robots.txt
check4("robots unreachable -> disallow", h.allowed("https://wa.test/search?q=x"), False)
h = _http({"robots.txt": _Raw(200, b"User-agent: *\nCrawl-delay: 7\n")})
h.allowed("https://slow.test/a")
check4("crawl-delay becomes the gap", h._gap("slow.test"), 7.0)
h = _http({"/data": _Raw(200, exc=_u3.exceptions.ProtocolError("Connection broken: IncompleteRead"))})
r = h.request("GET", "https://api.test/data")                                               # error while reading the body
check4("body-read error caught", (r.status, bool(r.error), len(h.log)), (0, True, 1))
h = _http({}, disabled=["api.usaspending.gov"])
r = h.request("GET", "https://api.usaspending.gov/x")
check4("disabled host never called", (r.status, h.s.calls), (0, []))

# look-alike screen on whole records
co3 = Company("horizon3_ai", "Horizon3 AI", re.compile(r"horizon ?3", re.I), ["Horizon3 AI", "Horizon3"], {"lei": []},
              ["Horizon3 Investment Management LLP"])
page = {"match": "page mention", "matched": "HORIZON3", "raw": None,
        "title": "Registered adviser HORIZON3 INVESTMENT MANAGEMENT LLP, London"}
check4("page record look-alike", core.set_aside_record(page, co3).startswith("look-alike"), True)
db = Company("databricks", "Databricks", re.compile(r"databricks", re.I), ["Databricks"], {}, [])
own_tm = {"match": "name match", "matched": "Databricks® Data Intelligence Platform subscription",
          "raw": {"vendor_name": "DATABRICKS INC", "description": "Databricks® Data Intelligence Platform subscription"}}
check4("own trademarked product kept", core.set_aside_record(own_tm, db), "")
only_tm = {"match": "page mention", "matched": "Arize", "raw": None, "title": "Buy Arize® products for cards"}
ar = Company("arize_ai", "Arize", re.compile(r"\barize\b", re.I), ["Arize"], {}, [])
check4("brand-only page set aside", core.set_aside_record(only_tm, ar).startswith("trademark"), True)

# identity: a look-alike's identifier is never adopted
rest.SPECS["t_lei3"] = {"title": "t", "hosts": [], "requests": [
    {"url": "https://x.test/lei3?q={term}", "items": "data", "title": "attributes.name", "id": "id", "provides": {"lei": "id"}}]}
http3 = FakeHttp({"x.test/lei3": (200, {"data": [{"id": "LEI_OTHER", "attributes": {"name": "HORIZON3 INVESTMENT MANAGEMENT LLP"}},
                                                 {"id": "LEI_OWN", "attributes": {"name": "Horizon3 AI, Inc."}}]})})
rest.run_spec("t_lei3", Ctx(http3, co3))
check4("identity skips look-alike", co3.ids["lei"], ["LEI_OWN"])
del rest.SPECS["t_lei3"]

# echo check: a failed control search reads nothing
html.SPECS["t_echo"] = {"title": "t", "hosts": [], "url": "https://s.test/search?q={term}"}
http4 = FakeHttp({"zq": (503, b"down"), "s.test/search": (200, b"<p>Results for Databricks</p><p>No records found for Databricks</p>")})
o = html.run_spec("t_echo", Ctx(http4, db))
check4("failed control -> no data", (o.status != "data", len(o.records)), (True, 0))
del html.SPECS["t_echo"]

# workbook cells: control characters and formulas
import openpyxl as _ox  # noqa: E402
wb = _ox.Workbook()
_report._sheet(wb.active, ["title", "matched"], [{"title": "DATABRICKS INC\x02 contract", "matched": "=Kalshi&page=2 Results"}])
c1, c2 = wb.active["A2"], wb.active["B2"]
check4("control char removed", "\x02" in c1.value, False)
check4("formula text kept as text", c2.data_type, "s")
buf = _io.BytesIO()
wb.save(buf)                                                                                  # saves without error

# config: countries as a string, numeric CIK
from govportal import __main__ as _gm  # noqa: E402
with tempfile.TemporaryDirectory() as td:
    cfgp = Path(td) / "acme.json"
    cfgp.write_text(json.dumps({"name": "Acme", "countries": "US,CA", "company": {"cik": 1806928, "ein": 832967353}}))
    os.environ["PX_CONFIG_FILE"], os.environ["PX_CONFIG_FOR"] = str(cfgp), "acme"
    try:
        class _A:
            company, card, country, all_countries = "acme", None, None, False
        check4("countries string", _gm.location_of(_A())["countries"], ["US", "CA"])
        cco = core.load_company("acme")
        check4("numeric cik/ein", (cco.ids["cik"], cco.ids["ein"]), (["1806928"], ["832967353"]))
        check4("config for another company ignored", core.px.config_path("kalshi").name, "kalshi.json")
    finally:
        os.environ.pop("PX_CONFIG_FILE", None)
        os.environ.pop("PX_CONFIG_FOR", None)

# catalog: a failed page is not cached as the catalog
with tempfile.TemporaryDirectory() as td:
    saved_cache, _soc.CACHE = _soc.CACHE, Path(td)

    class _CatHttp(FakeHttp):
        use_cache = True
    pages = {"offset=0": (200, {"results": [{"resource": {"id": f"d{i}", "name": "x"}} for i in range(100)]}),
             "offset=100": (503, b"")}
    try:
        got = _soc.catalog(_CatHttp(pages), "data.test", st)
        check4("partial catalog read", len(got), 100)
        check4("partial catalog not cached", (Path(td) / "socrata_catalog" / "data.test.json").exists(), False)
    finally:
        _soc.CACHE = saved_cache

# the same record reached through two websites (open-data portal + SOS spec) is listed once, naming both
from govportal.connectors import Outcome as _O, record as _rec  # noqa: E402
_raw = {"entityname": "LUNGPACER MEDICAL USA INC.", "entityid": "1"}
_o1, _o2 = _O("data", records=[_rec(title="x", raw=_raw)]), _O("data", records=[_rec(title="y", raw=dict(_raw))])
_res = {"results": {"data.colorado.gov": ("socrata", "", "", _o1), "coloradosos.gov": ("rest", "co", "", _o2)},
        "sites": {}}
_s, _r = _report.rows(_res)
check4("one row per record across websites", (len(_r), _r[0]["host"] if _r else ""), (1, "coloradosos.gov, data.colorado.gov"))

# no two specs send the same request (the same records would be listed twice under two specs)
_seen = {}
for _kind in ("rest", "html", "form", "bulk"):
    for _sid, _s in json.loads((Path(core.HERE) / "specs" / f"{_kind}.json").read_text(encoding="utf-8")).items():
        for _u in ([r.get("url", "") + json.dumps(r.get("body") or "") for r in _s.get("requests") or []]
                   or [_s.get("url") or _s.get("form_url") or ""] + list(_s.get("urls") or [])):
            if _u and _u in _seen and _seen[_u] != f"{_kind}:{_sid}":
                fails4.append(f"duplicate spec request: {_seen[_u]} and {_kind}:{_sid}: {_u[:80]}")
            _seen.setdefault(_u, f"{_kind}:{_sid}")
# language-model check: verdicts set records aside; no key or an error changes nothing (offline: a fake model)
from govportal import llm_check as _lc  # noqa: E402
import types as _types  # noqa: E402
_real_cf = _lc._cf


def _fake_cf(verdict):
    cfg, dis, llmm, loader, Mention = _real_cf()
    fake = _types.SimpleNamespace(**{k: getattr(dis, k) for k in dir(dis) if not k.startswith("__")})

    def _dis(matcher, mentions, **kw):
        kept = []
        for m in mentions:
            v = verdict(m)
            m.extras = {"llm_disambiguation": v}
            if v.get("status") == "unverified" or v.get("is_company"):
                kept.append(m)
        return kept
    fake.disambiguate_common_words = _dis
    llmm2 = _types.SimpleNamespace(load_env_file=lambda p: None)
    return cfg, fake, llmm2, loader, Mention


_lp = Company("lungpacer", "Lungpacer", re.compile("lungpacer", re.I), ["Lungpacer", "AeroPace"], {}, [])
_recs = [_rec(title="Congressional Record Vol 110 Part 3", match="full-text hit", url="https://x/search?q=%22AeroPace%22",
              raw={"title": "Congressional Record", "dateIssued": "1964-03-01"}),
         _rec(title="Medicare IPPS FY2026", match="full-text hit", url="https://x/?q=AeroPace",
              raw={"excerpts": "new technology add-on payment for the AeroPace System"}),
         _rec(title="LUNGPACER MEDICAL USA INC", match="id match", raw={"uei": "X"})]
_out = _O("data", records=_recs)
os.environ["OPENROUTER_API_KEY"] = "test-not-a-key"
_lc._cf = lambda: _fake_cf(lambda m: {"is_company": "AeroPace System" in m.passage, "confidence": 90,
                                       "reason": "aerospace typo" if "1964" in m.passage else "the device"})
try:
    _sum = _lc.check({"h": ("rest", "s", "", _out)}, _lp, {"llm_check": {"enabled": True}}, progress=lambda *a: None)
finally:
    _lc._cf = _real_cf
    os.environ.pop("OPENROUTER_API_KEY", None)
check4("llm: old Congressional Record set aside", (_recs[0]["match"], _recs[0]["llm"]), ("look-alike", "no"))
check4("llm: CMS rule naming AeroPace kept", (_recs[1]["match"], _recs[1]["llm"]), ("full-text hit", "yes"))
check4("llm: identifier match never sent", "llm" in _recs[2], False)
check4("llm: summary", (_sum.get("checked"), _sum.get("set_aside")), (2, 1))
check4("llm: excerpt uses the portal's text", "add-on payment" in _lc.excerpt(_recs[1]), True)
_r2 = [_rec(title="x", match="mentions name", matched="Lungpacer device")]
_saved_key = os.environ.pop("OPENROUTER_API_KEY", None)
_lc._cf = lambda: _fake_cf(lambda m: {"is_company": False, "confidence": 99, "reason": "must not be called"})
try:                                                  # no key in the environment and none loaded: nothing is sent
    _lc.check({"h": ("rest", "s", "", _O("data", records=_r2))}, _lp, {"llm_check": {"enabled": True}},
              progress=lambda *a: None)
finally:
    _lc._cf = _real_cf
    if _saved_key is not None:
        os.environ["OPENROUTER_API_KEY"] = _saved_key
check4("llm: no key -> unchanged", (_r2[0]["match"], "llm" in _r2[0]), ("mentions name", False))
check4("llm: off -> unchanged", _lc.check({}, _lp, {"llm_check": {"enabled": False}}), {"enabled": False})

# page junk: the page's own search echo and filter lists are not mentions; real result entries are
_ctl = ("<title>AccessGUDID - zqtoken</title><p>Help SEARCH RESULTS FOR: zqtoken (0 results) Export</p>")
_pg = ("<title>AccessGUDID - Lungpacer</title><p>Help SEARCH RESULTS FOR: Lungpacer (7 results) Export</p>"
       "<p>Company Name Lungpacer Medical USA Inc. (7) Brand Name AeroPace Sensor (1)</p>"
       "<p>AeroPace Console - 00810073210127 No Description Company Name: Lungpacer Medical USA Inc. Version 000-0055</p>"
       "<p>AeroPace Cable - 00810073210028 No Description Company Name: Lungpacer Medical USA Inc. Version 000-0043</p>")
html.SPECS["t_gudid"] = {"title": "t", "hosts": [], "url": "https://g.test/devices/search?query={term}"}
_orig_tok = core.control_token
html.control_token = lambda: "zqtoken"
try:
    _o = html.run_spec("t_gudid", Ctx(FakeHttp({"query=zqtoken": (200, _ctl), "query=Lungpacer": (200, _pg)}),
                                      Company("lungpacer", "Lungpacer", re.compile("lungpacer", re.I), ["Lungpacer"], {}, [])))
finally:
    html.control_token = _orig_tok
    del html.SPECS["t_gudid"]
check4("page junk: only the 2 device entries", len(_o.records), 2)
check4("page junk: no echo/facet text", any("SEARCH RESULTS" in r["title"][150:175] or "(7)" in r["title"][160:175]
                                             for r in _o.records), False)

# one row per document; different documents with the same paragraph stay separate
_fr = _rec(title="Patent term notice", rid="2026-03849", link="https://www.federalregister.gov/d/2026-03849",
           raw={"document_number": "2026-03849", "excerpts": "AeroPace ...", "title": "Determination ..."})
_fr2 = _rec(title="Patent term notice", rid="2026-03849", raw={"document_number": "2026-03849", "excerpts": "Lungpacer ..."})
_gi = _rec(title="Federal Register Vol 91", rid="FR-2026-02-26", raw={"granuleId": "2026-03849", "collectionCode": "FR"})
_c1 = _rec(title="Comment", rid="CMS-1", raw={"id": "CMS-1", "attributes": {"title": "x", "highlightedContent": "AeroPace"}})
_c2 = _rec(title="Comment", rid="CMS-1", raw={"id": "CMS-1", "attributes": {"title": "x", "highlightedContent": "Lungpacer"}})
_p1 = _rec(title="Same paragraph naming Lungpacer Medical", raw={"doc": "A"})
_p2 = _rec(title="Same paragraph naming Lungpacer Medical", raw={"doc": "B"})
_res = {"results": {"govinfo.gov": ("rest", "gi", "", _O("data", records=[_gi])),
                    "federalregister.gov": ("rest", "fr", "", _O("data", records=[_fr, _fr2])),
                    "regulations.gov": ("rest", "rg", "", _O("data", records=[_c1, _c2])),
                    "a.gov": ("rest", "a", "", _O("data", records=[_p1])),
                    "b.gov": ("rest", "b", "", _O("data", records=[_p2]))}, "sites": {}}
_s, _r = _report.rows(_res)
_byid = {x["id"]: x for x in _r}
check4("dedup: FR doc once, own source kept", (len([x for x in _r if "2026-03849" in (x["id"] + str(x["raw"]))]),
                                               _byid.get("2026-03849", {}).get("host")),
       (1, "federalregister.gov, govinfo.gov"))
check4("dedup: same comment by two terms once", len([x for x in _r if x["id"] == "CMS-1"]), 1)
check4("dedup: different docs, same paragraph kept", len([x for x in _r if x["title"].startswith("Same paragraph")]), 2)

# model review: which records are unsure
from govportal import llm_review as _lr  # noqa: E402
_nm = ["Lungpacer Medical, Inc.", "Lungpacer", "AeroPace"]
check4("review: 'no' but names the company", _lr.unsure({"match": "look-alike", "llm": "no", "title": "trial of the Lungpacer device"}, _nm), True)
check4("review: 'no', name absent", _lr.unsure({"match": "look-alike", "llm": "no", "title": "1964 Congressional Record"}, _nm), False)
check4("review: low-confidence yes", _lr.unsure({"match": "name match", "llm": "yes", "llm_conf": 60, "title": "x"}, _nm), True)
check4("review: mention only", _lr.unsure({"match": "mentions name", "llm": "yes", "llm_conf": 95, "title": "x"}, _nm), True)
check4("review: firm yes", _lr.unsure({"match": "name match", "llm": "yes", "llm_conf": 95, "title": "x"}, _nm), False)
check4("review: facts never", _lr.unsure({"match": "field match", "llm": "no", "title": "Lungpacer"}, _nm), False)
check4("review: off", _lr.review({}, None, {"llm_review": {"enabled": False}}), {"enabled": False})
check4("review without a first check: full-text hit", _lr.unsure({"match": "full-text hit", "title": "x"}, _nm), True)
check4("review without a first check: name match", _lr.unsure({"match": "name match", "title": "x"}, _nm), False)
check4("review without a first check: id match", _lr.unsure({"match": "id match", "title": "x"}, _nm), False)

# the client workbook gets only real records; set-aside rows stay in govportal's own files
with tempfile.TemporaryDirectory() as _td:
    _saved_out, _report.out_dir = _report.out_dir, (lambda co: Path(_td))
    try:
        import csv as _csv
        with open(Path(_td) / "websites.csv", "w", newline="") as _f:
            _w = _csv.DictWriter(_f, _report.SITE_COLS); _w.writeheader(); _w.writerow({c: "data" if c == "status" else "x" for c in _report.SITE_COLS})
        with open(Path(_td) / "records.csv", "w", newline="") as _f:
            _w = _csv.DictWriter(_f, _report.REC_COLS); _w.writeheader()
            _w.writerow({c: ("name match" if c == "match" else "real") for c in _report.REC_COLS})
            _w.writerow({c: ("look-alike" if c == "match" else "junk") for c in _report.REC_COLS})
        _wbp = Path(_td) / "f.xlsx"; _ox.Workbook().save(_wbp)
        _n = _report.add_to_workbook(_wbp, "x")
        _rows = list(_ox.load_workbook(_wbp)["Gov portal records"].iter_rows(values_only=True))
    finally:
        _report.out_dir = _saved_out
check4("workbook: only real records", (_n, len(_rows) - 1), (1, 1))

# set-aside rows: not written as records, only to the small log
with tempfile.TemporaryDirectory() as _td:
    _saved_out, _report.out_dir = _report.out_dir, (lambda co: Path(_td))
    _real = _rec(title="real", rid="R1", match="name match", raw={"a": 1})
    _junk = _rec(title="aerospace typo", rid="J1", match="look-alike", raw={"b": 2}); _junk["set_aside"] = "model: aerospace"
    _co = Company("x", "X", re.compile("x"), ["X"], {}, [])
    _res = {"company": _co, "settings": st, "results": {"h": ("rest", "s", "", _O("data", records=[_real, _junk]))},
            "sites": {}, "requests": [], "seconds": 1, "location": {}, "countries": ["US"]}
    try:
        _report.write(_res)
        _recs_csv = list(_csv.DictReader(open(Path(_td) / "records.csv")))
        _aside_csv = list(_csv.DictReader(open(Path(_td) / "set_aside.csv")))
        _sum = json.loads((Path(_td) / "summary.json").read_text())
    finally:
        _report.out_dir = _saved_out
check4("records.csv: real only", [r["id"] for r in _recs_csv], ["R1"])
check4("set_aside.csv: the junk with its reason", [(r["id"], r["set_aside"]) for r in _aside_csv], [("J1", "model: aerospace")])
check4("summary counts", (_sum["records"], _sum["set_aside"]), (1, 1))

# ---------------------------------------------------------------- result fixes (19 sources, Horizon3.ai and Lungpacer)
from govportal.connectors import bulk as _bulk  # noqa: E402
from govportal.runner import screen as _screen  # noqa: E402

# a. every spelling of a name is searched; the same words only once; the limit counts names, not spellings
check4("terms: both spellings", core.terms_of(["Horizon3 AI", "Horizon3", "Horizon 3 AI"], 2), ["Horizon3 AI", "Horizon 3 AI", "Horizon3"])
check4("terms: same words once", core.terms_of(["Kalshi", "Kalshi Inc", "Kalshi, Inc.", "KalshiEX"], 2), ["Kalshi", "Kalshi Inc"])
check4("terms: two names", core.terms_of(["Lungpacer", "Lungpacer", "AeroPace"], 2), ["Lungpacer", "AeroPace"])

# b. organisations that share only the short name
h3 = Company("horizon3_ai", "Horizon3 AI", re.compile(r"horizon ?3", re.I), ["Horizon3 AI", "Horizon 3 AI", "Horizon3"],
             {"lei": []}, [], ["US"])
for nm, ctry, other in [("Horizon3 Global Master Fund Ltd.", "KY", True), ("HORIZON3 INVESTMENT MANAGEMENT LLP", "GB", True),
                        ("Horizon3 A/S", "DK", True), ("Horizon3 Group Limited", "GB", True), ("Horizon3 Innovation KL", "HU", True),
                        ("GALAXY PLUS FUND - HORIZON3 MASTER FUND (577) LLC", "US", True), ("HORIZON 3 AI, INC.", "US", False),
                        ("Horizon3.ai, Inc.", "US", False), ("Horizon3 LLC", "US", False)]:
    check4(f"register name {nm}", bool(core.other_org(nm, h3, True, ctry)), other)
for tx, other in [("HORIZON3D LLC", True), ("www.horizon365ems.com", True), ("https://www.horizon3.ai/", False),
                  ("HORIZON3AI", False), ("Horizon 3 AI, Inc.", False), ("Contract with Horizon3 Inc", False),
                  ("Horizon3 finds a flaw in a firewall", False), ("HORIZON3 INVESTMENT MANAGEMENT LLP", True)]:
    check4(f"text {tx}", bool(core.set_aside(tx, h3)), other)
for nm, rx_, tm_ in [("Kalshi", r"\bkalshi", ["Kalshi", "Kalshi Inc"]), ("Databricks", "data ?bricks?", ["Databricks"]),
                     ("Lungpacer", "lungpacer", ["Lungpacer", "AeroPace"])]:
    c_ = Company("x", nm, re.compile(rx_, re.I), tm_, {}, [], ["US"])
    for own in (f"{nm} Federal LLC", f"{nm}EX LLC", f"{nm} UK Limited", f"{nm} Medical USA Inc."):
        check4(f"own entity kept {own}", (core.other_org(own, c_, True, "GB"), core.set_aside(own, c_)), ("", ""))


class _Canned:
    """Answers by a part of the URL or of the JSON body: (status, data); requests are logged."""
    def __init__(self, answers):
        self.answers, self.log = answers, []

    def allowed(self, url):
        return True

    def request(self, method, url, body=None, **kw):
        self.log.append((url, body))
        for part, (stt_, data) in self.answers:
            if part in url + json.dumps(body or ""):
                return Resp(url, stt_, data if isinstance(data, bytes) else json.dumps(data).encode())
        return Resp(url, 200, b"{}")


def _lei(i, name, c):
    return {"id": i, "attributes": {"entity": {"legalName": {"name": name}, "legalAddress": {"country": c}}, "registration": {}}}


o = rest.run_spec("gleif", Ctx(_Canned([("lei-records", (200, {"data": [_lei("LEI-FUND", "Horizon3 Global Master Fund Ltd.", "KY"),
                  _lei("LEI-DK", "Horizon3 A/S", "DK"), _lei("LEI-OWN", "HORIZON 3 AI, INC.", "US")]}))]), h3))
_screen(o, h3)
check4("gleif: only the company's LEI", h3.ids["lei"], ["LEI-OWN"])
check4("gleif: the others set aside", sorted(r["id"] for r in o.records if r["match"] == "look-alike"), ["LEI-DK", "LEI-FUND"])

# c. failed requests are told, not read as "no data"
rest.SPECS["t_fail"] = {"title": "t", "hosts": ["f.test"], "auth": {"type": "query", "env": "PX_TEST_NO_SUCH_KEY", "demo": "DEMO_KEY"},
                        "requests": [{"url": "https://f.test/a?q={term}&k={key}", "items": "data", "title": "t"}]}
o = rest.run_spec("t_fail", Ctx(_Canned([("q=Horizon3%20AI", (200, {"data": []})), ("f.test", (429, {}))]), h3))
check4("refused requests: incomplete", (o.status, o.failed, "2 of 3 requests failed (HTTP 429 x2)" in o.note, "demo key" in o.note),
       ("incomplete", 2, True, True))
o = rest.run_spec("t_fail", Ctx(_Canned([("q=Horizon3%20AI", (200, {"data": [{"t": "Horizon3 AI"}]})), ("f.test", (429, {}))]), h3))
check4("data with refused requests", (o.status, o.failed), ("data", 2))
o = rest.run_spec("t_fail", Ctx(_Canned([("f.test", (200, {"data": []}))]), h3))
check4("all answered: no data", (o.status, o.failed, o.note), ("no data", 0, ""))
o = rest.run_spec("t_fail", Ctx(_Canned([("f.test", (429, {}))]), h3))
check4("all refused: blocked", o.status, "blocked")
check4("warning line", _report.incomplete_warning([{"host": "a", "failed": 2, "status": "incomplete"}, {"host": "b", "failed": "1", "status": "data"},
       {"host": "c", "failed": 0, "status": "no data"}]).startswith("WARNING: requests failed on 2 website(s)"), True)
check4("no warning when all answered", _report.incomplete_warning([{"host": "c", "failed": 0, "status": "no data"}]), "")

# d. trademark records carry the mark, the serial number, the date and a link
_tm = {"hits": {"hits": [{"id": "90977472", "source": {"wordmark": "NODEZERO", "ownerName": ["Horizon 3 AI, Inc. (CORPORATION; DELAWARE, USA)"],
                                                       "filedDate": "2021-06-07T00:00:00"}}]}}
c_ = _Canned([("Horizon 3 AI", (200, _tm))])
o = rest.run_spec("uspto_tmsearch", Ctx(c_, h3))
check4("trademark fields", [(r["title"], r["id"], r["date"][:10], "90977472" in r["link"]) for r in o.records],
       [("NODEZERO", "90977472", "2021-06-07", True)])

# e. patent index: one whole record per patent number, the entry with the invention's title when there is one
_gz = (b'<div class="list_item1"><a name="HANLEY">Hanley, Z; and Horseman, J, to Horizon 3 AI, Inc.</a> Cookie compromise '
       b'<a href="../html/US12739101.html">12739101</a> Cl.&#xa0;H04L&#xa0;9/0822.</div>'
       b'<div class="list_item1">Horizon 3 AI, Inc.: See--</div><div class="list_item2">' + b"Long, Inventor Name; " * 30 +
       b'<a href="../html/US12786225.html">12786225</a> Cl. H04L.</div><div class="list_item2">Sunkavally, N '
       b'<a href="../html/US12785932.html">12785932</a> Cl. H04L.</div><div class="list_item2">Hanley, Z '
       b'<a href="../html/US12739101.html">12739101</a> Cl. H04L.</div>'
       b'<div class="list_item1">Horizon Therapeutics: See--</div><div class="list_item2">X <a href="../html/US1.html">12778954</a></div>')
o = html.run_spec("uspto_patentee_index", Ctx(_Canned([("week07", (200, _gz))]), h3))
check4("patents: every number once", sorted(r["id"] for r in o.records), ["12739101", "12785932", "12786225"])
check4("patents: the titled entry kept", ["Cookie compromise" in r["title"] for r in o.records if r["id"] == "12739101"], [True])
check4("patents: link", [r["link"] for r in o.records if r["id"] == "12785932"],
       ["https://patentsgazette.uspto.gov/week07/OG/html/US12785932.html"])

# f. the company card: three layouts, and what it adds to the searches
from govportal import location as _loc  # noqa: E402


def _card(path, sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        w = wb.create_sheet(name)
        for r in rows:
            w.append(r)
    wb.save(path)


with tempfile.TemporaryDirectory() as _d:
    s3 = Path(_d) / "company_card_C016_Horizon3_ai.xlsx"                              # S3 card of Dec 4
    _card(s3, {"Company_Card_View": [["company_id", "canonical_name", "CIKs", "formd_address_latest"],
                                     ["C016", "Horizon3.ai", "0001801975", "447 Battery Street, San Francisco, CA 94111"]],
               "Company_Legal_Entities": [["company_id", "legal_entity_id"], ["C016", "LE041"], ["C016", "LE042"]],
               "Legal_Entities": [["legal_entity_id", "legal_name", "jurisdiction_country", "jurisdiction_state", "legal_status"],
                                  ["LE041", "Horizon3 AI, Inc.", "United States", "Delaware", None],
                                  ["LE042", "HORIZON3 AI UK LTD", "United Kingdom", "England and Wales", "active"]],
               "Names_Aliases": [["subject_id", "name", "alias_polarity", "evidence_eligible", "company_id"],
                                 ["LE041", "Horizon 3 AI, Inc.", "alias", True, "C016"],
                                 ["LE042", "HORIZON3 AI UK LTD", "alias_group_entity", False, "C016"],
                                 ["C016", "Horizon 3 Healthcare", "anti_alias", False, "C016"],
                                 ["C016", "H3", "anti_alias", False, "C016"],
                                 ["C016", "Horizon 3", "context_guard", False, "C016"]],
               "Identifiers": [["subject_id", "identifier_type", "identifier_value", "authority"],
                               ["LE041", "CIK", "0001801975", "SEC"], ["LE041", "other", "X14HMBHR5XJ1", "SAM.gov"],
                               ["LE041", "other", "080998049", "Dun & Bradstreet"]]})
    new = Path(_d) / "Kalshi_Company_Card_.xlsx"                                        # S3 card of Dec 9: no company_id
    _card(new, {"Company_Card_View": [["canonical_name"], ["Kalshi"]],
                "Legal_Entities": [["legal_name", "jurisdiction_country", "jurisdiction_state", "legal_status"],
                                   ["Kalshi Inc.", "United States", "Delaware", None], ["KALSHI UK LIMITED", "United Kingdom", None, "Active"],
                                   ["KALSHI OLD LLC", "Cayman Islands", None, "Dissolved"]],
                "Names_Aliases": [["belongs_to", "name", "name_type", "evidence_eligible"], ["Kalshi", "Kalshi", "brand", True],
                                  ["Kalshi Inc.", "Kalshi, Inc.", "observed_alias", True], ["KALSHIEX LLC", "KALSHIEX LLC", "legal", True]],
                "Identifiers": [["legal_entity", "identifier_type", "identifier_value", "authority"],
                                ["Kalshi Inc.", "SEC CIK", "1806928", "SEC"], ["Kalshi Inc.", "EIN (federal tax ID)", "83-2967353", "IRS"],
                                ["KALSHIEX LLC", "LEI", "2549003BV2D6TWY0BN09", "GLEIF"], ["Kalshi Inc.", "Delaware file number", "7157453", "DE"]]})
    c = _loc.read_card("1801975", str(s3))
    check4("s3 card: countries and state", (c["countries"], c["states"]), (["US", "GB"], ["US/DE", "US/CA"]))
    check4("s3 card: names, not the guards", (c["names"], c["anti"]), (["Horizon 3 AI, Inc."], ["Horizon 3 Healthcare", "H3"]))
    check4("s3 card: UEI by its authority, DUNS left out", (c["ids"]["uei"], c["ids"]["ein"]), (["X14HMBHR5XJ1"], []))
    k = _loc.read_card("0001806928", str(new))
    check4("dec card: by its CIK identifier", (k["countries"], k["ids"]["ein"], k["ids"]["lei"]),
           (["US", "GB"], ["832967353"], ["2549003BV2D6TWY0BN09"]))
    check4("dec card: names", k["names"], ["Kalshi", "Kalshi, Inc.", "KALSHIEX LLC"])
    check4("dec card: another CIK is not this card", _loc.read_card("999", str(new))["countries"], [])
    check4("address with no country", _loc.address_place("260 SIERRA DRIVE, SUITE 116, Exton, PA, 19341; phone 1"), ("US", "PA"))

    hc = Company("horizon3_ai", "Horizon3 AI", re.compile(r"horizon ?3", re.I), ["Horizon3 AI", "Horizon3"],
                 {"cik": ["1801975"], "cik10": ["0001801975"], "ein": [], "uei": [], "lei": []}, [], ["US", "GB"])
    line = core.apply_card(hc, c)
    check4("card spelling searched next to its name", hc.terms, ["Horizon3 AI", "Horizon 3 AI", "Horizon3"])
    check4("card ids added", (hc.ids["uei"], hc.ids["cik"]), (["X14HMBHR5XJ1"], ["1801975"]))
    check4("anti alias with the name is a look-alike", (hc.others, "not the company: Horizon 3 Healthcare" in line), (["Horizon 3 Healthcare"], True))
    check4("look-alike set aside", core.set_aside("Horizon 3 Healthcare clinic grant", hc).startswith("look-alike"), True)
    check4("group entity never another organisation", core.other_org("HORIZON3 AI UK LTD", hc, True, "GB"), "")
    hc.card_names.append("Horizon3")                                                  # a short alias of the card
    check4("short alias is not a registered entity", core.other_org("Horizon3 A/S", hc, True, "US").startswith("other organisation"), True)
    check4("register name not in the card", core.other_org("HORIZON3 LIMITED", hc, True, "GB").startswith("other organisation"), True)
    check4("register name with the full name kept", core.other_org("HORIZON 3 AI, INC.", hc, True, "US"), "")
    check4("without a card the same name is kept", core.other_org("HORIZON3 LIMITED", h3, True, "US"), "")
    hc2 = Company("horizon3_ai", "Horizon3 AI", re.compile(r"horizon ?3", re.I), ["Horizon3 AI"], {}, [], ["US"])
    core.apply_card(hc2, c, add_terms=False)
    check4("--term given: terms kept", hc2.terms, ["Horizon3 AI"])
    check4("no card: nothing", core.apply_card(hc2, {}), "")

print("\n".join(fails4) if fails4 else "review-fix checks passed")
sys.exit(1 if (fails or fails2 or fails3 or fails4) else 0)

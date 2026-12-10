"""Offline checks for govsources (no network): the configuration, identity, matching, the bulk-file reader, a download that
breaks and continues, and the search connector (POST, paging) against a stand-in server.

    python govsources/tests/test_govsources.py
"""
from __future__ import annotations

import copy
import csv
import io
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govsources import core  # noqa: E402
from govsources.connectors import KINDS, bulk_table, rest_search  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


cfg = core.load_sources()
check("sources.json is valid", core.check_sources(cfg) == [])
check("every govsources dataset kind has a connector", all(d["kind"] in KINDS for s, d in core.datasets(cfg, [x["id"] for x in cfg["sources"]])))
check("SEC filings are in the registry and left to tools/download_filings.py",
      core.registry.dataset("sec", "filings")["runner"] == "tools/download_filings.py" and
      all(s["id"] != "sec" for s, _ in core.datasets(cfg, [x["id"] for x in cfg["sources"]])))
check("every dataset says what makes a file unique and when to fetch again",
      all(d.get("unique_key") and d.get("refresh") for s in cfg["sources"] for d in s["datasets"]))
bad = {"defaults": {}, "sources": [{"id": "x", "datasets": [{"id": "y", "kind": "nope", "match": [{"by": "zip"}]}]}]}
check("an invalid source is reported", len(core.check_sources(bad)) >= 2)

ident = {"ein": {"832967353"}, "uei": {"ZJELG4MBDA87"}, "crd": set(), "name_regex": r"\bkalshi", "names": ["Kalshi"], "key_people": []}
rx = re.compile(ident["name_regex"], re.I)
rules = [{"by": "ein", "columns": ["EIN"]}, {"by": "name", "columns": ["NAME"]}]
check("EIN with a dash matches", core.match_row({"EIN": "83-2967353", "NAME": "x"}, rules, ident, rx)[0] == "id match: ein")
check("identifier wins over name", core.match_row({"EIN": "832967353", "NAME": "Kalshi"}, rules, ident, rx)[0] == "id match: ein")
check("name only is a review match", core.match_row({"EIN": "1", "NAME": "KALSHI TRADING"}, rules, ident, rx)[0] == "name match (review)")
check("look-alike name is not matched", core.match_row({"EIN": "1", "NAME": "Arizeke Pharma"}, [{"by": "name", "columns": ["NAME"]}],
                                                       {**ident, "name_regex": r"\barize\b"}, re.compile(r"\barize\b", re.I))[0] == "")
check("UEI compared without case", core.match_row({"UEI": "zjelg4mbda87"}, [{"by": "uei", "columns": ["UEI"]}], ident, rx)[0] == "id match: uei")

with tempfile.TemporaryDirectory() as t:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerows([["EIN", "NAME"], ["832967353", "KALSHI INC"], ["111", "OTHER"]])
    z = Path(t) / "f.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("f.csv", buf.getvalue())
    rows = list(bulk_table.rows_of(z, "zip_csv", "utf-8"))
    check("zip_csv is read as rows", len(rows) == 2 and rows[0]["NAME"] == "KALSHI INC")
    years = bulk_table.files_for({"files": [{"url": "https://x/{year}/a.zip"}], "years": [2023]}, [2024, 2025])
    check("--years overrides the dataset years", [y for _, y, _ in years] == [2024, 2025])

with tempfile.TemporaryDirectory() as t:
    f = Path(t) / "x.zip"

    class H:                                             # a server that answers with fixed headers
        timeout = 1
        def _wait(self): pass
        class s:
            @staticmethod
            def head(url, **kw):
                class R:
                    status_code = 200
                    headers = {"ETag": '"abc"', "Content-Length": "3"}
                return R()
    check("not on disk: download", bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    f.write_bytes(b"abc")
    check("on disk, refresh never: reuse", not bulk_table.need_download(f, "u", "never", H(), False)[0])
    check("on disk, same size as server: reuse", not bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    (Path(t) / "x.zip.meta.json").write_text('{"etag": "\\"old\\"", "size": "3"}')
    check("ETag changed on the server: download", bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    check("--refresh: download", bulk_table.need_download(f, "u", "never", H(), True)[0])

# ---- last 4 digits of the tax ID + name (files without a full EIN)
l4 = [{"by": "ein_last4", "columns": ["Tax ID"], "name_columns": ["Employer", "Employer Name"]}, {"by": "name", "columns": ["Employer", "Employer Name"]}]
m = lambda row, rules=l4, idn=ident: core.match_row(row, rules, idn, rx)  # noqa: E731
check("last 4 of the EIN and the name: identifier match, labelled as such", m({"Tax ID": "7353", "Employer": "KALSHI INC"})[0] == "id match: ein last 4 + name" == core.LAST4)
check("last 4 of the company's second EIN also fits", m({"Tax ID": "9137", "Employer": "KALSHI INC"}, idn={**ident, "ein": {"832967353", "863099137"}})[0] == core.LAST4)
check("last 4 fit but another name: not kept", m({"Tax ID": "7353", "Employer": "OTHER CORP"})[0] == "")
check("name fits but other last 4: name match to review", m({"Tax ID": "1111", "Employer": "KALSHI INC"})[0] == "name match (review)")
check("name fits, tax ID empty: name match to review", m({"Tax ID": "", "Employer": "KALSHI INC"})[0] == "name match (review)")
check("no EIN in the config: name match to review", m({"Tax ID": "7353", "Employer": "KALSHI INC"}, idn={**ident, "ein": set()})[0] == "name match (review)")
check("a leading zero lost in the file still fits", m({"Tax ID": "58", "Employer": "KALSHI INC"}, idn={**ident, "ein": {"830000058"}})[0] == core.LAST4)
check("the column of another year's file is found (candidate list)", m({"Tax ID": "7353", "Employer Name": "KALSHI INC"})[0] == core.LAST4)
check("a full EIN wins over last 4", m({"EIN": "832967353", "Tax ID": "7353", "Employer": "KALSHI INC"}, rules=[*l4, rules[0]])[0] == "id match: ein")
check("a dataset matched by last 4 needs the EIN", core.needed_ids(l4) == {"ein"})

# ---- the registry entries of the two sources and the checks on new fields
usa, h1b = core.registry.dataset("usaspending", "awards"), core.registry.dataset("uscis", "h1b_employers")
check("USAspending is a rest_search asked by UEI then names, six award-type groups, POST with paging",
      usa["kind"] == "rest_search" and usa["terms_from"] == ["uei", "names"] and len(usa["search"]) == 6 and
      usa["search_common"]["method"] == "POST" and usa["search_common"]["paging"]["next"] and
      len({json.dumps(s["vars"]["award_type_codes"]) for s in usa["search"]}) == 6)
check("USCIS is a bulk_table per year matched by last 4 + name, else name",
      h1b["kind"] == "bulk_table" and [x["by"] for x in h1b["match"]] == ["ein_last4", "name"] and "{year}" in h1b["files"][0]["url"] and h1b["years"])


def problems(change):
    c = copy.deepcopy(cfg)
    change(next(d for s in c["sources"] for d in s["datasets"] if (s["id"], d["id"]) == ("usaspending", "awards")),
           next(d for s in c["sources"] for d in s["datasets"] if (s["id"], d["id"]) == ("uscis", "h1b_employers")))
    return " | ".join(core.check_sources(c))


check("check: last 4 without name columns is reported", "name_columns" in problems(lambda u, h: h["match"][0].pop("name_columns")))
check("check: last 4 on an API dataset is reported", "ein_last4" in problems(lambda u, h: u["match"].append({"by": "ein_last4"})))
check("check: POST without a body is reported", "needs a body" in problems(lambda u, h: u["search_common"].pop("body")))
check("check: paging without {page} is reported", "{page}" in problems(lambda u, h: u["search_common"]["body"].pop("page")))
check("check: paging without next is reported", "paging needs next" in problems(lambda u, h: u["search_common"]["paging"].pop("next")))
check("check: an unknown method is reported", "GET or POST" in problems(lambda u, h: u["search_common"].update(method="PUT")))
check("check: an unknown terms_from is reported", "terms_from" in problems(lambda u, h: u.update(terms_from=["duns"])))
check("check: a search without url / items / id is reported", "items missing" in problems(lambda u, h: u["search_common"].pop("items")))

# ---- templates and search terms
check("a placeholder alone keeps its type, inside text it is written out",
      rest_search.fill({"a": ["{term}"], "p": "{page}", "c": "{codes}", "t": "%{term}%"}, {"term": "X", "page": 2, "codes": ["A", "B"]}) ==
      {"a": ["X"], "p": 2, "c": ["A", "B"], "t": "%X%"})
check("terms: names by default, UEI first when asked, nothing twice",
      rest_search.terms_of({}, ident) == ["Kalshi"] and rest_search.terms_of({"terms_from": ["uei", "names"]}, ident) == ["ZJELG4MBDA87", "Kalshi"] and
      rest_search.terms_of({"terms_from": ["uei", "names"]}, {**ident, "uei": set()}) == ["Kalshi"])


# ---- rest_search with POST and paging against a stand-in server
class R:
    def __init__(self, obj, status=200):
        self.status_code, self.content = status, json.dumps(obj).encode()

    def json(self):
        return json.loads(self.content)


class Api:
    """Answers the award search like the real API: results by group and page, hasNext, and a recipient detail."""
    def __init__(self, pages):
        self.pages, self.posts, self.gets = pages, [], []

    def post(self, url, body, headers=None):
        self.posts.append(body)
        key = (body["filters"]["recipient_search_text"][0], body["filters"]["award_type_codes"][0], body["page"])
        if key[1] == "ERR":
            return R({"detail": "bad"}, 422)
        return R({"results": self.pages.get(key, []), "page_metadata": {"page": body["page"], "hasNext": (key[0], key[1], body["page"] + 1) in self.pages}})

    def get(self, url, headers=None):
        self.gets.append(url)
        return R({"recipient_id": url.rstrip("/").rsplit("/", 1)[1]})


def award(aid, name, uei, rcp="r-1"):
    return {"Award ID": aid, "Recipient Name": name, "Recipient UEI": uei, "recipient_id": rcp, "Award Amount": 0.0, "generated_internal_id": "CONT_AWD_" + aid}


ds = {"id": "awards", "terms_from": ["uei", "names"], "refresh": "days:7", "link": "https://x/award/{id}",
      "search_common": {"url": "https://x/search/", "method": "POST", "items": "results", "id": "Award ID", "link_id": "generated_internal_id",
                        "name": ["Recipient Name"], "columns": ["Award ID", "Recipient UEI", "Award Amount"], "paging": {"next": "page_metadata.hasNext", "max_pages": 2},
                        "body": {"filters": {"recipient_search_text": ["{term}"], "award_type_codes": "{codes}"}, "page": "{page}", "limit": 100}},
      "search": [{"label": "contracts", "vars": {"codes": ["A", "B"]}}, {"label": "grants", "vars": {"codes": ["02"]}}, {"label": "bad", "vars": {"codes": ["ERR"]}}],
      "match": [{"by": "uei", "field": "Recipient UEI"}, {"by": "name"}], "detail": {"url": "https://x/recipient/{id}/", "id": "recipient_id"}}
pages = {("ZJELG4MBDA87", "A", 1): [award("C1", "KALSHI INC", "zjelg4mbda87"), award("C2", "KALSHI INC", "ZJELG4MBDA87")],
         ("ZJELG4MBDA87", "A", 2): [award("C3", "KALSHI INC", "ZJELG4MBDA87")],
         ("Kalshi", "A", 1): [award("C1", "KALSHI INC", "ZJELG4MBDA87"), award("C9", "KALSHI TRADING LLC", "OTHERUEI0001", "r-2"), award("C8", "BAKALSHI FOODS", "", "")],
         ("Kalshi", "02", 1): [award("G1", "KALSHI KLEAR", None, None)], ("Kalshi", "02", 2): [], ("Kalshi", "02", 3): [award("G3", "KALSHI INC", "ZJELG4MBDA87")]}
with tempfile.TemporaryDirectory() as t:
    api, man = Api(pages), core.Manifest()
    ctx = {"http": api, "manifest": man, "out": Path(t), "refresh": False}
    rows = rest_search.run({"id": "usa"}, ds, ident, ctx)
    by = {r["_record_id"]: r for r in rows}
    check("POST body: term, the group's codes as a list, the page as a number",
          api.posts[0] == {"filters": {"recipient_search_text": ["ZJELG4MBDA87"], "award_type_codes": ["A", "B"]}, "page": 1, "limit": 100})
    check("paging: page 2 is asked while hasNext is true, then it stops", [b["page"] for b in api.posts if b["filters"]["recipient_search_text"] == ["ZJELG4MBDA87"] and b["filters"]["award_type_codes"] == ["A", "B"]] == [1, 2])
    check("recipient UEI = the config's UEI: identifier match (any case)", {k for k, r in by.items() if r["_matched_by"] == "id match: uei"} == {"C1", "C2", "C3"})
    check("another UEI or none, name fits: name match to review", by["C9"]["_matched_by"] == by["G1"]["_matched_by"] == "name match (review)")
    check("a look-alike name is dropped", "C8" not in by)
    check("an award found by UEI and again by name is kept once", len(rows) == 5 and by["C1"]["_term"] == "ZJELG4MBDA87")
    check("award id, link to the award page, chosen fields as returned",
          by["C1"]["_link"] == "https://x/award/CONT_AWD_C1" and by["C1"]["Award ID"] == "C1" and by["C1"]["Award Amount"] == 0.0 and by["G1"]["Recipient UEI"] == "")
    check("the page cap stops the paging and is written to the manifest", "G3" not in by and any(r["status"] == "capped" for r in man.rows))
    check("an error answer is written to the manifest, the run goes on", any(r["status"] == "HTTP 422" for r in man.rows))
    check("the recipient detail is asked once per recipient, not for an empty id", sorted(api.gets) == ["https://x/recipient/r-1/", "https://x/recipient/r-2/"] and not by["G1"].get("_detail_file"))
    raw = sorted(f.name for f in (Path(t) / "raw" / "usa" / "awards").iterdir())
    check("every answer is saved as returned, one file per request and page",
          {"contracts__ZJELG4MBDA87.json", "contracts__ZJELG4MBDA87__p2.json", "grants__Kalshi__p2.json", "detail__r_1.json"} <= set(raw) and
          json.loads((Path(t) / "raw" / "usa" / "awards" / "contracts__ZJELG4MBDA87__p2.json").read_text())["results"][0]["Award ID"] == "C3")
    n = (len(api.posts), len(api.gets))
    again = rest_search.run({"id": "usa"}, ds, ident, {**ctx, "manifest": core.Manifest()})
    check("a second run reuses the saved answers (only the failed request is asked again)",
          [r["_record_id"] for r in again] == [r["_record_id"] for r in rows] and len(api.gets) == n[1] and
          all(b["filters"]["award_type_codes"] == ["ERR"] for b in api.posts[n[0]:]))
    api2 = Api({})
    rest_search.run({"id": "usa"}, ds, {**ident, "uei": set()}, {**ctx, "http": api2, "out": Path(t) / "b", "manifest": man})
    check("no UEI in the config: searched by name only, and the manifest says so",
          {b["filters"]["recipient_search_text"][0] for b in api2.posts} == {"Kalshi"} and any(r["status"] == "name only" for r in man.rows))
    getds = {"id": "firms", "refresh": "days:7", "match": [{"by": "name"}],
             "search": [{"label": "firm search", "url": "https://x/firm?query={name}", "items": "results", "id": "Award ID", "name": ["Recipient Name"]}]}

    class GetApi(Api):
        def get(self, url, headers=None):
            self.gets.append(url)
            return R({"results": [award("F1", "KALSHI SECURITIES LLC", "")]})
    g = GetApi({})
    rows = rest_search.run({"id": "iapd"}, getds, ident, {**ctx, "http": g, "out": Path(t) / "c", "manifest": core.Manifest()})
    check("a GET search without paging still works as before (one request per name)",
          g.gets == ["https://x/firm?query=Kalshi"] and not g.posts and len(rows) == 1 and rows[0]["_record_id"] == "F1")


# ---- sub-awards and keyword mentions (same connector, other registry entries)
sub, men = core.registry.dataset("usaspending", "subawards"), core.registry.dataset("usaspending", "mentions")
check("sub-awards: the award search with subawards on, matched by the sub-recipient's UEI, else name",
      sub["search_common"]["body"]["subawards"] is True and sub["match"] == [{"by": "uei", "field": "Sub-Recipient UEI"}, {"by": "name"}] and
      sub["search_common"]["id"] == "Sub-Award ID" and sub["search_common"]["name"] == ["Sub-Awardee Name"])
check("mentions: a keyword search by name, kept apart from the company's own awards",
      "keywords" in men["search_common"]["body"]["filters"] and "recipient_search_text" not in men["search_common"]["body"]["filters"] and
      men["terms_from"] == ["names"] and men["match"][-1]["by"] == "term" and men["match"][-1]["skip_own"] and "mention" in men["match"][-1]["label"])
check("check: skip_own without a rule for the company's own records is reported", "skip_own" in problems(lambda u, h: u.update(match=[{"by": "term", "skip_own": True}])))


class KwApi(Api):
    def post(self, url, body, headers=None):
        self.posts.append(body)
        return R({"results": self.pages if body["page"] == 1 else [], "page_metadata": {"hasNext": False}})


def hit(aid, name, uei, desc, link=None):
    return {"Award ID": aid, "Recipient Name": name, "Recipient UEI": uei, "Description": desc, "generated_internal_id": link or "CONT_AWD_" + aid}


mds = {"id": "mentions", "refresh": "days:7", "link": "https://x/award/{id}",
       "search": [{"label": "contracts", "url": "https://x/search/", "method": "POST", "items": "results", "id": "Award ID", "link_id": "generated_internal_id",
                   "name": ["Recipient Name"], "columns": ["Recipient Name", "Description"], "body": {"filters": {"keywords": ["{term}"]}, "page": "{page}"}}],
       "match": [{"by": "uei", "field": "Recipient UEI"}, {"by": "name"}, {"by": "term", "fields": ["Description"], "skip_own": True, "label": "mention (review)"}]}
with tempfile.TemporaryDirectory() as t:
    api = KwApi([hit("M1", "RESELLER CORP", "RESELLER0001", "KALSHI LICENSES, 12 MONTHS"), hit("M2", "KALSHI INC", "ZJELG4MBDA87", "KALSHI SUBSCRIPTION"),
                 hit("M3", "KALSHI TRADING LLC", "", "SERVICES"), hit("M4", "OTHER CORP", "OTHER0000001", "BAKALSHI SPARE PARTS")])
    rows = rest_search.run({"id": "usa"}, mds, ident, {"http": api, "manifest": core.Manifest(), "out": Path(t), "refresh": False})
    check("a mention: another recipient's award whose text names the company, labelled as a mention",
          [(r["_record_id"], r["_matched_by"]) for r in rows] == [("M1", "mention (review)")] and rows[0]["Recipient Name"] == "RESELLER CORP" and
          rows[0]["_matched_value"].startswith("KALSHI LICENSES"))
    check("the company's own awards (UEI or name) and loose keyword hits are not mentions", not {"M2", "M3", "M4"} & {r["_record_id"] for r in rows})
    check("the keyword filter is sent as given in the registry", api.posts[0] == {"filters": {"keywords": ["Kalshi"]}, "page": 1})
    sds = {**mds, "id": "subawards", "match": [{"by": "uei", "field": "Recipient UEI"}, {"by": "name"}]}
    api = KwApi([hit("S1", "KALSHI INC", "ZJELG4MBDA87", "", "PRIME_1"), hit("S2", "KALSHI INC", "ZJELG4MBDA87", "", "PRIME_1"), hit("S1", "KALSHI INC", "ZJELG4MBDA87", "", "PRIME_1")])
    rows = rest_search.run({"id": "usa"}, sds, ident, {"http": api, "manifest": core.Manifest(), "out": Path(t) / "s", "refresh": False})
    check("two sub-awards under one prime award are both kept (same link), a repeat is not",
          [r["_record_id"] for r in rows] == ["S1", "S2"] and {r["_link"] for r in rows} == {"https://x/award/PRIME_1"})

# ---- DOL: every plan year, the two schedules, and a run that never fills the disk
f55, sh, sa = (core.registry.dataset("dol", x) for x in ("form5500", "schedule_h", "schedule_a"))
check("DOL datasets cover the plan years the server has (2009 to 2025)", f55["years"] == sh["years"] == sa["years"] == list(range(2009, 2026)))
check("Schedule H and A are bulk tables matched by their own EIN column, one ZIP per year",
      all(d["kind"] == "bulk_table" and "{year}" in d["files"][0]["url"] and d["files"][0]["format"] == "zip_csv" for d in (sh, sa)) and
      sh["match"] == [{"by": "ein", "columns": ["SCH_H_EIN"]}] and sa["match"] == [{"by": "ein", "columns": ["SCH_A_EIN"]}] and
      "F_SCH_H_" in sh["files"][0]["url"] and "F_SCH_A_" in sa["files"][0]["url"])
check("a download that would leave too little free space is refused with the reason",
      "must stay free" in core.no_room(Path(tempfile.gettempdir()), 10**15, {"min_free_gb": 1}) and core.no_room(Path(tempfile.gettempdir()), 1, {}) == "")


class BulkHttp:
    """Serves one small ZIP per year like the DOL server; counts the downloads."""
    def __init__(self, size="100"):
        self.size, self.got = size, []

    def _wait(self):
        pass

    @property
    def s(self):
        return self

    def head(self, url, **kw):
        class H:
            status_code = 200
        H.headers = {"ETag": '"e1"', "Content-Length": self.size}
        return H()

    def download(self, url, dest):
        self.got.append(url)
        buf = io.StringIO()
        csv.writer(buf).writerows([["ACK_ID", "FORM_ID", "SCH_A_EIN", "INS_CARRIER_NAME"], ["A1", "1", "832967353", "CARRIER ONE"],
                                   ["A1", "2", "83-2967353", "CARRIER TWO"], ["B7", "1", "111111111", "OTHER"]])
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w") as zf:
            zf.writestr("f_sch_a.csv", buf.getvalue())
        return 200


bulk0 = core.BULK
try:
    with tempfile.TemporaryDirectory() as t:
        core.BULK = Path(t)
        h, man = BulkHttp(), core.Manifest()
        rows = bulk_table.run({"id": "dol"}, {**sa, "id": "schedule_a"}, ident, {"http": h, "manifest": man, "years": [2023, 2024], "refresh": False, "defaults": {"min_free_gb": 0}})
        check("a schedule is read per year and matched by its EIN column; record id = ACK_ID / FORM_ID",
              len(h.got) == 2 and h.got[0].endswith("/2023/Latest/F_SCH_A_2023_Latest.zip") and
              [(r["_year"], r["_record_id"], r["INS_CARRIER_NAME"], r["_matched_by"]) for r in rows[:2]] == [(2023, "A1 / 1", "CARRIER ONE", "id match: ein"), (2023, "A1 / 2", "CARRIER TWO", "id match: ein")] and len(rows) == 4)
        bulk_table.run({"id": "dol"}, {**sa, "id": "schedule_a"}, ident, {"http": h, "manifest": core.Manifest(), "years": [2023, 2024], "refresh": False, "defaults": {}})
        check("files already on disk and unchanged on the server are not downloaded again", len(h.got) == 2)
        h2, man2 = BulkHttp(size=str(10**15)), core.Manifest()
        rows = bulk_table.run({"id": "dol"}, {**sh, "id": "schedule_h"}, ident, {"http": h2, "manifest": man2, "years": [2024], "refresh": False, "defaults": {"min_free_gb": 1}})
        check("no room on the disk: nothing is downloaded, the manifest says 'no space', the run goes on",
              rows == [] and h2.got == [] and [r["status"] for r in man2.rows] == ["no space"])
        check("a dataset whose identifier is missing in the config is not run", bulk_table.run({"id": "dol"}, sh, {**ident, "ein": set()}, {"http": h2, "manifest": core.Manifest(), "refresh": False}) == [] and h2.got == [])
finally:
    core.BULK = bulk0

# ---- a large download whose connection breaks is continued, not started again
class Resp:
    def __init__(self, status, headers, data, cut=None):
        self.status_code, self.headers, self.data, self.cut = status, headers, data, cut

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        yield self.data[:self.cut]
        if self.cut is not None:
            raise OSError("record layer failure")


class Sess:
    """A server that breaks the connection after `step` bytes of every answer; it continues from a Range when asked."""
    def __init__(self, data, step, ranges=True, status=200):
        self.data, self.step, self.ranges, self.status, self.calls = data, step, ranges, status, []

    def get(self, url, headers=None, **kw):
        self.calls.append(dict(headers or {}))
        if self.status != 200:
            return Resp(self.status, {}, b"")
        start = int(headers["Range"][6:-1]) if self.ranges and "Range" in headers else 0
        rest = self.data[start:]
        return Resp(206 if start else 200, {"Content-Length": str(len(self.data)), "ETag": '"v1"'}, rest, self.step if len(rest) > self.step else None)


def http_with(sess):
    h = object.__new__(core.Http)
    h.s, h.gap, h.retries, h.timeout, h.last = sess, 0, 3, 1, 0.0
    return h


sleep, core.time.sleep = core.time.sleep, lambda s: None
try:
    with tempfile.TemporaryDirectory() as t:
        data = bytes(range(256)) * 40
        s = Sess(data, 3000)
        st = http_with(s).download("u", Path(t) / "big.bin")
        check("a download that breaks is continued from where it stopped", st == 200 and (Path(t) / "big.bin").read_bytes() == data and
              [c.get("Range") for c in s.calls] == [None, "bytes=3000-", "bytes=6000-", "bytes=9000-"] and s.calls[1]["If-Range"] == '"v1"')
        check("no .part file is left", not (Path(t) / "big.bin.part").exists())
        s = Sess(data, 3000, ranges=False)
        try:
            http_with(s).download("u", Path(t) / "never.bin")
            gave_up = False
        except RuntimeError:
            gave_up = True
        check("a download that never gets further gives up", gave_up and not (Path(t) / "never.bin").exists() and len(s.calls) == 4)
        check("a refusal is returned as its status, never worked around", http_with(Sess(data, 3000, status=403)).download("u", Path(t) / "no.bin") == 403 and
              not (Path(t) / "no.bin").exists())
finally:
    core.time.sleep = sleep

print(f"failures: {len(FAILS)}")
sys.exit(1 if FAILS else 0)

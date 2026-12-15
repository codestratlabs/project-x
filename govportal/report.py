"""Outputs of one run, in <PX_WORK>/out/<company>/govportal/ (never committed):

  websites.csv      every website of the master list: connector, status, records, requests, first URL, note
  records.csv       one row per real record (website, source, how it matched, title, id, date, link)
  records.jsonl     the same with the full record as the portal returned it
  set_aside.csv     the records set aside as look-alikes or junk, one line each: website, source, title, id, link
                    and the reason (rules, the model check or the model review); nothing else keeps them
  requests.csv      every request (keys redacted): URL, HTTP status, bytes, ms, from cache
  identity.json     the identifiers used (CIK, EIN, UEI, LEI) and the search terms
  summary.json      counts by status and connector type, run time, switch state
  <Name>_gov_portals.xlsx   Summary, Websites, Records, Requests
add_to_workbook() puts two sheets in the findings workbook: "Gov portals" (websites with data, and those
with failed requests and no data: status "incomplete") and "Gov portal records"
(the real records).
"""
from __future__ import annotations

import csv
import json
import os
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from .core import px, redact, switch_state

def _bad():
    """The main pipeline's own rule for text that cannot go into a workbook (findings_excel.BAD: control characters,
    lone surrogates), imported through mainlib; a fallback with the same characters if that is unavailable."""
    try:
        from . import mainlib
        rx = getattr(mainlib.load("findings_excel"), "BAD", None)
        if rx is not None:
            return rx
    except Exception:                       # noqa: BLE001  isolation: never stops govportal
        pass
    return re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]")


BAD = _bad()


def clean(v):
    """A value as it can be written to CSV and to a workbook cell (portal text is data, never markup)."""
    return BAD.sub(" ", v) if isinstance(v, str) else v


STATUS_ORDER = ["data", "incomplete", "no data", "blocked", "unreachable", "needs key", "needs identifier", "no API", "robots.txt",
                "error", "manual", "skip", "other country"]
SITE_COLS = ["host", "status", "records", "returned", "connector", "spec", "country", "state", "government", "owner",
             "level", "jurisdiction", "category", "requests", "failed", "http", "first_url", "note", "reason"]
REC_COLS = ["host", "connector", "source", "match", "llm", "review", "title", "id", "date", "link", "matched", "request_url"]


def out_dir(co: str) -> Path:
    return px.OUT / co / "govportal"


ASIDE_COLS = ["host", "source", "title", "id", "date", "link", "set_aside"]
SEARCH_ONLY = re.compile(r"highlight|excerpt|snippet|^_?score$|matched_?terms", re.I)


def _strip(v):
    """A record without the fields that only describe the search (highlights, excerpts, scores)."""
    if isinstance(v, dict):
        return {k: _strip(x) for k, x in v.items() if not SEARCH_ONLY.search(str(k))}
    if isinstance(v, list):
        return [_strip(x) for x in v]
    return v


def doc_key(r: dict) -> str:
    """What makes two records the SAME document or item (not merely the same text): a Federal Register document
    number (the Federal Register API's own, or GovInfo's granule of the FR collection); else the record itself without
    its search-only fields (the same comment found by two search terms); else, for a text found on a page, the entry
    around the name on that site page (the same device on two search pages). Different documents that share a
    paragraph keep different keys."""
    raw = r.get("raw")
    if isinstance(raw, dict):
        num = raw.get("document_number") or (raw.get("granuleId") if raw.get("collectionCode") == "FR" else None)
        if num:
            return f"frdoc:{num}"
        return "raw:" + json.dumps(_strip(raw), sort_keys=True, default=str)[:3000]
    if raw is not None:
        return "raw:" + json.dumps(raw, sort_keys=True, default=str)[:3000]
    t, m = r.get("title") or "", (r.get("matched") or "").strip()
    p = t.lower().find(m.lower()) if m else -1
    core = t[max(0, p - 60): p + len(m) + 40] if p >= 0 else t   # the entry itself (a device number, a name line)
    u = urlparse(r.get("url") or "")
    return f"page:{u.netloc}{u.path}|" + re.sub(r"\s+", " ", core).strip().lower()


def _better(new: dict, old: dict) -> bool:
    """Of two copies of one document, the one from the document's own source (Federal Register API over GovInfo's
    whole-issue package)."""
    nr, orr = new.get("raw") or {}, old.get("raw") or {}
    return isinstance(nr, dict) and isinstance(orr, dict) and bool(nr.get("document_number")) and not orr.get("document_number")


def rows(res: dict) -> tuple[list, list]:
    sites, recs = [], []
    by_outcome = {}
    for host, (conn, spec, why, o) in res["results"].items():
        s = res["sites"].get(host, {})
        http = Counter(o.statuses)
        sites.append({"host": host, "status": o.status, "returned": o.returned,
                      "records": sum(1 for x in o.records if x["match"] != "look-alike"),
                      "connector": conn, "spec": spec, "country": s.get("country", ""), "state": s.get("state", ""),
                      "government": s.get("government", ""), "owner": s.get("owner", ""),
                      "level": s.get("level", ""), "jurisdiction": s.get("jurisdiction", ""),
                      "category": s.get("category", ""), "requests": o.requests, "failed": o.failed,
                      "http": " ".join(f"{k}x{v}" for k, v in sorted(http.items())), "first_url": redact(o.first_url),
                      "note": o.note, "reason": why})
        by_outcome.setdefault(id(o), (o, conn, []))[2].append(host)
    first = {}                                                      # document -> its row
    for o, conn, hosts in by_outcome.values():                      # one row per document: a shared API's records,
        for r in o.records:                                         # one found by both search terms, by name and by
            k = doc_key(r)                                          # UEI, or through two websites (a state's open-data
            if k in first:                                          # portal and its SOS spec) are listed once,
                row = first[k]                                      # naming every website
                merged = ", ".join(sorted(set(row["host"].split(", ")) | set(hosts)))
                if _better(r, row):
                    row.update({"connector": conn, "source": r["source"], "match": r["match"],
                                "set_aside": r.get("set_aside", ""), "llm": r.get("llm", ""),
                         "review": r.get("review", ""), "title": r["title"],
                                "id": r["id"], "date": r["date"], "link": r["link"], "matched": r["matched"],
                                "request_url": redact(r["url"]), "raw": r["raw"]})
                row["host"] = merged
                continue
            recs.append({"host": ", ".join(sorted(hosts)), "connector": conn, "source": r["source"], "match": r["match"],
                         "set_aside": r.get("set_aside", ""), "llm": r.get("llm", ""),
                         "review": r.get("review", ""), "title": r["title"], "id": r["id"], "date": r["date"], "link": r["link"], "matched": r["matched"],
                         "request_url": redact(r["url"]), "raw": r["raw"]})
            first[k] = recs[-1]
    sites = [{k: clean(v) for k, v in x.items()} for x in sites]
    recs = [{k: (clean(v) if k != "raw" else v) for k, v in x.items()} for x in recs]
    sites.sort(key=lambda x: (STATUS_ORDER.index(x["status"]) if x["status"] in STATUS_ORDER else 99, -x["records"], x["host"]))
    return sites, recs


def incomplete(sites: list) -> list:
    """Websites where some requests failed: their records, or the lack of any, may be incomplete."""
    return [x["host"] for x in sites if int(x.get("failed") or 0) and x["status"] in ("data", "incomplete")]


def incomplete_warning(sites: list) -> str:
    """One line for the log and the pipeline's output; "" when every request was answered."""
    bad = incomplete(sites)
    if not bad:
        return ""
    none = [x["host"] for x in sites if x["status"] == "incomplete"]
    return (f"WARNING: requests failed on {len(bad)} website(s), their results may be incomplete"
            + (f"; {len(none)} of them returned nothing: {', '.join(none[:8])}{' ...' if len(none) > 8 else ''}" if none else "")
            + " (see the note in websites.csv)")


def write(res: dict) -> Path:
    co = res["company"]
    d = out_dir(co.key)
    d.mkdir(parents=True, exist_ok=True)
    sites, every = rows(res)
    recs = [r for r in every if r["match"] != "look-alike"]          # only real records are written as records;
    aside = [r for r in every if r["match"] == "look-alike"]         # the set-aside ones go to a small log
    with open(d / "set_aside.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ASIDE_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(aside)
    with open(d / "websites.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, SITE_COLS)
        w.writeheader()
        w.writerows(sites)
    with open(d / "records.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, REC_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(recs)
    with open(d / "records.jsonl", "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=True, default=str) + "\n")
    with open(d / "requests.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["method", "url", "status", "bytes", "ms", "cache", "label", "error"])
        w.writeheader()
        w.writerows(res["requests"])
    (d / "identity.json").write_text(json.dumps({"company": co.name, "terms": co.terms, "ids": co.ids,
                                                 "location": res.get("location", {}), "countries": res.get("countries")},
                                                indent=1, default=str), encoding="utf-8")
    summary = {"company": co.name, "countries": ", ".join(res.get("countries", [])),
               "location": "; ".join(res.get("location", {}).get("detail", [])) or res.get("location", {}).get("source", ""),
               "websites_in_scope": sum(1 for s in sites if s["status"] != "other country"),
               "seconds": res["seconds"], "websites": len(sites), "records": len(recs), "set_aside": len(aside),
               "requests": len(res["requests"]), "from_cache": sum(1 for r in res["requests"] if r["cache"]),
               "incomplete": incomplete(sites),
               "by_status": dict(Counter(s["status"] for s in sites)),
               "by_connector": {c: dict(Counter(s["status"] for s in sites if s["connector"] == c))
                                for c in sorted({s["connector"] for s in sites})},
               "switch": switch_state(res["settings"]), "run_id": os.environ.get("PX_GOV_RUN_ID", ""),
               "llm_check": res.get("llm_check", {})}
    (d / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    xlsx(d / f"{co.name.replace(' ', '_')}_gov_portals.xlsx", summary, sites, recs, res["requests"])
    return d


def _sheet(ws, cols: list, data: list, widths: dict | None = None) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    ws.append(cols)
    for c in ws[1]:
        c.fill, c.font = PatternFill("solid", fgColor="1F3864"), Font(color="FFFFFF", bold=True)
    fills = {"data": "C6EFCE", "incomplete": "FFEB9C", "blocked": "FFC7CE", "needs key": "FFF2CC", "needs identifier": "FFF2CC", "error": "FFC7CE"}
    for r in data:
        ws.append([clean("" if r.get(c) is None else str(r.get(c))[:32000]) if not isinstance(r.get(c), (int, float))
                   else r.get(c) for c in cols])
        for cell in ws[ws.max_row]:          # text such as "=Kalshi&page=2" is text, not a formula (as findings_excel)
            if isinstance(cell.value, str) and cell.value.startswith("="):
                cell.data_type = "s"
        st = r.get("status")
        if st in fills and "status" in cols:
            ws.cell(ws.max_row, cols.index("status") + 1).fill = PatternFill("solid", fgColor=fills[st])
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(c, 16)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            if isinstance(c.value, str) and c.value.startswith("http") and " " not in c.value and len(c.value) < 255:
                c.hyperlink, c.font = c.value, Font(color="0563C1", underline="single")
            c.alignment = Alignment(vertical="top", wrap_text=isinstance(c.value, str) and len(c.value) > 60)
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions


W = {"host": 30, "status": 14, "owner": 30, "category": 26, "first_url": 50, "note": 50, "reason": 40, "title": 50,
     "source": 34, "link": 40, "matched": 50, "request_url": 50, "url": 70}


def xlsx(path: Path, summary: dict, sites: list, recs: list, reqs: list) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    s = wb.active
    s.title = "Summary"
    for k in ("company", "countries", "location", "websites", "websites_in_scope", "records", "set_aside", "requests",
              "incomplete", "from_cache",
              "seconds", "switch"):
        s.append([k, str(summary[k])])
    s.append([])
    s.append(["Status", "Websites"])
    for k, v in sorted(summary["by_status"].items(), key=lambda kv: -kv[1]):
        s.append([k, v])
    s.column_dimensions["A"].width, s.column_dimensions["B"].width = 22, 110
    _sheet(wb.create_sheet("Websites"), SITE_COLS, sites, W)
    _sheet(wb.create_sheet("Records"), REC_COLS, recs, W)
    _sheet(wb.create_sheet("Requests"), ["method", "url", "status", "bytes", "ms", "cache", "label", "error"], reqs, W)
    wb.save(path)


# Gov sheets in the findings workbook, in the layout of its other sheets: (key, header, width) as findings_excel.py
GOV_SITE_SHEET = [("#", "#", 5), ("host", "Website", 30), ("status", "Status", 11), ("records", "Records", 8), ("country", "Country", 8),
                  ("state", "State", 7), ("owner", "Owner", 30), ("category", "Data category", 26),
                  ("connector", "How it was searched", 12), ("spec", "Search", 22), ("note", "Note", 50),
                  ("link", "Search (opens it)", 10)]
GOV_REC_SHEET = [("#", "#", 5), ("host", "Website", 28), ("source", "Source", 30),
                 ("title", "Record (as the website shows it)", 50), ("id", "Id", 18), ("date", "Date", 11),
                 ("match", "How it was found", 14), ("matched", "Text naming the company", 50),
                 ("llm", "Model check", 9), ("review_ans", "Is it the company? (model review)", 12),
                 ("review_conf", "Confidence", 10), ("review_reason", "Model's reason", 50),
                 ("link", "Source (opens the record)", 10)]
REVIEW = re.compile(r"^(yes|no) \((\d+)\): ?(.*)$", re.S)


def review_parts(r: dict) -> dict:
    """The model review's mark ("yes (90): reason") as three columns, as the main report's model columns."""
    m = REVIEW.match(r.get("review") or "")
    if not m:
        return {"review_ans": "unverified" if r.get("review") == "unverified" else "", "review_conf": "", "review_reason": ""}
    return {"review_ans": m.group(1), "review_conf": int(m.group(2)), "review_reason": m.group(3)}


def gov_rec_rows(recs: list) -> tuple:
    """(columns, rows) of the Gov portal records sheet: real records by website then newest first; the first check's
    column only when it ran."""
    real = [r for r in recs if r.get("match") != "look-alike"]
    day = lambda x: "".join(c for c in (x.get("date") or "") if c.isdigit())[:8]   # noqa: E731
    real.sort(key=day, reverse=True)                     # newest first within a website (stable sort below)
    real.sort(key=lambda x: x.get("host", ""))
    rows = [{**x, **review_parts(x), "link": x.get("link") or x.get("request_url", "")} for x in real]
    cols = [c for c in GOV_REC_SHEET if c[0] != "llm" or any(x.get("llm") for x in real)]
    return cols, rows


def _main_sheet():
    """findings_excel.sheet (the main pipeline's writer, loaded through mainlib without running the script), or None."""
    try:
        from . import mainlib
        f = getattr(mainlib.load("findings_excel"), "sheet", None)
        return f if callable(f) else None
    except Exception:                    # noqa: BLE001  isolation: fall back to govportal's own writer
        return None


def searches(sites: list, real: list) -> list:
    """One row per search, not per website: the websites one search covers (GovInfo: api.govinfo.gov, congress.gov,
    govinfo.gov) share its row, and each real record is counted once, on the first row whose websites found it (a record
    two searches found, merged into one, is not counted twice), so the Records column adds up to the records sheet."""
    groups = {}
    for s in sites:
        g = groups.setdefault((s.get("connector", ""), s.get("spec") or s["host"]), {**s, "hosts": []})
        g["hosts"].append(s["host"])
        if s["status"] == "data":
            g["status"] = "data"
    rows = sorted(groups.values(), key=lambda g: (STATUS_ORDER.index(g["status"]) if g["status"] in STATUS_ORDER else 99,
                                                 -int(g["records"]) if str(g.get("records") or "").isdigit() else 0, g["hosts"][0]))
    left = list(real)
    for g in rows:
        mine = [r for r in left if set(g["hosts"]) & set((r.get("host") or "").split(", "))]
        left = [r for r in left if r not in mine]
        g["records"], g["host"] = len(mine), ", ".join(g["hosts"])
        if not mine and g["status"] == "data":
            g["note"] = ("its records were also found by another search and are counted there; " + (g.get("note") or "")).rstrip("; ")
    return rows


def add_to_workbook(workbook: Path, co: str) -> int:
    """Gov portal sheets in the findings workbook, from the last run's files (earlier Gov portal sheets replaced)."""
    import openpyxl
    d = out_dir(co)
    sites = list(csv.DictReader(open(d / "websites.csv", encoding="utf-8")))
    recs = list(csv.DictReader(open(d / "records.csv", encoding="utf-8")))
    wb = openpyxl.load_workbook(workbook)
    for name in ("Gov portals", "Gov portal records"):
        if name in wb.sheetnames:
            del wb[name]
    with_data = [s for s in sites if s["status"] in ("data", "incomplete")]     # "incomplete": requests failed, nothing found
    real = [r for r in recs if r.get("match") != "look-alike"]
    main_sheet = _main_sheet()
    if main_sheet:                       # the findings workbook's own sheet writer: same header, fonts, "#", "open" links
        main_sheet(wb, "Gov portals", GOV_SITE_SHEET, [{**x, "link": x.get("first_url", "")} for x in searches(with_data, real)])
        main_sheet(wb, "Gov portal records", *gov_rec_rows(recs))
    else:                                # fallback (the pipeline's writer not available): govportal's own sheets
        _sheet(wb.create_sheet("Gov portals"), SITE_COLS, with_data, W)
        _sheet(wb.create_sheet("Gov portal records"), REC_COLS, real, W)
    tmp = Path(workbook).with_name(f".{Path(workbook).name}.{os.getpid()}.tmp")
    wb.save(tmp)                             # the findings workbook is replaced whole: never left half written
    os.replace(tmp, workbook)
    return len(real)


# A workbook of the government records alone (the main pipeline not run), in the findings workbook's layout: About
# (as findings_excel.py writes it), Sources, Gov portal records, Gov portals.
HOW_FOUND = [("id match", "An identifier of the company (EIN, UEI, LEI, CIK) is in the record: exact."),
             ("field match", "The website's own field for the organisation (author affiliation, owner, applicant) holds the name."),
             ("name match", "A field of the record starts with the company's name."),
             ("mentions name", "The name appears inside a longer text of the record."),
             ("full-text hit", "The website's own full-text search returned it; the text it sends back does not show the name (the "
                               "model review reads these)."),
             ("page mention", "The name is printed on the website's page (the text around it is shown)."),
             ("list mention", "The name is an entry of a list the website publishes.")]


def about_sheet(wb, co: str, name: str) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    FONT, NAVY = "Arial", "1F3A5F"
    d = out_dir(co)
    summ = json.loads((d / "summary.json").read_text(encoding="utf-8")) if (d / "summary.json").exists() else {}
    ident = json.loads((d / "identity.json").read_text(encoding="utf-8")) if (d / "identity.json").exists() else {}
    rv = (summ.get("llm_check") or {}).get("review") or {}
    s = wb.active
    s.title = "About"
    s.sheet_view.showGridLines = False
    s["A1"] = f"{name}: government records and their sources"
    s["A1"].font = Font(name=FONT, size=16, bold=True)
    model = (f"One language model is used: the model review ({rv.get('model', 'model')}) reads the records the website's own full-text "
             f"search returned, with the company card, and marks each yes or no with its confidence and reason ({rv.get('reviewed', 0)} "
             "records); it removes nothing" if rv.get("reviewed") else "No language model is used in this workbook")
    s["A2"] = "Every record comes from the government website's own search and fixed rules (a name or identifier check). " + model
    s["A2"].font = Font(name=FONT, size=9)
    terms = "; ".join(ident.get("terms") or [])
    ids = "; ".join(f"{k.upper()} {', '.join(v)}" for k, v in (ident.get("ids") or {}).items() if v and k != "cik10")
    s["A3"] = (f"Searched as: {terms}. Identifiers: {ids or 'none'}. Countries: {c if isinstance(c := summ.get('countries') or '', str) else ', '.join(c)} "
               f"({summ.get('location', '') or 'config'}).")
    s["A3"].font = Font(name=FONT, size=9)
    s["A4"] = ("Each record sits next to the text that names the company, how it was found, the model's mark where the name is not "
               "shown, and a link that opens it on the government website.")
    s["A4"].font = Font(name=FONT, size=10)
    head = ["Sheet", "Source (form / data set)", "What it gives", "How it was read", "Rows", "How it is checked against the ground truth"]
    for i, h in enumerate(head, 1):
        c = s.cell(6, i, h)
        c.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
        c.fill = PatternFill("solid", fgColor=NAVY)
    about = [("Sources", "Every source of the project: the main pipeline's (SEC, DOL) and the government sources of the sources list",
              "What each source returned for the company: data, no data, incomplete (requests failed), other country, not run",
              "The run's own files, no model", "Status per source; the websites behind it and the reason when nothing was found"),
             ("Gov portal records", "Government websites (registers, courts, trademarks, patents, contracts, regulations, research)",
              "Every record found for the company: website, record as shown, id, date, the text naming it, how it was found",
              "The website's API, search page, form or files, searched by the company's names; identifiers matched exactly",
              "How it was found column; Text naming the company; the model's yes/no mark on full-text hits; the link opens the record"),
             ("Gov portals", "The government websites that returned records, or whose requests failed",
              "Per website: status, records, country, owner, data category, how it was searched",
              "Searches as listed in Requests of the run; failed requests marked 'incomplete'", "Search link opens the website's own search")]
    for j, row in enumerate(about, 7):
        for i, v in enumerate(row[:4] + (f"=COUNTA('{row[0]}'!A:A)-1",) + row[4:], 1):
            c = s.cell(j, i, v)
            c.font = Font(name=FONT, size=9)
            c.alignment = Alignment(wrap_text=True, vertical="top")
    r0 = 7 + len(about) + 1
    s.cell(r0, 1, "How to read the records").font = Font(name=FONT, size=11, bold=True)
    notes = [(f"How it was found: {k}", v) for k, v in HOW_FOUND] + [
        ("Is it the company?", "The model review's answer for records whose text does not show the name: yes or no, with its confidence "
                               "(0-100) and reason. Every record stays in the sheet; a person decides. Empty: not reviewed (the name or "
                               "an identifier is in the record)."),
        ("Source link", "Opens the record on the government website, or its search when the record has no page of its own."),
        ("Incomplete", "Requests to the website failed (timeouts); what it holds for the company may be missing.")]
    for k, (a, b) in enumerate(notes, r0 + 1):
        s.cell(k, 1, a).font = Font(name=FONT, size=9, bold=True)
        s.cell(k, 2, b).font = Font(name=FONT, size=9)
    for col, wd in zip("ABCDEF", (24, 44, 40, 34, 8, 60)):
        s.column_dimensions[col].width = wd


def gov_workbook(co: str, name: str, out: Path) -> Path:
    """About + the Gov portal sheets (+ Sources, by pipeline/sources_sheet.py, when it can be loaded)."""
    from openpyxl import Workbook
    from openpyxl.workbook.properties import CalcProperties
    wb = Workbook()
    about_sheet(wb, co, name)
    wb.calculation = CalcProperties(fullCalcOnLoad=True)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    add_to_workbook(out, co)
    try:
        from . import mainlib
        mainlib.load("sources_sheet").add(out, co)
    except Exception as e:                   # noqa: BLE001  the records are there without it
        print(f"note: no Sources sheet ({type(e).__name__}: {str(e)[:120]})")
    import openpyxl
    wb = openpyxl.load_workbook(out)
    first = [n for n in ("About", "Sources", "Gov portal records", "Gov portals") if n in wb.sheetnames]
    wb._sheets = [wb[n] for n in first] + [x for x in wb._sheets if x.title not in first]
    wb.active = 0
    wb.save(out)
    return out

#!/usr/bin/env python3
"""The "Sources" sheet of the findings workbook: every source of both pipelines in one list, what each found for the
company and where the results are.

    python pipeline/sources_sheet.py <company> <Name>_findings.xlsx

  Main pipeline   S1-S6 of the team's source sheet: SEC filings, Form D, N-PORT, DOL Form 5500 (rows counted in the
                  workbook's own sheets) and the --gov-sources datasets (DOL, USAspending, SBIR, SEC IAPD, USCIS: counted
                  from <PX_WORK>/out/<company>/govsources/summary.json; their records are files, not sheets).
  Government      #1-53 (govportal/sources.json, the websites behind each), from the last govportal run's files in
                  <PX_WORK>/out/<company>/govportal/ (websites.csv, records.csv, set_aside.csv).

Only reads those files and replaces the "Sources" sheet (placed after "About"); every other sheet stays as it is.
run_company.py runs it last; run it again by hand when govportal added its sheets later (after --gov-timeout).
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths as px  # noqa: E402

SHEET = "Sources"
FONT, NAVY, GREEN, AMBER, GREY = "Arial", "1F3A5F", "C6EFCE", "FFEB9C", "EDEDED"
GOV_SOURCES = px.REPO / "govportal" / "sources.json"
# the best status of a source's websites wins (a source with data on one website has data)
ORDER = ["data", "incomplete", "no data", "blocked", "unreachable", "needs key", "needs identifier", "robots.txt",
         "no API", "manual", "other country", "skip", "not run"]
COLS = [("#", "#", 5), ("pipeline", "Pipeline", 11), ("no", "Source no.", 8), ("name", "Source", 40),
        ("hosts", "Websites", 34), ("status", "Status", 12), ("records", "Records", 9),
        ("set_aside", "Set aside (other organisations)", 12), ("where", "Where the records are", 34), ("note", "Note", 70)]
# (no, name, websites, workbook sheets, govsources datasets)
MAIN = [("S1", "SEC EDGAR: filings that name the company", "efts.sec.gov, www.sec.gov",
         ["All evidence", "Holdings (filings)", "Indirect mentions"], []),
        ("S1", "SEC Form D: the company's offerings", "team database (pipeline_sit)",
         ["Form D offerings", "in_FORMD_filings", "in_FORMD_offerings", "in_FORMD_people"], []),
        ("S1", "SEC Form N-PORT: funds holding the company", "www.sec.gov", ["N-PORT holdings"], []),
        ("S2", "Department of Labor: Form 5500 benefit plans, enforcement", "askebsa.dol.gov, apiprod.dol.gov",
         ["DOL 401(k)"], ["dol/form5500", "dol/schedule_h", "dol/schedule_a", "dol/enforcement"]),
        ("S3", "USAspending: federal awards and sub-awards", "api.usaspending.gov", [],
         ["usaspending/awards", "usaspending/subawards", "usaspending/mentions"]),
        ("S4", "SBIR / STTR awards", "sbir.gov", [], ["sbir/awards"]),
        ("S5", "SEC IAPD: investment adviser firms", "adviserinfo.sec.gov", [], ["sec_iapd/firms"]),
        ("S6", "USCIS: H-1B employers", "uscis.gov", [], ["uscis/h1b_employers"])]


def _rows(path: Path) -> list:
    if not path.exists():
        return []
    csv.field_size_limit(sys.maxsize)
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sheet_rows(wb, name: str) -> int | None:
    """Data rows of a workbook sheet (header left out), None when the workbook has no such sheet."""
    if name not in wb.sheetnames:
        return None
    w = wb[name]
    return sum(1 for r in w.iter_rows(min_row=2, values_only=True) if any(v not in (None, "") for v in r))


def main_rows(wb, co: str) -> list:
    gs = _json(px.OUT / co / "govsources" / "summary.json")
    ds = gs.get("datasets") or {}
    out = []
    for no, name, hosts, sheets, datasets in MAIN:
        counts = [(s, sheet_rows(wb, s)) for s in sheets]
        counts = [(s, n) for s, n in counts if n is not None]
        where, notes, total, ran = [f"{s} ({n})" for s, n in counts if n], [], sum(n for _, n in counts), bool(counts)
        if datasets:
            if ds:
                got = {d: (ds.get(d) or {}).get("rows", 0) for d in datasets if d in ds}
                ran = ran or bool(got)
                n = sum(got.values())
                total += n
                if n:
                    where.append(f"files: out/{co}/govsources/{datasets[0].split('/')[0]}/ (not a sheet)")
                notes.append("--gov-sources " + (gs.get("run_at") or "")[:10] + ": "
                             + ", ".join(f"{d.split('/')[1]} {v}" for d, v in got.items()))
                review = sum(c for d in datasets for k, c in ((ds.get(d) or {}).get("by") or {}).items() if "review" in k)
                if review:
                    notes.append(f"{review} of them only name the company (to review), not by its EIN / UEI")
            elif not sheets:
                notes.append("runs only with run_company.py --gov-sources")
        status = ("data" if total else "no data") if ran else "not run"
        out.append({"pipeline": "Main", "no": no, "name": name, "hosts": hosts, "status": status, "records": total,
                    "set_aside": "", "where": "; ".join(where), "note": "; ".join(notes)})
    return out


def gov_rows(co: str) -> list:
    d = px.OUT / co / "govportal"
    src = _json(GOV_SOURCES).get("sources") or []
    summ = _json(d / "summary.json")
    sites = {r["host"]: r for r in _rows(d / "websites.csv")}
    recs, aside = _rows(d / "records.csv"), _rows(d / "set_aside.csv")
    on = (datetime.fromtimestamp((d / "summary.json").stat().st_mtime).strftime("%Y-%m-%d")
          if summ and (d / "summary.json").exists() else "")
    out = []
    for s in src:
        hosts = set(s["hosts"])
        mine = [sites[h] for h in s["hosts"] if h in sites]
        sts = [m["status"] for m in mine] or ["not run"]
        status = min(sts, key=lambda x: ORDER.index(x) if x in ORDER else len(ORDER))
        on_hosts = lambda r: bool(hosts & set((r.get("host") or "").split(", ")))   # noqa: E731
        n = sum(1 for r in recs if on_hosts(r) and r.get("match") != "look-alike")
        notes = []
        for m in mine:
            t = m.get("note") or (m.get("reason") if m["status"] in ("skip", "other country") else "")
            if t and t not in notes:
                notes.append(t)
        if not summ:
            notes = ["the government pipeline has not run for this company (or is still running)"]
        out.append({"pipeline": "Government", "no": s["no"], "name": s["name"], "hosts": ", ".join(s["hosts"]),
                    "status": status if summ else "not run", "records": n,
                    "set_aside": sum(1 for r in aside if on_hosts(r)) or "",
                    "where": "Gov portal records" if n else "", "note": "; ".join(notes)[:1000]})
    if on and out:
        out[0]["note"] = (f"searched {on}; " + out[0]["note"]).rstrip("; ")
    return out


def add(workbook: Path, co: str) -> list:
    """Replace the Sources sheet of the workbook; returns its rows."""
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter as L

    wb = load_workbook(workbook)
    if SHEET in wb.sheetnames:
        del wb[SHEET]
    rows = main_rows(wb, co) + gov_rows(co)
    w = wb.create_sheet(SHEET, 1 if "About" in wb.sheetnames else 0)
    for i, (_, h, wd) in enumerate(COLS, 1):
        c = w.cell(1, i, h)
        c.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
        c.fill = PatternFill("solid", fgColor=NAVY)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        w.column_dimensions[L(i)].width = wd
    w.row_dimensions[1].height = 32
    fills = {"data": GREEN, "incomplete": AMBER, "not run": GREY}
    for j, r in enumerate(rows, 2):
        r["#"] = j - 1
        for i, (k, _, _) in enumerate(COLS, 1):
            v = r.get(k, "")
            c = w.cell(j, i, v if v != "" else None)
            c.font = Font(name=FONT, size=9, bold=k == "status" and v == "data")
            c.alignment = Alignment(vertical="top", wrap_text=k in ("name", "hosts", "where", "note"))
            if k == "status" and v in fills:
                c.fill = PatternFill("solid", fgColor=fills[v])
    w.freeze_panes = "E2"
    w.auto_filter.ref = f"A1:{L(len(COLS))}{len(rows) + 1}"
    tmp = Path(workbook).with_name(f".{Path(workbook).name}.{os.getpid()}.sources.tmp")
    wb.save(tmp)                             # replaced whole: never left half written
    os.replace(tmp, workbook)
    return rows


def main(argv=None) -> int:
    a = argv if argv is not None else sys.argv[1:]
    if len(a) != 2:
        print(__doc__)
        return 2
    rows = add(Path(a[1]), a[0])
    by = {}
    for r in rows:
        by.setdefault(r["pipeline"], {}).setdefault(r["status"], 0)
        by[r["pipeline"]][r["status"]] += 1
    print(f"Sources sheet: {len(rows)} sources; " + "; ".join(f"{p}: {', '.join(f'{k} {v}' for k, v in s.items())}"
                                                             for p, s in by.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

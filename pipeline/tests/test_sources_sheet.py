"""pipeline/sources_sheet.py: the Sources sheet of the findings workbook (main S1-S6 and government #1-53).

    python pipeline/tests/test_sources_sheet.py      (offline: a small workbook and canned run files)
"""
import csv
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
tmp = tempfile.TemporaryDirectory()
os.environ["PX_WORK"] = tmp.name                      # paths.OUT -> the temporary folder (read when paths is imported)
sys.path.insert(0, str(ROOT / "pipeline"))
import openpyxl  # noqa: E402
import sources_sheet as ss  # noqa: E402

fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


def write_csv(p, rows):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in rows for k in r}) or ["host"])
        w.writeheader()
        w.writerows(rows)


# the 53 sources are the websites settings.json switches on, each once
src = json.loads((ROOT / "govportal" / "sources.json").read_text())["sources"]
hosts = [h for s in src for h in s["hosts"]]
on = json.loads((ROOT / "govportal" / "settings.json").read_text())["enabled_hosts"]
check("53 sources", [s["no"] for s in src], list(range(1, 54)))
check("hosts = enabled_hosts", (sorted(hosts), len(hosts) == len(set(hosts))), (sorted(on), True))

wb_path = Path(tmp.name) / "X_findings.xlsx"


def workbook():
    wb = openpyxl.Workbook()
    wb.active.title = "About"
    ev = wb.create_sheet("All evidence")
    ev.append(["#", "text"])
    for i in range(3):
        ev.append([i + 1, "row"])
    dol = wb.create_sheet("DOL 401(k)")
    dol.append(["#", "plan"])
    wb.create_sheet("Gov portal records").append(["#"])
    wb.save(wb_path)


# 1. nothing but the workbook: government not run, --gov-sources not run
workbook()
rows = ss.add(wb_path, "x")
by = {(r["pipeline"], r["no"], r["name"][:12]): r for r in rows}
check("row count", len(rows), len(ss.MAIN) + 53)
check("SEC filings counted from the sheet", (by[("Main", "S1", "SEC EDGAR: f")]["status"], by[("Main", "S1", "SEC EDGAR: f")]["records"],
                                              by[("Main", "S1", "SEC EDGAR: f")]["where"]), ("data", 3, "All evidence (3)"))
check("empty DOL sheet: no data", by[("Main", "S2", "Department o")]["status"], "no data")
check("N-PORT sheet missing: not run", by[("Main", "S1", "SEC Form N-P")]["status"], "not run")
check("USAspending without --gov-sources", (by[("Main", "S3", "USAspending:")]["status"], "--gov-sources" in by[("Main", "S3", "USAspending:")]["note"]),
      ("not run", True))
check("government not run", {r["status"] for r in rows if r["pipeline"] == "Government"}, {"not run"})
wb = openpyxl.load_workbook(wb_path)
check("sheet after About", wb.sheetnames[:2], ["About", "Sources"])

# 2. with a govportal run and a --gov-sources run
out = Path(tmp.name) / "out" / "x"
(out / "govportal").mkdir(parents=True)
(out / "govportal" / "summary.json").write_text(json.dumps({"records": 3}))
write_csv(out / "govportal" / "websites.csv", [
    {"host": "api.regulations.gov", "status": "data", "note": "3 of 4 requests failed (HTTP 429 x3)", "reason": ""},
    {"host": "regulations.gov", "status": "data", "note": "3 of 4 requests failed (HTTP 429 x3)", "reason": ""},
    {"host": "tmsearch.uspto.gov", "status": "no data", "note": "", "reason": ""},
    {"host": "data.sfgov.org", "status": "incomplete", "note": "1 of 50 requests failed", "reason": ""},
    {"host": "gov.uk", "status": "other country", "note": "", "reason": "GB: not a country of the company"},
    {"host": "api.gleif.org", "status": "data", "note": "", "reason": ""}])
write_csv(out / "govportal" / "records.csv", [
    {"host": "api.regulations.gov, regulations.gov", "match": "mentions name", "title": "a"},
    {"host": "api.regulations.gov, regulations.gov", "match": "mentions name", "title": "b"},
    {"host": "api.gleif.org, gleif.org, search.gleif.org", "match": "name match", "title": "own"}])
write_csv(out / "govportal" / "set_aside.csv", [
    {"host": "api.gleif.org, gleif.org, search.gleif.org", "title": "Horizon3 A/S", "set_aside": "other organisation"}])
(out / "govsources").mkdir()
(out / "govsources" / "summary.json").write_text(json.dumps({"run_at": "2026-12-13T11:40:33", "datasets": {
    "dol/form5500": {"rows": 2, "by": {"id match: ein": 2}}, "usaspending/awards": {"rows": 7, "by": {"id match: uei": 7}},
    "usaspending/mentions": {"rows": 5, "by": {"mention (review): names the company": 5}}, "sbir/awards": {"rows": 0, "by": {}}}}))
workbook()
rows = ss.add(wb_path, "x")
g = {r["no"]: r for r in rows if r["pipeline"] == "Government"}
m = {(r["no"], r["name"][:12]): r for r in rows if r["pipeline"] == "Main"}
check("regulations: one source, its records once", (g[40]["status"], g[40]["records"], g[40]["where"], g[40]["note"]),
      ("data", 2, "Gov portal records", "3 of 4 requests failed (HTTP 429 x3)"))
check("gleif: record and set aside", (g[4]["records"], g[4]["set_aside"]), (1, 1))
check("incomplete shown", g[47]["status"], "incomplete")
check("other country with its reason", (g[42]["status"], g[42]["note"]), ("other country", "GB: not a country of the company"))
check("searched but no data", g[43]["status"], "no data")
check("source not in the run", g[24]["status"], "not run")
check("USAspending from --gov-sources", (m[("S3", "USAspending:")]["status"], m[("S3", "USAspending:")]["records"],
                                          "1 of them" in m[("S3", "USAspending:")]["note"] or "5 of them" in m[("S3", "USAspending:")]["note"]),
      ("data", 12, True))
check("DOL: sheet and files", (m[("S2", "Department o")]["records"], "govsources/dol" in m[("S2", "Department o")]["where"]), (2, True))
check("SBIR ran, nothing", m[("S4", "SBIR / STTR ")]["status"], "no data")
check("IAPD not in that run", m[("S5", "SEC IAPD: in")]["status"], "not run")
wb = openpyxl.load_workbook(wb_path)
check("replaced, not added twice", wb.sheetnames.count("Sources"), 1)
check("other sheets kept", wb.sheetnames, ["About", "Sources", "All evidence", "DOL 401(k)", "Gov portal records"])

print("\n".join(fails) if fails else "sources sheet checks passed")
sys.exit(1 if fails else 0)

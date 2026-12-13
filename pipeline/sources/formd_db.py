#!/usr/bin/env python3
"""Form D for one company, read from the team database (schema ``pipeline_sit`` on RDS) instead of downloaded XML.

Writes the same three tables the client workbook uses and adds them, as-is, into the findings workbook as three sheets:

    in_FORMD_filings     one row per Form D filing (D and D/A), every field + signer + SEC links
    in_FORMD_offerings   one row per offering (amendment chain collapsed to its latest filing)
    in_FORMD_people      one row per related person per filing (role + title)

    python pipeline/sources/formd_db.py <company> --cik <10-digit CIK> [--workbook <Name>_findings.xlsx] [--out-dir DIR]

Connection (first that is set wins):
  PX_FORMD_DSN    a Postgres DSN/URI for pipeline_sit, e.g. postgresql://user:pw@127.0.0.1:5432/ai4private
                  (use this with an SSM port-forward + your dev_ login once that is available)
  otherwise       runs the query ON the SIT Airflow host over SSM, using the Airflow connection already on the box,
                  so no password is ever handled locally. Needs the AWS CLI + Session Manager plugin and SSM access.
                  Override the target with PX_FORMD_SSM_INSTANCE / PX_FORMD_SSM_CONTAINER / PX_FORMD_SSM_CONN.

acceptance_datetime is not stored in the database, so it is left empty: Form D comes from AWS only. PX_FORMD_ACCEPTANCE_FROM_SEC=1
reads it from EDGAR submissions instead (needs SEC_USER_AGENT), best effort.
N-PORT is unchanged — it is still fetched the existing way (sources/nport.py).
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # pipeline/: paths.py
import paths as px  # noqa: E402

SCHEMA = "pipeline_sit"
SSM_INSTANCE = os.environ.get("PX_FORMD_SSM_INSTANCE", "i-09df18e72a967b233")
SSM_CONTAINER = os.environ.get("PX_FORMD_SSM_CONTAINER", "airflow-airflow-scheduler-1")
SSM_CONN = os.environ.get("PX_FORMD_SSM_CONN", "AIRFLOW_CONN_DB_AI4PRIVATE_01_SIT_POOL")

# The read-only extract, run wherever the database is reachable. Prints base64(gzip(json)) between markers.
_HEAD = r'''
import os, json, gzip, base64, datetime
from decimal import Decimal
import psycopg2
DSN = %(dsn)s
conn = psycopg2.connect(DSN if DSN else os.environ[%(conn)r])
conn.set_session(readonly=True)
cur = conn.cursor()
CIK = %(cik)r
def rows(sql, args=()):
    cur.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]
def ser(o):
    if isinstance(o, (datetime.date, datetime.datetime)): return o.isoformat()
    if isinstance(o, Decimal): return float(o)
    return o
'''
_FORMD = r'''S = %(schema)r
accs = "(select accession_number from {S}.filings where cik=%%s)".format(S=S)
out = {
  "filings":         rows("select * from {S}.filings where cik=%%s order by filing_date".format(S=S), (CIK,)),
  "offerings":       rows("select * from {S}.offerings where cik=%%s order by first_filing_date".format(S=S), (CIK,)),
  "signatures":      rows("select * from {S}.signatures where accession_number in {A} order by accession_number, seq_key".format(S=S, A=accs), (CIK,)),
  "related_persons": rows("select * from {S}.related_persons where accession_number in {A} order by accession_number, seq_key".format(S=S, A=accs), (CIK,)),
  "chains":          rows("select file_num, accession_number, filing_date from {S}.filings where cik=%%s order by file_num, filing_date".format(S=S), (CIK,)),
}
'''
_TAIL = r'''print("FORMD_BLOB_START")
print(base64.b64encode(gzip.compress(json.dumps(out, default=ser).encode())).decode())
print("FORMD_BLOB_END")
'''
_EXTRACT = _HEAD + _FORMD + _TAIL


def _extract_src(cik: str, dsn: str | None) -> str:
    return _EXTRACT % {"dsn": repr(dsn) if dsn else "None", "conn": SSM_CONN, "cik": cik, "schema": SCHEMA}


def _decode_blob(text: str) -> dict:
    lines, keep = text.splitlines(), []
    on = False
    for ln in lines:
        if ln.strip() == "FORMD_BLOB_START":
            on = True
            continue
        if ln.strip() == "FORMD_BLOB_END":
            break
        if on:
            keep.append(ln.strip())
    if not keep:
        raise SystemExit("no data returned from the database (is the CIK present in pipeline_sit?):\n" + text[-800:])
    return json.loads(gzip.decompress(base64.b64decode("".join(keep))))


def fetch_via_dsn(cik: str, dsn: str, src: str | None = None) -> dict:
    import io
    import contextlib

    buf = io.StringIO()
    g: dict = {}
    with contextlib.redirect_stdout(buf):
        exec(compile(src or _extract_src(cik, dsn), "<formd_extract>", "exec"), g)   # noqa: S102  our own source
    return _decode_blob(buf.getvalue())


def fetch_via_ssm(cik: str, src: str | None = None) -> dict:
    """Run the extract inside the Airflow container on the SIT host; the DB password never leaves the box."""
    aws = os.environ.get("AWS_CLI") or shutil.which("aws") or str(Path.home() / ".local/bin/aws")
    if not Path(aws).exists() and not shutil.which("aws"):
        raise SystemExit("aws CLI not found (set AWS_CLI or install it); needed to reach the Form D database over SSM")
    src_b64 = base64.b64encode((src or _extract_src(cik, None)).encode()).decode()
    # on the host (as root via sudo): decode the script into the container and run it with the container's python
    tmp = f"/tmp/_formd_extract_{uuid.uuid4().hex}.py"   # one file per run: parallel runs must not overwrite each other's query
    remote = (
        f"echo {src_b64} | base64 -d | docker exec -i {SSM_CONTAINER} bash -c 'cat > {tmp}'; "
        f"docker exec {SSM_CONTAINER} python {tmp}; "
        f"docker exec {SSM_CONTAINER} rm -f {tmp}"
    )
    outer_b64 = base64.b64encode(f"echo {base64.b64encode(remote.encode()).decode()} | base64 -d | sudo bash".encode()).decode()
    params = json.dumps({"command": [f"bash -c \"echo {outer_b64} | base64 -d | bash\""]})
    ssm = [aws, "ssm", "start-session", "--target", SSM_INSTANCE, "--document-name", "AWS-StartNonInteractiveCommand", "--parameters", params]
    if sys.platform.startswith("linux"):               # util-linux script: the command is one -c argument
        cmd = ["script", "-q", "-c", shlex.join(ssm), "/dev/null"]
    else:                                              # BSD / macOS script: script -q <file> <command ...>
        cmd = ["script", "-q", "/dev/null", *ssm]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return _decode_blob(r.stdout + "\n" + r.stderr)


def query(body: str, args: dict | None = None) -> dict:
    """Another read-only extract from the team database, sent the same way as the Form D one. `body` is Python that sets
    `out` (a dict of JSON values) with rows(sql, params); the values of `args` are in ARGS."""
    dsn = os.environ.get("PX_FORMD_DSN", "").strip()
    src = (_HEAD % {"dsn": repr(dsn) if dsn else "None", "conn": SSM_CONN, "cik": ""}) + f"ARGS = json.loads({json.dumps(args or {})!r})\n" + body + "\n" + _TAIL
    return fetch_via_dsn("", dsn, src) if dsn else fetch_via_ssm("", src)


def fetch(cik: str) -> dict:
    cik = cik.zfill(10)
    dsn = os.environ.get("PX_FORMD_DSN", "").strip()
    data = fetch_via_dsn(cik, dsn) if dsn else fetch_via_ssm(cik)
    wrong = {str(r.get("cik")).zfill(10) for r in data["filings"] + data["offerings"]} - {cik}
    if wrong:                                          # never let another company's rows through
        raise SystemExit(f"database returned rows for CIK {sorted(wrong)} when CIK {cik} was asked")
    return data


# ---------------------------------------------------------------- shaping to the three client sheets
_SEC = [("is_equity", "Equity"), ("is_debt", "Debt"), ("is_option_to_acquire", "Option to Acquire Securities"),
        ("is_security_to_be_acquired", "Security to be Acquired"), ("is_pooled_fund", "Pooled Investment Fund Interests"),
        ("is_tenant_in_common", "Tenant-in-Common Securities"), ("is_mineral_property", "Mineral Property Securities")]


_YOI = {"overFiveYears": "over five years", "yetToBeFormed": "yet to be formed"}   # the box ticked instead of a year


def _d(v):   # ISO datetime/str -> date only
    return v[:10] if isinstance(v, str) and len(v) >= 10 else v


def _blow(v):   # bool -> 'true'/'false', None stays None
    return None if v is None else str(bool(v)).lower()


def _tflag(v):   # show 'true' only when true, else blank (client convention)
    return "true" if v else None


def _im(v):   # whole floats -> int
    return int(v) if isinstance(v, float) and v == int(v) else v


def _securities(r: dict) -> str:
    parts = [lbl for k, lbl in _SEC if r.get(k)]
    if r.get("is_other_type"):
        od = r.get("other_type_desc")
        parts.append(f"Other ({od})" if od else "Other")
    return "; ".join(parts)


def _edgar(cik, acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"


def _acceptance(cik: str) -> dict:
    """EDGAR acceptanceDateTime per accession (Form D only); {} on any failure. Needs SEC_USER_AGENT."""
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua and px.ENV_FILE.exists():
        for line in px.ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("SEC_USER_AGENT="):
                ua = line.split("=", 1)[1].strip().strip("\"'")
    if not ua:
        return {}
    import ssl
    import urllib.request
    try:                                               # certifi roots: the system store fails on some Macs (see nport.py)
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    try:
        req = urllib.request.Request(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", headers={"User-Agent": ua})
        d = json.loads(urllib.request.urlopen(req, timeout=60, context=ctx).read())["filings"]["recent"]
        return {a: acc for a, f, acc in zip(d["accessionNumber"], d["form"], d["acceptanceDateTime"]) if f in ("D", "D/A")}
    except Exception:
        return {}


FILINGS_COLS = ["accession_number", "cik", "form", "filing_date", "issuer_name", "jurisdiction", "entity_type",
    "year_of_inc", "issuer_city", "issuer_state", "industry_group", "fund_type", "revenue_range", "nav_range",
    "is_amendment", "previous_accession", "date_of_first_sale", "first_sale_yet_to_occur", "more_than_one_year",
    "securities", "exemptions", "business_combination", "minimum_investment_usd", "total_offering_amount_usd",
    "offering_amount_indefinite", "total_amount_sold_usd", "total_remaining_usd", "sales_clarification",
    "has_nonaccredited", "investors_already_invested", "sales_commission_usd", "finders_fee_usd",
    "gross_proceeds_to_insiders_usd", "use_of_proceeds_note", "signer", "signer_title", "signature_date",
    "edgar_index", "primary_doc_xml", "acceptance_datetime", "role"]
OFFERINGS_COLS = ["cik", "offering_id", "issuer_name", "first_filed", "last_filed", "filings", "date_of_first_sale",
    "securities", "exemptions", "offering_amount_usd", "amount_sold_usd", "first_reported_sold_usd", "investors",
    "accessions", "edgar_index", "role"]
PEOPLE_COLS = ["accession_number", "filing_date", "name", "relationship", "clarification"]


_CIK = [None]


def shape(data: dict) -> dict:
    cik = (data["filings"] or data["offerings"] or [{}])[0].get("cik")
    _CIK[0] = cik
    acc_dt = _acceptance(cik) if cik and os.environ.get("PX_FORMD_ACCEPTANCE_FROM_SEC") == "1" else {}   # Form D from AWS only
    sig = {}
    for s in data["signatures"]:
        sig.setdefault(s["accession_number"], s)   # first seq_key = primary signer
    chain = defaultdict(list)
    for c in sorted(data["chains"], key=lambda x: (x["file_num"] or "", x["filing_date"])):
        chain[c["file_num"]].append(c["accession_number"])
    order = {f["accession_number"]: f["filing_date"] for f in data["filings"]}

    filings = []
    for f in sorted(data["filings"], key=lambda x: x["filing_date"]):
        a = f["accession_number"]
        sg = sig.get(a, {})
        filings.append({"accession_number": a, "cik": f["cik"], "form": f["submission_type"], "filing_date": _d(f["filing_date"]),
            "issuer_name": f["issuer_name"], "jurisdiction": f["jurisdiction_of_inc"], "entity_type": f["entity_type"],
            "year_of_inc": f["year_of_inc"] or _YOI.get(f.get("year_of_inc_choice")), "issuer_city": f["issuer_city"], "issuer_state": f["issuer_state"],
            "industry_group": f["industry_group"], "fund_type": f["investment_fund_type"], "revenue_range": f["revenue_range"],
            "nav_range": f["nav_range"], "is_amendment": _blow(f["is_amendment"]), "previous_accession": f["previous_accession_number"],
            "date_of_first_sale": _d(f["sale_date"]), "first_sale_yet_to_occur": _tflag(f["sale_yet_to_occur"]),
            "more_than_one_year": _blow(f["more_than_one_year"]), "securities": _securities(f), "exemptions": f["exemptions_raw"],
            "business_combination": _blow(f["is_business_combination"]), "minimum_investment_usd": _im(f["minimum_investment"]),
            "total_offering_amount_usd": _im(f["total_offering_amount"]), "offering_amount_indefinite": str(bool(f["total_offering_amount_is_indefinite"])),
            "total_amount_sold_usd": _im(f["total_amount_sold"]), "total_remaining_usd": _im(f["total_remaining"]),
            "sales_clarification": f["sales_amt_clarification"], "has_nonaccredited": _blow(f["has_nonaccredited"]),
            "investors_already_invested": _im(f["total_investors"]), "sales_commission_usd": _im(f["sales_commission"]),
            "finders_fee_usd": _im(f["finders_fee"]), "gross_proceeds_to_insiders_usd": _im(f["gross_proceeds_used"]),
            "use_of_proceeds_note": f["gross_proceeds_clarification"], "signer": sg.get("signer_name"), "signer_title": sg.get("title"),
            "signature_date": _d(sg.get("signature_date")), "edgar_index": _edgar(f["cik"], a),
            "primary_doc_xml": _edgar(f["cik"], a) + "primary_doc.xml", "acceptance_datetime": acc_dt.get(a), "role": "company"})

    offerings = []
    for o in sorted(data["offerings"], key=lambda x: x["first_filing_date"]):
        accs = chain.get(o["file_num"], [o.get("first_accession")])
        offerings.append({"cik": o["cik"], "offering_id": o["first_accession"], "issuer_name": o["issuer_name"],
            "first_filed": _d(o["first_filing_date"]), "last_filed": _d(o["last_filing_date"]), "filings": _im(o["n_filings_in_chain"]),
            "date_of_first_sale": _d(o["first_sale_date"]), "securities": _securities(o), "exemptions": o["exemptions_raw"],
            "offering_amount_usd": _im(o["total_offering_amount"]), "amount_sold_usd": _im(o["total_amount_sold"]),
            "first_reported_sold_usd": _im(o["first_amount_sold"]), "investors": _im(o["total_investors"]),
            "accessions": "; ".join(a for a in accs if a), "edgar_index": _edgar(o["cik"], o["first_accession"]), "role": "company"})

    def nm(p):
        return " ".join(x for x in [p.get("first_name"), p.get("middle_name"), p.get("last_name")] if x)

    def rel(p):
        return "; ".join(x for x in [p.get("relationship_1"), p.get("relationship_2"), p.get("relationship_3")] if x)

    people = []
    for p in sorted(data["related_persons"], key=lambda x: (order.get(x["accession_number"], ""), int(x["seq_key"]) if str(x["seq_key"]).isdigit() else 0)):
        people.append({"accession_number": p["accession_number"], "filing_date": _d(order.get(p["accession_number"])),
            "name": nm(p), "relationship": rel(p), "clarification": p["relationship_clarification"]})
    return {"in_FORMD_filings": (FILINGS_COLS, filings), "in_FORMD_offerings": (OFFERINGS_COLS, offerings),
            "in_FORMD_people": (PEOPLE_COLS, people)}


XL_FONT, XL_NAVY = "Arial", "1F3A5F"                   # the workbook's own look (findings_excel.py)
XL_WRAP = {"sales_clarification", "use_of_proceeds_note", "securities", "exemptions", "accessions", "relationship", "clarification",
           "issuer_name", "name", "signer_title"}
XL_COUNT = {"investors_already_invested", "investors", "filings"}
ABOUT = {   # rows for the About sheet: sheet -> (source, what it gives, how it was read, header rows above the data, how checked)
    "Form D offerings": ("SEC Form D notices (the company's own D and D/A filings on EDGAR)",
                         None, "Input: team Form D database (schema pipeline_sit, table filings), not a local extract; no model", 1, None),
    "in_FORMD_filings": ("SEC Form D notices (the company's own D and D/A filings on EDGAR)",
                         "Every Form D filing: issuer, offering type, exemptions, amounts offered / sold / remaining, investors, fees, signer, link to the filing",
                         "Input: team Form D database (schema pipeline_sit, tables filings + signatures); no model; acceptance time not in the database (left empty)", 4,
                         "Each value is the filed value; compared field by field with the filing's primary_doc.xml"),
    "in_FORMD_offerings": ("SEC Form D notices (the company's own filings on EDGAR), grouped by offering",
                           "One row per offering: first and last filing, date of first sale, amounts offered and sold, investors, every accession",
                           "Input: team Form D database (schema pipeline_sit, table offerings); no model", 4,
                           "Amounts compared with the latest filing of the offering, first sale and first amount sold with the first filing"),
    "in_FORMD_people": ("SEC Form D notices, Related Persons (item 3)",
                        "Executive officers, directors and promoters named in each filing, with their relationship",
                        "Input: team Form D database (schema pipeline_sit, table related_persons); no model", 4,
                        "Each name and relationship compared with the filing's related persons list"),
}


def write_csvs(sheets: dict, out_dir: Path) -> None:
    import csv
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, (cols, rows) in sheets.items():
        with open(out_dir / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)


REC_COLS = ["accession_number", "filing_date", "submission_type", "sale_date", "file_num", "is_amendment",
    "previous_accession_number", "is_equity", "is_debt", "is_option_to_acquire", "is_business_combination", "other_type_desc",
    "revenue_range", "total_offering_amount", "total_amount_sold", "total_remaining", "total_investors", "minimum_investment",
    "sales_amt_clarification", "gross_proceeds_clarification", "year_of_inc", "issuer_name"]


def write_records(data: dict, out_dir: Path) -> dict:
    """work/out/<co>/formd_offerings.csv + formd_filings.csv in the layout records.py writes from a local Form D DuckDB,
    built here from the team database instead, so findings_excel's 'Form D offerings' sheet needs no local extract.
    Same rule as records.py: an amendment restates the whole offering; the latest filing of each offering is kept."""
    import csv

    filings = []
    for f in sorted(data["filings"], key=lambda x: x["filing_date"]):
        r = {k: _d(f.get(k)) if k in ("filing_date", "sale_date") else f.get(k) for k in REC_COLS}
        if r["year_of_inc"] in (None, ""):             # the filing ticks a box instead of a year (as the local extract writes it)
            r["year_of_inc"] = _YOI.get(f.get("year_of_inc_choice"), "")
        r["offering_key"] = f.get("file_num") or f.get("previous_accession_number") or f["accession_number"]
        filings.append(r)
    offerings: dict = {}
    for r in filings:
        offerings[r["offering_key"]] = r
    offs = sorted(offerings.values(), key=lambda r: r["sale_date"] or r["filing_date"] or "")
    kept = {r["accession_number"] for r in offs}
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = REC_COLS + ["offering_key"]
    for name, rows_, cs in (("formd_offerings.csv", offs, cols), ("formd_filings.csv", filings, cols + ["latest_of_offering"])):
        with open(out_dir / name, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cs, extrasaction="ignore")
            w.writeheader()
            for r in rows_:
                w.writerow({**r, "latest_of_offering": "yes" if r["accession_number"] in kept else "no"})
    return {"formd_offerings.csv": len(offs), "formd_filings.csv": len(filings)}


def _about(wb) -> None:
    """Name the source (SEC Form D on EDGAR) and the input (team database) of the Form D sheets on the About sheet."""
    import copy

    if "About" not in wb.sheetnames:
        return
    ab = wb["About"]
    head = next((r for r in range(1, ab.max_row + 1) if ab.cell(r, 1).value == "Sheet"), None)
    if head is None:
        return
    rows = {ab.cell(r, 1).value: r for r in range(head + 1, ab.max_row + 1) if ab.cell(r, 1).value}
    last = max(r for v, r in rows.items() if v in ("Holdings (filings)", "N-PORT holdings", "Form D offerings", "DOL 401(k)", "All evidence")
               or v in ABOUT)
    for name, (src, what, how, top, check) in ABOUT.items():
        if name not in wb.sheetnames:
            continue
        r = rows.get(name)
        if r is None:                                 # a new line right under the last sheet line, styled like it
            last += 1
            ab.insert_rows(last)
            for c in range(1, 7):
                ab.cell(last, c)._style = copy.copy(ab.cell(last - 1, c)._style)
            r = last
        rows_f = f"=COUNTA('{name}'!A:A)-1" if top > 1 else None   # all but the header row
        for c, v in enumerate([name, src, what, how, rows_f, check], 1):
            if v is not None:
                ab.cell(r, c, v)


def add_to_workbook(sheets: dict, workbook: Path) -> None:
    """Add (or replace) the three Form D sheets in an existing findings workbook (header in row 1, each accession linked
    to its EDGAR filing); their source and input are written on the About sheet."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.load_workbook(workbook)
    for name, (cols, rows) in sheets.items():
        if name in wb.sheetnames:
            del wb[name]
        ws = wb.create_sheet(name)
        for j, h in enumerate(cols, 1):              # header: as on the other sheets (findings_excel.sheet)
            c = ws.cell(1, j, h)
            c.font = Font(name=XL_FONT, bold=True, color="FFFFFF", size=10)
            c.fill = PatternFill("solid", fgColor=XL_NAVY)
            c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[1].height = 42
        link_col = "offering_id" if name == "in_FORMD_offerings" else "accession_number"
        for i, row in enumerate(rows, 2):
            for j, h in enumerate(cols, 1):
                v = row.get(h)
                c = ws.cell(i, j, v if v != "" else None)
                c.font = Font(name=XL_FONT, size=9)
                c.alignment = Alignment(vertical="top", wrap_text=h in XL_WRAP)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and (h.endswith("_usd") or h in XL_COUNT):
                    c.number_format = "#,##0"
                url = _edgar(row.get("cik") or _CIK[0], v) if h == link_col and v and (row.get("cik") or _CIK[0]) else (
                    v if h in ("edgar_index", "primary_doc_xml") and v else None)
                if url:
                    c.hyperlink = url
                    c.font = Font(name=XL_FONT, size=9, color="0563C1", underline="single")
        for j, h in enumerate(cols, 1):              # widths from the content, capped; wrapped text columns wider
            longest = max([len(str(r.get(h) or "")) for r in rows] + [len(h) * 0.8])
            ws.column_dimensions[get_column_letter(j)].width = (
                min(max(longest, 8) + 2, 60 if h in XL_WRAP else 26 if h in ("edgar_index", "primary_doc_xml") else 32))
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{1 + len(rows)}"
    _about(wb)
    wb.save(workbook)


def main() -> int:
    ap = argparse.ArgumentParser(description="Form D from the team database into the findings workbook.")
    ap.add_argument("company", help="config name: pipeline/config/<company>.json")
    ap.add_argument("--cik", help="the company's own CIK (default: config company.cik)")
    ap.add_argument("--workbook", help="findings workbook to add the three Form D sheets to (.xlsx)")
    ap.add_argument("--out-dir", help="also write the three sheets as CSVs here (default: work/out/<company>/formd_db)")
    ap.add_argument("--records", action="store_true", help="also write work/out/<company>/formd_offerings.csv + formd_filings.csv "
                    "(the input of the workbook's 'Form D offerings' sheet) from the database")
    ap.add_argument("--cached", action="store_true", help="reuse the rows saved by the last fetch (<out-dir>/db_rows.json.gz)")
    a = ap.parse_args()
    co = a.company
    cfg = json.loads(px.config_path(co).read_text(encoding="utf-8")) if px.config_path(co).exists() else {}
    cik = (a.cik or cfg.get("company", {}).get("cik") or "").strip()
    if not cik:
        sys.exit("no CIK: pass --cik or set company.cik in the config")
    out_dir = Path(a.out_dir) if a.out_dir else (px.OUT / co / "formd_db")
    cache = out_dir / "db_rows.json.gz"
    if a.cached and cache.exists():
        data = json.loads(gzip.decompress(cache.read_bytes()))
    else:
        data = fetch(cik)
        out_dir.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(gzip.compress(json.dumps(data).encode()))
    if not data["filings"]:
        sys.exit(f"CIK {cik.zfill(10)} has no Form D filings in {SCHEMA}")
    sheets = shape(data)
    counts = {n: len(r) for n, (c, r) in sheets.items()}
    write_csvs(sheets, out_dir)
    print(f"Form D from {SCHEMA} (CIK {cik.zfill(10)}): {counts} -> {out_dir}", flush=True)
    if a.records:
        print(f"Form D offerings records: {write_records(data, px.OUT / co)}", flush=True)
    if a.workbook:
        wb = Path(a.workbook)
        if not wb.exists():
            sys.exit(f"workbook not found: {wb}")
        add_to_workbook(sheets, wb)
        print(f"added 3 Form D sheets to {wb}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

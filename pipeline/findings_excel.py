#!/usr/bin/env python3
"""The findings workbook in the shared team layout (About sheet, one sheet per finding type, every value next to the same
value as written in the source, a Match column, the ground truth row or sentence, the printed page, and a link that opens
the filing at the text). Everything comes from the verified evidence files and the structured records; no model is used.

    python findings_excel.py <company> "<Company name>" <output folder>
"""
from __future__ import annotations

import bisect
import csv
import html
import json
import collections
import os
import re
import sys
import urllib.parse
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter as L
from openpyxl.workbook.properties import CalcProperties
from openpyxl.worksheet.hyperlink import Hyperlink

csv.field_size_limit(10**9)
co, name, dest = sys.argv[1], sys.argv[2], Path(sys.argv[3])
sys.path.insert(0, str(Path(__file__).resolve().parent))   # pipeline/: paths.py
sys.path.insert(0, str(Path(__file__).resolve().parent / "evidence"))
import paths as px  # noqa: E402
import prose_reader as PR  # noqa: E402  unreadable(): a PDF's machine-read text that is not words

ev = px.OUT / co / "evidence"
rd = lambda p: list(csv.DictReader(open(p, encoding="utf-8"))) if p.exists() else []   # noqa: E731
E = {r["evidence_id"]: r for r in rd(ev / "evidence_rows.csv")}
# footnote marks of a row and their meanings as printed in the filing (evidence/footnotes.py); empty when not run
FN = {r["evidence_id"]: r for r in rd(ev / "footnotes.csv")} if (ev / "footnotes.csv").exists() else {}


def footnotes_of(eid: str) -> str:
    """'(5) Position or portion thereof is an unfunded loan commitment ...' for each mark of the row, one per line; a mark
    whose legend is not in the filing says so."""
    f = FN.get(eid)
    if not f:
        return ""
    lines = [x.strip() for x in f["meanings"].split(" ‖ ") if x.strip()]
    if f["status"] != "all found":
        lines.append(f["status"].replace("not found in the filing:", "Not found in the filing:"))
    return "\n".join(lines)
LOC = {r["id"]: r for r in rd(ev / "locator.csv")}
H = rd(ev / "holdings_from_evidence.csv")
NP = rd(px.DUMPS / f"{co}_nport" / "nport_holdings.csv")
FD = rd(px.OUT / co / "formd_offerings.csv")
FD_ALL = rd(px.OUT / co / "formd_filings.csv")   # every filing (records.py); the earlier versions of each offering
DOL = rd(px.INPUTS / co / "data" / "plan_participants.csv")   # the 401(k) plan only (records.py); dol_form5500.csv holds every plan
LOOKF = {r["accession"]: r["why"] for r in rd(ev / "lookalike_filings.csv")}   # filings where company-finder dropped every mention (evidence_build)


def lookalike_text(why: str, printed: list) -> str:
    """The look-alike reason as shown: its example name ("e.g. Horizon3 Investment Management LLP") only when the filing prints
    that phrase as one piece of text, i.e. inside one of the rows this sheet lists for the filing. company-finder can read two
    lines of a PDF as one ("Caribbean, Bermuda" + "Horizon3" -> "Bermuda Horizon3"); such an example is left out."""
    m = re.search(r" \(e\.g\. (.+)\)$", why)
    norm = lambda x: " ".join(str(x).split()).lower()          # noqa: E731
    if m and not any(norm(m[1]) in norm(t) for t in printed):
        return why[:m.start()]
    return why
FONT, NAVY = "Arial", "1F3A5F"
BLUE, GREEN = "EAF1FB", "EAF6EC"
BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff￾￿]")


def enc(x: str) -> str:
    return urllib.parse.quote(x, safe="").replace("-", "%2D")     # "-" separates the parts of a text fragment


def link(url: str, text: str, prefix: str = "") -> str:
    """Opens the filing scrolled to the text, highlighted. The prefix (the words printed just before) picks the right place
    when the same text appears more than once."""
    if not text or not url.lower().endswith((".htm", ".html")):
        return url
    clean = lambda x: re.sub(r"\s+([,.;:)%])", r"\1", re.sub(r"\(\s+", "(", " ".join(x.split())))   # as the browser shows it   # noqa: E731
    text, prefix = clean(text), clean(prefix)
    return url + "#:~:text=" + (enc(prefix) + "-," if prefix else "") + enc(text)


def row_link(url: str, loc: dict, text: str, prefix: str = "") -> str:
    """A row's link as the locator checked it against the filing (evidence/fragments.py): "keep" (or an older locator
    file) is the link as before; "text" searches a longer text printed only on this row; "range" searches start,end (a text
    printed once just above the row, then the row's own text); "plain" opens the filing without a search."""
    mode = loc.get("link_mode") or "keep"
    if mode == "keep" or not url.lower().endswith((".htm", ".html")):
        return link(url, text, prefix)
    if mode == "plain":
        return url
    clean = lambda x: re.sub(r"\s+([,.;:)%])", r"\1", re.sub(r"\(\s+", "(", " ".join(x.split())))   # as link() does   # noqa: E731
    return url + "#:~:text=" + enc(clean(loc["link_start"])) + ("," + enc(clean(loc["link_end"])) if loc.get("link_end") else "")


def best_link(url: str, loc: dict, text: str, prefix: str = "") -> str:
    """The row's link: the locator's browser-rule directive (evidence/textlink.py, EC-36/EC-38) when it lands on the row,
    else the fragments.py link (row_link). An older locator file (directive + link_check, no directive_check) keeps its
    directive as before."""
    if loc.get("directive") and url.lower().endswith((".htm", ".html")) and (
            loc.get("directive_check") == "lands on the row" or ("directive_check" not in loc and loc.get("link_check"))):
        return url + "#:~:text=" + loc["directive"]
    return row_link(url, loc, text, prefix)


def cell_prefix(raw: str, prefix: str, text: str) -> str:
    """Keep the prefix only when it sits in the same table cell as the text: a browser matches inside one cell."""
    return prefix if prefix and any(prefix in c and text in c and c.find(prefix) < c.find(text) for c in raw.split("|")) else ""


def printed(raw: str, v) -> str:
    """The number as written in the row (with commas, brackets) that equals the value."""
    if v in ("", None):
        return ""
    v = abs(float(v))
    for c in re.findall(r"\(?\$?\s*\d[\d,]*(?:\.\d+)?\s*\)?", raw):
        n = re.sub(r"[^\d.]", "", c)
        try:
            if abs(float(n) - v) < 0.6:
                return c.strip()
        except ValueError:
            pass
    return ""


def sheet(wb, title, cols, rows, side=()):
    w = wb.create_sheet(title)
    for i, (_, h, wd) in enumerate(cols, 1):
        c = w.cell(1, i, h)
        c.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
        c.fill = PatternFill("solid", fgColor=NAVY)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        w.column_dimensions[L(i)].width = wd
    w.row_dimensions[1].height = 42
    for j, r in enumerate(rows, 2):
        r["#"] = j - 1
        for i, (k, _, _) in enumerate(cols, 1):
            v = r.get(k, "")
            if isinstance(v, str):
                v = BAD.sub(" ", v)
            c = w.cell(j, i, v if v != "" else None)
            if isinstance(v, str) and v.startswith("="):
                c.data_type = "s"      # EC-36: printed text such as "=†πDatabricks, Inc." (Lincoln's footnote marks) is text, not a formula
            c.font = Font(name=FONT, size=9)
            c.alignment = Alignment(vertical="top", wrap_text=k in ("ground", "found", "earlier"))
            if k in side:
                c.fill = PatternFill("solid", fgColor=BLUE if side[k] == "p" else GREEN)
            if k == "link" and v:
                base, _, frag = v.partition("#")       # the jump-to text goes in the link's location field: Numbers breaks a "#" inside the address
                c.hyperlink, c.value = Hyperlink(ref=c.coordinate, target=base, location=frag or None), "open"
                c.font = Font(name=FONT, size=9, color="0563C1", underline="single")
    w.freeze_panes = "B2"
    w.auto_filter.ref = f"A1:{L(len(cols))}{len(rows) + 1}"


fmt = lambda v: f"{float(v):,.0f}" if v not in ("", None) else ""   # noqa: E731
wb = Workbook()

# Holdings (filings): each number, the scale and the date as written in the filing, read again from the filing by
# evidence/written_proof.py; Match is computed there from those printed values, never assumed
WP = {r["evidence_id"]: r for r in rd(ev / "written_proof.csv")}
missing = [h["evidence_id"] for h in H if h["evidence_id"] not in WP]
if missing:
    sys.exit(f"written_proof.csv has no row for {len(missing)} holdings: run evidence/written_proof.py {co} first")
hold = []
for h in H:
    l_ = LOC.get(h["evidence_id"], {})
    w_ = WP[h["evidence_id"]]
    hold.append(dict(holder=h["holder"], hsrc=h.get("holder_source", ""), vehicle=h["vehicle"] if h["position_type"] == "spv_interest" else "direct", ptype=h["position_type"].replace("_", " "),
                     security=h["security"], sh=fmt(h["shares"] or h["par"]), sh_w=w_["qty_w"], cost=fmt(h["cost_usd"]), cost_w=w_["cost_w"], fv=fmt(h["fair_value_usd"]), fv_w=w_["value_w"],
                     cm=fmt(h["commitment_usd"]), cm_w=w_["commitment_w"], unit=w_["unit_w"], scale_chk=w_.get("scale_check", ""), asof=h["as_of_date"], asof_src=w_["asof_src"], asof_w=w_["asof_w"],
                     match=w_["match"], proof={"A N-PORT": "also equal to the fund's Form N-PORT filing", "A tag": "iXBRL tag", "A XML": "N-CEN XML"}.get(h["tier"], "printed table"),
                     ground=w_["ground"], form=h["form"], filer=re.sub(r"\s*\(CIK \d+\)", "", h["filer"]), filed=h["filing_date"], page=l_.get("page", ""),
                     search=l_.get("search_text", ""), link=best_link(h["sec_url"], l_, l_.get("search_text", ""), cell_prefix(w_["ground"], l_.get("prefix", ""), l_.get("search_text", ""))), fn=footnotes_of(h["evidence_id"])))
HC = [("#", "#", 5), ("holder", "Holder", 26), ("hsrc", "How the holder is named", 22), ("vehicle", "Vehicle", 16), ("ptype", "Type", 12), ("security", "Security", 10),
      ("sh", "Shares / principal (pipeline)", 13), ("sh_w", "Shares / principal as written in the filing", 15), ("cost", "Cost $ (pipeline)", 14), ("cost_w", "Cost as written in the filing", 14),
      ("fv", "Fair value $ (pipeline)", 14), ("fv_w", "Fair value as written in the filing", 14), ("cm", "Undrawn commitment $ (pipeline)", 13), ("cm_w", "Commitment as written", 12),
      ("unit", "Scale as written in the filing", 22), ("scale_chk", "Scale check: value per share vs N-PORT price", 26), ("asof", "As of (pipeline)", 11), ("asof_src", "Where the date is written", 16), ("asof_w", "Date as written in the filing", 34),
      ("match", "Match", 30), ("proof", "Second source", 20), ("ground", "Row as printed in the filing", 60),
      ("form", "Form", 8), ("filer", "Filed by", 24), ("filed", "Filing date", 11),
      ("fn", "Footnote marks (meaning as printed in the filing)", 45), ("page", "Page (printed in the filing)", 9), ("search", "Search text", 12), ("link", "Source (opens at the text)", 10)]
side = {"sh": "p", "sh_w": "g", "cost": "p", "cost_w": "g", "fv": "p", "fv_w": "g", "cm": "p", "cm_w": "g", "asof": "p", "asof_w": "g"}
sheet(wb, "Holdings (filings)", HC, hold, side)

# N-PORT holdings (structured records). "As filed" is read from the filing's own N-PORT XML (dumps/<co>_nport/xml/<accession>.xml.gz):
# the <invstOrSec> whose balance and valUSD equal the record, its numbers exactly as the XML writes them.
import gzip as _gz
_XML = {}


def nport_xml(acc: str) -> list:
    if acc not in _XML:
        _XML.clear()
        f = px.DUMPS / f"{co}_nport" / "xml" / f"{acc}.xml.gz"
        out = []
        if f.exists():
            x = _gz.decompress(f.read_bytes()).decode("utf-8", errors="ignore")
            for b in re.findall(r"<(?:\w+:)?invstOrSec>(.*?)</(?:\w+:)?invstOrSec>", x, re.S):
                g = lambda tag: (re.search(rf"<(?:\w+:)?{tag}>([^<]*)</", b) or [None, ""])[1].strip()   # noqa: E731
                out.append(dict(balance=g("balance"), units=g("units"), val=g("valUSD"), pct=g("pctVal"), lvl=(re.search(r'fairValLevel="?([^"<> ]+)', b) or re.search(r"<(?:\w+:)?fairValLevel>([^<]*)<", b) or [None, ""])[1]))
        _XML[acc] = out
    return _XML[acc]


def num_or_none(s):
    """A number written in the XML or the record; None for "N/A" or nothing."""
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def exact(s: str, money: bool = False) -> str:
    """A number as the source writes it, with thousands commas added and no rounding (money keeps at least 2 decimals)."""
    if s in (None, ""):
        return ""
    if num_or_none(s) is None:
        return s                                   # "N/A" stays as written
    neg, s = s.startswith("-"), s.lstrip("-")
    a, _, b = s.partition(".")
    b = b.rstrip("0")
    if money:
        b = (b + "00")[:max(2, len(b))]
    return ("-" if neg else "") + f"{int(a or 0):,}" + (f".{b}" if b else "")


npr = []
n_xml = 0
for r in sorted(NP, key=lambda x: (x["report_date"], x["fund_house"], x["series"])):
    u = r["shares"] or r["par_or_units"]
    hit = next((x for x in nport_xml(r["accession"]) if num_or_none(x["balance"]) is not None and num_or_none(x["val"]) is not None
                and abs(num_or_none(x["balance"]) - (num_or_none(u) or 0)) < 1e-6 and abs(num_or_none(x["val"]) - (num_or_none(r["value_usd"]) or 0)) < 0.005), None)
    if hit:
        n_xml += 1
        uw, vw, pw, lw = f"{exact(hit['balance'])} ({hit['units']})", f"${exact(hit['val'], True)}", hit["pct"], hit["lvl"]
        match = "Yes: units and value equal the filing's N-PORT XML; the as-filed columns show the XML's own numbers"
    elif nport_xml(r["accession"]):                    # the filing is on disk and none of its holdings has these units and value
        uw, vw, pw, lw = "", "", "", ""
        match = "No: the filing's N-PORT XML has no holding with these units and value"
    else:                                                # nothing to compare with: say so, never claim a check
        uw, vw, pw, lw = "", "", "", ""
        match = "Not checked: the filing's N-PORT XML is not on disk; the pipeline values come from the team N-PORT database"
    house = r["fund_house"] if r["fund_house"] and r["fund_house"] != "(unmapped)" else r["registrant"]
    npr.append(dict(cik=(r.get("cik") or "").lstrip("0"), rd=r["report_date"], house=house, fund=r["series"] or r["registrant"], sec=f"{r['title']} ({r['asset_cat']}, {r['unit']})",
                    units=exact(str(u)) if u else "", units_w=uw, val=exact(r["value_usd"], True) if r["value_usd"] else "", val_w=vw,
                    pct=pw, lvl=lw, ground=f"Filing: Form {r['form']} {r['accession']}", match=match, link=r["sec_url"]))
NC = [("#", "#", 5), ("rd", "Report date", 11), ("house", "Fund house (team database label, not in the filing)", 16), ("fund", "Fund", 28), ("sec", "Security as filed", 30), ("units", "Units (pipeline)", 12),
      ("units_w", "Units as filed", 16), ("val", "Value $ (pipeline)", 14), ("val_w", "Value as filed", 16), ("pct", "% of fund (as filed)", 8), ("lvl", "Fair-value level (as filed)", 8),
      ("match", "Match", 26), ("link", "EDGAR filing", 10), ("own", "This fund's own reports that name the company (filled below)", 60)]
sheet(wb, "N-PORT holdings", NC, npr, {"units": "p", "units_w": "g", "val": "p", "val_w": "g"})

# Form D offerings (structured records): one row per offering, its latest filing; the earlier filings of the same offering
# (an amendment restates the whole offering) are listed in their own column with their own values, as filed
EARLIER: dict = {}
for f in FD_ALL:
    if f.get("latest_of_offering") == "no":
        EARLIER.setdefault(f["offering_key"], []).append(f)


def earlier(r) -> str:
    if not FD_ALL:
        return "Not recorded: run sources/records.py again"
    key = r.get("offering_key") or r.get("file_num") or r.get("previous_accession_number") or r["accession_number"]
    xs = sorted(EARLIER.get(key, []), key=lambda f: (f["filing_date"], f["accession_number"]))
    if not xs:
        return "None: this is the offering's only filing"
    return f"{len(xs)} earlier filing(s) of this offering (file no. {r.get('file_num') or '-'}), replaced by this one:\n" + "\n".join(
        f"{f['submission_type']} filed {f['filing_date']}, accession {f['accession_number']}: first sale {f['sale_date']}, offered ${fmt(f['total_offering_amount'])}, "
        f"sold ${fmt(f['total_amount_sold'])}, investors {exact(f['total_investors'])}" for f in xs)


# the EDGAR folder of a filing is under the company's own CIK; the first part of the accession number is the CIK of whoever
# submitted the filing, a filing agent for some (Kalshi's 2025-26 Form Ds: agent 1231919), and a folder under it does not exist
CO_CIK = str(json.load(open(px.config_path(co), encoding="utf-8"))["company"]["cik"]).lstrip("0")
fdr = []
for r in FD:
    acc = r["accession_number"]
    cik = CO_CIK
    fdr.append(dict(filed=r["filing_date"], form=r["submission_type"], acc=acc, first=r["sale_date"], first_w=f"{r['sale_date']} (SALE_DATE)",
                    off=fmt(r["total_offering_amount"]), off_w=f"{fmt(r['total_offering_amount'])} (TOTALOFFERINGAMOUNT)" if r["total_offering_amount"] else "",
                    sold=fmt(r["total_amount_sold"]), sold_w=f"{fmt(r['total_amount_sold'])} (TOTALAMOUNTSOLD)" if r["total_amount_sold"] else "",
                    inv=exact(r["total_investors"]), inv_w=f"{exact(r['total_investors'])} (TOTALNUMBERALREADYINVESTED)" if r["total_investors"] else "",
                    match="Yes: every value is the same as in the Form D record", ground=f"SEC Form D data set, accession {acc}", earlier=earlier(r),
                    link=f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{acc}-index.htm"))
DC = [("#", "#", 5), ("filed", "Filed", 11), ("form", "Form", 7), ("acc", "Accession", 22), ("first", "First sale (pipeline)", 12), ("first_w", "First sale as filed", 24),
      ("off", "Offered $ (pipeline)", 15), ("off_w", "Offered as filed", 30), ("sold", "Sold $ (pipeline)", 15), ("sold_w", "Sold as filed", 26), ("inv", "Investors (pipeline)", 10),
      ("inv_w", "Investors as filed", 30), ("match", "Match", 26), ("earlier", "Earlier versions of this offering (replaced by this filing)", 70), ("link", "EDGAR filing", 10)]
sheet(wb, "Form D offerings", DC, fdr, {"first": "p", "first_w": "g", "off": "p", "off_w": "g", "sold": "p", "sold_w": "g", "inv": "p", "inv_w": "g"})

# DOL 401(k) (structured records)
FIELDS = {"5500": ("TOT_ACT_PARTCP_BOY_CNT", "TOT_ACTIVE_PARTCP_CNT"), "5500-SF": ("SF_TOT_ACT_PARTCP_BOY_CNT", "SF_TOT_ACT_PARTCP_EOY_CNT")}
if DOL and "form" not in DOL[0]:                       # written by an older records.py: 5500 and 5500-SF rows cannot be told apart
    print("DOL 401(k): plan_participants.csv has no 'form' column (an older records.py wrote it); DOL field names left out: run sources/records.py again", flush=True)
FIELD = lambda r, i: FIELDS[r["form"]][i] if r.get("form") in FIELDS else "DOL field not recorded: run sources/records.py again"   # noqa: E731
EIN = lambda e: f"{e[:2]}-{e[2:]}" if len(e) == 9 and e.isdigit() else e   # noqa: E731
dol = [dict(year=r["plan_year"], plan=r["plan_number"], sponsor=f"{r['sponsor']} (EIN {EIN(r['sponsor_ein'])})" if r.get("sponsor") else "",
            form=r.get("form", ""), ack=r.get("ack_id", ""), boy=r["active_boy"], boy_w=f"{r['active_boy']} ({FIELD(r, 0)})",
            act=r["active_eoy"], act_w=f"{r['active_eoy']} ({FIELD(r, 1)})",
            match="Yes: every number is the same as in the DOL field" if r.get("form") in FIELDS else "Not shown: run sources/records.py again",
            link="https://www.dol.gov/agencies/ebsa/about-ebsa/our-activities/public-disclosure/foia/form-5500-datasets") for r in DOL]
OC = [("#", "#", 5), ("year", "Plan year", 9), ("sponsor", "Plan sponsor as filed", 30), ("plan", "Plan number", 9), ("form", "Form", 8), ("boy", "Active participants, start (pipeline)", 14), ("boy_w", "As filed (DOL field)", 30),
      ("act", "Active participants (pipeline)", 14), ("act_w", "As filed (DOL field)", 30), ("match", "Match", 26), ("ack", "DOL filing ID (ACK_ID)", 34), ("link", "DOL data set", 10)]
sheet(wb, "DOL 401(k)", OC, dol, {"boy": "p", "boy_w": "g", "act": "p", "act_w": "g"})

# All evidence: every mention of the company the scan found, and what happened to it
LOCALL = LOC


def tidy(x: str) -> str:
    """Text as a reader sees it: a tag cut at either end of a fixed-length piece is removed, never shown."""
    x = re.sub(r'^[^<>]*?"\s*/?>\s*', "", x) if re.match(r'^[^<>]*?"\s*/?>', x) else x
    lt = x.rfind("<")
    if lt >= 0 and x.rfind(">") < lt:
        x = x[:lt]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", x)).strip()

IXP = {x["evidence_id"]: x["printed_row"] for x in rd(ev / "ixbrl_printed.csv")} if (ev / "ixbrl_printed.csv").exists() else {}


def readable(r: dict) -> str:
    """The evidence as filed, without markup: a table row or sentence as printed; iXBRL tags and N-CEN XML fields as
    'name = value', the value exactly as the filing gives it (iXBRL: with the tag's scale and sign applied)."""
    x = r["raw"]
    if r["method"] == "iXBRL tag" and IXP.get(r["evidence_id"]):      # the table row printed on the page around the tags
        return IXP[r["evidence_id"]]
    if r["method"] == "iXBRL tag" and x.lstrip().startswith("{"):
        try:
            d = json.loads(x)
        except ValueError:                             # the scan keeps 300 characters of the tags: show them as text
            return "iXBRL tags (scale and sign applied): " + tidy(x)
        return "iXBRL tags (scale and sign applied): " + " | ".join(f"{k} = {v:,.10g}" if isinstance(v, (int, float)) else f"{k} = {v}" for k, v in d.items())
    if r["method"] == "N-CEN XML":
        fields = re.findall(r"<(\w+)((?:\s+\w+=\"[^\"]*\")*)\s*(?:/>|>([^<]*)</\1>)", x)
        out = []
        for name, attrs, val in fields:
            if val.strip():
                out.append(f"{name} = {val.strip()}")
            out += [f"{name} {a} = {b}" for a, b in re.findall(r'(\w+)="([^"]*)"', attrs)]
        return "N-CEN XML fields: " + " | ".join(out)
    if r["method"] == "table":
        return table_text(tidy(x))
    return tidy(x)


BULLET = re.compile(r"[●•▪◦·○■□►➢✓*\-–—]")


def table_text(x: str) -> str:
    """A table row as a reader sees it. Filings often print a sign in its own cell: "(2,524" | ")" , "13" | "%", "$" | "1,000".
    Those pieces are put back on their number; every value and every other cell stays as printed."""
    out = []
    for c in (c.strip() for c in x.split("|")):
        if out and re.fullmatch(r"[)%]{1,2}", c):          # a closing bracket or percent sign on its own
            out[-1] += c
        elif out and re.fullmatch(r"\(?\$|\$?\(", out[-1]):   # a dollar sign or opening bracket on its own
            out[-1] += c
        else:
            out.append(c)
    out = [re.sub(r"([($])\s+(?=[\d$(])", r"\1", c) for c in out]  # "( 2,524" -> "(2,524", "$ 1,000" -> "$1,000"
    return " | ".join(out)


def printed_date(r: dict) -> str:
    """A row with no date of its own that is not a position: the one "as of" date printed for its whole table (in the
    table's header or the heading / lead-in right above it), as YYYY-MM-DD like the other table dates. A position keeps
    the date the pipeline checked it with, even when that is none (it is then held back for review)."""
    import datetime as dt
    if r.get("tier") != "not a position" or not r.get("printed_as_of"):
        return ""
    try:
        return dt.datetime.strptime(r["printed_as_of"], "%B %d, %Y").date().isoformat()
    except ValueError:
        return ""


def list_item(r: dict) -> bool:
    """A bullet laid out as a one-row table: a bullet mark and the item's text, nothing else."""
    cells = [c.strip() for c in tidy(r["raw"]).split("|") if c.strip()]
    return r["method"] == "table" and len(cells) == 2 and bool(BULLET.fullmatch(cells[0])) and not re.search(r"(?<![A-Za-z])\d", cells[1])   # "Horizon3" is a name, "1,000" an amount


held_ids = {h["evidence_id"] for h in H}
repeat_ids = {x for h in H for x in (h.get("other_evidence_ids") or "").split()}
_acc_of_holding = {x: E[h["evidence_id"]]["accession"] for h in H for x in (h.get("other_evidence_ids") or "").split()}
same_filing_ids = {x for x in repeat_ids if x in E and E[x]["accession"] == _acc_of_holding[x]}
failed = {x["evidence_id"]: x["fail"] for x in rd(ev / "validation_fail.csv")}
conflict_ids = {x["evidence_id"] for x in rd(ev / "holdings_conflicts.csv")}
subtotal = {x["evidence_id"]: x.get("why", "") for x in rd(ev / "holdings_subtotals.csv")}   # left out of Holdings by evidence_holdings
PRINTED: dict = collections.defaultdict(list)       # accession -> the text of each row listed for it (look-alike examples are checked against it)
for _r in E.values():
    PRINTED[_r["accession"]].append(readable(_r))
for _p in rd(ev / "prose_sentences.csv"):
    if _p.get("kind") != "hidden":
        PRINTED[_p["accession"]].append(_p["sentence"])
LOOKS = {a: lookalike_text(w, PRINTED.get(a, [])) for a, w in LOOKF.items()}
WHY = lambda r: ("Verified: in Holdings" if r["evidence_id"] in held_ids else   # noqa: E731
                 "Verified: same position as one in Holdings, printed a second time in the same filing (e.g. its restricted-securities note)" if r["evidence_id"] in same_filing_ids else
                 "Verified: same row as one in Holdings, printed again in another filing" if r["evidence_id"] in repeat_ids else
                 "Held back: " + r["why"] if r["tier"] == "C review" else
                 "Not the company: " + LOOKS[r["accession"]] if r["tier"] == "not a position" and r.get("accession") in LOOKS else
                 "Not a position: " + re.sub(r"^not a position:\s*", "", r["why"] or r.get("problem", "")) if r["tier"] == "not a position" else
                 "Held back: failed a check (" + failed[r["evidence_id"]] + ")" if r["evidence_id"] in failed else
                 "Held back: another filing gives this position a different number" if r["evidence_id"] in conflict_ids else
                 "Not a position: " + (subtotal[r["evidence_id"]] or "issuer subtotal") if r["evidence_id"] in subtotal else
                 "Not a position: no amount in the row" if not any(r.get(k) for k in ("qty", "cost", "value", "commitment")) else
                 "Not in Holdings: no rule placed this row (check by eye)")
# A PDF line whose machine-read text is not words (prose_reader.unreadable: a scanned page's text layer read a stamp or seal
# as symbols), a table line here or a "pdf unreadable" prose row below, keeps that text but labelled: the column promises
# the words as printed
SCAN = "scanned page: the PDF's machine-read text is unreadable; the printed words differ"
NOT_PRINTED = f"NOT AS PRINTED ({SCAN}): "
allr = []
for r in E.values():
    l_ = LOCALL.get(r["evidence_id"], {})
    li = list_item(r)
    garbled = r["method"] == "pdf line" and PR.unreadable(readable(r))
    allr.append(dict(kind="list item" if li else "PDF line, unreadable" if garbled else {"table": "table row", "iXBRL tag": "iXBRL tag", "N-CEN XML": "N-CEN XML", "pdf line": "PDF line",
                                                                                        "text layout": "table row (page layout, no HTML table)"}.get(r["method"], r["method"]),   # EC-31: a schedule drawn with positioned text is a table on the page
                     form=r["form"], filer=re.sub(r"\s*\(CIK \d+\)", "", r["filer"]), filed=r["file_date"], asof=r.get("report_date") or r["as_of"] or printed_date(r),
                     text=readable(r).replace(" | ", " ", 1) if li else NOT_PRINTED + readable(r) if garbled else readable(r), status=WHY(r), page=l_.get("page", ""),
                     link=best_link(r["url"], l_, l_.get("search_text", ""), cell_prefix(r["raw"], l_.get("prefix", ""), l_.get("search_text", ""))), acc=r["accession"],
                     fn=footnotes_of(r["evidence_id"])))
# Mentions outside tables, read again by the filing's structure (evidence/prose_reader.py): the sentence that names the
# company with its whole block, or a name / heading / cell that is not a sentence. Mentions inside hidden XBRL data are
# not on any page and are counted on the About sheet, not listed.
# A sentence is shown whole (Excel's cell limit is 32,767); other kinds are cut at 1,000 characters.
PATHS = {r["sec_url"]: px.DUMPS / m.name.replace("_manifest.csv", "") / r["file"] for m in px.DUMPS.glob(f"{co}*_manifest.csv")
         for r in csv.DictReader(open(m, encoding="utf-8"))}
_blocks: dict = {}
PNO_BLOCK = re.compile(r"</?(?:p|div|li|td|th|tr|table|h[1-6]|blockquote|center)\b[^>]*>|<br\s*/?>\s*<br\s*/?>", re.I)   # the count used by earlier workbooks


def paragraph_no(url: str, pos) -> object:
    """The paragraph number of character pos in the filing at url: block tags (p, div, li, td ...) closed before it, on the
    same text the scan read; "" when the row has no position in an HTML / text file."""
    p_ = PATHS.get(url)
    if not str(pos).isdigit() or p_ is None or not p_.exists() or p_.suffix.lower() not in (".htm", ".html", ".txt"):
        return ""
    if url not in _blocks:
        _blocks.clear()                                  # one filing at a time: prose rows come sorted by filing
        t = re.sub(r"</?(?:table|tr|td|th)\b", lambda x: x[0].lower(), p_.read_text(encoding="utf-8", errors="ignore"), flags=re.I)
        _blocks[url] = [b.end() for b in PNO_BLOCK.finditer(t)]
    return bisect.bisect_right(_blocks[url], int(pos))


prose = sorted(rd(ev / "prose_sentences.csv"), key=lambda r: (r["url"], int(r["pos"]) if r["pos"].isdigit() else 0))
if prose and "kind" not in prose[0]:
    sys.exit(f"prose_sentences.csv has no kind column: run evidence/prose_reader.py {co} first")
KIND = {"sentence": ("sentence", "Sentence that names the company"), "pdf line": ("PDF text", "Text of a PDF filing that names the company"),
        "heading or label": ("name or heading", "Names the company; not a sentence and no amount next to it"),
        "table cell": ("table cell", "Names the company in a table cell with no amount"),
        "list item": ("list item", "Names the company in a line of a list (not a full sentence)"),
        "hidden text": ("hidden text", "Names the company in text too small to read on the page (e.g. the text layer under a slide picture); a reader sees only the picture"),
        "pdf table line": ("PDF table line", "Held back: a line of a PDF table that names the company; its amounts are not read by rule, check by eye"),
        "pdf unreadable": ("PDF text, unreadable", f"Held back: {SCAN}; read the page itself")}
n_hidden = 0
# PX_LAYER_LLM=1 (opt-in, evidence/layer_trim.py): for a "hidden text" mention, the passage a language model pointed at in
# the text layer, used only when every check of layer_trim passed (a verbatim piece of the layer that holds the name).
# Without the flag the workbook is the rule-only one.
LAYER = {(r["url"], r["pos"]): r for r in rd(ev / "layer_trim.csv")} if os.environ.get("PX_LAYER_LLM") == "1" and (ev / "layer_trim.csv").exists() else {}
n_layer, layer_seen = 0, set()
LONGEST = {}                         # two mentions in one statement: the longest checked paragraph of the two is listed
for r in LAYER.values():
    if r["status"].startswith("ok") and len(r["paragraph"]) > len(LONGEST.get((r["accession"], r["statement"]), {}).get("paragraph", "")):
        LONGEST[(r["accession"], r["statement"])] = r
for p_ in prose:
    if p_["kind"] == "hidden":
        n_hidden += 1
        continue
    l_ = LOCALL.get(f"S{p_['accession']}:{p_['pos']}", {})
    kind, status = KIND[p_["kind"]]
    lt = LAYER.get((p_["url"], p_["pos"]))
    cap = None
    if p_["kind"] == "hidden text" and lt and lt["status"].startswith("ok"):
        if (p_["accession"], lt["statement"]) in layer_seen:        # two mentions in one statement: listed once
            continue
        layer_seen.add((p_["accession"], lt["statement"]))
        lt = LONGEST[(p_["accession"], lt["statement"])]
        n_layer += 1
        p_ = {**p_, "sentence": lt["statement"], "block": lt["paragraph"]}
        cap = 32000                                                   # no length limit (an Excel cell holds 32,767)
        status += ("; the language model confirmed it is the company (with the company profile) and picked the statement and whole paragraph "
                   "from the text layer, pointing at words only; checked word for word against the filing"
                   + (f"; page furniture / code left out: {lt['removed']}" if lt["removed"] else "")
                   + (f"; {lt['status'][3:].strip(' ()')}" if lt["status"] != "ok" else ""))
    elif p_["kind"] == "hidden text" and lt and "held back" in lt["status"]:     # the model says the text is not the company
        status = (f"Held back: the language model (GPT-4.1, with the company profile) judged this is not {name}"
                  f" (confidence {lt.get('company_confidence', '')}): {lt.get('company_reason', '')}")
    allr.append(dict(kind=kind, form=p_["form"], filer=re.sub(r"\s*\(CIK \d+\)", "", p_["filer"]), filed=p_["file_date"], asof=p_.get("period_named") or p_.get("period", ""),   # the period its text names, else the filing's own period (never a table's heading date)
                     text=p_["sentence"][:cap or 32000] if cap or p_["kind"] in ("sentence", "list item") else (NOT_PRINTED if p_["kind"] == "pdf unreadable" else "") + p_["sentence"][:1000],
                     status=f"Not the company: {LOOKS[p_['accession']]}" if p_["accession"] in LOOKS else status,
                     para=p_["block"][:cap or 4000] if p_["kind"] in ("sentence", "hidden text", "list item") else "", pno=paragraph_no(p_["url"], p_["pos"]),
                     page=l_.get("page", ""), link=best_link(p_["url"], l_, l_.get("search_text", "")), acc=p_["accession"]))
allr.sort(key=lambda r: (r["filed"], r["acc"]))
AC = [("#", "#", 6), ("kind", "Kind", 11), ("form", "Form", 8), ("filer", "Filed by", 28), ("filed", "Filing date", 11), ("asof", "As of", 11),
      ("text", "Evidence (table row or sentence, as printed)", 80), ("para", "Whole paragraph (sentences only)", 90), ("pno", "Paragraph no.", 9), ("fn", "Footnote marks (meaning as printed in the filing)", 45), ("status", "What happened to it", 44), ("page", "Page", 9), ("link", "Source (opens at the text)", 10)]
sheet(wb, "All evidence", AC, allr)

# Indirect mentions: pronouns (it / its / they / the company ...) the model tied to the company, only where the paragraph
# does not name the company itself (a paragraph that names it is already in All evidence from string match)
IND = rd(px.OUT / co / "indirect_located.csv") if (px.OUT / co / "indirect_located.csv").exists() else []


def ind_row(r):
    who = (name.split(",")[0] if r["company_id"].startswith("C") else f"the filer ({r['filer']})" if r["company_id"].startswith("F")
           else "none (no company / not this one)")
    url = r["url"] if r["url"].lower().endswith((".htm", ".html")) else f"{r['url']}#page={r['page']}"
    return dict(form=r["form"], filer=r["filer"], filed=r["filed"], word=r["trigger"], text=r["sentence"][:1000], answer=who,
                conf=int(r["confidence"]) if str(r["confidence"]).isdigit() else r["confidence"], reason=r["reason"],
                page=r["page"], search=r["search_text"], link=link(url, r["search_text"]), acc=r["accession"])


IC = [("#", "#", 6), ("form", "Form", 8), ("filer", "Filed by", 28), ("filed", "Filing date", 11), ("word", "Word", 12),
      ("text", "Sentence, as printed", 80), ("answer", "Refers to (model)", 22), ("conf", "Confidence", 10), ("reason", "Model's reason", 44),
      ("page", "Page", 9), ("search", "Search text (Ctrl+F)", 34), ("link", "Source (opens at the word)", 10)]
seen_i, ind, ind_dup = set(), [], 0
IND.sort(key=lambda r: r.get("name_in_paragraph") == "yes")   # a place in a paragraph that does not name the company first
for r in IND:
    k = (r["accession"], r["search_text"], r["page"])            # same words on the same page = the same place in the filing
    if r["company_id"].startswith("C") and r["status"] == "resolved" and k not in seen_i:
        seen_i.add(k)
        if r.get("name_in_paragraph") == "yes":                # the paragraph is already an All evidence row: not repeated here
            ind_dup += 1
            continue
        ind.append(ind_row(r))
ind.sort(key=lambda r: (r["filed"], r["acc"]))
sheet(wb, "Indirect mentions", IC, ind)
n_ind_sent = sum(1 for r in IND if r.get("decided_by") == "llm")

# N-PORT holders: the fund's own reports (N-CSR, N-CSRS, ...) that EDGAR full-text search found for the name, i.e. the filings
# by the same registrant CIK in the download list, and how many All evidence rows each gives for the company. An N-PORT
# holder with none is flagged: the holding is then shown by N-PORT alone, with no report of the fund that was read.
MAN = rd(px.DUMPS / f"{co}_manifest.csv")
by_cik = collections.defaultdict(list)
for m_ in MAN:
    c_ = re.search(r"\(CIK (\d+)\)", m_["filer"])
    if c_ and not m_["form"].startswith("NPORT"):
        by_cik[c_[1].lstrip("0")].append(m_)
rows_of = collections.Counter(r["acc"] for r in allr if not r["status"].startswith("Not the company"))
NPW = wb["N-PORT holdings"]
col = [h for _, h, _ in NC].index("This fund's own reports that name the company (filled below)") + 1
NPW.cell(1, col).value = "This fund's own reports that name the company (EDGAR full-text search, same registrant CIK)"
n_none = 0
for j, r in enumerate(npr, 2):
    rep = sorted({(m_["file_date"], m_["form"], m_["accession"]) for m_ in by_cik.get(r["cik"], [])}, reverse=True)
    if rep:
        v = "; ".join(f"{f} filed {d}, {a}: " + (f"{rows_of[a]} row(s) in All evidence" if rows_of[a] else "no company row in All evidence") for d, f, a in rep)
    else:
        n_none += 1
        v = "NONE FOUND: EDGAR full-text search lists no other filing of this fund that names the company; the holding rests on N-PORT alone"
    NPW.cell(j, col, v).font = Font(name=FONT, size=9)
    NPW.cell(j, col).alignment = Alignment(vertical="top", wrap_text=True)
print(f"N-PORT holders with none of their own reports found: {n_none} of {len(npr)} rows", flush=True)

# About
s = wb.active
s.title = "About"
s.sheet_view.showGridLines = False
s["A1"] = f"{name}: findings and their ground truth"
s["A1"].font = Font(name=FONT, size=16, bold=True)
s["A2"] = ("Every value comes from fixed rules; no language model is used in this workbook, except the mention finder's look-alike check: "
           "All evidence rows marked 'Not the company' are in filings where the finder dropped every mention, by that check or by its name rule")
if LAYER:
    s["A2"] = s["A2"].value + (f". Also, in {n_layer} 'hidden text' rows (the text layer under a picture) the passage was picked by a language model, "
                               "after checking with the company profile that the text is about the company; it only points at the first and last words, and the "
                               "passage is a verbatim piece of the filing's text layer, checked by rule")
s["A2"].font = Font(name=FONT, size=9)
s["A4"] = "Each finding sits next to its ground truth: the exact table row, sentence or structured record it was taken from, with every value as written in the source."
s["A4"].font = Font(name=FONT, size=10)
head = ["Sheet", "Source (form / data set)", "What it gives", "How it was read", "Rows", "How it is checked against the ground truth"]
for i, h in enumerate(head, 1):
    c = s.cell(6, i, h)
    c.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
    c.fill = PatternFill("solid", fgColor=NAVY)
about = [("Holdings (filings)", "Fund filings (N-CSR, N-CSRS, N-2, 424B3, 10-Q, 10-K): schedules of investments", "Shares or principal, cost, fair value, undrawn commitment of each fund's position",
          "Rules: printed column header, unit and date; iXBRL tags; on converted PDF pages, the column label printed above each number", "Every number written in the table row; unit and date printed; two independent readings of the row agree; loan sums and N-PORT price consistent; equal to Form N-PORT where the fund files it"),
         ("N-PORT holdings", "SEC Form N-PORT (monthly fund holdings)", "Funds holding the company, units, value", "Structured record, no model", "Each value compared with the filing record, field by field"),
         ("Form D offerings", "SEC Form D data set (the company's own notices)", "Date of first sale, amount offered and sold, investors: one row per offering (its latest filing); the earlier filings of the same offering, which an amendment replaces, are listed with their own values in the 'Earlier versions' column", "Structured record, no model", "Each value compared with the filing record, field by field"),
         ("DOL 401(k)", "Department of Labor Form 5500 (or 5500-SF for a small plan): the company's 401(k) plan", "Plan participants (U.S. staff minimum)", "Structured record, no model", "Each number compared with the original DOL field"),
         ("All evidence", "Every filing that names the company", "Every mention found on a page: each table row, iXBRL tag, N-CEN field, sentence and name, and what happened to it",
          "Scan of every filing for the name; text read by the filing's structure (paragraph, cell, line of a converted PDF page)",
          f"Status column: verified, held back (with the reason), not a position, or not the company (a look-alike name). {n_hidden} mentions sit inside hidden XBRL data (not on any page) and are not listed"),]
about.append(("Indirect mentions", "Filings that name the company", "Sentences where it / its / they / the company points back to the company, in a paragraph that does not name it",
              "Rule picks pronouns within 2 paragraphs of a mention; the language model (GPT-4.1) decides who each one refers to, with the company profile; code checks the "
              "antecedent is printed before the word; a second model (Claude Opus 5.5) must agree",
              f"{n_ind_sent} pronouns decided; {len(ind) + ind_dup} refer to the company; {ind_dup} sit in a paragraph that names the company, which All evidence already has, "
              "so they are not repeated here. Model's reason and confidence shown; the sentence and link let anyone check it"))
for j, row in enumerate(about, 7):
    for i, v in enumerate(row[:4] + (f"=COUNTA('{row[0]}'!A:A)-1",) + row[4:], 1):
        c = s.cell(j, i, v)
        c.font = Font(name=FONT, size=9)
        c.alignment = Alignment(wrap_text=True, vertical="top")
r0 = 7 + len(about) + 1
s.cell(r0, 1, "How to read the comparison").font = Font(name=FONT, size=11, bold=True)
for k, (a, b) in enumerate([("Side by side", "Every value the pipeline produced (blue) sits next to the same value as written in the source (green)."),
                            ("Match", "Code reads the filing again and compares: Yes = every number (with its sign) times the printed scale equals the pipeline value, and the date is printed where shown. No = which part differs."),
                            ("Page", "The page number printed in the filing; '(counted)' where the filing prints none; web-style filings have no pages."),
                            ("Source link", "Opens the filing on SEC EDGAR scrolled to the number, highlighted (text-fragment link; Chrome, Edge, Safari)."),
                            ("Scale", "The words that set the scale (\"in thousands\", \"Value ($)\") as printed in the column header, the table's own title, or the heading of the schedule the row is in; words of other tables never count. For shares, value per share is also checked against the funds' Form N-PORT price that month (a thousands/dollars mix-up would be 1,000x off)."),
                            ("Holder", "The fund of the matching Form N-PORT row; else the one fund named in the heading of the schedule the row is printed in (a report can print the schedules of several funds: a row in another fund's schedule belongs to that fund, not to the filer); else the filer. One position printed in several filings is one row."),
                            ("Held back", "Rows that failed a check are not in Holdings; they are in All evidence, marked 'Held back' with the reason.")], r0 + 1):
    s.cell(k, 1, a).font = Font(name=FONT, size=9, bold=True)
    s.cell(k, 2, b).font = Font(name=FONT, size=9)
for col, wd in zip("ABCDEF", (22, 44, 40, 34, 8, 60)):
    s.column_dimensions[col].width = wd
first = ["About", "All evidence", "Indirect mentions"]
wb._sheets = [wb[n] for n in first] + [x for x in wb._sheets if x.title not in first]
wb.active = 0
wb.calculation = CalcProperties(fullCalcOnLoad=True)
dest.mkdir(parents=True, exist_ok=True)
out = dest / f"{name.split(',')[0].replace(' ', '_')}_findings.xlsx"
wb.save(out)
print(out, {"holdings": len(hold), "nport": len(npr), "formd": len(fdr), "dol": len(dol), "all evidence": len(allr), "hidden XBRL mentions": n_hidden,
            "holdings not matched": sum(1 for h in hold if h["match"].startswith("No"))})

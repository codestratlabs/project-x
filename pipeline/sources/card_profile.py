#!/usr/bin/env python3
"""The company profile every language-model step receives, built from the company card (input/formd/company_cards_<Name>_*.xlsx,
built from SEC Form D) plus the company list row (input/<co>_input.csv).

    python pipeline/sources/card_profile.py <co>      -> work/inputs/<co>/profile.csv

The output has the columns of input/<co>_input.csv, so the same file goes to company-finder (-c), to
evidence/layer_trim.py and to indirect/indirect_mentions.py (--profile). Its description says what comes from the card
(Form D: legal name, incorporation, industry, place of business, offerings, officers and directors) and keeps the company
list's business description, marked as not from the card when the list says so. Values are copied, not rewritten.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import paths as px  # noqa: E402


def sheet(wb, name):
    rows = [r for r in wb[name].iter_rows(values_only=True) if any(x not in (None, "") for x in r)]
    return [dict(zip(rows[0], r)) for r in rows[1:]]


def day(v):
    return v.date().isoformat() if isinstance(v, dt.datetime) else (str(v) if v else "")


def money(v):
    return f"${int(v):,}" if isinstance(v, (int, float)) else str(v or "")


def main() -> int:
    from openpyxl import load_workbook
    co = sys.argv[1]
    row = list(csv.DictReader(open(px.DATA / "input" / f"{co}_input.csv", encoding="utf-8")))[0]
    cik = row["cik"].zfill(10)
    cards = sorted(glob.glob(str(px.DATA / "input" / "formd" / "company_cards_*.xlsx")))
    card = None
    for p in cards:
        wb = load_workbook(p, read_only=True)
        v = sheet(wb, "Company_Card_View")
        if v and str(v[0].get("CIKs") or "").zfill(10) == cik:
            card = (p, wb, v[0])
            break
    if not card:
        raise SystemExit(f"no company card with CIK {cik} in input/formd/")
    p, wb, view = card
    le = sheet(wb, "Legal_Entities")[0]
    comp = (sheet(wb, "Companies") or [{}])[0]
    offs = sorted(sheet(wb, "FormD_Offerings"), key=lambda r: str(r.get("first_sale_date_start") or ""))
    # Two card layouts: the Form D card (fd_* columns) and the S3 Documents card of Dec 2026 (company_card_C0NN_<Name>.xlsx),
    # which keeps the same Form D facts in FormD_Offerings (filed_date, industry_group, year_of_incorporation),
    # X_FormD_People and Company_Card_View.formd_address_latest. Each value is read from whichever layout has it.
    filed = lambda o: o.get("fd_filing_date") or o.get("filed_date")                                 # noqa: E731
    dates = sorted(day(filed(o)) for o in offs if filed(o))
    n_filings = view.get("fd_n_form_d_filings") or (len(offs) if offs and "filed_date" in offs[0] else None)
    first_f, last_f = day(view.get("fd_first_filing_date")) or (dates[0] if dates else ""), day(view.get("fd_last_filing_date")) or (dates[-1] if dates else "")
    industry = (view.get("fd_industry_group_latest") or comp.get("fd_latest_industry_group")       # S3 card: in Companies
                or next((o["industry_group"] for o in reversed(offs) if o.get("industry_group")), ""))
    inc_year = (str(le.get("fd_years_of_inc_reported") or "").strip()
                or next((str(o["year_of_incorporation"]) for o in offs if re.fullmatch(r"\d{4}", str(o.get("year_of_incorporation") or ""))), ""))
    ppb = view.get("fd_principal_place_of_business_latest") or re.sub(r";\s*phone.*$", "", str(view.get("formd_address_latest") or "")).strip() or None
    people = sheet(wb, "Company_People")
    roles: dict = {}
    for r in people:
        if r.get("fd_observation") != "related_person":
            continue
        name = " ".join(w.capitalize() if w.isupper() else w for w in str(r["fd_person_name_raw"]).split())
        rr = roles.setdefault(name.lower(), [name, set()])
        if r.get("fd_executive_officer"):
            rr[1].add("executive officer")
        if r.get("fd_director"):
            rr[1].add("director")
    if not roles and "X_FormD_People" in wb.sheetnames:                                             # S3 Documents card
        for r in sheet(wb, "X_FormD_People"):
            name = " ".join(w.capitalize() if w.isupper() else w for w in str(r["person_name_as_filed"]).split())
            rel = str(r.get("relationships_on_form_d") or "").lower()
            roles.setdefault(name.lower(), [name, set()])[1].update(x for x in ("executive officer", "director") if x in rel)
    persons = [f"{n} ({', '.join(sorted(rs))})" for n, rs in roles.values()]
    o_txt = "; ".join(f"first sale {day(o['first_sale_date_start'])}: {o.get('security_type') or ''}, {money(o.get('amount_offered'))} offered, "
                      f"{money(o.get('amount_sold'))} sold, {o.get('investor_count')} investors ({o.get('filing_type')} filed {day(filed(o))})"
                      for o in offs)
    facts = (f"From the company card (SEC Form D, {n_filings} filings, {first_f} to "
             f"{last_f}): legal name {le['legal_name']}; {le.get('entity_form') or ''} incorporated in "
             f"{le.get('jurisdiction_state') or le.get('jurisdiction_country') or ''} ({inc_year}); "
             f"industry (Form D): {industry}; principal place of business: {ppb}; "
             f"Form D offerings: {o_txt}; officers and directors named on Form D: {'; '.join(persons)}.")
    biz = row.get("description", "").strip()
    src = (row.get("description_source") or "").lower()
    if biz:
        biz = ("Business description from the company list" + (" (general knowledge, not in the card)" if "not in card" in src or "general knowledge" in src else "")
               + f": {biz}")
    aliases = list(dict.fromkeys([*(row.get("aliases") or "").split("|"), le["legal_name"]]))
    out = {**row, "aliases": "|".join(a for a in aliases if a), "description": f"{facts} {biz}".strip(),
           "key_people": "; ".join(persons) or row.get("key_people", ""),
           "hq": f"{ppb} (Form D)" if ppb else row.get("hq", ""),
           "description_source": f"company card {Path(p).name} (Form D facts) + company list ({row.get('description_source', '')})"}
    dest = px.WORK / "inputs" / co
    dest.mkdir(parents=True, exist_ok=True)
    with open(dest / "profile.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, list(row.keys()))
        w.writeheader()
        w.writerow({k: out.get(k, "") for k in row.keys()})
    print(f"{dest / 'profile.csv'}: card {Path(p).name}; {len(offs)} offerings, {len(persons)} people")
    print(out["description"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

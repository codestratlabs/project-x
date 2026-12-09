#!/usr/bin/env python3
"""The company's Form 5500 and 5500-SF rows from the DOL bulk files, found by the plan sponsor's EIN (config company.ein:
one EIN or a list, e.g. a parent and a subsidiary that each sponsor a plan), never by name. The rows are written to the
pipeline's DOL row files with company = config employee_company; rows of other companies are kept as they are.

    python tools/dol_rows.py kalshi --bulk <dir with F_5500_<y>_Latest.zip, F_5500_SF_<y>_Latest.zip> [--raw DIR]

Bulk files: https://www.askebsa.dol.gov/FOIA%20Files/<year>/Latest/F_5500[_SF]_<year>_Latest.zip

Note (govsources): `python -m govsources run <company> --sources dol/form5500` downloads these same ZIPs into
<PX_WORK>/gov_bulk/dol/ and keeps the company's rows by EIN (govsources/README.md). This script still feeds
pipeline/sources/records.py; moving that input to govsources is a later step.
"""
import argparse
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import paths as px  # noqa: E402

csv.field_size_limit(10**9)
KEYS = {"F_5500": ("form5500_rows.csv", ["SPONS_DFE_EIN"]), "F_5500_SF": ("form5500sf_rows.csv", ["SF_SPONS_EIN"])}

ap = argparse.ArgumentParser()
ap.add_argument("company")
ap.add_argument("--bulk", required=True)
ap.add_argument("--raw", default=str(px.DUMPS / "employee_docs" / "raw"))
a = ap.parse_args()
cfg = json.load(open(px.config_path(a.company), encoding="utf-8"))
eins = cfg["company"].get("ein") or []
eins = {e.replace("-", "") for e in ([eins] if isinstance(eins, str) else eins)}
if not eins:
    raise SystemExit(f"no company.ein in {px.config_path(a.company)}")
co, bulk, raw = cfg["company"]["employee_company"], Path(a.bulk), Path(a.raw)
found = {k: [] for k in KEYS}
for z in sorted(bulk.glob("F_5500*_Latest.zip")):
    kind = "F_5500_SF" if z.name.startswith("F_5500_SF_") else "F_5500"
    year = z.name.split("_")[-2]
    with zipfile.ZipFile(z) as zf:
        member = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with zf.open(member) as fh:
            for r in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline="")):
                if any((r.get(c) or "").strip() in eins for c in KEYS[kind][1]):
                    found[kind].append({"company": co, "source_file": f"{year}/Latest/{z.name}", "csv_member": member, **r})
    print(z.name, {k: len(v) for k, v in found.items()}, flush=True)
for kind, (fname, _) in KEYS.items():
    p = raw / fname
    with open(p, encoding="utf-8", newline="") as fh:
        rd = csv.DictReader(fh)
        head, old = list(rd.fieldnames), list(rd)
    keep = [r for r in old if r["company"] != co]
    extra = sorted({c for r in found[kind] for c in r if c not in head})
    if extra:
        print(f"{fname}: columns not in the existing file, left out: {extra[:10]}")
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, head, extrasaction="ignore")
        w.writeheader()
        w.writerows(keep + found[kind])
    tmp.replace(p)
    print(f"{fname}: other companies {len(keep)}, {co} {len(found[kind])}")
    for r in found[kind]:
        print("  ", r.get("FORM_PLAN_YEAR_BEGIN_DATE") or r.get("SF_PLAN_YEAR_BEGIN_DATE"), r.get("SPONS_DFE_PN") or r.get("SF_PLAN_NUM"),
              r.get("SPONSOR_DFE_NAME") or r.get("SF_SPONSOR_NAME"), r.get("SPONS_DFE_EIN") or r.get("SF_SPONS_EIN"), r["ACK_ID"])

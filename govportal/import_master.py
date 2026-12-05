"""sites.json from the master list of government websites (Gov_Websites_Master.xlsx, sheet 'All websites').

    python -m govportal import-master ~/Downloads/Gov_Websites_Master.xlsx

Only what describes the website is kept (owner, level, data category, API, access plan ...); results of earlier
company research are not.
"""
from __future__ import annotations

import json
from pathlib import Path

COLS = {"Website (host)": "host", "Government site": "government", "Owner": "owner", "Level": "level",
        "Jurisdiction": "jurisdiction", "Data category": "category", "What data it gives": "gives", "Formats": "formats",
        "API": "api", "API access (cost / key)": "api_access", "API endpoint / docs": "api_endpoint",
        "Bulk download": "bulk", "Bulk detail": "bulk_detail", "Single-company lookup": "single_lookup",
        "Lookup keys": "lookup_keys", "Lookup by CIK": "by_cik", "Access plan": "access_plan", "Barrier seen": "barrier",
        "Note": "note"}


def main(master: str) -> int:
    import openpyxl
    from .runner import SITES_FILE
    ws = openpyxl.load_workbook(Path(master).expanduser(), read_only=True)["All websites"]
    rows = list(ws.iter_rows(values_only=True))
    head = list(rows[0])
    missing = [c for c in COLS if c not in head]
    if missing:
        raise SystemExit(f"master sheet lacks columns: {missing}")
    from .location import site_country
    out = []
    for r in rows[1:]:
        d = dict(zip(head, r))
        if not d.get("Website (host)"):
            continue
        s = {v: ("" if d.get(k) is None else d.get(k)) for k, v in COLS.items()}
        s["country"], s["state"] = site_country(s["level"], s["jurisdiction"], s["host"])
        out.append(s)
    out.sort(key=lambda x: x["host"])
    SITES_FILE.write_text(json.dumps(out, indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(out)} websites -> {SITES_FILE}")
    return 0

"""Human review decisions on a company's records: keep or drop, overriding the look-alike rules and the language model.

File: <PX_DATA>/input/govportal/decisions/<company>.json -- an input, kept local like the company configs (never
committed):

    {"keep": [{"id": "CMS-2020-0098-0286", "note": "CEO co-signed the coalition letter"}],
     "drop": [{"id": "OSHA-2021-0006-0106", "note": "bulk injury data set"}]}

A decision matches a record by its id (or its link). A kept record is never sent to the model and is restored if a
rule had set it aside; a dropped record is set aside with the note. No file: nothing changes.
"""
from __future__ import annotations

import json

from .core import px

FOLDER = px.DATA / "input" / "govportal" / "decisions"


def load(co: str) -> dict:
    """{id or link: ("keep" | "drop", note)}"""
    f = FOLDER / f"{co}.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for verdict in ("keep", "drop"):
        for e in d.get(verdict) or []:
            k = str(e.get("id") or e.get("link") or "").strip()
            if k:
                out[k] = (verdict, str(e.get("note") or ""))
    return out


def apply(results: dict, co: str, progress=print) -> dict:
    """Marks records in place (before the model check). Returns counts for summary.json."""
    dec = load(co)
    if not dec:
        return {}
    seen, n = set(), {"keep": 0, "drop": 0}
    for conn, spec, why, o in results.values():
        if id(o) in seen:
            continue
        seen.add(id(o))
        for r in o.records:
            hit = dec.get(str(r.get("id") or "").strip()) or dec.get(str(r.get("link") or "").strip())
            if not hit:
                continue
            verdict, note = hit
            r["decision"] = f"{verdict}: {note}" if note else verdict
            n[verdict] += 1
            if verdict == "keep" and r["match"] == "look-alike":
                r["match"], r["set_aside"] = r.get("match0") or "name match", ""
            elif verdict == "drop":
                r.setdefault("match0", r["match"])
                r["match"], r["set_aside"] = "look-alike", f"reviewed: drop{(' - ' + note) if note else ''}"
        if o.records:
            o.status = "data" if any(x["match"] != "look-alike" for x in o.records) else "no data"
    progress(f"review decisions ({FOLDER / (co + '.json')}): {n['keep']} kept, {n['drop']} dropped")
    return n

"""Opendatasoft portals (specs/ods.json): full-text search of the configured data sets, Explore API v2.1:
  https://<domain>/api/explore/v2.1/catalog/datasets/<dataset>/records?where=search(*,"<term>")&limit=100
Rows are checked against the company's name_regex.
"""
from __future__ import annotations

import json

from . import Outcome, finish, record
from ..core import HERE, judge, q

SPECS = json.loads((HERE / "specs" / "ods.json").read_text(encoding="utf-8"))


def run(site: dict, ctx) -> Outcome:
    spec = SPECS.get(site["host"])
    if not spec:
        return Outcome("manual", note="no Opendatasoft spec for this host")
    http, co = ctx.http, ctx.company
    out = Outcome("")
    for ds in spec["datasets"]:
        for term in co.terms:
            where = f'search(*,"{term}")'
            url = f"https://{spec['domain']}/api/explore/v2.1/catalog/datasets/{ds}/records?where={q(where)}&limit=100"
            r = http.request("GET", url, label=f"ods {ds}")
            out.requests += 1
            out.statuses.append(r.status)
            out.first_url = out.first_url or url
            rows = ((r.json() or {}).get("results") or []) if r.ok else []
            out.returned += len(rows)
            for row in rows:
                how, txt = judge(row, co)
                if how:
                    out.records.append(record(title=txt, rid=row.get(spec.get("id_field", "id"), ""),
                                              date=row.get(spec.get("date_field", ""), ""), match=how, matched=txt,
                                              source=ds, url=url, raw=row,
                                              link=f"https://{spec['domain']}/explore/dataset/{ds}/"))
    return finish(out)

"""CKAN open-data portal (data.ca.gov, open.canada.ca, data.gov.il, data.iadb.org ...).

1. package_search?q="<term>": data sets whose description, tags or resources name the company.
2. Data sets about payments, contracts, businesses ... with a datastore table (datastore_active), at most
   ckan.max_resources_per_portal: datastore_search?resource_id=<id>&q=<term>, every row checked against name_regex.
The API root is https://<host>/api/3/action unless specs/ckan.json gives another (open.canada.ca: /data/api/action).
"""
from __future__ import annotations

import json
import time

from . import Outcome, finish, record
from ..core import CACHE, HERE, judge, q, read_cache_json, write_cache_json

SPECS = json.loads((HERE / "specs" / "ckan.json").read_text(encoding="utf-8"))
SUBJECTS = ["vendor", "payments", "contract", "procurement", "business", "corporation", "grant", "license", "lobbying"]


def api_root(host: str) -> str:
    return SPECS.get(host, {}).get("api", f"https://{host}/api/3/action")


def tables(http, host: str, settings: dict) -> list:
    f = CACHE / "ckan_tables" / f"{host}.json"
    cached = read_cache_json(f, settings["socrata"]["catalog_ttl_days"] * 86400, http.use_cache)
    if cached is not None:
        return cached
    out, seen, complete = [], set(), True
    for word in SUBJECTS:                        # one search per word: some portals do not take OR in q
        r = http.request("GET", f"{api_root(host)}/package_search?q={q(word)}&rows=100", label="ckan catalog",
                         cache_ok=False)
        d = r.json() if r.ok else None
        if d is None:                       # a failed search: not cached as the table list
            complete = False
            continue
        res = (d.get("result") or {}).get("results") or [] if isinstance(d, dict) else []
        for p in res:
            for rs in p.get("resources") or []:
                if rs.get("datastore_active") and rs["id"] not in seen:
                    seen.add(rs["id"])
                    out.append({"id": rs["id"], "name": f"{p.get('title') or p.get('name')}: {rs.get('name') or ''}"})
    if out and complete:
        write_cache_json(f, out)
    return out


def run(site: dict, ctx) -> Outcome:
    host, http, co, st = site["host"], ctx.http, ctx.company, ctx.settings
    out, root = Outcome(""), api_root(host)
    for term in co.terms:                                    # 1. data sets that name the company
        url = f"{root}/package_search?q={q(chr(34) + term + chr(34))}&rows=50"
        r = http.request("GET", url, label="ckan package_search")
        out.requests += 1
        out.statuses.append(r.status)
        out.first_url = out.first_url or url
        for p in (((r.json() or {}).get("result") or {}).get("results") or []) if r.ok else []:
            out.returned += 1
            how, txt = judge(p, co)
            if how:
                out.records.append(record(title=p.get("title"), rid=p.get("name"), date=p.get("metadata_modified"),
                                          match=how, matched=txt, source="data set description", url=url,
                                          link=f"https://{host}/dataset/{p.get('name')}",
                                          raw={k: p.get(k) for k in ("title", "name", "notes", "organization", "tags")}))
    picked = tables(http, host, st)[: st["ckan"]["max_resources_per_portal"]]
    for t in picked:                                         # 2. rows of relevant tables
        for term in co.terms:
            url = f"{root}/datastore_search?resource_id={t['id']}&q={q(term)}&limit=100"
            r = http.request("GET", url, label="ckan datastore_search")
            out.requests += 1
            out.statuses.append(r.status)
            rows = (((r.json() or {}).get("result") or {}).get("records") or []) if r.ok else []
            out.returned += len(rows)
            for row in rows:
                how, txt = judge(row, co)
                if how:
                    out.records.append(record(title=txt, rid=row.get("_id"), match=how, matched=txt, source=t["name"],
                                              url=url, raw=row))
    out.note = f"{len(picked)} datastore tables searched"
    return finish(out)

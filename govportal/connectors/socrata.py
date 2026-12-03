"""Socrata open-data portal: which of its data sets hold the company, and the rows.

1. The portal's data-set list (its own catalog API, /api/catalog/v1), cached for catalog_ttl_days and shared by every
   company. A data set is searched when it has a column that holds organisation names (vendor, payee, business, licensee
   ...); data sets are ranked by those columns and by subject words (payments, contracts, licences ...).
2. For the top max_datasets_per_portal data sets: /resource/<id>.json?$q=<term> (SoQL full-text search), then every
   returned row is checked against the company's name_regex (Socrata's $q is fuzzy: a row is kept only on a match).
"""
from __future__ import annotations

import json
import re
import time

from . import Outcome, finish, record
from ..core import CACHE, judge, key, q, read_cache_json, write_cache_json

NAME_COL = re.compile(r"vendor|payee|supplier|contractor|compan|business|corporat|entity|firm|organi[sz]ation|employer|"
                      r"recipient|grantee|awardee|licensee|applicant|owner|registrant|lobby|client|bidder|merchant|"
                      r"\bdba\b|doing_business|legal_?name|name_of|seller|manufacturer|sponsor|payer|dealer|provider|"
                      r"respondent|defendant|plaintiff|party|filer", re.I)
SUBJECT = re.compile(r"payment|vendor|contract|procure|purchas|spend|expend|checkbook|grant|award|licen[cs]|business|"
                     r"corporat|entit|registr|lobby|campaign|contribut|tax|incentive|subsid|bid|solicit|permit|"
                     r"inspection|violation|enforcement|complaint|lawsuit|settlement|warn|layoff", re.I)


def catalog(http, domain: str, settings: dict) -> list:
    f = CACHE / "socrata_catalog" / f"{domain}.json"
    cached = read_cache_json(f, settings["socrata"]["catalog_ttl_days"] * 86400, http.use_cache)
    if cached is not None:
        return cached
    out, pages, complete = [], settings["socrata"]["catalog_pages"], True
    for p in range(pages):              # without domains= the catalog lists every Socrata portal's data sets
        r = http.request("GET", f"https://{domain}/api/catalog/v1?domains={domain}&search_context={domain}"
                                f"&only=datasets&limit=100&offset={p * 100}", label="socrata catalog", cache_ok=False)
        d = r.json() if r.ok else None
        if d is None:                       # a failed page: use what was read, but do not cache it as the catalog
            complete = False
            break
        res = d.get("results") or []
        for x in res:
            rs, cl = x.get("resource", {}), x.get("classification", {})
            out.append({"id": rs.get("id"), "name": rs.get("name", ""), "desc": (rs.get("description") or "")[:300],
                        "cols": rs.get("columns_field_name") or [], "colnames": rs.get("columns_name") or [],
                        "cat": cl.get("domain_category") or "", "views": (rs.get("page_views") or {}).get("page_views_total", 0)})
        if len(res) < 100:
            break
    if out and complete:
        write_cache_json(f, out)
    return out


def rank(datasets: list) -> list:
    scored = []
    for d in datasets:
        cols = " ".join(map(str, d["cols"] + d["colnames"]))
        ncol = len(NAME_COL.findall(cols))
        if not ncol:
            continue
        subj = len(SUBJECT.findall(f"{d['name']} {d['cat']} {d['desc']}"))
        scored.append((ncol * 3 + subj * 2, d.get("views") or 0, d))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [d for *_, d in scored]


def run(site: dict, ctx) -> Outcome:
    domain, http, co, st = site["host"], ctx.http, ctx.company, ctx.settings
    out = Outcome("")
    cat = catalog(http, domain, st)
    if not cat:
        out.status, out.note = "unreachable", "no data-set list from the portal's catalog API"
        return out
    picked = rank(cat)[: st["socrata"]["max_datasets_per_portal"]]
    out.note = f"{len(cat)} data sets on the portal; {len(picked)} with an organisation-name column searched"
    hd = {"X-App-Token": key("SOCRATA_APP_TOKEN")} if key("SOCRATA_APP_TOKEN") else {}
    for d in picked:
        for term in co.terms:
            url = f"https://{domain}/resource/{d['id']}.json?$q={q(term)}&$limit={st['socrata']['row_limit']}"
            r = http.request("GET", url, headers=hd, label=f"socrata {d['id']}", timeout=st["socrata"]["query_timeout"])
            out.requests += 1
            out.statuses.append(r.status)
            out.first_url = out.first_url or url
            rows = r.json() if r.ok else None
            if not isinstance(rows, list):
                continue
            out.returned += len(rows)
            for row in rows:
                m, txt = judge(row, co)
                if m:
                    title = next((str(v) for v in row.values() if isinstance(v, str) and co.matches(v)), "")
                    out.records.append(record(title=title, rid=row.get(":id", ""), match=m, matched=txt,
                                              source=f"{d['name']} ({d['id']})", url=url,
                                              link=f"https://{domain}/d/{d['id']}", raw=row))
    return finish(out)

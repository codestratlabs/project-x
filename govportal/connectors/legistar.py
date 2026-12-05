"""Council legislation on Legistar: matters (ordinances, resolutions, contracts) whose title or name holds the company.

The client name is the portal's subdomain (cabq.legistar.com -> cabq). Web API:
  https://webapi.legistar.com/v1/<client>/matters?$filter=substringof('<term>',MatterTitle) or substringof('<term>',MatterName)
A client whose Web API is not set up answers 500 'LegistarConnectionString ... not set up': status "no API".
"""
from __future__ import annotations

from . import Outcome, finish, record
from ..core import judge, q


def run(site: dict, ctx) -> Outcome:
    client = site["host"].split(".")[0]
    http, co = ctx.http, ctx.company
    out = Outcome("")
    for term in co.terms:
        t = term.replace("'", "''")
        flt = f"substringof('{t}',MatterTitle) or substringof('{t}',MatterName)"
        url = f"https://webapi.legistar.com/v1/{client}/matters?$filter={q(flt)}&$top=200"
        r = http.request("GET", url, label=f"legistar {client}")
        out.requests += 1
        out.statuses.append(r.status)
        out.first_url = out.first_url or url
        if r.status == 500 and "not set up" in r.text:
            out.status, out.note = "no API", "Legistar Web API is not set up for this client"
            return out
        rows = r.json() if r.ok else None
        if not isinstance(rows, list):
            continue
        out.returned += len(rows)
        for m in rows:
            how, txt = judge(m, co)
            if how:
                out.records.append(record(
                    title=m.get("MatterTitle") or m.get("MatterName"), rid=m.get("MatterFile") or m.get("MatterId"),
                    date=m.get("MatterIntroDate") or m.get("MatterAgendaDate"), match=how, matched=txt,
                    source=f"{client} matters", url=url, raw=m,
                    link=f"https://{client}.legistar.com/LegislationDetail.aspx?ID={m.get('MatterId')}&GUID={m.get('MatterGuid')}"))
    return finish(out)

"""Connector types. Each website in sites.json is served by one type (assigned in runner.assign):

  socrata   open-data portals on Socrata: data sets with an organisation-name column, SoQL full-text search ($q)
  legistar  council legislation (Legistar Web API): matters whose title or name holds the company
  ckan      open-data portals on CKAN: data sets that mention the company, and datastore search in relevant tables
  ods       Opendatasoft portals (BODACC, BOAMP): full-text search of the configured data sets
  rest      one hand-written spec per API (specs/rest.json): URL or POST body template, where the records are
  html      search pages (specs/html.json): the result page against a control query, robots.txt respected

Every connector returns an Outcome for one website (or one group of websites sharing an API).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Outcome:
    status: str                                   # data | no data | blocked | unreachable | needs key | needs identifier
    records: list = field(default_factory=list)   #   | robots.txt | no API | error | manual | skip
    note: str = ""
    statuses: list = field(default_factory=list)  # HTTP statuses of the requests made
    requests: int = 0
    first_url: str = ""
    returned: int = 0                             # records the portal returned (before the name check)


def record(title="", rid="", date="", link="", match="", matched="", source="", url="", raw=None) -> dict:
    return {"title": str(title or "")[:300], "id": str(rid or "")[:120], "date": str(date or "")[:40], "link": link or "",
            "match": match, "matched": str(matched or "")[:400], "source": source or "", "url": url or "", "raw": raw,
            "set_aside": ""}


def finish(out: Outcome) -> Outcome:
    import json
    from ..core import outcome_of_status
    seen, uniq = set(), []                       # the same record found twice (by name and by UEI) kept once
    for r in out.records:
        k = json.dumps(r["raw"], sort_keys=True, default=str) if r["raw"] else r["title"] + r["url"]
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    out.records = uniq
    if out.records:
        out.status = "data"
    elif out.status in ("", "no data"):
        out.status = outcome_of_status(out.statuses)
    return out

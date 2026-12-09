"""rest_search: a JSON API asked once per company name (or per key person). Each answer is saved as returned in
raw/<source>/<dataset>/; each hit is kept when a match rule fits (identifier first, else the company's name pattern, or
for people the searched name); with "detail", the record of every kept hit is fetched and saved too."""
from __future__ import annotations

import json
import re
import time
import urllib.parse

from .. import core
from ..core import registry                             # core puts the repo root on sys.path first


class Saved:
    """An answer saved by an earlier run, reused instead of asking again (registry refresh days:N)."""
    def __init__(self, p):
        self.content, self.status_code = p.read_bytes(), 200

    def json(self):
        return json.loads(self.content)


def safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")[:60]


def as_text(v) -> str:
    return "; ".join(map(str, v)) if isinstance(v, list) else str(v or "")


def run(source: dict, dataset: dict, ident: dict, ctx: dict) -> list[dict]:
    sid, did, man, http = source["id"], dataset["id"], ctx["manifest"], ctx["http"]
    headers = {}
    if dataset.get("needs_key_env"):
        key = core.env_value(dataset["needs_key_env"])
        if not key:
            man.add(source=sid, dataset=did, what="(not run)", status="needs key",
                    note=f"set {dataset['needs_key_env']} in the environment or company-finder/.env")
            return []
        headers[dataset.get("auth_header", "X-API-KEY")] = key
    terms = ident["key_people"] if dataset.get("terms_from") == "key_people" else ident["names"]
    if not terms:
        man.add(source=sid, dataset=did, what="(not run)", status="no terms", note="nothing to search (names or key_people empty)")
        return []
    rx = re.compile(ident["name_regex"], re.I)
    rules = dataset.get("match", [])
    raw = ctx["out"] / "raw" / sid / did
    raw.mkdir(parents=True, exist_ok=True)
    kept, seen = [], set()
    for spec in dataset["search"]:
        for term in terms:
            url = spec["url"].replace("{name}", urllib.parse.quote(term))
            if "filter" in spec:
                flt = json.loads(json.dumps(spec["filter"]).replace("{name}", term))
                url = url.replace("{filter}", urllib.parse.quote(json.dumps(flt)))
            p = raw / f"{safe(spec['label'])}__{safe(term)}.json"
            days = registry.refresh_days(dataset)        # unique key = the request (search + term): asked again only when older
            if p.exists() and p.stat().st_size and not ctx.get("refresh") and (dataset.get("refresh") == "never" or
                                                                                (days is not None and (time.time() - p.stat().st_mtime) / 86400 < days)):
                r, how_got = Saved(p), "reused"
            else:
                r, how_got = http.get(url, headers), ""
                if r.status_code == 200:
                    p.write_bytes(r.content)
            try:
                items = core.get_path(r.json(), spec["items"]) if r.status_code == 200 else []
            except ValueError:
                items = []
            items = items if isinstance(items, list) else []
            man.add(source=sid, dataset=did, what=f"{spec['label']}: {term!r}", url=url.split("?")[0], status=how_got or f"HTTP {r.status_code}",
                    path=p if p.exists() else None, rows_scanned=len(items), note=f"{len(items)} hit(s)" + (f" (saved answer, refresh {dataset.get('refresh')})" if how_got else ""))
            for it in items:
                rid = str(core.get_path(it, spec["id"]))
                names = [as_text(core.get_path(it, n)) for n in spec.get("name", [])]
                how, val = "", ""
                for m in rules:                           # identifier first
                    if m["by"] in ("ein", "uei", "crd") and core.ident_value(m["by"], rid) in ident[m["by"]]:
                        how, val = f"id match: {m['by']}", rid
                        break
                if not how and any(m["by"] == "name" for m in rules):
                    hit = next((n for n in names if n and rx.search(n)), "")
                    if hit and dataset.get("terms_from") != "key_people":
                        how, val = "name match (review)", hit
                    elif dataset.get("terms_from") == "key_people" and all(w.lower() in " ".join(names).lower() for w in term.split()):
                        how, val = "name match (review)", " ".join(names)
                if not how or (spec["label"], rid) in seen:
                    continue
                seen.add((spec["label"], rid))
                row = {"_matched_by": how, "_matched_value": val, "_record_id": rid, "_search": spec["label"], "_term": term,
                       "_link": dataset.get("link", "").replace("{id}", rid), "_name": " | ".join(n for n in names if n)}
                if dataset.get("detail"):
                    du = dataset["detail"]["url"].replace("{id}", urllib.parse.quote(rid))
                    dp = raw / f"detail__{safe(rid)}.json"
                    if dp.exists() and dp.stat().st_size and not ctx.get("refresh") and days is not None and (time.time() - dp.stat().st_mtime) / 86400 < days:
                        man.add(source=sid, dataset=did, what=f"detail {rid}", url=du, status="reused", path=dp, note=f"saved answer, refresh {dataset.get('refresh')}")
                    else:
                        d = http.get(du, headers)
                        if d.status_code == 200:
                            dp.write_bytes(d.content)
                        man.add(source=sid, dataset=did, what=f"detail {rid}", url=du, status=f"HTTP {d.status_code}", path=dp if dp.exists() else None)
                    row["_detail_file"] = str(dp)
                row["_record_json"] = json.dumps(it, ensure_ascii=False)[:30000]
                kept.append(row)
    return kept

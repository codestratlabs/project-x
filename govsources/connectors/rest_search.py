"""rest_search: a JSON API asked once per search term (by default every company name; "terms_from" can name the UEI, the
names, the key people). A search is a GET URL or, with "method": "POST", a JSON "body" template; with "paging" the next
pages are asked until the answer says there are no more (or "max_pages" is reached, which is written to the manifest).
Settings shared by every search of a dataset sit in "search_common"; what differs per search (e.g. the award types of
one group) in its "vars". Each answer is saved as returned in raw/<source>/<dataset>/; each hit is kept when a match rule
fits (identifier first: the hit's id or the rule's "field"; else the company's name pattern, or for people the searched
name); with "detail", a record is fetched and saved for every kept hit (once per detail id).
A "term" rule is for searches whose hits are about the company without being its own records (a keyword search of award
texts): a hit is kept under the rule's "label" when one of the rule's "fields" names the company; with "skip_own" the
company's own records (identifier or name fits) are left out, because another dataset reads those."""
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


def fill(tpl, values: dict):
    """A registry template (filter, POST body) with its {placeholders} filled. A string that is exactly one placeholder
    takes the value as it is (a page number, a list of codes); inside a longer string the value is put in as text."""
    if isinstance(tpl, dict):
        return {k: fill(v, values) for k, v in tpl.items()}
    if isinstance(tpl, list):
        return [fill(v, values) for v in tpl]
    if isinstance(tpl, str):
        for k, v in values.items():
            if tpl == "{" + k + "}":
                return v
            tpl = tpl.replace("{" + k + "}", str(v))
    return tpl


def terms_of(dataset: dict, ident: dict) -> list[str]:
    """What is searched: every company name, or the identity fields named in "terms_from" (one or a list, in that order)."""
    out = []
    for k in core.as_list(dataset.get("terms_from") or "names"):
        out += sorted(ident[k]) if isinstance(ident[k], set) else list(ident[k])
    return list(dict.fromkeys(out))


def is_fresh(p, dataset: dict, ctx: dict) -> bool:
    """A saved answer is reused while it is younger than the dataset's refresh (unique key = the request)."""
    if not (p.exists() and p.stat().st_size) or ctx.get("refresh"):
        return False
    days = registry.refresh_days(dataset)
    return dataset.get("refresh") == "never" or (days is not None and (time.time() - p.stat().st_mtime) / 86400 < days)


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
    people = dataset.get("terms_from") == "key_people"
    terms = terms_of(dataset, ident)
    if not terms:
        man.add(source=sid, dataset=did, what="(not run)", status="no terms", note="nothing to search (names or key_people empty)")
        return []
    rx = re.compile(ident["name_regex"], re.I)
    rules = dataset.get("match", [])
    needed = core.needed_ids(rules)
    if needed and not any(ident[b] for b in needed):
        man.add(source=sid, dataset=did, what="(identifier)", status="name only",
                note=f"no {' or '.join(sorted(needed))} in the company config: only name matches (to review)")
    raw = ctx["out"] / "raw" / sid / did
    raw.mkdir(parents=True, exist_ok=True)
    kept, seen, detailed = [], set(), set()
    for spec in dataset["search"]:
        spec = {**dataset.get("search_common", {}), **spec}
        paging, post = spec.get("paging") or {}, spec.get("method", "GET").upper() == "POST"
        for term in terms:
            page = 1
            while True:
                values = {**spec.get("vars", {}), "name": term, "term": term, "page": page}
                url = spec["url"].replace("{name}", urllib.parse.quote(term)).replace("{page}", str(page))
                if "filter" in spec:
                    url = url.replace("{filter}", urllib.parse.quote(json.dumps(fill(spec["filter"], values))))
                what = f"{spec['label']}: {term!r}" + (f" page {page}" if page > 1 else "")
                p = raw / f"{safe(spec['label'])}__{safe(term)}{f'__p{page}' if page > 1 else ''}.json"
                if is_fresh(p, dataset, ctx):
                    r, how_got = Saved(p), "reused"
                else:
                    r, how_got = (http.post(url, fill(spec["body"], values), headers) if post else http.get(url, headers)), ""
                    if r.status_code == 200:
                        p.write_bytes(r.content)
                try:
                    answer = r.json() if r.status_code == 200 else {}
                except ValueError:
                    answer = {}
                items = core.get_path(answer, spec["items"])
                items = items if isinstance(items, list) else []
                man.add(source=sid, dataset=did, what=what, url=url.split("?")[0], status=how_got or f"HTTP {r.status_code}",
                        path=p if p.exists() else None, rows_scanned=len(items), note=f"{len(items)} hit(s)" + (f" (saved answer, refresh {dataset.get('refresh')})" if how_got else ""))
                for it in items:
                    row = keep(it, spec, term, dataset, ident, rules, rx, people, seen)
                    if not row:
                        continue
                    if dataset.get("detail"):
                        fetch_detail(row, it, source, dataset, ctx, raw, headers, detailed)
                    row["_record_json"] = json.dumps(it, ensure_ascii=False)[:30000]
                    kept.append(row)
                if not (paging and core.get_path(answer, paging["next"])):
                    break
                if page >= int(paging.get("max_pages", 20)):
                    man.add(source=sid, dataset=did, what=what, url=url.split("?")[0], status="capped",
                            note=f"stopped after {page} page(s) (paging.max_pages): the server has more hits for this term, not read")
                    break
                page += 1
    return kept


def keep(it: dict, spec: dict, term: str, dataset: dict, ident: dict, rules: list[dict], rx, people: bool, seen: set) -> dict | None:
    """The output row of one hit when a match rule fits and it was not kept already, else None."""
    rid = str(core.get_path(it, spec["id"]))
    link_id = str(core.get_path(it, spec["link_id"])) if spec.get("link_id") else rid
    names = [as_text(core.get_path(it, n)) for n in spec.get("name", [])]
    how, val = "", ""
    for m in rules:                                       # identifier first: the hit's id, or the field the rule names
        if m["by"] in ("ein", "uei", "crd"):
            v = core.ident_value(m["by"], core.get_path(it, m["field"]) if m.get("field") else rid)
            if v and v in ident[m["by"]]:
                how, val = f"id match: {m['by']}", v if m.get("field") else rid
                break
    if not how and any(m["by"] == "name" for m in rules):
        hit = next((n for n in names if n and rx.search(n)), "")
        if hit and not people:
            how, val = "name match (review)", hit
        elif people and all(w.lower() in " ".join(names).lower() for w in term.split()):
            how, val = "name match (review)", " ".join(names)
    tr = next((m for m in rules if m["by"] == "term"), None)
    if tr and how and tr.get("skip_own"):
        return None                                       # the company's own record: read by the dataset that matches those
    if tr and not how:                                    # found by the search term: kept when a listed field names the company
        hit = next((x for x in (as_text(core.get_path(it, f)) for f in tr.get("fields", [])) if x and rx.search(x)), "")
        if hit or not tr.get("fields"):
            how, val = tr.get("label", "term match (review)"), hit[:300] or term
    if not how or (spec["label"], rid, link_id) in seen:
        return None
    seen.add((spec["label"], rid, link_id))
    row = {"_matched_by": how, "_matched_value": val, "_record_id": rid, "_search": spec["label"], "_term": term,
           "_link": dataset.get("link", "").replace("{id}", urllib.parse.quote(link_id, safe=":")), "_name": " | ".join(n for n in names if n)}
    for c in spec.get("columns", []):                     # chosen fields of the hit as columns, values as returned
        v = core.get_path(it, c)
        row[c] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    return row


def fetch_detail(row: dict, it: dict, source: dict, dataset: dict, ctx: dict, raw, headers: dict, detailed: set):
    """The detail record of a kept hit (detail.id = the field that holds its id; default: the hit's id), asked once per id."""
    sid, did, man, det = source["id"], dataset["id"], ctx["manifest"], dataset["detail"]
    rid = str(core.get_path(it, det["id"])) if det.get("id") else row["_record_id"]
    if not rid:
        return
    du = det["url"].replace("{id}", urllib.parse.quote(rid))
    dp = raw / f"detail__{safe(rid)}.json"
    row["_detail_file"] = str(dp)
    if rid in detailed:
        return
    detailed.add(rid)
    if is_fresh(dp, dataset, ctx):
        man.add(source=sid, dataset=did, what=f"detail {rid}", url=du, status="reused", path=dp, note=f"saved answer, refresh {dataset.get('refresh')}")
    else:
        d = ctx["http"].get(du, headers)
        if d.status_code == 200:
            dp.write_bytes(d.content)
        man.add(source=sid, dataset=did, what=f"detail {rid}", url=du, status=f"HTTP {d.status_code}", path=dp if dp.exists() else None)

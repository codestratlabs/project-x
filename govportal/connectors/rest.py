"""APIs described one by one in specs/rest.json. A spec lists the websites it serves ("hosts") and one or more requests:

  method        GET (default) or POST
  url           template; {term} {cik} {cik10} {ein} {uei} {lei} {key} are filled (URL-quoted). A request whose
                identifier is not known for the company is skipped ("needs identifier")
  body          POST JSON template, the same placeholders (not quoted)
  format        json (default) | jsonp | atom | xml | csv_scan (every CSV line that matches the company)
  items         dot path to the list of records ("" = the answer itself; a dict of records is turned into a list)
  title id date dot paths in a record ("a|b": the first one present); link: template with {dot.path} of the record
  match         fields (default): a record is kept when one of its texts matches name_regex or an identifier;
                api: the API searched full text the record does not carry, every returned record is a hit
  empty_status  statuses that mean "no match" (openFDA answers 404 for none)
  field_search  true when the API searched an organisation field for the name (PubMed's author affiliation [ad]):
                its hits are "field match" (a fact, like an identifier), not sent to the language model
  chain         {"ids": path, "url": template with {ids}, "items": path, "skip_keys": [...]}: a second request
                (PubMed esearch -> esummary, EPA ECHO query -> facilities)
  provides      {"uei": "path"}: identity stage, values of matched records added to the company's identifiers (only
                from a record under the company's full name, never one that shares just its short name)
  registered_name  true when the title is an organisation's registered name, country: where it is registered: an
                organisation that shares only the short name is set aside (core.other_org)
  letter        "A".."Z" | "Others": the request runs only for a search term with that first letter (registers split
                into one table per initial, e.g. Singapore ACRA)
Spec level: auth {"type": query|header|basic|sec|url, "name", "env", "demo"}, headers, stage ("identity" runs first).
"""
from __future__ import annotations

import csv
import io
import itertools
import json
import re
import xml.etree.ElementTree as ET

from . import Outcome, finish, record
from ..core import HERE, dig, judge, key, own_full_name, q, set_aside_record

SPECS = json.loads((HERE / "specs" / "rest.json").read_text(encoding="utf-8"))
PH = re.compile(r"\{(term|TERM|cik|cik10|ein|uei|lei|key|ids)\}")


def xml_to_obj(el):
    tag = el.tag.split("}")[-1]
    kids = list(el)
    if not kids:
        v = (el.text or "").strip()
        attrs = {"@" + k.split("}")[-1]: a for k, a in el.attrib.items()}
        return tag, ({**attrs, "#text": v} if attrs else v)
    d = {"@" + k.split("}")[-1]: a for k, a in el.attrib.items()}
    for k in kids:
        t, v = xml_to_obj(k)
        if t in d:
            d[t] = d[t] if isinstance(d[t], list) else [d[t]]
            d[t].append(v)
        else:
            d[t] = v
    return tag, d


def parse(resp, fmt: str):
    if fmt in ("json", "jsonp"):
        return resp.json()
    if fmt in ("atom", "xml"):
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError:
            return None
        tag, obj = xml_to_obj(root)
        if fmt == "atom":
            entries = obj.get("entry", []) if isinstance(obj, dict) else []
            return {"entry": entries if isinstance(entries, list) else [entries]}
        return {tag: obj}
    return resp.text


def initial(term: str) -> str:
    """The register volume a name is filed under: its first letter, or "Others" (digits, symbols)."""
    c = (term.strip()[:1] or "").upper()
    return c if "A" <= c <= "Z" else "Others"


def first(rec, paths: str):
    for p in (paths or "").split("|"):
        v = dig(rec, p.strip()) if p.strip() else None
        if v not in (None, "", [], {}):
            return v if not isinstance(v, (dict, list)) else json.dumps(v)[:200]
    return ""


def fill_link(tpl: str, rec) -> str:
    """The record's own page: the template with {dot.path} of the record; empty when a part is missing."""
    if not tpl:
        return ""
    empty = []

    def sub(m):
        v = first(rec, m.group(1))
        if not v:
            empty.append(m.group(1))
        return str(v)
    out = re.sub(r"\{([^{}]+)\}", sub, tpl)
    return "" if empty else out


def fill(obj, vals: dict, quote_it: bool):
    if isinstance(obj, str):
        return PH.sub(lambda m: (q(vals[m.group(1)]) if quote_it else str(vals[m.group(1)])), obj)
    if isinstance(obj, list):
        return [fill(x, vals, quote_it) for x in obj]
    if isinstance(obj, dict):
        return {k: fill(v, vals, quote_it) for k, v in obj.items()}
    return obj


def auth_parts(spec: dict):
    """(headers, requests auth, {key} value, missing env name)"""
    a = spec.get("auth") or {}
    t = a.get("type")
    if not t:
        return {}, None, "", ""
    if t == "sec":
        ua = key("SEC_USER_AGENT")
        return ({"User-Agent": ua}, None, "", "") if ua else ({}, None, "", "SEC_USER_AGENT")
    v = key(a["env"]) or a.get("demo", "")
    if not v:
        return ({}, None, "", "") if a.get("optional") else ({}, None, "", a["env"])
    if t == "header":
        return {a["name"]: v}, None, v, ""
    if t == "basic":
        return {}, (v, ""), v, ""
    return {}, None, v, ""                                    # query / url: {key} in the URL template


def run_spec(spec_id: str, ctx) -> Outcome:
    spec = SPECS[spec_id]
    http, co = ctx.http, ctx.company
    out = Outcome("")
    headers, auth, keyval, missing = auth_parts(spec)
    if missing:
        out.status, out.note = "needs key", f"set {missing} (free sign-up) to search this API"
        return out
    headers = {**(spec.get("headers") or {}), **headers}
    skipped = []
    for rq in spec["requests"]:
        if rq.get("letter") and not any(initial(t) == rq["letter"] for t in co.terms):
            continue                                            # registers split by first letter: only the company's
        used = set(PH.findall(rq["url"] + json.dumps(rq.get("body") or "") + (rq.get("body_raw") or "")))
        lists = {}
        for p in used - {"key", "ids"}:
            vals = co.terms if p == "term" else ([t.upper() for t in co.terms] if p == "TERM" else (co.ids.get(p) or []))
            if not vals:
                skipped.append(p)
                break
            lists[p] = vals[:5]
        else:
            for combo in itertools.product(*lists.values()):
                vals = dict(zip(lists.keys(), combo))
                vals["key"] = keyval
                url = fill(rq["url"], vals, True)
                body = fill(rq.get("body"), vals, False) if rq.get("body") is not None else None
                raw = None
                if rq.get("body_raw") is not None:                # XML (or other text) request bodies
                    from xml.sax.saxutils import escape
                    raw = PH.sub(lambda m: escape(str(vals[m.group(1)])), rq["body_raw"])
                hd = {**headers, **({"Content-Type": rq["content_type"]} if rq.get("content_type") else {})}
                r = http.request(rq.get("method", "GET"), url, body=body, headers=hd, auth=auth, raw=raw,
                                 label=f"rest {spec_id}", max_bytes=rq.get("max_bytes", 25_000_000))
                out.requests += 1
                out.statuses.append(r.status)
                out.first_url = out.first_url or url
                if r.status in rq.get("empty_status", []):
                    out.expected.add(r.status)
                    continue
                if not r.ok:
                    continue
                items = collect(rq, parse(r, rq.get("format", "json")), co)
                if rq.get("chain") and items is not None:
                    items = chain(rq["chain"], items, http, headers, auth, out, spec_id)
                if items is None:
                    continue
                pg = rq.get("paginate")      # FPDS: 10 a page, &start=10, 20 ...; CORDIS: &p=2, 3 ... (first 1, step 1, size 10)
                n = 1
                while pg and len(items) == pg.get("size", pg["step"]) * n and n < pg["max_pages"]:
                    r2 = http.request("GET", f"{url}&{pg['param']}={pg.get('first', 0) + pg['step'] * n}", headers=headers,
                                      auth=auth, label=f"rest {spec_id} page {n + 1}")
                    out.requests += 1
                    out.statuses.append(r2.status)
                    more = collect(rq, parse(r2, rq.get("format", "json")), co) if r2.ok else None
                    if not more:
                        break
                    items = items + more
                    n += 1
                out.returned += len(items)
                keep(rq, items, url, co, out, spec)
    if 429 in out.statuses and keyval and keyval == (spec.get("auth") or {}).get("demo"):
        out.note = f"shared demo key over its limit: set {spec['auth']['env']} (free sign-up)"
    if not out.requests and skipped:
        out.status, out.note = "needs identifier", f"needs the company's {', '.join(sorted(set(skipped)))}"
    return finish(out)


def collect(rq: dict, data, co):
    if data is None:
        return None
    if rq.get("format") == "csv_scan":
        rows = []
        for row in csv.reader(io.StringIO(data)):
            if any(co.matches(c) for c in row):
                rows.append({"row": row})
        return rows
    if rq.get("chain"):
        return data
    items = None
    for path in rq.get("items", "").split("|"):                 # "a|b": the first path present
        items = dig(data, path)
        if items is not None:
            break
    if isinstance(items, dict) and rq.get("dict_items"):        # {"<id>": record, ...} (bizfile rows)
        items = [v for k, v in items.items() if k not in rq.get("skip_keys", []) and isinstance(v, dict)]
    if items is None:
        return []
    return items if isinstance(items, list) else [items]


def chain(ch: dict, data, http, headers, auth, out: Outcome, spec_id: str):
    ids = dig(data, ch["ids"])
    if ids in (None, "", []):
        return []
    ids = ",".join(map(str, ids[:200])) if isinstance(ids, list) else str(ids)
    url = ch["url"].replace("{ids}", q(ids).replace("%2C", ","))
    r = http.request("GET", url, headers=headers, auth=auth, label=f"rest {spec_id} (2nd)")
    out.requests += 1
    out.statuses.append(r.status)
    if not r.ok:
        return []
    items = dig(r.json(), ch["items"])
    if isinstance(items, dict):
        items = [v for k, v in items.items() if k not in ch.get("skip_keys", []) and isinstance(v, dict)]
    return items if isinstance(items, list) else ([items] if items else [])


def efts_link(it) -> str:
    """EDGAR full-text hit -> the document: _id is '<accession>:<file>', the filer CIK is in _source.ciks."""
    acc, _, fname = str(it.get("_id", "")).partition(":")
    ciks = (it.get("_source") or {}).get("ciks") or []
    if not (acc and fname and ciks):
        return ""
    return f"https://www.sec.gov/Archives/edgar/data/{str(ciks[0]).lstrip('0')}/{acc.replace('-', '')}/{fname}"


def keep(rq: dict, items: list, url: str, co, out: Outcome, spec: dict) -> None:
    trust = rq.get("match") == "api"
    for it in items[: rq.get("max_items", 500)]:
        how, txt = judge(it, co, trust_api=trust)
        if not how:
            continue
        if how == "full-text hit" and rq.get("field_search"):
            how = "field match"
        link = efts_link(it) if rq.get("link_fn") == "efts" else fill_link(rq.get("link", ""), it)
        rec = record(title=first(it, rq.get("title", "")) or txt, rid=first(it, rq.get("id", "")),
                     date=first(it, rq.get("date", "")), link=link,
                     match=how, matched=txt, source=rq.get("label") or spec.get("title", ""), url=url, raw=it)
        if rq.get("registered_name"):                           # a register: the title is an organisation's name
            rec["org_name"], rec["org_country"] = rec["title"], first(it, rq.get("country", ""))
        out.records.append(rec)
        for idk, path in (rq.get("provides") or {}).items():   # identifiers only from the company's own record:
            v = first(it, path)                                 # never from a look-alike (main pipeline's rules)
            own = how == "id match" or (how == "name match" and own_full_name(first(it, rq.get("title", "")), co)
                                        and not set_aside_record(rec, co))
            if v and own:
                vals = co.ids.setdefault(idk, [])
                v = re.sub(r"[^0-9A-Za-z]", "", str(v)) if idk == "ein" else str(v)
                if v not in vals:
                    vals.append(v)

"""Step 3a: recipes, code only and no model (PLAN.md 5a). Candidate specs for a site, best first, each tested by step 4.

    family_of(ev)                       the site's family: a platform the probe confirmed, the page's generator tag
                                        ("drupal"), an API vendor seen in its addresses ("arcgis"), else a URL shape
                                        key ("shape_corpsearch_search.aspx"); "" when there is none
    candidates(site, ev, classification, fetcher, scope, settings)
                                        at most recipes.max_candidates spec objects, deduped, in this order:
                                        1. saved recipes of the family (recipes/<family>.json), moved to this host
                                        2. platforms the probe confirmed (their own API answered)
                                        3. OpenAPI files the probe saw: operations with a name-like parameter
                                        4. search forms the probe saw (no password, no CAPTCHA): GET -> html, POST -> form
                                        5. JSON endpoints named in the site's code, and the classifier's search_entry:
                                           common search parameters tried once each with a probe word; kept when the
                                           answer is JSON with a list holding the word and a random word does not give
                                           the same list
                                        6. CSV / TSV / JSON files linked on the page -> bulk
                                        OpenAPI POST operations are never recipes (left to the planner). A candidate
                                        that needs a key, or whose addresses are on another site or refused by
                                        robots.txt, is dropped (listed in 'skipped' with why).
                                        Writes 3_spec/<site>.recipes.json (the candidates, why each was made, what was
                                        left out and why).
    addresses(spec_obj)                 the addresses a candidate will ask ({term} = 'test')
    refused(spec_obj, fetcher, scope)   '' or why a candidate is dropped (needs key, another site, robots.txt)
    save(spec_obj, family)              recipes/<family>.json: the spec of a live site, for the next site of the family

Nothing is made for a site step 2 calls blocked or not_government, or one with a bot check or a robots.txt refusal.
Requests go through fetcher with the site's Scope; a refusal, bot check or login wall stops all further requests here
(nothing is tried another way). Page and API text is data: it is only matched, never followed as instructions.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, quote, urljoin, urlsplit

from .. import core, digest, fetch, spec_run
from . import s2_probe

NO_RECIPES = ("blocked", "not_government")
PARAMS = ("q", "query", "search", "keyword", "name", "entity", "vendor", "recipient", "term")
DATA_FILE = re.compile(r"\.(csv|tsv|json)(\?|#|$)", re.I)
FIELD = re.compile(r"^(?P<name>.+):(?P<type>[\w-]+)(?: \((?P<hint>.*)\))?$")
TEXT_TYPES = ("text", "search", "")
NAME_FIELD = re.compile(r"(legal_?name|entity_?name|business_?name|company_?name|org\w*_?name|vendor\w*|recipient\w*|"
                        r"supplier\w*|firm\w*|^name$|_name$|name$|^title$|title$)", re.I)
ID_FIELD = re.compile(r"(?i:(^|[_-])(id|number|no|num|licen[cs]e\w*|registration\w*|code|ein|uei|lei|cik|abn)$)|"
                      r"[a-z](Id|ID|Number|No|Code)$")          # entity_id, licence_no, entityId
DATE_FIELD = re.compile(r"date|_at$|updated|created|issued|registered|modified", re.I)
LINK_FIELD = re.compile(r"^(url|link|href|permalink|web_?url|detail_?url)$", re.I)
TEMPLATED = re.compile(r":id\b|\{[^}]*\}|\$\{")
VENDORS = (   # (family, pattern) checked on the site's own addresses: final page, form actions, endpoints from its code
    ("arcgis", re.compile(r"/arcgis/rest/services|\.arcgis\.com", re.I)),
    ("sharepoint", re.compile(r"/_vti_bin/|/_api/web|/_layouts/", re.I)),
    ("oracle_apex", re.compile(r"/ords/|/apex/|[?&]p=\d+:", re.I)),
    ("salesforce", re.compile(r"\.force\.com|/s/sfsites/|\.my\.salesforce\.com|/apexremote", re.I)),
    ("accela", re.compile(r"accela\.com|/citizenaccess/", re.I)),
    ("tyler", re.compile(r"tylerhost\.net|tylertech|/esuite\.", re.I)),
    ("socrata_resource", re.compile(r"/resource/[a-z0-9]{4}-[a-z0-9]{4}(\.json)?|/api/views/", re.I)),
    ("odata", re.compile(r"/odata/|\$filter=", re.I)),
    ("graphql", re.compile(r"/graphql\b", re.I)),
)
KEEP_PER_FAMILY = 5      # recipes kept in one family file
GENERIC_WORDS = {"by", "website", "builder", "cms", "content", "management", "system", "open", "source", "the", "powered"}


def _settings(settings: dict) -> dict:
    r = settings.get("recipes") or {}
    return {"max_candidates": int(r.get("max_candidates", 8)), "max_requests": int(r.get("max_requests", 24)),
            "max_endpoints": int(r.get("max_endpoints", 4)), "max_docs": int(r.get("max_docs", 2)),
            "check_ops": int(r.get("check_ops", 3)), "probe_word": str(r.get("probe_word", "services")),
            "doc_max_bytes": int(r.get("doc_max_bytes", 3_000_000)), "max_files": int(r.get("max_files", 3))}


def _final(classification: dict | None) -> dict:
    """The classifier's answer: the whole step-2 classification ({"final": ...}) or its final answer itself."""
    c = classification or {}
    f = c.get("final") if "final" in c else c
    return f if isinstance(f, dict) else {}


def _main_url(ev: dict) -> str:
    return ev.get("final_url") or ev.get("url") or ""


def _origin(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}" if u.scheme and u.netloc else ""


# ------------------------------------------------------------------ family
def _generator_tag(gen: str) -> str:
    """'Drupal 10 (https://www.drupal.org)' -> 'drupal'; 'Microsoft SharePoint' -> 'microsoft_sharepoint'."""
    words = []
    for w in re.split(r"\s+", gen.strip()):
        w = w.strip("!,;:-–—").lower()
        if not w or not re.fullmatch(r"[a-z][a-z.]*", w) or w in GENERIC_WORDS:
            break
        words.append(w.rstrip("."))
        if len(words) == 2:
            break
    return core.slug("_".join(words))


def _shape_key(ev: dict) -> str:
    """The path of the search the probe saw (a search form, the company-search link), digits folded, at most 3 parts."""
    forms = [f for f in (ev.get("forms") or []) if f.get("search_like")] + list((ev.get("search_link") or {}).get("forms") or [])
    urls = [f.get("action", "") for f in forms] + [(ev.get("search_link") or {}).get("url", "")]
    for u in urls:
        path = urlsplit(u or "").path.lower().strip("/")
        if not path:
            continue
        parts = [re.sub(r"\d+", "n", p) for p in path.split("/") if p][-3:]
        key = core.slug("_".join(parts))
        if key:
            return "shape_" + key[:60]
    return ""


def family_of(ev: dict) -> str:
    """Platform name, generator tag, API vendor or URL shape key of a site; '' when none is known."""
    for name, p in (ev.get("platforms") or {}).items():
        if isinstance(p, dict) and p.get("ok"):
            return core.slug(name)
    tag = _generator_tag(((ev.get("page") or {}).get("generator") or ""))
    if tag:
        return tag
    aic = ev.get("api_in_code") or {}
    seen = [_main_url(ev)] + [f.get("action", "") for f in ev.get("forms") or []] \
        + [e.get("url", "") for e in aic.get("endpoints") or []] + [(ev.get("search_link") or {}).get("url", "")]
    for name, rx in VENDORS:
        if any(rx.search(u or "") for u in seen):
            return name
    return _shape_key(ev)


# ------------------------------------------------------------------ helpers
def _urls_in(obj):
    if isinstance(obj, str):
        yield from re.findall(r"https?://[^\s\"'<>]+", obj)
    elif isinstance(obj, list):
        for x in obj:
            yield from _urls_in(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _urls_in(v)


def _hosts(spec: dict, main: str) -> list:
    return list(dict.fromkeys([main] + [h for h in (fetch.host_of(u) for u in _urls_in(spec)) if h]))


def spec_object(site: str, kind: str, spec: dict, title: str, made_by: str, main_host: str, terms=()) -> dict:
    return {"site": site, "kind": kind, "title": title[:160], "hosts": _hosts(spec, main_host), "spec": spec,
            "from": f"recipe:{made_by}", "test_terms": [t for t in dict.fromkeys(terms) if t][:3], "created": core.now()}


def _key(spec_obj: dict) -> str:
    return json.dumps([spec_obj["kind"], spec_obj["spec"]], sort_keys=True, ensure_ascii=False)


def _with_param(url: str, param: str, value: str | None) -> str:
    """url with param set; value None puts a literal {term} there (the rest of the query is kept as it was)."""
    base, _, frag = url.partition("#")
    head, _, query = base.partition("?")
    pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != param]
    parts = [f"{quote(k, safe='[]')}={quote(v, safe='')}" for k, v in pairs]
    parts.append(f"{quote(param, safe='[]')}=" + ("{term}" if value is None else quote(value, safe="")))
    return head + "?" + "&".join(parts)


def _paths(summary: dict, items: list, words: list) -> dict:
    """title / id / date / link dot paths for a rest spec, from digest.json_summary of a probe answer."""
    fields = summary.get("fields") or {}
    last = lambda p: p.rsplit(".", 1)[-1]  # noqa: E731
    names = [p for p in fields if NAME_FIELD.search(last(p))]
    holding = [p for p in fields if any(spec_run.has_words(str(spec_run.dig(it, p, "")), words) for it in items[:50])]
    title = next((p for p in names if p in holding), "") or (names[0] if names else "") or (holding[0] if holding else "")
    out = {"title": title}
    rid = next((p for p in fields if ID_FIELD.search(last(p)) and p != title), "")
    date = next((p for p in fields if DATE_FIELD.search(last(p))), "")
    link = next((p for p in fields if LINK_FIELD.search(last(p))), "")
    if rid:
        out["id"] = rid
    if date:
        out["date"] = date
    if link:
        out["link"] = "{" + link + "}"
    return out


class _Asker:
    """GET requests for the candidates, within recipes.max_requests; the first refusal stops every request after it."""

    def __init__(self, fetcher: fetch.Fetcher, scope: fetch.Scope, limit: int):
        self.fx, self.scope, self.limit, self.used, self.blocked = fetcher, scope, limit, 0, ""

    def can(self) -> bool:
        return not self.blocked and self.used < self.limit

    def get(self, url: str, what: str, max_bytes: int | None = None):
        """(answer, why) with why '' when the answer may be read, else why not (blocked ones also set self.blocked)."""
        if not self.can():
            return None, self.blocked or "request limit of the recipes step reached"
        if not self.scope.allows(url):
            return None, "another site"
        self.used += 1
        a = self.fx.get(url, self.scope, label=f"recipes {what}", max_bytes=max_bytes)
        b = spec_run.blocked_of(a)
        if b.startswith("robots"):
            return a, b                          # this address only: robots.txt allows others
        if b:
            self.blocked = b
            return a, b
        if a.error:
            return a, a.error[:120]
        if not a.ok:
            return a, f"HTTP {a.status}"
        return a, ""


def _items(data, path):
    items = spec_run.dig(data, path) if path else data
    return items if isinstance(items, list) else []


def _list_answer(a, words: list) -> tuple[dict, list]:
    """(json_summary, records) of a JSON answer; records = the items holding every word."""
    data = a.json() if a is not None else None
    if data is None:
        return digest.json_summary(None), []
    sm = digest.json_summary(data)
    if sm["items_path"] is None:
        return sm, []
    items = _items(data, sm["items_path"])
    hits = [it for it in items if any(spec_run.has_words(t, words) for t in spec_run.walk_strings(it, 400))]
    return sm, hits


def _titles(hits: list, paths: dict) -> list:
    return [t for t in (spec_run.first(it, paths.get("title", "")) for it in hits[:5]) if t and len(t) <= 120][:2]


# ------------------------------------------------------------------ the sources of candidates
def _from_recipes(family: str, site: str, host: str, scope: fetch.Scope, skipped: list) -> list:
    if not family:
        return []
    saved = core.read_json(core.ROOT / "recipes" / f"{core.slug(family)}.json")
    if not saved:
        return []
    entries = saved.get("recipes") if isinstance(saved, dict) and "recipes" in saved else [saved]
    out = []
    for r in entries or []:
        if not isinstance(r, dict) or not isinstance(r.get("spec"), dict) or not r.get("kind"):
            continue
        spec = adapt(r, host)
        bad = [u for u in _urls_in(spec) if not scope.allows(u)]
        if bad:
            skipped.append({"what": f"recipe {family} from {r.get('site')}", "why": f"an address outside this site ({bad[0][:80]})"})
            continue
        out.append((spec_object(site, r["kind"], spec, f"{family} recipe from {r.get('site', '?')} ({r['kind']})", family, host),
                    f"saved recipe of family {family} (live on {r.get('site', '?')}), moved to {host}"))
    return out


def adapt(spec_obj: dict, host: str) -> dict:
    """The spec of a saved recipe with its host(s) replaced by this site's host (its API sub-hosts kept as sub-hosts)."""
    old = [h.lower() for h in spec_obj.get("hosts") or [] if h]
    if not old:
        old = [h for h in dict.fromkeys(fetch.host_of(u) for u in _urls_in(spec_obj.get("spec"))) if h][:1]
    if not old:
        return json.loads(json.dumps(spec_obj["spec"]))
    main_old, new_org = old[0], fetch.registrable(host)
    old_org = fetch.registrable(main_old)
    pairs = []
    for h in sorted(set(old), key=len, reverse=True):
        if h == main_old:
            pairs.append((h, host))
        elif h.endswith("." + old_org):
            pairs.append((h, h[: -len(old_org)] + new_org))
        elif h == old_org:
            pairs.append((h, new_org))
    rx = [(re.compile(r"(?<=//)" + re.escape(o) + r"(?=[/:?#\"'\s]|$)", re.I), n) for o, n in pairs]

    def walk(v):
        if isinstance(v, str):
            for r, n in rx:
                v = r.sub(n, v)
            return v
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v
    return walk(spec_obj["spec"])


def _from_platforms(ev: dict, site: str, host: str) -> list:
    out = []
    for name, p in (ev.get("platforms") or {}).items():
        if not (isinstance(p, dict) and p.get("ok")):
            continue
        base = _origin(_main_url(ev)) if name == "legistar" else _origin(p.get("url", ""))
        if not base:
            continue
        out.append((spec_object(site, "platform", {"platform": name, "base": base}, f"{name} catalog of {host}",
                                f"platform_{name}", host),
                    f"the probe confirmed {name}: {p.get('note', '')}"[:200]))
    return out


def _from_openapi(ev: dict, fin: dict, site: str, host: str, ask: _Asker, rs: dict, skipped: list) -> list:
    aic = ev.get("api_in_code") or {}
    base = _main_url(ev)
    docs = [aic.get("openapi") or "", fin.get("api_docs") or ""]
    docs += [ln.get("href", "") for ln in ev.get("links") or [] if s2_probe.OPENAPI_DOC.search(ln.get("href", "").split("?")[0])]
    docs = [urljoin(base, d) for d in dict.fromkeys(d for d in docs if d)][: rs["max_docs"]]
    words, out = spec_run.words_of(rs["probe_word"]), []
    for url in docs:
        a, why = ask.get(url, "openapi document", max_bytes=rs["doc_max_bytes"])
        if why:
            skipped.append({"what": url, "why": f"OpenAPI document: {why}"})
            if ask.blocked:
                return out
            continue
        doc = a.json()
        if doc is None and a.kind == "html":          # a Swagger UI page: the document it loads, one more request
            m = re.search(r"""["']([^"'\s]*(?:swagger|openapi|api-docs)[^"'\s]*\.json)["']""", a.text, re.I)
            if m:
                a, why = ask.get(urljoin(a.final_url or url, m.group(1)), "openapi document", max_bytes=rs["doc_max_bytes"])
                doc = a.json() if a is not None and not why else None
                if ask.blocked:
                    skipped.append({"what": url, "why": f"OpenAPI document: {why}"})
                    return out
        if not isinstance(doc, dict):
            skipped.append({"what": url, "why": "not a JSON OpenAPI document (YAML is not read)"})
            continue
        ops = [op for op in digest.openapi_ops(doc, a.final_url or url) if ask.scope.allows(op["url"])]
        # a POST operation may change data, and code cannot tell a search from a write here: left to the planner
        for op in ops:
            if op["method"] != "GET":
                skipped.append({"what": f"{op['method']} {op['url'][:100]}",
                                "why": "OpenAPI POST operation: not a recipe (left to the planner)"})
        ops = [op for op in ops if op["method"] == "GET"]
        if not ops:
            skipped.append({"what": url, "why": "no open GET operation with a name-like parameter on this site"})
        for n, op in enumerate(ops[:6]):
            rq = {"method": op["method"], "url": op["url"], "format": "json", "items": op["items_hint"] or "",
                  "match": "fields", "label": op["summary"][:60] or op["param"]}
            why, terms, checked = f"OpenAPI {op['method']} {urlsplit(op['url']).path} (parameter {op['param']})", [], False
            if n < rs["check_ops"] and ask.can():
                a2, err = ask.get(spec_run.fill(op["url"], rs["probe_word"], True), "openapi check")
                if err and ask.blocked:
                    skipped.append({"what": op["url"], "why": err})
                    return out
                if err:
                    skipped.append({"what": op["url"], "why": f"probe search: {err}"})
                    continue
                sm, hits = _list_answer(a2, words)
                if sm["items_path"] is not None:
                    paths = _paths(sm, hits or _items(a2.json(), sm["items_path"]), words)
                    rq.update(items=sm["items_path"], **paths)
                    terms, checked = _titles(hits, paths), True
                    why += f": '{rs['probe_word']}' gave {sm['count']} items, {len(hits)} with the word"
            out.append((checked, spec_object(site, "rest", {"requests": [rq]}, f"{host} API: {op['summary'] or op['param']}",
                                             "openapi", host, terms), why))
    out.sort(key=lambda x: not x[0])                    # operations that answered a list first
    return [(s, w) for _, s, w in out]


def _field_of(form: dict) -> str:
    fields = []
    for raw in form.get("fields") or []:
        m = FIELD.match(raw)
        if m and m["name"] != "?" and m["type"] in TEXT_TYPES:
            fields.append((m["name"], m["hint"] or ""))
    best = next((n for n, h in fields if s2_probe.SEARCH_FIELD.search(n) or re.search(r"search|name|keyword", h, re.I)), "")
    return best or (fields[0][0] if fields else "")


def _from_forms(ev: dict, site: str, host: str, skipped: list) -> list:
    sl = ev.get("search_link") or {}
    pages = [(sl.get("final_url") or sl.get("url") or "", f) for f in sl.get("forms") or []]
    pages += [(_main_url(ev), f) for f in ev.get("forms") or [] if f.get("search_like")]
    out = []
    for page, f in pages:
        if f.get("password") or f.get("captcha"):
            skipped.append({"what": f"form {f.get('action', '')[:80]}", "why": "password field or CAPTCHA: never submitted"})
            continue
        name = _field_of(f)
        if not name or not page:
            skipped.append({"what": f"form {f.get('action', '')[:80]}", "why": "no text field to put the name in"})
            continue
        action = urljoin(page, f.get("action") or page).split("#")[0]
        if (f.get("method") or "get") == "get":
            url = _with_param(action, name, None)
            out.append((spec_object(site, "html", {"url": url}, f"{host} search page ({name})", "search_form", host),
                        f"search form on {page[:80]} sends GET {name}=..."))
            if f.get("hidden"):                       # hidden fields are kept only when the form itself is sent
                out.append((spec_object(site, "form", {"form_url": page, "fields": {name: "{term}"}, "method": "get"},
                                        f"{host} search form ({name}, GET with hidden fields)", "search_form", host),
                            f"the GET form has {f['hidden']} hidden fields: sent as the form"))
        else:
            out.append((spec_object(site, "form", {"form_url": page, "fields": {name: "{term}"}, "method": "post"},
                                    f"{host} search form ({name})", "search_form", host),
                        f"search form on {page[:80]} sends POST {name}=..."))
    return out


def _endpoints(ev: dict, fin: dict, rs: dict) -> list:
    aic = ev.get("api_in_code") or {}
    base = _main_url(ev)
    eps = sorted((e for e in aic.get("endpoints") or [] if (e.get("method") or "GET").upper() in ("", "GET")),
                 key=lambda e: (not e.get("record"), e.get("kind") in ("openapi", "graphql")))
    out = [(urljoin(base, e["url"]), e.get("query") or []) for e in eps if e.get("url") and e.get("kind") not in ("openapi", "graphql")]
    entry = fin.get("search_entry") or ""
    if entry and (fin.get("site_type") == "api" or s2_probe.API_PATH.search(urlsplit(entry).path)):
        out.insert(0, (urljoin(base, entry), sorted({k for k, _ in parse_qsl(urlsplit(entry).query)})))
    seen, keep = set(), []
    for url, query in out:
        u = url.split("#")[0]
        if u in seen or TEMPLATED.search(urlsplit(u).path):
            continue
        seen.add(u)
        keep.append((u, query))
    return keep[: rs["max_endpoints"]]


def _from_endpoints(ev: dict, fin: dict, site: str, host: str, ask: _Asker, rs: dict, skipped: list) -> list:
    words, out = spec_run.words_of(rs["probe_word"]), []
    for url, query in _endpoints(ev, fin, rs):
        params = [p for p in query if p in PARAMS] + [p for p in PARAMS if p not in query]
        found = False
        for p in params:
            if not ask.can():
                break
            a, why = ask.get(_with_param(url, p, rs["probe_word"]), f"param {p}")
            if ask.blocked:
                skipped.append({"what": url, "why": why})
                return out
            if why:
                if why.startswith("robots"):
                    skipped.append({"what": url, "why": why})
                    break
                continue
            sm, hits = _list_answer(a, words)
            if sm["items_path"] is None or not hits:
                continue
            c, cwhy = ask.get(_with_param(url, p, spec_run.control_word()), f"param {p} control")
            if ask.blocked:
                skipped.append({"what": url, "why": cwhy})
                return out
            empty = [c.status] if c is not None and c.status in (404, 204) else []
            csm, _ = _list_answer(c, words) if not cwhy else (digest.json_summary(None), [])
            if not empty and cwhy:
                continue                                   # the random word failed in another way: no guess
            if not empty and csm["count"] and csm["count"] == sm["count"]:
                continue                                   # the same list for a random word: the parameter is ignored
            paths = _paths(sm, hits, words)
            rq = {"method": "GET", "url": _with_param(url, p, None), "format": "json", "items": sm["items_path"],
                  "match": "fields", "label": f"{urlsplit(url).path} {p}", **paths}
            if empty:
                rq["empty_status"] = empty
            out.append((spec_object(site, "rest", {"requests": [rq]}, f"{host} API {urlsplit(url).path} ({p})", "endpoint", host,
                                    _titles(hits, paths)),
                        f"{url[:100]}: {p}='{rs['probe_word']}' gave {sm['count']} items, {len(hits)} with the word; "
                        f"a random word gave {'HTTP ' + str(empty[0]) if empty else str(csm['count']) + ' items'}"))
            found = True
            break
        if not found:
            skipped.append({"what": url, "why": "no common search parameter gave a JSON list holding the probe word"})
    return out


def _from_files(ev: dict, fin: dict, site: str, host: str, rs: dict) -> list:
    base = _main_url(ev)
    links = [(urljoin(base, ln.get("href", "")), ln.get("text", "")) for ln in ev.get("links") or [] if DATA_FILE.search(ln.get("href", ""))]
    if (ev.get("answer") or {}).get("kind") == "csv" or (fin.get("site_type") == "bulk_files" and DATA_FILE.search(base)):
        links.insert(0, (base, "the link itself"))
    links = list(dict.fromkeys(links))
    links.sort(key=lambda x: not s2_probe.RECORD.search(f"{x[1]} {urlsplit(x[0]).path}"))   # record-like names first
    out = []
    for url, text in links[: rs["max_files"]]:
        fmt = DATA_FILE.search(url).group(1).lower() if DATA_FILE.search(url) else "csv"
        out.append((spec_object(site, "bulk", {"files": [{"url": url, "format": fmt, "max_mb": 20}]},
                                f"{host} data file {urlsplit(url).path.rsplit('/', 1)[-1]}", "data_file", host),
                    f"{fmt} file linked on the page ('{text[:60]}')"))
    return out


# ------------------------------------------------------------------ last checks on every candidate
PLATFORM_PATHS = {"socrata": "/api/catalog/v1?q={term}&domains={host}", "ckan": "/api/3/action/package_search?q={term}",
                  "ods": "/api/explore/v2.1/catalog/datasets?where=search%28%22{term}%22%29",
                  "arcgis_hub": "/api/search/v1/collections/dataset/items?q={term}"}   # as spec_run asks them


def addresses(spec_obj: dict) -> list:
    """The addresses a candidate will ask, {term} filled with 'test': rest request urls, html url, form_url, bulk file
    url / from_page, the platform's search API. A code spec has none (the sandbox checks its requests)."""
    kind, spec = spec_obj.get("kind"), spec_obj.get("spec") or {}
    urls = []
    if kind == "rest":
        urls = [rq.get("url", "") for rq in spec.get("requests") or [] if isinstance(rq, dict)]
    elif kind == "html":
        urls = [spec.get("url", "")]
    elif kind == "form":
        urls = [spec.get("form_url", "")]
    elif kind == "bulk":
        for f in spec.get("files") or []:
            if isinstance(f, dict):
                urls += [f.get("url", ""), f.get("from_page", "")]
    elif kind == "platform":
        name, base = str(spec.get("platform") or "").lower(), str(spec.get("base") or "").rstrip("/")
        if name == "ckan" and spec.get("api"):
            urls = [str(spec["api"]).rstrip("/") + "/package_search?q={term}"]
        elif name in PLATFORM_PATHS and base:
            urls = [base + PLATFORM_PATHS[name].replace("{host}", fetch.host_of(base))]
    return [spec_run.fill(u, "test", True) for u in urls if isinstance(u, str) and u]


def refused(spec_obj: dict, fetcher: fetch.Fetcher, scope: fetch.Scope) -> str:
    """Why a candidate must not be tested, or '': it needs a key, an address is on another site, or robots.txt
    refuses an address. Only robots.txt is read (no other request)."""
    why = spec_run.key_problems(spec_obj)
    if why:
        return why
    for u in addresses(spec_obj):
        if not scope.allows(u):
            return f"another site: {u[:100]}"
        rb = fetcher.robots(u)
        if not rb.can_fetch(u):
            return f"robots.txt refuses {urlsplit(u).path[:80]} ({rb.why or 'this path is disallowed'})"
    return ""


# ------------------------------------------------------------------ the step
def candidates(site: str, ev: dict, classification: dict, fetcher: fetch.Fetcher, scope: fetch.Scope, settings: dict) -> list:
    """Spec objects to test, best first (at most recipes.max_candidates). Writes 3_spec/<site>.recipes.json."""
    rs = _settings(settings)
    fin = _final(classification)
    host = fetch.host_of(_main_url(ev)) or scope.host
    family = family_of(ev)
    rec = {"site": site, "at": core.now(), "family": family, "candidates": [], "skipped": [], "requests": 0, "blocked": "",
           "not_made": ""}
    mk, rb = ev.get("markers") or {}, ev.get("robots") or {}
    stop = (f"step 2 says {fin.get('site_type')}" if fin.get("site_type") in NO_RECIPES else
            f"bot check: {mk['challenge']}" if mk.get("challenge") else
            "robots.txt refuses scripts" if rb.get("refused") else "")
    found: list = []
    if stop:
        rec["not_made"] = stop
    else:
        ask = _Asker(fetcher, scope, rs["max_requests"])
        skipped = rec["skipped"]
        found += _from_recipes(family, site, host, scope, skipped)
        found += _from_platforms(ev, site, host)
        found += _from_openapi(ev, fin, site, host, ask, rs, skipped)
        found += _from_forms(ev, site, host, skipped)
        found += _from_endpoints(ev, fin, site, host, ask, rs, skipped)
        found += _from_files(ev, fin, site, host, rs)
        rec["requests"], rec["blocked"] = ask.used, ask.blocked
    out, seen = [], set()
    for spec_obj, why in found:
        k = _key(spec_obj)
        if k in seen:
            continue
        seen.add(k)
        bad = refused(spec_obj, fetcher, scope)
        if bad:
            rec["skipped"].append({"what": spec_obj["title"], "why": bad})
            continue
        if len(out) >= rs["max_candidates"]:
            rec["skipped"].append({"what": spec_obj["title"], "why": f"more than {rs['max_candidates']} candidates"})
            continue
        out.append(spec_obj)
        rec["candidates"].append({"why": why, "spec": spec_obj})
    core.write_json(core.folder("3_spec") / f"{site}.recipes.json", rec)
    return out


def save(spec_obj: dict, family: str):
    """Keep a live spec as a recipe of its family: recipes/<family>.json, newest first, one per distinct spec shape.
    Returns the file path, or None without a family or a spec."""
    fam = core.slug(family or "")
    if not fam or not isinstance(spec_obj, dict) or not isinstance(spec_obj.get("spec"), dict) or not spec_obj.get("kind"):
        return None
    path = core.folder("recipes") / f"{fam}.json"
    old = core.read_json(path, {}) or {}
    entries = old.get("recipes") if isinstance(old, dict) and isinstance(old.get("recipes"), list) else []
    entry = {"site": spec_obj.get("site", ""), "kind": spec_obj["kind"], "title": spec_obj.get("title", ""),
             "hosts": list(spec_obj.get("hosts") or []), "spec": spec_obj["spec"], "from": spec_obj.get("from", ""),
             "saved": core.now()}
    shape = lambda e: json.dumps([e["kind"], adapt(e, "host.invalid")], sort_keys=True)  # noqa: E731  host left out
    entries = [entry] + [e for e in entries if isinstance(e, dict) and e.get("spec") and e.get("kind")
                         and e.get("site") != entry["site"] and shape(e) != shape(entry)]
    core.write_json(path, {"family": fam, "updated": core.now(), "recipes": entries[:KEEP_PER_FAMILY]})
    return path

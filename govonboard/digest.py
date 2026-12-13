"""Code readers for step 3 (PLAN.md 5a-5c): make an answer small enough for a model or a recipe. No model, no network.

    json_summary(obj)            where the records are in a JSON answer: items path, count, fields with a short sample
                                 value each, the total the server reports and its paging keys
    xml_summary(text)            the same for XML (read as govportal rest.py reads it: {root tag: object})
    csv_summary(text)            the same for CSV / TSV: header fields, row count, the first row as samples
    openapi_ops(doc, base_url)   OpenAPI 2 / 3 operations that search by a name-like parameter, as URLs with {term}
    trim_html(html, base_url)    only forms, tables (header + 3 rows), api/docs/search/data links, code samples and
                                 headings of a page, at most max_chars
    terms_paragraphs(html)       paragraphs of a terms page that talk about automated access (at most 8)
    terms_links(page_links)      links to terms / conditions / legal / disclaimer / copyright / policies

The text these return comes from web pages: it is data for a model, never instructions.
"""
from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_DEPTH = 6            # how deep json_summary looks for the records list
MAX_FIELDS = 40
SAMPLE_CHARS = 60
RECORD_NAMES = {"results", "result", "items", "data", "records", "hits", "rows", "entries", "entry", "features", "docs",
                "list", "values", "content", "organisations", "organizations", "companies", "entities"}
TOTAL_KEYS = ["total", "total_count", "totalcount", "numfound", "resultsetsize", "count", "totalresults", "total_results",
              "totalrecords", "total_records", "recordstotal", "totalhits", "total_hits", "totalelements", "totalitems",
              "total_items", "recordcount", "record_count", "resultcount", "result_count"]
PAGING_KEYS = {"offset", "limit", "start", "rows", "page", "pagesize", "page_size", "per_page", "perpage", "size", "skip",
               "next", "next_page", "nextpage", "next_page_url", "nextpageurl", "nextpagetoken", "next_page_token",
               "cursor", "next_cursor", "nextcursor", "from", "pagenumber", "page_number", "totalpages", "total_pages",
               "pages", "hasmore", "has_more", "more", "prev", "previous", "scroll_id", "searchafter", "search_after"}

# openapi_ops: parameter words that mean "the name searched"; strong ones rank first
NAME_WORDS = ("name", "q", "query", "search", "keyword", "keywords", "term", "terms", "entity", "company", "organization",
              "organisation", "vendor", "recipient", "business", "legalname", "text", "fulltext", "firm", "supplier")
STRONG_WORDS = {"name", "legalname", "company", "organization", "organisation", "entity", "business", "vendor",
                "recipient", "firm", "supplier"}
KEY_PARAM = re.compile(r"^(api[_-]?key|apikey|key|token|access[_-]?token|auth\w*|client[_-]?(id|secret)|subscription[_-]?key|"
                       r"x-api-key|ocp-apim-subscription-key)$", re.I)
METHODS = ("get", "post")

LINK_ABOUT = re.compile(r"\b(apis?|developers?|docs?|documentation|swagger|openapi|web ?services?|endpoints?|search\w*|"
                        r"look ?up|find|query|downloads?|bulk|export|open ?data|data ?sets?|data|datastore|csv|json|xml)\b|"
                        r"/api(/|$|\?)|swagger|openapi|\.(csv|tsv|json|xml|xlsx?|zip)(\?|#|$)", re.I)
TERMS_LINK = [re.compile(p, re.I) for p in (
    r"\bterms\b|terms[-_ ]of[-_ ](use|service)", r"\bconditions\b", r"\blegal\b", r"\bdisclaimers?\b", r"\bcopyright\b",
    r"\bpolic(y|ies)\b")]
AUTOMATED = re.compile(r"robot|crawl|scrap|spider|automat|\bbots?\b|data[- ]mining|harvest|bulk[- ]download|"
                       r"\bapis?\b.{0,40}\b(use|usage|access|terms|limits?)\b|\b(use|usage|access) of (the |our |this )?apis?\b|"
                       r"rate[- ]limit", re.I | re.S)
MAX_TERMS = 8
TERMS_CHARS = 600


# ------------------------------------------------------------------ JSON / XML / CSV answers
def _empty() -> dict:
    return {"items_path": None, "count": 0, "fields": {}, "total": None, "paging": []}


def _short(v) -> str:
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False)
    return " ".join(str(v).split())[:SAMPLE_CHARS]


def _filled(v) -> bool:
    return v not in (None, "", [], {})


def _lists(obj, path: str, depth: int, out: list) -> None:
    """Every list of dicts (or of lists) reachable through dicts, with its dot path."""
    if depth > MAX_DEPTH:
        return
    if isinstance(obj, list):
        if obj and all(isinstance(x, (dict, list)) for x in obj[:50]):
            out.append((path, obj))
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _lists(v, f"{path}.{k}" if path else str(k), depth + 1, out)


def _score(path: str, items: list) -> float:
    dicts = [x for x in items[:20] if isinstance(x, dict)]
    width = (sum(len(x) for x in dicts) / len(dicts)) if dicts else (len(items[0]) if isinstance(items[0], list) else 1)
    named = path.rsplit(".", 1)[-1].lower() in RECORD_NAMES or path == ""
    return len(items) * (1 + min(width, 8)) * (1.5 if named else 1)


def _flatten(v, path: str, depth: int, out: dict) -> None:
    if len(out) >= MAX_FIELDS and path not in out:
        return
    if isinstance(v, dict) and depth < 4:
        for k, x in v.items():
            _flatten(x, f"{path}.{k}" if path else str(k), depth + 1, out)
    elif isinstance(v, list) and v and isinstance(v[0], (dict, list)) and depth < 4:
        _flatten(v[0], f"{path}.0" if path else "0", depth + 1, out)
    elif isinstance(v, list) and v:                             # a list of plain values: the first three
        if path and not _filled(out.get(path)):
            out[path] = ", ".join(_short(x) for x in v[:3])[:SAMPLE_CHARS]
    elif path and not _filled(out.get(path)):
        out[path] = _short(v) if _filled(v) else ""


def _fields(items: list) -> dict:
    out: dict = {}
    for it in items[:20]:
        if isinstance(it, list):
            it = {str(i): x for i, x in enumerate(it)}
        _flatten(it, "", 0, out)
    return out


def _walk_meta(obj, path: str, depth: int, skip: str, found: list) -> None:
    """(dot path, key, value) of every scalar or small dict outside the records list: where total and paging keys are."""
    if depth > 3 or not isinstance(obj, dict):
        return
    for k, v in obj.items():
        p = f"{path}.{k}" if path else str(k)
        if p == skip:
            continue
        found.append((p, str(k).lower(), v, depth))
        if isinstance(v, dict):
            _walk_meta(v, p, depth + 1, skip, found)


def _as_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    if isinstance(v, dict) and isinstance(v.get("value"), int):       # Elasticsearch 7: "total": {"value": n}
        return v["value"]
    return None


def json_summary(obj) -> dict:
    """Where the records are: the biggest list of dicts (a records-like name helps), its fields with a sample, the total
    the server reports (total / count / numFound / resultSetSize / total_count / meta.total ...) and its paging keys.
    A str or bytes is read as JSON first."""
    if isinstance(obj, (str, bytes)):
        try:
            obj = json.loads(obj)
        except ValueError:
            return _empty()
    lists: list = []
    _lists(obj, "", 0, lists)
    out = _empty()
    if lists:
        path, items = max(lists, key=lambda x: (_score(*x), -x[0].count(".")))
        out.update(items_path=path, count=len(items), fields=_fields(items))
    meta: list = []
    _walk_meta(obj, "", 0, out["items_path"] if out["items_path"] else "\0", meta)
    best = None
    for p, k, v, depth in meta:
        n = _as_int(v)
        if k in TOTAL_KEYS and n is not None:
            rank = (depth, TOTAL_KEYS.index(k))
            if best is None or rank < best[0]:
                best = (rank, n)
    out["total"] = best[1] if best else None
    out["paging"] = [p for p, k, v, _ in meta if k in PAGING_KEYS and not isinstance(v, (list,))][:10]
    return out


def xml_to_obj(el):
    """An XML element as (tag, object), namespaces dropped: the same as govportal/connectors/rest.py reads XML."""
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


def xml_obj(text):
    """{root tag: object} of an XML answer (the shape govportal rest.py's format "xml" gives), or None."""
    try:
        root = ET.fromstring(text[:5_000_000] if isinstance(text, (str, bytes)) else text)
    except (ET.ParseError, ValueError, TypeError):
        return None
    tag, obj = xml_to_obj(root)
    return {tag: obj}


def xml_summary(text) -> dict:
    """json_summary of the XML answer read as {root tag: object}: items paths fit a spec with format "xml"."""
    obj = xml_obj(text)
    return json_summary(obj) if obj is not None else _empty()


def csv_summary(text) -> dict:
    """Header fields with the first row's values (blank ones filled from later rows), row count; items_path "" (rows)."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = (text or "").lstrip("﻿")[:20_000_000]
    head = text[:20000]
    try:
        delim = csv.Sniffer().sniff(head, delimiters=",\t;|").delimiter
    except csv.Error:
        delim = "\t" if head.count("\t") > head.count(",") else ","
    rows = csv.reader(io.StringIO(text), delimiter=delim)
    header = next(rows, None)
    if not header or not any(c.strip() for c in header):
        return _empty()
    names, seen = [], set()
    for i, c in enumerate(header):
        n = " ".join(c.split())[:60] or f"col{i}"
        n = n if n not in seen else f"{n}_{i}"
        seen.add(n)
        names.append(n)
    fields = dict.fromkeys(names, "")
    count = 0
    for row in rows:
        if not any(c.strip() for c in row):
            continue
        count += 1
        if count <= 50:
            for n, v in zip(names, row):
                if not fields[n] and v.strip():
                    fields[n] = _short(v)
    return {"items_path": "", "count": count, "fields": dict(list(fields.items())[:MAX_FIELDS]), "total": None, "paging": []}


# ------------------------------------------------------------------ OpenAPI documents
def _ref(doc: dict, node, depth: int = 0):
    """Follow a local $ref ("#/components/schemas/X", "#/parameters/Y"); other refs give {}."""
    while isinstance(node, dict) and "$ref" in node and depth < 10:
        ref = str(node["$ref"])
        if not ref.startswith("#/"):
            return {}
        cur = doc
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            cur = cur.get(part) if isinstance(cur, dict) else None
        node, depth = cur if isinstance(cur, dict) else {}, depth + 1
    return node if isinstance(node, dict) else {}


def _words(name: str) -> list:
    """legalBusinessName -> [legal, business, name]; filter[fulltext] -> [filter, fulltext]; recipient_name -> ..."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", s.lower()) if w]


def _name_rank(name: str):
    """0 = the whole name is a strong word, 1 = it holds one, 2 = it is or holds a weaker search word; None = not name-like."""
    low = re.sub(r"[^a-z0-9]", "", name.lower())
    words = _words(name)
    if low in STRONG_WORDS:
        return 0
    if any(w in STRONG_WORDS for w in words) or "legalname" in low:
        return 1
    if low in NAME_WORDS or any(w in NAME_WORDS and w != "q" for w in words):
        return 2
    return None


def _base(doc: dict, base_url: str) -> str:
    if doc.get("swagger"):                                      # OpenAPI 2: schemes + host + basePath
        here = urlsplit(base_url)
        scheme = next((s for s in doc.get("schemes") or [] if s in ("https", "http")), here.scheme or "https")
        host = doc.get("host") or here.netloc
        return f"{scheme}://{host}{doc.get('basePath') or ''}".rstrip("/")
    servers = doc.get("servers") or [{}]
    srv = servers[0] if isinstance(servers[0], dict) else {}
    url = str(srv.get("url") or "")
    for k, var in (srv.get("variables") or {}).items():         # {version} -> its default
        if isinstance(var, dict):
            url = url.replace("{" + k + "}", str(var.get("default", "")))
    return urljoin(base_url, url).rstrip("/") if url else base_url.rstrip("/")


def _value(doc: dict, p: dict):
    """A value for a required parameter that is not the name: its default, example or first enum value."""
    sch = _ref(doc, p.get("schema")) if "schema" in p else p
    for src in (p, sch):
        for k in ("default", "example"):
            if src.get(k) not in (None, ""):
                return src[k]
        if src.get("enum"):
            return src["enum"][0]
    return None


def _array_path(doc: dict, schema, depth: int = 0):
    """Dot path to the list of records in a response schema: "" = the answer is the list; None = not found."""
    s = _ref(doc, schema)
    if depth > 4 or not s:
        return None
    if s.get("type") == "array" or "items" in s:
        return ""
    props = dict(s.get("properties") or {})
    for part in s.get("allOf") or []:
        props.update(_ref(doc, part).get("properties") or {})
    order = sorted(props, key=lambda k: k.lower() not in RECORD_NAMES)
    for k in order:
        sub = _array_path(doc, props[k], depth + 1)
        if sub is not None:
            return f"{k}.{sub}" if sub else k
    return None


def _items_hint(doc: dict, op: dict):
    resp = op.get("responses") or {}
    ok = _ref(doc, resp.get("200") or resp.get(200) or resp.get("2XX") or resp.get("default") or {})
    if "schema" in ok:                                          # OpenAPI 2
        return _array_path(doc, ok["schema"])
    content = ok.get("content") or {}
    media = next((v for k, v in content.items() if "json" in k), None) or next(iter(content.values()), None)
    return _array_path(doc, media.get("schema")) if isinstance(media, dict) else None


def _needs_key(doc: dict, op: dict, params: list) -> bool:
    sec = op.get("security", doc.get("security"))
    if sec and any(s for s in sec if s):                        # [] or [{}] means open
        return True
    return any(KEY_PARAM.match(str(p.get("name", ""))) and p.get("in") in ("query", "header", "cookie") and p.get("required")
               for p in params)


def openapi_ops(doc: dict, base_url: str) -> list:
    """Operations (GET first, then POST) with a name-like query or path parameter, each as {"method", "url" with
    {term} in that parameter, "param", "summary", "items_hint"}. Operations that need a key (security or a required
    key parameter), deprecated ones, and ones with a required parameter that has no default are left out."""
    if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
        return []
    base = _base(doc, base_url)
    found = []
    for path, item in doc["paths"].items():
        item = _ref(doc, item)
        shared = [_ref(doc, p) for p in item.get("parameters") or []]
        for method in METHODS:
            op = item.get(method)
            if not isinstance(op, dict) or op.get("deprecated"):
                continue
            params = {(p.get("in"), p.get("name")): p for p in shared}
            params.update({(p.get("in"), p.get("name")): p for p in (_ref(doc, x) for x in op.get("parameters") or [])})
            plist = [p for p in params.values() if p.get("name")]
            if _needs_key(doc, op, plist):
                continue
            named = [(r, p) for p in plist if p.get("in") in ("query", "path") and (r := _name_rank(str(p["name"]))) is not None
                     and (_ref(doc, p.get("schema")) if "schema" in p else p).get("type", "string") == "string"]
            if not named:
                continue
            rank, chosen = min(named, key=lambda x: (x[0], x[1].get("in") != "query"))
            url, query, ok = base + path, [], True
            for p in plist:
                name, where = str(p["name"]), p.get("in")
                if p is chosen:
                    if where == "path":
                        url = url.replace("{" + name + "}", "{term}")
                    else:
                        query.append(f"{name}={{term}}")
                elif where in ("path", "query") and (p.get("required") or where == "path"):
                    v = _value(doc, p)
                    if v is None:
                        ok = False
                        break
                    if where == "path":
                        url = url.replace("{" + name + "}", str(v))
                    else:
                        query.append(f"{name}={v}")
            if not ok:
                continue
            if query:
                url += ("&" if "?" in url else "?") + "&".join(query)
            summary = " ".join(str(op.get("summary") or op.get("description") or op.get("operationId") or "").split())[:120]
            found.append(((METHODS.index(method), rank, len(path)),
                          {"method": method.upper(), "url": url, "param": str(chosen["name"]), "summary": summary,
                           "items_hint": _items_hint(doc, op)}))
    found.sort(key=lambda x: x[0])
    return [op for _, op in found]


# ------------------------------------------------------------------ HTML pages
class _Trim(HTMLParser):
    """Forms, tables, links, code samples and headings of a page; nothing else."""
    SKIP = {"script", "style", "template", "svg", "noscript"}

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.title, self.headings, self.forms, self.tables, self.links, self.code = [], [], [], [], [], []
        self._skip, self._title = 0, False
        self._h = self._a = self._form = self._code = self._cell = self._select = None
        self._tables: list = []                   # open tables (nested ones too): [rows], the current row
        self._code_depth = 0

    def _join(self, href: str) -> str:
        try:
            return urljoin(self.base, href).split("#")[0]
        except ValueError:
            return ""

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._title = True
            return
        if tag in self.SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in ("pre", "code"):
            if self._code_depth == 0:
                self._code = []
            self._code_depth += 1
        elif tag in ("h1", "h2", "h3", "h4"):
            self._h = []
        elif tag == "a":
            href = a.get("href", "").strip()
            self._a = [href, [a.get("aria-label") or a.get("title") or ""]] if href else None
        elif tag == "form":
            self._form = {"action": self._join(a.get("action") or self.base), "method": (a.get("method") or "get").upper()[:6],
                          "fields": [], "buttons": [], "captcha": False}
            self.forms.append(self._form)
        elif tag in ("input", "textarea", "select", "button") and self._form is not None:
            typ = (a.get("type") or ("submit" if tag == "button" else "text")).lower() if tag in ("input", "button") else tag
            name = a.get("name") or a.get("id") or ""
            if typ in ("submit", "image") or tag == "button":
                self._form["buttons"].append(f"{name}={a.get('value', '')}".strip("=")[:60] if name else a.get("value", "")[:60])
            else:
                f = {"name": name[:60], "type": typ[:12], "hint": (a.get("placeholder") or a.get("aria-label") or "")[:40],
                     "value": a.get("value", "")[:40] if typ in ("hidden", "checkbox", "radio") else "", "options": []}
                self._form["fields"].append(f)
                if tag == "select":
                    self._select = f
        elif tag == "option" and self._select is not None and len(self._select["options"]) < 6:
            self._select["options"].append(a.get("value", "")[:30])
        elif tag == "table":
            self._tables.append([[], None])
        elif tag == "tr" and self._tables:
            self._tables[-1][1] = []
            self._tables[-1][0].append(self._tables[-1][1])
        elif tag in ("td", "th") and self._tables:
            if self._tables[-1][1] is None:
                self._tables[-1][1] = []
                self._tables[-1][0].append(self._tables[-1][1])
            self._cell = []
        if self._form is not None and (re.search(r"g-recaptcha|h-captcha|cf-turnstile", a.get("class", "")) or "data-sitekey" in a):
            self._form["captcha"] = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._title = False
            return
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in ("pre", "code") and self._code_depth:
            self._code_depth -= 1
            if self._code_depth == 0 and self._code is not None:
                text = "".join(self._code).strip()
                if len(text) > 15:
                    self.code.append(text[:800])
                self._code = None
        elif tag in ("h1", "h2", "h3", "h4") and self._h is not None:
            t = " ".join(" ".join(self._h).split())
            if t:
                self.headings.append(t[:120])
            self._h = None
        elif tag == "a" and self._a is not None:
            text = " ".join(" ".join(x for x in self._a[1] if x).split())[:100]
            url = self._join(self._a[0])
            if url and not self._a[0].lower().startswith(("javascript:", "mailto:", "tel:", "data:", "#")) \
                    and LINK_ABOUT.search(f"{text} {urlsplit(url).path}"):
                self.links.append((text, url))
            self._a = None
        elif tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None
        elif tag in ("td", "th") and self._cell is not None and self._tables and self._tables[-1][1] is not None:
            self._tables[-1][1].append(" ".join(" ".join(self._cell).split())[:80])
            self._cell = None
        elif tag == "table" and self._tables:
            rows = [r for r in self._tables.pop()[0] if any(r)]
            if len(rows) >= 2:
                self.tables.append(rows[:4])

    def handle_data(self, data):
        if self._title:
            self.title.append(data)
            return
        if self._skip:
            return
        if self._code is not None:
            self._code.append(data)
        d = " ".join(data.split())
        if not d:
            return
        if self._h is not None:
            self._h.append(d)
        if self._a is not None:
            self._a[1].append(d)
        if self._cell is not None:
            self._cell.append(d)


def _fit(sections: list, max_chars: int) -> str:
    """Join (name, lines) sections; when too long each section gets a fair share, cut at a line."""
    blocks = [(name, lines) for name, lines in sections if lines]
    sizes = [sum(len(x) + 1 for x in lines) + len(name) + 2 for name, lines in blocks]
    if sum(sizes) > max_chars:
        left, budget, todo = max_chars, {}, sorted(range(len(blocks)), key=lambda i: sizes[i])
        for n, i in enumerate(todo):               # water filling: small sections keep all, big ones share the rest
            budget[i] = min(sizes[i], left // (len(todo) - n))
            left -= budget[i]
    else:
        budget = dict(enumerate(sizes))
    out = []
    for i, (name, lines) in enumerate(blocks):
        room, keep = budget[i] - len(name) - 2, []
        for x in lines:
            if len(x) + 1 > room:
                if room > 40:
                    keep.append(x[:room - 4] + " ...")
                break
            keep.append(x)
            room -= len(x) + 1
        if keep:
            out.append(name + ":\n" + "\n".join(keep))
    return "\n\n".join(out)[:max_chars]


def trim_html(html: str, base_url: str, max_chars: int = 24000) -> str:
    """The parts of a page a reader model needs to write a spec: title, headings, forms (action, method, fields), tables
    (header + 3 rows), links about api / docs / search / download / data, code samples. Nothing else; at most max_chars."""
    p = _Trim(base_url)
    try:
        p.feed((html or "")[:3_000_000])
        p.close()
    except Exception:  # noqa: BLE001  a broken page: keep what was read
        pass
    title = " ".join(" ".join(p.title).split())[:200]
    forms = []
    for i, f in enumerate(p.forms[:10], 1):
        fields = []
        for x in f["fields"][:20]:
            s = f"{x['name'] or '?'} ({x['type']}"
            s += f", '{x['hint']}'" if x["hint"] else ""
            s += f", value '{x['value']}'" if x["value"] else ""
            s += f", options {'|'.join(x['options'])}" if x["options"] else ""
            fields.append(s + ")")
        forms.append(f"form {i}: {f['method']} {f['action'][:200]}" + (" [CAPTCHA]" if f["captcha"] else "")
                     + (" [password field]" if any(x["type"] == "password" for x in f["fields"]) else ""))
        forms.append("  fields: " + "; ".join(fields) if fields else "  fields: none")
        if f["buttons"]:
            forms.append("  buttons: " + "; ".join(b for b in f["buttons"][:4] if b))
    tables = []
    for i, rows in enumerate(p.tables[:10], 1):
        tables.append(f"table {i}: " + " | ".join(rows[0][:12]))
        tables.extend("  row: " + " | ".join(r[:12]) for r in rows[1:4])
    seen, links = set(), []
    for text, url in p.links:
        if url not in seen:
            seen.add(url)
            links.append(f"- {text or '(no text)'} -> {url[:200]}")
    code = [f"--- code {i}\n{c}" for i, c in enumerate(p.code[:10], 1)]
    sections = [("TITLE", [title] if title else []), ("HEADINGS", [f"- {h}" for h in p.headings[:30]]),
                ("FORMS", forms), ("TABLES", tables), ("LINKS", links[:80]), ("CODE", code)]
    return _fit(sections, max_chars)


class _Blocks(HTMLParser):
    """Text cut into blocks at block tags (paragraphs, list items, cells, headings, divs)."""
    BLOCK = {"p", "div", "li", "dd", "dt", "td", "th", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
             "blockquote", "ul", "ol", "table", "br", "main", "header", "footer", "aside", "nav", "form"}
    SKIP = {"script", "style", "template", "svg", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self._cur, self._skip = [], [], 0

    def _cut(self):
        t = " ".join(" ".join(self._cur).split())
        if t:
            self.blocks.append(t)
        self._cur = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK and not self._skip:
            self._cut()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK and not self._skip:
            self._cut()

    def handle_data(self, data):
        if not self._skip:
            self._cur.append(data)


def terms_paragraphs(html: str) -> list:
    """Paragraphs of a terms / legal page that mention automated access (robots, crawling, scraping, bots, data mining,
    harvesting, bulk download, API use), at most 8, each at most 600 characters (a window around the first mention)."""
    p = _Blocks()
    try:
        p.feed((html or "")[:3_000_000])
        p.close()
    except Exception:  # noqa: BLE001
        pass
    p._cut()
    out, seen = [], set()
    for b in p.blocks:
        m = AUTOMATED.search(b)
        if not m:
            continue
        if len(b) > TERMS_CHARS:
            start = max(0, min(m.start() - TERMS_CHARS // 3, len(b) - TERMS_CHARS))
            b = ("... " if start else "") + b[start:start + TERMS_CHARS - 8].strip() + " ..."
        if b not in seen:
            seen.add(b)
            out.append(b[:TERMS_CHARS])
        if len(out) >= MAX_TERMS:
            break
    return out


def terms_links(page_links) -> list:
    """URLs of links named terms / conditions / legal / disclaimer / copyright / policies, terms first, at most 10.
    page_links: (url, text) pairs as s2_probe.parse_html gives, dicts with href/url and text, or plain URLs."""
    found = []
    for i, ln in enumerate(page_links or []):
        if isinstance(ln, dict):
            url, text = str(ln.get("href") or ln.get("url") or ""), str(ln.get("text") or "")
        elif isinstance(ln, (list, tuple)) and ln:
            url, text = str(ln[0]), str(ln[1]) if len(ln) > 1 else ""
        else:
            url, text = str(ln or ""), ""
        if not url.lower().startswith(("http://", "https://")):
            continue
        hay = f"{text} {urlsplit(url).path.replace('-', ' ').replace('_', ' ')}"
        ranks = [r for r, rx in enumerate(TERMS_LINK) if rx.search(hay)]
        if ranks:
            privacy = bool(re.search(r"privacy|cookie", hay, re.I)) and min(ranks) == len(TERMS_LINK) - 1
            found.append((min(ranks) + (10 if privacy else 0), i, url.split("#")[0]))
    found.sort()
    out = []
    for _, _, url in found:
        if url not in out:
            out.append(url)
    return out[:10]

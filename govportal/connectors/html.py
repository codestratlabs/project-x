"""Search pages (specs/html.json): the site's own search URL with the company name, read as text.

Many result pages repeat the query ("Results for Databricks"), so every search is paired with a control search for a
random word: the control page shows how often the page echoes any query (e). The company's page counts as data only
when its name appears more often than that (n > e); the record is the text around each mention. robots.txt is
respected (a disallowed page is not fetched: status "robots.txt"). Pages that build their results with JavaScript
show nothing to this connector: those websites are left to manual checks (see the note in sites.json).
"""
from __future__ import annotations

import json
import re
from html import unescape
from urllib.parse import urljoin

from . import Outcome, finish, record
from ..core import HERE, control_token, q

SPECS = json.loads((HERE / "specs" / "html.json").read_text(encoding="utf-8"))
TAGS = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<!--.*?-->", re.S | re.I)


def page_text(html: str) -> str:
    t = TAGS.sub(" ", html)
    t = re.sub(r"<input[^>]*>", " ", t, flags=re.I)              # the search box holds the query: not a mention
    t = re.sub(r"<[^>]+>", " ", t)
    t = unescape(t).replace("\xa0", " ").replace("\u2011", "-")      # &#xa0;, &amp; ... as the browser shows them
    return re.sub(r"\s+", " ", t)


ECHO_WIDTH = 30


def echo_contexts(control_text: str, tok: str) -> set:
    """Where the page repeats any query: the text just before each occurrence of the control word (the page title,
    "SEARCH RESULTS FOR:", the search box summary ...), digits taken out (result counts change)."""
    rx = re.compile(re.escape(tok), re.I)
    return {_window(control_text, m.start(), rx) for m in rx.finditer(control_text)} - {""}


def _window(text: str, start: int, rx) -> str:
    """The text just before a position, the query itself (or the company's name) written as <q> so that an earlier
    repeat of the query inside the window does not make two echoes look different; digits out."""
    seg = rx.sub("<q>", text[max(0, start - 3 * ECHO_WIDTH): start])
    return re.sub(r"\s+", " ", re.sub(r"\d", "", seg)).strip().lower()[-ECHO_WIDTH:]


FACET = re.compile(r"^[\w .,&'’-]{0,40}?\s*\((?!(?:19|20)\d\d\))\d{1,4}\)")


def page_junk(text: str, m, echoes: set, rx=None) -> str:
    """'echo' when the mention is the page repeating the query, 'facet' when it is a filter-list entry with a count
    ("Lungpacer Medical USA Inc. (7)"), '' for a real mention. rx: the company's name pattern."""
    if _window(text, m.start(), rx or re.compile(re.escape(m.group(0)), re.I)) in echoes:
        return "echo"
    if FACET.match(text[m.end(): m.end() + 48]):
        return "facet"
    return ""


def list_urls(spec: dict, term: str = "") -> list:
    """List pages: "url", "urls", or "paged": {"url": "...{page}...", "from": 0, "to": 38, "pad": 2}.
    {letter}: the first letter of the search term (indexes by initial, e.g. the USPTO weekly patentee index)."""
    if spec.get("paged"):
        p = spec["paged"]
        urls = [p["url"].replace("{page}", str(i).zfill(p.get("pad", 0))) for i in range(p["from"], p["to"] + 1)]
    else:
        urls = spec.get("urls") or [spec["url"]]
    letter = (term[:1] or "A").upper()
    return [u.replace("{letter}", letter) for u in urls]


def entries(spec: dict, page: str, url: str, rx) -> list:
    """The whole entries of a list page that name the company, for a page that marks them up ("entries" in the spec:
    "block" starts an entry, "item" a line under its heading, "id" the number of a line): the USPTO patentee index
    prints one owner with a line for each patent. One record per number, the line under the entry's own heading."""
    e, out = spec["entries"], []
    for block in re.split(e["block"], page)[1:]:
        head, *items = re.split(e["item"], block)
        in_head = rx.search(page_text(head))
        for part in items or [head]:
            text = page_text(part if part is head else f"{head} {part}").strip()
            m = in_head or rx.search(page_text(part))
            if not m:
                continue
            num, link = re.search(e["id"], part), re.search(r'href="([^"]+)"', part)
            out.append({"id": num.group(1) if num else "", "text": text, "name": m.group(0),
                        "link": urljoin(url, link.group(1)) if link else url})
    return out


def run_list(spec: dict, spec_id: str, ctx) -> Outcome:
    """A page that lists every record (a WARN notice table, a vendor list): read it, keep the mentions of the name.
    No query is sent, so there is no echo to discount."""
    http, co = ctx.http, ctx.company
    out, numbers = Outcome(""), {}
    for url in list_urls(spec, co.terms[0] if co.terms else ""):
        if not http.allowed(url):
            out.statuses.append(999)
            out.note = "robots.txt disallows a list page"
            continue
        r = http.request("GET", url, label=f"list {spec_id}")
        out.requests += 1
        out.statuses.append(r.status)
        out.first_url = out.first_url or url
        if not r.ok:
            continue
        if spec.get("entries"):
            for en in entries(spec, r.text, url, co.regex):
                out.returned += 1
                old = numbers.get(en["id"]) if en["id"] else None
                if old and "See--" not in old["title"]:
                    continue
                if old and "See--" in en["text"]:
                    continue
                rec = record(title=en["text"], rid=en["id"], match="list mention", matched=en["name"], link=en["link"],
                             source=spec.get("title", spec_id), url=url, raw={"id": en["id"], "entry": en["text"]})
                if old:                                # the same patent under its inventor, with its title: that one
                    out.records.remove(old)
                numbers[en["id"]] = rec
                out.records.append(rec)
            continue
        text = page_text(r.text)
        seen = set()
        for m in co.regex.finditer(text):
            a, b = max(0, m.start() - 200), min(len(text), m.end() + 200)
            snip = text[a:b].strip()
            if snip in seen:
                continue
            seen.add(snip)
            out.returned += 1
            out.records.append(record(title=snip, match="list mention", matched=m.group(0),
                                      source=spec.get("title", spec_id), url=url, link=url))
    if out.statuses and all(s == 999 for s in out.statuses):
        out.status = "robots.txt"
        return out
    return finish(out)


def run_spec(spec_id: str, ctx) -> Outcome:
    spec = SPECS[spec_id]
    if spec.get("list"):
        return run_list(spec, spec_id, ctx)
    http, co = ctx.http, ctx.company
    out = Outcome("")
    for tpl in spec.get("urls") or [spec["url"]]:                # several search pages (contracts, grants ...)
        search_one(tpl, spec, spec_id, http, co, out)
    return finish(out)


def search_one(tpl: str, spec: dict, spec_id: str, http, co, out: Outcome) -> None:
    probe = tpl.replace("{term}", q(co.terms[0]))
    if not http.allowed(probe):
        out.status, out.note, out.first_url = "robots.txt", "robots.txt disallows this search page", probe
        return
    tok = control_token()
    cr = http.request("GET", tpl.replace("{term}", q(tok)), label=f"html {spec_id} control", cache_ok=False)
    out.requests += 1
    out.statuses.append(cr.status)
    if not cr.ok:                      # without the control page an echo of the query cannot be told from results
        out.note = (out.note + "; " if out.note else "") + f"control search failed (HTTP {cr.status}): not read"
        return 
    ctext = page_text(cr.text)
    echo = len(re.findall(re.escape(tok), ctext, re.I))
    echoes = echo_contexts(ctext, tok)
    for term in co.terms:
        url = tpl.replace("{term}", q(term))
        r = http.request("GET", url, label=f"html {spec_id}")
        out.requests += 1
        out.statuses.append(r.status)
        out.first_url = out.first_url or url
        if not r.ok:
            continue
        text = page_text(r.text)
        hits = list(co.regex.finditer(text))
        out.returned += len(hits)
        real = [m for m in hits if not page_junk(text, m, echoes, co.regex)]   # the page's own echo and filter lists out
        if len(hits) > echo and real:
            for m in real[:50]:
                a, b = max(0, m.start() - 160), min(len(text), m.end() + 160)
                out.records.append(record(title=text[a:b].strip(), match="page mention", matched=m.group(0),
                                          source=spec.get("title", spec_id), url=url, link=url))
            out.note = f"{len(hits)} mentions on the result page; the page echoes a query {echo} time(s)"
        elif hits:
            out.note = f"only the echoed query ({len(hits)} mention(s), control page echoes {echo})"

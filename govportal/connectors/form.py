"""Search forms a script can replay (specs/form.json): many state registers are server-rendered forms (ASP.NET
WebForms and the like) with no GET URL. The connector reads the form page, keeps its hidden fields (__VIEWSTATE,
__EVENTVALIDATION, CSRF tokens), puts the company name in the search field, posts the form and reads the result page
as the html connector does (against a control search for a random word, so an echoed query is not data).

A spec:
  form_url   the page that holds the form
  form       which form: {"id": ...} | {"action_contains": ...} | {"index": n}  (default: the first form)
  fields     {"<input name>": "{term}", ...}   values to set (others keep the page's values)
  submit     {"<button name>": "<value>"}      the submit button, when the server needs it
  method     "post" (default) or "get"
Only read-only search forms belong here: never forms that register, file or change anything.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin

from . import Outcome, finish, record
from .html import echo_contexts, page_junk, page_text
from ..core import HERE, control_token

SPECS = json.loads((HERE / "specs" / "form.json").read_text(encoding="utf-8"))


class Forms(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self.cur, self.select = [], None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.cur = {"attrs": a, "fields": {}}
            self.forms.append(self.cur)
        elif self.cur is not None and tag == "input" and a.get("name"):
            t = (a.get("type") or "text").lower()
            if t in ("checkbox", "radio") and "checked" not in a:
                return
            if t in ("submit", "button", "image", "reset", "file"):
                return
            self.cur["fields"][a["name"]] = a.get("value") or ""
        elif self.cur is not None and tag == "select" and a.get("name"):
            self.select = a["name"]
            self.cur["fields"].setdefault(self.select, "")
        elif self.cur is not None and tag == "option" and self.select:
            if "selected" in a or not self.cur["fields"].get(self.select):
                self.cur["fields"][self.select] = a.get("value", "")
        elif self.cur is not None and tag == "textarea" and a.get("name"):
            self.cur["fields"][a["name"]] = ""

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None
        elif tag == "form":
            self.cur = None


def pick(forms: list, how: dict):
    if not forms:
        return None
    if "id" in how:
        return next((f for f in forms if f["attrs"].get("id") == how["id"]), None)
    if "action_contains" in how:
        return next((f for f in forms if how["action_contains"] in (f["attrs"].get("action") or "")), None)
    i = how.get("index", 0)
    return forms[i] if i < len(forms) else None


def submit(spec: dict, term: str, http, label: str):
    page = http.request("GET", spec["form_url"], label=f"{label} form page", cache_ok=False)
    if not page.ok:
        return page, None
    p = Forms()
    p.feed(page.text)
    f = pick(p.forms, spec.get("form", {}))
    if f is None:
        return page, "form not found on the page"
    data = dict(f["fields"])
    for k, v in spec.get("fields", {}).items():
        data[k] = v.replace("{term}", term)
    data.update(spec.get("submit", {}))
    action = urljoin(spec["form_url"], f["attrs"].get("action") or spec["form_url"])
    method = (spec.get("method") or f["attrs"].get("method") or "post").lower()
    if not http.allowed(action):                       # the URL the form posts to, not only the form page
        return page, "robots.txt disallows the form's action URL"
    if method == "get":
        r = http.request("GET", action + ("&" if "?" in action else "?") + urlencode(data), label=label, cache_ok=False)
    else:
        r = http.request("POST", action, form=data, label=label, cache_ok=False,
                         headers={"Referer": spec["form_url"], "Content-Type": "application/x-www-form-urlencoded"})
    return r, None


def run_spec(spec_id: str, ctx) -> Outcome:
    spec = SPECS[spec_id]
    http, co = ctx.http, ctx.company
    out = Outcome("", first_url=spec["form_url"])
    if not http.allowed(spec["form_url"]):
        out.status, out.note = "robots.txt", "robots.txt disallows the search page"
        return out
    tok = control_token()
    cr, err = submit(spec, tok, http, f"form {spec_id} control")
    out.requests += 2
    out.statuses.append(cr.status)
    if err:
        out.status, out.note = ("robots.txt" if err.startswith("robots.txt") else "error"), err
        return out
    if not cr.ok:                      # without the control page an echo of the query cannot be told from results
        out.note = (out.note + "; " if out.note else "") + f"control search failed (HTTP {cr.status}): not read"
        return finish(out)
    ctext = page_text(cr.text)
    echo = len(re.findall(re.escape(tok), ctext, re.I))
    echoes = echo_contexts(ctext, tok)
    for term in co.terms:
        r, err = submit(spec, term, http, f"form {spec_id}")
        out.requests += 2
        out.statuses.append(r.status)
        if err or not r.ok:
            continue
        text = page_text(r.text)
        hits = list(co.regex.finditer(text))
        out.returned += len(hits)
        real = [m for m in hits if not page_junk(text, m, echoes, co.regex)]   # the page's own echo and filter lists out
        if len(hits) > echo and real:
            for m in real[:50]:
                a, b = max(0, m.start() - 160), min(len(text), m.end() + 160)
                out.records.append(record(title=text[a:b].strip(), match="page mention", matched=m.group(0),
                                          source=spec.get("title", spec_id), url=spec["form_url"], link=spec["form_url"]))
            out.note = f"{len(hits)} mentions on the result page; the page echoes a query {echo} time(s)"
    return finish(out)

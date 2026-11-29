#!/usr/bin/env python3
"""Where to look in the filing for each verified row: the page (counted from the filing's own page breaks, or the PDF
page) and the exact text to search for (Ctrl+F) - a number as printed in that row, unique enough to land on it.

    python locate.py <company>      -> out/<co>/evidence/locator.csv  (id, page, search_text, where)
"""
from __future__ import annotations

import collections
import csv
import html
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # pipeline/: paths.py, pages.py
import paths as px  # noqa: E402

csv.field_size_limit(10**9)
co = sys.argv[1]
HERE = Path(__file__).parent
ev = px.OUT / co / "evidence"
E = {r["evidence_id"]: r for r in csv.DictReader(open(ev / "evidence_rows.csv", encoding="utf-8"))}
H = list(csv.DictReader(open(ev / "holdings_from_evidence.csv", encoding="utf-8")))
F = list(csv.DictReader(open(ev / "facts_from_evidence.csv", encoding="utf-8")))
P = collections.defaultdict(list)
for p in csv.DictReader(open(ev / "prose_sentences.csv", encoding="utf-8")):
    P[p["accession"]].append(p)
local, by_url = collections.defaultdict(list), {}
for man in sorted(px.DUMPS.glob(f"{co}*_manifest.csv")):
    f = man.name.replace("_manifest.csv", "")
    for r in csv.DictReader(open(man, encoding="utf-8")):
        local[r["accession"]].append(px.DUMPS / f / r["file"])
        by_url[r["sec_url"]] = px.DUMPS / f / r["file"]   # an accession holds several files (a 10-Q and its exhibits)
from pages import BREAK, FOOT, breaks_of, page_at, txt   # noqa: E402,F401
import textlink   # noqa: E402   (EC-36: links checked against the page's blocks)
import fragments as FR   # noqa: E402  link text that lands on its own row (checked against the whole filing)


def printed_number(raw: str, vals: list) -> str:
    """The longest number printed in the row that equals one of the row's values (as printed, with commas)."""
    one = "|" not in raw          # EC-32: a row read from a text layout is one block: its link prefix is the text before the number in the row,
    cells = [m[0] for m in re.finditer(r"\(?\$?\s*\d[\d,]*(?:\.\d+)?\s*\)?", raw)  # so a footnote mark '(4)' or a piece of a date '9/14/23' is never taken
             if not one or (not re.fullmatch(r"\(\s*\d{1,2}\s*\)", m[0].strip())        # for its number; a table row keeps its cells as they were
                            and raw[m.start() - 1:m.start()] != "/" and not raw[m.end():m.end() + 1] == "/")]
    best = ""
    for c in cells:
        n = re.sub(r"[^\d.]", "", c)
        try:
            v = float(n)
        except ValueError:
            continue
        if any(abs(abs(x) - v) < 0.6 for x in vals if x is not None) and len(c.strip()) > len(best):
            best = c.strip(" ()$")
    if len(best) < 5:                                  # a short number repeats: take the longest number in the row
        longest = max((c.strip(" ()$") for c in cells), key=len, default="")
        best = longest if len(longest) > len(best) else best
    return best


rows = {}
need = collections.defaultdict(list)
for h in H:
    need[E[h["evidence_id"]]["accession"]].append(("h", h))
for f in F:
    need[f["accession"]].append(("f", f))
held = {h["evidence_id"] for h in H}
for r in E.values():                                   # every other evidence row too: held back, repeated, not a position
    if r["evidence_id"] not in held:
        need[r["accession"]].append(("h", {"evidence_id": r["evidence_id"]}))
for acc_, ps in P.items():                             # and every sentence that names the company
    for p_ in ps:
        need[acc_].append(("p", p_))
import json
NAME = re.compile(json.loads(px.config_path(co).read_text(encoding="utf-8"))["company"]["name_regex"], re.I)


def prefix_of(raw: str, needle: str) -> str:
    """The text printed just before the search text in the same cell, so a link lands on this row even when the number
    appears elsewhere in the filing. Only the same cell: a browser matches a prefix only inside the block that holds the
    text, so the end of the cell before would make the link fail."""
    cells = [c.strip() for c in raw.split("|")]
    for c in cells:
        if needle and needle in c:
            before = c[:c.find(needle)].strip(" $(")
            return " ".join(before.split()[-3:]) if before else ""
    return ""


def cell_prefix(raw: str, prefix: str, text: str) -> str:
    """The prefix the workbook puts into a row's link (findings_excel.cell_prefix): only when it sits in the same cell."""
    return prefix if prefix and any(prefix in c and text in c and c.find(prefix) < c.find(text) for c in raw.split("|")) else ""


def link_of(r: dict) -> dict:
    """The locator columns of a row's checked link (fragments.own_link); search_text and prefix stay as they are."""
    return {"link_mode": r["mode"], "link_start": r["start"], "link_end": r["end"], "link_check": r["check"]}


def name_candidates(text: str) -> list:
    """Words around the company name as printed, longest first. The word that holds the name is kept whole: a name inside a
    longer word ('GalaxyPlusFundHorizon3FeederFund577LLCMember') is never split by added spaces."""
    m = NAME.search(text)
    if not m:
        return [text[:40]]
    s = text.rfind(" ", 0, m.start()) + 1
    e = text.find(" ", m.end())
    e = len(text) if e < 0 else e
    a, word, b = text[:s].split(), text[s:e], text[e:].split()
    out = []
    for na, nb in ((3, 2), (2, 1), (1, 1), (0, 1), (1, 0), (0, 0)):
        c = " ".join((a[-na:] if na else []) + [word] + b[:nb]).strip(" ,;:")
        if c and c not in out:
            out.append(c)
    return out


def name_words(text: str) -> str:
    """A few words around the company name, as printed, to search for."""
    return name_candidates(text)[0]


HIDDEN = re.compile(r"(?is)<ix:header\b.*?</ix:header>|<head\b.*?</head>|<(script|style)\b.*?</\1>")
VBLOCK = re.compile(r"<(?:/?(?:p|div|tr|td|th|li|h[1-6]|table|center|section|blockquote|pre)\b[^>]*|br\s*/?)>", re.I)


def blocks_of(t: str) -> list:
    """The text of each block a browser shows (paragraph, table cell, line), hidden XBRL data left out. A link highlights
    its text only when the text is printed inside one of these blocks."""
    out = []
    for part in VBLOCK.sub("\x00", HIDDEN.sub(" ", t)).split("\x00"):
        s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", part)).replace("\xa0", " ").replace("\u200b", "")).strip()
        if s:
            out.append(s)
    return out


def fit(cands: list, blocks: list) -> str:
    """The first candidate printed inside one block, so a browser can highlight it; '' (the link just opens the filing) when none is."""
    for c in cands:
        c = re.sub(r"\s+", " ", c or "").strip()
        if c and any(c in b for b in blocks):
            return c
    return ""
def tblocks(cache: dict, t: str) -> list:
    """textlink's blocks of the file text t, once per file (a row can come from an exhibit, not the first file)."""
    k = ("tblocks", id(t))
    if cache.get(k) is None:
        cache[k] = textlink.blocks(t)
    return cache[k]


def pick(cache: dict, t: str, tries: list, by_name: list = ()):
    """EC-36/EC-38: the link chosen on the page. tries = [(html position, number as printed)], tried in order; by_name =
    [(html position, printed name)] when no number lands. (directive, verdict) of the first that lands on the row, else
    the best one found (verdict says so), else None."""
    B, best = tblocks(cache, t), None
    for pos, num in tries:
        tg = textlink.target(B, pos, num, NAME) if num else None
        if tg:
            got = textlink.choose(B, tg)
            if got[3] == "lands on the row":
                return textlink.directive(*got[:3]), got[3]
            best = best or got
    for pos, num in tries:                                    # EC-38: another cell of the row
        tg = textlink.target(B, pos, num, NAME) if num else None
        if tg:
            got = textlink.choose_in_row(B, tg[0], NAME)
            if got:
                return textlink.directive(*got[:3]), got[3]
            break
    for pos, name in by_name:
        tg = textlink.target_text(B, pos, name)
        if tg:
            got = textlink.choose(B, tg)
            if got[3] == "lands on the row":
                return textlink.directive(*got[:3]), got[3]
            best = best or got
    return (textlink.directive(*best[:3]), best[3]) if best else None


import os
ONLY = os.environ.get("LOCATE_ONLY_URLS")       # a batch: only these filings are located again, the rest of locator.csv is kept
if ONLY:
    want = {l.strip() for l in open(ONLY) if l.strip()}
    keep_acc = {r["accession"] for r in E.values() if r["url"].split("#")[0] in want} | {p_["accession"] for ps in P.values() for p_ in ps if p_["url"].split("#")[0] in want}
    need = {a: v for a, v in need.items() if a in keep_acc}
    print("LOCATE_ONLY_URLS:", len(want), "filings,", len(need), "accessions", flush=True)


def own_html(url: str, paths: list, by_url: dict):
    """The HTML file a row was read from (its url). Its position, table row and sentence are in that file, not in the
    accession's first one (an exhibit's signature block is not in the 10-Q). The accession's first HTML file when no
    manifest names the url; None when the row's own file is not HTML."""
    p = by_url.get(url)
    if p is None or not p.exists():
        return next((x for x in paths if x.suffix.lower() in (".htm", ".html")), None)
    return p if p.suffix.lower() in (".htm", ".html") else None
for n, (acc, items) in enumerate(sorted(need.items())):
    paths = [p for p in local.get(acc, []) if p.exists()]
    cache = {}                                         # this accession's files, each read once

    def text_of(p):
        if p not in cache:
            t = re.sub(r"</?(?:table|tr|td|th)\b", lambda x: x[0].lower(), p.read_text(encoding="utf-8", errors="ignore"), flags=re.I)
            cache[p] = (t, breaks_of(t))
            cache["plain", p] = txt(t)
            cache["blocks", p] = blocks_of(t)
        cache["plain"], cache["blocks"] = cache["plain", p], cache["blocks", p]   # the file of the row being placed
        return cache[p]

    def page_of(p):
        t_, _ = text_of(p)
        if cache.get(("page", p)) is None:
            cache["page", p] = FR.Page(t_)
        return cache["page", p]
    for kind, it in items:
        if kind == "h":
            e = E[it["evidence_id"]]
            vals = [float(x) for x in (e["qty"], e["cost"], e["value"], e["commitment"]) if x]
            res = {"id": it["evidence_id"], "page": "", "search_text": "", "where": ""}
            if e["method"] == "pdf line":
                res.update(page=e["table"].replace("page ", ""), search_text=printed_number(e["raw"], vals), where="PDF page")
            elif e["method"] == "N-CEN XML":
                res.update(page="-", search_text="principalTransaction", where="XML section principalTransactions")
            else:
                p = own_html(e["url"], paths, by_url)
                if p:
                    t, br = text_of(p)
                    if e["method"] == "iXBRL tag":
                        m = re.search(rf'<ix:nonFraction[^>]*contextRef="{re.escape(e["table"])}"[^>]*name="[^"]*FairValue[^"]*"[^>]*>(.*?)</ix:nonFraction>|'
                                      rf'<ix:nonFraction[^>]*name="[^"]*FairValue[^"]*"[^>]*contextRef="{re.escape(e["table"])}"[^>]*>(.*?)</ix:nonFraction>', t, re.S)
                        m = m or re.search(rf'<ix:nonFraction[^>]*contextRef="{re.escape(e["table"])}"[^>]*>(.*?)</ix:nonFraction>', t, re.S)
                        if m:
                            res.update(page=page_at(t, br, m.start()), search_text=txt(m[1] or m[2] or ""), where="schedule of investments row (iXBRL)")
                            res.update(link_of(FR.own_link(page_of(p), ("pos", m.start()), res["search_text"], res.get("prefix", ""))))
                            # EC-38: the row's tagged amounts at their own places in the page (fair value, cost, principal,
                            # then the rest), each tried as the link's number
                            tags = [(x.start(), x[1], txt(x[2])) for x in re.finditer(
                                rf'<ix:nonFraction(?=[^>]*contextRef="{re.escape(e["table"])}")[^>]*name="([^"]*)"[^>]*>(.*?)</ix:nonFraction>', t, re.S)]
                            rank = lambda nm: next((k for k, w in enumerate(("FairValue", "AtCost", "Principal")) if w in nm), 3)   # noqa: E731
                            tags = [(q, v.strip(" ()$")) for q, nm, v in sorted(tags, key=lambda x: (rank(x[1]), x[0])) if re.search(r"\d", v)]
                            got = pick(cache, t, tags)
                            if got:
                                res.update(directive=got[0], directive_check=got[1])
                    else:
                        pos = int(e["table"]) if e["method"] == "table" else int(e["row"])
                        flat = e["raw"].replace(" | ", " ") if e["method"] == "text layout" and e["table"] == "text" else e["raw"]   # EC-37: a text-layout row now has cells; read it as before
                        st = printed_number(flat, vals) if vals else ""
                        name = (e.get("name") or e["raw"].split("|")[0]).strip()
                        head = re.split(r"\s*\([a-z0-9]{1,3}\)|[*†‡#]", name)[0].strip()      # the name as printed, up to a footnote mark
                        cut = lambda s: s[:50].rsplit(" ", 1)[0] if len(s) > 50 else s      # noqa: E731
                        st = fit([st, cut(head), cut(name), head, name], cache["blocks"])    # a row without an amount: its printed name
                        res.update(page=page_at(t, br, pos), search_text=st, prefix=prefix_of(flat, st) if vals else "",
                                   where=f"table row {int(str(e['row']).split('-')[0]) + 1}" if e["method"] == "table" else "text block")
                        own = ("pos", pos)
                        if e["method"] == "table":                       # the row itself, as evidence_tables.from_table counts rows
                            z_ = t.find("</table>", pos)
                            trs_ = list(re.finditer(r"<tr\b[^>]*>(.*?)</tr>", t[pos:z_] if z_ > pos else "", re.S | re.I))
                            r_ = int(str(e["row"]).split("-")[0])
                            own = ("row", pos + trs_[r_].start(), pos + trs_[r_].end()) if r_ < len(trs_) else None
                        if own:
                            res.update(link_of(FR.own_link(page_of(p), own, res["search_text"], cell_prefix(e["raw"], res.get("prefix", ""), res["search_text"]))))
                        if vals and re.fullmatch(r"[\d,.]+", st or ""):
                            # EC-36: the link is chosen on the page itself: the shortest prefix/text/suffix whose first place
                            # in the page (the place a browser scrolls to) is this row's number
                            # the row's amounts first (as printed, equal to a value of the row), then the search number
                            amts = sorted({c.strip(" ()$") for c in re.findall(r"\(?\$?\s*\d[\d,]*(?:\.\d+)?\s*\)?", e["raw"])
                                           if re.sub(r"[^\d.]", "", c) and any(abs(abs(x) - float(re.sub(r"[^\d.]", "", c))) < 0.6 for x in vals)
                                           and re.sub(r"[^\d.]", "", c).count(".") <= 1}, key=lambda a: (-len(a), a))   # longest first; equal length in a fixed order, so every run picks the same link
                            got = None
                            for num in ([st] if st in amts else []) + [a for a in amts if a != st] + ([] if st in amts else [st]):
                                tg = textlink.target(tblocks(cache, t), pos, num, NAME)
                                if tg:
                                    got = textlink.choose(tblocks(cache, t), tg)
                                    if got[3] == "lands on the row":
                                        break
                            tg = got
                            if tg:
                                p_, t_, s_, v_ = got
                                res.update(directive=textlink.directive(p_, t_, s_), directive_check=v_)
                            else:
                                res.update(directive_check="row's number not found as a word after the row: link by the cell rule, not checked")
                        if res.get("directive_check") != "lands on the row" and e["method"] in ("table", "text layout"):
                            # EC-38: a row without an amount, or whose amount did not land: every number printed in the row's
                            # cells after the name (longest first), then the printed name
                            cells = [c.strip() for c in flat.split("|")][1:] if "|" in flat else []
                            nums = sorted({c.strip(" ()$") for x in cells for c in re.findall(r"\(?\$?\d[\d,]*(?:\.\d+)?\)?", x)
                                           if not re.fullmatch(r"\(\d{1,2}\)", c) and not re.search(r"\d/\d", x)}, key=lambda a: (-len(a), a))
                            got = pick(cache, t, [(pos, a) for a in nums], [(pos, x) for x in dict.fromkeys([head, cut(name), name]) if x])
                            if got and (got[1] == "lands on the row" or not res.get("directive")):
                                res.update(directive=got[0], directive_check=got[1])
            res["times_in_filing"] = cache.get("plain", "").count(res["search_text"]) if res["search_text"] and cache.get("plain") else ""
            rows[it["evidence_id"]] = res
        elif kind == "p":
            snt = re.sub(r'^[^<>]{0,80}?"\s*>\s*', "", it["sentence"])
            res = {"id": f"S{acc}:{it['pos']}", "page": "", "search_text": name_words(snt), "where": "sentence"}
            if str(it["pos"]).startswith("page"):
                res["page"] = it["pos"].replace("page ", "")
            else:
                p = own_html(it["url"], paths, by_url)
                if p and str(it["pos"]).isdigit():
                    t, br = text_of(p)
                    res["page"] = page_at(t, br, int(it["pos"]))
                    res["search_text"] = fit(name_candidates(snt), cache["blocks"])   # '' for hidden XBRL data: the link opens the filing
                    res.update(link_of(FR.own_link(page_of(p), ("pos", int(it["pos"])), res["search_text"], "")))
            res["times_in_filing"] = cache.get("plain", "").count(res["search_text"]) if res["search_text"] and cache.get("plain") else ""
            rows[res["id"]] = res
        else:
            res = {"id": it["fact_id"], "page": "", "search_text": it["printed"].strip(), "where": "sentence"}
            if it["metric"] == "fund_transaction":
                res.update(page="-", search_text="principalTransaction", where="XML section principalTransactions")
            else:
                p_ = next((x for x in P.get(acc, []) if x["sentence"][:200] in it["sentence"] or it["sentence"][:200] in x["sentence"]), None)
                p = own_html(p_["url"], paths, by_url) if p_ else None
                if p_ and p and str(p_["pos"]).isdigit():
                    t, br = text_of(p)
                    res["page"] = page_at(t, br, int(p_["pos"]))
                elif p_ and str(p_["pos"]).startswith("page"):
                    res["page"] = p_["pos"].replace("page ", "")
            res["times_in_filing"] = cache.get("plain", "").count(res["search_text"]) if res["search_text"] and cache.get("plain") else ""
            rows[it["fact_id"]] = res
    if n % 200 == 0:
        print("filings", n, "of", len(need), flush=True)
if ONLY:
    old_rows = {r["id"]: r for r in csv.DictReader(open(ev / "locator.csv", encoding="utf-8"))}
    old_rows.update(rows)
    rows = old_rows
with open(ev / "locator.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, ["id", "page", "search_text", "prefix", "times_in_filing", "where", "directive", "directive_check", "link_mode", "link_start", "link_end", "link_check"], extrasaction="ignore")
    w.writeheader()
    w.writerows(rows.values())
print("link check (fragments.py):", collections.Counter(r.get("link_check", "") for r in rows.values()).most_common())
print("link check (textlink directive):", collections.Counter(r.get("directive_check", "") for r in rows.values()).most_common())
print(len(rows), "rows located;", sum(1 for r in rows.values() if r["page"]), "with a page;", sum(1 for r in rows.values() if r["search_text"]), "with search text")

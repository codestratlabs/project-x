#!/usr/bin/env python3
"""Read every number by rule, with no model: iXBRL tags, then HTML tables by their printed column headers, then fixed text layouts.
One row per source cell group. Every row keeps the filing, table, row, printed header, printed unit and raw cells. A row that cannot be tied to a column and a unit goes to review, never into evidence.

    python evidence_tables.py databricks --folders databricks databricks_ncsr databricks_delta
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import hashlib
import html
import json
import multiprocessing as mp
import re
import sys
from pathlib import Path

csv.field_size_limit(10**8)
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # pipeline/: paths.py, pages.py
import paths as px  # noqa: E402
import second_reader as L2      # noqa: E402  the second table reader (its own table and date rules)
import prose_reader as PR        # noqa: E402  is_sentence: running text vs a table row
import tree_reader as TR         # noqa: E402  tables as a browser builds them (lxml)
import layout_reader as LR      # noqa: E402  filings made of absolutely placed text boxes (HTML converted from PDF)
import prose_reader as PR        # noqa: E402  its paragraph blocks: a sentence is listed once per paragraph, not once per filing
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
COL = [("text", r"\btype\b"), ("date", r"\bdate\b|\bacquired\b"), ("pct", r"%|percent"), ("per_share", r"per\s+share|per\s+unit"), ("unrealized", r"unrealized|appreciation|depreciation"),
       ("foot", r"footnote"), ("qty", r"units?\s*/\s*commitment"), ("total", r"^\s*total\b(?![^|]*\b(?:undrawn|unfunded)\b)[^|]*\bcommitments?\b"), ("funded", r"(?<!un)funded\s+commitment|(?<!un)drawn\s+commitments?|\bless\s*:?\s*drawn\b"), ("commitment", r"unfunded|commitment|undrawn"), ("qty", r"\bpar\s+values?\b|\bprincipal\s+amount\b"), ("value", r"\b(fair|market)?\s*value\b|\bFV\b"), ("cost", r"\bcost\b"), ("qty", r"\bshares\b|\bprincipal\b|\bpar\b|\bunits\b|\bquantity\b|\bface\b|\bnumber of\b"), ("date", r"\bdate\b|\bacquired\b"), ("pct", r"%|percent")]
HEAD_UNIT = re.compile(r"\(?\$?\s*000[’'`]?s?\)?|thousands|millions|\$\s?m\b", re.I)
PAGE_UNIT = re.compile(r"(?:\bin\s|\$\s|expressed in\s|amounts?\s|value\s|cost\s)[^.<]{0,40}?(thousands|millions|\$\s?000[’'`]?s?)\b", re.I)
LEADER = re.compile(r"(?:\.\s?){4,}")             # dot leaders joining a PDF table's label to its numbers ("Zenith ...... 1992")
NUMBER = re.compile(r"^[-−–]?\s*\(?\$?\s*\(?\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*\)?\s*[*†‡#]*\s*(?:\([a-z0-9]{1,3}\)\s*,?\s*)*[a-z]{0,1}$")


def text(x: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x)).replace("\xa0", " ").replace("​", " ").replace("‌", "")).strip()


def grid(tr: str) -> list:
    """Cells of a row with their column position, colspans expanded."""
    res, col = [], 0
    for attrs, body in re.findall(r"<t[dh]\b([^>]*)>(.*?)</t[dh]>", tr, re.S | re.I):
        m = re.search(r"colspan\s*=\s*[\"']?(\d+)", attrs, re.I)
        span = int(m[1]) if m else 1
        t = text(body)
        if t:
            res.append((col, col + span - 1, t))
        col += span
    return res


def header_of(rows: list) -> list:
    """The printed header cells of a table, or nothing (rows: the cells of each row above the company's row, see grid).
    A header row names a value or a cost column and holds no large number. Only a table with no such row may take a row
    that names a commitment column (an unfunded-commitments table prints its own header: "Total commitments | Less: drawn
    | Total undrawn")."""
    for words in (r"\bvalue\b|\bcost\b", r"\bcommitments?\b|\bundrawn\b|\bunfunded\b"):
        for g in rows[:30]:
            if g is None:                              # a hidden row (tree reader)
                continue
            joined = " ".join(c[2] for c in g)
            if g and len(joined) < 240 and re.search(words, joined, re.I) and not re.search(r"\d,\d{3}", joined):
                return g
    return []


def col_of(label: str):
    for name, rx in COL:
        if re.search(rx, label, re.I):
            return name
    return None


def unit_of(label: str):
    if re.search(r"million|\$\s?m\b", label, re.I):
        return 1e6, label
    if re.search(r"\b000|thousand", label, re.I):
        return 1e3, label
    return None, ""


def page_unit(t: str, pos: int):
    """The nearest unit statement above the table, back to the start of its schedule."""
    z = t[max(0, pos - 60000):pos]
    h = max((m.start() for m in re.finditer(r"schedules? of investments|portfolio of investments|statements? of investments", z, re.I)), default=0)
    sl = text(z[max(0, h - 1500):])
    hits = list(PAGE_UNIT.finditer(sl))
    if not hits:
        return None, ""
    m = hits[-1]
    return (1e6 if "million" in m[1].lower() else 1e3), sl[max(0, m.start() - 20):m.end() + 10]


DATE = re.compile(MONTH + r"\s+\d{1,2},\s+\d{4}|\b\d{1,2}/\d{1,2}/\d{4}\b", re.I)
SCHED = re.compile(r"(?:schedules?|statements?|portfolio|summary)\s+of\s+investments|investment\s+portfolio|portfolio\s+holdings|"
                   r"restricted\s+securities|unfunded\s+(?:loan\s+)?commitments", re.I)


def anchors(t: str) -> list:
    """Dated headings of the holdings tables in a filing: (position, date). A row takes the nearest one above it, so a 10-Q
    that prints this quarter's schedule and last year-end's schedule gives each row its own date. Only headings count: the
    date must sit right after (or right before) the words, and a sentence that refers to the schedule ("see the Statement
    of Investments") is not a heading."""
    out = []
    for m in SCHED.finditer(t):
        if re.match(r"restricted|unfunded", m[0], re.I):      # notes inside a schedule: their dates are purchase or expiry dates
            continue
        before, after = text(t[max(0, m.start() - 700):m.start()]), text(t[m.start():m.start() + 1200])
        if re.search(r"\b(see|in|the|of|our|and|to|from|with|per)\s*$", before[-12:], re.I):
            continue
        a = DATE.search(after[:170])
        head = (before[-160:] + " " + after[:170]).strip()
        if a and not re.search(r"\.\s", after[:a.start()]):
            out.append((m.start(), a[0], head))
            continue
        b = list(DATE.finditer(before[-110:]))
        seg = before[-110:][b[-1].end():] if b else ""
        around = before[-110:][max(0, b[-1].start() - 40):] if b else ""
        if b and len(seg.split()) <= 8 and not re.search(r"[a-z]\.\s", seg) and not re.search(r"\b(prior|until|since|was|were|is|are|by|for|from|after|before|through)\b", around, re.I):
            out.append((m.start(), b[-1][0], head))
    return out


def period(t: str, form: str) -> str:
    """The period a fund shareholder report covers ("Date of reporting period: June 30, 2025"). Used only for N-CSR and
    N-CSRS, which hold one schedule per fund at that date; other forms can hold schedules at two dates."""
    if not form.upper().startswith("N-CSR"):
        return ""
    tags = set(re.findall(r'name="dei:DocumentPeriodEndDate"[^>]*>\s*(?:<[^>]+>\s*)*([^<]{6,30}?)\s*<', t[:3000000]))
    tags = {x.strip() for x in tags if DATE.fullmatch(x.strip()) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", x.strip())}
    if len(tags) == 1:
        return tags.pop()                                     # the filing's own tag for the period
    z = text(t[:600000])
    m = re.search(r"date of reporting period\W{0,20}(.{0,160})", z, re.I)
    if not m:
        return ""
    import datetime as dt
    seg = re.split(r"\bItem\s+1\b", m[1], flags=re.I)[0]
    ds = {}
    for d in DATE.finditer(seg):
        x = " ".join(d[0].split()).title()
        for fmt in ("%B %d, %Y", "%m/%d/%Y"):
            try:
                ds.setdefault(dt.datetime.strptime(x, fmt).date(), d[0])
            except ValueError:
                pass
    return next(iter(ds.values())) if len(ds) == 1 else ""      # one date, however many ways it is written


def doc_period(t: str) -> str:
    """The period the filing reports on, from its own iXBRL cover tag (dei:DocumentPeriodEndDate), as written; "" when the
    filing has no such tag or gives more than one. The date of a sentence's filing, not of a table near it. The tag can
    hold other tags ("March 31, <ix:nonNumeric ...>2024</ix:nonNumeric>"), so its whole element is read."""
    tags = set()
    for m in re.finditer(r'<ix:nonNumeric\b[^>]*name="dei:DocumentPeriodEndDate"[^>]*>', t, re.I):
        depth, k = 1, m.end()
        for x in re.finditer(r"<(/?)ix:nonNumeric\b[^>]*>", t[m.end():m.end() + 3000], re.I):
            depth += -1 if x[1] else 1
            if depth == 0:
                k = m.end() + x.start()
                break
        else:
            continue
        tags.add(" ".join(html.unescape(re.sub(r"<[^>]*>", "", t[m.end():k])).split()))
    tags = {x for x in tags if DATE.fullmatch(x) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", x)}
    return tags.pop() if len(tags) == 1 else ""


ASOF = re.compile(r"\bas\s+(?:of|at)\s+(" + MONTH + r"\s+\d{1,2},\s*(?:19|20)\d{2})", re.I)
TEXT_BREAK = re.compile(r"</?(?:p|div|h[1-6]|li|ul|ol|center|blockquote)\b[^>]*>|<br\s*/?>", re.I)
PAGE_FURNITURE = re.compile(r"(?:page\s+)?(?:[A-Z]{1,2}\s?-\s?)?\d{1,4}|table\s+of\s+contents|index", re.I)


def printed_table_date(t: str, a: int, pos: int) -> str:
    """The one date the filing prints for a whole table as "as of <date>": in the table's own header rows (the rows above
    the name's row, before the first row with a number), or in the text right above the table: the line just above it
    when it is a heading ("Allocation as of March 31, 2023 (expressed as ...)") or a lead-in ending in ':' ("As of March
    31, 2023, the allocation ... was as follows:"), and a lead-in just above that heading. "" unless exactly one such date
    is printed there and no other year: "as of March 31, 2024 and 2023" names two periods. Shown only for rows with no
    other date; it never replaces or feeds the date a holding is checked against."""
    texts = []
    row_at = t.rfind("<tr", a, pos)
    for tr in re.findall(r"<tr\b.*?</tr>", t[a:row_at] if row_at > a else "", re.I | re.S)[:6]:
        cells = [text(c) for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", tr, re.I | re.S)]
        if any(re.fullmatch(r"[$(]*[-−–]?\d[\d,.]*\s*%?\)?", c) for c in cells if c):
            break                                                # the first data row: the header ends above it
        texts.append(" ".join(c for c in cells if c))
    prev_end = t.rfind("</table", 0, a)
    blocks = [text(x) for x in TEXT_BREAK.split(t[max(prev_end, a - 6000, 0):a])]
    blocks = [x for x in blocks if x and not PAGE_FURNITURE.fullmatch(x)]
    for k, x in enumerate(reversed(blocks[-2:])):
        if x.endswith(":") or (k == 0 and len(x) <= 200):
            texts.append(x)
        else:
            break                                                # not a heading or lead-in: the table has none
    dates = {norm_any(d) for s in texts for d in ASOF.findall(s)}
    years = {y for s in texts for y in re.findall(r"\b(?:19|20)\d{2}\b", s)}
    if len(dates) == 1:
        d = dates.pop()
        if d and years == {d[-4:]}:
            return d
    return ""


def as_of(anch: list, per: str, pos: int) -> tuple:
    """(date, where the date came from, the heading text of the table the row sits in)."""
    best = [(d, h) for p, d, h in anch if p < pos]
    if best:
        return best[-1][0], "heading of the holdings table", best[-1][1]
    if per:
        return per, "reporting period on the cover of the N-CSR", ""
    return "", "no date found", ""


def from_ixbrl(t: str, key: str) -> list:
    ctx = {}
    for cid, b in re.findall(r'<xbrli:context id="([^"]+)">(.*?)</xbrli:context>', t, re.S):
        m = re.search(r"InvestmentIdentifierAxis\.domain>(.*?)</", b, re.S)
        if m and re.search(key, m[1], re.I):
            inst = re.search(r"<xbrli:instant>(.*?)<", b)
            if inst:
                ctx[cid] = (html.unescape(m[1]), inst[1])
    rows: dict = {}
    for attrs, val in re.findall(r"<ix:nonFraction([^>]*)>(.*?)</ix:nonFraction>", t, re.S) if ctx else []:
        c = re.search(r'contextRef="([^"]+)"', attrs)
        if not c or c[1] not in ctx:
            continue
        nm = re.search(r'name="([^"]+)"', attrs)[1].split(":")[-1]
        sc = re.search(r'scale="(-?\d+)"', attrs)
        raw = re.sub(r"<[^>]+>", "", val).replace(",", "").strip()
        sign = -1 if re.search(r'sign="-"', attrs) else 1                       # iXBRL prints the absolute value; the sign is an attribute
        if re.fullmatch(r"\d*\.?\d+", raw):
            rows.setdefault(c[1], {"name": ctx[c[1]][0], "date": ctx[c[1]][1]})[nm] = sign * float(raw) * 10 ** int(sc[1] if sc else 0)
    out = []
    for cid, r in rows.items():
        q, cs, v = r.get("InvestmentOwnedBalancePrincipalAmount") or r.get("InvestmentOwnedBalanceShares"), r.get("InvestmentOwnedAtCost"), r.get("InvestmentOwnedAtFairValue")
        if q or cs or v:
            out.append(dict(method="iXBRL tag", name=r["name"][:120], qty=q, cost=cs, value=v, date=r["date"], header="iXBRL concepts", unit="scale attribute of the tag", unit_factor=1, raw=json.dumps({k: v_ for k, v_ in r.items() if k not in ("name", "date")})[:3000], table=cid, row="", problem=""))
    return out


def regex_rows(t: str, m, key: str):
    """The regular-expression reading of the table around a mention: (table start, cells of each row, row index), or None.
    Kept as the cross-check of the tree reader (tree_reader.py)."""
    a = t.rfind("<table", 0, m.start())
    z = t.find("</table>", m.end())
    if a < 0 or z < 0 or t.rfind("</table>", a, m.start()) >= 0 or z - a > 2000000:
        return None
    s = t[a:z]
    trs = re.findall(r"<tr\b[^>]*>(.*?)</tr>", s, re.S | re.I)
    row = next((i for i, tr in enumerate(trs) if key_in(tr, key) and t[a:m.start()].count("<tr") - 1 == i or False), None)
    if row is None:
        row = sum(1 for _ in re.finditer(r"<tr\b", t[a:m.start()], re.I)) - 1
    if row < 0 or row >= len(trs):
        return None
    rows = [grid(tr) for tr in trs[:min(row, 30)]] + [[]] * max(0, row - 30) + [grid(tr) for tr in trs[row:row + 2]]
    return a, rows, row


def tree_rows(t: str, m, key: str, tree):
    """The tree reading (lxml) of the table around a mention, in the same shape as regex_rows. The row index given back is
    counted the way the later steps count it (the n-th '<tr' of the table in the raw text), so written_proof and
    validate_all, which read the row again by that count, stay an independent check of this reading."""
    if z_too_big(t, m):
        return None
    got = tree.rows_at(m.start())
    if isinstance(got, str):
        return None
    a, rows, ri = got
    row = t[a:m.start()].count("<tr") - 1
    if row < 0 or ri >= len(rows) or rows[ri] is None:
        return None
    return a, rows, ri, row


def z_too_big(t: str, m) -> bool:
    a = t.rfind("<table", 0, m.start())
    z = t.find("</table>", m.end())
    return a >= 0 and z >= 0 and z - a > 2000000


def from_table(t: str, m, key: str, last: list, tree=None):
    if tree is None:
        got = regex_rows(t, m, key)
        if got is None:
            return None
        a, rows, row = got
        ri = row
    else:
        got = tree_rows(t, m, key, tree)
        if got is None:
            return None
        a, rows, ri, row = got
    g = rows[ri]
    if not any(re.search(key, c[2], re.I) for c in g):
        return None
    if prose_cell(g, key):                      # a paragraph placed in a table for layout (a director's bio): read as a sentence
        return None
    if len(g) == 1 and ri + 1 < len(rows) and rows[ri + 1]:     # the issuer on its own row, its instrument and numbers on the next
        nx = rows[ri + 1]
        if any(NUMBER.match(c[2]) for c in nx):
            g = g + nx
    if len(g) == 2 and re.fullmatch(r"\d{1,2}\.\d{1,2}%?", g[1][2]):
        return dict(problem="percent summary, not a position", name=g[0][2][:120], raw=" | ".join(c[2] for c in g)[:1500], table=a, row=row, header="", unit="", unit_factor=None, method="table", qty=None, cost=None, value=None, date="")
    h, src = header_of(rows[:ri]), "same table"
    if not h and last and last[0]:
        h, src = last[0], "earlier table"
    if h and src == "same table":
        last[:] = [h]
    if not h and not any(amount_cell(c[2]) for c in g):     # no header and no amount (a year such as "2020" is not one)
        return dict(problem="not a position: no amount in the row", name=g[0][2][:120], raw=" | ".join(c[2] for c in g)[:1500], table=a, row=row, header="", unit="", unit_factor=None, method="table", qty=None, cost=None, value=None, date="")
    if not h:
        return dict(problem="no column header found", name=g[0][2][:120], raw=" | ".join(c[2] for c in g)[:1500], table=a, row=row, header="", unit="", unit_factor=None, method="table", qty=None, cost=None, value=None, date="")
    cols = [(c[0], c[1], col_of(c[2]), unit_of(c[2]), c[2]) for c in h]
    r = dict(method="table", name="", qty=None, cost=None, value=None, commitment=None, date="", table=a, row=row, header=" | ".join(c[2] for c in h)[:200] + f" [{src}]", raw=" | ".join(c[2] for c in g)[:1500], problem="")
    r["name"] = next((c[2] for c in g if re.search(key, c[2], re.I)), "")[:140]
    units, pu = {}, page_unit(t, a)
    unnamed = []                                # labels of header columns the code could not name that hold an amount of this row
    for ci, c in enumerate(g):
        if re.search(key, c[2], re.I):
            continue
        v = NUMBER.match(c[2])
        nxt = g[ci + 1][2].strip() if ci + 1 < len(g) else ""
        neg = bool(v) and (bool(re.match(r"^\s*(?:[-−–]|\$?\s*\()", c[2])) or (nxt == ")" and "(" in c[2]))   # (44) or -44 is negative
        d = re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}(?:\s*-\s*\d{1,2}/\d{1,2}/\d{2,4})?", c[2])
        target = min(cols, key=lambda k: 0 if k[0] <= c[0] <= k[1] or c[0] <= k[1] <= c[1] else min(abs(c[0] - k[0]), abs(c[1] - k[1])))
        name = target[2]
        if d:
            r["date"] = c[2]
        elif v and name in ("qty", "cost", "value", "commitment") and r[name] is None:
            r[name] = float(v[1].replace(",", "")) * (-1 if neg else 1)
            units[name] = target[3]
        elif v and name is None and amount_cell(c[2]) and target[4].strip():
            unnamed.append(target[4].strip())
    pos_read = {k: r[k] for k in ("qty", "cost", "value", "commitment")}       # reading 1: by column position
    # Amounts sit at the end of a schedule row in the order of the last header columns (par, cost, fair value, % of net
    # assets). When the row ends with as many amount cells as the header ends with amount columns, pair them from the right:
    # this survives header and data cells that are split or spanned differently ($ signs, brackets, empty spacer cells).
    AMT = ("qty", "cost", "value", "commitment", "pct", "per_share", "unrealized", "funded", "total")
    hk = []
    kstart = next((c[0] for c in g if re.search(key, c[2], re.I)), 0)
    for c in sorted([k for k in cols if k[2] != "foot" and k[0] >= kstart], key=lambda k: k[0]):   # columns after the name
        hk = hk + [c] if c[2] in AMT else []
    toks, after_key = [], False
    for ci, c in enumerate(g):
        x = c[2].strip()
        if re.search(key, x, re.I):
            after_key, toks = True, []
            continue
        if not after_key or x in ("", "$", ")", "%", "​") or re.fullmatch(r"[*†‡#]*\s*(?:\d{1,2}|[a-z])(?:\s*,\s*[*†‡#]*(?:\d{1,2}|[a-z]))+[*†‡#]*|[*†‡#]+(?:,\d{1,2})*|\(?[a-z]\)?(?:\s*\([a-z0-9]\))*|(?:\([a-z0-9]{1,3}\)\s*,?\s*){2,}|\([a-z]{1,3}\)", x):
            continue
        if re.fullmatch(r"\(\d{1,3}\)", x):                # (83) is a negative amount or a footnote: decided below
            toks.append(("maybe", -float(x[1:-1])))
            continue
        nxt = g[ci + 1][2].strip() if ci + 1 < len(g) else ""
        if re.fullmatch(r"[—–-]+|N/?A", x, re.I):
            toks.append(("dash", None))
        elif re.fullmatch(r"\(?\s*[\d.]+\s*\)?\s*%", x) or (NUMBER.match(x) and nxt == "%"):
            toks.append(("pct", None))
        elif NUMBER.match(x) and not re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", x):
            v = NUMBER.match(x)
            neg = bool(re.match(r"^\s*(?:[-−–]|\$?\s*\()", x)) or (nxt == ")" and "(" in x)
            toks.append(("num", float(v[1].replace(",", "")) * (-1 if neg else 1)))
        else:
            toks = []                                  # text or a date ends the run: amounts come after it
    if any(k_ == "maybe" for k_, _ in toks):
        as_num = [("num", v) if k_ == "maybe" else (k_, v) for k_, v in toks]
        as_foot = [(k_, v) for k_, v in toks if k_ != "maybe"]
        fit = lambda tt: len(tt) == len(hk) or (len(tt) == len(hk) - 1 and hk and hk[-1][2] in ("pct", "per_share", "unrealized"))   # noqa: E731
        if any(c[2] == "commitment" for c in hk):        # commitment tables print negative fair values, not footnotes
            toks = as_num if fit(as_num) else toks
        elif fit(as_num) and len(as_num) == len(hk):     # the bracket fills the last column exactly
            toks = as_num
        elif fit(as_foot) and not fit(as_num):
            toks = as_foot
        if any(k_ == "maybe" for k_, _ in toks):
            r["problem"] = "a bracketed number could be a footnote or a negative amount"
    if len(hk) > len(toks) >= 2 and len(hk) >= 2 and hk[0][2] == hk[1][2] == "qty":
        hk = hk[1:]                                    # "Shares/Units" and "Principal": a row fills one of them
    while hk and len(toks) < len(hk) and hk[-1][2] in ("pct", "per_share", "unrealized"):
        hk = hk[:-1]                                   # a row may leave out the trailing percent column
    if not r["problem"] and len(hk) >= 1 and len(toks) > len(hk) and any(c[2] in ("qty", "cost", "value", "commitment") for c in hk):
        r["problem"] = f"{len(toks)} amount cells at the end of the row but {len(hk)} amount columns in the header"   # no guessing which is which
    if not r["problem"] and len(hk) >= 1 and len(toks) == len(hk) and any(c[2] in ("qty", "cost", "value", "commitment") for c in hk):
        r["align"] = "right-aligned with the header"
        for c in hk:                                   # the columns paired from the right are set again; others keep their reading
            if c[2] in ("qty", "cost", "value", "commitment"):
                r[c[2]] = None
                units.pop(c[2], None)
        for c, (kind, v) in zip(hk, toks[-len(hk):]):
            if c[2] in ("qty", "cost", "value", "commitment") and kind == "num":
                r[c[2]] = v
                units[c[2]] = c[3]
    # reading 2 (right-aligned) must agree with reading 1 on every column both of them read
    if r.get("align"):
        both = [k for k in ("qty", "cost", "value", "commitment") if r[k] is not None or pos_read[k] is not None]
        r["methods"] = "two readings agree" if all(r[k] == pos_read[k] for k in both) else \
            "two readings differ: " + "; ".join(f"{k} {pos_read[k]} vs {r[k]}" for k in both if r[k] != pos_read[k])
    else:
        r["methods"] = "one reading (by column position)"
    cost = re.search(r"cost\s*(?:[:—–-]\s*)?\$\s*([\d,]+(?:\.\d+)?)", r["name"], re.I)
    if cost and r["cost"] is None:
        r["cost"] = float(cost[1].replace(",", ""))
        units["cost"] = units.get("value") or (None, "")
    if not r["problem"] and r["value"] is None and r["commitment"] is None and unnamed:
        # no value was read, yet an amount sits under a header the code cannot name ("FV of Investment" before FV was a
        # name of the value column): that amount may be the value. Held back with the header, never dropped in silence.
        r["problem"] = "no value read; an amount sits in a column the code could not name: " + "; ".join(dict.fromkeys(unnamed))[:150]
    f = [u[0] for k, u in units.items() if k != "qty" and u and u[0]]
    if f:
        r["unit_factor"], r["unit"] = f[0], next(u[1] for k, u in units.items() if k != "qty" and u and u[0])
    elif pu[0]:
        r["unit_factor"], r["unit"] = pu
    elif "$" in r["header"] and not re.search(r"\b000|thousand|million", r["header"], re.I):
        r["unit_factor"], r["unit"] = 1, "dollars, $ in the column header"
    elif not re.search(r"\b000|thousand|million", r["header"], re.I) and any(
            not re.search(key, c[2], re.I) and ((c[2].strip() == "$" and ci + 1 < len(g) and NUMBER.match(g[ci + 1][2]))
                                                or (c[2].lstrip().startswith("$") and NUMBER.match(c[2])))
            for ci, c in enumerate(g)):
        # no scale words in the header or above the table (those are read first), and the row prints $ with its amounts
        # ("$ | 20,624,260", "$20,142,987"): the amounts are in dollars
        r["unit_factor"], r["unit"] = 1, "dollars, $ printed with the amounts of the row"
    else:
        r["unit_factor"], r["unit"] = 1, "no unit printed; dollars"
    q = units.get("qty")
    label = next((k[4] for k in cols if k[2] == "qty"), "")
    loan_row = bool(re.search(r"term\s+loan|delayed\s+draw|revolv|first\s+lien|1st\s+lien|senior\s+secured|\bloan\b|SOFR|\bS\s*\+", r["raw"], re.I))
    money_qty = (bool(re.search(r"principal|\bpar\b|amount|face", label, re.I)) and not re.search(r"shares", label, re.I)) or loan_row   # par is in the table's money unit
    r["qty_factor"] = q[0] if q and q[0] else (r["unit_factor"] if money_qty else 1)
    if r["problem"]:
        return r
    if r["qty"] is None and r["cost"] is None and r["value"] is None and r["commitment"] is None:
        r["problem"] = "no number under a known column" if any(NUMBER.match(c[2]) and float(NUMBER.match(c[2])[1].replace(",", "")) >= 100 for c in g) else "not a position: no amount in the row"
    return r


YEAR = re.compile(r"(?:19|20)\d{2}")


def amount_cell(x: str) -> bool:
    """A cell that can be an amount: a number of 100 or more. A bare year (1900-2099 with no comma, $ or decimals, e.g.
    'Director since 2020' in a board table) is not; '2,020' or '$2020' still is."""
    m = NUMBER.match(x)
    return bool(m) and float(m[1].replace(",", "")) >= 100 and not YEAR.fullmatch(x.strip())


WORD = re.compile(r"[A-Za-z][A-Za-z’'-]*")


def prose_cell(g: list, key: str) -> bool:
    """Is the cell that names the company running text, not a row of data? Proxy statements and prospectuses put whole
    paragraphs in tables only to place them on the page. A data row has short cells and amounts; a security description
    ("Lungpacer Medical Inc., Series B Preferred Stock (acquired 3/1/20) (a)(b)") is mostly capitalised words. So: the
    name's cell has at least 25 words, at least 3 of them sentence words in lower case making up 40% or more, a full stop
    followed by more text or at the end, and no other cell of the row holds an amount of 100 or more."""
    cell = next((c[2] for c in g if re.search(key, c[2], re.I)), "")
    words = WORD.findall(cell)
    if len(words) < 25:
        return False
    lower = sum(1 for w in words if w[0].islower())
    if lower < 0.4 * len(words) or not re.search(r"[a-z][.!?][\"”’)]?(?:\s+[A-Z“\"(]|\s*$)", cell):
        return False
    return not any(c[2] != cell and NUMBER.match(c[2]) and float(NUMBER.match(c[2])[1].replace(",", "")) >= 100 for c in g)


def key_in(tr, key):
    return bool(re.search(key, tr, re.I))


def from_text(t: str, m, key: str):
    """Layouts without table rows: name first, then the footnotes, then shares and value."""
    x = re.sub(r"<[^>]*$", "", text(t[m.start():m.start() + 4000]))     # EC-30: one word per <div> (T. Rowe): 1400 characters ended before the value; a cut tag at the end is dropped
    r = re.match(r"(.{0,170}?(?:\)|\.{2,}|\bDate:[^,]{0,20}, Cost \$[\d,]+[^0-9]{0,4}))\s*(?:\([\da-z]+\)\s*)*[.\s]*(\d[\d,]*)\s+(\d[\d,]*)\b", x)
    if not r or not re.search(r"series|inc|preferred|common|\bclass\s+[A-Z]\b|acquisition date", r[1], re.I):   # EC-30: "Databricks, Class A, Acquisition Date: ..." too
        return None
    z = text(t[max(0, m.start() - 1500):m.start()])
    if not re.search(r"\.{2,}|Cost \$|\(\d\)|\([a-z]\)", r[0]):
        return None
    f, u = page_unit(t, m.start())
    c = re.search(r"cost[:\s]*\$\s*([\d,]+(?:\.\d+)?)", r[0], re.I)
    return dict(method="text layout", name=r[1][:140], qty=float(r[2].replace(",", "")), cost=float(c[1].replace(",", "")) if c else None, value=float(r[3].replace(",", "")), date="", table="text", row=m.start(), header="shares then value, as laid out", unit=u or "no unit printed; dollars", unit_factor=f or 1, raw=f"{x[:r.start(2)].strip()} | {r[2]} | {r[3]}", problem="", qty_factor=1)   # EC-30: the row as matched, name to value; EC-37: as the cells of the page's table (name | shares | value), like an HTML table row


def from_layout(t: str, m, key: str, lay):
    """A holding on a page of absolutely placed text boxes: the boxes on the name's line (and the lines its text runs on to)
    are the row; each number takes the column label printed above it, right-aligned (layout_reader.assign). A row whose
    numbers do not all have a label above them is kept for review, never read by column order."""
    i = lay.line_at(m.start())
    if i is None:
        return None
    cells = lay.lines[i][3]
    at = [c[0] for c in cells if re.search(key, c[2], re.I)]
    rec, _ = LR.record(lay, i, min(at) if at else cells[0][0])
    nums = [c for c in rec if LR.number(c[2]) is not None]
    if not nums:
        return None
    got, labels, why = LR.assign(lay, i, rec, col_of)
    raw = " | ".join(c[2] for c in rec)
    name = " ".join(c[2] for c in rec if LR.number(c[2]) is None and not re.fullmatch(r"\.{2,}", c[2]))[:140]
    header = " | ".join(labels[k] for k in ("qty", "cost", "value", "commitment", "funded") if k in labels)
    f, u = None, ""
    for lab in labels.values():
        f, u = unit_of(lab)
        if f:
            u = u + " (column header)"
            break
    if not f:
        f, u = page_unit(t, m.start())
    qlab = labels.get("qty", "")
    qf = (f or 1) if re.search(r"principal|par\b|amount", qlab, re.I) and not re.search(r"shares", qlab, re.I) and unit_of(qlab)[0] else 1
    num = lambda k: LR.number(got[k]) if k in got else None   # noqa: E731
    problem = ""
    if why:
        problem = "box layout: " + why
    elif not got.get("value") and not got.get("cost") and not got.get("commitment"):
        problem = "box layout: no value column"
    return dict(method="text layout", name=name, qty=num("qty"), cost=num("cost"), value=num("value"), commitment=num("commitment"), date="",
                table="layout", row=lay.lines[i][0], header=header or "no column label above the numbers", unit=u or "no unit printed; dollars",
                unit_factor=f or 1, raw=raw[:1500], problem=problem, qty_factor=qf)


PDF_PROSE: list = []
PDF_STUTTER: list = []
PDF_AMT = re.compile(r"(?<![\w/.%(+-])(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+|—)(?![\w/%)]|\.?\d|,\d|\s*%)")


def pdf_row(lines: list, j: int, key: str) -> str:
    """The lines of one table row of a PDF: from the line naming the company (and the line before it when the name starts
    there, e.g. 'Investment in Aeon Partners Fund Series DB' / '(Databricks, Inc.)* ... 716 538') down to the first line
    that carries at least two amounts (dates, percents and note marks such as (10) are not amounts). Lines of the rows
    above and below are left out: their numbers belong to other companies."""
    m = re.search(key, lines[j], re.I)
    k = next((x for x in range(j, min(len(lines), j + 6)) if len(PDF_AMT.findall(lines[x][m.end():] if x == j else lines[x])) >= 2), None)
    if k is None:                                       # no line with two amounts: not a table row (a chart or a legend
        return ""                                       # does not pair a label with its value in the text): keep the context
    a = j - 1 if j > 0 and re.match(r"[(a-z]", lines[j]) and lines[j - 1] and not PDF_AMT.search(lines[j - 1]) else j
    return " ".join(x for x in lines[a:k + 1] if x)


def pdf_text(t: str) -> str:
    """pdfium marks a hyphen printed at a line end with U+FFFE: it is a printed hyphen, so write '-' (as on the page).
    Private-use characters are icon glyphs (bullets, arrows) with no text meaning: drop them."""
    return re.sub("[\ue000-\uf8ff]", "", t.replace("\ufffe\r\n", "-").replace("\ufffe", "-"))


def stutter(s: str) -> bool:
    """A word fragment printed again and again, e.g. 'Databricks abricks agr abricks agr': the PDF draws the same text
    several times with small offsets and the text layer keeps every copy."""
    toks = [t.lower() for t in re.findall(r"[A-Za-z]{3,}", s)]
    for i in range(len(toks) - 1):                          # a word, then its own tail repeated: 'databricks abricks ... abricks ... abricks'
        w, t = toks[i], toks[i + 1]
        if t != w and w.endswith(t) and toks[i + 1:i + 9].count(t) >= 3:
            return True
    return False


def ocr_clean(s: str) -> str:
    """Text a PDF carries for a picture (logos in a diagram) is OCR output with marks such as '~', ')(', '~I', '.:Ill ■ ......'.
    When a line has three or more such marks ('~' or '■'), keep only the words (two or more characters, starting and
    ending with a letter or digit); the marks are not printed text."""
    toks = s.split()
    if sum(1 for t in toks if "~" in t or "■" in t) < 3:
        return s
    return " ".join(t for t in toks if len(t) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z0-9'’&-]*[A-Za-z0-9]", t))


PDF_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def _pdf_split(lines: list, lo: int, hi: int, j: int):
    """Lines lo..hi-1 joined; the (start, end) of each sentence, and the span of line j in the joined text. A newspaper page
    reference printed after a sentence at the end of a line ("... later this year. B1") belongs to the item before it."""
    parts = [(k, x) for k, x in enumerate(lines[lo:hi], lo) if x]
    flat, a0 = "", 0
    for k, x in parts:
        flat += " " if flat else ""
        if k == j:
            a0 = len(flat)
        flat += x
    seps = list(PDF_SPLIT.finditer(flat))
    starts, ends = [0] + [m.end() for m in seps], [m.start() for m in seps] + [len(flat)]
    for k in range(1, len(starts)):
        ref = re.match(r"[A-Z]\d{1,2}(?= )", flat[starts[k]:ends[k]])
        if ref and any(re.search(r"[.!?][\"”’)]?\s+" + ref[0] + "$", x) for _, x in parts):
            ends[k - 1] = starts[k] + len(ref[0])
            starts[k] += len(ref[0]) + 1
    return flat, list(zip(starts, ends)), a0, a0 + len(lines[j])


SENT_END = re.compile(r"[.!?][\"”’)]?$")


def pdf_sentences(lines: list, j: int, key: str) -> list:
    """The sentences of lines j-3 .. j+3 that lie on line j and name the company. A sentence of running text that is cut at the
    window's last line is read on, up to 8 more lines, when it ends there with a full stop and no bullet starts on the way."""
    lo = max(0, j - 3)
    flat, spans, a0, z0 = _pdf_split(lines, lo, j + 4, j)
    out = []
    for n, (s0, s1) in enumerate(spans):
        snt = flat[s0:s1]
        if s1 <= a0 or s0 >= z0 or not re.search(key, snt, re.I):
            continue
        if n == len(spans) - 1 and j + 4 < len(lines) and not SENT_END.search(snt) and PR.is_sentence(snt):
            for hi in range(j + 5, min(len(lines), j + 12) + 1):
                f2, sp2, _, _ = _pdf_split(lines, lo, hi, j)
                e2 = next((f2[x:y] for x, y in sp2 if x == s0), "")
                if re.search(r"[•●■▪]", e2[len(snt):]):
                    break
                if e2 != snt and any(x == s0 for x, _ in sp2[:-1]) and SENT_END.search(cut_tail(e2, key)):     # a later sentence starts after it
                    snt = e2
                    break
        out.append(snt)
    return out


def cut_tail(s: str, key: str) -> str:
    """Text after the sentence's last full stop that has no lower-case letter and does not name the company is not part
    of the sentence (e.g. a page stamp in a font whose letters do not decode: ')LOHGSXUVXDQWWR5XOH')."""
    m = re.fullmatch(r"(.*[.!?][\"”’)]?)\s+([^a-z]+)", s, re.S)
    if m and re.search(r"[A-Za-z]", m[2]) and not re.search(key, m[2], re.I):
        return m[1]
    return s


def from_ncen(t: str, key: str) -> list:
    """Form N-CEN is XML: a principal transaction names the company as the counterparty of the fund's purchases or sales
    over the fund's fiscal year. Read the fields directly."""
    end = re.search(r'reportEndingPeriod="(\d{4}-\d{2}-\d{2})"', t)
    out = []
    for m in re.finditer(r"<principalTransaction>(.*?)</principalTransaction>", t, re.S):
        nm = re.search(r"<principalName>(.*?)</principalName>", m[1], re.S)
        amt = re.search(r"<principalTotalPurchaseSale>([\d.]+)<", m[1])
        if nm and amt and re.search(key, html.unescape(nm[1]), re.I):
            q = t.rfind("<managementInvestmentQuestion", 0, m.start())
            fund = re.search(r"<mgmtInvFundName>(.*?)</mgmtInvFundName>", t[q:m.start()], re.S) if q >= 0 else None
            out.append(dict(method="N-CEN XML", name=f"principal transaction with {html.unescape(nm[1])}", qty=None, cost=None, value=float(amt[1]),
                            date="", table="principalTransactions", row=m.start(), header="principalTotalPurchaseSale", unit="dollars as filed (XML field)",
                            unit_factor=1, raw=re.sub(r"\s+", " ", m[1])[:1500], problem="", qty_factor=1, as_of=end[1] if end else "",
                            as_of_source="N-CEN reportEndingPeriod" if end else "no date found", schedule=html.unescape(fund[1]) if fund else ""))
    return out


def from_pdf(p: Path, key: str) -> list:
    """PDF lines naming the company. Numbers are read right to left against the nearest printed header line above; a line that does not fit goes to review."""
    import pypdfium2
    doc = pypdfium2.PdfDocument(str(p))
    out = []
    labels = [("date", r"date"), ("qty", r"shares|principal|par\b|units"), ("cost", r"cost"), ("value", r"value")]
    for i in range(len(doc)):
        pg = doc[i]
        tp = pg.get_textpage()
        txt = pdf_text(tp.get_text_range())
        tp.close()
        pg.close()
        if not re.search(key, txt, re.I):
            continue
        lines = [re.sub(r"\s+", " ", x).strip() for x in txt.splitlines()]
        u = PAGE_UNIT.search(re.sub(r"\s+", " ", txt))
        unit = (1e6 if "million" in u[1].lower() else 1e3) if u else None
        when = re.findall(MONTH + r" \d{1,2}, \d{4}", txt)
        for j, ln in enumerate(lines):
            if not re.search(key, ln, re.I):
                continue
            nums = [float(x.replace(",", "")) for x in re.findall(r"(?<![\d/.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d/])", ln)]
            if not nums or len(ln) > 160:                  # prose, not a table line: keep the sentence for facts
                nxt = lines[j + 1] if j + 1 < len(lines) else ""
                if LEADER.search(ln) or LEADER.match(nxt):  # a dot-leader table ("Horizon³ ...... 1990 1,354"): that one row, not its neighbours
                    row = ln if LEADER.search(ln) else ln + " " + nxt
                    PDF_PROSE.append({"pos": f"page {i + 1}", "sentence": re.sub(r"\s+", " ", row)[:1500], "near_heading_date": ""})
                    continue
                for snt in pdf_sentences(lines, j, key):
                    snt = ocr_clean(cut_tail(snt, key))
                    if stutter(snt):                    # text printed twice on top of itself (shadow / overlay): unreadable copy
                        PDF_STUTTER.append(snt)
                        continue
                    if not PR.is_sentence(snt) and re.search(r"\d", snt):
                        snt = pdf_row(lines, j, key) or snt   # a table row broken over lines: its own lines only
                    PDF_PROSE.append({"pos": f"page {i + 1}", "sentence": snt[:1500], "near_heading_date": ""})
                continue
            head = next((h for h in reversed(lines[max(0, j - 60):j]) if re.search(r"\b(value|cost)\b", h, re.I) and not re.search(r"\d,\d{3}", h) and len(h) < 200), "")
            order = sorted((re.search(rx, head, re.I).start(), n) for n, rx in labels[1:] if re.search(rx, head, re.I))
            cols = [n for _, n in order]
            r = dict(method="pdf line", name=ln[:140], qty=None, cost=None, value=None, date="", table=f"page {i + 1}", row=j, header=head[:200], unit="" , unit_factor=unit or 1, raw=ln[:300], problem="", qty_factor=1, as_of=when[0] if when else "", as_of_source="first date printed on the PDF page" if when else "no date found")
            r["unit"] = u[0][:60] if u else "no unit printed; dollars"
            if cols and len(nums) >= len(cols):
                for n, v in zip(cols, nums[-len(cols):]):
                    r[n] = v
            else:
                r["problem"] = "pdf line does not fit the printed header"
            out.append(r)
    doc.close()
    return out


def sentence(t: str, m) -> str:
    """The sentence (or list item / short block) that names the company, cut at sentence ends; for prose facts."""
    a, b = text(t[max(0, m.start() - 1500):m.start()]), text(t[m.start():m.start() + 1500])
    left = re.split(r"(?<=[.!?;•●])\s+(?=[A-Z“\"(•●])", a)[-1]
    right = re.split(r"(?<=[.!?])\s+(?=[A-Z“\"(•●])", b, maxsplit=1)[0]
    return (left + " " + right).strip()[:1500]


CACHE_V = "px15-dollar-in-row"    # cache version key (a stored value, not a module name): bump when a reader changes, so cached rows of older code are not reused
RECOVER = ("no column header found", "amount cells at the end of the row but", "no number under a known column")


def second_reading(t: str, m, key: str, ctx2: dict, r: dict):
    """A row this reader holds back for its layout gets a second reading by the second reader's rules (second_reader.py): a continuation page with no header (the header of
    the earlier table of the same schedule, when it fits the row), a header printed over two rows, value columns by date (one row per date), numbers
    printed a column off their header. Its rows replace the held-back row only when every one is clean and has an amount; they keep one reading
    ("methods"), so evidence_build still needs Form N-PORT, or a single amount, to accept them. A row this reader read cleanly is never changed."""
    prob, how = r.get("problem") or "", ""
    if any(p in prob for p in RECOVER):
        how = prob
    elif str(r.get("methods", "")).startswith("two readings differ"):
        how = "two readings differ"           # the second reader splits the row by dated value columns, or is a third reading of it
    if not how:
        return r
    try:
        alt = L2.from_table(t, m, key, ctx2)
    except Exception:                         # the second reader never costs the first reader's row
        return r
    rows = alt if isinstance(alt, list) else ([alt] if alt else [])
    if how == "two readings differ" and len(rows) == 1:      # a third reading of the same cells: two of three must agree
        x, nums = rows[0], ("qty", "cost", "value", "commitment")
        same = all((x.get(k) is None) == (r.get(k) is None) and (x.get(k) is None or abs(x[k] - r[k]) < 1e-9) for k in nums)
        if same and not x.get("problem") and x.get("unit_factor") == r.get("unit_factor"):
            r["methods"] = "two readings agree (right-aligned and second reader); " + r["methods"].replace("two readings differ: ", "by column position: ")
            r["second_reading"] = "second reader agrees with the right-aligned reading"
        return r
    if not rows or (how == "two readings differ" and len(rows) < 2):
        return r
    if any(x.get("problem") or all(x.get(k) is None for k in ("qty", "cost", "value", "commitment")) for x in rows):
        return r
    for x in rows:
        x["methods"] = "one reading (second reader: " + x["header"].rsplit("[", 1)[-1].rstrip("]") + ")"
        x["second_reading"] = f"first reader: {how}"
        if x.get("as_of"):                    # a dated value column prints its own date; "schedule" holds the printed text the date was read from, as for a heading
            x["as_of_source"], x["schedule"] = "date printed in the column header", x["header"]
    return rows


def norm_any(d: str) -> str:
    """A date as the second reader writes it ('December 31, 2025'), from 'DECEMBER 31,2025', '12/31/2025' or '2025-12-31'; '' when there is none."""
    d = (d or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", d):
        return L2.iso_long(d)
    n = L2.NUM_DATE.search(d)
    return L2.norm_date(d) or (L2.num_date(n) if n else "")


SCHED_TITLE = re.compile(L2.PRE + L2.SP + r")*(?:(?:schedules?|portfolios?|statements?|summary)" + L2.SP + r"of" + L2.SP + r"(?:portfolio" + L2.SP + r")?investments\b|"
                         r"statements?" + L2.SP + r"of" + L2.SP + r"net" + L2.SP + r"assets\b|investment" + L2.SP + r"portfolio\b)", re.I)   # EC-32: a schedule's title, dated or not


def in_notes(ctx2: dict, pos: int) -> bool:
    """Is pos after a 'Notes to (the) Financial Statements' heading that follows the last schedule heading above it?"""
    if "notes_at" not in ctx2:
        t = ctx2["t"]
        ctx2["notes_at"] = [m.start() for m in L2.END_RAW.finditer(t) if re.search(r"notes", m[0], re.I) and m[0][0].isupper()
                            and L2.AT_START.search(t[max(0, m.start() - 80):m.start()])]
    if "titles_at" not in ctx2:          # EC-32: schedule titles, dated or not, that open their element
        t = ctx2["t"]
        ctx2["titles_at"] = [m.start() for m in SCHED_TITLE.finditer(t) if L2.AT_START.search(t[max(0, m.start() - 80):m.start()])]
    heads = [p for p, *_ in L2.heads_of(ctx2) if p < pos]
    last = max(heads) if heads else -1
    # EC-32: a notes heading followed by a schedule title before the row (the next fund's schedule, a schedule printed after the notes,
    # or a table-of-contents line before the schedule) does not put the row in the notes
    return any(last < p < pos and not any(p < s < pos for s in ctx2["titles_at"]) for p in ctx2["notes_at"])


def after_date(row_date: str, period: str) -> bool:
    """Is the row's own printed date (purchase, acquisition) later than the period date?"""
    import datetime as dt
    a, b = norm_any(row_date or ""), norm_any(period or "")
    try:
        return bool(a and b) and dt.datetime.strptime(a, "%B %d, %Y") > dt.datetime.strptime(b, "%B %d, %Y")
    except ValueError:
        return False


def check_date(d: str, src: str, sch: str, ctx2: dict, pos: int, filed: str, per: str = "", row_date: str = "") -> tuple:
    """Two readings of a row's date must agree. The first is as_of(): the nearest dated heading above the row. The second is the second reader's: the
    schedule heading whose schedule has not ended at the row (a statement or notes heading ends it), else a dated notes heading. A disagreement,
    a schedule that has ended, or a date after the filing gives no date (the row goes to review), never a guess. When only the second reader finds
    a heading above the row, its date is used."""
    import datetime as dt
    heads = L2.heads_of(ctx2)
    cover = L2.head_of(heads, pos)
    if cover:
        second = cover[1]
    elif any(p < pos for p, _, _ in heads):
        second = L2.as_of(ctx2["notes"], pos, "") or "ended"
    else:
        second = None                         # no heading above for the second reader: no opinion
    first = norm_any(d)
    if first and filed:
        try:
            if dt.datetime.strptime(first, "%B %d, %Y").date().isoformat() > filed:
                return "", f"no date found: the heading date {d} is after the filing date", sch
        except ValueError:
            pass
    if first:
        if second in (None, first):
            return d, src, sch
        if second == "ended":
            if per and norm_any(per) == first and not in_notes(ctx2, pos) and not after_date(row_date, first):
                # N-CSR/N-CSRS: one date for every holdings table of the report, printed on its cover. Never for a table in the
                # notes (subsequent events, commitments made later) or a row whose own printed date is after the period.
                return d, "reporting period on the cover of the N-CSR; the heading above has the same date", sch
            return "", f"no date found: the schedule dated {d} ends before this table", sch
        return "", f"no date found: two date readings differ ({d} vs {second})", sch
    if second and second != "ended":
        return second, "heading above the table (second reader)", sch
    return d, src, sch


DIFF_FIELDS = ("name", "qty", "cost", "value", "commitment", "date", "unit_factor", "problem", "header")


def reader_diff(a, b) -> dict:
    """Where the tree reading and the regex reading of one mention differ (spacing of text is not a difference)."""
    if a is None and b is None:
        return {}
    if a is None or b is None:
        return {"kind": "only regex reads a row" if a is None else "only tree reads a row", "fields": "",
                "tree": (a or {}).get("raw", ""), "regex": (b or {}).get("raw", "")}
    sq = lambda x: re.sub(r"\s+", "", str(x if x is not None else ""))    # noqa: E731
    diff = [k for k in DIFF_FIELDS if sq(a.get(k)) != sq(b.get(k))]
    if not diff:
        return {}
    kind = "values differ" if any(k in ("qty", "cost", "value", "commitment", "unit_factor") for k in diff) else "text differs"
    return {"kind": kind, "fields": ",".join(diff), "tree": json.dumps({k: a.get(k) for k in diff})[:600],
            "regex": json.dumps({k: b.get(k) for k in diff})[:600], "tree_raw": a.get("raw", ""), "regex_raw": b.get("raw", "")}


def why_none(tree, m) -> str:
    got = tree.rows_at(m.start())
    return got if isinstance(got, str) else "the tree's row of the mention does not name the company in a cell"


def scan(job: tuple) -> dict:
    path, key, cache, form, acc, *rest = job
    filed = rest[0] if rest else ""
    c = Path(cache) / (hashlib.sha1(f"{acc}/{Path(path).name}|{CACHE_V}{'|pdf3' if str(path).lower().endswith('.pdf') else ''}|{key}".encode()).hexdigest() + ".json")   # by filing, not by folder: works on any machine
    if c.exists():
        res = json.loads(c.read_text(encoding="utf-8"))
        res["path"] = path
        return res
    if not Path(path).exists():
        return {"path": path, "rows": [], "other": 0, "error": "filing not on disk and not in the cache"}
    res = {"path": path, "rows": [], "other": 0, "error": ""}
    try:
        p = Path(path)
        if p.suffix.lower() == ".pdf":
            PDF_PROSE.clear(); PDF_STUTTER.clear()
            res["rows"] += from_pdf(p, key)
            res["pdf_overlay_dropped"] = list(PDF_STUTTER)
            seen_p = set()
            res["prose"] = [x for x in PDF_PROSE if not (x["sentence"] in seen_p or seen_p.add(x["sentence"]))]
        elif p.suffix.lower() == ".xml":
            res["rows"] += from_ncen(p.read_text(encoding="utf-8", errors="ignore"), key)
        else:
            t = p.read_text(encoding="utf-8", errors="ignore")
            t = re.sub(r"</?(?:table|tr|td|th)\b", lambda x: x[0].lower(), t, flags=re.I)     # older filings use capital tags
            tagged = from_ixbrl(t, key)
            for r in tagged:
                r["as_of"], r["as_of_source"] = r["date"], "iXBRL context date"
            res["rows"] += tagged
            anch, per, dper = anchors(t), period(t, form), doc_period(t)
            ctx2 = {"t": t, "filed": filed}          # the second reader's state: schedule and notes headings, read once per filing
            last, seen, prose_seen, bends = [[]], set(), set(), None
            lay = LR.Layout(t) if len(re.findall(r"position\s*:\s*absolute", t[:400000], re.I)) > 200 else None
            tree, last_rx = TR.TableTree(t, key), [[]]
            for m in re.finditer(key, t, re.I):
                r = from_table(t, m, key, last, tree)           # the tree reader reads the table
                rx = from_table(t, m, key, last_rx)             # the regex reader, as the cross-check
                d = reader_diff(r, rx)
                if d:
                    res.setdefault("reader_diff", []).append({"pos": m.start(), **d, "tree_why": why_none(tree, m) if r is None else ""})
                if r is not None and r.get("method") == "table":
                    r = second_reading(t, m, key, ctx2, r)
                if r is None:
                    r = from_text(t, m, key)
                if r is None and lay is not None:
                    r = from_layout(t, m, key, lay)
                if r is None:
                    res["other"] += 1
                    sent = sentence(t, m)
                    if sent and bends is None:
                        bends = [b.end() for b in PR.BLOCK.finditer(t)]
                    k_ = (sent, bisect.bisect_right(bends, m.start()) if sent else 0)   # the same words in another paragraph (a 10-Q
                    if sent and k_ not in prose_seen:                                     # reprinting last year's text) are a mention of their own
                        prose_seen.add(k_)
                        d, src, _ = as_of(anch, per, m.start())
                        res.setdefault("prose", []).append({"pos": m.start(), "sentence": sent, "near_heading_date": d if src.startswith("heading") else "", "period": dper})
                    continue
                for x in (r if isinstance(r, list) else [r]):
                    k = (x.get("table"), x.get("row"))
                    if k in seen:
                        continue
                    seen.add(k)
                    if not x.get("as_of"):
                        d, src, sch = as_of(anch, per, m.start())
                        x["as_of"], x["as_of_source"], x["schedule"] = check_date(d, src, sch, ctx2, m.start(), filed, per, x.get("date", ""))
                    if not x.get("as_of") and x.get("method") == "table" and isinstance(x.get("table"), int):
                        x["printed_as_of"] = printed_table_date(t, x["table"], m.start())   # for the workbook only
                    res["rows"].append(x)
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"[:160]
    if not res["error"]:                     # a filing that failed is read again next time, not cached as empty
        c.write_text(json.dumps(res), encoding="utf-8")
    return res


def limit() -> None:
    """Cap a worker's memory where the OS allows it. macOS refuses RLIMIT_AS (ValueError); a worker that dies here hangs the pool, so go on without the cap."""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (1400 * 1024 ** 2, 1400 * 1024 ** 2))
    except (ImportError, ValueError, OSError):
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("company")
    ap.add_argument("--folders", nargs="+", required=True)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--dumps", default=str(px.DUMPS))
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    cfg = json.loads(px.config_path(a.company).read_text(encoding="utf-8"))
    key, ev = cfg["company"]["name_regex"], px.OUT / a.company / "evidence"
    cache = ev / "table_cache"
    cache.mkdir(parents=True, exist_ok=True)
    files = {}
    for f in a.folders:
        for r in csv.DictReader(open(Path(a.dumps) / f"{f}_manifest.csv", encoding="utf-8", newline="")):
            p = Path(a.dumps) / f / r["file"]
            if p.suffix.lower() in (".htm", ".html", ".pdf", ".xml") and (not a.only or re.search(a.only, r["form"])):
                files[str(p)] = r
    jobs = sorted(((p, key, str(cache), files[p]["form"], files[p]["accession"], files[p].get("file_date", "")[:10]) for p in files), key=lambda j: Path(j[0]).stat().st_size if Path(j[0]).exists() else 0)
    head = ["accession", "form", "file_date", "filer", "as_of", "as_of_source", "schedule", "method", "name", "qty", "qty_factor", "cost", "value", "commitment", "unit_factor", "date", "header", "unit", "raw", "table", "row", "problem", "align", "methods", "url", "second_reading", "printed_as_of"]   # new column last: every main column keeps its place
    n = collections.Counter()
    df = open(ev / "reader_diff.csv", "w", newline="", encoding="utf-8")
    dw = csv.DictWriter(df, ["accession", "form", "url", "pos", "kind", "fields", "tree", "regex", "tree_raw", "regex_raw", "tree_why"], extrasaction="ignore")
    dw.writeheader()
    pf = open(ev / "prose_sentences.csv", "w", newline="", encoding="utf-8")
    pw = csv.DictWriter(pf, ["accession", "form", "file_date", "filer", "url", "pos", "near_heading_date", "period", "sentence"])
    pw.writeheader()
    with mp.Pool(a.workers, initializer=limit, maxtasksperchild=25) as pool, open(ev / "parsed_rows.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, head, extrasaction="ignore")
        w.writeheader()
        for i, s in enumerate(pool.imap(scan, jobs, chunksize=1)):
            m = files[s["path"]]
            n["other_mentions"] += s["other"]
            n["errors"] += bool(s["error"])
            for r in s["rows"]:
                n[r["method"] + (" problem" if r.get("problem") else "")] += 1
                w.writerow({**r, "accession": m["accession"], "form": m["form"], "file_date": m["file_date"], "filer": m["filer"], "url": m["sec_url"]})
            for x in s.get("reader_diff", []):
                dw.writerow({**x, "accession": m["accession"], "form": m["form"], "url": m["sec_url"]})
                n["tree vs regex: " + x["kind"]] += 1
            for x in s.get("prose", []):
                pw.writerow({**x, "accession": m["accession"], "form": m["form"], "file_date": m["file_date"], "filer": m["filer"], "url": m["sec_url"]})
                n["prose sentences"] += 1
            if i % 200 == 0:
                print("scanned", i, "of", len(jobs), flush=True)
    pf.close()
    df.close()
    print(json.dumps(dict(n)))


if __name__ == "__main__":
    main()

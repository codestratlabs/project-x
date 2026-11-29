"""Tree reader of HTML tables (lxml): the table, its rows and its cells as a browser builds them, not as regular
expressions over the raw text find them.

What the tree gets right that a regular expression over raw HTML does not:
  - a cell or row whose closing tag is left out (<td>a<td>b): the parser closes it where the next one starts
  - a table inside a cell of another table: the rows of the inner table are not rows of the outer one
  - rowspan: a cell spanning two rows takes its columns in both rows, so the next row's cells keep their columns
  - hidden parts (display:none, the iXBRL header): not printed, not read
  - a name inside a tag attribute or an HTML comment (an href to databricks.com): not printed text, not a mention
Only the structure comes from here. Reading the numbers (which column is cost, value, shares; units; signs) stays in
evidence_tables.from_table, which takes the rows this module gives.

Cell text follows what a browser shows: an inline tag (<span>, <b>, <ix:nonFraction>) joins its text to its neighbours
with no space; a block tag (<p>, <div>, <br>, <td>) separates. Entities are decoded, non-breaking spaces are spaces,
zero-width characters and soft hyphens are dropped."""
from __future__ import annotations

import re

from lxml import etree
from lxml import html as LH

BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "td", "th", "table", "thead", "tbody", "tfoot", "h1", "h2", "h3", "h4", "h5",
         "h6", "dt", "dd", "dl", "section", "article", "header", "footer", "center", "blockquote", "pre", "hr", "caption"}
HIDE = {"script", "style", "head", "title", "ix:header", "noscript"}
HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.I)
DROP = dict.fromkeys(map(ord, "​‌‍⁠﻿\xad"), None)
MARK_A, MARK_Z = "", ""          # private-use characters around a numbered marker put at each mention
MARK = re.compile(MARK_A + r"(\d+)" + MARK_Z)


def hidden(el) -> bool:
    tag = el.tag if isinstance(el.tag, str) else ""
    return tag.lower() in HIDE or bool(HIDDEN_STYLE.search(el.get("style") or ""))


def _text(el, out: list) -> None:
    if not isinstance(el.tag, str):              # a comment or a processing instruction: not printed
        return
    if hidden(el):
        return
    tag = el.tag.lower()
    blk = tag in BLOCK
    if blk:
        out.append(" ")
    if el.text:
        out.append(el.text)
    for ch in el:
        _text(ch, out)
        if ch.tail:                              # the text after a child belongs to this element, even when the child is hidden
            out.append(ch.tail)
    if blk:
        out.append(" ")


def visible(el) -> str:
    out: list = []
    _text(el, out)
    return " ".join("".join(out).translate(DROP).replace("\xa0", " ").split())


def table_spans(t: str) -> list:
    """(start, end) of every <table>...</table> in the raw text, nesting respected; end is after the closing tag."""
    spans, stack = [], []
    for m in re.finditer(r"<(/?)table\b[^>]*>", t, re.I):
        if not m[1]:
            stack.append(m.start())
        elif stack:
            spans.append((stack.pop(), m.end()))
    return spans


def in_markup(t: str, pos: int, lo: int) -> bool:
    """True when the raw position sits inside a tag (an attribute) or an HTML comment, not in printed text."""
    lt, gt = t.rfind("<", lo, pos), t.rfind(">", lo, pos)
    if lt > gt:
        return True
    c0 = t.rfind("<!--", lo, pos)
    return c0 >= 0 and t.find("-->", c0, pos) < 0


class TableTree:
    """One filing: tables found once, each table parsed once with a marker at every mention inside it."""

    def __init__(self, t: str, key: str):
        self.t, self.key = t, key
        self.spans = sorted(table_spans(t))
        self.parsed: dict = {}

    def table_of(self, pos: int):
        """The innermost table holding the position."""
        best = None
        for a, z in self.spans:
            if a > pos:
                break
            if pos < z and (best is None or a > best[0]):
                best = (a, z)
        return best

    def _parse(self, a: int, z: int) -> dict:
        if a in self.parsed:
            return self.parsed[a]
        s = self.t[a:z]
        cuts = [m.start() for m in re.finditer(self.key, s, re.I) if not in_markup(s, m.start(), 0)]
        parts, last = [], 0
        for i, c in enumerate(cuts):
            parts += [s[last:c], f"{MARK_A}{i}{MARK_Z}"]
            last = c
        parts.append(s[last:])
        try:
            root = LH.fromstring("".join(parts))
        except (etree.ParserError, ValueError):
            self.parsed[a] = None
            return None
        if not isinstance(root.tag, str) or root.tag.lower() != "table":
            found = root.find(".//table")
            if found is None:
                self.parsed[a] = None
                return None
            root = found
        rows, where, occupied = [], {}, {}
        own = [tr for tr in root.iter("tr") if next(tr.iterancestors("table"), None) is root]
        for ri, tr in enumerate(own):
            if hidden(tr) or any(hidden(x) for x in tr.iterancestors() if x is not root and next(x.iterancestors("table"), None) is root):
                rows.append(None)                    # a hidden row: not printed
                for mk in MARK.findall("".join(tr.itertext())):
                    where[int(mk)] = ("hidden", ri)
                continue
            g, col = [], 0
            for cell in tr:
                if not isinstance(cell.tag, str) or cell.tag.lower() not in ("td", "th"):
                    continue
                while occupied.get((ri, col)):
                    col += 1
                span = _int(cell.get("colspan"))
                rspan = _int(cell.get("rowspan"))
                for k in range(1, rspan):            # the columns this cell keeps in the rows below
                    for cc in range(col, col + span):
                        occupied[(ri + k, cc)] = True
                if hidden(cell):
                    col += span
                    continue
                txt = visible(cell)
                for mk in MARK.findall(txt):
                    where[int(mk)] = ("row", ri)
                txt = " ".join(MARK.sub("", txt).split())
                if txt:
                    g.append((col, col + span - 1, txt))
                col += span
            rows.append(g)
            for mk in MARK.findall("".join(tr.itertext())):   # in the row's markup but not in its printed cells: a hidden
                where.setdefault(int(mk), ("hidden", ri))     # cell or span (browsers move stray text out of the table)
        res = {"rows": rows, "where": where, "cuts": cuts}
        self.parsed[a] = res
        return res

    def rows_at(self, pos: int):
        """(table start, rows, index of the row holding the mention) or a reason string when the mention is not in a printed
        table row: 'markup' (inside a tag or comment), 'hidden', 'no table', 'unparsed'. Hidden rows are None in rows."""
        tz = self.table_of(pos)
        if tz is None:
            return "no table"
        a, z = tz
        if in_markup(self.t, pos, a):
            return "markup"
        p = self._parse(a, z)
        if p is None:
            return "unparsed"
        try:
            i = p["cuts"].index(pos - a)
        except ValueError:
            return "markup"
        w = p["where"].get(i)
        if w is None:
            return "no row"
        if w[0] == "hidden":
            return "hidden"
        return a, p["rows"], w[1]


def _int(x) -> int:
    try:
        return max(1, min(int(str(x).strip().strip('"\'')), 200))
    except (TypeError, ValueError):
        return 1

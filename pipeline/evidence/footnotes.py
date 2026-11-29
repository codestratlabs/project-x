#!/usr/bin/env python3
"""Footnote marks of an evidence row and what each one means, as printed in the filing (rules only, no model).

A schedule row often carries marks after a name or a label: "Databricks, Inc. Series F†(1)(2)", "First Lien(5) -
Undrawn", "Common Shares*". The filing prints what each mark means in a legend, usually under the schedule:
"† Non-income producing security", "(5) Unfunded commitment". This step reads every HTML / text-layout evidence row,
takes the marks printed in its cells, finds each mark's legend in the same filing after the row, and copies the legend
text as printed.

    python pipeline/evidence/footnotes.py <company>      -> out/<co>/evidence/footnotes.csv
        evidence_id, marks, meanings, status

Rules
  * A mark is a symbol (* † ‡ § ¶ # ^ ~ Δ ∆ ◊ π @, each one its own mark, "**" one mark; not "+": "S+" is SOFR plus) or a short parenthesised token ((1), (12),
    (a), (aa), (iv)) printed right after a letter, a closing bracket, a full stop or a per cent sign. A number in
    brackets inside an amount cell ("(2,524)") is a negative amount, not a mark.
  * The legend is the first place after the row, in the same schedule (before the next statement, the notes or an Item
    of the form), where the mark starts a line of the filing's visible text and is followed by words: "† Non-income
    producing security." / "(5) The investment is ...". Its text goes on over the next lines to the end of its sentence
    (at most 500 characters) and stops where the next mark starts a line.
  * Not found after the row: "not found in the filing" (nothing guessed). A PDF filing is not read here.
  * Each meaning is a verbatim piece of the filing's visible text.
"""
from __future__ import annotations

import collections
import csv
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prose_reader as P  # noqa: E402

SYM = "*†‡§¶#^~Δ∆◊π"
MARK = re.compile(r"(?<=[A-Za-z.)\]%’'])\s?([" + re.escape(SYM) + r"]{1,3}|\((?:\d{1,2}|[a-z]{1,2}|[ivx]{1,4})\))")
MAX_LEGEND = 500


SYMTOK = r"(?:\*{1,3}|†{1,3}|‡{1,3}|§{1,2}|¶|#|\^|~|Δ|∆|◊|π|@)"     # one symbol (a run of the same one: "**")
TOK = r"(?:" + SYMTOK + r"|\((?:\d{1,2}|[a-z]{1,2}|[ivx]{1,4})\))"
MARKRX = re.compile(r"(?:(?<=[A-Za-z.)\]%’',\s*†‡§¶#^~Δ∆◊π@])|^)(" + TOK + r")(?=[\s\-–—,;:(*†‡§¶#^~Δ∆◊π@]|$)")   # glued to a word, or standing alone


def marks_of(raw: str) -> list:
    """The footnote marks printed in a row (cells joined by ' | '), in printed order, each once: a mark glued to a word
    ("First Lien(5) - Undrawn", "Common Shares†") or standing alone in a cell that has words ("Cost $2,194 (1) (2)(3)").
    A cell that is an amount ("(2,524)", "$1,000") has no marks: its brackets are a negative sign."""
    out = []
    for cell in raw.split("|"):
        cell = cell.strip()
        if not cell or re.fullmatch(r"[-−–]?\(?\$?\s*\(?[\d,.]+\)?%?", cell) or not re.search(r"[A-Za-z]{2}", cell):
            continue
        for m in MARKRX.finditer(cell):
            if re.search(r"[A-Za-z]", cell[:m.start()]) and m.group(1) not in out:
                out.append(m.group(1))
    return out


def lines_text(t: str) -> str:
    """The filing's visible text, one block (paragraph, cell, line) per line: hidden parts out, tags out, entities in."""
    t = P.HIDDEN.sub(" ", t)
    t = P.BLOCK.sub("\n", t)
    t = html.unescape(re.sub(r"<[^>]*>", " ", t)).replace("\xa0", " ").replace("\u200b", "").replace("\u200c", "")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return "\n".join(x.strip() for x in t.split("\n") if x.strip())


SECTION = re.compile(r"(?mi)^(?:item\s+\d+[a-z]?\b|notes?\s+to\s+(?:the\s+)?(?:consolidated\s+)?(?:schedules?|financial\s+statements)|"
                     r"statements?\s+of\s+(?:assets\s+and\s+liabilities|operations|changes\s+in\s+net\s+assets)|"
                     r"report\s+of\s+independent\s+registered)")
MAX_LINES = 3000                                       # a schedule's legend is printed within this many lines after the row
ROWLIKE = re.compile(r"—\s*\d+(?:\.\d+)?%|\(Acquired\s+\d|\bcost:?\s*\$\s?[\d,]+\)|\.{4,}|\d{1,3}(?:,\d{3})+\s+\d{1,3}(?:,\d{3})+", re.I)   # a row of the schedule
STARTS_MARK = re.compile(r"^" + TOK + r"(?:\s|$)")


def legend(text: str, mark: str, start: int) -> str:
    """The legend of mark in the same schedule as the row: after position start, before the next section of the
    filing (a statement, the notes, an Item of the form) and within MAX_LINES lines. A legend is a line that starts with
    the mark and goes on with words ("† Non-income producing security."), or a line that is only the mark followed by a
    line of words (a legend laid out as a table). Its text goes on over the next lines until it ends a sentence or the
    next mark starts a line, at most MAX_LEGEND characters. '' when none."""
    sec = SECTION.search(text, start)
    end = sec.start() if sec else len(text)
    nl = [k for k, ch in enumerate(text[start:end]) if ch == "\n"]
    if len(nl) > MAX_LINES:
        end = start + nl[MAX_LINES]
    esc = re.escape(mark)
    pat = re.compile(r"(?m)^" + esc + r"(?:[ ]+|[ ]*\n)(?=[A-Z“\"][A-Za-z’'“\"\-]+[ ,.;:\n])")
    for m in pat.finditer(text, start, end):
        lines = text[m.end():end].split("\n")
        txt = lines[0].strip()
        for nxt in lines[1:]:
            nxt = nxt.strip()
            if re.search(r"[.;:]$", txt) or not nxt or STARTS_MARK.match(nxt) or len(txt) >= MAX_LEGEND:
                break
            txt += " " + nxt
        if ROWLIKE.search(txt):                       # a schedule row (or a sector heading) that starts with a mark: not a legend
            continue
        if len(txt) > MAX_LEGEND:
            cut = [x.end() for x in re.finditer(r"(?<=[a-z0-9)\]”\"])\.(?=\s)", txt[:MAX_LEGEND])]
            txt = txt[:cut[-1]] if cut else txt[:MAX_LEGEND]
        return f"{mark} {txt}"
    return ""


def main() -> None:
    import paths as px
    csv.field_size_limit(10**9)
    co = sys.argv[1]
    ev = px.OUT / co / "evidence"
    key = re.compile(json.loads(px.config_path(co).read_text(encoding="utf-8"))["company"]["name_regex"], re.I)
    rows = [r for r in csv.DictReader(open(ev / "evidence_rows.csv", encoding="utf-8")) if r["method"] in ("table", "text layout", "iXBRL tag")]
    printed = {x["evidence_id"]: x["printed_row"] for x in csv.DictReader(open(ev / "ixbrl_printed.csv", encoding="utf-8"))} if (ev / "ixbrl_printed.csv").exists() else {}
    paths = {r["sec_url"]: px.DUMPS / m.name.replace("_manifest.csv", "") / r["file"] for m in px.DUMPS.glob(f"{co}*_manifest.csv")
             for r in csv.DictReader(open(m, encoding="utf-8"))}
    out, n, cur, vis = [], collections.Counter(), None, ""
    for r in sorted(rows, key=lambda r: r["url"]):
        raw = printed.get(r["evidence_id"], "") if r["method"] == "iXBRL tag" else r["raw"]
        mk = marks_of(raw or "")
        if not mk:
            continue
        url = r["url"].split("#")[0]
        p = paths.get(url)
        if p is None or not p.exists() or p.suffix.lower() not in (".htm", ".html", ".txt"):
            out.append({"evidence_id": r["evidence_id"], "marks": " ".join(mk), "meanings": "", "status": "filing not read (not HTML)"})
            n["not HTML"] += 1
            continue
        if url != cur:
            t = p.read_text(encoding="utf-8", errors="ignore")
            t = re.sub(r"</?(?:table|tr|td|th)\b", lambda x: x[0].lower(), t, flags=re.I)   # same text the scan read
            vis, cur, offs = lines_text(t), url, {}
        name = re.sub(r"\s+", " ", (raw.split("|")[0] if "|" in raw else raw)).strip()[:80]
        pos = int(r["table"]) if r["method"] == "table" and str(r["table"]).isdigit() else 0
        if pos not in offs:                                   # where the row's table starts in the visible text
            offs[pos] = len(lines_text(t[:pos])) if pos else 0
        at = vis.find(name, max(0, offs[pos] - 200)) if name else -1
        if at < 0:                                            # the row's cells are printed on several lines: its company name
            k = key.search(vis, max(0, offs[pos] - 200))
            at, name = (k.start(), k.group(0)) if k else (-1, "")
        start = at + len(name) if at >= 0 else offs[pos]
        means, miss = [], []
        for x in mk:
            g = legend(vis, x, start)
            (means.append(g) if g else miss.append(x))
        status = "all found" if not miss else ("not found in the filing: " + " ".join(miss)) + (" (others found)" if means else "")
        n["all found" if not miss else "some not found" if means else "none found"] += 1
        out.append({"evidence_id": r["evidence_id"], "marks": " ".join(mk), "meanings": " ‖ ".join(means), "status": status})
    with open(ev / "footnotes.csv", "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, ["evidence_id", "marks", "meanings", "status"])
        w.writeheader()
        w.writerows(out)
    print(f"footnotes: {len(out)} rows with marks:", dict(n))


if __name__ == "__main__":
    main()

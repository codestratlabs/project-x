"""Company-finder verdicts per filing, for the steps that find the company by its name pattern alone (evidence tables).

A filing is a look-alike when company_finder.py dropped every mention of the name in it (its --llm-disambiguate check, or the
name-tail rule when switched on, said the name belongs to another organisation, e.g. "Horizon3 Investment Management LLP" for
Horizon3 AI) and kept none. A drop only for lack of context (a bare name in a list) does not count as another organisation.
A filing where the finder found the name nowhere as a whole name (no mention kept or dropped) is set aside too (unmatched),
when finder output exists. The reason shown is then made precise from the rows' own text (precise): a word split in the text
("summ arize"), or another company's trademark ("Arize®"); which filings are set aside does not change.

Reads the finder's output for each dump folder from the finder output folders (paths.finder_run_dirs: <PX_FINDER_ROOT>/out/<folder>*/
or <PX_FINDER_ROOT>/<run>/out/<folder>_*/), in either naming: <folder>.csv + <folder>_dropped.csv (--out <folder>.csv), or
<folder>_mentions.csv + <folder>_mentions_dropped.csv (--out <folder>_mentions.csv, the README's command).
"""
from __future__ import annotations

import collections
import csv
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # pipeline/: paths.py
import paths as px  # noqa: E402

ACC = re.compile(r"(\d{10}-\d{2}-\d{6}|SECWEB-[A-Za-z0-9-]+)")   # SECWEB-: SEC documents without an EDGAR accession (tools/download_sec_comments.py)
# a drop whose reason is that the excerpt gives no context ("the excerpt only contains the word 'Kalshi' with no context",
# a name in a list of brokers) says nothing about another organisation: it is no evidence of a look-alike
UNSURE = re.compile(r"no (?:additional |further |other )?context|without (?:any |further |additional |more )?context|not possible to (?:determine|tell)"
                    r"|\bunclear\b|not clear|cannot (?:be )?(?:determined|confirmed)|as an example", re.I)
csv.field_size_limit(10**8)


def verdicts(folders: list) -> dict:
    """accession -> {"kept": n, "dropped": n, "names": Counter of the longer names the dropped mentions sat in}."""
    out: dict = collections.defaultdict(lambda: {"kept": 0, "dropped": 0, "unsure": 0, "names": collections.Counter()})
    for f in folders:
        for d in px.finder_run_dirs(f):
            for stem in (f, f"{f}_mentions"):
                for name, kind in ((f"{stem}.csv", "kept"), (f"{stem}_dropped.csv", "dropped")):
                    p = d / name
                    if not p.exists():
                        continue
                    with open(p, newline="", encoding="utf-8") as fh:
                        for r in csv.DictReader(fh):
                            m = ACC.search(Path(r.get("document") or "").name)
                            if not m:
                                continue
                            e = out[m.group(1)]
                            e[kind] += int(r.get("mention_count") or 1) if kind == "kept" else 1
                            if kind == "dropped" and r.get("longer_name"):
                                e["names"][r["longer_name"]] += 1
                            if kind == "dropped":
                                try:
                                    why = (json.loads(r.get("extras") or "{}").get("llm_disambiguation") or {}).get("reason", "")
                                except ValueError:
                                    why = ""
                                e["unsure"] += bool(UNSURE.search(why))
    return dict(out)


def lookalikes(folders: list) -> dict:
    """accession -> short reason, for filings whose every finder mention was dropped. Prints how many filings had a verdict, so an empty
    result is visible (no finder output found) rather than silent."""
    v = verdicts(folders)
    look = {acc: "look-alike name: company-finder judged every mention in this filing to be another company{}".format(   # no count: it counts
                f" (e.g. {e['names'].most_common(1)[0][0]})" if e["names"] else "")                                  # passages, the sheet lists sentences
            for acc, e in v.items() if e["dropped"] > e["unsure"] and not e["kept"]}
    print(f"company-finder verdicts: {len(v)} filing(s) seen in {', '.join(folders)}; {len(look)} look-alike filing(s)"
          + ("" if v else f" (no finder output found under {px.FINDER_ROOT}: no filing is set aside)"), flush=True)
    return look


NO_MENTION = "no mention: company-finder found the company's name nowhere in this filing (the name pattern matched letters only, e.g. a word split in the text)"


def unmatched(folders: list, accessions) -> dict:
    """accession -> reason, for filings in which company-finder kept no mention of the company, so they name it nowhere as a whole
    name: the evidence scan's name pattern matched only letters there (a word split in the text, "summ arize", "s umm arize d"; or a
    trademark read as "Arizetm"; precise says which from the rows). Empty when no finder output is found (then nothing is set aside,
    as for lookalikes)."""
    v = verdicts(folders)
    if not v:
        return {}
    out = {a: NO_MENTION for a in set(accessions) if a and not v.get(a, {}).get("kept") and not v.get(a, {}).get("dropped")}
    print(f"filings with no company-finder mention set aside: {len(out)}", flush=True)
    return out


# The finder's verdict says only that the name is not the company in a filing; the rows' own text can say why. The workbook shows
# one reason per filing, so a reason below replaces the finder's only when every row listed for the filing shows it.
SPLIT = 'split word: the name pattern matched only letters inside "{}", an ordinary word split in the filing\'s text, not a name'
BRAND = "trademark: the filing prints the name with a trademark mark (\"{}\"): another company's brand or trademark"
# a trademark mark written after the name: "Arize®", "Arize™", "Arize(tm)", "Arize (TM)", "Arizetm" (a superscript ™ read as "tm")
MARK = re.compile(r"\s?(?:[®™]|\((?:tm|r)\)|tm\b)", re.I)
# words that stand before a name written in lower case ("such as kalshi", "see arize.com"): a whole word, not a piece of a split one
COMMON = set("a an the of to in on at by for from with into via per as and or nor but than such see use using visit our its your their "
             "this that".split())


def row_reason(key: str, text: str) -> tuple:
    """What one row's text shows of the name (key: the company's name pattern): ("brand", "Arize®") when it prints the name with a
    trademark mark, ("split", "summ arize") when the pattern finds only letters inside ordinary words, else ("", "")."""
    whole, seen = {m.span() for m in re.finditer(key, text, re.I)}, []
    for m in re.finditer(key.replace(r"\b", ""), text, re.I):      # without its word boundaries: also letters inside a word ("summarize")
        a, b = m.span()
        tm = MARK.match(text, b)
        if tm:
            seen.append(("brand", text[a:tm.end()]))
            continue
        # a name is written with a capital: its letters in lower case, with lower-case letters joined to them, are a piece of an
        # ordinary word. Joined on the page where the pattern needs a word boundary (the filing's code splits "summ|arize|d", the page
        # shows "summarized"), or one space after a piece of the word (a PDF text layer that splits "summ arize")
        glued = (a, b) not in whole
        pre = re.search(r"[^\W\d_]+$" if glued else r"(?<![^\W\d_])([a-z]+) $", text[:a])
        if pre and not glued and (pre[1] in COMMON or re.match(r"\.[a-z]", text[b:])):
            pre = None                                                 # a word before the name, or a web address: not split
        post = re.match(r"[a-z]+", text[b:]) if glued else None
        if m[0] == m[0].lower() != m[0].upper() and (pre or post):
            seen.append(("split", text[pre.start() if pre else a:b + (post.end() if post else 0)]))   # as printed: the row shows it
        else:
            seen.append(("", m[0]))                                    # the name written as a name
    if any(k == "brand" for k, _ in seen):                             # "Arize Assets ... Arize® products": the brand, named twice
        return next(x for x in seen if x[0] == "brand")
    return seen[0] if seen and all(k == "split" for k, _ in seen) else ("", "")


def precise(look: dict, texts: dict, key: str) -> dict:
    """look (accession -> reason) with a filing's reason replaced by what the text of every row listed for it shows (texts: accession
    -> the text of each row): a word split in the text -> SPLIT, the name with a trademark mark -> BRAND. A filing whose rows differ
    (a trademark in one sentence, the bare name in a table cell) keeps its reason; the set of filings is unchanged."""
    out, n = dict(look), collections.Counter()
    for acc in look:
        got = [row_reason(key, t) for t in texts.get(acc, [])]
        kind = {k for k, _ in got}
        if kind in ({"split"}, {"brand"}):
            k = kind.pop()
            out[acc] = (SPLIT if k == "split" else BRAND).format(collections.Counter(q for _, q in got).most_common(1)[0][0])
            n[k] += 1
    print(f"reasons from the rows' own text: {n['split']} filing(s) a word split in the text, {n['brand']} a trademark", flush=True)
    return out

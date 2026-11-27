"""Company-finder verdicts per filing, for the steps that find the company by its name pattern alone (evidence tables).

A filing is a look-alike when company_finder.py dropped every mention of the name in it (its --llm-disambiguate check, or the
name-tail rule when switched on, said the name belongs to another organisation, e.g. "Horizon3 Investment Management LLP" for
Horizon3 AI) and kept none. A drop only for lack of context (a bare name in a list) does not count as another organisation.
A filing where the finder found the name nowhere as a whole name (no mention kept or dropped) is set aside too (unmatched),
when finder output exists.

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

ACC = re.compile(r"(\d{10}-\d{2}-\d{6})")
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
    name: the evidence scan's name pattern matched only letters there (a PDF text layer that splits "summ arize", "s umm arize d").
    Empty when no finder output is found (then nothing is set aside, as for lookalikes)."""
    v = verdicts(folders)
    if not v:
        return {}
    out = {a: NO_MENTION for a in set(accessions) if a and not v.get(a, {}).get("kept") and not v.get(a, {}).get("dropped")}
    print(f"filings with no company-finder mention set aside: {len(out)}", flush=True)
    return out

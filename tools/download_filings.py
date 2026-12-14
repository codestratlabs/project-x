#!/usr/bin/env python3
"""Step 0: download every filing that EDGAR full-text search finds for the company's name and aliases (all forms, 2001 on).

    export SEC_USER_AGENT="your-org contact@your-domain"
    python tools/download_filings.py databricks                     # terms: config "name" + company.aliases
    python tools/download_filings.py databricks --term "Databricks Inc" --skip-forms NPORT-P,NPORT-P/A --dumps DIR

Terms come from pipeline/config/<co>.json ("name" and company.aliases), plus any --term. Search ignores punctuation and case,
so "Heal, Inc." and "Heal Inc" are one query. N-PORT's XML is skipped by default (nport.py reads it as structured data);
its HTML documents, such as the schedule of investments filed with it, are downloaded and read like any filing.
Writes
    <dumps>/<co>/<form>/<accession>_<file>        one file per hit (the hit is a document: exhibits come as their own hit)
    <dumps>/<co>_manifest.csv                      file,form,file_date,accession,filer,sec_url,index_url,status
    <dumps>/<co>_fts_hits.csv                      every hit with the term(s) that found it, skipped forms included
Resumable: files already on disk are kept, failed ones are retried on the next run. At most 5 requests/s.
With --only-terms the new rows are merged into the existing manifest and hit list (keyed by file), so a run for one
extra phrase does not drop the filings found before.

Filer short names (second pass, on by default; --no-short-names turns it off). A filer often defines its own short name
for the company once ("Arize AI, Inc. (“Arize”)") and then writes only that ("the Arize acquisition"), so a search
for the full name misses those filings. After the downloads, each filing found is read for such a definition: one of the
search terms, maybe followed by Inc./LLC/Corp., then a quoted name in parentheses whose words all come from that term
("Arize" from "Arize AI"; "the Company", "the Borrower" are not). The short name is then searched only in that filer's
own filings (full-text search by CIK), so it brings in the filer's other filings about the company and no look-alikes.
    <dumps>/<co>_short_names.csv                   cik,filer,short_name,full_name,defined_in   (the definitions found)
Hits of the second pass carry the term "<short name> [short name of <full name> defined by CIK <cik>]".
"""
import html
import argparse
import csv
import datetime as dt
import io
import json
import re
import urllib.parse
from pathlib import Path

import sys

import sec_http as sec

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root: registry/
import registry  # noqa: E402

# Every SEC address and setting comes from registry/sources.json (source "sec", dataset "filings"); main() reads it.
# These module values are only the fallbacks the tests see when they import this file without running it.
EFTS = "https://efts.sec.gov/LATEST/search-index"
CAP = 10000                                          # EFTS returns at most 10,000 hits per query; longer ranges are split
FILE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/{file}"
INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/{accession}-index.html"


def search(term: str, s: dt.date, e: dt.date, hits: dict, cik: str = "", label: str = "") -> int:
    """All hits of one phrase in [s, e] (only the filings of cik when given); a range over the cap is halved until each part
    fits. label: the term as recorded on the hit (default: the phrase)."""
    q = {"q": f'"{term}"', "dateRange": "custom", "startdt": s.isoformat(), "enddt": e.isoformat(), **({"ciks": cik} if cik else {})}
    first = sec.get(f"{EFTS}?{urllib.parse.urlencode(q)}").json()["hits"]
    total = first["total"]["value"]
    if (total >= CAP or first["total"].get("relation") == "gte") and s < e:
        mid = s + (e - s) / 2
        return search(term, s, mid, hits, cik, label) + search(term, mid + dt.timedelta(days=1), e, hits, cik, label)
    term = label or term
    if total >= CAP:
        print(f"  {term!r} {s}: over {CAP} hits in one day, list is cut", flush=True)
    n, page = 0, first["hits"]
    while page:
        for h in page:
            src = h["_source"]
            x = hits.setdefault(h["_id"], {"id": h["_id"], "file": h["_id"].split(":", 1)[1], "form": src.get("form") or (src.get("root_forms") or ["?"])[0],
                                           "file_date": src.get("file_date", ""), "accession": src.get("adsh") or h["_id"].split(":", 1)[0],
                                           "cik": (src.get("ciks") or ["0"])[0], "filer": (src.get("display_names") or [""])[0], "terms": []})
            if term not in x["terms"]:
                x["terms"].append(term)
        n += len(page)
        if n >= min(total, CAP):
            break
        page = sec.get(f"{EFTS}?{urllib.parse.urlencode({**q, 'from': n})}").json()["hits"]["hits"]
    return n


SUFFIX = r"(?:,?\s+(?:Inc|Incorporated|LLC|L\.L\.C|Corp|Corporation|Co|Company|Ltd|Limited|L\.?P|PBC|plc)\.?)*"
WORDS = lambda t: re.findall(r"[a-z0-9]+", t.lower())    # noqa: E731


def short_names(text: str, terms: list) -> set:
    """(short name, full name) pairs a document defines: a term (maybe + Inc./LLC/...) and a quoted name in parentheses
    whose words all come from the term and are fewer: "Arize AI, Inc. ("Arize")" -> ("Arize", "Arize AI")."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text)
    out = set()
    for t in terms:
        tw = WORDS(t)
        if len(tw) < 2:                                  # a one-word name has no shorter form to learn
            continue
        full = r"\W+".join(map(re.escape, tw))
        for m in re.finditer(rf"\b{full}\.?{SUFFIX}\s*\(\s*(?:the\s+|hereinafter\s+|together\s+with\s+its\s+subsidiaries,?\s+)?[\"\u201c\u2018']([^\"\u201d\u2019']{{2,40}})[\"\u201d\u2019']", text, re.I):
            sw = WORDS(m[1])
            if sw and len(sw) < len(tw) and set(sw) <= set(tw):
                out.add((m[1].strip(), t))
    return out


OWN_FORM_D = {"D", "D/A"}


def own_form_d(form: str, filer_cik, company_cik) -> bool:
    """The company's own Form D notice (filed under its own CIK). Not downloaded: its data comes from the Form D
    database (sources/formd_db.py, records.py) into the Form D sheets, so it is not read again as a filing."""
    try:
        return bool(company_cik) and form.strip().upper() in OWN_FORM_D and int(filer_cik) == int(company_cik)
    except (TypeError, ValueError):
        return False


def write_csv(p: Path, head: list, rows: list, key, merge: bool, order, drop=None) -> int:
    """Atomic write; with merge, rows already in the file stay unless a new row has the same key (then sorted by date,
    accession, file, as a full run writes them), or drop(row) is true. Returns rows written."""
    if merge and p.exists():
        new = {key(r) for r in rows}
        old = [r for r in csv.reader(open(p, encoding="utf-8")) if r][1:]
        old = [r for r in old if not (drop and drop(r))]
        rows = sorted([r for r in old if key(r) not in new] + rows, key=order)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(head)
    w.writerows(rows)
    sec.write_atomic(p, buf.getvalue().encode("utf-8"))
    return len(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("company", help="config / folder name, e.g. databricks")
    ap.add_argument("--config", default="", help="default: pipeline/config/<company>.json")
    ap.add_argument("--term", action="append", default=[], help="extra search phrase (repeatable)")
    ap.add_argument("--only-terms", action="store_true", help="search only the --term phrases, not the config name and aliases")
    ap.add_argument("--skip-forms", default=None, help="comma list of forms whose XML is listed but not downloaded ('' = none); default: registry skip_forms")
    ap.add_argument("--skip-all-files", action="store_true",
                    help="skip every file of the --skip-forms forms, not only their XML (for outputs that never read those forms,"
                         " e.g. the string-match sheet)")
    ap.add_argument("--dumps", default=str(sec.px.DUMPS))
    ap.add_argument("--start", default=None, help="first filing date searched (full-text search starts in 2001); default: registry start")
    ap.add_argument("--list-only", action="store_true", help="write the hit list, download nothing")
    ap.add_argument("--no-short-names", action="store_true", help="skip the second pass (each filer's own short name for the company)")
    ap.add_argument("--keep-own-form-d", action="store_true", help="also download the company's own Form D notices (default: left out; the Form D sheets come from the database)")
    a = ap.parse_args()
    global EFTS, CAP, FILE_URL, INDEX_URL
    reg = registry.dataset("sec", "filings")             # registry/sources.json: what to fetch and from where
    EFTS, CAP, FILE_URL, INDEX_URL = reg["search_url"], int(reg.get("search_cap", CAP)), reg["file_url"], reg["index_url"]
    if a.skip_forms is None:
        a.skip_forms = ",".join(reg.get("skip_forms", []))
    if a.start is None:
        a.start = reg.get("start", "2001-01-01")
    if not reg.get("short_names", True):
        a.no_short_names = True
    if not reg.get("leave_out_own_form_d", True):
        a.keep_own_form_d = True
    sec.user_agent()
    terms = list(a.term)
    if not a.only_terms:
        cfg = sec.load_config(a.company, a.config)
        terms = [cfg.get("name", "")] + list(cfg.get("company", {}).get("aliases", [])) + terms
    key = lambda t: " ".join(re.findall(r"\w+", t.lower()))   # noqa: E731  the search's own normalisation
    uniq = {}
    for t in terms:
        if key(t) and key(t) not in uniq:
            uniq[key(t)] = t.strip()
    if not uniq:
        raise SystemExit("no search terms: set \"name\" / company.aliases in the config or pass --term")
    skip = {f.strip().upper() for f in a.skip_forms.split(",") if f.strip()}
    try:                                                 # the company's own CIK: its own Form D notices are not downloaded
        own_cik = "" if a.keep_own_form_d else str(sec.load_config(a.company, a.config).get("company", {}).get("cik", "") or "")
    except (SystemExit, Exception):                      # noqa: BLE001  no config (a --term-only run)
        own_cik = ""
    dumps = Path(a.dumps)
    dest = dumps / a.company
    dest.mkdir(parents=True, exist_ok=True)
    hits: dict = {}
    for t in uniq.values():
        n = search(t, dt.date.fromisoformat(a.start), dt.date.today(), hits)
        print(f"{t!r}: {n} hits, {len(hits)} distinct so far", flush=True)
    def fetch(x) -> tuple:
        """(manifest row, downloaded now?) of one hit; the form's structured XML in skip is not fetched (None)."""
        if x["form"].upper() in skip and (a.skip_all_files or x["file"].lower().endswith(".xml")):
            return None, False                           # the form's structured XML (N-PORT: nport.py reads it); its HTML documents are read as filings
        if own_form_d(x["form"], x["cik"], own_cik):
            return None, False                           # the company's own Form D notice: in the Form D sheets from the database
        acc = x["accession"]
        parts = {"cik": int(x["cik"]), "accession": acc, "accession_nodash": acc.replace("-", ""), "file": x["file"]}
        url, index = FILE_URL.format(**parts), INDEX_URL.format(**parts)
        rel = f"{x['form'].replace('/', '-')}/{acc}_{x['file']}"
        path, status, now = dest / rel, "ok", False
        # unique key = accession + file name (registry unique_key, refresh "never"): a filed document never changes, so a
        # file already on disk and not empty is not fetched again
        if not (path.exists() and path.stat().st_size > 0) and not a.list_only:
            r = sec.get(url)
            if r is not None and r.status_code == 200 and r.content:
                sec.write_atomic(path, r.content)
                now = True
            else:
                status = f"HTTP {getattr(r, 'status_code', 'none')}"
        return [rel, x["form"], x["file_date"], acc, x["filer"], url, index, status], now

    defs, got_first = {}, 0
    if not a.no_short_names and not a.list_only:
        full = list(uniq.values())
        for x in sorted(hits.values(), key=lambda x: (x["file_date"], x["id"])):
            row, now = fetch(x)
            got_first += now
            p = dest / row[0] if row else None
            if p is None or not p.exists() or p.suffix.lower() not in (".htm", ".html", ".txt", ".xml"):
                continue
            for sn, fn in short_names(p.read_text(encoding="utf-8", errors="ignore"), full):
                if key(sn) not in uniq:                  # a name already searched everywhere needs no filer-only pass
                    defs.setdefault((x["cik"], key(sn)), (x["cik"], x["filer"], sn, fn, f"{x['accession']}:{x['file']}"))
        for cik, filer, sn, fn, where in defs.values():
            before = len(hits)
            n = search(sn, dt.date.fromisoformat(a.start), dt.date.today(), hits, cik, f"{sn} [short name of {fn} defined by CIK {cik}]")
            print(f"{sn!r} in the filings of {filer or cik} (it defines {sn!r} = {fn!r} in {where}): {n} hits, {len(hits) - before} new", flush=True)
        try:                                             # the readers find mentions with the config's name_regex
            rx = sec.load_config(a.company, a.config).get("company", {}).get("name_regex", "")
        except (SystemExit, Exception):                  # noqa: BLE001  no config (a --term-only run): nothing to check
            rx = ""
        for d in defs.values():
            if rx and not re.search(rx, d[2], re.I):
                print(f"WARNING: the config's name_regex {rx!r} does not match the short name {d[2]!r}: the evidence steps "
                      f"will not find its mentions; widen name_regex", flush=True)
        write_csv(dumps / f"{a.company}_short_names.csv", ["cik", "filer", "short_name", "full_name", "defined_in"],
                  [list(d) for d in defs.values()], lambda r: (r[0], r[2]), a.only_terms, lambda r: (r[0], r[2]))
    order = sorted(hits.values(), key=lambda x: (x["file_date"], x["id"]))
    merge = a.only_terms                             # a partial search adds to the lists, it does not replace them
    hits_rows = [[x["accession"], x["file"], x["form"], x["file_date"], x["filer"], "|".join(x["terms"])] for x in order]
    if merge and (dumps / f"{a.company}_fts_hits.csv").exists():   # a hit found again keeps the terms that found it before
        old = {(r[0], r[1]): r[5] for r in list(csv.reader(open(dumps / f"{a.company}_fts_hits.csv", encoding="utf-8")))[1:] if len(r) > 5}
        for r in hits_rows:
            r[5] = "|".join(dict.fromkeys([t for t in old.get((r[0], r[1]), "").split("|") if t] + r[5].split("|")))
    n_hits = write_csv(dumps / f"{a.company}_fts_hits.csv", ["accession", "file", "form", "file_date", "filer", "terms"], hits_rows,
                       lambda r: (r[0], r[1]), merge, lambda r: (r[3], r[0], r[1]))
    if a.list_only:
        print(json.dumps({"hits": len(hits), "terms": list(uniq.values()), "hit_list_rows": n_hits}))
        return
    rows, got = [], got_first
    for x in order:
        row, now = fetch(x)
        if row is None:
            continue
        got += now
        if now and got % 25 == 0:
            print(f"  downloaded {got}", flush=True)
        rows.append(row)
    own_cik_of = lambda r: (re.search(r"/edgar/data/(\d+)/", r[5]) or [None, ""])[1] if len(r) > 5 else ""   # noqa: E731  CIK in the sec_url
    man_path = dumps / f"{a.company}_manifest.csv"
    other = []                                           # rows of SEC documents without an accession (rule filings, comment letters:
    if not merge and man_path.exists():                  # tools/download_sec_comments.py) stay in the manifest
        other = [r for r in list(csv.reader(open(man_path, encoding="utf-8")))[1:] if len(r) > 3 and r[3].startswith("SECWEB-")]
    n_man = write_csv(dumps / f"{a.company}_manifest.csv", ["file", "form", "file_date", "accession", "filer", "sec_url", "index_url", "status"],
                      rows + other, lambda r: r[0], merge, lambda r: (r[2], r[3], r[0].split("_", 1)[-1]),
                      drop=lambda r: own_form_d(r[1], own_cik_of(r), own_cik))   # an own Form D notice listed by an older run is dropped too
    print(json.dumps({"terms": list(uniq.values()), "short_names": [f"{d[2]} (CIK {d[0]})" for d in defs.values()], "hits": len(hits), "in_manifest": n_man, "from_this_search": len(rows), "downloaded_now": got,
                      "ok": sum(r[-1] == "ok" for r in rows), "failed": sum(r[-1] != "ok" for r in rows),
                      "skipped": sum(x["form"].upper() in skip and (a.skip_all_files or x["file"].lower().endswith(".xml")) for x in order), "skip_forms": sorted(skip),
                      "own_form_d_left_out": sum(own_form_d(x["form"], x["cik"], own_cik) for x in order)}))


if __name__ == "__main__":
    main()

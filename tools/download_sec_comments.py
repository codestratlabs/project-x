#!/usr/bin/env python3
"""SEC rule filings and public comment letters of a company that is an exchange (an SEC self-regulatory organisation),
downloaded next to its SEC filings so the rest of the pipeline reads them like any filing.

    python tools/download_sec_comments.py kalshi [--dumps DIR] [--list-only]

When it runs (registry/sources.json, source "sec", dataset "comments"):
  The company is an exchange when one of its names (config name, company.legal_name, company.aliases) is an organisation
  on SEC's list of self-regulatory organisations (sro_index_url), compared without punctuation and legal suffixes
  ("KalshiEX LLC" = "KalshiEX LLC"; "Bitnomial" = "Bitnomial Exchange, LLC" once the word "exchange" is set aside).
  company.sec_sro in the config (an SRO page name such as "kalshiex", or a list) names it directly. A company whose name
  has the word "exchange" but is on no SRO page is reported and skipped; any other company is skipped silently.

What is downloaded
  From the exchange's SRO page: every rule filing (notice and its exhibits), and from each filing's comments page every
  comment letter listed there (also letters SEC filed under another docket, as the page lists them).
  Files go to <dumps>/<company>/SRO-NOTICE/, SRO-EXHIBIT/, SEC-COMMENT/ as <id>_<file>, and one row each is added to
  <dumps>/<company>_manifest.csv (the same manifest as the SEC filings). They have no EDGAR accession number: the id is
  SECWEB-<file name>, which the pipeline accepts (pipeline/evidence/finder_verdicts.py). A file already on disk and
  not empty is never downloaded again; the listing pages are read at every run (new letters arrive).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import re
import sys
import urllib.parse
from pathlib import Path

import sec_http as sec

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root: registry/
import registry  # noqa: E402

HEAD = ["file", "form", "file_date", "accession", "filer", "sec_url", "index_url", "status"]
SUFFIX = r"\b(inc|incorporated|llc|l l c|corp|corporation|co|company|ltd|limited|lp|l p|plc|the)\b"


def norm(name: str) -> str:
    """'KalshiEX LLC' -> 'kalshiex'; 'Bitnomial Exchange, LLC' -> 'bitnomial exchange'."""
    s = re.sub(r"[^a-z0-9]+", " ", (name or "").lower())
    return " ".join(re.sub(SUFFIX, " ", s).split())


def without_exchange(n: str) -> str:
    return " ".join(w for w in n.split() if w not in ("exchange", "exchanges"))


def find_sro(names: list[str], sro_list: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(slug, SRO name) pairs whose SRO name is one of the company's names."""
    mine = {norm(n) for n in names if norm(n)}
    mine_x = {without_exchange(n) for n in mine if without_exchange(n)}
    out = []
    for slug, sname in sro_list:
        n = norm(sname)
        if n in mine or (without_exchange(n) and without_exchange(n) in mine_x):
            if (slug, sname) not in out:
                out.append((slug, sname))
    return out


def cells(row_html: str) -> list[str]:
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S | re.I)]


def hrefs(row_html: str) -> list[str]:
    return [html.unescape(h) for h in re.findall(r'href="([^"]+)"', row_html)]


def parse_sro_index(page: str, prefix: str) -> list[tuple[str, str]]:
    """(slug, organisation name) for every SRO linked on the index page."""
    out = []
    for slug, name in re.findall(r'href="' + re.escape(prefix) + r'([a-z0-9\-]+)"[^>]*>\s*([^<]{2,120})<', page):
        out.append((slug, html.unescape(name).strip()))
    return out


def parse_sro_page(page: str) -> list[dict]:
    """Rule filings on an SRO page: release, date, file number, documents, comments page."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        c = cells(row)
        if len(c) < 3 or not re.match(r"\d+-\d+", c[0]):
            continue
        links = hrefs(row)
        out.append({"release": c[0], "date": c[1], "file_number": c[2], "details": c[4] if len(c) > 4 else "",
                    "documents": [h for h in links if re.search(r"\.(pdf|htm|html|txt)$", h, re.I) and "/files/" in h],
                    "comments_page": next((h for h in links if "/rules-regulations/public-comments/" in h), "")})
    return out


def parse_comments_page(page: str) -> list[dict]:
    """Letters on a comments page: date, letter type, commenter, link."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        c, links = cells(row), [h for h in hrefs(row) if "/comments/" in h and re.search(r"\.(pdf|htm|html|txt)$", h, re.I)]
        if len(c) >= 3 and links:
            out.append({"date": c[0], "type": c[1], "commenter": c[2], "url": links[0]})
    return out


def iso(d: str) -> str:
    for fmt in ("%b %d, %Y", "%b. %d, %Y", "%B %d, %Y", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(d.replace("Sept.", "Sep.").strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return d


def doc_id(url: str) -> str:
    return "SECWEB-" + re.sub(r"[^A-Za-z0-9-]+", "-", Path(urllib.parse.urlparse(url).path).stem).strip("-")


def absolute(base: str, u: str) -> str:
    return urllib.parse.urljoin(base, u)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("company")
    ap.add_argument("--dumps", default=str(sec.px.DUMPS))
    ap.add_argument("--config", default="")
    ap.add_argument("--list-only", action="store_true", help="list what would be downloaded, download nothing")
    a = ap.parse_args()
    reg = registry.dataset("sec", "comments")
    cfg = sec.load_config(a.company, a.config)
    c = cfg.get("company", {})
    names = [n for n in [cfg.get("name"), c.get("legal_name"), *c.get("aliases", [])] if n]
    base = reg["base_url"]
    explicit = c.get("sec_sro") or []
    explicit = [explicit] if isinstance(explicit, str) else explicit
    sec.user_agent()
    if explicit:
        sros = [(s, s) for s in explicit]
    else:
        r = sec.get(reg["sro_index_url"])
        if r is None or r.status_code != 200:
            print(f"SRO list not readable (HTTP {getattr(r, 'status_code', 'none')}): skipped", flush=True)
            return 1
        sros = find_sro(names, parse_sro_index(r.text, reg["sro_page_prefix"]))
    if not sros:
        word = [n for n in names if "exchange" in norm(n).split()]
        print(f"{a.company}: not an SEC self-regulatory organisation" + (f" (names with 'exchange': {word}, but none is on SEC's SRO list)" if word else "")
              + "; no rule filings or comment letters to download", flush=True)
        return 0
    dumps = Path(a.dumps)
    dest = dumps / a.company
    found: dict[str, dict] = {}                         # one row per document URL (a letter listed on two dockets is one file)
    for slug, sname in sros:
        page_url = absolute(base, reg["sro_page_prefix"] + slug)
        r = sec.get(page_url)
        if r is None or r.status_code != 200:
            print(f"  {sname}: SRO page HTTP {getattr(r, 'status_code', 'none')}", flush=True)
            continue
        filings = parse_sro_page(r.text)
        print(f"{a.company} = SEC SRO {sname!r} ({slug}): {len(filings)} rule filing(s) on {page_url}", flush=True)
        for f in filings:
            for u in f["documents"]:
                u = absolute(base, u)
                kind = "SRO exhibit" if re.search(r"-ex\d", u, re.I) else "SRO notice"
                found.setdefault(u, {"form": kind, "file_date": iso(f["date"]), "filer": f"{sname} ({f['file_number']}, {f['release']})",
                                     "index_url": page_url})
            cp = f["comments_page"] or absolute(base, reg["comments_page_url"].format(docket=f["file_number"].lower()))
            cr = sec.get(absolute(base, cp))
            if cr is None or cr.status_code != 200:
                print(f"  {f['file_number']}: no comments page (HTTP {getattr(cr, 'status_code', 'none')})", flush=True)
                continue
            letters = parse_comments_page(cr.text)
            print(f"  {f['file_number']}: {len(letters)} comment letter(s)", flush=True)
            for L in letters:
                u = absolute(base, L["url"])
                docket = (re.search(r"/comments/([^/]+)/", u) or [None, f["file_number"]])[1]
                found.setdefault(u, {"form": "SEC comment letter", "file_date": iso(L["date"]),
                                     "filer": f"{L['commenter']} (comment on {f['file_number']}" + (f", filed under {docket}" if docket.upper() != f['file_number'].upper() else "") + ")",
                                     "index_url": absolute(base, cp)})
    rows, got = [], 0
    for u, x in found.items():
        acc = doc_id(u)
        rel = f"{x['form'].upper().replace(' ', '-').replace('SEC-COMMENT-LETTER', 'SEC-COMMENT')}/{acc}_{Path(urllib.parse.urlparse(u).path).name}"
        path, status = dest / rel, "ok"
        if not a.list_only and not (path.exists() and path.stat().st_size > 0):   # refresh "never": a published letter does not change
            r = sec.get(u)
            if r is not None and r.status_code == 200 and r.content:
                sec.write_atomic(path, r.content)
                got += 1
            else:
                status = f"HTTP {getattr(r, 'status_code', 'none')}"
        rows.append([rel, x["form"], x["file_date"], acc, x["filer"], u, x["index_url"], status])
    if a.list_only:
        print(json.dumps({"documents": len(rows), "by_form": {k: sum(1 for r in rows if r[1] == k) for k in {r[1] for r in rows}}}))
        return 0
    man = dumps / f"{a.company}_manifest.csv"           # merged: the SEC filings' rows stay, this tool's rows are replaced
    old = list(csv.reader(open(man, encoding="utf-8")))[1:] if man.exists() else []
    keep = [r for r in old if r and not (len(r) > 3 and r[3].startswith("SECWEB-"))]
    with open(man, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        w.writerow(HEAD)
        w.writerows(keep + sorted(rows, key=lambda r: (r[2], r[3])))
    print(json.dumps({"sro": [s for s, _ in sros], "documents": len(rows), "downloaded_now": got,
                      "ok": sum(r[-1] == "ok" for r in rows), "failed": sum(r[-1] != "ok" for r in rows),
                      "by_form": {k: sum(1 for r in rows if r[1] == k) for k in sorted({r[1] for r in rows})}}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

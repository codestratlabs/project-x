"""Bulk files (specs/bulk.json): a website that publishes its records only as files (CSV, XLSX, ZIP of CSVs, JSON,
PDF, text). Each file is downloaded once into <PX_GOV_CACHE>/bulk/ and kept ttl_days (shared by every company), then
scanned: a row (or a PDF page line) is kept when it holds the company's name.

A spec: {"title", "hosts", "files": [{"url", "format": csv|tsv|xlsx|zip|json|pdf|txt, "ttl_days": 30, "max_mb": 200,
"encoding": "utf-8"}]}
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

from . import Outcome, finish, record
from ..core import CACHE, HERE, judge, walk_strings

SPECS = json.loads((HERE / "specs" / "bulk.json").read_text(encoding="utf-8"))
MAX_ROWS = 500


def rows_csv(text: str, delim: str = ","):
    rd = csv.reader(io.StringIO(text), delimiter=delim)
    head = next(rd, None) or []
    for row in rd:
        yield dict(zip(head, row)) if head and len(head) >= len(row) else {"row": row}


def rows_xlsx(path: Path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        head = [str(h or f"col{i}") for i, h in enumerate(next(it, []) or [])]
        for r in it:
            yield {"sheet": ws.title, **{head[i] if i < len(head) else f"col{i}": v for i, v in enumerate(r) if v is not None}}


def rows_pdf(path: Path):
    try:
        import pymupdf as fitz                                      # company-finder's environment
    except ImportError:
        import fitz
    with fitz.open(path) as doc:
        for i, page in enumerate(doc):
            for line in page.get_text().splitlines():
                if line.strip():
                    yield {"page": i + 1, "line": line.strip()}


def rows_of(path: Path, fmt: str, enc: str):
    if fmt in ("csv", "tsv", "txt"):
        text = path.read_bytes().decode(enc, "replace")
        if fmt == "txt":
            yield from ({"line": ln} for ln in text.splitlines() if ln.strip())
        else:
            yield from rows_csv(text, "\t" if fmt == "tsv" else ",")
    elif fmt == "xlsx":
        yield from rows_xlsx(path)
    elif fmt == "pdf":
        yield from rows_pdf(path)
    elif fmt == "json":
        data = json.loads(path.read_bytes().decode(enc, "replace"))
        items = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [data])
        yield from (it if isinstance(it, dict) else {"value": it} for it in items)
    elif fmt == "zip":
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                low = name.lower()
                if low.endswith((".csv", ".txt", ".tsv")):
                    text = z.read(name).decode(enc, "replace")
                    for r in (rows_csv(text, "\t" if low.endswith(".tsv") else ",") if not low.endswith(".txt")
                              else ({"line": ln} for ln in text.splitlines() if ln.strip())):
                        yield {"file": name, **r}


def resolve(files: list, http, spec_id: str, out: Outcome) -> list:
    """{"from_page": url, "link_pattern": regex, "format": .., "max_links": 10}: the files linked from a page (file
    names that change with every update: WARN CSVs, licence PDFs)."""
    import re
    from urllib.parse import urljoin
    res = []
    for f in files:
        if "from_page" not in f:
            res.append(f)
            continue
        r = http.request("GET", f["from_page"], label=f"bulk {spec_id} links", cache_ok=False)
        out.requests += 1
        out.statuses.append(r.status)
        if not r.ok:
            continue
        links = []
        for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", r.text, re.I):
            u = urljoin(f["from_page"], href)
            if re.search(f["link_pattern"], u, re.I) and u not in links:
                links.append(u)
        for u in links[: f.get("max_links", 10)]:
            res.append({**{k: v for k, v in f.items() if k not in ("from_page", "link_pattern", "max_links")}, "url": u})
    return res


def run_spec(spec_id: str, ctx) -> Outcome:
    spec = SPECS[spec_id]
    http, co = ctx.http, ctx.company
    out = Outcome("")
    for f in resolve(spec["files"], http, spec_id, out):
        url, fmt = f["url"], f["format"]
        dest = CACHE / "bulk" / spec_id / (hashlib.sha1(url.encode()).hexdigest()[:16] + "." + fmt)
        path, why = http.download(url, dest, ttl_days=f.get("ttl_days", 30), max_bytes=int(f.get("max_mb", 200) * 1e6),
                                  label=f"bulk {spec_id}")
        out.requests += 1
        out.first_url = out.first_url or url
        if not path:
            out.statuses.append(0)
            out.note = (out.note + "; " if out.note else "") + f"{url}: {why}"
            continue
        out.statuses.append(200)
        kept = 0
        try:
            for row in rows_of(path, fmt, f.get("encoding", "utf-8")):
                if not any(co.matches(t) for t in walk_strings(row, 200)):
                    continue
                how, txt = judge(row, co)
                out.returned += 1
                out.records.append(record(title=txt, match=how or "name in file", matched=txt,
                                          source=f"{spec.get('title', spec_id)}: {Path(url).name}", url=url, link=url, raw=row))
                kept += 1
                if kept >= MAX_ROWS:
                    break
        except Exception as e:                                        # a malformed file is reported, not fatal
            out.note = (out.note + "; " if out.note else "") + f"{Path(url).name}: {type(e).__name__}: {str(e)[:80]}"
    return finish(out)

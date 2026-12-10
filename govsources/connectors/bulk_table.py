"""bulk_table: a dataset published as files (a CSV, or a ZIP holding a CSV). Each file is downloaded once into
<PX_GOV_BULK>/<source>/ and shared by every company; it is fetched again only as the dataset's "refresh" says
(registry/sources.json): never | if_changed (the server's ETag / Last-Modified / size differ from <file>.meta.json) | days:N.
Then it is read as a stream (no size limit) and a
row is kept when a match rule fits (identifier first, else the last 4 digits of the tax ID together with the name, else
the name alone). Every kept row keeps its columns as filed, plus:
_matched_by, _matched_value, _record_id, _file, _year, _link."""
from __future__ import annotations

import csv
import io
import json
import re
import time
import zipfile
from pathlib import Path

from .. import core


def server_meta(http, url: str) -> dict:
    """ETag, Last-Modified and size from a HEAD request ({} when the server does not answer)."""
    try:
        http._wait()
        r = http.s.head(url, timeout=30, allow_redirects=True)   # a header check: never wait long (the copy on disk is kept)
    except Exception:                                    # noqa: BLE001
        return {}
    if r.status_code != 200:
        return {}
    return {"etag": r.headers.get("ETag", ""), "last_modified": r.headers.get("Last-Modified", ""),
            "size": r.headers.get("Content-Length", "")}


def need_download(dest: Path, url: str, refresh: str, http, force: bool) -> tuple[bool, str, dict]:
    """(download?, why, server meta). The unique key of a bulk file is its URL (file name and year)."""
    meta_f = dest.with_name(dest.name + ".meta.json")
    have = dest.exists() and dest.stat().st_size > 0
    if force:
        return True, "--refresh", {}
    if not have:
        return True, "not downloaded yet", {}
    if refresh == "never":
        return False, "already downloaded (refresh: never)", {}
    if refresh.startswith("days:"):
        age = (time.time() - dest.stat().st_mtime) / 86400
        return (age >= float(refresh[5:]), f"{age:.1f} days old (refresh: {refresh})", {})
    old = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.exists() else {}
    new = server_meta(http, url)
    if not new:
        return False, "server gave no headers: kept the copy on disk", {}
    if not old:                                          # a copy without meta (copied in by hand): compare the size only
        same = str(dest.stat().st_size) == new.get("size")
        return (not same, "same size as on the server" if same else "size differs from the server", new)
    keys = [k for k in ("etag", "last_modified", "size") if new.get(k) and old.get(k)]
    changed = [k for k in keys if new[k] != old[k]]
    return (bool(changed), f"changed on the server: {', '.join(changed)}" if changed else f"unchanged on the server ({', '.join(keys)})", new)


def files_for(dataset: dict, years: list[int] | None) -> list[tuple[dict, int | None, str]]:
    out = []
    for f in dataset["files"]:
        if "{year}" in f["url"]:
            for y in (years or dataset.get("years") or []):
                out.append((f, y, f["url"].replace("{year}", str(y))))
        else:
            out.append((f, None, f["url"]))
    return out


def rows_of(path: Path, fmt: str, encoding: str):
    if fmt == "zip_csv":
        with zipfile.ZipFile(path) as zf:
            member = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
            with zf.open(member) as fh:
                yield from csv.DictReader(io.TextIOWrapper(fh, encoding=encoding, errors="replace", newline=""))
    elif fmt == "csv":
        with open(path, encoding=encoding, errors="replace", newline="") as fh:
            yield from csv.DictReader(fh)
    else:
        raise ValueError(f"unknown file format {fmt!r} (zip_csv, csv)")


def run(source: dict, dataset: dict, ident: dict, ctx: dict) -> list[dict]:
    sid, did, man, http = source["id"], dataset["id"], ctx["manifest"], ctx["http"]
    rx = re.compile(ident["name_regex"], re.I)
    rules = dataset.get("match", [])
    needed = core.needed_ids(rules)
    if needed and not any(ident[b] for b in needed) and not any(m["by"] == "name" for m in rules):
        man.add(source=sid, dataset=did, what="(not run)", status="needs id",
                note=f"the company config has no {' or '.join(sorted(needed))}")
        return []
    if needed and not any(ident[b] for b in needed):
        man.add(source=sid, dataset=did, what="(identifier)", status="name only",
                note=f"no {' or '.join(sorted(needed))} in the company config: only name matches (to review)")
    drop = set(dataset.get("drop_columns", []))
    kept: list[dict] = []
    for f, year, url in files_for(dataset, ctx.get("years")):
        dest = core.BULK / sid / url.rsplit("/", 1)[1].replace("%20", "_")
        what = f"{f['label']} {year or ''}".strip()
        get, why, meta = need_download(dest, url, str(dataset.get("refresh", "if_changed")), http, ctx.get("refresh"))
        if not get:
            man.add(source=sid, dataset=did, what=what, url=url, status="reused", path=dest, hash=False, note=why)
            mf = dest.with_name(dest.name + ".meta.json")
            if meta and not mf.exists():                 # first check of a copy made by hand: keep the server's headers for next time
                mf.write_text(json.dumps({**meta, "url": url, "fetched_at": "", "note": "headers recorded at first check"}, indent=1), encoding="utf-8")
        else:
            meta = meta or server_meta(http, url)
            full = core.no_room(dest.parent, int(meta.get("size") or 0), ctx.get("defaults", {}))
            st = 0 if full else http.download(url, dest)
            if st != 200:
                man.add(source=sid, dataset=did, what=what, url=url, status="no space" if full else f"HTTP {st}", note=full or f"download failed ({why})")
                if not dest.exists():
                    continue
            else:
                man.add(source=sid, dataset=did, what=what, url=url, status="downloaded", path=dest, note=why)
                meta.update({"url": url, "fetched_at": core.now(), "sha256": man.rows[-1]["sha256"]})
                dest.with_name(dest.name + ".meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        scanned = n0 = 0
        n0 = len(kept)
        for row in rows_of(dest, f.get("format", "csv"), f.get("encoding", "utf-8")):
            scanned += 1
            how, val = core.match_row(row, rules, ident, rx)
            if not how:
                continue
            rid = " / ".join(str(row.get(c, "")) for c in dataset.get("record_id", []) if row.get(c))
            kept.append({"_matched_by": how, "_matched_value": val, "_record_id": rid, "_file": f["label"], "_year": year or "",
                         "_link": dataset.get("link", "").replace("{id}", rid),
                         **{k: v for k, v in row.items() if k not in drop and k is not None}})
        man.add(source=sid, dataset=did, what=f"scan {f['label']} {year or ''}".strip(), status="scanned",
                rows_scanned=scanned, rows_kept=len(kept) - n0, note=f"{len(kept) - n0} row(s) kept")
    return kept

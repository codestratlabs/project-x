"""Shared parts of govsources: the source registry (registry/sources.json), the company's identity, polite HTTP, matching and the manifest.

Folders (pipeline/paths.py, same environment variables as the pipeline):
    PX_GOV_BULK   bulk files shared by every company     default: <PX_WORK>/gov_bulk/<source>/
    per company   <PX_WORK>/out/<company>/govsources/    <source>/<dataset>.csv, raw/, manifest.csv, summary.json
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "pipeline"))
import paths as px  # noqa: E402

csv.field_size_limit(10**9)
BULK = Path(os.environ.get("PX_GOV_BULK", px.WORK / "gov_bulk"))


# ------------------------------------------------------------------ configuration (registry/sources.json)
sys.path.insert(0, str(HERE.parent))
import registry  # noqa: E402

RUNNER = "govsources"                                   # datasets with another runner (SEC filings: tools/download_filings.py) are skipped here


def load_sources() -> dict:
    return registry.load()


def check_sources(cfg: dict) -> list[str]:
    return registry.check(cfg)


def datasets(cfg: dict, only: list[str] | None = None):
    """(source, dataset) pairs this package downloads; only = source ids or source/dataset ids (else: everything on)."""
    for s in cfg["sources"]:
        for d in s.get("datasets", []):
            if d.get("runner") != RUNNER:
                continue
            key = f"{s['id']}/{d['id']}"
            if only and s["id"] not in only and key not in only:
                continue
            if not only and not (s.get("enabled", True) and d.get("enabled", True)):
                continue
            yield s, d


# ------------------------------------------------------------------ company identity
def digits(x) -> str:
    return re.sub(r"\D", "", str(x or ""))


def as_list(x) -> list:
    return [] if x in (None, "") else (x if isinstance(x, list) else [x])


def company(co: str) -> dict:
    """Identity from pipeline/config/<co>.json: identifiers (EIN, UEI, CRD), names to search, the name pattern."""
    p = px.config_path(co)
    if not p.exists():
        raise SystemExit(f"no company config: {p}")
    cfg = json.loads(p.read_text(encoding="utf-8"))
    c = cfg.get("company", {})
    names = [n for n in [c.get("legal_name"), cfg.get("name"), *as_list(c.get("aliases"))] if n]
    names = list(dict.fromkeys(re.sub(r"\s+", " ", n).strip() for n in names))
    rx = c.get("name_regex") or "|".join(r"\b" + r"\W+".join(map(re.escape, re.findall(r"\w+", n))) + r"\b" for n in names)
    return {"co": co, "name": cfg.get("name") or co, "names": names, "name_regex": rx,
            "ein": {digits(e) for e in as_list(c.get("ein")) if digits(e)},
            "uei": {str(u).strip().upper() for u in as_list(c.get("uei")) if str(u).strip()},
            "crd": {digits(x) for x in as_list(c.get("crd")) if digits(x)},
            "key_people": as_list(c.get("key_people")), "config": str(p)}


def ident_value(by: str, v) -> str:
    return digits(v) if by in ("ein", "crd") else str(v or "").strip().upper()


IDENT_OF = {"ein": "ein", "uei": "uei", "crd": "crd", "ein_last4": "ein"}   # match kind -> the identifier it needs in the company config
LAST4 = "id match: ein last 4 + name"                   # weaker than a full EIN: 4 digits alone fit many employers, so the name must fit too


def needed_ids(rules: list[dict]) -> set[str]:
    """The identifiers (ein, uei, crd) a dataset's match rules use."""
    return {IDENT_OF[m["by"]] for m in rules if m["by"] in IDENT_OF}


def first_value(row: dict, columns: list[str]) -> str:
    """The first filled column of a list of candidates (a column can be named differently from one year's file to the next)."""
    return next((str(row[c]) for c in columns if row.get(c) not in (None, "")), "")


def match_row(row: dict, rules: list[dict], ident: dict, name_rx: re.Pattern) -> tuple[str, str]:
    """('id match: ein', value) or ('id match: ein last 4 + name', value) or ('name match (review)', value) or ('', '').
    Identifier rules come first; then ein_last4 (the file has only the last 4 digits of the tax ID: kept as an identifier
    match only when the name fits too); a name alone is a review match."""
    for m in rules:
        by = m["by"]
        if by in ("ein", "uei", "crd"):
            for col in m.get("columns", []):
                v = ident_value(by, row.get(col))
                if v and v in ident[by]:
                    return f"id match: {by}", v
    for m in rules:
        if m["by"] == "ein_last4":
            v, name = digits(first_value(row, m.get("columns", []))), first_value(row, m.get("name_columns", []))
            if v and name and v.zfill(4)[-4:] in {e[-4:] for e in ident["ein"]} and name_rx.search(name):
                return LAST4, f"{v.zfill(4)[-4:]} + {name}"
    for m in rules:
        if m["by"] == "name":
            for col in m.get("columns", []):
                v = row.get(col) or ""
                if v and name_rx.search(v):
                    return "name match (review)", v
    return "", ""


# ------------------------------------------------------------------ HTTP
def env_value(name: str) -> str:
    """Environment first, then company-finder/.env (never printed or written to an output)."""
    if os.environ.get(name, "").strip():
        return os.environ[name].strip()
    if px.ENV_FILE.exists():
        for line in px.ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("'\"")
    return ""


class Http:
    def __init__(self, defaults: dict):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = env_value(defaults.get("user_agent_env", "SEC_USER_AGENT")) or defaults["user_agent_default"]
        self.gap = 1.0 / float(defaults.get("requests_per_second", 4))
        self.retries = int(defaults.get("retries", 4))
        self.timeout = int(defaults.get("timeout_s", 120))
        self.last = 0.0

    def _wait(self):
        w = self.gap - (time.time() - self.last)
        if w > 0:
            time.sleep(w)
        self.last = time.time()

    def get(self, url: str, headers: dict | None = None) -> requests.Response:
        err = None
        for k in range(self.retries):
            self._wait()
            try:
                r = self.s.get(url, headers=headers or {}, timeout=self.timeout)
            except requests.RequestException as e:
                err = e
                time.sleep(2 * (k + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 * (k + 1))
                continue
            return r                                     # 403 and other answers are returned, never worked around
        raise RuntimeError(f"no answer after {self.retries} tries: {url} ({err})")

    def post(self, url: str, body: dict, headers: dict | None = None) -> requests.Response:
        """A JSON body sent with POST (search APIs that take their filters in the body); same waits and retries as get."""
        err = None
        for k in range(self.retries):
            self._wait()
            try:
                r = self.s.post(url, json=body, headers=headers or {}, timeout=self.timeout)
            except requests.RequestException as e:
                err = e
                time.sleep(2 * (k + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 * (k + 1))
                continue
            return r
        raise RuntimeError(f"no answer after {self.retries} tries: POST {url} ({err})")

    def download(self, url: str, dest: Path) -> int:
        """Stream a (large) file to dest; returns the HTTP status. A connection that breaks in the middle is continued from
        the bytes already written (Range + If-Range with the server's ETag / Last-Modified, so a file that changed
        meanwhile starts again); it gives up after `retries` breaks in a row that did not get further than before. The
        finished size is compared with the size the server announced."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.unlink(missing_ok=True)                      # a part left by an earlier run has no validator: start again
        validator, total, idle, best, err = "", 0, 0, 0, None
        while idle < self.retries:
            have = tmp.stat().st_size if tmp.exists() else 0
            if total and have >= total:
                break                                    # every byte was already there when the connection broke
            h = {"Accept-Encoding": "identity"}          # bytes as stored on the server, so sizes and ranges are exact
            if have and validator:
                h.update({"Range": f"bytes={have}-", "If-Range": validator})
            self._wait()
            try:
                with self.s.get(url, stream=True, timeout=max(self.timeout, 600), headers=h) as r:
                    if r.status_code not in (200, 206):
                        tmp.unlink(missing_ok=True)
                        return r.status_code
                    if r.status_code == 200:             # the whole file (first try, or the server does not continue)
                        packed = bool(r.headers.get("Content-Encoding", "").replace("identity", ""))   # then no size check, no continuing
                        total = 0 if packed else int(r.headers.get("Content-Length") or 0)
                        etag = r.headers.get("ETag", "")
                        validator = "" if packed else (etag if etag and not etag.startswith("W/") else r.headers.get("Last-Modified", ""))
                    with open(tmp, "ab" if r.status_code == 206 else "wb") as f:
                        for chunk in r.iter_content(1 << 18):
                            f.write(chunk)
                if not total or tmp.stat().st_size >= total:
                    break
                err = "the connection closed early"
            except (requests.RequestException, OSError) as e:   # a broken connection (reset, TLS record error ...)
                err = e
            size = tmp.stat().st_size if tmp.exists() else 0
            idle, best = (0, size) if size > best else (idle + 1, best)
            time.sleep(min(2 * (idle + 1), 30))
        else:
            raise RuntimeError(f"download broke {self.retries} times in a row without getting further ({best} bytes): {url} ({err})")
        if total and tmp.stat().st_size != total:
            raise RuntimeError(f"download is {tmp.stat().st_size} bytes, the server announced {total}: {url}")
        tmp.replace(dest)
        return 200


def no_room(folder: Path, size: int, defaults: dict) -> str:
    """'' when a file of this size can be downloaded into folder, else why not: the disk must keep
    defaults.min_free_gb free afterwards (a run never fills the disk; the file is reported and skipped)."""
    folder.mkdir(parents=True, exist_ok=True)
    free, keep = shutil.disk_usage(folder).free, float(defaults.get("min_free_gb", 0)) * 2**30
    if free - size >= keep:
        return ""
    return f"not downloaded: {size / 2**20:.0f} MB to fetch, {free / 2**30:.1f} GB free, {keep / 2**30:.1f} GB must stay free (defaults.min_free_gb)"


# ------------------------------------------------------------------ outputs
def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class Manifest:
    """Every file read or written and every request made, one row each (source, dataset, url, status, file, ...)."""
    COLS = ["source", "dataset", "what", "url", "status", "file", "bytes", "sha256", "rows_scanned", "rows_kept", "fetched_at", "note"]

    def __init__(self):
        self.rows: list[dict] = []

    def add(self, **kw):
        row = {k: kw.get(k, "") for k in self.COLS}
        row["fetched_at"] = row["fetched_at"] or now()
        f = kw.get("path")
        if f and Path(f).exists():
            row["file"], row["bytes"] = str(f), Path(f).stat().st_size
            if kw.get("hash", True):
                row["sha256"] = sha256(Path(f))
        self.rows.append(row)
        print(f"  [{row['source']}/{row['dataset']}] {row['status']:>10}  {row['what']}  {row['note']}", flush=True)

    def write(self, path: Path):
        write_csv(path, self.rows, self.COLS)


def write_csv(path: Path, rows: list[dict], cols: list[str] | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = cols or list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def get_path(obj, dotted: str):
    """'_source.firm_name' -> obj['_source']['firm_name'] ('' when missing)."""
    for part in dotted.split(".") if dotted else []:
        if isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return ""
    return obj if obj is not None else ""

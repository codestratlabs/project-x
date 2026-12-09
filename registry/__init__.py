"""The source registry: registry/sources.json (or the file in env PX_SOURCES) read in one place, so moving it to a database
later changes only this module.

    from registry import load, dataset, source
    sec = dataset("sec", "filings")      # the dataset's settings: search_url, file_url, skip_forms, unique_key, refresh ...
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

FILE = Path(os.environ.get("PX_SOURCES", Path(__file__).resolve().parent / "sources.json"))
KINDS = {"sec_fulltext", "bulk_table", "rest_search"}
MATCH_BY = {"ein", "uei", "crd", "name", "term"}
REFRESH = ("never", "if_changed", "days:")


@lru_cache(maxsize=1)
def load(path: str = "") -> dict:
    cfg = json.loads(Path(path or FILE).read_text(encoding="utf-8"))
    problems = check(cfg)
    if problems:
        raise SystemExit(f"{path or FILE} is not valid:\n  " + "\n  ".join(problems))
    return cfg


def source(sid: str) -> dict:
    return next(s for s in load()["sources"] if s["id"] == sid)


def dataset(sid: str, did: str) -> dict:
    """A dataset's settings with its source's settings (rate limit, user agent) under "_source"."""
    s = source(sid)
    d = next(x for x in s["datasets"] if x["id"] == did)
    return {**d, "_source": {k: v for k, v in s.items() if k != "datasets"}}


def refresh_days(d: dict) -> float | None:
    """days:N -> N; never / if_changed -> None."""
    r = str(d.get("refresh", "never"))
    return float(r.split(":", 1)[1]) if r.startswith("days:") else None


def check(cfg: dict) -> list[str]:
    """Every problem in the registry, so a new source fails early and clearly."""
    out, seen = [], set()
    if not cfg.get("defaults"):
        out.append("defaults missing")
    for s in cfg.get("sources", []):
        sid = s.get("id")
        if not sid or sid in seen:
            out.append(f"source without id or repeated: {sid!r}")
        seen.add(sid)
        for d in s.get("datasets", []):
            where = f"{sid}/{d.get('id')}"
            if d.get("kind") not in KINDS:
                out.append(f"{where}: kind must be one of {sorted(KINDS)}")
            if not d.get("runner"):
                out.append(f"{where}: runner missing (the program that downloads it)")
            if not d.get("unique_key"):
                out.append(f"{where}: unique_key missing (what makes a downloaded file unique)")
            if not str(d.get("refresh", "")).startswith(REFRESH):
                out.append(f"{where}: refresh must be never, if_changed or days:N")
            for m in d.get("match", []):
                if m.get("by") not in MATCH_BY:
                    out.append(f"{where}: match.by must be one of {sorted(MATCH_BY)}")
                if d.get("kind") == "bulk_table" and m.get("by") != "term" and not m.get("columns"):
                    out.append(f"{where}: a bulk_table match needs columns")
            if d.get("kind") == "bulk_table" and not d.get("files"):
                out.append(f"{where}: bulk_table needs files")
            if d.get("kind") == "rest_search" and not d.get("search"):
                out.append(f"{where}: rest_search needs search")
            if d.get("kind") == "sec_fulltext" and not (d.get("search_url") and d.get("file_url")):
                out.append(f"{where}: sec_fulltext needs search_url and file_url")
    return out

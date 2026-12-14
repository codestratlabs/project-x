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
KINDS = {"sec_fulltext", "sec_comments", "bulk_table", "rest_search"}
MATCH_BY = {"ein", "uei", "crd", "ein_last4", "name", "term"}   # ein_last4: last 4 digits of the tax ID + the name (bulk files without a full EIN)
TERMS_FROM = {"names", "key_people", "uei", "ein", "crd"}        # what a rest_search asks the API for (one or a list)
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
                if m.get("by") == "term" and m.get("skip_own") and not any(x.get("by") not in ("term", None) for x in d.get("match", [])):
                    out.append(f"{where}: skip_own needs an identifier or name rule that recognises the company's own records")
                if m.get("by") == "ein_last4" and not (d.get("kind") == "bulk_table" and m.get("name_columns")):
                    out.append(f"{where}: an ein_last4 match is for a bulk_table and needs name_columns (4 digits alone are not an identifier)")
            if d.get("kind") == "bulk_table" and not d.get("files"):
                out.append(f"{where}: bulk_table needs files")
            if d.get("kind") == "rest_search" and not d.get("search"):
                out.append(f"{where}: rest_search needs search")
            if d.get("kind") == "rest_search":
                terms = d.get("terms_from") or "names"
                if set(terms if isinstance(terms, list) else [terms]) - TERMS_FROM:
                    out.append(f"{where}: terms_from must be among {sorted(TERMS_FROM)}")
                for sp in d.get("search", []):
                    sp = {**d.get("search_common", {}), **sp}          # settings shared by every search of the dataset
                    w = f"{where} search {sp.get('label')!r}"
                    missing = [k for k in ("label", "url", "items", "id") if not sp.get(k)]
                    if missing:
                        out.append(f"{w}: {', '.join(missing)} missing")
                    if sp.get("method", "GET").upper() not in ("GET", "POST"):
                        out.append(f"{w}: method must be GET or POST")
                    if sp.get("method", "GET").upper() == "POST" and not isinstance(sp.get("body"), dict):
                        out.append(f"{w}: a POST search needs a body (the JSON template that is sent)")
                    if "paging" in sp and not (isinstance(sp["paging"], dict) and sp["paging"].get("next")):
                        out.append(f"{w}: paging needs next (where the answer says that another page exists)")
                    elif "paging" in sp and "{page}" not in (sp.get("url", "") + json.dumps(sp.get("body", ""))):
                        out.append(f"{w}: paging needs a {{page}} placeholder in the url or the body")
            if d.get("kind") == "sec_fulltext" and not (d.get("search_url") and d.get("file_url")):
                out.append(f"{where}: sec_fulltext needs search_url and file_url")
            if d.get("kind") == "sec_comments" and not all(d.get(k) for k in ("sro_index_url", "sro_page_prefix", "comments_page_url", "base_url")):
                out.append(f"{where}: sec_comments needs base_url, sro_index_url, sro_page_prefix and comments_page_url")
    return out

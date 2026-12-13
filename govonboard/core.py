"""Shared parts of govonboard: settings, folders and small file helpers (PLAN.md section 3).

govonboard is a separate package. Nothing in the pipeline imports it and it imports nothing from the pipeline; it only
reads govportal/sites.json, govportal/specs/*.json and registry/sources.json (to skip sites already read).

    GOVONBOARD_DIR       its data folder              default: $PX_WORK/govonboard (PX_WORK default: <repo>/work)
    GOVONBOARD_SETTINGS  its settings                 default: govonboard/settings.json
    PX_FINDER_DIR        where company-finder/.env is (OPENROUTER_API_KEY), as in pipeline/paths.py
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SETTINGS_FILE = Path(os.environ.get("GOVONBOARD_SETTINGS", HERE / "settings.json"))
ROOT = Path(os.environ.get("GOVONBOARD_DIR") or Path(os.environ.get("PX_WORK", REPO / "work")) / "govonboard")
STAGES = ("1_inbox", "2_probe", "3_spec", "4_tests", "5_judge", "6_live", "7_parked", "recipes")
FINDER = Path(os.environ.get("PX_FINDER_DIR") or next((d for d in (REPO / "company-finder", REPO.parent / "company-finder")
                                                        if d.is_dir()), REPO / "company-finder"))
ENV_FILE = FINDER / ".env"
_csv_lock = threading.Lock()


def load_settings() -> dict:
    return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))


def folder(name: str) -> Path:
    p = ROOT / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9.-]+", "_", s.lower()).strip("_")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def append_csv(path: Path, row: dict, fields: list[str]) -> None:
    """One line per event; the header is written once. Safe from several threads."""
    with _csv_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(row)

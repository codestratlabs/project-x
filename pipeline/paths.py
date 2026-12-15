"""Every folder the pipeline reads or writes, in one place."""
from __future__ import annotations

import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]        # the folder that holds pipeline/ and tools/
PIPELINE = REPO / "pipeline"
CONFIG = Path(os.environ.get("PX_CONFIG_DIR", PIPELINE / "config"))   # <company>.json: everything company-specific
# company-finder sits next to pipeline/ (this repo) or one folder up (a monorepo with the pipeline in its own folder)
FINDER = Path(os.environ.get("PX_FINDER_DIR") or next((d for d in (REPO / "company-finder", REPO.parent / "company-finder")
                                                        if d.is_dir()), REPO / "company-finder"))
ENV_FILE = FINDER / ".env"                         # OPENROUTER_API_KEY, SEC_USER_AGENT (never committed)

DATA = Path(os.environ.get("PX_DATA", REPO.parent))
DUMPS = Path(os.environ.get("PX_DUMPS", DATA / "dumps"))
FORMD_DB = DATA / "input" / "formd" / "formd.duckdb"
FINDER_ROOT = Path(os.environ.get("PX_FINDER_ROOT", DATA))

WORK = Path(os.environ.get("PX_WORK", REPO / "work"))
PREPARED = WORK / "prepared"
INPUTS = WORK / "inputs"
OUT = WORK / "out"


def config_path(company: str) -> Path:
    """PX_CONFIG_FILE when PX_CONFIG_FOR names this company"""
    one = os.environ.get("PX_CONFIG_FILE", "").strip()
    if one and os.environ.get("PX_CONFIG_FOR", "").strip() == company:
        return Path(one)
    return CONFIG / f"{company}.json"


def finder_run_dirs(folder: str) -> list[Path]:
    """company-finder output folders for one dump folder: <root>/out/<folder>*/ and <root>/<run>/out/<folder>_*/."""
    return sorted({*FINDER_ROOT.glob(f"out/{folder}"), *FINDER_ROOT.glob(f"out/{folder}_*"), *FINDER_ROOT.glob(f"*/out/{folder}_*")})

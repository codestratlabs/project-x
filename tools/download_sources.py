#!/usr/bin/env python3
"""Step 0 for one company: download every source in registry/sources.json, SEC filings and the government sources
together, each by the program the registry names as its runner. Nothing already downloaded is downloaded again (each
dataset's unique_key and refresh in the registry).

    python tools/download_sources.py kalshi                      # everything switched on in the registry
    python tools/download_sources.py kalshi --only sec           # SEC filings only (= tools/download_filings.py kalshi)
    python tools/download_sources.py kalshi --only dol sbir      # government sources only
    python tools/download_sources.py kalshi --dumps DIR --years 2023 2024 --term "Kalshi Inc"   (unknown options go to download_filings.py)

Runners
  tools/download_filings.py   SEC filings -> <PX_DUMPS>/<company>/ + <company>_manifest.csv (as before)
  tools/download_sec_comments.py  exchanges only: SEC rule filings + comment letters -> the same folder and manifest
  govsources                  DOL, SBIR, SEC IAPD ... -> <PX_WORK>/out/<company>/govsources/ (+ shared bulk files in <PX_WORK>/gov_bulk/)
A runner that fails is reported and the others still run; the exit code is 1 when any failed.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import registry  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("company")
    ap.add_argument("--only", nargs="+", help="source ids (sec, dol, sbir, sec_iapd ...) or source/dataset ids")
    ap.add_argument("--dumps", help="SEC filings folder (download_filings.py --dumps)")
    ap.add_argument("--years", nargs="+", type=int, help="years for the yearly government files")
    ap.add_argument("--refresh", action="store_true", help="government bulk files and API answers are fetched again")
    a, extra = ap.parse_known_args()                  # any other option goes to download_filings.py (e.g. --term "Kalshi Inc")
    cfg = registry.load()
    wanted = []
    for s in cfg["sources"]:
        for d in s.get("datasets", []):
            key = f"{s['id']}/{d['id']}"
            on = s.get("enabled", True) and d.get("enabled", True)
            if (a.only and (key in a.only or (s["id"] in a.only and on))) or (not a.only and on):
                wanted.append((s["id"], d["id"], d["runner"]))
    runners = {r for _, _, r in wanted}
    print(f"{a.company}: {len(wanted)} dataset(s) from registry/sources.json: " + ", ".join(f"{s}/{d}" for s, d, _ in wanted), flush=True)
    failed = []
    if "tools/download_filings.py" in runners:
        cmd = [sys.executable, str(REPO / "tools" / "download_filings.py"), a.company, *(["--dumps", a.dumps] if a.dumps else []),
               *[x for x in extra if x != "--"]]
        print("== SEC filings: " + " ".join(cmd[1:]), flush=True)
        if subprocess.run(cmd, cwd=REPO).returncode:
            failed.append("sec")
    if "tools/download_sec_comments.py" in runners:     # after the SEC filings: it adds its rows to the same manifest
        cmd = [sys.executable, str(REPO / "tools" / "download_sec_comments.py"), a.company, *(["--dumps", a.dumps] if a.dumps else [])]
        print("== SEC rule filings and comment letters (exchanges only): " + " ".join(cmd[1:]), flush=True)
        if subprocess.run(cmd, cwd=REPO).returncode:
            failed.append("sec/comments")
    gov = [f"{s}/{d}" for s, d, r in wanted if r == "govsources"]
    if gov:
        cmd = [sys.executable, "-m", "govsources", "run", a.company, "--sources", *gov,
               *(["--years", *map(str, a.years)] if a.years else []), *(["--refresh"] if a.refresh else [])]
        print("== government sources: " + " ".join(cmd[1:]), flush=True)
        if subprocess.run(cmd, cwd=REPO).returncode:
            failed.append("govsources")
    other = runners - {"tools/download_filings.py", "tools/download_sec_comments.py", "govsources"}
    if other:
        print(f"WARNING: no runner known for {sorted(other)} (registry runner field)", flush=True)
        failed.extend(sorted(other))
    print("done" + (f"; failed: {', '.join(failed)}" if failed else ""), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

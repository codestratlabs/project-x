"""govsources: government data sources read for one company, by identifier first (see README.md).

    python -m govsources list                                   the sources in sources.json and their state
    python -m govsources check kalshi                           the company's identifiers and what each source would use
    python -m govsources run kalshi [--sources dol sbir/awards] [--years 2023 2024] [--refresh]

Writes <PX_WORK>/out/<company>/govsources/: <source>/<dataset>.csv (kept rows), raw/ (API answers as returned),
manifest.csv (every file and request), summary.json. Bulk files are shared in <PX_GOV_BULK> (default <PX_WORK>/gov_bulk).
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import core
from .connectors import KINDS


def cmd_list(cfg):
    for s in cfg["sources"]:
        print(f"{s['id']:10} {'on ' if s.get('enabled', True) else 'off'}  {s['title']}")
        for d in s.get("datasets", []):
            key = f" needs {d['needs_key_env']}{' (set)' if core.env_value(d['needs_key_env']) else ' (not set)'}" if d.get("needs_key_env") else ""
            by = ", ".join(m["by"] for m in d.get("match", []))
            print(f"   {d['id']:12} {'on ' if d.get('enabled', True) else 'off'}  {d['kind']:11} match: {by}{key}  | {d.get('title', '')}")


def cmd_check(cfg, co):
    ident = core.company(co)
    print(json.dumps({k: (sorted(v) if isinstance(v, set) else v) for k, v in ident.items()}, indent=1))
    for s, d in core.datasets(cfg):
        need = [m["by"] for m in d.get("match", []) if m["by"] in ("ein", "uei", "crd")]
        have = [b for b in need if ident[b]]
        state = "by identifier" if have else ("name only (review)" if any(m["by"] == "name" for m in d.get("match", [])) else "cannot run: no identifier")
        print(f"  {s['id']}/{d['id']}: {state}{' (' + ', '.join(have) + ')' if have else ''}")


def cmd_run(cfg, a):
    ident = core.company(a.company)
    out = core.px.OUT / a.company / "govsources"
    out.mkdir(parents=True, exist_ok=True)
    man = core.Manifest()
    ctx = {"http": core.Http(cfg["defaults"]), "manifest": man, "defaults": cfg["defaults"], "out": out,
           "years": a.years, "refresh": a.refresh}
    print(f"{a.company}: names {ident['names']} | ein {sorted(ident['ein'])} | uei {sorted(ident['uei'])} | crd {sorted(ident['crd'])}")
    print(f"output {out}\nbulk   {core.BULK}", flush=True)
    summary, t0 = {"company": a.company, "run_at": core.now(), "identity": {k: sorted(ident[k]) for k in ("ein", "uei", "crd")}, "datasets": {}}, time.time()
    for s, d in core.datasets(cfg, a.sources):
        key = f"{s['id']}/{d['id']}"
        print(f"== {key}: {d.get('title', '')}", flush=True)
        try:
            rows = KINDS[d["kind"]](s, d, ident, ctx)
            core.write_csv(out / s["id"] / f"{d['id']}.csv", rows)
            by = {}
            for r in rows:
                by[r["_matched_by"]] = by.get(r["_matched_by"], 0) + 1
            summary["datasets"][key] = {"rows": len(rows), "by": by}
            print(f"   -> {len(rows)} row(s) {by}", flush=True)
        except Exception as e:                           # one dataset failing does not stop the others
            man.add(source=s["id"], dataset=d["id"], what="(run)", status="FAILED", note=f"{type(e).__name__}: {e}")
            summary["datasets"][key] = {"error": f"{type(e).__name__}: {e}"}
    man.write(out / "manifest.csv")
    summary["seconds"] = round(time.time() - t0, 1)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"done in {summary['seconds']}s: {out / 'summary.json'}")
    return 0 if not any("error" in v for v in summary["datasets"].values()) else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m govsources", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("check")
    c.add_argument("company")
    r = sub.add_parser("run")
    r.add_argument("company")
    r.add_argument("--sources", nargs="+", help="source ids or source/dataset ids (default: every dataset switched on)")
    r.add_argument("--years", nargs="+", type=int, help="years for datasets published per year (default: the dataset's years)")
    r.add_argument("--refresh", action="store_true", help="download bulk files again even if a recent copy exists")
    a = ap.parse_args()
    cfg = core.load_sources()
    if a.cmd == "list":
        cmd_list(cfg)
    elif a.cmd == "check":
        cmd_check(cfg, a.company)
    else:
        return cmd_run(cfg, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())

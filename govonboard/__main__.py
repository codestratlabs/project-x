"""govonboard: onboard a new government website link (PLAN.md, README.md).

    python -m govonboard add <url> [<url> ...] [--force]   steps 1-2 for each link: inbox, probe, intent classifier
    python -m govonboard run                                every link in 1_inbox that has no step-2 file yet
    python -m govonboard status [--costs]                   sites per step; money per step, model and run
    python -m govonboard show <site>                        the files of one site, short
    python -m govonboard eval labels                        bake-off labels from govportal's 869 sites
    python -m govonboard eval classifier [--models A B] [--limit N] [--max-cost 3] [--probe-only]
    python -m govonboard onboard <url> [<url> ...] [--force] every step: 1-2, then recipes / planner (3), tests (4),
                                                            judge (5), gate (6): live in 6_live or parked in 7_parked
    python -m govonboard spec <site>                        steps 3-6 for a site that already has its step-2 file
    python -m govonboard code <url> [--terms W ...]        step 3, code path: a model writes a connector, the sandbox
                                                            runs it, code checks the rows; then steps 4-6
    python -m govonboard retest                             step 7: re-test the live sites that are due
    python -m govonboard export                             live specs in govportal's formats, as a file for review
                                                            (work/govonboard/export/); govportal itself is not changed
"""
from __future__ import annotations

import argparse
import sys

from . import core, pipeline


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m govonboard", description="Onboard a new government website link.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="steps 1-2 for each link")
    a.add_argument("urls", nargs="+")
    a.add_argument("--force", action="store_true", help="go on even when govportal or the registry reads the site already")
    a.add_argument("--no-cache", action="store_true", help="fetch again instead of using answers cached on disk")
    r = sub.add_parser("run", help="every link in 1_inbox that has no step-2 file yet")
    r.add_argument("--no-cache", action="store_true")
    s = sub.add_parser("status", help="sites per step")
    s.add_argument("--costs", action="store_true", help="money per step, model and run (calls.csv)")
    sh = sub.add_parser("show", help="the files of one site")
    sh.add_argument("site")
    e = sub.add_parser("eval", help="the bake-off (PLAN.md section 9)")
    e.add_argument("what", choices=["labels", "classifier"])
    e.add_argument("--models", nargs="+", help="OpenRouter ids (default: settings.json eval.classifier_models)")
    e.add_argument("--limit", type=int, default=0, help="a sample of N sites spread over the label groups")
    e.add_argument("--max-cost", type=float, help="money limit of the bake-off in dollars (default: settings.json)")
    e.add_argument("--probe-only", action="store_true", help="probe and rules only, no model")
    e.add_argument("--workers", type=int, help="sites probed at the same time")
    e.add_argument("--llm-workers", type=int, help="model calls at the same time")
    e.add_argument("--no-cache", action="store_true")
    cd = sub.add_parser("code", help="step 3, code path: AI-written connector run in the sandbox")
    cd.add_argument("url")
    cd.add_argument("--terms", nargs="+", help="search words for the checks (default: the model's)")
    cd.add_argument("--no-cache", action="store_true")
    o = sub.add_parser("onboard", help="every step for each link")
    o.add_argument("urls", nargs="+")
    o.add_argument("--force", action="store_true")
    o.add_argument("--no-cache", action="store_true")
    sp = sub.add_parser("spec", help="steps 3-6 for a site with a step-2 file")
    sp.add_argument("site")
    sp.add_argument("--no-cache", action="store_true")
    rt = sub.add_parser("retest", help="step 7: re-test the live sites that are due")
    rt.add_argument("--no-cache", action="store_true")
    sub.add_parser("export", help="live specs in govportal's formats, as a file for review")
    args = ap.parse_args(argv)

    if args.cmd == "export":
        from . import export
        print(export.to_govportal())
        return 0
    if args.cmd == "status":
        print(pipeline.status(costs=args.costs))
        return 0
    if args.cmd == "show":
        print(pipeline.show(args.site))
        return 0
    if args.cmd == "eval":
        from .eval import classifier as bake
        if args.what == "labels":
            print(bake.make_labels())
            return 0
        print(bake.run(models=args.models, limit=args.limit, max_cost=args.max_cost, workers=args.workers,
                       llm_workers=args.llm_workers, probe_only=args.probe_only, use_cache=not args.no_cache))
        return 0
    run = pipeline.Run(use_cache=not args.no_cache)
    print(f"data folder: {core.ROOT}")
    if args.cmd in ("onboard", "spec", "retest"):
        results = ([pipeline.onboard_all(u, run, force=args.force) for u in args.urls] if args.cmd == "onboard" else
                   [pipeline.step3to6(args.site, run)] if args.cmd == "spec" else pipeline.retest_all(run))
        for res in results:
            print(f"{res['site']}\n   {res['state']}" + (f"\n   {res['detail']}" if res.get("detail") else ""))
        if run.budget.spent:
            print(f"model cost of this run: ${run.budget.spent:.4f}")
        return 0
    if args.cmd == "code":
        res = pipeline.code(args.url, run, terms=args.terms)
        print(f"{res['site']}\n   {res['state']}" + (f"\n   {res['detail']}" if res["detail"] else ""))
        if run.budget.spent:
            print(f"model cost of this run: ${run.budget.spent:.4f}")
        return 0
    results = [pipeline.onboard(u, run, force=args.force) for u in args.urls] if args.cmd == "add" else pipeline.run_inbox(run)
    for res in results:
        print(f"{res['site']}\n   {res['state']}" + (f"\n   {res['detail']}" if res["detail"] else ""))
    if run.budget.spent:
        print(f"model cost of this run: ${run.budget.spent:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

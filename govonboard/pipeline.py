"""The steps of govonboard in a fixed order for one link (PLAN.md section 2), and the status of every site.

    onboard(url)      steps 1-2: inbox, probe, intent classifier (a parked link goes to 7_parked with the reason)
    step3to6(site)    recipes first (each candidate straight to the tests), then planner tries 1-3, each told why the
                      last specs failed; every spec: tests (4), judge (5, only when the tests passed), gate (6)
    onboard_all(url)  both
    code(url)         step 3's code path (AI-written connector in the sandbox), then steps 4-6 when it passes
    retest_all()      step 7: live sites due a re-test; broken ones go back to step 3 (recipes, one planner try)
The money limits live here: one Budget per site (max_cost_per_site) and one per run (max_cost_per_run).
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict

from . import core, fetch, llm
from .stages import (s1_inbox, s2_classify, s2_probe, s3_code, s3_planner, s3_recipes, s4_tests, s5_judge, s6_gate,
                     s7_retest)

PARK_FIELDS = ["site", "reason", "step", "at", "tries", "cost", "url"]


class Run:
    """What one command shares: settings, the polite fetcher, the run's money limit and the run id."""

    def __init__(self, settings: dict | None = None, use_cache: bool = True):
        self.settings = settings or core.load_settings()
        self.fetcher = fetch.Fetcher(self.settings, core.ROOT / "cache", use_cache=use_cache)
        self.budget = llm.Budget(self.settings["budget"]["max_cost_per_run"], "this run")
        self.id = "run-" + core.now()


def onboard(url: str, run: Run, force: bool = False) -> dict:
    rec = s1_inbox.add(url, force=force)
    if rec["intent"] == "already_known" and not force:
        return {"site": rec["site"], "state": "already known: " + ", ".join(rec["known_in"][:3]), "detail": ""}
    return step2(rec, run)


def step2(rec: dict, run: Run) -> dict:
    st, site = run.settings, rec["site"]
    site_budget = llm.Budget(st["budget"]["max_cost_per_site"], f"site {site}")
    ev = s2_probe.probe(rec["normalized"], run.fetcher, st, site=site)
    try:
        c = s2_classify.classify(ev, st, budgets=[site_budget, run.budget], run=run.id, site=site)
    except llm.BudgetReached as e:
        c = {"error": str(e), "final": None, "group": "", "next": "park: money limit reached"}
    except llm.LLMError as e:
        c = {"error": str(e), "final": None, "group": "", "next": "waits: the classifier failed (run it again)"}
    core.write_json(core.folder("2_probe") / f"{site}.json", {"site": site, "inbox": rec, "classification": c, "evidence": ev})
    if c["next"].startswith("park: "):
        park(site, c["next"][6:], step=2, cost=site_budget.spent, url=rec["normalized"])
    else:
        unpark(site)
    return {"site": site, "state": c["next"], "detail": (c.get("final") or {}).get("reason") or c.get("error", "")}


def code(url: str, run: Run, terms: list[str] | None = None) -> dict:
    """Step 3, code path, for one link: steps 1-2 first when the site has no step-2 file yet."""
    rec = s1_inbox.add(url, force=True)
    site = rec["site"]
    if not (core.ROOT / "2_probe" / f"{site}.json").exists():
        step2(rec, run)
    res = s3_code.write(site, run, terms=terms)
    if res["state"].startswith("park: "):
        park(site, res["state"][6:], step=3, cost=(res.get("summary") or {}).get("cost", 0.0), url=rec["normalized"])
    elif res["state"].startswith("code passed"):
        res = code_checked(site, res, run)
    return res


def run_inbox(run: Run) -> list[dict]:
    """Every link in 1_inbox that has no step-2 file yet."""
    out = []
    for f in sorted((core.ROOT / "1_inbox").glob("*.json")):
        rec = core.read_json(f, {})
        if rec and not (core.ROOT / "2_probe" / f"{rec['site']}.json").exists():
            if rec["intent"] == "already_known" and not rec.get("force"):
                continue
            out.append(step2(rec, run))
    return out


def park(site: str, reason: str, step: int, cost: float, url: str, tries: int = 0) -> None:
    core.write_json(core.folder("7_parked") / f"{site}.json",
                    {"site": site, "reason": reason, "step": step, "at": core.now(), "tries": tries, "cost": round(cost, 6), "url": url})
    _parked_csv()


def unpark(site: str) -> None:
    """A site that was parked and now goes on: its old parked file is moved to 7_parked/replaced/ (kept, not deleted)."""
    f = core.ROOT / "7_parked" / f"{site}.json"
    if f.exists():
        f.replace(core.folder("7_parked/replaced") / f"{site}.{core.now().replace(':', '')}.json")
        _parked_csv()


def _parked_csv() -> None:
    d = core.folder("7_parked")
    rows = [core.read_json(f, {}) for f in sorted(d.glob("*.json"))]
    with (d / "parked.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PARK_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def status(costs: bool = False) -> str:
    out = [f"govonboard data: {core.ROOT}"]
    for s in core.STAGES:
        d = core.ROOT / s
        out.append(f"  {s:9} {len(list(d.glob('*.json'))) if d.is_dir() else 0} sites")
    nxt = Counter()
    for f in (core.ROOT / "2_probe").glob("*.json"):
        c = (core.read_json(f, {}) or {}).get("classification") or {}
        nxt[(c.get("next") or "?").split(":")[0].split(" (")[0]] += 1
    if nxt:
        out.append("after step 2: " + ", ".join(f"{n} {k}" for k, n in nxt.most_common()))
    parked = [core.read_json(f, {}) for f in (core.ROOT / "7_parked").glob("*.json")]
    if parked:
        out.append("parked, by reason:")
        out += [f"  {n:4}  {r}" for r, n in Counter((p.get("reason") or "").split(" (")[0] for p in parked).most_common()]
    if costs:
        out += cost_report()
    return "\n".join(out)


def cost_report() -> list[str]:
    f = core.ROOT / "calls.csv"
    if not f.exists():
        return ["no model calls yet"]
    with f.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    cost = lambda r: float(r.get("cost") or 0)  # noqa: E731
    out = [f"model calls: {len(rows)}, ${sum(cost(r) for r in rows):.4f} in all"]
    for key in ("step", "model", "run"):
        agg = defaultdict(lambda: [0, 0.0, 0])
        for r in rows:
            a = agg[r.get(key) or "-"]
            a[0] += 1
            a[1] += cost(r)
            a[2] += r.get("ok") != "1"
        out.append(f"by {key}:")
        out += [f"  ${c:9.4f}  {n:5} calls  {bad:3} failed  {k}" for k, (n, c, bad) in sorted(agg.items(), key=lambda x: -x[1][1])[:10]]
    sites = defaultdict(float)
    for r in rows:
        if r.get("site") and not (r.get("run") or "").startswith("eval"):
            sites[r["site"]] += cost(r)
    if sites:
        out.append(f"per site (not the bake-off): {len(sites)} sites, ${sum(sites.values()) / len(sites):.4f} on average, "
                   f"${max(sites.values()):.4f} at most")
    return out


def show(site: str) -> str:
    out = []
    for s in core.STAGES:
        for f in sorted((core.ROOT / s).glob(f"{site}*.json")):
            d = core.read_json(f, {}) or {}
            if s == "2_probe":
                c = d.get("classification") or {}
                fin = c.get("final") or {}
                a = (d.get("evidence") or {}).get("answer") or {}
                out.append(f"{s}/{f.name}: HTTP {a.get('status')} {a.get('kind')} {a.get('error', '')}\n"
                           f"   {fin.get('site_type')} {fin.get('blocked_reason', '')} by {c.get('by')}, confidence "
                           f"{fin.get('confidence')}, ${c.get('cost', 0):.4f}\n   {fin.get('reason') or c.get('error')}\n"
                           f"   next: {c.get('next')}")
            else:
                out.append(f"{s}/{f.name}: " + json.dumps(d, ensure_ascii=False)[:300])
    return "\n".join(out) or f"no files for {site} in {core.ROOT}"


# ------------------------------------------------------------------ steps 3-6: write the spec, test, judge, gate
def _step2_file(site: str) -> dict:
    return core.read_json(core.ROOT / "2_probe" / f"{site}.json", {}) or {}


def _fail(spec_obj: dict | None, tests: dict | None, jr: dict | None, reason: str) -> dict:
    """One failed spec, in the shape the planner reads on its next try (s3_planner.failure_lines)."""
    return {"spec": spec_obj, "from": (spec_obj or {}).get("from", ""), "tests": tests, "verdict": (jr or {}).get("verdict"),
            "reason": reason}


def check(site: str, try_no, spec_obj: dict, ev: dict, run: Run, budgets: list, max_tries: int, family: str) -> dict:
    """Steps 4, 5 and 6 for one spec: {"decision": live|retry|park, "reason", "tests", "judge"}."""
    st = run.settings
    tests = s4_tests.run(site, try_no, spec_obj, ev, run.fetcher, st)
    jr = None
    if tests.get("passed"):
        jr = s5_judge.judge(site, try_no, spec_obj, tests, ev, run.fetcher, st, budgets, run.id)
    gate_try = try_no if isinstance(try_no, int) else 0          # a recipe candidate is try 0 for the gate
    g = s6_gate.decide(site, gate_try, spec_obj, tests, jr, st, max_tries=max_tries, family=family)
    return {**g, "tests": tests, "judge": jr}


def _why(tests: dict | None, jr: dict | None, g: dict) -> str:
    if tests and tests.get("blocked"):
        return f"blocked ({tests['blocked']})"
    return g.get("reason") or "not live"


def step3to6(site: str, run: Run, *, planner_tries: int | None = None, recipes: bool = True) -> dict:
    """Recipes first: each candidate goes straight to the tests; the first that passes goes to the judge and the gate.
    Then planner tries 1..N, each told why the last specs failed. Live, or parked with the last reason."""
    st = run.settings
    d = _step2_file(site)
    ev, c = d.get("evidence") or {}, d.get("classification") or {}
    url = (d.get("inbox") or {}).get("normalized") or ev.get("url", "")
    nxt = c.get("next") or ""
    if not ev or not nxt.startswith(("step 3", "step 6")):
        return {"site": site, "state": f"not for step 3 ({nxt or 'no step-2 file'})", "detail": ""}
    tries = planner_tries if planner_tries is not None else st.get("planner", {}).get("tries", 3)
    budget = llm.Budget(st["budget"]["max_cost_per_site"], f"site {site}")
    budgets = [budget, run.budget]
    family = s3_recipes.family_of(ev)
    host = fetch.host_of(ev.get("final_url") or ev.get("url") or url)
    failures, last = [], "no spec found"

    def done(state: str, step: int, n: int) -> dict:
        if state.startswith("park: "):
            park(site, state[6:], step=step, cost=budget.spent, url=url, tries=n)
        return {"site": site, "state": state, "detail": "", "cost": round(budget.spent, 6)}

    try:
        if recipes:
            scope = fetch.Scope(host, max_requests=st.get("recipes", {}).get("max_requests", 24))
            for i, cand in enumerate(s3_recipes.candidates(site, ev, c, run.fetcher, scope, st), 1):
                g = check(site, f"r{i}", cand, ev, run, budgets, tries, family)
                if g["decision"] == "live":
                    unpark(site)
                    return done(f"live: {cand.get('from')} ({cand['kind']})", 6, 0)
                last = _why(g["tests"], g["judge"], g)
                if g["decision"] == "park" and not ((g["tests"] or {}).get("blocked") or "").startswith("robots"):
                    return done(f"park: {last}", 6, 0)   # a refusal, CAPTCHA, login or terms that forbid: never worked around
                failures.append(_fail(cand, g["tests"], g["judge"], last))
        for n in range(1, tries + 1):
            p = s3_planner.plan(site, ev, c, failures, n, run.fetcher, st, budgets, run.id)
            if p.get("blocked") and not str(p["blocked"]).startswith("robots"):
                return done(f"park: blocked ({p['blocked']})", 3, n)
            if not p.get("spec"):
                last = p.get("give_up") or p.get("error") or "the planner gave no spec"
                failures.append(_fail(None, None, None, last))
                continue
            g = check(site, n, p["spec"], ev, run, budgets, tries, family)
            if g["decision"] == "live":
                unpark(site)
                return done(f"live: {p['spec'].get('from')} ({p['spec']['kind']}, try {n})", 6, n)
            last = _why(g["tests"], g["judge"], g)
            if g["decision"] == "park":
                return done(f"park: {last}", 6, n)
            failures.append(_fail(p["spec"], g["tests"], g["judge"], last))
    except llm.BudgetReached as e:
        return done(f"park: money limit reached ({e})", 3, len(failures))
    return done(f"park: no working spec after {tries} planner tries ({last[:120]})", 3, tries)


def onboard_all(url: str, run: Run, force: bool = False) -> dict:
    """Every step for one link: 1-2, then 3-6 when step 2 sends it on."""
    res = onboard(url, run, force=force)
    if res["state"].startswith(("step 3", "step 6")):
        res = step3to6(res["site"], run)
    return res


def code_checked(site: str, res: dict, run: Run) -> dict:
    """A connector the code path wrote and its own checks passed: steps 4-6 like any spec."""
    f = core.ROOT / "3_spec" / f"{site}.code.py"
    meta = core.read_json(core.ROOT / "3_spec" / f"{site}.code.json", {}) or {}
    d = _step2_file(site)
    ev = d.get("evidence") or {}
    host = fetch.host_of(ev.get("final_url") or ev.get("url") or "")
    spec_obj = {"site": site, "kind": "code", "title": f"{site} (AI-written connector)", "hosts": [host],
                "spec": {"code": f.read_text(encoding="utf-8"), "post_ok": s3_code.post_targets(ev)},
                "from": f"code:{meta.get('model', '')}", "test_terms": meta.get("test_terms") or [], "created": core.now()}
    budget = llm.Budget(run.settings["budget"]["max_cost_per_site"], f"site {site}")
    g = check(site, "code", spec_obj, ev, run, [budget, run.budget], 0, s3_recipes.family_of(ev))
    if g["decision"] == "live":
        unpark(site)
        return {"site": site, "state": "live: code connector", "detail": ""}
    why = _why(g["tests"], g["judge"], g)
    park(site, why, step=6, cost=budget.spent, url=ev.get("url", ""))
    return {"site": site, "state": f"park: {why}", "detail": ""}


def retest_all(run: Run) -> list[dict]:
    """Step 7: every live site whose last test is older than retest.every_days; a broken site goes back to step 3
    (recipes, then one planner try); a site that is blocked now, or cannot be fixed, is parked."""
    out = []
    for site in s7_retest.due(run.settings):
        r = s7_retest.retest(site, run.fetcher, run.settings)
        state = r.get("state")
        if state == "blocked":
            park(site, f"blocked at the weekly re-test ({r.get('reason', '')})", step=7, cost=0.0, url="")
            out.append({"site": site, "state": "park: blocked at the weekly re-test", "detail": r.get("reason", "")})
            continue
        if state == "broken":
            redo = step3to6(site, run, planner_tries=1)
            if redo["state"].startswith("park: "):
                park(site, f"broke on {core.now()[:10]}: {redo['state'][6:]}", step=7, cost=redo.get("cost", 0.0), url="")
            out.append({"site": site, "state": "broken, redone: " + redo["state"], "detail": ""})
            continue
        out.append({"site": site, "state": f"re-test {state}", "detail": f"fails in a row: {r.get('fails_in_row', 0)}"})
    return out

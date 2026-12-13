"""Bake-off for step 2 (PLAN.md section 9): the probe, the rules and each candidate model on govportal's labelled sites.

Labels come from govportal's own routing (runner.plan_sites): the connector that reads a site, or why it is read by
hand or skipped. They map to six groups:

    platform  socrata, ckan, legistar, ods        api     rest specs (an API that needs a key: api or blocked)
    bulk      bulk files                           search  html and form specs; "search page: no URL template yet"
    blocked   refused scripts, CAPTCHA/bot check, login, paid, robots.txt (and JavaScript-only pages)
    skip      no company search, not government, inactive or moved (reference-data APIs: skip or api)
    left out  "not settled" and "covered by the main pipeline": the label says nothing about the site

    python -m govonboard eval labels      -> govonboard/eval/labels_classifier.csv
    python -m govonboard eval classifier  -> <GOVONBOARD_DIR>/eval/probe/<host>.json, eval/classifier/<model>/<host>.json,
                                             govonboard/eval/results/classifier_<date>.md and classifier_<date>_sites.csv
Probes and answers are kept per site and model, so a second run only asks what is missing.
"""
from __future__ import annotations

import csv
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .. import core, fetch, llm
from ..stages import s2_classify, s2_probe

HERE = Path(__file__).resolve().parent
LABELS = HERE / "labels_classifier.csv"
RESULTS = HERE / "results"
GROUPS = ("platform", "api", "bulk", "search", "blocked", "skip")
SEARCHABLE = {"platform", "api", "bulk", "search"}
ROUTE = {"platform": "platform", "api": "spec", "bulk": "spec", "search": "spec", "blocked": "park", "skip": "park"}
LABEL_FIELDS = ["host", "url", "label", "accept", "exclude", "connector", "why", "government", "barrier", "api_access"]


def label_of(connector: str, why: str, site: dict) -> tuple[str, set, str]:
    """govportal's routing -> (group, groups accepted as right, reason to leave the site out)."""
    w = (why or "").lower()
    if connector in ("socrata", "ckan", "legistar", "ods"):
        return "platform", {"platform"}, ""
    if connector == "rest":
        keyed = "key required" in (site.get("api_access") or "").lower()
        return "api", ({"api", "blocked"} if keyed else {"api"}), ""
    if connector == "bulk":
        return "bulk", {"bulk"}, ""
    if connector in ("html", "form"):
        return "search", {"search"}, ""
    if connector == "manual":
        if w.startswith("not settled"):
            return "", set(), "govportal: not settled"
        if w.startswith("search page"):
            return "search", {"search"}, ""
        if w.startswith("bulk files only"):
            return "bulk", {"bulk"}, ""
        if "post backend" in w:
            return "search", {"search", "api"}, ""
        if "oauth" in w or "credentials" in w:
            return "blocked", {"blocked", "api"}, ""
        return "blocked", {"blocked"}, ""                 # refused scripts, CAPTCHA/bot check/login, paid, robots.txt
    if connector == "skip":
        if w.startswith("covered by the main pipeline"):
            return "", set(), "govportal: covered by the main pipeline (SEC)"
        if w.startswith(("no company search", "inactive", "not a government", "key portal")):
            return "skip", {"skip"}, ""
        return "skip", {"skip", "api"}, ""               # reference-data APIs without a company search
    return "", set(), f"no label rule for {connector}"


def make_labels() -> Path:
    sys.path.insert(0, str(core.REPO))
    from govportal.core import load_settings       # read only: govportal's own routing gives the labels
    from govportal.runner import plan_sites
    rows = []
    for s, conn, _sid, why in plan_sites(load_settings()):
        label, accept, exclude = label_of(conn, why, s)
        rows.append({"host": s["host"], "url": f"https://{s['host']}/", "label": label, "accept": "|".join(sorted(accept)),
                     "exclude": exclude, "connector": conn, "why": (why or "")[:160], "government": s.get("government", ""),
                     "barrier": s.get("barrier", ""), "api_access": s.get("api_access", "")})
    rows.sort(key=lambda r: r["host"])
    with LABELS.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LABEL_FIELDS)
        w.writeheader()
        w.writerows(rows)
    return LABELS


def load_labels(limit: int = 0) -> tuple[list[dict], list[dict]]:
    if not LABELS.exists():
        make_labels()
    with LABELS.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    scored, left_out = [r for r in rows if not r["exclude"]], [r for r in rows if r["exclude"]]
    if limit and limit < len(scored):                    # a sample spread over the groups
        by = defaultdict(list)
        for r in scored:
            by[r["label"]].append(r)
        pick, i = [], 0
        while len(pick) < limit:
            pick += [by[g][i] for g in GROUPS if i < len(by[g])][: limit - len(pick)]
            i += 1
        scored = pick
    return scored, left_out


def _parallel(fn, items, workers: int, label: str) -> list:
    out, n, t0 = [], len(items), time.time()
    if not n:
        return out
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fn, x) for x in items]
        for i, f in enumerate(as_completed(futs), 1):
            out.append(f.result())
            if i % 50 == 0 or i == n:
                print(f"  {label} {i}/{n} ({time.time() - t0:.0f} s)", flush=True)
    return out


def _conf(ans) -> float:
    return ans["data"]["confidence"] if ans and "data" in ans else 0.0


def ask_all(model: str, hosts: list, evs: dict, R: dict, st: dict, budget: llm.Budget, run_id: str, workers: int) -> dict:
    """model may end in @effort (anthropic/claude-haiku-5.5@none): the same model at another effort for this step."""
    mid, _, effort = model.partition("@")
    if effort:
        st = {**st, "effort": {**st["effort"], "classifier": effort}}
    mdir = core.folder(f"eval/classifier/{core.slug(model)}")
    out, todo, stop = {}, [], {"why": ""}
    keys = {h: s2_classify.input_key(evs[h], R[h]) for h in hosts}
    for h in hosts:
        d = core.read_json(mdir / f"{h}.json")
        if d and "data" in d and d.get("key") == keys[h]:       # same prompt, schema and evidence: reuse the answer
            out[h] = d
        else:
            todo.append(h)

    def one(h):
        if stop["why"]:
            return h, {"error": "not asked: " + stop["why"]}
        try:
            ans = s2_classify.ask_model(mid, evs[h], R[h], st, budgets=[budget], run=run_id, site=h)
            ans = {k: ans[k] for k in ("data", "cost", "model", "provider", "usage", "seconds")} | {"key": keys[h]}
            core.write_json(mdir / f"{h}.json", ans)
            return h, ans
        except llm.BudgetReached as e:
            stop["why"] = str(e)
            return h, {"error": str(e)}
        except llm.LLMError as e:
            return h, {"error": str(e)[:300]}

    out.update(_parallel(one, todo, workers, f"asked {model}"))
    return out


def _final(ev: dict, r: dict, ans) -> dict | None:
    if r["settled"]:
        return {k: r[k] for k in s2_classify.FIELDS}
    if ans and "data" in ans:
        return s2_classify.apply_facts(dict(ans["data"]), ev)
    return None


def _score(rows, evs, R, ans_m, ans_esc, thr, escalate: bool) -> dict:
    res = {"n": 0, "right": 0, "strict": 0, "route": 0, "u_n": 0, "u_right": 0, "u_route": 0, "no_answer": 0,
           "blocked_searchable": [], "lost": [], "pred": {}, "by": {}, "cost": 0.0, "esc_cost": 0.0, "secs": []}
    for r in rows:
        h, accept = r["host"], set(r["accept"].split("|"))
        a, by = ans_m.get(h), "rules" if R[h]["settled"] else "model"
        if not R[h]["settled"]:
            if a and "data" in a:
                res["cost"] += a.get("cost", 0)
                res["secs"].append(a.get("seconds") or 0)
            if escalate and _conf(a) < thr and (ans_esc.get(h) or {}).get("data"):
                res["esc_cost"] += ans_esc[h].get("cost", 0)
                a, by = ans_esc[h], "escalation"
        c = _final(evs[h], R[h], a)
        g = s2_classify.group_of(c) if c else "no answer"
        res["pred"][h], res["by"][h] = (g, c), by
        res["n"] += 1
        ok = g in accept
        route_ok = ROUTE.get(g) in {ROUTE[x] for x in accept}
        res["right"] += ok
        res["route"] += route_ok
        res["strict"] += g == r["label"]
        res["no_answer"] += c is None
        if not R[h]["settled"]:
            res["u_n"] += 1
            res["u_right"] += ok
            res["u_route"] += route_ok
        if r["label"] == "blocked" and accept == {"blocked"} and g in SEARCHABLE:
            res["blocked_searchable"].append(h)
        if r["label"] in SEARCHABLE and g not in SEARCHABLE and not ok:
            res["lost"].append(h)
    return res


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}%" if b else "-"


def run(models=None, limit=0, max_cost=None, workers=None, llm_workers=None, probe_only=False, use_cache=True) -> Path:
    st = core.load_settings()
    cfg = st["eval"]
    models = models or cfg["classifier_models"]
    esc, thr = st["models"]["classifier_escalate"], st["thresholds"]["classifier_escalate_below"]
    rows, left_out = load_labels(limit)
    run_id, t0 = "eval-" + core.now(), time.time()

    # 1. probe every site (one file per site, reused by the next run)
    fetcher = fetch.Fetcher(st, core.ROOT / "cache", use_cache=use_cache)
    pdir = core.folder("eval/probe")

    def do_probe(r):
        f = pdir / f"{r['host']}.json"
        ev = core.read_json(f) if use_cache else None
        if ev is None or ev.get("probe_version") != s2_probe.VERSION:     # a probe from older code is redone
            try:
                ev = s2_probe.probe(r["url"], fetcher, st, site=r["host"])
            except Exception as e:  # noqa: BLE001  one broken page must not stop the bake-off; it is reported
                return r["host"], {"crash": f"{type(e).__name__}: {e}"[:300]}
            core.write_json(f, ev)
        return r["host"], ev
    print(f"probing {len(rows)} sites", flush=True)
    evs = dict(_parallel(do_probe, rows, workers or cfg["probe_workers"], "probed"))
    crashed = sorted(h for h, ev in evs.items() if "crash" in ev)
    rows = [r for r in rows if r["host"] not in crashed]
    t_probe = time.time() - t0
    R = {r["host"]: s2_classify.rules(evs[r["host"]]) for r in rows}
    unsettled = [r["host"] for r in rows if not R[r["host"]]["settled"]]
    print(f"rules settled {len(rows) - len(unsettled)} of {len(rows)}; {len(unsettled)} need a model", flush=True)

    # 2. every candidate model on the sites the rules left; the escalation model where a candidate was unsure
    answers, budget = {}, llm.Budget(max_cost or cfg["max_cost"], "the bake-off")
    if not probe_only:
        for m in models:
            answers[m] = ask_all(m, unsettled, evs, R, st, budget, run_id, llm_workers or cfg["llm_workers"])
        if esc:                                          # escalation is off when classifier_escalate is ""
            low = sorted({h for m in models for h in unsettled if _conf(answers[m].get(h)) < thr})
            answers.setdefault(esc, {}).update(ask_all(esc, low, evs, R, st, budget, run_id, llm_workers or cfg["llm_workers"]))
    tag = (f"_limit{limit}" if limit else "") + ("_probe_only" if probe_only else "")   # a sample never overwrites the full run
    return report(rows, left_out, crashed, evs, R, answers, models, esc, thr, budget.spent, t_probe, time.time() - t0, tag=tag)


def report(rows, left_out, crashed, evs, R, answers, models, esc, thr, spent, t_probe, t_all, tag: str = "") -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    day = core.now()[:10]
    settled = [r for r in rows if R[r["host"]]["settled"]]
    reqs = [q for r in rows for q in evs[r["host"]].get("requests", [])]
    status = Counter(("no answer" if not evs[r["host"]]["answer"]["status"] else f"{evs[r['host']]['answer']['status'] // 100}xx")
                     for r in rows)
    rules_ok = sum(s2_classify.group_of(R[r["host"]]) in set(r["accept"].split("|")) for r in settled)
    rules_route = sum(ROUTE[s2_classify.group_of(R[r["host"]])] in {ROUTE[x] for x in r["accept"].split("|")} for r in settled)
    L = [f"# Classifier bake-off, {day}", "",
         f"Sites: {len(rows) + len(left_out) + len(crashed)} labelled by govportal; {len(left_out)} left out "
         f"({', '.join(f'{n} {k}' for k, n in Counter(r['exclude'] for r in left_out).most_common())}); "
         f"{len(crashed)} probe crashes; **{len(rows)} scored**.",
         f"Label groups: {', '.join(f'{g} {n}' for g, n in Counter(r['label'] for r in rows).most_common())}.", "",
         f"Probe: {len(reqs)} requests ({sum(q['cache'] for q in reqs)} from the cache), {t_probe / 60:.1f} min. "
         f"Answers to the link: {', '.join(f'{k} {n}' for k, n in sorted(status.items()))}.", "",
         f"**Rules** settled {len(settled)} of {len(rows)} ({_pct(len(settled), len(rows))}) with no model; "
         f"right on {rules_ok} of them ({_pct(rules_ok, len(settled))}); right route (platform / write a spec / park) on "
         f"{rules_route} ({_pct(rules_route, len(settled))}).",
         "Settled as: " + ", ".join(f"{k} {n}" for k, n in Counter(s2_classify.group_of(R[r['host']]) for r in settled).most_common()) + ".", ""]
    why = {r["host"]: R[r["host"]]["reason"] for r in rows}
    dns_here = sum("from this network" in why[h] for h in why)
    no_answer = sum("no answer to scripts" in why[h] for h in why)
    robots_used = [r["host"] for r in settled if R[r["host"]]["blocked_reason"] in ("robots", "refused")
                   and why[r["host"]].startswith("robots.txt") and r["label"] in ("api", "platform", "bulk", "search")]
    L += [f"Network: {dns_here} sites could not be looked up from this machine (our DNS server failing) and {no_answer} gave no "
          "answer (timeouts, dropped connections); their verdicts may reflect this network rather than the site.",
          f"robots.txt: {len(robots_used)} sites parked because of robots.txt (it answered 401/403/429 or disallows the page) "
          "are ones govportal reads, mostly through published APIs, which govportal exempts from robots.txt and we do not.", ""]
    scores = {}
    if answers:
        L += ["Group = the six groups; route = platform / write a spec (api, bulk, search) / park (blocked, skip).", "",
              "| Model | group right, sites the rules left | group right, all sites | route right, all sites | with escalation "
              + (f"(below {thr} to {esc.split('/')[-1]})" if esc else "(off)") + ": group / route | blocked sites called "
              "searchable | searchable sites lost | failed | $ model | $ with escalation | $ per 100 sites | seconds per call |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for m in models:
            a = _score(rows, evs, R, answers[m], answers.get(esc, {}), thr, escalate=False)
            b = _score(rows, evs, R, answers[m], answers.get(esc, {}), thr, escalate=True)
            scores[m] = b
            secs = sorted(a["secs"])
            L.append(f"| {m} | {_pct(a['u_right'], a['u_n'])} ({a['u_right']}/{a['u_n']}) | {_pct(a['right'], a['n'])} "
                     f"(strict {_pct(a['strict'], a['n'])}) | {_pct(a['route'], a['n'])} | {_pct(b['right'], b['n'])} / "
                     f"{_pct(b['route'], b['n'])} | {len(b['blocked_searchable'])} | {len(b['lost'])} | {a['no_answer']} | "
                     f"{a['cost']:.4f} | {b['cost'] + b['esc_cost']:.4f} | {100 * (b['cost'] + b['esc_cost']) / max(len(rows), 1):.3f} | "
                     f"{secs[len(secs) // 2] if secs else 0:.1f} |")
        L += ["", f"Money spent by this run: ${spent:.4f} (answers kept from earlier runs count in the table, not here). "
              f"Time: {t_all / 60:.1f} min.", ""]
        best = max(scores, key=lambda m: (scores[m]["right"], -(scores[m]["cost"] + scores[m]["esc_cost"])))
        b = scores[best]
        L += [f"## Where the best setup is wrong: {best} with escalation", "",
              "| label \\ predicted | " + " | ".join(GROUPS) + " | no answer |", "|---" * (len(GROUPS) + 2) + "|"]
        conf = Counter((r["label"], b["pred"][r["host"]][0]) for r in rows)
        L += [f"| {g} | " + " | ".join(str(conf[(g, p)] or "") for p in (*GROUPS, "no answer")) + " |" for g in GROUPS]
        wrong = [r for r in rows if b["pred"][r["host"]][0] not in set(r["accept"].split("|"))]
        L += ["", f"{len(wrong)} wrong; the first 40:", "", "| site | govportal (accepted) | predicted | by | reason |", "|---|---|---|---|---|"]
        for r in wrong[:40]:
            g, c = b["pred"][r["host"]]
            L.append(f"| {r['host']} | {r['connector']}: {r['why'][:50]} ({r['accept']}) | {g} "
                     f"{(c or {}).get('site_type', '')} | {b['by'][r['host']]} | {((c or {}).get('reason') or '')[:110]} |")
        if b["blocked_searchable"]:
            L += ["", "Blocked sites the best setup calls searchable: " + ", ".join(b["blocked_searchable"])]
    md = RESULTS / f"classifier_{day}{tag}.md"
    md.write_text("\n".join(L) + "\n", encoding="utf-8")
    fields = ["host", "label", "accept", "connector", "why", "status", "error", "rules", "settled"] + \
             [f"{core.slug(m)}{x}" for m in models for x in ("", "_confidence")] + ["best_with_escalation"]
    with (RESULTS / f"classifier_{day}{tag}_sites.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            h, ev = r["host"], evs[r["host"]]
            row = {"host": h, "label": r["label"], "accept": r["accept"], "connector": r["connector"], "why": r["why"],
                   "status": ev["answer"]["status"], "error": ev["answer"]["error"][:80],
                   "rules": f"{R[h]['site_type']} {R[h]['blocked_reason']}".strip(), "settled": R[h]["settled"]}
            for m in models if answers else []:
                a = answers[m].get(h)
                row[core.slug(m)] = (a["data"]["site_type"] if a and "data" in a else (a or {}).get("error", "")[:60]) if not R[h]["settled"] else ""
                row[core.slug(m) + "_confidence"] = a["data"]["confidence"] if a and "data" in a else ""
            if scores:
                row["best_with_escalation"] = scores[best]["pred"][h][0]
            w.writerow(row)
    return md

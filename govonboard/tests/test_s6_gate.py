"""Offline checks for steps 6 and 7 and the export (no internet, no model): the gate's live / retry / park rules and its
files, the weekly re-test (due, ok, failing, broken, blocked, a crash of the tests and the redo list) with a stand-in for step
4's tests, and the govportal export (formats, failing sites, protected folders).

    python govonboard/tests/test_s6_gate.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import types
from pathlib import Path

os.environ["GOVONBOARD_DIR"] = tempfile.mkdtemp(prefix="govonboard_test_gate_")      # never the real data folder
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govonboard import core, fetch  # noqa: E402

# step 4 (s4_tests) and step 3's recipes may be written by other builders: stand-ins when they are not there yet
for name in ("s4_tests", "s3_recipes"):
    try:
        __import__(f"govonboard.stages.{name}")
    except ImportError:
        mod = types.ModuleType(f"govonboard.stages.{name}")
        mod.run = lambda *a, **k: {}
        mod.save = lambda *a, **k: None
        sys.modules[f"govonboard.stages.{name}"] = mod
        import govonboard.stages as _pkg
        setattr(_pkg, name, mod)

from govonboard import export  # noqa: E402
from govonboard.stages import s3_recipes, s4_tests, s6_gate, s7_retest  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


ST = core.load_settings()
ST["http"]["per_host_interval"] = 0
LIVE = core.ROOT / "6_live"
SAVED = []
s3_recipes.save = lambda spec_obj, family: SAVED.append((spec_obj["site"], family))


def tests_result(passed=True, blocked="", **over):
    t = {n: {"ok": True, "why": "fine"} for n in ("T1", "T2", "T4", "T5", "T6", "T7")}
    t["T3"] = {"ok": None, "why": "n/a"}
    for k, v in over.items():
        t[k] = v
    return {"passed": passed, "tests": t, "terms": ["Acme Builders Ltd"], "samples": [{"title": "Acme Builders Ltd"}],
            "requests": 9, "blocked": blocked}


def verdict(**over):
    v = {"records_real": "yes", "name_field_correct": "yes", "useful_for_company_research": "yes", "terms": "allow",
         "confidence": 0.9, "reason": "real licence records"}
    v.update(over)
    return v


def spec(site="data.example.gov", kind="rest", **inner):
    body = {"rest": {"requests": [{"method": "GET", "url": f"https://{site}/api/v1/licensees?q={{term}}",
                                   "items": "items", "title": "legalName", "id": "licence"}]},
            "html": {"url": f"https://{site}/search?q={{term}}"},
            "form": {"form_url": f"https://{site}/find", "form": {"index": 0}, "fields": {"name": "{term}"}, "method": "post"},
            "bulk": {"files": [{"url": f"https://{site}/data.csv", "format": "csv", "max_mb": 20}]},
            "platform": {"platform": "socrata", "base": f"https://{site}"},
            "code": {"code": "def search(query, fetch):\n    return []\n", "post_ok": []}}[kind]
    body.update(inner)
    return {"site": site, "kind": kind, "title": f"Test {kind}", "hosts": [site], "spec": body, "from": "planner:openai/gpt-6-luna",
            "test_terms": ["Acme Builders Ltd"], "created": core.now()}


# ------------------------------------------------------------------ gate
r = s6_gate.decide("data.example.gov", 1, spec(), tests_result(), verdict(), ST, family="drupal")
check("gate: tests passed + judge yes + terms allow -> live", r["decision"] == "live")
rec = core.read_json(LIVE / "data.example.gov.json")
check("gate: live file written with spec, tests, verdict, source",
      rec and rec["spec"]["kind"] == "rest" and rec["tests"]["passed"] and rec["verdict"]["records_real"] == "yes"
      and rec["source"] == "auto-added (govonboard)" and rec["spec_version"] == 1 and rec["fails_in_row"] == 0)
idx = core.read_json(LIVE / "live.json")
check("gate: live.json rebuilt with the site", idx and idx["count"] == 1 and idx["sites"][0]["site"] == "data.example.gov")
check("gate: recipe saved for the family", SAVED == [("data.example.gov", "drupal")] and r.get("recipe") == "saved as drupal")

r = s6_gate.decide("data.example.gov", 1, spec(), tests_result(), {"verdict": verdict(), "by": ["anthropic/claude-haiku-5.5"],
                                                                   "escalated": False}, ST)
check("gate: same spec again keeps spec version 1; full judge result accepted",
      r["decision"] == "live" and core.read_json(LIVE / "data.example.gov.json")["spec_version"] == 1
      and core.read_json(LIVE / "data.example.gov.json")["judge"]["by"] == ["anthropic/claude-haiku-5.5"])
check("gate: no family -> no recipe save", len(SAVED) == 1 and "recipe" not in r)
changed = spec()
changed["spec"]["requests"][0]["title"] = "legalName|name"
s6_gate.decide("data.example.gov", 2, changed, tests_result(), verdict(), ST)
check("gate: a changed spec bumps the spec version", core.read_json(LIVE / "data.example.gov.json")["spec_version"] == 2)

r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(False, T2={"ok": False, "why": "name not found"}),
                   None, ST)
check("gate: tests failed, try 1 -> retry with the failing test", r["decision"] == "retry" and "T2 name not found" in r["reason"])
r = s6_gate.decide("b.example.gov", 3, spec("b.example.gov"), tests_result(False, T2={"ok": False, "why": "x"}), None, ST)
check("gate: tests failed on the last try -> park", r["decision"] == "park" and "after 3 tries" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(False, blocked="captcha: Cloudflare check"), None, ST)
check("gate: blocked -> park at once", r["decision"] == "park" and r["reason"].startswith("blocked: captcha"))
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(), verdict(terms="forbid"), ST)
check("gate: terms forbid -> park at once", r["decision"] == "park" and "terms forbid" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(), verdict(records_real="no"), ST)
check("gate: records_real no -> retry", r["decision"] == "retry" and "records_real = no" in r["reason"])
r = s6_gate.decide("b.example.gov", 2, spec("b.example.gov"), tests_result(), verdict(name_field_correct="unsure"), ST, max_tries=2)
check("gate: name field unsure at max_tries -> park", r["decision"] == "park" and "name_field_correct = unsure" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), None, verdict(), ST)
check("gate: missing tests -> not live (retry)", r["decision"] == "retry" and "no test result" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(), None, ST)
check("gate: missing verdict -> not live", r["decision"] == "retry" and "no judge verdict" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(),
                   {"verdict": None, "reason": "tests did not pass"}, ST)
check("gate: judge refused -> not live", r["decision"] != "live" and "tests did not pass" in r["reason"])
r = s6_gate.decide("b.example.gov", 1, spec("b.example.gov"), tests_result(passed=True, T3={"ok": False, "why": "panel name missing"}),
                   verdict(), ST)
check("gate: T3 False -> not live", r["decision"] == "retry" and "T3 panel name missing" in r["reason"])
r = s6_gate.decide("c.example.gov", 1, spec("c.example.gov"), tests_result(), verdict(terms="unclear"), ST)
check("gate: terms unclear + robots allowed (T6 ok) -> live by default", r["decision"] == "live" and "unclear" in r["reason"])
st2 = json.loads(json.dumps(ST))
st2["judge"] = {"terms_unclear": "park"}
r = s6_gate.decide("d.example.gov", 1, spec("d.example.gov"), tests_result(), verdict(terms="unclear"), st2)
check("gate: terms unclear + setting park -> park", r["decision"] == "park" and "terms_unclear" in r["reason"])
check("gate: no live file for parked or retried sites",
      not (LIVE / "b.example.gov.json").exists() and not (LIVE / "d.example.gov.json").exists())
lines = (LIVE / "gate.csv").read_text(encoding="utf-8").splitlines()
check("gate: every decision is a line in gate.csv", len(lines) == 1 + 15 and lines[0].startswith("site,try,decision"))
check("gate: live.json lists every live site", core.read_json(LIVE / "live.json")["count"] == 2)

# ------------------------------------------------------------------ re-test
NEXT = []                                       # results the stand-in step 4 gives, in order
CALLS = []


def fake_run(site, try_no, spec_obj, ev, fetcher, settings, terms=None):
    CALLS.append((site, try_no, terms))
    return NEXT.pop(0)


s7_retest.s4_tests.run = fake_run
fetcher = fetch.Fetcher(ST, None, use_cache=False)

check("retest: nothing due right after going live", s7_retest.due(ST) == [])
rec = core.read_json(LIVE / "data.example.gov.json")
rec["last_test"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
core.write_json(LIVE / "data.example.gov.json", rec)
check("retest: a site tested 8 days ago is due", s7_retest.due(ST) == ["data.example.gov"])
st3 = json.loads(json.dumps(ST))
st3["retest"] = {"every_days": 10}
check("retest: every_days setting respected", s7_retest.due(st3) == [])

NEXT.append(tests_result())
r = s7_retest.retest("data.example.gov", fetcher, ST)
check("retest: pass -> ok, 0 fails", r["passed"] and r["state"] == "ok" and r["fails_in_row"] == 0)
check("retest: stored test terms used, try 0", CALLS[-1] == ("data.example.gov", 0, ["Acme Builders Ltd"]))
check("retest: last_test updated (not due any more)", s7_retest.due(ST) == [])
NEXT.append(tests_result(False, T5={"ok": False, "why": "ids changed"}))
r = s7_retest.retest("data.example.gov", fetcher, ST)
check("retest: one failure -> failing, 1 in a row", not r["passed"] and r["state"] == "failing" and r["fails_in_row"] == 1)
check("retest: live file has fails_in_row 1", core.read_json(LIVE / "data.example.gov.json")["fails_in_row"] == 1)
NEXT.append(tests_result(False, T2={"ok": False, "why": "name not found"}))
r = s7_retest.retest("data.example.gov", fetcher, ST)
check("retest: second failure in a row -> broken, redo step 3",
      r["state"] == "broken" and r["fails_in_row"] == 2 and r.get("redo") == "step 3"
      and r["reason"].startswith("tests failed: T2 name not found"))
check("retest: live file moved to 6_live/broken",
      not (LIVE / "data.example.gov.json").exists() and (LIVE / "broken" / "data.example.gov.json").exists())
check("retest: broken site listed for the redo", s7_retest.broken_sites() == ["data.example.gov"])
check("retest: live.json no longer has it",
      [s["site"] for s in core.read_json(LIVE / "live.json")["sites"]] == ["c.example.gov"])
hist = core.read_json(core.ROOT / "4_tests" / "data.example.gov.retest.json")
check("retest: history appended (3 lines)", isinstance(hist, list) and [h["state"] for h in hist] == ["ok", "failing", "broken"])
try:
    s7_retest.retest("data.example.gov", fetcher, ST)
    check("retest: a site that is not live raises", False)
except FileNotFoundError:
    check("retest: a site that is not live raises", True)
NEXT.append(tests_result(False, T2={"ok": False, "why": "x"}))
NEXT.append(tests_result())
s7_retest.retest("c.example.gov", fetcher, ST)
r = s7_retest.retest("c.example.gov", fetcher, ST)
check("retest: a pass resets the count", r["state"] == "ok" and r["fails_in_row"] == 0)

r = s6_gate.decide("data.example.gov", 1, changed, tests_result(), verdict(), ST)
check("gate: a broken site live again leaves broken/ and keeps counting versions",
      r["decision"] == "live" and s7_retest.broken_sites() == []
      and core.read_json(LIVE / "data.example.gov.json")["spec_version"] == 2)

# ------------------------------------------------------------------ re-test: blocked, crashed
s6_gate.decide("blk.example.gov", 1, spec("blk.example.gov"), tests_result(), verdict(), ST)
NEXT.append(tests_result(False, blocked="refused: HTTP 403"))
r = s7_retest.retest("blk.example.gov", fetcher, ST)
check("retest: blocked -> state blocked at once (first failure), the reason, no redo",
      r["state"] == "blocked" and r["fails_in_row"] == 1 and r["reason"] == "blocked: refused: HTTP 403" and "redo" not in r)
brec = core.read_json(LIVE / "blocked" / "blk.example.gov.json")
check("retest: blocked site moved to 6_live/blocked with state, reason and date",
      not (LIVE / "blk.example.gov.json").exists() and brec and brec["state"] == "blocked"
      and brec["why_blocked"] == "blocked: refused: HTTP 403" and brec.get("blocked_on") and "redo" not in brec)
check("retest: a blocked site is not on the redo list", "blk.example.gov" not in s7_retest.broken_sites())
check("retest: live.json no longer has the blocked site",
      "blk.example.gov" not in [x["site"] for x in core.read_json(LIVE / "live.json")["sites"]])
check("retest: blocked history line", core.read_json(core.ROOT / "4_tests" / "blk.example.gov.retest.json")[-1]["state"] == "blocked")
r = s6_gate.decide("blk.example.gov", 1, spec("blk.example.gov"), tests_result(), verdict(), ST)
check("gate: a blocked site live again leaves blocked/", r["decision"] == "live"
      and not (LIVE / "blocked" / "blk.example.gov.json").exists())


def crash(*a, **k):
    raise RuntimeError("parser broke")


s7_retest.s4_tests.run = crash
r = s7_retest.retest("blk.example.gov", fetcher, ST)
check("retest: a crash of the tests is a failure with the error, not a crash",
      r["state"] == "failing" and r["fails_in_row"] == 1 and not r["passed"]
      and "parser broke" in core.read_json(LIVE / "blk.example.gov.json")["last_reason"])
s7_retest.s4_tests.run = fake_run

# ------------------------------------------------------------------ gate: blocked terms, unsure judge, form used
r = s6_gate.decide("e.example.gov", 1, spec("e.example.gov"), tests_result(),
                   {"verdict": None, "blocked": "captcha: Cloudflare check", "reason": "blocked: captcha: Cloudflare check"}, ST)
check("gate: judge blocked on the terms page -> park at once", r["decision"] == "park"
      and r["reason"] == "blocked: captcha: Cloudflare check")
r = s6_gate.decide("e.example.gov", 1, spec("e.example.gov"), tests_result(), {"verdict": verdict(), "unsure": True}, ST)
check("gate: judge result unsure -> retry", r["decision"] == "retry" and "judge unsure" in r["reason"])
r = s6_gate.decide("e.example.gov", 3, spec("e.example.gov"), tests_result(), {"verdict": verdict(), "unsure": True}, ST)
check("gate: judge unsure on the last try -> park", r["decision"] == "park" and "judge unsure" in r["reason"])
r = s6_gate.decide("e.example.gov", 1, spec("e.example.gov"), tests_result(), verdict(confidence=0.5), ST)
check("gate: low confidence and not escalated -> retry", r["decision"] == "retry" and "judge unsure" in r["reason"])
r = s6_gate.decide("e.example.gov", 1, spec("e.example.gov"), tests_result(),
                   {"verdict": verdict(confidence=0.5), "escalated": True}, ST)
check("gate: low confidence from the escalation judge -> live", r["decision"] == "live")

fs = spec("f.example.gov", "form")
del fs["spec"]["form"]
s6_gate.decide("f.example.gov", 1, fs, {**tests_result(), "form_used": {"index": 2, "submit": {"go": "Search"}}}, verdict(), ST)
frec = core.read_json(LIVE / "f.example.gov.json")
check("gate: form spec without form/submit gets the ones the tests used",
      frec["spec"]["spec"]["form"] == {"index": 2} and frec["spec"]["spec"]["submit"] == {"go": "Search"}
      and "form" not in fs["spec"])
s6_gate.decide("g.example.gov", 1, spec("g.example.gov", "form", submit={"btn": "Find"}),
               {**tests_result(), "form_used": {"index": 3, "submit": {"go": "Search"}}}, verdict(), ST)
grec = core.read_json(LIVE / "g.example.gov.json")
check("gate: a form spec's own form and submit are kept",
      grec["spec"]["spec"]["form"] == {"index": 0} and grec["spec"]["spec"]["submit"] == {"btn": "Find"})

# ------------------------------------------------------------------ export
for k in ("html", "form", "bulk", "platform", "code"):
    s6_gate.decide(f"{k}.example.gov", 1, spec(f"{k}.example.gov", k), tests_result(), verdict(), ST)
sp = spec("ckan.example.gov", "platform", platform="ckan")
s6_gate.decide("ckan.example.gov", 1, sp, tests_result(), verdict(), ST)
p = export.to_govportal()
out = core.read_json(p)
check("export: file in ROOT/export named by UTC date",
      p.parent == core.ROOT / "export" and p.name == f"govportal_{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}.json")
check("export: rest specs by id in govportal shape",
      out["rest"]["data_example_gov"]["requests"][0]["title"] == "legalName|name"
      and out["rest"]["data_example_gov"]["hosts"] == ["data.example.gov"]
      and out["rest"]["data_example_gov"]["source"] == "auto-added (govonboard)")
check("export: html, form, bulk specs", out["html"]["html_example_gov"]["url"].endswith("/search?q={term}")
      and out["form"]["form_example_gov"]["fields"] == {"name": "{term}"} and out["bulk"]["bulk_example_gov"]["files"])
rows = {r["host"]: r for r in out["sites"]}
check("export: platform rows that govportal routes (socrata /resource/, ckan /api/3/action)",
      "/resource/" in rows["platform.example.gov"]["api_endpoint"] and rows["platform.example.gov"]["api"] == "Yes"
      and "/api/3/action" in rows["ckan.example.gov"]["api_endpoint"] and rows["ckan.example.gov"]["government"] == "Yes")
check("export: code list and note", out["code"][0]["site"] == "code.example.gov" and "def search" in out["code"][0]["code"]
      and out["note"] == "for review in a pull request; nothing in govportal was changed")
for bad in (core.REPO / "govportal", core.REPO / "registry" / "x"):
    try:
        export.to_govportal(bad)
        check(f"export: refuses {bad.relative_to(core.REPO)}", False)
    except ValueError:
        check(f"export: refuses {bad.relative_to(core.REPO)}", True)
check("export: a site whose last re-test failed is under failing with the reason, not with the specs",
      "blk_example_gov" not in out["rest"]
      and [(x["site"], x["fails_in_row"]) for x in out["failing"]] == [("blk.example.gov", 1)]
      and "parser broke" in out["failing"][0]["reason"])
check("export: passing specs still exported", "e_example_gov" in out["rest"] and "data_example_gov" in out["rest"])
other = Path(tempfile.mkdtemp(prefix="govonboard_export_"))
check("export: out_dir respected", export.to_govportal(other).parent == other)

print("all passed" if not FAILS else f"{len(FAILS)} failed: {', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)

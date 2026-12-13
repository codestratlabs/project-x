"""Step 7, the weekly re-test of live sites: T1-T7 again with the stored test terms. Code only, no model (PLAN.md 6).

    due(settings) -> [site]             live sites whose last test is older than settings retest.every_days (7)
    retest(site, fetcher, settings)     -> {"passed", "fails_in_row", "state": "ok" | "failing" | "broken" | "blocked",
                                        ...} result appended to 4_tests/<site>.retest.json; 6_live/<site>.json updated
                                        (last_test, fails_in_row, last_reason). settings retest.fails_to_break (2)
                                        failures in a row = broken: the live file moves to 6_live/broken/<site>.json and
                                        the site waits for step 3 again (the pipeline does the redo). A blocked re-test
                                        (403/429, robots.txt, CAPTCHA, login, needs key) leaves live at once: the file
                                        moves to 6_live/blocked/<site>.json, no redo (the pipeline parks it). A crash
                                        of the tests counts as a failure with the error as the reason.
    broken_sites() -> [site]            sites in 6_live/broken/, the redo list (never the blocked ones)

The tests run as try 0 of step 4 (4_tests/<site>.try0.json is the latest re-test; the history is the .retest.json).
"""
from __future__ import annotations

import datetime as dt

from .. import core, fetch
from . import s4_tests, s6_gate

RETEST_TRY = 0


def _settings(settings: dict) -> tuple[float, int]:
    r = settings.get("retest") or {}
    return float(r.get("every_days", 7)), int(r.get("fails_to_break", 2))


def _when(stamp) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def due(settings: dict) -> list[str]:
    every, _ = _settings(settings)
    cut = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=every)
    out = []
    for site, rec in s6_gate.live_sites().items():
        last = _when(rec.get("last_test"))
        if last is None or last <= cut:
            out.append(site)
    return out


def broken_sites() -> list[str]:
    return sorted(f.stem for f in (core.folder("6_live") / "broken").glob("*.json"))


def retest(site: str, fetcher: fetch.Fetcher, settings: dict) -> dict:
    d = core.folder("6_live")
    rec = core.read_json(d / f"{site}.json")
    if not isinstance(rec, dict) or not rec.get("spec"):
        raise FileNotFoundError(f"{site} is not live (no 6_live/{site}.json)")
    _, to_break = _settings(settings)
    ev = (core.read_json(core.ROOT / "2_probe" / f"{site}.json") or {}).get("evidence") or {}
    terms = list(rec.get("test_terms") or rec["spec"].get("test_terms") or []) or None
    try:
        t = s4_tests.run(site, RETEST_TRY, rec["spec"], ev, fetcher, settings, terms=terms)
    except Exception as e:                      # a crash of the tests is a failed re-test, not a crashed pipeline
        t = {"passed": False, "tests": {}, "blocked": "", "error": f"tests crashed: {type(e).__name__}: {str(e)[:300]}"}
    passed = bool(t.get("passed"))
    blocked = "" if passed else str(t.get("blocked") or "")
    fails = 0 if passed else int(rec.get("fails_in_row") or 0) + 1
    state = "ok" if passed else ("blocked" if blocked else "broken" if fails >= to_break else "failing")
    now = core.now()
    line = {"at": now, "passed": passed, "state": state, "fails_in_row": fails, "blocked": blocked,
            "error": str(t.get("error") or ""),
            "requests": t.get("requests", 0), "terms": list(t.get("terms") or []),
            "tests": {n: {"ok": (x or {}).get("ok"), "why": str((x or {}).get("why") or "")[:300]}
                      for n, x in sorted((t.get("tests") or {}).items())},
            "spec_version": rec.get("spec_version")}
    hist_file = core.folder("4_tests") / f"{site}.retest.json"
    hist = core.read_json(hist_file, [])
    core.write_json(hist_file, (hist if isinstance(hist, list) else []) + [line])
    rec.update({"last_test": now, "fails_in_row": fails, "last_passed": passed, "last_reason": "" if passed else _why(line)})
    if passed:
        rec["last_pass"] = now
    out = {"passed": passed, "fails_in_row": fails, "state": state, "site": site}
    if state == "blocked":                      # the site refuses scripts now: out of live at once, never redone
        rec.update({"state": "blocked", "blocked_on": now, "why_blocked": _why(line)})
        core.write_json(d / "blocked" / f"{site}.json", rec)
        (d / f"{site}.json").unlink(missing_ok=True)
        out["reason"] = rec["why_blocked"]
    elif state == "broken":
        rec.update({"broke_on": now, "redo": "step 3", "why_broken": _why(line)})
        core.write_json(d / "broken" / f"{site}.json", rec)
        (d / f"{site}.json").unlink(missing_ok=True)
        out["redo"] = "step 3"
        out["reason"] = rec["why_broken"]
    else:
        core.write_json(d / f"{site}.json", rec)
    s6_gate.rebuild_live()
    return out


def _why(line: dict) -> str:
    if line["blocked"]:
        return "blocked: " + str(line["blocked"])
    if line.get("error"):
        return line["error"][:600]
    bad = [f"{n} {x['why']}".strip() for n, x in line["tests"].items() if x["ok"] is False or (x["ok"] is None and n != "T3")]
    return "tests failed: " + ("; ".join(bad) or "passed is not true")[:600]

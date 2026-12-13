"""Offline end-to-end checks of steps 1-7 and export (no internet, no real model): a stand-in licensing site with a
JSON search API its own page calls, stand-in models for the planner and the judge.

    python3 govonboard/tests/test_pipeline.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ["GOVONBOARD_DIR"] = tempfile.mkdtemp(prefix="govonboard_pipe_")      # never the real data folder
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govonboard import core, export, llm, pipeline  # noqa: E402
from govonboard.stages import s7_retest  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK    " if cond else "FAIL  ") + name)
    if not cond:
        FAILS.append(name)


NAMES = ["Acme Builders Ltd", "Acme Holdings", "Beta Services Pty", "Gamma Construction", "Delta Services Group"]
HOME = ("<html><head><title>State Licensing Board</title></head><body><div id='root'></div>"
        + "<noscript>You need to enable JavaScript to run this app.</noscript>"
        + "<script>function find(t){return fetch('/api/v1/licensees?q='+encodeURIComponent(t)).then(r=>r.json())}</script>"
        + "</body></html>")
MODE = {"api": "ok"}          # ok | down | refused


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        u = urlsplit(self.path)
        if u.path == "/robots.txt":
            status, ctype, body = 200, "text/plain", "User-agent: *\nDisallow: /private\n"
        elif u.path == "/":
            status, ctype, body = 200, "text/html; charset=utf-8", HOME
        elif u.path == "/api/v1/licensees" and MODE["api"] == "ok":
            q = (parse_qs(u.query).get("q") or [""])[0].lower()
            rows = [{"legalName": n, "licence": f"L-{i}", "issued": "2024-01-0%d" % (i + 1)}
                    for i, n in enumerate(NAMES) if q and all(w in n.lower() for w in q.split())]
            status, ctype, body = 200, "application/json", json.dumps({"total": len(rows), "items": rows})
        elif u.path == "/api/v1/licensees" and MODE["api"] == "refused":
            status, ctype, body = 403, "text/html", "<html><title>Forbidden</title>Forbidden</html>"
        elif u.path == "/api/v1/licensees":
            status, ctype, body = 500, "text/html", "<html>error</html>"
        else:
            status, ctype, body = 404, "text/html", "<html>not here</html>"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"

ST = core.load_settings()
ST["http"].update(per_host_interval=0.0, retries=0, connect_timeout=2, read_timeout=5, cache_ttl_days=0)
ST["models"].update(classifier="", judge="anthropic/test-judge", judge_escalate="openai/test-judge",
                    planner=["openai/test-plan", "anthropic/test-plan", "deepseek/test-plan"], reader="openai/test-read")
llm.set_models([{"id": m, "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
                 "supported_parameters": ["structured_outputs", "response_format", "max_tokens"]}
                for m in ("anthropic/test-judge", "openai/test-judge", "openai/test-plan", "anthropic/test-plan",
                          "deepseek/test-plan", "openai/test-read")])
SENT = []
JUDGE_YES = {"records_real": "yes", "name_field_correct": "yes", "useful_for_company_research": "yes", "terms": "allow",
             "confidence": 0.95, "reason": "licensee records with names", "instructions_seen": ""}


def transport(payload):
    SENT.append(payload)
    name = ((payload.get("response_format") or {}).get("json_schema") or {}).get("name", "")
    data = JUDGE_YES if name == "judge_verdict" else {}
    return {"provider": "Stand-in", "choices": [{"message": {"content": json.dumps(data)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 100, "cost": 0.0001,
                      "prompt_tokens_details": {"cached_tokens": 0}, "completion_tokens_details": {"reasoning_tokens": 0}}}


llm.TRANSPORT = transport
run = pipeline.Run(settings=ST, use_cache=False)
run.fetcher.backoff = 0.0

# ------------------------------------------------------------------ steps 1-6: a recipe goes live
res = pipeline.onboard_all(BASE + "/", run, force=True)
site = res["site"]
print("   state:", res["state"])
check("onboard: a JSON search API the page calls becomes a recipe spec that goes live", res["state"].startswith("live: recipe"))
live = core.read_json(core.ROOT / "6_live" / f"{site}.json", {}) or {}
check("live file: spec, tests, verdict, source", live.get("spec") and live.get("source", "").startswith("auto-added")
      and (live.get("verdict") or {}).get("records_real") == "yes")
check("every step left its file", all(list((core.ROOT / d).glob(f"{site}*")) for d in ("1_inbox", "2_probe", "3_spec", "4_tests", "5_judge", "6_live")))
judge_calls = [p for p in SENT if ((p.get("response_format") or {}).get("json_schema") or {}).get("name") == "judge_verdict"]
check("the judge was asked once; no planner call was needed", len(judge_calls) >= 1 and not any(
      ((p.get("response_format") or {}).get("json_schema") or {}).get("name", "").startswith("plan") for p in SENT))

# ------------------------------------------------------------------ export: a file for review, govportal untouched
gp = core.REPO / "govportal" / "specs" / "rest.json"
before = gp.read_bytes() if gp.exists() else b""
out = export.to_govportal()
ex = json.loads(Path(out).read_text(encoding="utf-8"))
check("export: the live spec in govportal's rest format, in govonboard's own folder", str(out).startswith(str(core.ROOT))
      and any("requests" in v for v in (ex.get("rest") or {}).values()))
check("export: govportal itself is not changed", (gp.read_bytes() if gp.exists() else b"") == before)

# ------------------------------------------------------------------ step 7: re-test, broken, blocked


def age(s):
    f = core.ROOT / "6_live" / f"{s}.json"
    d = core.read_json(f, {})
    d["last_test"] = "2020-01-01T00:00:00Z"
    core.write_json(f, d)


age(site)
check("retest: an old live site is due", site in s7_retest.due(ST))
r = pipeline.retest_all(run)
check("retest: it still passes", r and r[0]["state"] == "re-test ok")
MODE["api"] = "down"
age(site)
r1 = pipeline.retest_all(run)
age(site)
r2 = pipeline.retest_all(run)
print("   ", r1[0]["state"], "|", r2[0]["state"])
check("retest: one failure is 'failing', the second makes it broken and step 3 is tried again",
      r1[0]["state"] == "re-test failing" and r2[0]["state"].startswith("broken, redone"))
check("retest: a broken site that cannot be fixed is parked 'broke on <date>'",
      "broke on" in (core.read_json(core.ROOT / "7_parked" / f"{site}.json", {}) or {}).get("reason", ""))

# a site that refuses at the re-test is parked at once
MODE["api"] = "ok"
res = pipeline.step3to6(site, run)
check("the site goes live again once the API works", res["state"].startswith("live"))
MODE["api"] = "refused"
age(site)
r = pipeline.retest_all(run)
print("   ", r[0]["state"])
check("retest: a 403 at the re-test parks the site at once (no second chance, no redo)",
      r[0]["state"].startswith("park: blocked") and not (core.ROOT / "6_live" / f"{site}.json").exists())

# ------------------------------------------------------------------ no recipe: the planner writes the spec
HOME2 = ("<html><head><title>Licensee Data API</title></head><body><div id='root'></div>"
         "<noscript>You need to enable JavaScript to run this app.</noscript><script src='/app.js'></script></body></html>")


class Handler2(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        u = urlsplit(self.path)
        if u.path == "/robots.txt":
            status, ctype, body = 200, "text/plain", "User-agent: *\nAllow: /\n"
        elif u.path == "/":
            status, ctype, body = 200, "text/html; charset=utf-8", HOME2
        elif u.path == "/data/v2/search":
            q = (parse_qs(u.query).get("name") or [""])[0].lower()
            rows = [{"name": n, "id": f"N{i}"} for i, n in enumerate(NAMES) if q and all(w in n.lower() for w in q.split())]
            status, ctype, body = 200, "application/json", json.dumps({"results": rows})
        else:
            status, ctype, body = 404, "text/html", "<html>not here</html>"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


srv2 = ThreadingHTTPServer(("127.0.0.1", 0), Handler2)
threading.Thread(target=srv2.serve_forever, daemon=True).start()
BASE2 = f"http://127.0.0.1:{srv2.server_address[1]}"
PLAN = {"note": "the API answers name searches", "actions": [], "test_terms": ["Gamma Construction"], "give_up": "",
        "spec_json": json.dumps({"kind": "rest", "title": "Licensee search", "spec": {"requests": [
            {"method": "GET", "url": BASE2 + "/data/v2/search?name={term}", "items": "results", "title": "name", "id": "id",
             "match": "fields"}]}})}
PLAN_CALLS = []


def transport2(payload):
    name = ((payload.get("response_format") or {}).get("json_schema") or {}).get("name", "")
    if name.startswith("plan"):
        PLAN_CALLS.append(payload)
        data = PLAN
    else:
        data = JUDGE_YES if name == "judge_verdict" else {}
    return {"provider": "Stand-in", "choices": [{"message": {"content": json.dumps(data)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 100, "cost": 0.0001,
                      "prompt_tokens_details": {"cached_tokens": 0}, "completion_tokens_details": {"reasoning_tokens": 0}}}


llm.TRANSPORT = transport2
res2 = pipeline.onboard_all(BASE2 + "/", run, force=True)
print("   state:", res2["state"])
check("no recipe fits: planner try 1 writes a rest spec, it passes the tests, the judge and the gate",
      res2["state"].startswith("live: planner:openai/test-plan") and len(PLAN_CALLS) == 1)
plan_file = core.read_json(core.ROOT / "3_spec" / f"{res2['site']}.try1.json", {}) or {}
check("the planner's try is a file in 3_spec", bool(plan_file.get("spec")))
srv2.shutdown()

srv.shutdown()
print("\n" + ("all passed" if not FAILS else f"{len(FAILS)} failed"))
sys.exit(1 if FAILS else 0)

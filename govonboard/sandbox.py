"""Run AI-written connector code safely (PLAN.md section 5b). The code is data until these checks pass.

    run(code, query, fetcher, scope, ...) -> {"ok", "rows", "error", "fetches", "blocked", "printed", "seconds"}

The code runs in sandbox_child.py, a separate process with no environment, CPU, memory and file-size limits and,
on macOS, `sandbox-exec` denying the network and file writes. The child cannot reach the web: each fetch() is a
message to this process, which makes the request with fetch.Fetcher inside the site's Scope, so robots.txt, one
organisation, the rate limit, the size cap and "no cookies" hold for generated code as for everything else.
Added here: at most max_fetches per run, GET only unless the probe saw a public POST form or API at that address,
and a bot check or CAPTCHA page stops the run (the site is parked, never worked around).
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from . import fetch
from .sandbox_child import check  # noqa: F401  (the same check runs here and again in the child)
from .stages import s2_probe

CHILD = Path(__file__).resolve().with_name("sandbox_child.py")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROFILE = "(version 1)(allow default)(deny network*)(deny file-write* (subpath \"/\"))(allow file-write-data (literal \"/dev/null\"))"


def _limits(cpu: int, mem: int):
    def apply():                                         # runs in the child between fork and exec
        import resource
        for lim, val in ((resource.RLIMIT_CPU, (cpu, cpu + 2)), (resource.RLIMIT_FSIZE, (0, 0)),
                         (resource.RLIMIT_CORE, (0, 0)), (resource.RLIMIT_NOFILE, (64, 64)),
                         (resource.RLIMIT_AS, (mem, mem)), (resource.RLIMIT_DATA, (mem, mem))):
            try:
                resource.setrlimit(lim, val)
            except (ValueError, OSError):
                pass                                     # macOS ignores RLIMIT_AS; the wall clock still stops the child
    return apply


def layers() -> list[str]:
    out = ["code check (AST)", "safe builtins", "audit hook", "CPU, memory, file-size limits", "fetch.py bridge"]
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        out.append("sandbox-exec: no network, no file writes")
    return out


def run(code: str, query: str, fetcher: fetch.Fetcher, scope: fetch.Scope, *, post_ok=(), max_fetches: int = 6,
        timeout: float = 90, cpu: int = 15, mem: int = 768 * 2**20, text_chars: int = 300_000) -> dict:
    res = {"ok": False, "rows": [], "error": "", "fetches": [], "blocked": "", "printed": "", "seconds": 0.0}
    problems = check(code)
    if problems:
        res["error"] = "code check: " + "; ".join(problems)
        return res
    cmd = [sys.executable, "-I", "-S", "-B", str(CHILD)]
    if sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC):
        cmd = [SANDBOX_EXEC, "-p", PROFILE] + cmd
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", env={"PYTHONIOENCODING": "utf-8"}, cwd="/", preexec_fn=_limits(cpu, mem),
                         close_fds=True, start_new_session=True)
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(x) for x in p.stdout] + [lines.put(None)], daemon=True).start()
    post_ok = {_no_query(u) for u in post_ok if u}
    try:
        _send(p, {"code": code, "query": query})
        while True:
            left = timeout - (time.monotonic() - t0)
            try:
                line = lines.get(timeout=min(max(left, 0.01), 0.3))
            except queue.Empty:
                if left <= 0:
                    res["error"] = f"timed out after {timeout:.0f} s"
                    break
                if _rss(p.pid) > mem:                    # macOS ignores RLIMIT_AS: watch the memory from here
                    res["error"] = f"used more than {mem // 2**20} MB of memory"
                    break
                continue
            if line is None:
                err = (p.stderr.read() or "").strip().splitlines()
                res["error"] = "the code's process ended: " + (err[-1][:300] if err else f"exit {p.wait()}")
                break
            msg = json.loads(line)
            if msg.get("op") == "fetch":
                reply = _fetch(msg, fetcher, scope, post_ok, res, max_fetches, text_chars, query)
                _send(p, reply)
                continue
            res["printed"] = msg.get("printed", "")
            if msg.get("op") == "done":
                rows = msg.get("rows")
                res["ok"], res["rows"] = isinstance(rows, list), rows if isinstance(rows, list) else []
                if not res["ok"]:
                    res["error"] = "search() must return a list"
            else:
                res["error"] = str(msg.get("error", "unknown error"))[:500]
            break
    except (BrokenPipeError, ValueError) as e:
        res["error"] = f"the code's process failed: {e}"
    finally:
        if p.poll() is None:
            try:
                os.killpg(p.pid, 9)                      # the whole group: sandbox-exec and the Python under it
            except OSError:
                p.kill()
        p.wait()
        for s in (p.stdin, p.stdout, p.stderr):
            try:
                s.close()
            except OSError:
                pass
    if res["blocked"]:
        res["ok"], res["error"] = False, f"bot check or CAPTCHA ({res['blocked']}): the site is parked, not worked around"
    res["seconds"] = round(time.monotonic() - t0, 1)
    return res


def _rss(pid: int) -> int:
    """Bytes of memory the process (and a sandbox-exec wrapper's child) holds; 0 when unknown."""
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-g", str(os.getpgid(pid))], capture_output=True, text=True, timeout=2).stdout
        return sum(int(x) for x in out.split() if x.isdigit()) * 1024
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


def excerpt(text: str, term: str, n: int = 1200) -> str:
    """What a retry shows the model of an answer: around the first match of the term, else the start of the body."""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text[:400_000])
    t = re.sub(r"\s+", " ", t)
    i = t.lower().find(term.lower()) if term else -1
    if i < 0:
        b = t.lower().find("<body")
        i = b if b >= 0 else 0
        return t[i:i + n]
    return t[max(0, i - n // 3):i + 2 * n // 3]


def _send(p, msg: dict) -> None:
    p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    p.stdin.flush()


def _no_query(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}{u.path}".lower().rstrip("/")


def _fetch(msg, fetcher, scope, post_ok, res, max_fetches, text_chars, query) -> dict:
    url, method = msg.get("url") or "", msg.get("method") or "GET"
    params, data, body = msg.get("params"), msg.get("data"), msg.get("json_body")
    entry = {"method": method, "url": url[:300]}
    res["fetches"].append(entry)
    if res["blocked"]:
        return {"stop": "the site showed a bot check"}
    if len(res["fetches"]) > max_fetches:
        entry["refused"] = f"more than {max_fetches} fetches"
        return {"stop": entry["refused"]}
    if not url.startswith(("http://", "https://")):
        entry["refused"] = "not an http(s) address"
        return {"status": 0, "url": url, "error": entry["refused"]}
    if params is not None:
        if not isinstance(params, dict) or not all(isinstance(v, (str, int, float)) for v in params.values()):
            entry["refused"] = "params must be a dict of text or numbers"
            return {"status": 0, "url": url, "error": entry["refused"]}
        url += ("&" if "?" in url else "?") + urlencode({str(k): str(v) for k, v in params.items()})
        entry["url"] = url[:300]
    if method == "GET":
        a = fetcher.get(url, scope, label="code")
    elif method == "POST":
        if _no_query(url) not in post_ok:
            entry["refused"] = "POST only to a public form or API the probe saw"
            return {"status": 0, "url": url, "error": entry["refused"]}
        if data is not None and not (isinstance(data, dict) and all(isinstance(v, (str, int, float)) for v in data.values())):
            entry["refused"] = "data must be a dict of text or numbers"
            return {"status": 0, "url": url, "error": entry["refused"]}
        a = fetcher.post(url, scope, data={str(k): str(v) for k, v in data.items()} if data else None,
                         json_body=body if isinstance(body, (dict, list)) else None, label="code")
    else:
        entry["refused"] = "only GET and POST"
        return {"status": 0, "url": url, "error": entry["refused"]}
    page = s2_probe.parse_html(a.text, a.final_url or url) if a.kind == "html" else {"text_chars": len(a.text)}
    mk = s2_probe.markers(a, page, url) if a.body else {}
    if mk.get("challenge") or (mk.get("captcha_widget") and a.kind == "html" and page.get("text_chars", 0) < 1500):
        res["blocked"] = mk.get("challenge") or "CAPTCHA"
        entry.update(status=a.status, blocked=res["blocked"])
        return {"stop": "the site showed a bot check"}
    entry.update(status=a.status, kind=a.kind, bytes=len(a.body), error=a.error[:120], cached=a.from_cache,
                 excerpt=excerpt(a.text, query) if a.body else "")
    return {"status": a.status, "url": a.final_url or url, "ctype": a.ctype, "text": a.text[:text_chars],
            "error": a.error}

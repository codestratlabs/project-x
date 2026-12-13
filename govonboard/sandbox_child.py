"""The locked room that runs AI-written connector code (PLAN.md section 5b). Stand-alone: imports nothing from govonboard.

The parent (sandbox.py) starts this file as `python3 -I -S sandbox_child.py` with no environment, resource limits and,
on macOS, `sandbox-exec` with network and file writes denied. It sends one JSON line {code, query}; the code's
`search(query, fetch)` runs; every `fetch(...)` is a JSON line to the parent, which makes the request with fetch.py
(robots.txt, one organisation, rate limit, size cap, no cookies) and sends the answer back. The child itself has no
way to the network.

Layers, each enough on its own for the common escapes:
1. check(): the code is read before it runs (AST): imports from a short list only, no name or attribute starting
   with "_", no frame/code/generator internals, no eval/exec/open/getattr/..., only defs and imports at top level.
2. The code runs with a small set of builtins and a guarded import.
3. An audit hook (cannot be removed) refuses files, sockets, processes and new imports outside the list.
4. The parent's OS limits: CPU seconds, memory, no file writes, no network (sandbox-exec where available).
"""
from __future__ import annotations

import ast
import re
import sys

MAX_CODE = 16_000
ALLOWED_IMPORTS = {"re", "json", "html", "html.parser", "math", "datetime", "csv", "urllib.parse", "itertools",
                   "collections", "string", "unicodedata", "xml.etree.ElementTree"}
BAD_NAMES = {"eval", "exec", "compile", "open", "input", "breakpoint", "globals", "locals", "vars", "dir", "getattr",
             "setattr", "delattr", "hasattr", "memoryview", "help", "exit", "quit", "type", "object",
             "classmethod", "staticmethod", "property", "id", "callable", "bytearray", "copyright", "credits", "license"}
INTERNAL = {"_strptime"}                                 # never importable by the code itself (check() refuses "_")
BAD_ATTR = re.compile(r"^(?!__init__$)(_|(gi|cr|ag|f|tb|co)_)|^(mro|format|format_map|with_traceback|func_globals|func_code)$"
                      # helpers that call getattr for the code (string.Formatter().get_field("0.__globals__", ...))
                      r"|^(Formatter|Template|get_field|get_value|vformat|convert_field|attrgetter|methodcaller)$"
                      # modules an allowed module imported for itself (xml.etree.ElementTree.sys, urllib.parse.types)
                      r"|^(sys|os|io|codecs|types|functools|warnings|weakref|contextlib|builtins|importlib|operator|copyreg"
                      r"|gc|inspect|abc|enum|ipaddress|pyexpat|encodings|locale)$")
# what the code gets of an allowed module: its public names, without the modules it imported and these helpers
HIDDEN = {"string": {"Formatter", "Template"}}
BAD_NODES = (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith, ast.Await)


def check(code: str) -> list[str]:
    """Problems that stop the code from running ([] = may run). Also used by the parent before it starts a child."""
    if not isinstance(code, str) or not code.strip():
        return ["no code"]
    if len(code) > MAX_CODE:
        return [f"code longer than {MAX_CODE} characters"]
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"syntax error line {e.lineno}: {e.msg}"]
    bad = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Assign) and _constant(node.value):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):       # a docstring
            continue
        bad.append(f"line {node.lineno}: only imports, defs, classes and constants at top level")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "search" for n in tree.body):
        bad.append("no top-level def search(query, fetch)")
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, BAD_NODES):
            bad.append(f"line {line}: {type(node).__name__} is not allowed")
        elif isinstance(node, ast.Import):
            bad += [f"line {line}: import {a.name} is not allowed" for a in node.names if a.name not in ALLOWED_IMPORTS]
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                bad.append(f"line {line}: from {node.module} import is not allowed")
            bad += [f"line {line}: import of {a.name}" for a in node.names if a.name == "*" or a.name.startswith("_")]
        elif isinstance(node, ast.Name) and (node.id.startswith("_") or node.id in BAD_NAMES):
            bad.append(f"line {line}: the name {node.id} is not allowed")
        elif isinstance(node, ast.Attribute) and BAD_ATTR.search(node.attr):
            bad.append(f"line {line}: the attribute .{node.attr} is not allowed")
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name.startswith("_") and node.name != "__init__":
            bad.append(f"line {line}: the name {node.name} is not allowed")
        elif isinstance(node, ast.arg) and node.arg.startswith("_"):
            bad.append(f"line {line}: the argument {node.arg} is not allowed")
        elif isinstance(node, ast.keyword) and node.arg and node.arg.startswith("_"):
            bad.append(f"line {line}: the keyword {node.arg} is not allowed")
        elif isinstance(node, ast.ClassDef) and (node.keywords or node.decorator_list):
            bad.append(f"line {line}: class keywords and decorators are not allowed")
        elif isinstance(node, ast.FunctionDef) and node.decorator_list:
            bad.append(f"line {line}: decorators are not allowed")
    return list(dict.fromkeys(bad))[:12]


def _constant(v) -> bool:
    try:
        ast.literal_eval(v)
        return True
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr == "compile" \
            and isinstance(v.func.value, ast.Name) and v.func.value.id == "re" \
            and all(isinstance(a, ast.Constant) or (isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name)
                                                    and a.value.id == "re") or isinstance(a, ast.BinOp) for a in v.args)


# ----------------------------------------------------------------------------------------------- the child process
def _proxies(loaded: dict, module_type) -> dict:
    """name -> a stand-in for each allowed module and its parent packages: the module's public names only, without
    the modules it imported itself (xml.etree.ElementTree.sys would be the real sys) or the HIDDEN helpers.
    Submodules are linked to their own stand-ins, so `import urllib.parse` then `urllib.parse.quote` works."""
    names = set()
    for m in ALLOWED_IMPORTS:
        parts = m.split(".")
        names.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    out = {}
    for name in names:
        p = module_type(name)
        for k, v in vars(loaded[name]).items():
            if not k.startswith("_") and not isinstance(v, module_type) and k not in HIDDEN.get(name, ()):
                setattr(p, k, v)
        out[name] = p
    for name in names:
        if "." in name:
            parent, child = name.rsplit(".", 1)
            setattr(out[parent], child, out[name])
    return out


DENY_IMPORT = re.compile(r"^(os|posix|nt|socket|_socket|ssl|_ssl|select|selectors|subprocess|_posixsubprocess|ctypes|"
                         r"_ctypes|multiprocessing|threading|_thread|signal|pty|fcntl|resource|asyncio|http|urllib\.request|"
                         r"ftplib|smtplib|poplib|imaplib|telnetlib|webbrowser|shutil|pathlib|tempfile|glob|importlib|pickle|"
                         r"_pickle|marshal|shelve|dbm|sqlite3|code|codeop|pdb|inspect|gc|builtins|sysconfig|zipimport|"
                         r"runpy|mmap|io|_io|faulthandler|tracemalloc|sys)(\.|$)")
BAD_EVENTS = ("open", "socket.", "subprocess.", "os.", "shutil.", "ctypes.", "sys._getframe", "sys.settrace",
              "sys.setprofile", "sys.addaudithook", "code.__new__", "function.__new__", "object.__setattr__",
              "object.__delattr__", "marshal.", "pickle.", "import", "compile", "exec", "mmap.", "winreg.", "cpython.")


def main() -> None:
    import builtins
    import collections
    import csv
    import datetime
    import html
    import html.parser
    import itertools
    import json
    import math
    import string
    import unicodedata
    import urllib.parse
    import xml.etree.ElementTree
    import _strptime  # noqa: F401  (datetime.strptime imports it lazily; files are closed after boot)
    import encodings.latin_1, encodings.cp1252, encodings.ascii, encodings.utf_16  # noqa: E401,F401

    proto_in, proto_out = sys.stdin, sys.__stdout__
    printed: list[str] = []
    import types
    modules = _proxies(sys.modules, types.ModuleType)

    def send(msg: dict) -> None:
        proto_out.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proto_out.flush()

    class Answer:
        """What fetch() gives the code: .status .url .ok .text .ctype .error .json()"""

        def __init__(self, d):
            self.status, self.url, self.text = int(d.get("status") or 0), str(d.get("url") or ""), str(d.get("text") or "")
            self.ctype, self.error = str(d.get("ctype") or ""), str(d.get("error") or "")
            self.ok = 200 <= self.status < 300 and not self.error

        def json(self):
            return json.loads(self.text.lstrip("﻿"))

    def fetch(url, params=None, method="GET", data=None, json_body=None):
        send({"op": "fetch", "url": str(url), "params": params, "method": str(method).upper(), "data": data,
              "json_body": json_body})
        line = proto_in.readline()
        if not line:
            raise SystemExit(3)
        d = json.loads(line)
        if d.get("stop"):
            raise RuntimeError("stopped by the parent: " + d["stop"])
        return Answer(d)

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name in INTERNAL and name in sys.modules:     # imports the C datetime module makes itself
            return sys.modules[name]
        if level or name not in ALLOWED_IMPORTS:
            raise ImportError(f"import {name} is not allowed")
        return modules[name] if fromlist else modules[name.split(".")[0]]

    def capture_print(*args, sep=" ", end="\n", **_):
        if sum(map(len, printed)) < 4000:
            printed.append(sep.join(map(str, args)) + end)

    safe = {n: getattr(builtins, n) for n in (
        "abs", "all", "any", "bool", "bytes", "chr", "dict", "divmod", "enumerate", "filter", "float", "format",
        "frozenset", "hash", "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min", "next",
        "ord", "pow", "range", "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip",
        "True", "False", "None", "Exception", "ValueError", "KeyError", "IndexError", "TypeError", "AttributeError",
        "StopIteration", "RuntimeError", "ZeroDivisionError", "LookupError", "ArithmeticError", "UnicodeError",
        "NotImplementedError", "super")}
    safe.update(__import__=guarded_import, __build_class__=builtins.__build_class__, print=capture_print)

    req = json.loads(proto_in.readline())
    problems = check(req["code"])
    if problems:
        send({"op": "error", "error": "code check: " + "; ".join(problems)})
        return
    code_obj = builtins.compile(req["code"], "<connector>", "exec")
    for m in ("socket", "_socket", "ssl", "_ssl", "subprocess", "ctypes", "_ctypes", "multiprocessing", "pty", "http",
              "urllib.request", "shutil", "pathlib", "tempfile", "importlib", "pickle", "marshal"):
        sys.modules[m] = None

    one_exec = [True]                                    # the hook lets exactly one exec through: the checked code

    def hook(event, args):
        if event == "exec" and one_exec:
            one_exec.clear()
            return
        if event == "import":
            if DENY_IMPORT.search(str(args[0])) and str(args[0]) not in sys.modules:
                raise PermissionError(f"sandbox: import {args[0]}")
            return
        if event.startswith(BAD_EVENTS):
            raise PermissionError(f"sandbox: {event}")

    sys.addaudithook(hook)
    g = {"__builtins__": safe, "__name__": "connector"}
    try:
        exec(code_obj, g)  # noqa: S102  (checked above; runs with the safe builtins and the audit hook)
        rows = g["search"](str(req["query"]), fetch)
        rows = list(rows) if not isinstance(rows, list) else rows
        send({"op": "done", "rows": json.loads(json.dumps(rows[:500], default=str)), "printed": "".join(printed)[:4000]})
    except BaseException as e:  # noqa: BLE001  (everything the code raises is reported to the parent)
        tb, line = e.__traceback__, "?"
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == "<connector>":
                line = tb.tb_lineno
            tb = tb.tb_next
        send({"op": "error", "error": f"line {line}: {type(e).__name__}: {str(e)[:300]}", "printed": "".join(printed)[:4000]})


if __name__ == "__main__":
    main()

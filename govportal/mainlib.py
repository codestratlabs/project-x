"""The main pipeline's own helpers, imported (never copied) for govportal.

Several pipeline steps are scripts: importing them runs the step (they read sys.argv and the company's files at the top).
This loader reads such a file and runs only its imports, its function definitions and its constant rules (regular
expressions, word lists ...); the script part (reading files, sys.argv, writing output) is left out. Each function is the
pipeline's own code, so a fix there is a fix here.

Isolation: only reading, in govportal's own process. The pipeline never imports govportal; nothing here writes to the
pipeline's files; a missing or broken pipeline file gives an empty module (`.error` says why) instead of stopping
govportal; the script part of a step never runs here. A function that needs the step's run state (the company's rows, its
config) raises NameError when called: it is listed in `needs_state`.

    from govportal import mainlib
    vf = mainlib.load("evidence/finder_verdicts")      # any file under pipeline/, without .py
    vf.row_reason(...)
    mainlib.available()                                 # every module and its usable functions
"""
from __future__ import annotations

import ast
import builtins
import sys
import types
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1] / "pipeline"
MODULES = ["evidence/finder_verdicts", "evidence/validate_all", "evidence/evidence_build", "evidence/evidence_holdings",
           "evidence/evidence_facts", "evidence/evidence_tables", "evidence/second_reader", "evidence/locate",
           "evidence/written_proof", "evidence/prose_reader", "pages", "findings_excel"]
SCRIPT_STATE = ("sys.argv", "open(", ".read_text(", ".glob(", "DictReader(", "json.load(", "load_workbook(", "px.OUT",
                "px.INPUTS", "px.DUMPS", "px.config_path", "argparse", "subprocess", "duckdb", "requests.")
_cache: dict = {}


def _keep(node: ast.stmt, src: str) -> bool:
    if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)):
        return True
    if isinstance(node, ast.Expr):                                 # sys.path.insert(...) so that `import paths` works
        return "sys.path.insert" in src
    if isinstance(node, (ast.Assign, ast.AnnAssign)):              # constants and compiled rules, not run state
        return not any(s in src for s in SCRIPT_STATE)
    return False                                                    # loops, with, if (incl. the main guard): the script


def load(name: str) -> types.ModuleType:
    """pipeline/<name>.py as a module of its definitions only (cached)."""
    if name in _cache:
        return _cache[name]
    path = PIPELINE / f"{name}.py"
    mod = types.ModuleType(f"px_main.{name.replace('/', '.')}")
    mod.__file__, mod.error = str(path), ""
    mod.skipped, mod.needs_state = [], []
    try:                                       # isolation: a missing or broken pipeline file gives an empty module
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, str(path))
    except Exception as e:                     # noqa: BLE001
        mod.error = f"{type(e).__name__}: {str(e)[:200]}"
        _cache[name] = mod
        return mod
    for d in (str(path.parent), str(PIPELINE)):
        if d not in sys.path:
            sys.path.append(d)                 # appended: never shadows govportal's or installed packages
    for node in tree.body:
        src = ast.get_source_segment(text, node) or ""
        if not _keep(node, src):
            continue
        try:
            exec(compile(ast.Module([node], []), str(path), "exec"), mod.__dict__)
        except Exception as e:                                      # a constant built from run state: left out
            mod.skipped.append(f"line {node.lineno}: {type(e).__name__}")
    known = set(mod.__dict__) | set(dir(builtins))
    for node in tree.body:                                          # functions that read the step's run state
        if isinstance(node, ast.FunctionDef):
            local = {a.arg for a in node.args.args + node.args.kwonlyargs + node.args.posonlyargs}
            local |= {x.id for x in ast.walk(node) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
            free = {x.id for x in ast.walk(node) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)} - local - known
            if free:
                mod.needs_state.append(f"{node.name} ({', '.join(sorted(free))})")
    _cache[name] = mod
    return mod


def available() -> dict:
    """module -> (usable functions, functions that need the step's run state)."""
    out = {}
    for m in MODULES:
        mod = load(m)
        state = {s.split(" ")[0] for s in mod.needs_state}
        fns = sorted(k for k, v in vars(mod).items() if isinstance(v, types.FunctionType) and v.__module__ == mod.__name__)
        out[m] = ([f for f in fns if f not in state], sorted(state))
    return out


if __name__ == "__main__":
    for m, (ok, state) in available().items():
        print(f"{m}: {len(ok)} usable, {len(state)} need run state")
        print("   usable:", ", ".join(ok))
        if state:
            print("   need run state:", ", ".join(state))

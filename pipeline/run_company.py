#!/usr/bin/env python3
"""One command for a company, after its filings are downloaded and string-matched (see README): structured records,
the rule-based evidence, the indirect mentions (language model, only with --indirect) and the findings workbook.
The same script runs for every company; everything company-specific is in pipeline/config/<company>.json.

    python pipeline/run_company.py databricks --cik 0001587468 --name "Databricks, Inc." --dest <folder for the workbook>
    python pipeline/run_company.py kalshi --config <kalshi.json> --dest <folder>   (one JSON for every step and for
        govportal; --cik and --name default to the JSON's company.cik and company.legal_name, else name)
        [--indirect] [--skip-records] [--skip-scan] [--skip-prepare] [--skip-formd-db]

Steps
  1. records         sources/records.py: N-PORT price marks, DOL Form 5500 rows
                     sources/formd_db.py --records: Form D from the team database (schema pipeline_sit), not a local extract
  2. evidence        evidence/evidence_tables -> evidence_build -> evidence_holdings -> validate_all
                     -> evidence_holdings --use-validation -> evidence_facts -> locate -> written_proof   (no model)
                     (prose_reader runs right after the scan: each mention not in a table is read again by the filing's
                     structure and given a kind)
  3. prepare         prepare_filings.py for each dump folder: each filing with its company-finder mentions
  4. indirect        indirect/run_all.py (GPT-4.1 + a second model; costs money, so only with --indirect)
                     -> indirect/locate_mentions.py (page and highlight link of each mention)
  5. workbook        findings_excel.py -> <dest>/<Name>_findings.xlsx
  6. Form D (db)     sources/formd_db.py --cached: the same database rows added to the workbook as three sheets
                     (in_FORMD_filings, in_FORMD_offerings, in_FORMD_people). --skip-formd-db skips steps 1b and 6 and
                     keeps the local Form D DuckDB (--formd-db); a database failure is a warning. N-PORT is unchanged.
  7. Sources sheet  sources_sheet.py: one list of every source, main (S1-S6) and government (#1-53), with what each
                     found for the company and the sheet or folder its records are in (after the Gov portals merge)
Optional (--gov-sources)
  govsources         python -m govsources run <company>: DOL Form 5500, SBIR awards, SEC IAPD by identifier, configured in
                     govsources/sources.json; writes only <PX_WORK>/out/<company>/govsources/ (not yet in the workbook)
In parallel with steps 1-6 (not a step after them)
  Gov portals        govportal/ (its own package, never imported here) starts in the background before step 1, with
                     the same JSON, and runs alongside steps 1-6: it searches the government websites of the company's
                     countries (the JSON's "countries", else the company card) and saves its own files. The only
                     meeting point is the merge after step 6: the pipeline waits for it (at most --gov-timeout seconds)
                     and adds its "Gov portals" sheets to the workbook. Runs only when its switch is on
                     (govportal/settings.json "enabled", or PX_GOV_PORTALS=1); --gov-portals turns it on for this run,
                     --skip-gov-portals off. --card: the company card workbook. A failure or a timeout is a warning (the
                     workbook has no Gov portals sheets); its log is <PX_WORK>/out/<company>/govportal_run.log.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import paths as px  # noqa: E402


def run(script: str, *args: str) -> None:
    print(f"== {script} {' '.join(args)}", flush=True)
    if subprocess.run([sys.executable, str(HERE / script), *args]).returncode:
        sys.exit(f"step failed: {script}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("company", help="the config name: pipeline/config/<company>.json and the dump folder prefix")
    ap.add_argument("--config", default="", help="one company JSON for every step and for govportal "
                                                 "(default: pipeline/config/<company>.json)")
    ap.add_argument("--cik", default="", help="the company's own CIK (Form D); default: the JSON's company.cik")
    ap.add_argument("--name", default="", help='the company name as it should appear in the workbook, e.g. "Databricks, Inc."; '
                                               'default: the JSON\'s company.legal_name, else name')
    ap.add_argument("--dest", required=True, help="folder for the findings workbook")
    ap.add_argument("--formd-db", default=str(px.FORMD_DB))
    ap.add_argument("--indirect", action="store_true", help="run the indirect step (language model, costs money)")
    ap.add_argument("--skip-records", action="store_true", help="reuse the structured records already built")
    ap.add_argument("--skip-scan", action="store_true", help="reuse parsed_rows.csv instead of reading every filing again")
    ap.add_argument("--skip-prepare", action="store_true", help="reuse the prepared filings")
    ap.add_argument("--skip-formd-db", action="store_true", help="do not add the team-database Form D sheets to the workbook")
    ap.add_argument("--gov-portals", action="store_true", help="run the government-portal step even if its switch is off")
    ap.add_argument("--skip-gov-portals", action="store_true", help="never run the government-portal step")
    ap.add_argument("--card", default="", help="company card workbook for the government-portal step (country of the company)")
    ap.add_argument("--gov-timeout", type=int, default=1800, help="seconds to wait for govportal after step 6")
    ap.add_argument("--gov-sources", action="store_true", help="also run govsources (DOL, SBIR, SEC IAPD by identifier; "
                    "its own package and outputs, see govsources/README.md); a failure is a warning")
    ap.add_argument("--workers", default="2")
    a = ap.parse_args()
    co = a.company
    if a.config:                                        # every step (and govportal) reads this one file: paths.config_path
        os.environ["PX_CONFIG_FILE"], os.environ["PX_CONFIG_FOR"] = str(Path(a.config).resolve()), co
    else:                                               # a value left in the shell never picks this run's config
        os.environ.pop("PX_CONFIG_FILE", None)
        os.environ.pop("PX_CONFIG_FOR", None)
    if not px.config_path(co).exists():
        sys.exit(f"no config: {px.config_path(co)}")
    print(f"{co}: config {px.config_path(co)}", flush=True)
    cfg = json.loads(px.config_path(co).read_text(encoding="utf-8"))
    comp = cfg.get("company") or {}
    if not comp.get("cik"):                             # findings_excel and govportal read it from the JSON
        sys.exit(f"the config has no company.cik: {px.config_path(co)}")
    a.cik = a.cik or str(comp["cik"])
    a.name = a.name or comp.get("legal_name") or cfg.get("legal_name") or cfg.get("name") or ""
    if not a.name:
        sys.exit("--name is needed (or company.legal_name / name in the JSON)")
    folders = [f for f in (co, f"{co}_ncsr", f"{co}_delta") if (px.DUMPS / f"{f}_manifest.csv").exists()]
    if not folders:
        sys.exit(f"no downloaded filings: {px.DUMPS / (co + '_manifest.csv')}")
    print(f"{co}: dump folders {', '.join(folders)}; work folder {px.WORK}", flush=True)
    gov = start_govportal(a, co)                        # Gov portals runs beside steps 1-6, not after them
    if a.gov_sources:                                   # govsources: separate package, own outputs in <PX_WORK>/out/<co>/govsources/
        print(f"== govsources run {co}", flush=True)
        if subprocess.run([sys.executable, "-m", "govsources", "run", co], cwd=str(px.REPO)).returncode:
            print("WARNING: govsources finished with an error; see its manifest.csv", flush=True)

    if not a.skip_records:
        run("sources/records.py", co, "--cik", a.cik, "--formd-db", a.formd_db)
    formd_ok = False
    if not a.skip_formd_db:                             # Form D from the team database (pipeline_sit): replaces the local extract
        for f in ("formd_offerings.csv", "formd_filings.csv"):
            (px.OUT / co / f).unlink(missing_ok=True)
        print(f"== sources/formd_db.py {co} --records", flush=True)
        formd_ok = not subprocess.run([sys.executable, str(HERE / "sources/formd_db.py"), co, "--cik", a.cik, "--records"]).returncode
        if not formd_ok:
            print("WARNING: Form D database unreachable; the workbook will have no Form D sheets", flush=True)
    if not a.skip_scan:
        run("evidence/evidence_tables.py", co, "--folders", *folders, "--workers", a.workers)
    for step in (["evidence/prose_reader.py", co], ["evidence/evidence_build.py", co], ["evidence/evidence_holdings.py", co], ["evidence/validate_all.py", co],
                 ["evidence/evidence_holdings.py", co, "--use-validation"], ["evidence/evidence_facts.py", co, a.name], ["evidence/locate.py", co],
                 ["evidence/written_proof.py", co]):
        run(*step)
    if not a.skip_prepare:
        for i, f in enumerate(folders):
            run("prepare_filings.py", f, *([] if i == 0 else ["--link"]))
    if a.indirect:
        ind = px.OUT / co / "indirect"
        run("indirect/run_all.py", co, str(ind), "--parallel", a.workers)
        run("indirect/locate_mentions.py", co, str(ind))
    run("findings_excel.py", co, a.name, a.dest)
    wb = Path(a.dest).resolve() / f"{a.name.split(',')[0].replace(' ', '_')}_findings.xlsx"
    if formd_ok:                                        # the same database rows -> 3 client sheets in the workbook
        run("sources/formd_db.py", co, "--cik", a.cik, "--cached", "--workbook", str(wb))
    finish_govportal(gov, co, wb, a.gov_timeout)
    print(f"== sources_sheet.py {co} {wb}", flush=True)  # every source of both pipelines: status, records, where
    if subprocess.run([sys.executable, str(HERE / "sources_sheet.py"), co, str(wb)]).returncode:
        print("WARNING: could not add the Sources sheet to the workbook", flush=True)
    return 0


def gov_env(run_id: str) -> dict:
    """govportal runs in this run's folder like every other step (relative --dest, --card and PX_* paths mean the
    same), found through PYTHONPATH; PX_GOV_RUN_ID marks its results as this run's."""
    pp = os.environ.get("PYTHONPATH", "")
    return {**os.environ, "PYTHONPATH": str(px.REPO) + (os.pathsep + pp if pp else ""), "PX_GOV_RUN_ID": run_id}


def start_govportal(a, co: str):
    """Gov portals in the background, beside steps 1-6: it searches and saves its own files. It decides from its own
    switch (off: it does nothing). Returns (process, run id, log path, log file) or None."""
    if a.skip_gov_portals:
        return None
    cmd = [sys.executable, "-u", "-m", "govportal", "run", co, "--from-pipeline"]
    cmd += ["--force"] if a.gov_portals else []
    cmd += ["--card", str(Path(a.card).resolve())] if a.card else []
    log = px.OUT / co / "govportal_run.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    print(f"== govportal {' '.join(cmd[4:])} (in the background; log {log})", flush=True)
    run_id = f"{os.getpid()}-{time.time():.0f}"
    fh = open(log, "w")
    # its own session: once handed off (see finish_govportal) it keeps running after the pipeline's terminal closes
    proc = subprocess.Popen(cmd, env=gov_env(run_id), stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    proc.handed_off = False

    def stop():                                         # the pipeline stopped early: do not leave govportal running
        if proc.poll() is None and not proc.handed_off:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    atexit.register(stop)
    for sig in (signal.SIGTERM, signal.SIGHUP):         # atexit does not run on a signal: turn it into an exit
        signal.signal(sig, lambda signum, frame: sys.exit(128 + signum))
    return proc, run_id, log, fh


def finish_govportal(gov, co: str, wb: Path, timeout: int) -> None:
    """Wait for the background govportal, then add its sheets to the workbook (the only time both touch the workbook).
    Past `timeout` nothing is thrown away: govportal is handed the workbook and keeps running; it adds its sheets
    itself when it is done (adding them again is harmless: earlier Gov portals sheets are replaced)."""
    if gov is None:
        return
    proc, run_id, log, fh = gov
    if proc.poll() is None:
        print(f"== waiting for govportal (at most {timeout} s)", flush=True)
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        handoff = px.OUT / co / "govportal" / "handoff.json"
        handoff.parent.mkdir(parents=True, exist_ok=True)
        handoff.write_text(json.dumps({"run_id": run_id, "workbook": str(wb)}), encoding="utf-8")
        proc.handed_off = True
        try:                                            # it may have finished just before the hand-off was written
            rc = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            fh.close()
            print(f"govportal still running after {timeout} s: it continues in the background and adds its Gov portals "
                  f"sheets to {wb} itself when done (log {log})", flush=True)
            return
    fh.close()
    tail = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()][-3:]
    summary = px.OUT / co / "govportal" / "summary.json"
    if rc:
        print(f"WARNING: government-portal step failed (exit {rc}); the workbook has no Gov portals sheets. "
              f"Log {log}: {' | '.join(tail)}", flush=True)
        return
    try:                                                # this run's results only (not an older or another run's)
        mine = json.loads(summary.read_text(encoding="utf-8")).get("run_id") == run_id
    except (OSError, ValueError):
        mine = False
    if not mine:                                        # switched off, or no location: nothing new to add
        print(f"govportal: no new results ({' | '.join(tail)})", flush=True)
        return
    print(f"== govportal add {co} --workbook {wb}", flush=True)
    if subprocess.run([sys.executable, "-m", "govportal", "add", co, "--workbook", str(wb)], env=gov_env(run_id)).returncode:
        print("WARNING: could not add the Gov portals sheets to the workbook", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

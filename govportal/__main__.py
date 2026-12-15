"""python -m govportal <command>

  status                          is the connector on for the pipeline, which connector types are on
  list [--connector X] [--status] websites of the master list and the connector each one gets (and why)
  run <company> [--config <company.json>] [--card <Company Cards.xlsx> | --country US,CA | --all-countries]
                [--only host,host] [--term T] [--no-cache] [--workbook <findings.xlsx>] [--from-pipeline] [--force]
                                  search the websites of the company's countries (--country, else the config's
                                  "countries", else its company card: incorporation and principal place of business)
                                  plus international bodies; files in <PX_WORK>/out/<company>/govportal/
                                  --from-pipeline: called by run_company.py; does nothing when the switch is off
  workbook <company> --out <file.xlsx> [--name "<Company name>"]
                                  the last run's government records alone, in the findings workbook's layout
  add <company> --workbook <findings.xlsx> [--config <company.json>]
                                  add the last run's Gov portals sheets to a findings workbook (no search)
  import-master <master.xlsx>     rebuild sites.json from the master list (sheet 'All websites')
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from .core import load_settings, switch_state


def cmd_status(a) -> int:
    print(switch_state())
    return 0


def cmd_list(a) -> int:
    from .runner import plan_sites
    planned = plan_sites(load_settings())
    if a.connector:
        planned = [p for p in planned if p[1] == a.connector]
    if a.summary:
        c = Counter(p[1] for p in planned)
        for k, v in c.most_common():
            print(f"{v:5} {k}")
        why = Counter(p[3] for p in planned if p[1] in ("manual", "skip", "off"))
        print("\nnot searched automatically:")
        for k, v in why.most_common():
            print(f"{v:5} {k}")
        return 0
    for s, conn, sid, why in planned:
        print(f"{s['host']:45} {conn:9} {sid:28} {why}")
    return 0


def location_of(a) -> dict | None:
    """The company's countries: --country, else its company card (by CIK: --card, PX_COMPANY_CARD or the default
    card), else the config's "countries" (and "states") when no card holds the CIK."""
    import json
    from .core import px
    from .location import company_location
    if a.all_countries:
        return None
    if a.country:
        cs = [c.strip().upper() for c in a.country.split(",") if c.strip()]
        return {"countries": cs, "states": [], "source": "--country", "detail": []}
    cfg = json.loads(px.config_path(a.company).read_text(encoding="utf-8")) if px.config_path(a.company).exists() else {}
    conf = None
    if cfg.get("countries"):
        cs = cfg["countries"]
        cs = re.split(r"[,;\s]+", cs) if isinstance(cs, str) else cs          # "US,CA" or ["US", "CA"]
        conf = {"countries": [str(c).strip().upper() for c in cs if str(c).strip()], "states": cfg.get("states", []),
                "source": "company config", "detail": []}
    cik = str((cfg.get("company") or {}).get("cik") or "")
    loc = company_location(cik, a.card) if cik else {"countries": []}
    if loc["countries"]:
        if conf and sorted(conf["countries"]) != sorted(loc["countries"]):
            print(f"note: the config's countries ({', '.join(conf['countries'])}) differ from the card's: the card is used")
        return loc
    if a.card:
        print(f"WARNING: CIK {cik or '(none in the config)'} is not in the company card {a.card}"
              + ("; the config's countries are used" if conf else ""))
    return conf or {"countries": [], "source": ""}


def cmd_run(a) -> int:
    s = load_settings()
    if a.from_pipeline and not s["enabled"] and not a.force:
        print("govportal: switched off (settings.json 'enabled': false or PX_GOV_PORTALS=0); nothing done")
        return 0
    from . import report, runner
    loc = location_of(a)
    if loc is not None and not loc["countries"]:
        msg = (f"govportal: no location for {a.company}: its CIK is in no company card ({a.card or 'input/formd/company_cards_*.xlsx'}). "
               "Pass --card <Company Cards.xlsx>, --country US (comma-separated codes) or --all-countries.")
        print(("WARNING: " if a.from_pipeline else "") + msg)
        return 0 if a.from_pipeline else 2
    if loc is not None:
        print(f"location ({loc['source']}): {', '.join(loc['countries'])}"
              + (f"; {'; '.join(loc.get('detail', []))}" if loc.get("detail") else ""))
    only = {h.strip() for h in a.only.split(",")} if a.only else None
    print(switch_state(s))
    res = runner.run(a.company, only=only, use_cache=not a.no_cache, terms=a.term or None, location=loc)
    d = report.write(res)
    by = Counter(o.status for *_, o in res["results"].values())
    print(f"{res['company'].name}: {len(res['results'])} websites in {res['seconds']} s, {len(res['requests'])} requests; "
          + ", ".join(f"{k} {v}" for k, v in by.most_common()))
    if warn := report.incomplete_warning(report.rows(res)[0]):
        print(warn)
    print(f"-> {d}")
    handed_off(a.company, report)
    if a.workbook:
        wb = Path(a.workbook)
        if wb.exists():
            n = report.add_to_workbook(wb, a.company)
            print(f"added Gov portals sheets ({n} records) to {wb}")
            sources_sheet(a.company, wb)
        else:
            print(f"WARNING: workbook not found: {wb}")
    return 0


def sources_sheet(co: str, wb: Path) -> None:
    """The workbook's Sources sheet again, now with this run's results: the pipeline's own script, in its own process
    (run_company.py runs it after `govportal add`; this is for the times govportal adds its sheets itself)."""
    import subprocess
    script = Path(__file__).resolve().parents[1] / "pipeline" / "sources_sheet.py"
    if script.exists() and subprocess.run([sys.executable, str(script), co, str(wb)]).returncode:
        print("WARNING: could not update the Sources sheet of the workbook")


def handed_off(co: str, report) -> None:
    """The pipeline stopped waiting (run_company --gov-timeout) and handed this run its workbook: add the sheets now."""
    import json
    import os
    f = report.out_dir(co) / "handoff.json"
    try:
        h = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if h.get("run_id") != os.environ.get("PX_GOV_RUN_ID"):
        return
    wb = Path(h.get("workbook", ""))
    if wb.exists():
        n = report.add_to_workbook(wb, co)
        print(f"added Gov portals sheets ({n} records) to {wb} (handed off by the pipeline)")
        sources_sheet(co, wb)
    else:
        print(f"WARNING: handed-off workbook not found: {wb}")
    f.unlink(missing_ok=True)


def cmd_add(a) -> int:
    """Only the merge: the last run's files -> Gov portals sheets of the findings workbook."""
    from . import report
    wb, d = Path(a.workbook), report.out_dir(a.company)
    if not (d / "websites.csv").exists():
        print(f"WARNING: no Gov portals results in {d}; the workbook is left as it is")
        return 1
    if not wb.exists():
        print(f"WARNING: workbook not found: {wb}")
        return 1
    n = report.add_to_workbook(wb, a.company)
    print(f"added Gov portals sheets ({n} records) to {wb}")
    import csv
    if warn := report.incomplete_warning(list(csv.DictReader(open(d / "websites.csv", encoding="utf-8")))):
        print(warn)
    return 0


def cmd_workbook(a) -> int:
    """A workbook of the last run's government records alone, in the findings workbook's layout."""
    from . import report
    if not (report.out_dir(a.company) / "records.csv").exists():
        print(f"WARNING: no Gov portals results in {report.out_dir(a.company)}")
        return 1
    name = a.name or report.json.loads((report.out_dir(a.company) / "summary.json").read_text()).get("company") or a.company
    print(report.gov_workbook(a.company, name, Path(a.out).expanduser()))
    return 0


def cmd_import(a) -> int:
    from .import_master import main as imp
    return imp(a.master)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m govportal", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("list")
    p.add_argument("--connector")
    p.add_argument("--summary", action="store_true", help="counts by connector type and the reasons for the rest")
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("run")
    p.add_argument("company", help="config name: pipeline/config/<company>.json")
    p.add_argument("--config", help="the company JSON to use instead of pipeline/config/<company>.json")
    p.add_argument("--only", help="comma-separated hosts")
    p.add_argument("--term", action="append", help="search term (repeat); default: the config's name and aliases")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--workbook", help="findings workbook to add the Gov portals sheets to")
    p.add_argument("--card", help="company card workbook (Company Cards .xlsx); default: PX_COMPANY_CARD or "
                                  "<PX_DATA>/input/formd/company_cards_*.xlsx")
    p.add_argument("--country", help="country codes instead of the card, e.g. US or US,CA")
    p.add_argument("--all-countries", action="store_true", help="every website, whatever its country")
    p.add_argument("--from-pipeline", action="store_true", help="run only when the switch is on")
    p.add_argument("--force", action="store_true", help="with --from-pipeline: run even when the switch is off")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("add")
    p.add_argument("company", help="config name (the results folder <PX_WORK>/out/<company>/govportal/)")
    p.add_argument("--workbook", required=True, help="findings workbook to add the Gov portals sheets to")
    p.add_argument("--config", help="the company JSON (as for run)")
    p.set_defaults(fn=cmd_add)
    p = sub.add_parser("workbook")
    p.add_argument("company", help="config name (the results folder <PX_WORK>/out/<company>/govportal/)")
    p.add_argument("--out", required=True, help="the workbook to write (.xlsx)")
    p.add_argument("--name", help="company name for the title; default: the run's")
    p.set_defaults(fn=cmd_workbook)
    p = sub.add_parser("import-master")
    p.add_argument("master", help="Gov_Websites_Master.xlsx")
    p.set_defaults(fn=cmd_import)
    a = ap.parse_args(argv)
    if getattr(a, "config", None):                      # one JSON for every step (pipeline/paths.py reads it)
        import os
        os.environ["PX_CONFIG_FILE"] = str(Path(a.config).resolve())
        os.environ["PX_CONFIG_FOR"] = a.company
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())

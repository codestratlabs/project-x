"""One company against every website of the master list (sites.json).

assign(): the connector of each website, in this order
  disabled_hosts in settings -> skip;  not a government site, inactive, no company search -> skip
  a spec in specs/rest.json, specs/html.json or specs/ods.json names the host -> rest / html / ods
  *.legistar.com with an API -> legistar;  Socrata endpoint -> socrata;  CKAN endpoint -> ckan
  otherwise manual, with the reason (CAPTCHA or login, paid, bulk files only, refused scripts, no search URL yet ...)
run(): identity first (rest specs with "stage": "identity": SEC submissions -> EIN, USAspending -> UEI, GLEIF -> LEI),
then every other website in a thread pool (one request at a time per host, see core.Http). Websites that share an API
(api.usaspending.gov and usaspending.gov) are searched once and share the outcome.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from .connectors import Outcome, bulk, ckan, form, html, legistar, ods, rest, socrata
from .core import HERE, Company, Http, apply_card, load_company, load_settings, px, set_aside_record

SITES_FILE = HERE / "sites.json"
OVERRIDES = json.loads((HERE / "specs" / "overrides.json").read_text(encoding="utf-8"))   # host -> connector, reason


@dataclass
class Ctx:
    http: Http
    company: Company
    settings: dict


def load_sites() -> list:
    return json.loads(SITES_FILE.read_text(encoding="utf-8"))


def spec_hosts() -> dict:
    """host -> (connector, spec id) from the hand-written specs"""
    out = {}
    for sid, s in rest.SPECS.items():
        for h in s["hosts"]:
            out[h] = ("rest", sid)
    for sid, s in html.SPECS.items():
        for h in s["hosts"]:
            out.setdefault(h, ("html", sid))
    for h in ods.SPECS:
        out.setdefault(h, ("ods", h))
    for kind, mod in (("form", form), ("bulk", bulk)):
        for sid, s in mod.SPECS.items():
            for h in s["hosts"]:
                out.setdefault(h, (kind, sid))
    return out


MANUAL = [("Not automatable", "CAPTCHA, bot check or login: check by hand"),
          ("Paid", "paid search or records: check by hand"),
          ("Bulk download", "bulk files only: bulk connector not built yet"),
          ("Blocked", "refused scripts (403) and no search URL template: browser or by hand"),
          ("Scrape", "search page: no URL template yet"),
          ("Check first", "not settled: check by hand")]


def assign(site: dict, settings: dict, specs: dict | None = None) -> tuple[str, str, str]:
    """(connector, spec id, reason)"""
    h, plan = site["host"], site.get("access_plan") or ""
    specs = specs if specs is not None else spec_hosts()
    if h in settings.get("disabled_hosts", []):
        return "skip", "", "disabled in settings.json"
    if h in OVERRIDES:                                   # a hand decision (override or spec) beats the master's plan:
        return OVERRIDES[h]["connector"], "", OVERRIDES[h]["reason"]   # a recheck can find records on a "skip" site
    if h in specs:
        conn, sid = specs[h]
        if conn == "html" and html.SPECS[sid].get("blocked_before") and not settings.get("attempt_blocked", True):
            return "manual", "", "refused scripts before (attempt_blocked is off)"
        return conn, sid, "spec"
    if site.get("government") == "No":
        return "skip", "", "not a government site"
    if plan.startswith("Skip: inactive"):
        return "skip", "", "inactive, moved or offline"
    if plan.startswith("Skip: no company search"):
        return "skip", "", "no company search on this site (reference pages or gateway)"
    ep = f"{site.get('api_endpoint') or ''} {site.get('note') or ''}".lower()
    if site.get("api") == "Yes":
        if h.endswith(".legistar.com"):
            return "legistar", h, "Legistar Web API"
        if "/resource/" in ep or "socrata" in ep:              # the API may live on another domain (nyc.gov ->
            m = re.search(r"https?://([^/\s)]+)/resource/", site.get("api_endpoint") or "")   # data.cityofnewyork.us)
            dom = m.group(1).lower() if m else h
            return "socrata", dom, "Socrata portal" + (f" (API on {dom})" if dom != h else "")
        if "/api/3/action" in ep or "/api/action" in ep or "ckan" in ep:
            return "ckan", h, "CKAN portal"
    if site.get("api") == "Yes" and plan.startswith("API"):
        return "manual", "", "API without a company-search spec yet"
    for word, why in MANUAL:
        if plan.startswith(word):
            return "manual", "", why
    return "manual", "", f"no automatic route ({plan or 'no access plan'})"


def plan_sites(settings: dict, only: set | None = None, countries: set | None = None) -> list:
    """(site, connector, spec, reason) for every website; countries: the allowed country codes (None = all).
    settings "enabled_hosts": when it lists websites, only those are searched (empty = all). `only` (--only) names
    websites by hand, so it is not narrowed by that list."""
    specs = spec_hosts()
    chosen = set() if only else set(settings.get("enabled_hosts") or [])
    out = []
    for s in load_sites():
        if only and s["host"] not in only:
            continue
        if countries is not None and s.get("country") not in countries:
            out.append((s, "other country", "", f"{s.get('country') or 'no country'}: not a country of the company"))
            continue
        if chosen and s["host"] not in chosen:
            out.append((s, "skip", "", "not in settings.json enabled_hosts"))
            continue
        conn, sid, why = assign(s, settings, specs)
        if conn in settings["connectors"] and not settings["connectors"][conn]:
            out.append((s, "off", sid, f"connector type '{conn}' is switched off"))
        else:
            out.append((s, conn, sid, why))
    return out


DEFAULT_S = 30.0          # a search never timed yet: placed among the middling ones
TIMINGS = "timings.json"  # in the cache folder: seconds each search took last time (shared by every company)


def load_timings() -> dict:
    """Seconds per search ("rest:sba_datastore", "socrata:data.ny.gov" ...) from earlier runs. Without them, the
    rest/html/form/bulk times are read from the request logs of earlier runs (work/out/*/govportal/requests.csv)."""
    import csv
    from .core import CACHE, read_cache_json
    t = read_cache_json(CACHE / TIMINGS, 365 * 86400) or {}
    if t:
        return t
    for f in px.OUT.glob("*/govportal/requests.csv"):
        try:
            for r in csv.DictReader(open(f, encoding="utf-8")):
                parts = (r.get("label") or "").split(" ")
                if len(parts) >= 2 and parts[0] in ("rest", "html", "form", "bulk"):
                    k = f"{parts[0]}:{parts[1]}"
                    t[k] = t.get(k, 0.0) + int(r.get("ms") or 0) / 1000
        except (OSError, ValueError):
            continue
    return t


def save_timings(t: dict) -> None:
    from .core import CACHE, write_cache_json
    try:
        write_cache_json(CACHE / TIMINGS, t)
    except OSError:
        pass


def timed(conn: str, sid: str, site: dict, ctx) -> tuple:
    t0 = time.time()
    return run_task(conn, sid, site, ctx), time.time() - t0


def run_task(conn: str, sid: str, site: dict, ctx: Ctx) -> Outcome:
    return screen(search(conn, sid, site, ctx), ctx.company)


def screen(o: Outcome, co) -> Outcome:
    """The main pipeline's look-alike rules on every record (core.set_aside): a record that is another organisation is
    kept, marked "look-alike" with the reason, and does not count as data. Identifier matches are exact: never set aside."""
    n = 0
    for r in o.records:
        if r["match"] == "id match":
            continue
        why = set_aside_record(r, co)
        if why:
            r["match0"] = r["match"]
            r["match"], r["set_aside"] = "look-alike", why
            n += 1
    if n:
        o.note = (o.note + "; " if o.note else "") + f"{n} look-alike record(s) set aside"
        if n == len(o.records):
            o.status = o.empty()
    return o


def search(conn: str, sid: str, site: dict, ctx: Ctx) -> Outcome:
    try:
        if conn == "rest":
            return rest.run_spec(sid, ctx)
        if conn == "html":
            return html.run_spec(sid, ctx)
        if conn == "form":
            return form.run_spec(sid, ctx)
        if conn == "bulk":
            return bulk.run_spec(sid, ctx)
        if conn == "socrata":
            return socrata.run({**site, "host": sid or site["host"]}, ctx)
        return {"legistar": legistar.run, "ckan": ckan.run, "ods": ods.run}[conn](site, ctx)
    except Exception as e:                                           # one website never stops the run
        return Outcome("error", note=f"{type(e).__name__}: {str(e)[:200]}")


def run(co: str, only: set | None = None, use_cache: bool = True, terms: list | None = None, progress=print,
        location: dict | None = None) -> dict:
    """location: {'countries': [...], ...} from location.company_location(); None = every country."""
    from .location import allowed_countries
    settings = load_settings()
    company = load_company(co, terms, settings["search_terms_max"])
    http = Http(settings, use_cache)
    ctx = Ctx(http, company, settings)
    t0 = time.time()
    allowed = allowed_countries(location["countries"], settings) if location else None
    company.countries = [str(c).upper() for c in (location or {}).get("countries") or []]
    if (line := apply_card(company, location or {}, add_terms=not terms)):
        progress(line)
    if allowed is not None:
        progress(f"countries searched: {', '.join(sorted(allowed))} ({location.get('source') or 'given'})")
    planned = plan_sites(settings, only, allowed)
    results = {}                                                     # host -> (connector, spec, reason, Outcome)
    # identity first, so that UEI / EIN / LEI searches can run (only the specs of an allowed country; also with --only
    # or enabled_hosts: FPDS by UEI needs the USAspending lookup even when USAspending itself is not searched)
    in_scope = {sp for _, conn, sp, _ in plan_sites({**settings, "enabled_hosts": []}, None, allowed) if conn == "rest"}
    ident = [sid for sid, s in rest.SPECS.items() if s.get("stage") == "identity" and sid in in_scope]
    if settings["connectors"].get("rest", True):
        for sid in ident:
            progress(f"identity: {sid}")
            o = run_task("rest", sid, {}, ctx)
            for s, conn, sp, why in planned:
                if conn == "rest" and sp == sid:
                    results[s["host"]] = (conn, sp, why, o)
    progress(f"identifiers: " + ", ".join(f"{k}={'/'.join(v[:3])}" for k, v in company.ids.items() if v))
    groups = {}
    for s, conn, sid, why in planned:
        if s["host"] in results:
            continue
        if conn in ("skip", "manual", "off", "other country"):
            results[s["host"]] = (conn, sid, why, Outcome(conn if conn in ("skip", "manual") else
                                                           ("other country" if conn == "other country" else "skip"), note=why))
            continue
        k = (conn, sid if conn in ("rest", "html", "socrata", "form", "bulk") else s["host"])   # shared API: searched once
        groups.setdefault(k, {"site": s, "hosts": [], "why": why})["hosts"].append(s["host"])
    progress(f"{len(groups)} searches over {sum(len(g['hosts']) for g in groups.values())} websites "
             f"({settings['http']['workers']} at a time)")
    done = 0
    took = load_timings()                                     # slowest searches first: they overlap the rest instead
    order = sorted(groups.items(), key=lambda kv: -took.get(f"{kv[0][0]}:{kv[0][1]}", DEFAULT_S))   # of trailing it
    with ThreadPoolExecutor(max_workers=settings["http"]["workers"]) as ex:
        futs = {ex.submit(timed, conn, key, g["site"], ctx): (conn, key, g) for (conn, key), g in order}
        for f in as_completed(futs):
            conn, key, g = futs[f]
            o, secs = f.result()
            took[f"{conn}:{key}"] = round(secs, 1)
            for h in g["hosts"]:
                results[h] = (conn, key if conn in ("rest", "html", "socrata", "form", "bulk") else "", g["why"], o)
            done += 1
            if o.status == "data" or done % 25 == 0:
                progress(f"  [{done}/{len(groups)}] {conn} {key}: {o.status}"
                         + (f" ({len(o.records)} records)" if o.records else ""))
    save_timings(took)
    from . import llm_check                                   # the main pipeline's look-alike model check
    llm = llm_check.check(results, company, settings, progress)   # (settings.json "llm_check")
    from . import llm_review                                  # unsure records: a second model review with the
    llm["review"] = llm_review.review(results, company, settings, progress)   # company card (settings "llm_review")
    return {"company": company, "settings": settings, "results": results, "sites": {s["host"]: s for s, *_ in planned},
            "llm_check": llm,
            "requests": http.log, "seconds": round(time.time() - t0, 1), "location": location or {},
            "countries": sorted(allowed) if allowed is not None else ["all"]}

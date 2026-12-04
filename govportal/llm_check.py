"""The main pipeline's language-model look-alike check, applied to govportal's records.

It is company-finder's own pass (company_finder/disambiguate.py, `--llm-disambiguate` in the main pipeline), imported,
not copied: the same prompt, the same model and settings (company_finder.config.Config defaults), and the same company
row (name, known names, description) that the main pipeline gives the model: <PX_FINDER_ROOT>/input/<co>_input.csv,
else that row built from the config by tools/make_companies_file.py. For each record the model reads the text the
portal returned (the matched text, the excerpt or highlight, else title, kind, agency and date) and answers whether it
is the company. A clear "no" sets the record aside as a look-alike with the model's reason; the record stays in the
files and does not count as data.

Never decided by the model: identifier matches (EIN, UEI, LEI: exact) and records already set aside by the rules.
Fail-open, as in the main pipeline: no key, a provider error or no verdict leaves the record as it is, marked
"unverified". Isolation: imported only here and only when settings.json "llm_check" is on; a missing or broken
company-finder never stops govportal.
"""
from __future__ import annotations

import csv
import re
import sys
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

from .core import px, walk_strings

TEXT_KEYS = ("excerpts", "hitHighlights", "highlight", "snippet", "abstract", "description", "summary", "title",
             "type", "documentType", "agencyId", "agencies", "collectionCode", "governmentAuthor", "dateIssued",
             "publication_date", "postedDate", "attributes")
MAX_CHARS = 600                                   # company-finder caps excerpts at 600 characters too


def _cf():
    """company-finder's modules (the main pipeline's string-match tool), found where paths.py finds it."""
    if str(px.FINDER) not in sys.path:
        sys.path.append(str(px.FINDER))
    from company_finder import config, disambiguate, llm, loader
    from company_finder.mention import Mention
    return config, disambiguate, llm, loader, Mention


def company_row(co: str, loader):
    """The company exactly as the main pipeline gives it to the model."""
    f = px.FINDER_ROOT / "input" / f"{co}_input.csv"
    if f.exists():
        rows = loader.load_companies(f)
        cik = str((_cfg(co).get("company") or {}).get("cik") or "").lstrip("0")
        hit = [c for c in rows if cik and c.id.lstrip("C").lstrip("0") == cik] or rows[:1]
        if hit:
            return hit[0], str(f)
    from . import mainlib                          # tools/make_companies_file.row, the same row the main pipeline writes
    r = mainlib.load("../tools/make_companies_file").row(co, _cfg(co))
    return loader.Company(id=r["id"], canonical_name=r["canonical_name"], description=r["description"],
                          aliases=[a for a in r["aliases"].split("|") if a]), "config (make_companies_file.row)"


def _cfg(co: str) -> dict:
    import json
    return json.loads(px.config_path(co).read_text(encoding="utf-8"))


def excerpt(rec: dict, names: list | None = None) -> str:
    """What the model reads: the matched text when there is one, else the portal's own text for the record. Only the
    portal's text, the website and the date: never govportal's own label for the source (a label such as "documents
    naming the company" would answer the question for the model)."""
    parts = []
    if (rec.get("matched") or "").strip():
        parts.append(rec["matched"])
    if rec.get("title") and rec["title"] not in parts[0:1]:
        parts.append(f"Title: {rec['title']}")
    raw = rec.get("raw")
    if isinstance(raw, dict):
        for k in TEXT_KEYS:
            v = raw.get(k)
            if v in (None, "", [], {}):
                continue
            t = " ".join(walk_strings(v, 60)) if isinstance(v, (dict, list)) else str(v)
            t = re.sub(r"<[^>]+>", "", t)
            if t and t not in " ".join(parts):
                parts.append(f"{k}: {t}")
    u = urlparse(rec.get("url") or "")
    host = (rec.get("host") or "").split(", ")[0] or u.netloc
    found = re.sub(r"(?i)(api_?key|key|token|guid)=[^&]*", r"\1=***", unquote(u.query))[:200]   # the search itself:
    parts.append(f"(Website: {host or 'n/a'}; date {rec.get('date') or 'n/a'}"                 # e.g. a PubMed
                 + (f"; found by the website's search: {found}" if found else "") + ")")       # affiliation search
    return re.sub(r"\s+", " ", " | ".join(parts)).strip()[:MAX_CHARS * 2]


def term_of(rec: dict, terms: list, text: str = "") -> str:
    """The search term behind a hit: in its request URL, else in the text the model reads, else every term."""
    url = unquote(rec.get("url") or "").lower()
    for hay in (url, text.lower()):
        for t in terms:
            if t.lower() in hay:
                return t
    return (rec.get("matched") or "(the search term is not shown anywhere in this record)")[:80]


def check(results: dict, company, settings: dict, progress=print) -> dict:
    """Run the model over every record of the run; changes records in place. Returns a summary for summary.json."""
    st = settings.get("llm_check") or {}
    if not st.get("enabled"):
        return {"enabled": False}
    try:
        config, disambiguate, llm, loader, Mention = _cf()
        llm.load_env_file(px.ENV_FILE)              # OPENROUTER_API_KEY from company-finder/.env (never printed)
        import os
        if not os.environ.get("OPENROUTER_API_KEY"):
            progress("llm check: OPENROUTER_API_KEY not set: skipped (records unchanged)")
            return {"enabled": True, "skipped": "no OPENROUTER_API_KEY"}
        cf = config.Config()
        comp, where = company_row(company.key, loader)
    except Exception as e:                           # noqa: BLE001  isolation: never stops govportal
        progress(f"llm check: unavailable ({type(e).__name__}: {str(e)[:120]}): skipped")
        return {"enabled": True, "skipped": f"{type(e).__name__}: {str(e)[:120]}"}

    seen, items = set(), []
    for conn, spec, why, o in results.values():      # a shared API's Outcome appears once per website: judge it once
        if id(o) in seen:
            continue
        seen.add(id(o))
        for r in o.records:
            if r["match"] in ("id match", "field match", "look-alike") or r.get("decision"):   # facts and reviewed
                continue                                                                    # records: not asked
            text = excerpt(r, [comp.canonical_name, *comp.aliases, *company.terms])
            if not text:
                continue
            m = Mention(company_id=comp.id, canonical_name=comp.canonical_name, matched_text=term_of(r, company.terms, text),
                        match_type="exact", score=1.0, char_start=0, char_end=0, context=text, passage=text)
            items.append((o, r, m))
    if not items:
        return {"enabled": True, "checked": 0}
    warnings, stats = [], {}
    progress(f"llm check: {len(items)} records -> {st.get('model') or cf.llm_model} (company row: {where})")
    try:
        kept = disambiguate.disambiguate_common_words(
            SimpleNamespace(companies=[comp]), [m for _, _, m in items],
            model=st.get("model") or cf.llm_model,
            timeout=st.get("timeout", cf.llm_disambiguate_timeout_seconds),
            batch_size=st.get("batch_size", cf.llm_disambiguate_batch_size),
            min_confidence=st.get("min_confidence", cf.llm_disambiguate_min_confidence),
            workers=st.get("workers", cf.llm_disambiguate_workers),
            retries=st.get("retries", cf.llm_disambiguate_retries),
            max_rpm=st.get("max_rpm", cf.llm_disambiguate_max_rpm),
            warnings=warnings, stats=stats)
    except Exception as e:                           # noqa: BLE001
        progress(f"llm check failed ({type(e).__name__}: {str(e)[:120]}): records unchanged")
        return {"enabled": True, "skipped": f"{type(e).__name__}: {str(e)[:120]}"}
    keep = {id(m) for m in kept}
    dropped = unverified = 0
    for o, r, m in items:
        v = (m.extras or {}).get("llm_disambiguation") or {}
        r["llm"] = v.get("status") or ("yes" if v.get("is_company") else "no")
        r["llm_conf"], r["llm_reason"] = v.get("confidence"), (v.get("reason") or "")[:300]
        if id(m) in keep:
            if v.get("status") == "unverified":
                unverified += 1
                r["llm"] = "unverified"
            continue
        r.setdefault("match0", r["match"])
        r["match"], r["set_aside"] = "look-alike", f"language model (as in the main pipeline): {v.get('reason', '')}"[:400]
        dropped += 1
    for o in {id(o): o for o, _, _ in items}.values():   # a website left with only look-alikes has no data
        if o.records and all(x["match"] == "look-alike" for x in o.records):
            o.status = "no data"
        n = sum(1 for x in o.records if x.get("llm") == "no")
        if n:
            o.note = (o.note + "; " if o.note else "") + f"{n} set aside by the language model"
    progress(f"llm check: {len(items)} checked, {dropped} set aside, {unverified} unverified")
    return {"enabled": True, "checked": len(items), "set_aside": dropped, "unverified": unverified,
            "model": st.get("model") or cf.llm_model, "company_row": where, "warnings": warnings[:20]}

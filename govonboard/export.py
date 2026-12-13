"""Export the live specs in govportal's formats, as one file for review in a pull request (PLAN.md section 11).

    to_govportal(out_dir=None) -> Path      reads 6_live/live.json and writes <out_dir or ROOT/export>/govportal_<UTC
                                            date>.json: {"rest": {id: spec}, "html": {...}, "form": {...}, "bulk":
                                            {...}, "sites": [platform rows like govportal/sites.json rows, minimal
                                            fields], "code": [{"site", "code", "post_ok"}], "failing": [{"site",
                                            "kind", "reason", "fails_in_row", "last_test"}], "note": ...}

A live site whose last re-test failed (fails_in_row > 0 or last_passed false) is listed under "failing" with the
reason, not with the specs that pass.

Nothing in govportal/ or registry/ is written: an out_dir inside them is refused. Every spec carries
"source": "auto-added (govonboard)", the date it went live and its spec version.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from . import core

NOTE = "for review in a pull request; nothing in govportal was changed"
SOURCE = "auto-added (govonboard)"
SPEC_KINDS = ("rest", "html", "form", "bulk")
PROTECTED = ("govportal", "registry")


def _id(site: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", site.lower()).strip("_") or "site"


def _host(rec: dict, base: str = "") -> str:
    m = re.match(r"https?://([^/:?#]+)", base or "")
    return (m.group(1).lower() if m else "") or ((rec.get("hosts") or [""])[0]) or rec.get("site", "")


def _endpoint(platform: str, spec: dict, host: str) -> str:
    """api_endpoint text that govportal's runner.assign() routes by (it looks for /resource/, /api/3/action ...)."""
    base = (spec.get("base") or f"https://{host}").rstrip("/")
    return {"socrata": f"https://{host}/resource/ (Socrata catalog: {base}/api/catalog/v1)",
            "ckan": spec.get("api") or f"{base}/api/3/action",
            "ods": f"{base}/api/explore/v2.1 (Opendatasoft)",
            "legistar": f"{base} (Legistar Web API)",
            "arcgis_hub": f"{base}/api/search/v1 (ArcGIS Hub)"}.get(platform, base)


def _row(rec: dict, added: str) -> dict:
    spec = rec["spec"].get("spec") or {}
    platform = spec.get("platform", "")
    host = _host(rec, spec.get("base", ""))
    return {"host": host, "government": "Yes", "owner": rec.get("title") or host, "api": "Yes",
            "api_endpoint": _endpoint(platform, spec, host), "access_plan": "API", "platform": platform,
            "note": f"{SOURCE} on {added}, spec v{rec.get('spec_version', 1)}", "source": SOURCE}


def _guard(out: Path) -> None:
    out = out.resolve()
    for name in PROTECTED:
        p = (core.REPO / name).resolve()
        if out == p or p in out.parents:
            raise ValueError(f"export never writes inside {name}/: {out}")


def to_govportal(out_dir=None) -> Path:
    out = Path(out_dir) if out_dir else core.ROOT / "export"
    _guard(out)
    index = core.read_json(core.ROOT / "6_live" / "live.json") or {}
    res = {k: {} for k in SPEC_KINDS}
    res.update({"sites": [], "code": [], "failing": [], "note": NOTE, "made": core.now(), "source": SOURCE})
    skipped = []
    for rec in index.get("sites") or []:
        so = rec.get("spec") or {}
        kind, spec, site = so.get("kind") or rec.get("kind"), so.get("spec") or {}, rec.get("site", "")
        added = (rec.get("live_since") or rec.get("date") or "")[:10]
        if int(rec.get("fails_in_row") or 0) > 0 or rec.get("last_passed") is False:
            res["failing"].append({"site": site, "kind": kind, "reason": rec.get("last_reason") or "the last re-test failed",
                                   "fails_in_row": int(rec.get("fails_in_row") or 0), "last_test": rec.get("last_test", "")})
        elif kind in SPEC_KINDS:
            entry = {"title": so.get("title") or rec.get("title") or site, "hosts": list(so.get("hosts") or rec.get("hosts") or [])}
            entry.update({k: v for k, v in spec.items() if k != "auth"})
            entry.update({"source": SOURCE, "added": added, "spec_version": rec.get("spec_version", 1)})
            res[kind][_id(site)] = entry
        elif kind == "platform":
            res["sites"].append(_row(rec, added))
        elif kind == "code":
            res["code"].append({"site": site, "code": spec.get("code", ""), "post_ok": list(spec.get("post_ok") or []),
                                "source": SOURCE, "added": added, "spec_version": rec.get("spec_version", 1)})
        else:
            skipped.append(site)
    if skipped:
        res["skipped"] = skipped
    path = out / f"govportal_{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')}.json"
    core.write_json(path, res)
    return path

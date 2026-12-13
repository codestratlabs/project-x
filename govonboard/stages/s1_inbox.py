"""Step 1: a new link goes in (PLAN.md sections 2 and 4A). Code only.

Cleans the link (scheme, host case, tracking parameters and credentials dropped), gives the site a file name, and
checks whether govportal or the registry already reads the host. Writes 1_inbox/<site>.json.

    already_known               the host is read already and the link is its front page: stop (unless --force)
    new_dataset_on_known_site   the host is read already, the link points somewhere else on it: continue
    new_site                    an unknown host: continue
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .. import core
from ..fetch import host_of, twin

TRACKING = re.compile(r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|_ga)$", re.I)
URL_HOST = re.compile(r"https?://([a-z0-9][a-z0-9.-]*\.[a-z]{2,})", re.I)
HOSTLIKE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+", re.I)
SKIP_KEYS = {"note", "notes", "doc", "why", "title", "label", "comment", "description", "source_note", "see"}


def normalize(url: str) -> str:
    u = url.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", u, re.I):
        u = "https://" + u
    s = urlsplit(u)
    if s.scheme.lower() not in ("http", "https"):
        raise ValueError(f"not a web link: {url}")
    host = (s.hostname or "").lower().rstrip(".")
    if "." not in host:
        raise ValueError(f"no host in the link: {url}")
    port = s.port
    netloc = host + (f":{port}" if port and port not in (80, 443) else "")          # user:password@ is dropped
    query = urlencode([(k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not TRACKING.match(k)])
    return urlunsplit((s.scheme.lower(), netloc, s.path or "/", query, ""))


def site_id(url: str) -> str:
    """example.gov for a front page; example.gov__contracts-search-1a2b3c for a page on it."""
    s = urlsplit(url)
    host = (s.hostname or "x") + (f"_{s.port}" if s.port else "")
    rest = s.path.strip("/") + ("?" + s.query if s.query else "")
    if not rest:
        return host
    words = re.sub(r"[^a-z0-9]+", "-", rest.lower()).strip("-")[:40].strip("-")
    return f"{host}__{words}-{hashlib.sha1(rest.encode()).hexdigest()[:6]}"


def _hosts_in(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.startswith("_") or k.lower() in SKIP_KEYS:
                continue
            if k == "hosts" and isinstance(v, list):
                yield from (str(h).lower() for h in v)
            elif k in ("host", "domain") and isinstance(v, str) and HOSTLIKE.fullmatch(v):
                yield v.lower()
            else:
                yield from _hosts_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _hosts_in(v)
    elif isinstance(obj, str):
        for m in URL_HOST.finditer(obj):
            yield m.group(1).lower().rstrip(".")


@lru_cache(maxsize=1)
def known_sources() -> dict:
    """host -> where it is read already: govportal/sites.json, govportal/specs/*.json, registry/sources.json."""
    out = defaultdict(set)
    for s in core.read_json(core.REPO / "govportal" / "sites.json", []) or []:
        out[s["host"].lower()].add("govportal/sites.json")
    for f in sorted((core.REPO / "govportal" / "specs").glob("*.json")):
        for key, spec in (core.read_json(f, {}) or {}).items():
            if key.startswith("_"):
                continue
            where = f"govportal/specs/{f.name}: {key}"
            if HOSTLIKE.fullmatch(key):
                out[key.lower()].add(where)
            for h in _hosts_in(spec):
                out[h].add(where)
    for s in (core.read_json(core.REPO / "registry" / "sources.json", {}) or {}).get("sources", []):
        for h in _hosts_in(s):
            out[h].add(f"registry/sources.json: {s.get('id')}")
    return {h: sorted(w) for h, w in out.items()}


def where_known(host: str) -> list[str]:
    k = known_sources()
    return sorted(set(k.get(host, []) + k.get(twin(host), [])))


def add(url: str, force: bool = False, by: str = "cli") -> dict:
    n = normalize(url)
    host = host_of(n)
    where = where_known(host)
    s = urlsplit(n)
    front = s.path in ("", "/") and not s.query
    intent = ("already_known" if front else "new_dataset_on_known_site") if where else "new_site"
    rec = {"site": site_id(n), "url": url.strip(), "normalized": n, "host": host, "intent": intent, "known_in": where[:10],
           "force": force, "added_at": core.now(), "added_by": by}
    core.write_json(core.folder("1_inbox") / f"{rec['site']}.json", rec)
    return rec

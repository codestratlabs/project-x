"""Polite fetcher for govonboard (PLAN.md section 10). Code only: a model never reaches the network itself.

    Scope          what one site may touch (its host, the www twin, other hosts of the same organisation), a request
                   budget, and a log of every request made for it
    Fetcher.get    GET inside a Scope.  Fetcher.post: only for callers that allow POST (public search forms, later)
    Robots         robots.txt rules by RFC 9309

Kept here, whatever a caller asks:
- another organisation's host is refused without a request; a redirect there is reported, not followed
- robots.txt for every path, read once per origin. robots.txt answering 401/403/429: the site refuses scripts, nothing
  is fetched (cautious, as govportal/core.py does; RFC 9309 would allow all on 401/403); no answer or 5xx: unreachable,
  nothing is fetched; another 4xx: no rules. A Crawl-delay above max_crawl_delay (120 s, as govportal): nothing is
  fetched
- one request at a time per host, per_host_interval seconds apart (or the site's Crawl-delay when longer)
- answers are cut at max_bytes; no cookies are kept; TLS is checked; credentials in a URL are refused
- answers (2xx, 3xx, 404, 410) are cached on disk for cache_ttl_days, so a re-run costs the site nothing
"""
from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import random
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

KEEP_HEADERS = ("content-type", "location", "server", "retry-after", "x-powered-by", "www-authenticate", "content-disposition")
REDIRECTS = (301, 302, 303, 307, 308)
# labels between an organisation's name and the top-level domain: gov.uk, vic.gov.au, nta.go.jp, sos.state.mn.us ...
SUFFIX_LABELS = {"gov", "gob", "gouv", "govt", "go", "gv", "gub", "co", "com", "org", "net", "ac", "edu", "mil", "nic",
                 "or", "ne", "gc", "int", "nsw", "vic", "qld", "wa", "sa", "tas", "act", "nt", "state", "k12"}
# domains where each customer has its own host (city.legistar.com, cityb.maps.arcgis.com, x.azurewebsites.net): one
# label more than these is the organisation, so one customer's Scope never reaches another customer's host
SHARED_SUFFIXES = {"legistar.com", "arcgis.com", "maps.arcgis.com", "hub.arcgis.com", "opendata.arcgis.com", "socrata.com",
                   "opendatasoft.com", "ckan.io", "force.com", "my.salesforce.com", "salesforce-sites.com", "my.site.com",
                   "accela.com", "tylerhost.net", "tylertech.com", "granicus.com", "civicplus.com", "govdelivery.com",
                   "sharepoint.com", "github.io", "gitlab.io", "azurewebsites.net", "cloudapp.net", "azureedge.net",
                   "windows.net", "blob.core.windows.net", "amazonaws.com", "s3.amazonaws.com", "cloudfront.net",
                   "herokuapp.com", "netlify.app", "vercel.app", "pages.dev", "workers.dev", "appspot.com", "web.app",
                   "firebaseapp.com", "wordpress.com", "wixsite.com", "squarespace.com", "blogspot.com", "googleapis.com"}
LEGISTAR_API = "webapi.legistar.com"


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def twin(host: str) -> str:
    """www.example.gov <-> example.gov"""
    return host[4:] if host.startswith("www.") else "www." + host


def registrable(host: str) -> str:
    """The organisation part of a host: example.gov for api.example.gov; companieshouse.gov.uk; nta.go.jp;
    sos.state.mn.us; citya.legistar.com and cityb.maps.arcgis.com (SHARED_SUFFIXES: one host per customer). An
    approximation of the public-suffix list, enough to keep a site's requests with one owner."""
    h = host.lower().rstrip(".")
    if not h or re.fullmatch(r"[\d.]+|\[[0-9a-f:.]+\]", h):
        return h
    p = h.split(".")
    shared = [len(x.split(".")) for x in SHARED_SUFFIXES if h == x or h.endswith("." + x)]
    if shared:                                   # the longest shared suffix and one label more (or the suffix itself)
        return ".".join(p[-min(max(shared) + 1, len(p)):])
    n = 2
    while n < len(p) and (p[-n] in SUFFIX_LABELS or (n == 2 and p[-1] == "us" and len(p[-2]) == 2)):
        n += 1
    return ".".join(p[-n:])


def _short(e: Exception) -> str:
    return re.sub(r"\s+", " ", re.sub(r" at 0x[0-9a-f]+", "", str(e)))[:160]


NAMESERVERS: list | None = None      # test hook: [(ip, port)]; None = the system's servers from /etc/resolv.conf


def _nameservers() -> list:
    if NAMESERVERS is not None:
        return NAMESERVERS
    try:
        lines = Path("/etc/resolv.conf").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [(x.split()[1].split("%")[0], 53) for x in lines if x.split()[:1] == ["nameserver"] and len(x.split()) > 1][:3]


def dns_status(host: str, timeout: float = 3.0) -> str:
    """Why a name did not resolve. getaddrinfo cannot tell, so the system's DNS servers are asked directly (one A
    query each): 'no such name' (NXDOMAIN), 'no address' (the name exists, no A record), 'server failure' (SERVFAIL,
    REFUSED), 'no answer' (timeout), 'resolves' (it works now), or '' when no server could be asked."""
    try:
        labels = host.rstrip(".").encode("idna").split(b".")
    except UnicodeError:
        return ""
    qid = random.randrange(65536)
    query = (struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + b"".join(bytes([len(x)]) + x for x in labels)
             + b"\0" + struct.pack(">HH", 1, 1))
    seen = ""
    for ip, port in _nameservers():
        try:
            with socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_DGRAM) as so:
                so.settimeout(timeout)
                so.sendto(query, (ip, port))
                data = so.recv(4096)
        except OSError:
            seen = seen or "no answer"
            continue
        if len(data) < 12 or struct.unpack(">H", data[:2])[0] != qid:
            seen = seen or "no answer"
            continue
        flags, _, ancount = struct.unpack(">HHH", data[2:8])
        rcode = flags & 0xF
        if rcode == 3:
            return "no such name"
        if rcode == 0:
            return "resolves" if ancount else "no address"
        seen = "server failure"
    return seen


DNS_ERRORS = {"no such name": "dns: no such name (NXDOMAIN)", "no address": "dns: the name has no address",
              "server failure": "dns: the DNS server here failed (SERVFAIL), not proof that the site is gone",
              "no answer": "dns: no answer from the DNS server here, not proof that the site is gone",
              "resolves": "dns: the lookup failed once, then worked"}


def net_error(e: Exception) -> tuple[str, bool]:
    """(kind: detail, retry?) for a failed connection: dns, connection refused, connection reset, timeout, tls."""
    s = re.sub(r"\s+", " ", repr(e))
    m = re.search(r"certificate verify failed: ([^()'\"]{3,80})", s)
    if isinstance(e, requests.exceptions.SSLError) or "SSLError" in s:
        return "tls: " + (m.group(1).strip() if m else _short(e)[-100:]), False
    if re.search(r"NameResolution|getaddrinfo|nodename nor servname|name or service not known|failed to resolve|"
                 r"no address associated", s, re.I):
        return "dns: the name does not resolve", False
    if re.search(r"ConnectionRefused|connection refused|Errno 61|Errno 111", s, re.I):
        return "connection refused", True
    if re.search(r"ConnectionReset|connection reset|RemoteDisconnected|without response|connection aborted", s, re.I):
        return "connection reset: the server dropped the connection", True
    if isinstance(e, requests.exceptions.Timeout) or re.search(r"timed out|timeout", s, re.I):
        return "timeout", True
    return "connection: " + _short(e)[-100:], True


@lru_cache(maxsize=4096)
def _rule_rx(pattern: str) -> re.Pattern:
    end = pattern.endswith("$")
    body = pattern[:-1] if end else pattern
    return re.compile("".join(".*" if c == "*" else re.escape(c) for c in body) + ("$" if end else ""))


class Robots:
    """robots.txt rules for one product token by RFC 9309: the groups naming the token (else the '*' groups), the
    longest matching rule wins, Allow wins a tie, '*' and '$' in patterns."""

    def __init__(self, text: str = "", token: str = "*", *, allow_all: bool = False, disallow_all: bool = False, why: str = ""):
        self.allow_all, self.disallow_all, self.why = allow_all, disallow_all, why
        self.rules: list[tuple[bool, str]] = []
        self.delay = 0.0
        self.status, self.refused, self.unreachable = 0, False, False
        if text and not (allow_all or disallow_all):
            self._parse(text, token.lower())

    def _parse(self, text: str, token: str) -> None:
        groups, cur, had_rule = [], None, False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if cur is None or had_rule:
                    cur, had_rule = {"agents": [], "rules": [], "delay": None}, False
                    groups.append(cur)
                cur["agents"].append(v.lower())
            elif cur is not None and k in ("allow", "disallow"):
                had_rule = True
                if v:                                    # an empty Disallow allows everything
                    cur["rules"].append((k == "allow", v))
            elif cur is not None and k == "crawl-delay":
                had_rule = True
                try:
                    cur["delay"] = float(v)
                except ValueError:
                    pass
        mine = [g for g in groups if token in g["agents"]] or [g for g in groups if "*" in g["agents"]]
        self.rules = [r for g in mine for r in g["rules"]]
        delays = [g["delay"] for g in mine if g["delay"] is not None]
        self.delay = max(delays) if delays else 0.0

    def can_fetch(self, url: str) -> bool:
        if self.allow_all:
            return True
        if self.disallow_all:
            return False
        u = urlsplit(url)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        if path == "/robots.txt":
            return True
        best, allow = -1, True
        for is_allow, pattern in self.rules:
            if _rule_rx(pattern).match(path) and (len(pattern) > best or (len(pattern) == best and is_allow)):
                best, allow = len(pattern), is_allow
        return allow

    def disallowed(self, n: int = 8) -> list[str]:
        return [p for a, p in self.rules if not a][:n]

    def all_rules(self, n: int = 300) -> list[list]:
        """[[allow, pattern], ...]: every rule of the group that applies (a JSON-able copy, for the probe's file)."""
        return [[a, p] for a, p in self.rules][:n]


@dataclass
class Answer:
    url: str
    final_url: str = ""
    status: int = 0
    ctype: str = ""
    body: bytes = b""
    error: str = ""
    truncated: bool = False
    from_cache: bool = False
    headers: dict = field(default_factory=dict)
    chain: list = field(default_factory=list)            # [[url, status], ...] redirects followed
    other_site: str = ""                                  # the host of a redirect that left the site
    _text: str | None = field(default=None, repr=False)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not self.error

    @property
    def text(self) -> str:
        if self._text is None:
            m = re.search(r"charset=[\"']?([\w.:-]+)", self.ctype, re.I)
            enc = m.group(1) if m else None
            if not enc:
                m = re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", self.body[:4096], re.I)
                enc = m.group(1).decode("ascii", "ignore") if m else "utf-8"
            try:
                self._text = self.body.decode(enc, errors="replace")
            except LookupError:
                self._text = self.body.decode("utf-8", errors="replace")
        return self._text

    def json(self):
        try:
            return json.loads(self.text.lstrip("﻿"))
        except ValueError:
            return None

    @property
    def kind(self) -> str:
        """html, json, xml, csv, spreadsheet, zip, pdf, document, text, other ("" without a body)."""
        if not self.body:
            return ""
        ct, head = self.ctype.lower(), self.body[:512].lstrip().lower()
        if "html" in ct or head.startswith((b"<!doctype html", b"<html")):
            return "html"
        if "json" in ct or (head[:1] in (b"{", b"[") and (not ct or ct.startswith("text/plain"))):
            return "json"
        if "pdf" in ct or head.startswith(b"%pdf"):
            return "pdf"
        if "csv" in ct:
            return "csv"
        if any(x in ct for x in ("spreadsheet", "excel")):
            return "spreadsheet"
        if "zip" in ct or head.startswith(b"pk\x03\x04"):
            return "zip"
        if any(x in ct for x in ("msword", "wordprocessing", "presentation", "powerpoint", "rtf")):
            return "document"
        if "xml" in ct or head.startswith(b"<?xml"):
            return "xml"
        if ct.startswith("text/"):
            return "text"
        return "other"


class Scope:
    """What one site may touch and what it did: its hosts, a request budget, a log of every request."""

    def __init__(self, host: str, max_requests: int = 40, extra_hosts=()):
        host = host.lower()
        self.host, self.orgs = host, {registrable(host)}
        self.hosts = {host, twin(host), *extra_hosts}
        self.prefixes: list[str] = []            # addresses on a shared host that belong to this site only
        if host.endswith(".legistar.com") and host != LEGISTAR_API:      # the client's own part of Legistar's Web API
            self.prefixes.append(f"https://{LEGISTAR_API}/v1/{host.split('.')[0]}/")
        self.max, self.used, self.log = max_requests, 0, []
        self._lock = threading.Lock()

    def allows(self, url: str) -> bool:
        h = host_of(url)
        if not h:
            return False
        if h in self.hosts or registrable(h) in self.orgs:
            return True
        low = url.lower()
        return any(low.startswith(p) for p in self.prefixes)

    def take(self) -> bool:
        with self._lock:
            if self.used >= self.max:
                return False
            self.used += 1
            return True

    def note(self, entry: dict) -> None:
        with self._lock:
            self.log.append(entry)


class Fetcher:
    """Shared by every site of a run (thread-safe); each site brings its own Scope."""

    def __init__(self, settings: dict, cache_dir: Path | None, use_cache: bool = True):
        h = settings["http"]
        self.ua = settings["user_agent"]
        self.token = self.ua.split("/")[0].strip().lower()
        self.gap, self.max_bytes, self.retries = h["per_host_interval"], h["max_bytes"], h["retries"]
        self.timeout = (h["connect_timeout"], h["read_timeout"])
        self.max_redirects, self.max_crawl_delay = h["max_redirects"], h["max_crawl_delay"]
        self.ttl = h["cache_ttl_days"] * 86400
        self.cache = Path(cache_dir) / "http" if cache_dir else None
        self.use_cache = use_cache and self.cache is not None
        self.backoff = 2.0
        self._local = threading.local()
        self._slots, self._slots_lock = {}, threading.Lock()          # host -> {"lock", "next"}
        self._robots, self._robots_lock = {}, threading.Lock()        # origin -> {"lock", "rb"}
        self._crawl: dict[str, float] = {}

    # -- public
    def get(self, url: str, scope: Scope, *, label: str = "", max_bytes: int | None = None, follow: bool = True) -> Answer:
        return self._request("GET", url, scope, label=label, max_bytes=max_bytes, follow=follow)

    def post(self, url: str, scope: Scope, *, data=None, json_body=None, label: str = "", max_bytes: int | None = None) -> Answer:
        return self._request("POST", url, scope, data=data, json_body=json_body, label=label, max_bytes=max_bytes)

    def robots(self, url: str) -> Robots:
        u = urlsplit(url)
        origin = f"{u.scheme}://{u.netloc}".lower()
        with self._robots_lock:
            entry = self._robots.setdefault(origin, {"lock": threading.Lock(), "rb": None})
        with entry["lock"]:
            if entry["rb"] is None:
                entry["rb"] = self._read_robots(origin)
            return entry["rb"]

    # -- inside
    def _request(self, method, url, scope, *, data=None, json_body=None, label="", max_bytes=None, follow=True) -> Answer:
        chain, cur = [], url
        while True:
            a = self._one(method, cur, scope, label, data, json_body, max_bytes)
            loc = a.headers.get("location")
            if not (follow and a.status in REDIRECTS and loc):
                a.url, a.chain = url, chain
                a.final_url = a.final_url or cur
                return a
            nxt = urljoin(cur, loc).split("#")[0]
            chain.append([cur, a.status])
            if len(chain) > self.max_redirects:
                return Answer(url, final_url=nxt, status=a.status, error="too many redirects", chain=chain)
            if not scope.allows(nxt):
                return Answer(url, final_url=nxt, status=a.status, error=f"redirects to another site: {host_of(nxt)}",
                              chain=chain, other_site=host_of(nxt))
            if a.status in (301, 302, 303):
                method, data, json_body = "GET", None, None
            cur = nxt

    def _one(self, method, url, scope, label, data, json_body, max_bytes) -> Answer:
        t0 = time.monotonic()
        u = urlsplit(url)
        if u.scheme not in ("http", "https"):
            a = Answer(url, error="not an http(s) link")
        elif u.username or u.password:
            a = Answer(url, error="credentials in the link: refused")
        elif not scope.allows(url):
            a = Answer(url, error=f"another site: {host_of(url)}")
        else:
            rb = self.robots(url)
            if not rb.can_fetch(url):
                a = Answer(url, error="robots.txt: " + (rb.why or "this path is disallowed"))
            else:
                key = json_body if json_body is not None else ({"form": data} if data is not None else None)
                a = self._cached(method, url, key, want=max_bytes or self.max_bytes)
                if a is None:
                    if not scope.take():
                        a = Answer(url, error="request budget reached")
                    else:
                        a = self._send(method, url, data=data, json_body=json_body, max_bytes=max_bytes or self.max_bytes)
                        self._store(method, url, key, a)
        scope.note({"method": method, "url": url[:300], "status": a.status, "bytes": len(a.body), "cache": a.from_cache,
                    "ms": int((time.monotonic() - t0) * 1000), "label": label, "error": a.error[:120]})
        return a

    def _read_robots(self, origin: str) -> Robots:
        url = origin + "/robots.txt"
        a = self._cached("GET", url, None, want=500_000)
        if a is None:
            a, cur, org = self._send("GET", url, max_bytes=500_000), url, registrable(host_of(origin))
            for _ in range(5):                         # RFC 9309: follow at least five redirects
                if not (a.status in REDIRECTS and a.headers.get("location")):
                    break
                cur = urljoin(cur, a.headers["location"])
                if registrable(host_of(cur)) != org:   # another organisation's host gets no request: rules unknown
                    a = Answer(url, error=f"robots.txt redirects to another site: {host_of(cur)}")
                    break
                a = self._send("GET", cur, max_bytes=500_000)
            self._store("GET", url, None, a)
        if a.status in (401, 403, 429):
            rb = Robots(disallow_all=True, why=f"robots.txt answered {a.status}")
            rb.refused = True
        elif 200 <= a.status < 300:
            rb = Robots(a.text, self.token)
        elif 400 <= a.status < 500:
            rb = Robots(allow_all=True, why=f"no robots.txt ({a.status})")
        else:
            rb = Robots(disallow_all=True, why=f"robots.txt unreachable ({a.status or a.error})")
            rb.unreachable = True
        rb.status = a.status
        if rb.delay > self.max_crawl_delay:
            rb.disallow_all, rb.why = True, f"Crawl-delay {rb.delay:.0f} s is above {self.max_crawl_delay} s"
        elif rb.delay:
            with self._slots_lock:
                self._crawl[host_of(origin)] = rb.delay
        return rb

    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = requests.Session()
            s.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))    # keep no cookies
            s.headers.update({"User-Agent": self.ua, "Accept-Language": "en;q=0.9, *;q=0.5",
                              "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"})
            self._local.s = s
        return s

    def _send(self, method, url, *, data=None, json_body=None, max_bytes=None) -> Answer:
        host = host_of(url)
        with self._slots_lock:
            slot = self._slots.setdefault(host, {"lock": threading.Lock(), "next": 0.0})
        limit = max_bytes or self.max_bytes
        with slot["lock"]:                             # one request at a time per host
            a = Answer(url)
            for attempt in range(self.retries + 1):
                wait = slot["next"] - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                retry = False
                try:
                    with self._session().request(method, url, data=data, json=json_body, timeout=self.timeout,
                                                 allow_redirects=False, stream=True) as r:
                        body, cut = bytearray(), False
                        for chunk in r.iter_content(65536):
                            body += chunk
                            if len(body) > limit:
                                del body[limit:]
                                cut = True
                                break
                        a = Answer(url, final_url=url, status=r.status_code, ctype=r.headers.get("content-type", "")[:120],
                                   body=bytes(body), truncated=cut,
                                   headers={k: r.headers[k][:300] for k in KEEP_HEADERS if k in r.headers})
                    retry = a.status in (500, 502, 503, 504)
                except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                    err, retry = net_error(e)
                    if err.startswith("dns:"):            # gone, or only our DNS server failing? ask it directly
                        st = dns_status(host)
                        err, retry = DNS_ERRORS.get(st, err), st == "resolves"
                    a = Answer(url, error=err)
                except requests.exceptions.RequestException as e:
                    a, retry = Answer(url, error="read: " + _short(e)), True
                finally:
                    slot["next"] = time.monotonic() + max(self.gap, self._crawl.get(host, 0.0))
                if not retry or attempt == self.retries:
                    break
                slot["next"] += self.backoff * (attempt + 1)
        return a

    # -- cache
    def _file(self, method: str, url: str, key) -> Path:
        k = hashlib.sha1(f"{method} {url} {json.dumps(key, sort_keys=True) if key is not None else ''}".encode()).hexdigest()
        return self.cache / (host_of(url) or "x") / f"{k}.json"

    def _cached(self, method, url, key, want: int | None = None) -> Answer | None:
        """The stored answer, or None. An answer stored cut short is None for a caller that may read more (want: its
        max_bytes), so a small probe read never stands in for a full download."""
        if not self.use_cache:
            return None
        f = self._file(method, url, key)
        try:
            if time.time() - f.stat().st_mtime > self.ttl:
                return None
            d = json.loads(f.read_text(encoding="utf-8"))
            a = Answer(d["url"], final_url=d["final_url"], status=d["status"], ctype=d["ctype"],
                       body=base64.b64decode(d["body"]), truncated=d["truncated"], headers=d["headers"], from_cache=True)
        except (OSError, ValueError, KeyError):
            return None
        if a.truncated and want and want > len(a.body):
            return None
        if len(a.body) > (want or len(a.body)):  # stored whole but bigger than this caller's limit: cut as _send would
            a.body, a.truncated = a.body[:want], True
        return a

    def _store(self, method, url, key, a: Answer) -> None:
        if not self.cache or a.error or not (200 <= a.status < 400 or a.status in (404, 410)):
            return
        f = self._file(method, url, key)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{threading.get_ident()}.part")
        tmp.write_text(json.dumps({"url": a.url, "final_url": a.final_url, "status": a.status, "ctype": a.ctype,
                                   "truncated": a.truncated, "headers": a.headers,
                                   "body": base64.b64encode(a.body).decode("ascii")}), encoding="utf-8")
        tmp.replace(f)

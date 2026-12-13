"""Step 2b, second pass of the rules (code only, no model, no network): refine(ev, verdict) -> verdict.

Found on 2026-12-12 by diagnosing every site govportal reads that the first-pass rules routed wrong, and every site
govportal parks that they routed as usable (849 labelled sites; workflow + adversarial checks, see PLAN.md 4b). Each rule
uses generic signals only: URL shapes, page titles, link text, robots.txt, markers. No hostnames, no govportal data.

Toward a connector (each touches one verdict the first pass left unsettled or called dead):
  dead_service_host   'HTTP 404/410' on a government download./files./bulk./ws./rest./feeds./*services. host: the front
                      page is empty, the service sits at a deeper path
  js_app_api          a JavaScript app whose own code names a data API, or an API host / API docs page, or an app shell
                      titled Search/Find
  records_link        a same-organisation, robots-allowed, non-login link whose text names a company/records search;
                      the probe opens it (s2_probe.check_search_link): a refusal, bot check or login there parks the site
  stub_front_page     a tiny front page (redirect stub, default server page, empty shell) that is not an error,
                      maintenance or bot-check page: the application sits at a deeper path. When the probe followed
                      the stub (s2_probe.stub_target) its target is the evidence; a refusal there parks, a failure is
                      not guessed at
Toward park (last, so they also guard the promotions above):
  not_a_live_government_platform   a platform answering on a demo/test or academic host
  gateway_to_other_data_portal     the only data links go to a separate open-data portal on another host
  help_search_only                 the only search form searches help/FAQ articles
  accounts_without_government      no government owner or wording, and the site runs user accounts
  front_portal_or_institution      a state/national front portal, a legislator/committee, armed-forces or newsroom page
  account_required                 an API guess on a page asking visitors to register for an account

Safety is unchanged (CLAUDE.md rule 4): a promotion never fires on a page with a bot check, CAPTCHA, login, paywall or
key marker, a robots.txt refusal or disallow, a refusal on the same path prefix, or a link to another organisation.
A promotion is a guess for step 3 (the connector writer still fetches through fetch.py, which reads robots.txt fully);
the robots.txt check here uses the disallow rules the probe kept.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

from .. import fetch
from . import s2_probe

SPEC = ("search_get", "search_post", "bulk_files", "api")
GATES = ("challenge", "captcha_widget", "login_form", "login_wall", "paywall", "needs_key")
REFUSED = (401, 403, 407, 429)


def _robots(ev: dict) -> fetch.Robots:
    """robots.txt of the page's host as the probe kept it: every rule (Allow too) since probe version 8, else the
    first Disallow rules of an older probe file."""
    r = ev.get("robots") or {}
    rb = fetch.Robots()
    if isinstance(r.get("rules"), list):
        rb.rules = [(bool(a), str(p)) for a, p in r["rules"]]
    else:
        rb.rules = [(False, p) for p in r.get("disallow") or []]
    return rb


def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def _bare(url: str) -> str:
    h = _host(url)
    return h[4:] if h.startswith("www.") else h


def _org(h: str) -> str:
    h = (h or "").lower().strip(".")
    return fetch.registrable(h) if "." in h else h


def _gated(ev: dict) -> bool:
    return any((ev.get("markers") or {}).get(k) for k in GATES)


# ------------------------------------------------------------------ dead_service_host
SVC_HOST = re.compile(r"^(downloads?|files|bulk|ws|rest|feeds?)$|services?$", re.I)
CITIZEN_PORTAL = re.compile(r"^(e-?|my|online|citizen)services?$", re.I)


def dead_service_host(ev: dict, v: dict) -> dict:
    a, rb = ev["answer"], ev.get("robots") or {}
    first, st = (ev.get("host") or "").split(".")[0], a.get("status")
    if (v["site_type"] == "unknown" and v.get("intent") == "dead" and st in (404, 410) and v.get("reason") == f"HTTP {st}"
            and not a.get("error") and not a.get("other_site") and ev.get("gov_domain") and not rb.get("refused")
            and not (ev.get("markers") or {}).get("challenge") and rb.get("start_allowed") is not False
            and rb.get("final_allowed") is not False and SVC_HOST.search(first) and not CITIZEN_PORTAL.match(first)):
        kind = "bulk_files" if first.lower().startswith(("download", "files", "bulk")) else "api"
        return dict(v, site_type=kind, settled=False, intent="new_site", confidence=0.5,
                    reason=f"needs reading: a {'download' if kind == 'bulk_files' else 'web-service'} host; its front page "
                           f"answers HTTP {st}")
    return v


# ------------------------------------------------------------------ js_app_api
API_HOST = re.compile(r"(^|[.-])api[.-]|^api\.", re.I)
API_PATH = re.compile(r"/(_?api|rest|webapi)(/|$)", re.I)
VERSIONED = re.compile(r"/(_?api|rest)/v?\d", re.I)
ASSET = re.compile(r"\.(png|jpe?g|gif|svg|css|woff2?|ico|js)(\?|$)", re.I)
NON_DATA = re.compile(r"(^|[/_-])(admin\w*|administrator|users?|user_service|accounts?|webuser\w*|profiles?|"
                      r"feature_flag\w*|template_service|app-config|config\w*|settings|announcements?)([/_.-]|$)", re.I)
CRED_PARAM = re.compile(r"^(token|access_token|api_?key|key|apikey|auth\w*|sig|signature|secret|session\w*)$", re.I)
API_TITLE = re.compile(r"\bAPIs?\b|swagger|openapi|\bweb services\b", re.I)
API_URL = re.compile(r"swagger|openapi|/developers?/", re.I)
SEARCH_APP = re.compile(r"\bsearch\b|\bfind\b", re.I)


def _same_host_allowed(ev: dict, url: str, rb: fetch.Robots | None = None) -> bool:
    """robots.txt for an address on the page's own host; another host of the organisation is read when it is fetched."""
    return _host(url) != _host(ev.get("final_url") or ev.get("url")) or (rb or _robots(ev)).can_fetch(url)


def _prefix(path: str) -> str:
    segs = [s for s in (path or "/").split("/") if s]
    return "/" + segs[0].lower() if segs else "/"


def code_api_endpoint(ev: dict) -> str:
    """The data endpoint a JavaScript app's own code names (s2_probe.api_in_code), or "" when none is safe to suggest."""
    eps = list((ev.get("api_in_code") or {}).get("endpoints") or [])
    if _gated(ev) or any(e.get("record") and not _same_host_allowed(ev, e["url"]) for e in eps):
        return ""
    refused = {(_host(r.get("url")), _prefix(urlsplit(r.get("url") or "").path))
               for r in ev.get("requests") or [] if r.get("status") in REFUSED}
    eps.sort(key=lambda e: not e.get("record"))           # record endpoints first, the probe's order inside each group
    for e in eps:
        url, u = e["url"], urlsplit(e["url"])
        if ASSET.search(url) or not _same_host_allowed(ev, url) or NON_DATA.search(u.path or ""):
            continue
        if any(CRED_PARAM.match(k) for k, _ in parse_qsl(u.query, keep_blank_values=True)):
            continue                                       # would need a credential
        if (_host(url), _prefix(u.path)) in refused:
            continue                                       # the probe was already refused there
        host_api, path_api = bool(API_HOST.search(u.hostname or "")), bool(API_PATH.search(u.path or ""))
        if (host_api or path_api) and (host_api or VERSIONED.search(u.path or "") or e.get("record")):
            return url
    return ""


def js_app_api(ev: dict, v: dict) -> dict:
    if v["site_type"] != "js_app" or _gated(ev):
        return v
    url = code_api_endpoint(ev)
    if url:
        return dict(v, site_type="api", search_entry=url, reason=f"needs reading: a JavaScript app whose code names an API ({url[:70]})")
    if any(e.get("record") and not _same_host_allowed(ev, e["url"]) for e in (ev.get("api_in_code") or {}).get("endpoints") or []):
        return v
    p = ev.get("page") or {}
    title, final = p.get("title") or "", ev.get("final_url") or ""
    if ev.get("api_host") or API_TITLE.search(title) or API_URL.search(final):
        why = "an API host or API documentation page"
    elif SEARCH_APP.search(title) and p.get("app_root"):
        why = f"a JavaScript search app ('{title[:50]}')"
    else:
        return v
    return dict(v, site_type="api", reason=f"needs reading: {why}; find the API its code calls")


# ------------------------------------------------------------------ records_link and stub_front_page
LOOK = re.compile(r"\b(search(es)?|look ?ups?|records?|registry|registries|registers|register of|database|lists?|directory)\b", re.I)
SUBJ = re.compile(r"\b(business(es)?|compan(y|ies)|corporations?|entit(y|ies)|licen[cs]ees?|vendors?|"
                  r"contractors?|registrants?|enterprises?|firms?)\b", re.I)
PATH = re.compile(r"(compan(y|ies)|business|entity|corporat\w*|registry)[-_/]?search|search[-_/]?(compan|business|entit|regist)", re.I)
ENT = r"(business(es)?|compan(y|ies)|(business |legal )?entit(y|ies)|corporations?|charit(y|ies)|licen[cs]ees?|registrants?)"
STRONG = re.compile(rf"\b{ENT}\b.{{0,25}}\b(search|look ?up|finder|records|registry|registers?|database|directory|profiles?)\b"
                    rf"|\b(search|look ?up|finder|registry|database|directory)\b.{{0,25}}\b{ENT}\b", re.I)
ACTION = re.compile(r"\bregister (a|an|your|my|new|as|with|for)\b|\bstart (a|your)\b|\bform (a|your)\b|\bfees?\b"
                    r"|\bincentives?\b|\blending\b|\bhow to\b|\bapply\b", re.I)
NOT_STUB = re.compile(
    r"\b(invalid|error|not found|forbidden|denied|unavailable|maintenance|try again|temporarily|coming soon"
    r"|under construction|for sale|parked|no longer|suspended|expired|blocked"
    r"|captcha|robot|human|verif\w*|validation|unusual traffic"
    r"|no se puede|intente|mantenimiento|no disponible|indispon[ií]vel|manuten[cç][aã]o|tente novamente"
    r"|indisponible|r[ée]essayer|nicht verf[üu]gbar|wartung|sp[äa]ter erneut)", re.I)
DEFAULT_PAGE = re.compile(r"welcome to nginx|apache2? .*default page|it works!|iis windows server|test page for", re.I)
URL_IN_TEXT = re.compile(r"https?://([a-z0-9.-]+)", re.I)


def open_page(ev: dict) -> bool:
    """A plain 200 HTML page on the site itself that robots.txt allows, with no gate of any kind."""
    a, rb = ev["answer"], ev.get("robots") or {}
    if a.get("status") != 200 or a.get("kind") != "html" or a.get("other_site"):
        return False
    if rb.get("refused") or not (rb.get("start_allowed") and rb.get("final_allowed")) or _gated(ev):
        return False
    return not any(f.get("password") or f.get("captcha") for f in ev.get("forms") or [])


def records_link(ev: dict) -> dict | None:
    site, rb = _org(_host(ev.get("final_url") or ev.get("url"))), _robots(ev)
    for link in ev.get("links") or []:
        href, text = link.get("href") or "", (link.get("text") or "")[:80]
        path = urlsplit(href).path
        if ACTION.search(text) or not ((LOOK.search(text) and SUBJ.search(text)) or STRONG.search(text) or PATH.search(path)):
            continue
        if site and _org(_host(href)) == site and _same_host_allowed(ev, href, rb) and not s2_probe.LOGIN_PATH.search(path):
            return link
    return None


def stub(ev: dict) -> str:
    a, p = ev["answer"], ev.get("page") or {}
    title, size = p.get("title") or "", a.get("bytes") or 0
    if not 40 <= size < 2000 or ev.get("forms"):
        return ""
    if (p.get("text_chars") or 0) >= 200 and not DEFAULT_PAGE.search(title):
        return ""
    text = title + " " + (p.get("text") or "")
    here = _org(_host(ev.get("final_url") or ev.get("url")))
    if NOT_STUB.search(text) or any(_org(m) != here for m in URL_IN_TEXT.findall(text)):
        return ""                                          # an error/maintenance/bot page, or a move to another site
    return f"{size} bytes, {p.get('text_chars')} characters of text"


def no_search_fallback(ev: dict, v: dict) -> dict:
    if v["site_type"] != "no_company_search" or v.get("settled") or not open_page(ev):
        return v
    link = records_link(ev)
    sl = ev.get("search_link") or {}
    if link and sl.get("url") == link["href"]:            # the probe opened it (s2_probe.check_search_link)
        if sl["blocked"]:
            return dict(v, site_type="blocked", blocked_reason=sl["blocked"], confidence=0.8,
                        reason=f"the company-search link ({link['href'][:60]}) answers with {sl['blocked']} ({sl['why'][:50]})")
        if sl.get("forms"):
            f = sl["forms"][0]
            return dict(v, site_type="search_post" if f["method"] == "post" else "search_get", search_entry=f["action"],
                        confidence=0.7, reason=f"needs reading: the company-search page ({link['href'][:60]}) has a search form")
        if not sl.get("ok"):
            return v                                       # opened, but no clean answer: no guess from it
    elif sl.get("blocked") or (sl and not sl.get("ok")):
        return v                                           # the probe's link was refused or failed: no other link is guessed
    if link:
        return dict(v, site_type="search_get", search_entry=link["href"],
                    reason=f"needs reading: a link to a company/records search ('{(link.get('text') or '')[:40]}')")
    hop = ev["answer"].get("hop") or {}
    if hop.get("refused"):
        return dict(v, site_type="blocked", blocked_reason="robots" if hop["error"].startswith("robots.txt") else "refused",
                    confidence=0.8, reason=f"the front page is a stub; where it points ({hop['to'][:60]}) refuses scripts "
                                           f"({hop['error'][:40] or 'HTTP ' + str(hop['status'])})")
    why = "" if hop else stub(ev)                          # a stub we followed and that did not answer is not guessed at
    if why:
        first = (ev.get("host") or "").split(".")[0].lower()
        kind = ("api" if first.startswith("api") or first.endswith("-api") else
                "bulk_files" if first.startswith(("download", "files", "bulk")) else "search_get")
        return dict(v, site_type=kind, confidence=0.4,
                    reason=f"needs reading: the front page is a stub ({why}); the application is at a deeper path")
    return v


# ------------------------------------------------------------------ toward park
NON_LIVE = re.compile(r"(^|\.)(demo|sandbox|staging|stage|test|trial|preview)\.", re.I)
ACADEMIC = re.compile(r"\.edu$|\.edu\.[a-z]{2}$|\.ac\.[a-z]{2}$", re.I)
PORTAL_LINK = re.compile(r"\bopen ?data\b|\bdata ?portal\b|\bdata catalog(ue)?\b", re.I)
HELP_ACTION = re.compile(r"/hc/|/faqs?(/|$)|/help(center|centre)?/|/knowledge-?base|/kb/|/support/search", re.I)
HELP_FIELD = re.compile(r"\b(faqs?|help (articles?|cent(er|re))|knowledge ?base|support articles?)\b", re.I)
GOV_WORDS = re.compile(r"\b(government|gobierno|gouvernement|governo|regierung|official (website|site)|ministry|ministerio|minist[eè]re|"
                       r"department|departamento|agency|agencies|secretary|secretar[ií]a|county|city of|state of|municipal|ayuntamiento|"
                       r"council|commission|federal|military|army|navy|air force)\b", re.I)
RECORDS_TITLE = re.compile(r"\b(lobby\w*|disclos\w*|contract\w*|procure\w*|award\w*|bid\w*|tender\w*|registr\w*|register|"
                           r"licen[cs]\w*|permit\w*|filing\w*|search|lookup|database|records?|clerk|ethics|business(es)?|"
                           r"corporat\w*|compan(y|ies)|invest\w*|grants?|data)\b", re.I)
AGENCY_TITLE = re.compile(r"\b(department|dept|board|commission|secretary|office|division|agency|bureau|authority|"
                          r"court|lottery|gaming|ministry|administration|council)\b", re.I)
PORTAL_TITLE = re.compile(r"official (web ?site|portal) (of|for) (the )?state of\b|official website of [a-z .'-]{2,30} state( government)?\b"
                          r"|official state (of [a-z .'-]{2,30} )?web ?site|\bstate government\b[^|]{0,10}[-|][^|]{0,10}portal"
                          r"|official platform of the [a-z .'-]{2,30} government", re.I)
STATE_BANNER = re.compile(r"official (web ?site|web site|site|portal) (of|for) (the )?(state|commonwealth) of\b"
                          r"|[a-z]'s official (web ?site|web site|portal)\b|official website of the [a-z .'-]{2,30} state government"
                          r"|official state (of [a-z .'-]{2,30} )?(government )?web ?site", re.I)
OPEN_DATA_TITLE = re.compile(r"\b(open ?data|data portal|datos|donn[ée]es)\b|^data\.|[\s|:-]data\.", re.I)
PORTAL_AGENCY = re.compile(r"\b(department|dept\.?|secretary of state|ministry|commission|agency|bureau|division|board|"
                           r"court|courts|judicial|registry|registrar|lottery|gaming|revenue|treasury|labor|labour|workforce|"
                           r"university|college|county|city of)\b", re.I)
GOV_SLD = {"gov", "gob", "gouv", "govt", "go", "state", "gv"}
SEP = r"(?=\s*(?:$|[-|:–—]))"
BRANCH = r"(?:army|navy|air force|marine corps|coast guard|space force)"
INSTITUTION_TITLE = re.compile(r"\bcongress(?:wo)?man\b|\bcongressional district\b|\bsenator\b|\bhouse of representatives\b"
                               r"|\b(?:house|senate) committee\b|\bcommittee on\b|\blegislature\b"
                               r"|official home page of the (?:u\.?s\.? |united states )?" + BRANCH + SEP +
                               r"|\bunited states " + BRANCH + SEP + r"|\bnews(?:room)?\s*$", re.I)
RECORDS_WORDS = re.compile(r"lobby|disclos|regist|filing|contract|procure|permit|licen[cs]|award|grant|records?\b|\bdata\b|database"
                           r"|search\s+(?:for|by)", re.I)
ACCOUNT = re.compile(r"\bregister (for|to (get|obtain|receive)) (an? )?account\b", re.I)
KEY_WORDS = re.compile(r"api[ _-]?key|apikey|subscription[ -]key|access[ _-]token|client[ _-](id|secret)", re.I)
ACCOUNT_LINK = re.compile(r"/(log-?in|sign-?in|logon|register-account|registration|account)\b", re.I)


def park_rules(ev: dict, v: dict) -> dict:
    t, settled = v["site_type"], v.get("settled")
    if settled:
        return v
    p = ev.get("page") or {}
    title = p.get("title") or ""
    host = (ev.get("host") or "").lower()
    if t.startswith("platform_"):                          # the first pass leaves a platform unsettled off government domains
        if NON_LIVE.search(host):
            return dict(v, site_type="not_government", reason="a platform answered, but the host is a vendor demo/test instance")
        if ACADEMIC.search(host):
            return dict(v, site_type="not_government", reason="a platform answered, but the host is an academic domain")
        return v
    if t not in SPEC:
        return v
    if t == "bulk_files" and "links about data" in v.get("reason", ""):
        here = _bare(ev.get("final_url") or ev.get("url"))
        data = [x for x in ev.get("links") or [] if "data" in x["kinds"]]
        if data and all(_bare(x["href"]) and _bare(x["href"]) != here for x in data) and any(PORTAL_LINK.search(x["text"]) for x in data):
            return dict(v, site_type="no_company_search",
                        reason="the only data links lead to a separate open-data portal on another host: add that portal instead")
    sl = ev.get("search_link") or {}
    if sl.get("blocked") and t in ("search_get", "search_post"):    # the records search itself is gated
        return dict(v, site_type="blocked", blocked_reason=sl["blocked"], confidence=0.8,
                    reason=f"the company-search link ({sl['url'][:60]}) answers with {sl['blocked']} ({(sl.get('why') or '')[:50]})")
    if t in ("search_get", "search_post"):
        sf = [f for f in ev.get("forms") or [] if f["search_like"] and not f["password"]]
        if sf and all(HELP_ACTION.search(f["action"]) or any(HELP_FIELD.search(x) for x in f["fields"]) for f in sf):
            return dict(v, site_type="no_company_search", reason="the only search form searches help/FAQ articles")
        if not ev.get("gov_domain") and (any(f["password"] for f in ev.get("forms") or []) or (ev.get("markers") or {}).get("login_form")):
            blob = " ".join([title, p.get("description") or "", p.get("text") or ""] + list(p.get("headings") or []))
            if not GOV_WORDS.search(blob):
                return dict(v, site_type="not_government", reason="no government owner shown, no government wording, and the site runs user accounts")
    if not RECORDS_TITLE.search(title):
        if not AGENCY_TITLE.search(title) and not OPEN_DATA_TITLE.search(title) and not PORTAL_AGENCY.search(title):
            head = " ".join([title, p.get("description") or "", (p.get("text") or "")[:1500]])
            hosts = {h for h in (_bare("https://" + host), _bare(ev.get("url"))) if h}
            own = any((len(h.split(".")) == 2 or (len(h.split(".")) == 3 and h.split(".")[1] in GOV_SLD))
                      and re.search(r"(^|[^a-z0-9.-])" + re.escape(h) + r"($|[^a-z0-9-])", title.lower()) for h in hosts)
            if PORTAL_TITLE.search(title) or (own and STATE_BANNER.search(head)):
                return dict(v, site_type="no_company_search",
                            reason="a state/national front portal (title/banner): a gateway to agencies, add the agency site instead")
        if INSTITUTION_TITLE.search(title.strip()) and not RECORDS_WORDS.search(title + " " + (p.get("description") or "")):
            return dict(v, site_type="no_company_search",
                        reason="the page is a legislator/committee, armed-forces or newsroom home page: no company records")
    if t == "api" and (ev.get("markers") or {}).get("needs_key"):
        text = p.get("text") or ""
        if ACCOUNT.search(text) and not KEY_WORDS.search(text) and any(ACCOUNT_LINK.search(x.get("href") or "") for x in ev.get("links") or []):
            return dict(v, site_type="blocked", blocked_reason="login",
                        reason="the page asks visitors to register for an account to use it, and links to a login/registration page")
    return v


def refine(ev: dict, v: dict) -> dict:
    v = dict(v)
    for step in (dead_service_host, js_app_api, no_search_fallback, park_rules):
        v = step(ev, v)
    return v

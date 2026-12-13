"""Step 2a: look at the site (PLAN.md section 4). Code only; five to nine requests per link.

Collects what the classifier needs: the answer to the link (status, redirects, type), robots.txt, the page (title,
generator, headings, a slice of its visible text), its forms, links that look like API docs, data files or a search,
the answers of known platform APIs (Socrata, CKAN, Opendatasoft, Legistar), API addresses written in the page's own
code and scripts (api_in_code: found, never guessed and never called), and markers of bot checks, logins, paywalls,
API keys and JavaScript-only pages. for_model() is the part a model sees (about 2-3k tokens).
"""
from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from itertools import chain
from urllib.parse import parse_qsl, urljoin, urlsplit

from .. import core, fetch

PLATFORMS = {   # name: (path on the site, test of the JSON answer, what to note)
    "socrata": ("/api/catalog/v1?domains={host}&search_context={host}&limit=1",
                lambda j: isinstance(j, dict) and "results" in j and "resultSetSize" in j,
                lambda j: f"Socrata catalog, {j.get('resultSetSize')} data sets"),
    "ckan": ("/api/3/action/status_show",
             lambda j: isinstance(j, dict) and j.get("success") is True and isinstance(j.get("result"), dict)
             and "ckan_version" in j["result"],
             lambda j: f"CKAN {j['result'].get('ckan_version')}"),
    "ods": ("/api/explore/v2.1/catalog/datasets?limit=1",
            lambda j: isinstance(j, dict) and "total_count" in j and "results" in j,
            lambda j: f"Opendatasoft catalog, {j.get('total_count')} data sets"),
}
GOV_HOST = re.compile(r"(^|\.)(gov|mil)$|(^|\.)(gov|mil|gob|gouv|govt|go|gv|gub|gc)\.[a-z]{2}$|(^|\.)(canada\.ca|europa\.eu|"
                      r"admin\.ch|bund\.de|overheid\.nl|belgium\.be|gov\.wales|gov\.scot)$|\.[a-z]{2}\.us$|\.fed\.us$")
CHALLENGE = [(re.compile(p, re.I | re.S), label) for p, label in (
    (r"<title>\s*just a moment|_cf_chl_opt|cf-browser-verification|attention required! \| cloudflare|cf-error-details", "Cloudflare check"),
    (r"incapsula incident id|_incapsula_resource|request unsuccessful\. incapsula", "Imperva (Incapsula) check"),
    (r"px-captcha|perimeterx|press (&amp;|&) hold", "PerimeterX check"),
    (r"captcha-delivery\.com|datadome", "DataDome check"),
    (r"the requested url was rejected\. please consult with your administrator", "F5 firewall refusal"),
    (r"you don.t have permission to access .{0,200}reference ?#|errors\.edgesuite\.net", "Akamai refusal"),
    (r"awswaf|aws-waf-token", "AWS WAF check"),
    (r"sucuri website firewall|access denied - sucuri", "Sucuri firewall"),
    (r"ddos-guard", "DDoS-Guard check"),
    (r"verify (that )?you are (a )?human|are you a robot|unusual traffic from your (computer|network)|"
     r"bot (detection|protection) (is|has)", "bot check"),
)]
CAPTCHA_WIDGET = re.compile(r"g-recaptcha|grecaptcha|recaptcha/api|hcaptcha|h-captcha|cf-turnstile|turnstile/v0|captcha", re.I)
LOGIN_PATH = re.compile(r"/(log-?in|sign-?in|logon|auth|sso|adfs|oauth2?|idp|saml|account/login|users?/sign_in)\b", re.I)
LOGIN_WORD = re.compile(r"\b(log ?in|sign ?in|logon|single sign-on)\b", re.I)
PAYWALL = re.compile(r"\b(subscription (is )?required|subscribe to (access|view|search)|pay[- ]per[- ](search|view)|"
                     r"fees? (apply|of \$?\d)|per (search|record|document) fee|purchase (a |the )?(report|record|copy|"
                     r"certificate)s?|add to (cart|basket)|credit card|paid (service|access|subscription))\b", re.I)
NEEDS_KEY = re.compile(r"\b(api[ _-]?key|apikey|subscription[ -]key|access[ _-]token|client[ _-](id|secret)|register "
                       r"(for|to (get|obtain|receive)) (an? )?(api|key|token|account)|ocp-apim-subscription-key|x-api-key)\b", re.I)
NOSCRIPT_JS = re.compile(r"(enable|turn on|requires?|need) (your )?javascript|javascript (is )?(disabled|required|must be enabled)", re.I)
SEARCH_FIELD = re.compile(r"^(q|qs|query|search\w*|keywords?|terms?|text|s|k|kw|name|company|entity\w*|business\w*|"
                          r"org\w*name|vendor|supplier|recipient|lookup|find)$|search|query|keyword", re.I)
SEARCH_ACTION = re.compile(r"search|lookup|look-up|find|results|query|browse", re.I)
CONTACT_FIELD = re.compile(r"e-?mail|message|comment|phone|subject|feedback", re.I)
LINK_KINDS = (
    ("api", 3, re.compile(r"\b(apis?|developers?|web ?services?|swagger|openapi|graphql|soap|wsdl|endpoints?|data feeds?)\b|"
                          r"/api(/|$|\?)|swagger|openapi|\.wsdl\b", re.I)),
    ("data", 2, re.compile(r"\b(open ?data|data ?sets?|downloads?|bulk|data files?|raw data|data catalog(ue)?|export)\b|"
                           r"\.(csv|xlsx?|zip|json|xml)(\?|#|$)", re.I)),
    ("search", 1, re.compile(r"\b(search|look ?up|find|query|registers?|registry|database|directory|records|verification|"
                             r"verify|licen[cs]e[es]?|permits?|entit(y|ies)|compan(y|ies)|business(es)?|vendors?|"
                             r"suppliers?|contractors?|recipients?|awards?|contracts?|grants?|filings?|cases?)\b", re.I)),
    ("terms", 0.5, re.compile(r"\b(terms( of (use|service))?|conditions of use|disclaimer|legal notice|copyright|"
                              r"acceptable use)\b", re.I)),
)
FILE_EXT = re.compile(r"\.(csv|xlsx?|zip|json|xml|pdf)(\?|#|$)", re.I)
VERSION = 8          # bump when the evidence changes: the bake-off probes again when a saved file has another version
API_HOST = re.compile(r"^apis?([.-]|$)|\.apis?\.", re.I)
FILE_KINDS = ("pdf", "document", "csv", "spreadsheet", "zip")
REFUSING = (401, 403, 407, 429, 451)

# api_in_code: which of the page's scripts to read. Libraries, frameworks and trackers hold no address of this site;
# names are matched as whole words, so a random hash in a file name never looks like one.
LIBRARY_JS = re.compile(
    r"(^|[/._~-])(jquery|bootstrap|modernizr|polyfills?|analytics|gtag|gtm|googletag|tagmanager|siteimprove\w*|hotjar|"
    r"newrelic|nr-loader|recaptcha|hcaptcha|captcha|turnstile|font-?awesome|lodash|underscore|moment|popper|slick|swiper|"
    r"owl|carousel|fancybox|lightbox|select2|datatables|leaflet|mapbox(-gl)?|esri|arcgis|openlayers|ol|highcharts|chart|"
    r"plotly|d3|tinymce|ckeditor|webfont(loader)?|cookies?|consent|onetrust|otsdkstub|translate|addthis|sharethis|"
    r"youtube|vimeo|twitter|facebook|linkedin|vendors?|framework|webpack|runtime|react-dom|react|vue|angular|zone|"
    r"core-js|regenerator|sentry|datadog|dynatrace|clarity|matomo|piwik|adobe|launch|satellite|qualtrics|foresee|"
    r"medallia|zendesk|intercom|livechat|uswds|(universal-)?federated-analytics(-min)?)([/._~-]|$)|"
    r"/(vendors?|libs?|libraries|node_modules|bower_components|contrib|wp-includes)/|/core/(misc|assets)/|\.axd$", re.I)
APP_JS = re.compile(r"(^|[._~-])(main|app|index|bundle|application|site|custom|scripts?|config|env|settings|api|search|"
                    r"page)([._~-]|$)", re.I)
# api_in_code: what counts as an address. Quoted literals only: a call (fetch, axios, jQuery, XMLHttpRequest, Angular
# http), a setting (apiUrl: "...", data-search-url="..."), or a plain string that looks like an API.
_Q = r"""(?P<q>["'`])"""
_LIT = r"""(?P<u>[^"'`\s<>\\]{1,300})(?P=q)"""
CALL = re.compile(r"""(?:(?:\bfetch|\baxios(?:\.(?P<m1>get|post|put|patch|delete))?|\$\.(?:ajax|getJSON|get|post)|"""
                  r"""(?:\$http|\bhttp|\bhttpClient)\.(?P<m3>get|post|put|patch|delete))\s*\(\s*"""
                  r"""|\.open\(\s*["'](?P<m2>(?i:get|post|put|patch|delete))["']\s*,\s*"""
                  r"""|(?:\$\.ajax|\baxios(?:\.request)?)\(\s*\{[^{}]{0,300}?\burl["']?\s*:\s*)""" + _Q + _LIT)
CONFIG = re.compile(r"""(?P<k>[\w$-]{0,30}(?i:url|uri|endpoint|api|base|root|host|service|graphql|rest)[\w$-]{0,30})"""
                    r"""["']?\s*[:=]\s*""" + _Q + r"""(?P<u>(?:https?:)?/[^"'`\s<>\\]{0,300})(?P=q)""")
STRING = re.compile(_Q + r"""(?P<u>(?:https?:)?//[^"'`\s<>\\/]{3,100}(?:/[^"'`\s<>\\]{0,300})?|/[^"'`\s<>\\/][^"'`\s<>\\]{0,300})"""
                    r"""(?P=q)""")
CONFIG_KEY = re.compile(r"api|endpoint|service|graphql|rest", re.I)
API_PATH = re.compile(r"(^|/)(api|apis|rest|restapi|graphql|gql|odata|webservices?|ws|_api|_vti_bin)(/|$|\.)|/v\d{1,2}(\.\d)?/|"
                      r"\.(svc|asmx)(/|$)|wsdl|/rest/services|/(map|feature|image)server(/|$)|swagger|openapi|api-docs|"
                      r"/resource/[a-z0-9]{4}-[a-z0-9]{4}", re.I)
SERVER_EXT = re.compile(r"\.(ashx|asmx|aspx|php|jsp|cfm|do|svc)(/|$)", re.I)
STATIC = re.compile(r"\.(m?js|cjs|css|map|png|jpe?g|gif|svg|ico|webp|avif|bmp|woff2?|ttf|eot|otf|mp[34]|webm|ogg|wav|pdf|"
                    r"docx?|xlsx?|pptx?|zip|txt|html?|md|vue|tsx?|jsx|scss|less)$", re.I)
NOISE = re.compile(r"(^|/)(wp-json|jsonapi|oembed|wp-admin|admin-ajax\.php|xmlrpc\.php|_next|__nextjs\w*|_nuxt|sockjs\w*|"
                   r"socket\.io|signalr|collect|beacon|telemetry|analytics|tracking|track|metrics|rum|logs?|logging|"
                   r"errors?|csp-report|report-client-error|client-errors?|sentry|heartbeat|health(check)?|ping|"
                   r"keep-?alive|sessions?|oauth2?|openid|tokens?|log-?in|log-?out|sign-?in|sign-?out|sign-?up|auth|"
                   r"authorize|authenticate|saml|sso|captcha|recaptcha|consent|cookies?|feature-?flags?|flags|translate|"
                   r"translations?|i18n|locales?|lang|config|settings|manifest|env|feedback|survey|subscribe|newsletter|"
                   r"contact|share|likes?|comments?|cart|checkout|payment|me|profile|notifications?|alerts?|menus?|"
                   r"navigation|nav|breadcrumbs?|banners?|weather|cdn-cgi)(/|\.|$)", re.I)
RECORD = re.compile(r"search|query|find|lookup|entit|business|compan|organi[sz]|vendor|supplier|contractor|licen[cs]|"
                    r"permit|contract|award|grant|filing|case|record|regist|director|provider|facilit|inspection|"
                    r"violation|enforcement|sanction|debar|employer|corporat|firm|charit|tender|procure|bid|spend|expend",
                    re.I)
KINDS = (("openapi", re.compile(r"swagger|openapi|api-docs", re.I)), ("graphql", re.compile(r"graphql|(^|/)gql(/|$)", re.I)),
         ("arcgis", re.compile(r"/rest/services|/(map|feature|image)server(/|$)", re.I)),
         ("odata", re.compile(r"odata|\.svc(/|$)", re.I)), ("soap", re.compile(r"\.asmx|wsdl", re.I)))
OPENAPI_DOC = re.compile(r"(swagger|openapi|api-docs)[^/]*\.(json|ya?ml)$|/(v\d/)?api-docs/?$", re.I)
GQL_HINT = re.compile(r"graphql|\bgql`|__typename", re.I)
GQL_OP = re.compile(r"\b(query|mutation)\s+([A-Za-z_]\w{2,60})\s*[({]")
GQL_AST = re.compile(r"""operation["']?\s*:\s*["'](query|mutation)["']\s*,\s*["']?name["']?\s*:\s*\{\s*["']?kind["']?\s*:\s*"""
                     r"""["']Name["']\s*,\s*["']?value["']?\s*:\s*["'](\w{3,60})["']""")
TEMPLATE = re.compile(r"\$\{[^}]{0,80}\}")
TOKEN_SEGMENT = re.compile(r"(?<=/)(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{20,}(?=/|$)")
HOW = {"call": 3, "config": 2, "string": 1}
MAX_CODE = 300_000        # characters of inline code kept from a page


def _join(base: str, href: str) -> str:
    try:
        return urljoin(base, href).split("#")[0]
    except ValueError:
        return ""


class _Page(HTMLParser):
    SKIP = {"script", "style", "template", "svg"}
    ROOT_IDS = {"root", "app", "__next", "__nuxt", "q-app", "react-root", "main-app", "app-root"}

    INLINE_TYPES = {"", "text/javascript", "application/javascript", "module", "text/babel", "text/jsx",
                    "application/json", "application/ld+json", "importmap", "speculationrules"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = self.lang = ""
        self.meta, self.links, self.forms, self.headings, self.text, self.noscript, self.iframes = {}, [], [], [], [], [], []
        self.script_srcs, self.inline, self._inline_chars = [], [], 0
        self.scripts = self.chars = self.loose_search = 0
        self.app_root = False
        self.refresh = ""
        self._skip, self._title, self._nos, self._script = 0, False, False, False
        self._a = self._h = self._form = None

    def handle_starttag(self, tag, attrs):
        if tag == "script":                             # kept out of page text, but its src and inline body are read
            self.scripts += 1
            a = {k.lower(): (v or "") for k, v in attrs}
            src = a.get("src", "").strip()
            if src:
                self.script_srcs.append(src)
            elif a.get("type", "").lower() in self.INLINE_TYPES:
                self._script = True
            self._skip += 1
            return
        if tag in self.SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        if a.get("id", "").lower() in self.ROOT_IDS or tag in ("app-root", "my-app") or "ng-version" in a or "data-reactroot" in a:
            self.app_root = True
        if tag == "html":
            self.lang = a.get("lang", "")[:12]
        elif tag == "title":
            self._title = True
        elif tag == "noscript":
            self._nos = True
        elif tag == "meta":
            if a.get("http-equiv", "").lower() == "refresh":
                self.refresh = a.get("content", "")[:300]
            k = (a.get("name") or a.get("property") or "").lower()
            if k:
                self.meta[k] = a.get("content", "")[:300]
        elif tag == "a":
            href = a.get("href", "").strip()
            self._a = [href, [a.get("aria-label") or a.get("title") or ""]] if href else None
        elif tag in ("h1", "h2"):
            self._h = []
        elif tag == "form":
            self._form = {"action": a.get("action", ""), "method": (a.get("method") or "get").lower()[:6], "fields": [],
                          "captcha": False, "tag": f"{a.get('id', '')} {a.get('class', '')} {a.get('role', '')}".strip()[:80]}
            self.forms.append(self._form)
        elif tag in ("input", "select", "textarea"):
            typ = (a.get("type") or "text").lower() if tag == "input" else tag
            name = a.get("name") or a.get("id") or ""
            hint = (a.get("placeholder") or a.get("aria-label") or a.get("title") or "")[:40]
            if self._form is not None:
                self._form["fields"].append({"name": name[:40], "type": typ[:12], "hint": hint})
            elif typ not in ("hidden", "submit", "button") and (typ == "search" or SEARCH_FIELD.search(name) or "search" in hint.lower()):
                self.loose_search += 1
        elif tag == "iframe" and a.get("src"):
            self.iframes.append(a["src"][:200])
        if self._form is not None and (re.search(r"g-recaptcha|h-captcha|cf-turnstile", a.get("class", "")) or "data-sitekey" in a):
            self._form["captcha"] = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._skip = max(0, self._skip - 1)
            self._script = False
            return
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "title":
            self._title = False
        elif tag == "noscript":
            self._nos = False
        elif tag == "a" and self._a is not None:
            self.links.append((self._a[0], " ".join(x for x in self._a[1] if x)[:100]))
            self._a = None
        elif tag in ("h1", "h2") and self._h is not None:
            t = " ".join(self._h)
            if t:
                self.headings.append(t[:100])
            self._h = None
        elif tag == "form":
            self._form = None

    def handle_data(self, data):
        if self._script:
            if self._inline_chars < MAX_CODE:
                self.inline.append(data)
                self._inline_chars += len(data)
            return
        if self._skip:
            return
        d = " ".join(data.split())
        if not d:
            return
        if self._title:
            self.title += " " + d
            return
        if self._nos:
            self.noscript.append(d)
            return
        self.chars += len(d) + 1
        if self.chars < 20000:
            self.text.append(d)
        if self._a is not None:
            self._a[1].append(d)
        if self._h is not None:
            self._h.append(d)


def parse_html(text: str, base: str) -> dict:
    p = _Page()
    try:
        p.feed(text[:2_000_000])
        p.close()
    except Exception:  # noqa: BLE001  a broken page: keep what was read
        pass
    return {"base": base, "title": " ".join(p.title.split()), "lang": p.lang, "meta": p.meta,
            "links": [(_join(base, h), t) for h, t in p.links if not h.lower().startswith(("javascript:", "mailto:", "tel:", "data:", "#"))],
            "forms": [{**f, "action": _join(base, f["action"] or base)} for f in p.forms],
            "headings": p.headings, "text": " ".join(p.text), "text_chars": p.chars, "scripts": p.scripts,
            "app_root": p.app_root, "noscript": " ".join(p.noscript), "iframes": [_join(base, s) for s in p.iframes],
            "loose_search": p.loose_search, "refresh": p.refresh,
            "script_srcs": [_join(base, s) for s in p.script_srcs if not s.lower().startswith(("data:", "blob:", "javascript:"))],
            "inline": "".join(p.inline)[:MAX_CODE]}


def _snippet(text: str, m: re.Match) -> str:
    return " ".join(text[max(0, m.start() - 60): m.end() + 60].split())[:150]


def markers(a: fetch.Answer, page: dict, url: str) -> dict:
    raw = a.text[:500_000].lower() if a.body and a.kind in ("html", "text", "xml", "other") else ""
    chars = page.get("text_chars", 0)
    m = dict.fromkeys(("challenge", "captcha_widget", "login_form", "login_wall", "js_app", "paywall", "needs_key"), "")
    for rx, label in CHALLENGE:                 # a challenge page: the pattern, and an error status or a near-empty page
        if rx.search(raw) and (a.status in (202, 403, 405, 429, 503) or chars < 1500):
            m["challenge"] = label
            break
    w = CAPTCHA_WIDGET.search(raw)
    if w:
        m["captcha_widget"] = "on a form" if any(f["captcha"] for f in page.get("forms", [])) else f"'{w.group(0)}' in the page"
    pw = [f for f in page.get("forms", []) if any(x["type"] == "password" for x in f["fields"])]
    if pw:
        m["login_form"] = "a form with a password field"
    to_login = bool(LOGIN_PATH.search(urlsplit(a.final_url or url).path)) and not LOGIN_PATH.search(urlsplit(url).path)
    if to_login or (pw and chars < 800) or (pw and LOGIN_WORD.search(page.get("title", ""))):
        m["login_wall"] = "the link leads to a login page" if to_login else "the page is a login form"
    if a.kind == "html":
        ns = NOSCRIPT_JS.search(page.get("noscript", ""))
        if (chars < 300 and (page.get("scripts", 0) >= 2 or page.get("app_root"))) or (ns and chars < 1000):
            m["js_app"] = (f"{chars} characters of text, {page.get('scripts', 0)} scripts" + (", an app root" if page.get("app_root") else "")
                           + (", noscript asks for JavaScript" if ns else ""))
    text = page.get("text", "")
    for key, rx in (("paywall", PAYWALL), ("needs_key", NEEDS_KEY)):
        hit = rx.search(text)
        if hit:
            m[key] = _snippet(text, hit)
    return m


def forms_summary(page: dict, ps: dict) -> list:
    out = []
    for f in page.get("forms", []):
        fields = [x for x in f["fields"] if x["type"] not in ("hidden", "submit", "button", "image", "reset")]
        contact = any(x["type"] in ("email", "textarea") or CONTACT_FIELD.search(x["name"]) for x in fields)
        search = (any(x["type"] == "search" or SEARCH_FIELD.search(x["name"]) or "search" in x["hint"].lower() for x in fields)
                  or bool(SEARCH_ACTION.search(urlsplit(f["action"]).path)) or "search" in f["tag"].lower())
        out.append({"action": f["action"][:160], "method": f["method"], "search_like": bool(search and not contact),
                    "password": any(x["type"] == "password" for x in fields), "captcha": f["captcha"],
                    "hidden": sum(1 for x in f["fields"] if x["type"] == "hidden"),
                    "fields": [f"{x['name'] or '?'}:{x['type']}" + (f" ({x['hint']})" if x["hint"] else "") for x in fields[:8]]})
    out.sort(key=lambda f: (not f["search_like"], not f["password"]))
    return out[:ps["max_forms"]]


def links_summary(page: dict, ps: dict) -> tuple[list, dict]:
    files, seen, scored = Counter(), set(), []
    for i, (url, text) in enumerate(page.get("links", [])):
        if not url:
            continue
        m = FILE_EXT.search(url)
        if m:
            ext = m.group(1).lower()
            files["xlsx" if ext.startswith("xls") else ext] += 1
        if url in seen:
            continue
        seen.add(url)
        hay = f"{text} {urlsplit(url).path}"
        kinds = [(k, w) for k, w, rx in LINK_KINDS if rx.search(hay)]
        if kinds:
            scored.append((-max(w for _, w in kinds), i, {"text": text[:60], "href": url[:160], "kinds": [k for k, _ in kinds]}))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in scored[:ps["max_links"]]], dict(files)


def _candidate(raw: str, base: str, scope: fetch.Scope, how: str, method: str) -> dict | None:
    """One quoted literal from the code -> an endpoint candidate on this site, or None. Never fetched."""
    raw = raw.strip()
    if not raw or raw.startswith(("#", "data:", "blob:", "mailto:", "tel:", "javascript:")):
        return None
    had_template = bool(TEMPLATE.search(raw) or "{" in raw)
    try:
        u = urljoin(base, raw).split("#")[0]
    except ValueError:
        return None
    s = urlsplit(u)
    if s.scheme not in ("http", "https") or not s.hostname or not scope.allows(u):   # this organisation's own API only
        return None
    path = s.path or "/"
    if STATIC.search(path) or NOISE.search(path):
        return None
    full = path + (("?" + s.query) if s.query else "")
    api_ish = bool(API_PATH.search(full) or SERVER_EXT.search(path))
    kind = next((k for k, rx in KINDS if rx.search(full)), "")
    if how == "string" and not (api_ish or kind):          # a bare string must itself look like an API
        return None
    folded = TOKEN_SEGMENT.sub(":id", path)
    folded = re.sub(r"\$\{[^}]{0,80}\}|\{[\w.]{1,40}\}|:[A-Za-z]\w*", ":id", folded)
    return {"key": (s.hostname + folded.rstrip("/")).lower(), "url": TEMPLATE.sub(":id", u)[:160], "how": how,
            "method": method, "kind": kind, "record": bool(RECORD.search(full)), "api_ish": api_ish,
            "template": had_template, "query": sorted({k for k, _ in parse_qsl(s.query)})[:8]}


def _scan_code(code: str, base: str, scope: fetch.Scope, out: dict) -> None:
    """Find API addresses written in one blob of the site's code (inline or a fetched script). Fills `out` in place."""
    for how, rx in (("call", CALL), ("config", CONFIG), ("string", STRING)):
        for m in rx.finditer(code):
            g = m.groupdict()
            if how == "config" and not CONFIG_KEY.search(g.get("k") or "") \
                    and not (API_PATH.search(g["u"]) or SERVER_EXT.search(g["u"])):
                continue                                   # a url/base key whose value is not API-like: skip
            cand = _candidate(g["u"], base, scope, how, (g.get("m1") or g.get("m2") or g.get("m3") or "").upper())
            if cand:
                old = out["eps"].get(cand["key"])
                if old is None or HOW[cand["how"]] > HOW[old["how"]]:
                    out["eps"][cand["key"]] = cand
    if GQL_HINT.search(code):
        out["gql"].update(n for _, n in chain(GQL_OP.findall(code), GQL_AST.findall(code)) if len(n) >= 3)


def _own_scripts(page: dict, scope: fetch.Scope, limit: int) -> list:
    """The site's own scripts worth reading: same organisation, not a known library; app-like names first."""
    seen, out = set(), []
    for u in page.get("script_srcs", []):
        if u and u not in seen and scope.allows(u) and not LIBRARY_JS.search(u):
            seen.add(u)
            out.append(u)
    out.sort(key=lambda u: (not APP_JS.search(urlsplit(u).path.rsplit("/", 1)[-1]), len(u)))
    return out[:limit]


def _api_summary(out: dict, ps: dict) -> dict:
    eps = sorted(out["eps"].values(), key=lambda c: (-HOW[c["how"]], not c["record"], not c["api_ish"], len(c["url"])))
    top = eps[: ps.get("max_code_endpoints", 10)]
    return {"endpoints": [{k: c[k] for k in ("url", "how", "method", "kind", "record", "query") if c.get(k)} for c in top],
            "count": len(eps), "record_count": sum(c["record"] for c in eps), "kinds": sorted({c["kind"] for c in eps if c["kind"]}),
            "graphql_ops": sorted(out["gql"])[:12], "graphql_endpoint": next((c["url"] for c in eps if c["kind"] == "graphql"), ""),
            "openapi": next((c["url"] for c in eps if OPENAPI_DOC.search(c["url"])), ""),
            "scanned_scripts": out["scanned_scripts"], "scripts_seen": out["scripts_seen"]}


def api_in_code(page: dict, final: str, fetcher: fetch.Fetcher, scope: fetch.Scope, ps: dict) -> dict:
    """APIs the site itself names in its code: scan the page's inline scripts, then fetch a few of the site's own
    scripts and scan them. Nothing found is called; robots.txt still gates every script fetched (fetcher.get)."""
    out = {"eps": {}, "gql": set(), "scanned_scripts": 0, "scripts_seen": len(page.get("script_srcs", []))}
    if page.get("inline"):
        _scan_code(page["inline"], final, scope, out)
    for u in _own_scripts(page, scope, ps.get("max_scripts", 3)):
        r = fetcher.get(u, scope, label="script", max_bytes=ps.get("script_bytes", 800_000))
        if r.ok and r.body and r.kind in ("text", "other", "json", "html"):
            out["scanned_scripts"] += 1
            _scan_code(r.text[:MAX_CODE], final, scope, out)
    return _api_summary(out, ps)


def json_summary(a: fetch.Answer) -> dict:
    j = a.json()
    if isinstance(j, dict):
        info = j.get("info") if isinstance(j.get("info"), dict) else {}
        return {"type": "object", "keys": list(j)[:15], "openapi": bool(j.get("openapi") or j.get("swagger")),
                "title": str(info.get("title", ""))[:80], "paths": len(j["paths"]) if isinstance(j.get("paths"), dict) else 0}
    if isinstance(j, list):
        first = j[0] if j and isinstance(j[0], dict) else {}
        return {"type": "list", "items": len(j), "keys": list(first)[:15]}
    return {"type": "cut off" if a.truncated else "not valid JSON"}


def platforms(final: str, fetcher: fetch.Fetcher, scope: fetch.Scope) -> dict:
    """Ask the site's own platform APIs (one request each): the code decides a platform, never a model."""
    u = urlsplit(final)
    host, root, out = (u.hostname or "").lower(), f"{u.scheme}://{u.netloc}", {}
    for name, (path, test, note) in PLATFORMS.items():
        url = root + path.format(host=host)
        r = fetcher.get(url, scope, label=f"platform {name}", max_bytes=300_000)
        j = r.json() if r.ok and r.kind == "json" else None
        ok = j is not None and bool(test(j))
        out[name] = {"url": url, "status": r.status, "ok": ok, "note": note(j) if ok else (r.error or f"HTTP {r.status} {r.kind}")[:80]}
    if host.endswith(".legistar.com"):
        client = host.split(".")[0]
        r = fetcher.get(f"https://webapi.legistar.com/v1/{client}/bodies?$top=1", scope, label="platform legistar")
        ok = r.ok and isinstance(r.json(), list)
        out["legistar"] = {"url": f"https://webapi.legistar.com/v1/{client}/", "status": r.status, "ok": ok,
                           "note": f"Legistar client {client}" if ok else (r.error or f"HTTP {r.status}")[:80]}
    return out


HUB_ROBOTS = ("/sites/", "/admin/", "/sessions/", "/groups/", "/people/", "/workspace/")
HUB_ASSET = re.compile(r"hubcdn\.arcgis\.com|opendata-ui", re.I)
HUB_PATH = "/api/search/v1/collections/dataset/items?limit=1"


def arcgis_hub(page: dict, rb: fetch.Robots, final: str, fetcher: fetch.Fetcher, scope: fetch.Scope) -> dict:
    """An ArcGIS Hub site (its robots.txt signature or its Hub assets): one request to its public search API, or {}."""
    sig = sum(1 for p in rb.disallowed(50) if p.rstrip("*") in HUB_ROBOTS) >= 3
    if not (sig or any(HUB_ASSET.search(s) for s in page.get("script_srcs", [])) or HUB_ASSET.search(page.get("inline", "")[:200_000])):
        return {}
    u = urlsplit(final)
    url = f"{u.scheme}://{u.netloc}{HUB_PATH}"
    r = fetcher.get(url, scope, label="platform arcgis_hub", max_bytes=300_000)
    j = r.json() if r.ok and r.kind == "json" else None
    ok = isinstance(j, dict) and isinstance(j.get("features"), list) and ("numberMatched" in j or "numberReturned" in j)
    return {"url": url, "status": r.status, "ok": ok,
            "note": f"ArcGIS Hub, {j.get('numberMatched', '?')} data sets" if ok else (r.error or f"HTTP {r.status} {r.kind}")[:80]}


REFRESH_URL = re.compile(r"url\s*=\s*['\"]?([^'\";\s]+)", re.I)
JS_LOCATION = re.compile(r"""(?<![\w.$])(?:(?:window|document|top|self)\.location(?:\.href)?|location\.href)\s*=\s*["']([^"']{1,300})["']"""
                         r"""|(?<![\w.$])(?:(?:window|document|top|self)\.)?location\.(?:replace|assign)\(\s*["']([^"']{1,300})["']""")
JS_COMMENT = re.compile(r"/\*.*?\*/|(?<![:\w])//[^\n]*", re.S)
SETS_COOKIE = re.compile(r"document\.cookie\s*=", re.I)
HOP_FINE = (200, 203) + REFUSING                 # a hop's answer replaces the stub's only when it is a page or a refusal
NO_HOP = re.compile(r"_incapsula_resource|/cdn-cgi/|captcha|challenge", re.I)
STUB_GATES = ("challenge", "captcha_widget", "login_form", "login_wall")


def _norm(url: str) -> str:
    u = urlsplit(url)
    h = (u.hostname or "").lower()
    return (h[4:] if h.startswith("www.") else h) + (u.path.rstrip("/") or "/") + ("?" + u.query if u.query else "")


def stub_target(a: fetch.Answer, page: dict, mk: dict, here: str, scope: fetch.Scope) -> tuple[str, str]:
    """(url, how) of the one place a stub front page points to, or ("", ""). A stub: a plain 200 HTML page under 2 KB
    with under 200 characters of text and no form, and no bot check, CAPTCHA or login on it."""
    if not (a.status == 200 and a.kind == "html" and len(a.body) < 2000 and page.get("text_chars", 0) < 200
            and not page.get("forms") and not any(mk.get(k) for k in STUB_GATES)):
        return "", ""
    ok = lambda u: (u.startswith(("http://", "https://")) and scope.allows(u) and _norm(u) != _norm(here)  # noqa: E731
                    and not NO_HOP.search(u) and not LOGIN_PATH.search(urlsplit(u).path) and not FILE_EXT.search(u)
                    and not STATIC.search(urlsplit(u).path))
    m = REFRESH_URL.search(page.get("refresh", ""))
    if m:
        u = _join(here, m.group(1))
        return (u, "meta refresh") if ok(u) else ("", "")
    code = JS_COMMENT.sub(" ", page.get("inline", "")[:20_000])
    m = None if SETS_COOKIE.search(code) else JS_LOCATION.search(code)   # a cookie check's own redirect is not followed
    if m:
        u = _join(here, m.group(1) or m.group(2))
        return (u, "a JavaScript redirect") if ok(u) else ("", "")
    for items, how in (([h for h, _ in page.get("links", [])], "its only link"), (page.get("iframes", []), "its only frame")):
        distinct = {_norm(u): u for u in items if ok(u)}
        if len(distinct) == 1 and len({_norm(u) for u in items}) == 1:
            return next(iter(distinct.values())), how
        if items:
            return "", ""
    return "", ""


RECORD_FORM = re.compile(r"entit|business|compan|corp|organi[sz]|firm|vendor|supplier|contractor|licen[cs]|registr|"
                         r"charit|permit|filing|name", re.I)


def check_search_link(ev: dict, fetcher: fetch.Fetcher, scope: fetch.Scope, ps: dict) -> dict:
    """Open the one company-search link the page names (s2_refine.records_link): is it open, and has it a search form?"""
    from . import s2_refine                      # the rules own the choice of the link; imported here to avoid a cycle
    if not s2_refine.open_page(ev):
        return {}
    link = s2_refine.records_link(ev)
    if not link:
        return {}
    url = link["href"]
    r = fetcher.get(url, scope, label="the company-search link", max_bytes=ps["max_bytes"])
    pg = parse_html(r.text, r.final_url or url) if r.kind == "html" else {}
    mk = markers(r, pg, url)
    # a CAPTCHA gates the search only on a search form or a near-empty page (as spec_run.blocked_of): a reCAPTCHA on
    # the footer's newsletter form, or the word in a script name, is not a gate
    captcha = mk["challenge"] or (mk["captcha_widget"] and (
        any(f["captcha"] and f["search_like"] for f in forms_summary(pg, {"max_forms": 99}))
        or pg.get("text_chars", 0) < 1500))
    blocked = ("refused" if r.status in REFUSING else "captcha" if captcha else
               "login" if mk["login_wall"] or mk["login_form"] else "")
    if not blocked and r.error.startswith("robots.txt") and "unreachable" not in r.error:
        blocked = "robots"                       # a robots.txt that cannot be read is a failure (no guess), not a refusal
    ok = r.status == 200 and r.kind == "html" and not r.other_site and not blocked
    forms = [f for f in forms_summary(pg, ps) if ok and f["search_like"] and not f["password"] and not f["captcha"]
             and RECORD_FORM.search(" ".join([urlsplit(f["action"]).path] + f["fields"]))]
    return {"url": url, "text": link.get("text", ""), "status": r.status, "kind": r.kind, "final_url": r.final_url,
            "error": r.error[:80], "other_site": r.other_site, "blocked": blocked, "ok": ok,
            "why": f"HTTP {r.status}" if r.status in REFUSING else r.error[:60] if blocked == "robots" else (mk["challenge"] or mk["captcha_widget"] or mk["login_wall"] or mk["login_form"]),
            "title": (pg.get("title") or "")[:120], "forms": forms[:3]}


def _origin(url: str) -> str:
    s = urlsplit(url)
    return f"{s.scheme}://{s.netloc}".lower()


def _wrong_name(rb: fetch.Robots, a: fetch.Answer, host: str = "") -> str:
    """What is wrong with the link's host name itself (its www. twin may work), or ''."""
    if a.status:
        return ""
    why = f"{rb.why} {a.error}"
    if host and not host.startswith("www.") and re.search(r"timeout|connection (reset|refused)", why):
        return "does not answer"                  # a bare name may be unserved while www. answers
    if "dns:" in why:
        return "does not resolve"
    if "tls:" in why and "hostname mismatch" in why.lower():
        return "has a certificate for another name"
    return ""


def probe(url: str, fetcher: fetch.Fetcher, settings: dict, site: str = "") -> dict:
    ps = settings["probe"]
    host = fetch.host_of(url)
    scope = fetch.Scope(host, max_requests=ps["max_requests"])
    rb = fetcher.robots(url)
    a = fetcher.get(url, scope, label="the link", max_bytes=ps["max_bytes"])
    tried, bad = "", _wrong_name(rb, a, host)
    if bad:                                    # example.gov may only exist, or only have its certificate, as www.
        alt_host = fetch.twin(host)
        alt = url.replace(f"://{host}", f"://{alt_host}", 1)
        rb2, a2 = fetcher.robots(alt), fetcher.get(alt, scope, label="the link (www. twin)", max_bytes=ps["max_bytes"])
        bad2 = _wrong_name(rb2, a2, host)
        tried = f"{host} {bad}; {alt_host}: " + (f"{bad2} too" if bad2 else "answered")
        if not bad2:
            url, rb, a = alt, rb2, a2
    hop = {}
    if a.kind == "html" and not rb.refused:      # a stub front page: follow its one redirect, link or frame (one request)
        here = a.final_url or url
        page0 = parse_html(a.text, here)
        target, how = stub_target(a, page0, markers(a, page0, url), here, scope)
        if target:
            a2 = fetcher.get(target, scope, label=f"the stub's target ({how})", max_bytes=ps["max_bytes"])
            hop = {"from": here, "to": target, "how": how, "status": a2.status, "error": a2.error[:80],
                   "refused": a2.status in REFUSING or a2.error.startswith("robots.txt")}
            if a2.status in HOP_FINE or (a2.status and a2.kind == "html" and markers(a2, {}, target)["challenge"]):
                a2.chain = [[here, a.status]] + list(a2.chain)
                a = a2
    final = a.final_url or url
    rb_final = fetcher.robots(final) if _origin(final) != _origin(url) and scope.allows(final) else rb
    page = parse_html(a.text, final) if a.kind == "html" else {}
    links, files = links_summary(page, ps)
    head = a.body[:1000].lower()
    ev = {
        "site": site or host, "url": url, "final_url": final, "host": host, "at": core.now(), "probe_version": VERSION,
        "gov_domain": bool(GOV_HOST.search(host) or GOV_HOST.search(fetch.host_of(final) or host)),
        "api_host": bool(API_HOST.search(host)),
        "answer": {"status": a.status, "kind": a.kind, "ctype": a.ctype[:80], "bytes": len(a.body), "truncated": a.truncated,
                   "error": a.error, "redirects": a.chain[:5], "other_site": a.other_site, "tried": tried,
                   "server": a.headers.get("server", "")[:40], "hop": hop, "feed": a.kind == "xml" and (b"<rss" in head or b"<feed" in head)},
        "robots": {"status": rb.status, "refused": rb.refused or rb_final.refused, "unreachable": rb.unreachable,
                   # the reason of the robots.txt that blocks (the link's site, or the one it moves to), else any note
                   "why": next((r.why for r in (rb, rb_final) if r.refused or r.unreachable or r.disallow_all), "")
                   or rb.why or rb_final.why,
                   "crawl_delay": max(rb.delay, rb_final.delay), "start_allowed": rb.can_fetch(url),
                   "final_allowed": rb_final.can_fetch(final), "disallow": rb_final.disallowed(),
                   # every rule, Allow ones too, for the rules' own robots checks (s2_refine); not shown to a model
                   "rules": rb_final.all_rules()},
        "page": {} if not page else {
            "title": page["title"][:120], "generator": page["meta"].get("generator", "")[:60],
            "description": (page["meta"].get("description") or page["meta"].get("og:description") or "")[:200],
            "lang": page["lang"], "headings": page["headings"][:8], "text": page["text"][:ps["text_chars"]],
            "text_chars": page["text_chars"], "scripts": page["scripts"], "app_root": page["app_root"],
            "noscript": page["noscript"][:150], "iframes": page["iframes"][:3], "loose_search_inputs": page["loose_search"]},
        "markers": markers(a, page, url),
        "forms": forms_summary(page, ps),
        "links": links, "files": files,
        "json": json_summary(a) if a.kind == "json" else {},
        "platforms": {},
        "api_in_code": {},
    }
    # the platform APIs are public even when the front page is not (a /login redirect, a 404 root, a move elsewhere):
    # ask them whenever the host answered or only this page was disallowed, unless the site refuses scripts.
    # robots.txt is still checked for each API path.
    reached = a.status > 0 or (a.error.startswith("robots.txt") and not rb.disallow_all)
    open_site = reached and not (rb.refused or ev["markers"]["challenge"] or a.status in REFUSING or a.kind in FILE_KINDS)
    if open_site:
        ev["platforms"] = platforms(final if a.ok and scope.allows(final) else url, fetcher, scope)
        if not any(p["ok"] for p in ev["platforms"].values()) and page:
            hub = arcgis_hub(page, rb_final, final if scope.allows(final) else url, fetcher, scope)
            if hub:
                ev["platforms"]["arcgis_hub"] = hub
    # the one company-search link the page names: open it (one request), keeping three for the site's own scripts
    ev["search_link"] = check_search_link(ev, fetcher, scope, ps) if open_site and page and scope.max - scope.used > 3 else {}
    # APIs the site names in its own code (inline scripts, then a few of its own .js). After platforms, so those run
    # first; whatever request budget is left bounds how many scripts are read. robots.txt gates each one.
    if open_site and page and (page.get("inline") or page.get("script_srcs")):
        ev["api_in_code"] = api_in_code(page, final if scope.allows(final) else url, fetcher, scope, ps)
    ev["requests"] = scope.log
    return ev


def for_model(ev: dict) -> dict:
    """The evidence a model sees: everything but the request log, empty values dropped (about 2-3k tokens)."""
    keep = lambda d: {k: v for k, v in d.items() if v not in ("", [], {}, None, False, 0) or k == "status"}  # noqa: E731
    d = {k: ev[k] for k in ("url", "final_url", "gov_domain", "api_host", "page", "forms", "links", "files", "json") if ev.get(k)}
    d["answer"] = keep(ev["answer"])
    d["robots"] = keep({k: v for k, v in ev["robots"].items() if k != "rules"})
    d["markers"] = keep(ev.get("markers") or {})
    d["platforms"] = {k: {"ok": v["ok"], "note": v["note"]} for k, v in (ev.get("platforms") or {}).items()}
    aic = ev.get("api_in_code") or {}
    if aic.get("endpoints") or aic.get("graphql_ops") or aic.get("openapi"):
        d["api_in_code"] = keep({k: aic.get(k) for k in ("endpoints", "count", "record_count", "kinds", "graphql_ops",
                                                         "graphql_endpoint", "openapi", "scanned_scripts")})
    return d

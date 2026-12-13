# Classifier bake-off, 2026-12-11

Sites: 80 labelled by govportal; 20 left out (12 govportal: not settled, 8 govportal: covered by the main pipeline (SEC)); 0 probe crashes; **60 scored**.
Label groups: platform 10, api 10, bulk 10, search 10, blocked 10, skip 10.

Probe: 278 requests (164 from the cache), 0.0 min. Answers to the link: 2xx 32, 4xx 2, no answer 26.

**Rules** settled 37 of 60 (62%) with no model; right on 18 of them (49%); right route (platform / write a spec / park) on 24 (65%).
Settled as: blocked 26, platform 7, skip 2, api 2.

Network: 1 sites could not be looked up from this machine (our DNS server failing) and 6 gave no answer (timeouts, dropped connections); their verdicts may reflect this network rather than the site.
robots.txt: 10 sites parked because of robots.txt (it answered 401/403/429 or disallows the page) are ones govportal reads, mostly through published APIs, which govportal exempts from robots.txt and we do not.

Group = the six groups; route = platform / write a spec (api, bulk, search) / park (blocked, skip).

| Model | group right, sites the rules left | group right, all sites | route right, all sites | with escalation (off): group / route | blocked sites called searchable | searchable sites lost | failed | $ model | $ with escalation | $ per 100 sites | seconds per call |
|---|---|---|---|---|---|---|---|---|---|---|---|
| anthropic/claude-haiku-5.5 | 39% (9/23) | 45% (strict 43%) | 60% | 45% / 60% | 0 | 22 | 0 | 0.0110 | 0.0110 | 0.018 | 3.8 |
| anthropic/claude-haiku-5.5@none | 43% (10/23) | 47% (strict 45%) | 62% | 47% / 62% | 0 | 22 | 0 | 0.0088 | 0.0088 | 0.015 | 2.2 |
| openai/gpt-6-luna | 39% (9/23) | 45% (strict 43%) | 62% | 45% / 62% | 0 | 22 | 0 | 0.0045 | 0.0045 | 0.008 | 2.0 |
| deepseek/deepseek-v4.1-flash | 43% (10/23) | 47% (strict 45%) | 62% | 47% / 62% | 0 | 22 | 0 | 0.0152 | 0.0152 | 0.025 | 3.0 |
| qwen/qwen4-35b-a3b | 35% (8/23) | 43% (strict 42%) | 57% | 43% / 57% | 0 | 23 | 0 | 0.0072 | 0.0072 | 0.012 | 2.7 |

Money spent by this run: $0.0467 (answers kept from earlier runs count in the table, not here). Time: 1.2 min.

## Where the best setup is wrong: anthropic/claude-haiku-5.5@none with escalation

| label \ predicted | platform | api | bulk | search | blocked | skip | no answer |
|---|---|---|---|---|---|---|---|
| platform | 9 | 1 |  |  |  |  |  |
| api |  | 3 |  |  | 6 | 1 |  |
| bulk |  |  |  | 2 | 4 | 4 |  |
| search |  | 1 |  | 1 | 6 | 2 |  |
| blocked |  |  |  |  | 8 | 2 |  |
| skip |  |  |  |  | 4 | 6 |  |

32 wrong; the first 40:

| site | govportal (accepted) | predicted | by | reason |
|---|---|---|---|---|
| apps.wv.gov | manual: bulk files only: bulk connector not built yet (bulk) | skip unknown | model | Page is a 'File not found' error page on apps.wv.gov; no records search, API or data links seen, only a generi |
| accessdata.fda.gov | rest: spec (api) | blocked blocked | rules | the site's certificate cannot be checked (self-signed certificate in certificate chain) |
| argentina.gob.ar | bulk: spec (bulk) | skip no_company_search | model | Portal of government procedures with a POST search form for trámites and services, but it searches procedures  |
| apps.dtic.mil | html: spec (search) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| acra.gov.sg | rest: spec (api) | skip no_company_search | model | Singapore ACRA government site; the 'eService tools and portals' link is the only API-like hint, but the page  |
| ato.gov.au | bulk: spec (bulk) | skip no_company_search | model | Australian Taxation Office homepage; a JavaScript app with a Legal Database single-page app link, but no recor |
| apps3.web.maine.gov | manual: search page: no URL template yet (search) | skip unknown | model | Default nginx welcome page with no forms, links, API or data files; nothing shows a records search, so the sit |
| adviserinfo.sec.gov | rest: spec (api) | blocked js_app | model | Homepage is almost empty (40 characters, 7 scripts, no forms or links) on an SEC domain; IAPD adviser search i |
| bor.cac.gov.ng | manual: bulk files only: bulk connector not built yet (bulk) | search search_get | model | A Beneficial Ownership Register with a 'Search for Business Entity' link to /search and a Search Registry butt |
| arcourts.gov | html: spec (search) | blocked blocked | rules | no answer to scripts (timeout): the site drops scripts or is down |
| annuaire-entreprises.data.gouv.fr | rest: spec (api) | blocked blocked | rules | bot check (Imperva (Incapsula) check, HTTP 200) |
| canadabuys.canada.ca | bulk: spec (bulk) | blocked blocked | rules | robots.txt disallows this page |
| arizonabusinesscenter.azcc.gov | manual: search page: no URL template yet (search) | blocked blocked | rules | robots.txt disallows this page |
| alacourt.com | manual: CAPTCHA, bot check or login: check by hand (blocked) | skip unknown | rules | no answer (robots.txt unreachable (522)) |
| alaska.gov | skip: no company search on this site (reference pages or (skip) | blocked blocked | rules | no answer to scripts (timeout): the site drops scripts or is down |
| cdle.colorado.gov | bulk: spec (bulk) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| assignmentcenter.uspto.gov | manual: public POST backend; request format not documented (api|search) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| allabolag.se | skip: not a government site (skip) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| api.adviserinfo.sec.gov | rest: spec (api) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| cisa.gov | bulk: spec (bulk) | skip no_company_search | model | CISA homepage is a Drupal government site with no records search form, API docs, or data file links; only navi |
| atg.wa.gov | html: spec (search) | skip no_company_search | model | Government AG site; only search is a POST search form on the site's header that searches web pages, not organi |
| api.brokercheck.finra.org | rest: spec (api) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| data.adb.org | manual: bulk files only: bulk connector not built yet (bulk) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| branddb.wipo.int | manual: search page: no URL template yet (search) | api api | model | Page is an empty JavaScript app with no forms or links, but its own code names a records register endpoint (ap |
| apps.dfi.wi.gov | manual: refused scripts (403) and no search URL template:  (blocked) | skip unknown | rules | the name could not be looked up from this network (no answer from the DNS server here, not proof that the site |
| api.bls.gov | skip: reference data API (wage and price series): no com (api|skip) | blocked blocked | rules | robots.txt disallows this page |
| data.gov | manual: bulk files only: bulk connector not built yet (bulk) | search search_get | model | Government site (data.gov) with a GET search form to catalog.data.gov, but the search covers datasets rather t |
| business.sos.ok.gov | manual: search page: no URL template yet (search) | blocked blocked | model | Oklahoma SOS business portal with a Business Search link (corpInquiryFind.aspx) that looks up registered entit |
| api.congress.gov | skip: Congress.gov API has no full-text or company searc (api|skip) | blocked blocked | rules | robots.txt answered 403: the site refuses scripts |
| boamp.fr | ods: spec (platform) | api api | model | Site links to API documentation pages ('API', 'Données ouvertes et API'); robots disallows the platform API pa |
| data.gov.in | manual: bulk files only: bulk connector not built yet (bulk) | blocked blocked | rules | robots.txt disallows this page |
| business.sos.ri.gov | form: spec (search) | blocked blocked | rules | the link leads to a login page |

# govonboard: plan

A new government website link goes in; the code and the AI work out how to search it, test it, judge it, and either
make it live or park it with the reason. No person in the loop. Status (branch `govt-source-onboarding`,
2026-12-11): phases P0-P1 built (steps 1-2: inbox, probe, intent classifier, classifier bake-off); see README.md.
Bake-off result: the rules settle 47% of sites for free; the route (platform / spec / park) is right on 66% with any
of the five models. The P1 target (90% of groups) is not met: govportal's labels say whether a host has a source
anywhere (often deeper, on another path or subdomain); step 2 sees only the link's front page. Open: park only on
hard evidence and let step 3 explore the rest; exempt published APIs from robots.txt as govportal does (52 sites).
2026-12-12: the probe also reads the site's own scripts for API addresses (`api_in_code`, idea from String's and
REA's script analysis; research/string_ai_rea_2026-12-12.md). On the 60-site sample it found an API on 10 sites (55
scripts read). Letting it steer every page made things worse (6 of 6 changed guesses were wrong), so it now changes
the guess only for JavaScript apps and OpenAPI descriptions; Luna then routes 62% right (eval/results/*_limit60.md).

## 1. Rules that shape everything

1. **Separate from the pipeline.** Its own package (`govonboard/`, next to `govportal/`, `govsources/`, `registry/`).
   Nothing in the pipeline imports it. It only *reads* `registry/sources.json`, `govportal/sites.json` and
   `govportal/specs/` (to skip known sites and to copy example specs). Its results stay in its own folders until a
   later `export` step hands them over (section 11).
2. **The AI writes and judges; only code decides.** The go-live gate is code. It reads the test file and the judge
   file of a site; a missing or failed file means the site does not go live. A skipped AI step can never put a site live.
3. **Every step leaves a file.** The folders are the audit trail: why a site went live, why it was parked.
4. **Safety is in the code, not in the prompts.** Same host only, robots.txt respected, no CAPTCHA or bot-check
   bypass, no login, no sign-up for keys, request and size limits (section 10). Page text is data, never instructions.
5. **Code first, small model first, big model only when needed.** Code reads what code can read (JSON, CSV,
   OpenAPI files, known URL patterns); a small model does the rest; a bigger model only on a retry. Every site has a
   hard money limit (section 8).
6. **Models are settings.** Every model id lives in `settings.json`; changing a model is not a code change.

## 2. The flow (the agreed diagram)

| # | Step | Who | Writes |
|---|---|---|---|
| 1 | New link | code | `1_inbox/` |
| 2 | Check the site: probe, then intent classifier | code; a small model only when the rules are unsure | `2_probe/` |
| 3 | Write the spec: known recipes first, then planner + executor | code first; then a low-cost planner, another family per try | `3_spec/` |
| 4 | Test the spec | code | `4_tests/` |
| 5 | Judge the results (only when every test passed) | small model; a bigger one only when it is unsure | `5_judge/` |
| 6 | Can it go live? | code | `6_live/` or back to 3 (at most 3 tries) or `7_parked/` |
| 7 | Weekly re-test | code; a model only to rewrite a broken spec | `4_tests/`, back to 3 |

## 3. Folders

Code (in the repo):

```
govonboard/
├── PLAN.md              this file
├── README.md            what it is, commands, the isolation rules
├── CLAUDE.md            map for an AI tool working in this folder: stages, folders, rules
├── settings.json        models per step, budgets, limits, switches
├── __main__.py          python -m govonboard add <url> | run | status [--costs] | retest | eval | export
├── pipeline.py          runs the steps in a fixed order; holds the go-live gate and the money limit
├── stages/
│   ├── s1_inbox.py      clean the link, skip known sites                          (code)
│   ├── s2_probe.py      collect evidence about the site                           (code)
│   ├── s2_classify.py   intent classifier: rules first, then a small model
│   ├── s3_recipes.py    known URL patterns and recipes of earlier live sites      (code)
│   ├── s3_planner.py    planner agent (a different low-cost model per try)
│   ├── s3_executor.py   executor: fixed tools and readers (code) + reader agent (small model, HTML only)
│   ├── s4_tests.py      the tests                                                 (code)
│   ├── s5_judge.py      judge agent (small, a bigger one when unsure)
│   ├── s6_gate.py       go live, retry or park                                    (code)
│   └── s7_retest.py     weekly re-test                                            (code)
├── core.py              settings, folders, small file helpers
├── llm.py               one OpenRouter client: JSON-schema answers, retries, prompt caching, a cost line per call
├── fetch.py             polite fetcher: same organisation, robots.txt, rate limit, size cap, cache
│                        (not http.py: that name would hide Python's own http module)
├── digest.py            code readers: JSON/XML/CSV summaries, OpenAPI parser, HTML trimmer
├── prompts/             classify.md, plan.md, read.md, judge.md   (plain text, editable without code)
├── schemas/             JSON schemas of every AI answer and of every spec kind
├── examples/            1-2 real specs per kind, copied from registry/ and govportal/specs/ (few-shot)
├── eval/                labelled sets and the scripts that score each step (section 9)
└── tests/               offline tests on recorded answers
```

Data (outside the repo, under `$PX_WORK/govonboard/`, like the other packages' outputs):

```
1_inbox/      one file per link (url, who/when added)
2_probe/      <site>.json     evidence + classifier answer
3_spec/       <site>.try1.json, try2, try3   (recipe tried or the planner's plan, the actions, the spec)
4_tests/      <site>.tryN.json  pass/fail per test, with the requests made
5_judge/      <site>.tryN.json  the judge's answers and reasons
6_live/       <site>.json + live.json (every live spec: what export hands over)
7_parked/     <site>.json + parked.csv (site, reason, date, tries, money spent)
recipes/      one file per site family (platform, URL shape, API vendor): the spec that worked
calls.csv     every model call: site, step, model, tokens in/out, cached, cost, seconds
```

## 4. Step 1 and 2: the intent classifier

One classifier, two questions, answered together (one model call at most, and only when the rules are unsure).

**A. What kind of link is this?** (code)

| Intent | How it is decided | What happens |
|---|---|---|
| `already_known` | host in `govportal/sites.json`, its specs, or `registry/sources.json` | stop; report where it is |
| `new_dataset_on_known_site` | known host, new path or data set | continue (a new spec for a known host) |
| `new_site` | unknown host | continue |
| `single_document` | a PDF, news item or press release, not a searchable source | park |
| `dead` | the name does not exist (the DNS server is asked directly: NXDOMAIN or no address; a DNS server failing on our side is "retry later", not dead; the www. twin is tried too), 404 or 410, 5xx, the link moves to another organisation (add that address instead) | park (re-check monthly) |

**B. How can the site be read?** Rules first; they should settle about 70% of sites with no model at all.

The probe (code) collects: HTTP status and redirects, content type, robots.txt for the paths it will use, page title,
generator tag, forms (action, method, fields), links that look like API docs, data downloads or search, answers of the
known platform endpoints, API addresses the page names in its own code (`api_in_code`: it reads the inline scripts and
a few of the site's own script files for `fetch`/XHR/config URLs, OpenAPI descriptions and GraphQL; it never calls
them, and robots.txt still gates each script read), and markers of CAPTCHA, bot checks, logins and paywalls. The
evidence is a short JSON (about 3k tokens), the only thing the model sees.

| Site type | Rule that settles it without a model | Next |
|---|---|---|
| `platform_socrata`, `platform_ckan`, `platform_legistar`, `platform_ods` | the platform's endpoint answers (`/api/catalog/v1`, `/api/3/action/status_show`, Legistar Web API, `/api/explore/v2.1`); asked even when the front page is missing, moved or a login page, robots.txt still checked per path. Settled by code on a government domain; elsewhere (demo sites, universities) the model decides, with the platform as the guess | live as a platform row; no spec, the connector exists |
| `api` | OpenAPI or Swagger file found, a documented JSON endpoint, an API host (`api.*`) whose front page is missing or moved, or the page's own code calls a records endpoint / names an OpenAPI description / uses GraphQL (`api_in_code`) — this also rescues a JavaScript app that would otherwise be parked | step 3 for a `rest_search` spec |
| `bulk_files` | CSV, XLSX or ZIP files with organisation names | step 3 for a `bulk_table` spec |
| `search_get` | a search box whose results come back in a URL | step 3 for an html search spec |
| `search_post` | a public search form sent with POST | step 3 for a form spec |
| `js_app` | results only built by JavaScript, and its own code names no API (`api_in_code` empty) | park: "needs a browser connector (not built)" |
| `blocked` (`captcha`, `login`, `paid`, `needs_key`, `robots`, `refused`, `tls`) | the markers above; robots.txt disallows the page or answers 401/403/429; the page answers 401/403/429/451; no answer to scripts (timeout or a dropped connection: confidence 0.6); a certificate that cannot be checked (`tls`, code only) | park with the exact reason |
| `no_company_search` | reference pages or statistics, no way to look up an organisation | park (skip) |
| `not_government` | not a government owner | park (skip) |

The model answers in a fixed JSON schema: `site_type`, `intent`, `search_entry` (URL or form), `api_docs`,
`confidence` (0-1) and a one-line `reason`. Escalation to a bigger model below 0.7 confidence exists in code but is off
(`classifier_escalate` empty): in the bake-off it gained no accuracy.
A `blocked` from the rules can never be overruled by a model. Every site parked here costs nothing beyond the probe.

**4b. Rules only, no model (2026-12-12).** `models.classifier` is now "" by default: step 2 uses the rules' best guess
and calls no model (set a model id to bring the classifier back). A second pass of the rules (`stages/s2_refine.py`)
was found by diagnosing every labelled site the first pass routed wrong: 10 diagnosis agents, one adversarial check per
proposed rule (53 checked, 27 kept), one agent combining them, each step scored on the 849 cached probes. Generic
signals only (URL shapes, titles, link text, robots.txt, markers; no hostnames, no govportal data); a promotion never
fires on a page with a bot check, CAPTCHA, login, paywall, key, robots refusal or disallow.

| Rules only (route platform / spec / park right) | before | after |
|---|---|---|
| sites govportal reads (513) | 304 (59%) | 342 (67%) |
| sites govportal parks (336) | 229 (68%) | 265 (79%) |

Of the 171 useful sites still wrong, about 70 can only be read by breaking a safety rule (robots.txt refuses or
disallows them, a real bot check, a login or key, data on another organisation's host) and stay parked by design; about
56 are label disagreements no front-page evidence can settle (govportal used another host, or got a refusal itself).
**Probe additions (2026-12-12, probe version 7).** Four extra requests, each only when its signal is there, each through
fetch.py (robots.txt, one organisation, budget, no cookies), each reviewed for safety:

| Addition | Fired on (of 849) | What it changes |
|---|---|---|
| a stub front page: follow its one meta refresh, JavaScript redirect, link or frame | 10 (7 answered) | the evidence is the target's; a refusal or bot check there parks; a target that fails is not guessed at |
| open the company-search link the rules would use | 26 (6 refused or gated, 6 with a records form) | a refusal, CAPTCHA or login there parks the site; a records form becomes the entry |
| an ArcGIS Hub check (Hub robots.txt signature or Hub assets) | 3 (2 answered) | new type platform_arcgis_hub; parked until govportal has a Hub connector |
| the www. twin when a bare name times out or drops the connection | 37 (8 answered) | the twin's evidence is used |

| Rules only, route right | rules (4b) | + probe additions |
|---|---|---|
| sites govportal reads (513) | 342 | 340 |
| sites govportal parks (336) | 265 | 269 |

The useful count fell by two on purpose. 5 fixed (3 by the www. twin, 2 Hub portals); 7 lost: 3 are now parked for
safety (a CAPTCHA on ASIC's register form, Nebraska's "Security Check" 403, NY's search host with no readable
robots.txt), and 4 were lucky guesses of the stub rule that the real target disproved (a 404, a redirect to a bare IP,
a timeout, a JavaScript app). 4 more sites govportal parks are parked now for the same evidence (the Wyoming CAPTCHA
twice, eProcure's app, South Dakota). The routes are now backed by more evidence, not by luck.

## 5. Step 3: recipes first, then the planner and executor agents

**5a. Recipes (code, free).** Before any model:

1. If the site's family (platform, generator tag, URL shape, API vendor) matches a file in `recipes/`, that spec is
   tried first, adapted to the host.
2. On a search page or API found by the probe, common search parameters are tried in turn (`q`, `query`, `search`,
   `keyword`, `name`, `entity`, `vendor`, `recipient` ...).
3. An OpenAPI or Swagger file is parsed by code: endpoints with a name-like parameter become candidate specs.

Each candidate goes straight to the tests (step 4). The first one that passes skips the planner. Every live spec is
saved back to `recipes/`, so the next site of the same family is cheaper.

**5b. Planner cascade (only when no recipe passed).** One planner model per try, each from another low-cost family (Luna, Haiku, DeepSeek Flash)
(section 8). Each try is at most 2 rounds. The planner reads the probe evidence, the target spec schema, 1-2 example
specs of the same kind, the recipes that failed, and on a retry the failed tests and the judge's reasons. It answers
with either a list of actions (at most 6 a round) or a finished spec plus the test terms it suggests (a real
organisation name seen on the site).

**5c. Executor (code + a small reader).** It carries out the actions with a fixed set of tools; the planner cannot do
anything outside this list:

| Tool | What it does |
|---|---|
| `fetch(url)` | GET a page of the same site (or its API host named in the probe) |
| `find_docs()` | look for `openapi.json`, `swagger.json`, `/developer`, `/api` pages |
| `try_search(template, term, method, body)` | fill `{term}`, send it, return status, count and sample records |
| `sample_records(url)` | read a listing page or file to get real organisation names for the tests |
| `submit(spec)` | end the round; the spec is checked against its schema right away |

**Code reads first** (`digest.py`): JSON, XML and CSV answers are summarised by code (where the list of records is,
field names with sample values, paging keys, total count), and OpenAPI files are parsed by code. Only HTML (docs
pages, result pages) goes to the **reader** model, and only after code has trimmed it to the useful parts (forms,
tables, code samples, links about API, search and downloads), at most 6k tokens. The planner never reads raw pages.

**Budget per try:** 2 planner rounds, 12 tool actions, 40 HTTP requests. **Tries:** at most 3; each retry gets the
reasons of the last failure. Then the site is parked with the last reason. The money limit (section 8) can stop a
site earlier.

**5d. Code path (built 2026-12-12, run on request: `python -m govonboard code <url>`).** For a site the four fixed
connectors cannot read, a model writes a small Python `search(query, fetch)` instead of a spec (idea from String's
Composer). The code is data until code has checked it, and it runs locked in (`sandbox.py`, `sandbox_child.py`):

- read before it runs (AST): a short list of imports, no names or attributes starting with "_", no frame internals,
  no eval/exec/open/getattr, only defs and imports at top level
- a separate process with a small set of builtins, an audit hook against files, sockets, processes and new imports,
  CPU, memory and file-size limits, and on macOS `sandbox-exec` with no network and no file writes
- `fetch()` is the only way out: each call goes to the parent, which makes it with `fetch.py` in the site's Scope, so
  robots.txt, one organisation, the rate limit, the size cap and no cookies hold; at most 6 fetches a search; POST only
  to a public form or API the probe saw; a bot check or CAPTCHA stops the run and parks the site

Code decides whether it works (`s3_code.judge`): rows have names, most names contain the search word, a nonsense word
finds nothing, no row links to another site. Up to 3 tries (Luna, Haiku, DeepSeek Flash from `models.coder`; low-cost models only), each told what the
last try fetched and returned; $0.30 limit a site. A passing connector is `3_spec/<site>.code.py`; it still needs steps
4-6 before it could go live. First real runs: api.fda.gov passed on try 1 with Luna ($0.0012);
accessgudid.nlm.nih.gov hit an AWS WAF check on its search page and was parked.

Spec formats (the destination format by kind, see section 11): APIs and bulk files as `registry/sources.json`
datasets (`rest_search`, `bulk_table`, checked with `registry.check()`); search pages and forms as govportal
`specs/html.json` and `specs/form.json` entries; platforms as `govportal/sites.json` rows.

## 6. Steps 4, 5 and 6: tests, judge, gate

**Tests (code, no model):**

| Test | Pass when |
|---|---|
| T1 format | the spec fits its JSON schema, and `registry.check()` passes for registry entries |
| T2 round trip | searching a real name taken from the site (`sample_records`) finds that record |
| T3 known company | a company from the test panel that should be on the site is found (only where expected) |
| T4 fake word | a made-up name (`Zqvx Holdings 4417`) finds nothing: the page does not just repeat the query |
| T5 stable | the same search twice gives the same record ids |
| T6 polite | robots.txt allows it, no 403 or 429, within the request budget |
| T7 fields | title, id and date are filled in at least 80% of the hits; the name field holds the name searched |

**Judge** (only when every test passed; a failed test never costs a judge call). A small model from another family
than the planner reads the spec, 10 sample hits, a short robots.txt summary and the paragraphs of the site's terms
that mention automated access (picked out by code, read once per host and reused). It answers: `records_real`,
`name_field_correct`, `useful_for_company_research`, `terms` (`allow`, `forbid`, `unclear`), `confidence` and a reason.

- **Escalation:** when the small judge is unsure (confidence below 0.8, or `terms = unclear`), the same question goes
  to the bigger judge, and the bigger judge's answer counts.
- **Spot check, no person needed:** 10% of the small judge's "yes" answers are also asked of the bigger judge. If
  they disagree on more than 5% of a month's checks, the bigger judge becomes the default automatically (setting).

**Gate (code):** live only when T1, T2, T4, T5, T6, T7 pass (T3 where it applies) and the judge says
`records_real = yes`, `name_field_correct = yes` and `terms != forbid`. `terms = unclear` is allowed when robots.txt
allows the path (setting `terms_unclear`), and the site's records say so. Records from a live site are marked
`source: auto-added (govonboard)` with the date and spec version.

**Weekly re-test (code, no model):** T1-T7 again with the stored test terms. Two failures in a row: the site is marked
broken and goes back to step 3 (recipes first, then one planner try); if that fails, it is parked with
"broke on <date>".

## 7. Models per step

Prices are OpenRouter's public list on 2026-12-11, in dollars per million tokens (input / output / cached input).
They change often; `settings.json` holds the ids. Every pick answers in a JSON schema on OpenRouter (structured
outputs). These are the starting picks; the bake-off in section 9 decides.

| Step | Start with | $ in / out / cached | Bake-off alternatives | When a bigger model is used |
|---|---|---|---|---|
| 1, 2 probe, 4 tests, 6 gate, 7 re-test | code | 0 | | never |
| 2 classifier (the 53% of sites the rules leave) | `openai/gpt-6-luna` (bake-off 2026-12-11: all five candidates within 2 points; Luna cheapest, $0.00016 a site, and fastest, 1.7 s) | 0.10 / 0.50 / 0.01 | `anthropic/claude-haiku-5.5` (with or without thinking), `deepseek/deepseek-v4.1-flash` 0.09 / 0.36, `qwen/qwen4-35b-a3b` 0.024 / 0.144 | never: escalating to `openai/gpt-6.1-terra` below 0.7 gained nothing in the bake-off |
| 3 recipes | code | 0 | | |
| 3 reader (trimmed HTML only) | `openai/gpt-6-luna` | 0.10 / 0.50 / 0.01 | `qwen/qwen4-35b-a3b` (4x cheaper), `anthropic/claude-haiku-5.5` | never |
| 3 planner, try 1 | `openai/gpt-6-luna` | 0.10 / 0.50 / 0.01 | `deepseek/deepseek-v4.1-flash` | |
| 3 planner and code writer, try 2 | `anthropic/claude-haiku-5.5` | 0.10 / 0.50 / 0.01 | | |
| 3 planner and code writer, try 3 | `deepseek/deepseek-v4.1-flash` | 0.09 / 0.36 | `qwen/qwen4-35b-a3b` 0.024 / 0.144 | |
| 5 judge | `anthropic/claude-haiku-5.5` | 0.10 / 0.50 / 0.01 | `google/gemini-3.5-flash-lite` 0.30 / 2.50 | unsure, or the 10% spot check: `openai/gpt-6-luna` 0.10 / 0.50 (another family, same low cost) |

The planner is OpenAI and the judge Anthropic at every level, so the judge never marks work of its own family.

## 8. Cost

**What changed from the first version of this plan** (where the money went: planner 55%, judge 28%, reader 17%):

| Change | Saves |
|---|---|
| Code reads JSON, XML, CSV and OpenAPI; HTML is trimmed before a model sees it: 2 reader calls of 6k tokens instead of 8 of 20k | about 90% of reading |
| Recipes and common URL patterns before any planner; every live site becomes a recipe | the whole planner for those sites (estimate: a quarter at first, more as recipes grow) |
| Low-cost models only (above $0.30 in / $1.00 out per million tokens is refused in llm.py); 2 rounds instead of 3 | most of the planner |
| Judge only after every test passed; small judge first, bigger one only when unsure or for the spot check | about 85% of judging |
| Fixed part of every prompt first, so it is cached (cached input costs a tenth to a twentieth) | 30-50% of input |
| Reasoning effort low for classifier, reader and judge, medium for the planner; a cap on output tokens per call | hidden reasoning tokens |
| Rules settle about 70% of sites before the classifier model; blocked and dead sites cost nothing | most classifier calls |

**Cost per site** (estimates; the bake-off and `calls.csv` give the real numbers):

| Case | Per site | Per 100 sites |
|---|---|---|
| expected: a quarter solved by recipes; of the rest 50% pass on try 1, 30% on try 2, 10% on try 3, 10% parked | about $0.02 | about $2 |
| cautious: no recipe ever works and the small planner never succeeds | about $0.04 | about $4.35 |
| worst: 3 tries, every judge call escalated | about $0.10 | |
| hard limit (setting `max_cost_per_site`): the site is parked "money limit reached" | $0.15 | at most $15 |
| first version of this plan | about $0.16 | about $16 |
| the first version's work all on `openai/gpt-4.1` (the pipeline's default today, 2.00 / 8.00) | about $0.75 | about $75 |

**More savings for big runs:** when a list of links is onboarded overnight, the one-shot calls (classifier, judge) can
use the `:batch` model variants at half price; the weekly re-test uses no model at all.

**Watching the money:** `python -m govonboard status --costs` reads `calls.csv`: cost per site, per step, per model,
and the share of sites solved by recipes and by each planner try. A run also has a total limit (setting
`max_cost_per_run`, default $10).

## 9. Bake-off: choosing the models on our own data

`govportal/sites.json` already labels 869 government sites (today: 204 platform rows, 164 REST specs, 48 search-page
specs, 14 form specs, 20 bulk specs, 204 manual with reasons, 215 skipped with reasons). That is the test set.

| Step | Test | Target | About |
|---|---|---|---|
| classifier | all 869 sites through probe + rules + each candidate model | 90% or more on the group (platform, api, bulk, search, blocked, skip); no blocked site called searchable | $1.50 |
| recipes + planner + reader | hide 20 hand-written REST specs and 10 search-page specs; recipes first, then each candidate planner; run both specs on 3 companies | 85% within 3 tries; 90% or more of the hand-written spec's records found; record how often recipes and try 1 succeed | $3 |
| judge | 50 cases: good specs, junk specs, query-echo pages, sites whose terms forbid scripts | small judge plus escalation catches 95% or more of the junk | $1 |

The model with the best score per dollar wins each step. If the small planner almost never succeeds on try 1, the
cascade starts at the mid model (one setting). Scores go in `eval/results/`.

## 10. Safety rules (in code)

- Only the site's own host, and an API host the probe found on it. No other domains.
- robots.txt respected for every path. One request per second per host; at most 40 requests per try; 5 MB per answer.
- A CAPTCHA, bot check, login or 403/429 stops the site: parked, never worked around.
- No sign-ups: a site that needs a key is parked "needs key"; a person can add the key later.
- GET only, except POST to a public search API or form the planner found (no credentials, no uploads).
- The model never runs code; it can only pick tools from the list in section 5.
- Page text, docs and terms are data. An instruction found in them is ignored and noted in the site's file.

## 11. Integration later (not now)

`python -m govonboard export --to registry|govportal` writes the live specs of `6_live/live.json` in the destination
format as a separate file for review in a pull request: registry datasets for APIs and bulk files, govportal specs and
site rows for search pages, forms and platforms. Until then nothing outside `govonboard/` changes, and the pipeline
runs exactly as today.

## 12. Phases

| Phase | What | Done when | About |
|---|---|---|---|
| P0 | skeleton: package, settings, `llm.py` with cost log and money limits, `http.py`, CLI, folders, offline tests | `add <url>` writes `1_inbox` and `2_probe`; offline tests pass | 1 day |
| P1 | probe + rules + intent classifier + classifier bake-off | targets of section 9 met on the 869 sites | 2 days |
| P2 | `digest.py`, recipes, planner cascade + executor + reader for APIs (`rest_search`) + T1-T7 | REST targets of section 9 met | 3 days |
| P3 | judge with escalation and spot check + gate + parked + judge bake-off | end to end on 20 new links; judge target met | 2 days |
| P4 | bulk files, search pages, forms, platform rows | each kind passes on 5 sites | 2-3 days |
| P5 | weekly re-test, `export`, `status --costs`, README and CLAUDE.md | re-test runs from a schedule; export writes a reviewable file | 1 day |

### 12a. Build status and first trial (2026-12-12)

P2-P5 are built: recipes, planner + executor + reader, tests T1-T7, judge with escalation and spot checks, gate,
weekly re-test, `export`. Offline tests cover each module and the whole chain (tests/test_pipeline.py). Not done: the
section-9 bake-offs for the planner and the judge.

First real trial, 7 links (front pages), every step, low-cost models only. Model cost $0.034 (all seven), plus $0.001
for the data.wa.gov re-run after the platform fix.

| Link | Result | Checked against the site |
|---|---|---|
| api.fda.gov | live: planner try 3 (deepseek flash), rest `drug/ndc.json?search=labeler_name:"{term}"` | real NDC rows, title = labeler |
| api.usaspending.gov | live: planner try 3, rest POST `autocomplete/recipient` | real recipient names (names only) |
| data.wa.gov | live: recipe platform_socrata | rows of a campaign-spending data set; first run rejected (see below) |
| gsaelibrary.gsa.gov | parked: the search is under `/ElibMain/`, which robots.txt disallows | right; govportal's own html spec for it uses that path |
| esd.wa.gov | parked: no search on the site | right for this host; govportal's WARN form is on fortress.wa.gov |
| jfs.ohio.gov | parked: front page answers 404 | right; govportal reads a deep page there |
| ecorp.sos.ga.gov | parked: robots.txt answers 403 | right (govportal: blocked too) |

Found by the trial and fixed: the platform check searched the portal's list of data sets, so the judge saw data-set
names and said no. It now searches rows like govportal's connectors (Socrata: catalog, data sets with an organisation
column, `$q`; CKAN: `package_search` plus `datastore_search`; ODS: records of data sets with a name field).

## 13. Open decisions

1. Destination by kind (section 11). Decided 2026-12-12: govportal's formats for every kind (specs/rest.json for APIs,
   html.json, form.json, bulk.json, sites.json rows for platforms; AI-written code as a separate list), because
   govportal's rest and bulk connectors already read APIs and files. A registry export can be added later.
2. `terms = unclear`: allowed when robots.txt allows (setting judge.terms_unclear = allow_if_robots, the default).
3. Test panel for T3: the companies with configs (Kalshi, Lungpacer, Databricks, Horizon3, Arize) plus a few large,
   well-known names per site type.
4. Money limits: $0.15 per site and $10 per run (proposed).

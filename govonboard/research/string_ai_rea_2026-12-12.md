# String (usestring.ai): what REA showed, and how their AI writes connectors

12 December 2026. Sources: a REA run on 11 December 2026 (public pages only), String's public web pages, their Composer
API reference and their open-source repositories. Every number below was checked against those records.

## In short

- String's AI writes a new connector on String's own servers. The browser never sees that work, so REA could not show
  it. What we know about it comes from String's docs and API reference (below).
- Their marketing site (usestring.ai) is plain static pages. Their app (portal.usestring.ai) is a Next.js / React app.
- Their own sign-up page runs several layers of bot and fraud checks, from at least three services.
- For govonboard: copy "find APIs only where the site's own code names them", typed output columns checked by code, and
  repairs that keep the columns. Don't copy stealth browsing, CAPTCHA solving or free-form generated code.

## How String writes a connector (from their docs)

```
 a customer asks: "a feed of X from site Y"
        |
        v
 [1] Is there a ready integration for this site? --yes--> call it (typed actions that use the site's own API)
        | no
        v
 [2] Composer build: an AI agent on String's servers, working with a Bash tool
        map the site (site graph, sitemap, captured XHR calls)
        -> propose columns -> write the scraper code -> test sample rows
        gates on the way: initial query, source picker, schema review, questionnaire, publish review ...
        (a gate the AI can answer itself moves on; a build stops and asks before it spends more than $15)
        |
        v
 [3] Result: a pull request to String's feeds repository (the customer never sees it)
        |
        v
 [4] The feed runs on a schedule through their fetch layer (proxies, stealth browser, CAPTCHA solving)
        |
        |  the site changes or starts blocking
        v
 [5] "Run Failed" queue -> the AI fixes the scraper and keeps the same columns; staff watch "Data Quality"
```

| Part | What it does | Where we saw it |
|---|---|---|
| Site integrations | Ready, typed actions for 70+ sites | usestring.ai home page, llms.txt |
| Composer | Builds a data pipeline from a prompt: feeds in about 14 minutes, median $0.90 a scrape | usestring.ai/composer |
| Self-repair | When a site changes or blocks, it fixes the scraper and keeps the same schema | usestring.ai/composer |
| Gates | 8 kinds: choice, confirm, schema_review, text, source_picker, publish_review, initial_query, questionnaire; `auto_proceed` lets the build pass gates the AI can answer | Composer API reference |
| Bash tool | The build's activity stream shows tool calls named `Bash` | Composer API reference (example) |
| Pull request | Each build has a feeds-repo pull request URL, deliberately hidden from customers | Composer API reference |
| Spend limit | A build stops and asks before going past $15 | String's docs |
| Staff pages | Feed Proposals, Feed Builds, Run Failed, Data Quality, Changelogs, API Tools, Live Config (per table), site graph per domain | The app's own scripts (its list of pages) |
| Fetch choice | Talk simulations pick, per site, among 36 combinations of fetch method, proxy type and header set | `bandit-talk-simulations` repo (a simulation, not proof of what runs in production) |

## What REA saw, page by page

| Page | Scripts | What REA found in the code |
|---|---|---|
| usestring.ai | 3 | Static page: no API calls, no WebMCP tools for AI agents |
| usestring.ai/composer | 5 | `/api/waitlist` (join the waitlist), `/openapi.json`, `/llms.txt`. Composer is by request |
| portal.usestring.ai/sign-up | 26 (Next.js, React) | `/api/region`, `/api/report-client-error`, and three server calls: `signUpOrganization.get`, `search.globalSearch`, `user.getUserDetails` |

## The sign-up page's bot and fraud checks

REA opened the page in a headless browser, waited 8 seconds and typed nothing. The page made 117 requests in about
10 seconds:

| Host | Requests | What it is |
|---|---|---|
| c.usestring.ai | 35 | Their own check script. 12 test requests with made-up header names (x-one ... x-h8, very long names, plus names such as authorization, x-api-key and x-csrf-token), 19 reports, and a "keyring" frame that keeps a signing key in the browser's storage, so the same device can be recognised later even after cookies are cleared |
| portal.usestring.ai | 34 | The app itself (`/api/region` answered that no consent banner is needed) |
| clerk.portal.usestring.ai | 13 | Clerk sign-in |
| p.usestring.ai | 6 | PostHog analytics (collect-everything on, session recording off) |
| api. and cdn.trafficinsight.xyz | 6 | A third-party bot check: a 639 KB script, then a session with a proof-of-work puzzle (difficulty 12) and the details for a WebRTC link to their server, likely to see the visitor's real network address behind a proxy |
| f.usestring.ai | 2 | A 204 KB device-fingerprint script. Its address (`web/v4/<key>?ci=jsl/4.1.7`) has the format of Fingerprint's JS agent, served from String's own subdomain |
| Google, Cloudflare | 5 | Tag manager, ads, web analytics |
| (inside the page) | 15 | data: and blob: loads |

The browser console shows the page testing the browser: Chrome's built-in AI (a text session, language detection),
WebGL, WebGPU, canvas read-backs and thrown "Error: x" stack checks. These are typical fingerprint probes.

Why it matters: a company that sells "get past bot checks" guards its own sign-up (up to $5 of free fetches, no card)
with several layers, probably to stop people farming the free credit. It also shows how many signals a site can use to
tell a script from a browser. Our rule stays: we do not hide; a bot check parks the site.

## What REA could not see

- The Composer agent, its prompts and the code it writes: they run on String's servers.
- Anything behind sign-in (Composer chats, staff pages). We did not sign up. We know the staff page names only because
  the app's public scripts list them.
- REA reads scripts without running them, so its endpoint list is what is written in the code, not what was called.

## What we take for govonboard

Copy:
1. Find APIs only where the site's own page and scripts name them; never guess an address. This is being added to
   govonboard's step 2 (the probe) now.
2. A typed output (the columns as a JSON Schema), examples, hosts and a version in every spec, checked by code.
3. A repair may fix how a site is read but never changes the columns.

Don't copy:
- The stealth tricks (proxies to dodge blocks, CAPTCHA solving): against govonboard's safety rules.
- AI-written code that can reach the network itself. Our safety checks live in `fetch.py`, and such code could skip
  them. Built instead (2026-12-12): AI-written code in a sandbox whose only way to the web is `fetch.py`
  (`sandbox.py`, `stages/s3_code.py`, PLAN.md 5d).
- Code from `powhttp-mcp`. It is AGPL-licensed, so we borrow its ideas only.

## How we ran it

- REA 7.1.0 (npm `rea-agents`, github.com/morluto/rea) on Node 24.24.0 (official build, checksum checked), both kept in a
  temporary folder; the system's Node was not changed.
- Google Chrome headless with an empty, throwaway profile, stopped afterwards.
- Public pages only: usestring.ai, usestring.ai/composer, portal.usestring.ai/sign-up. No sign-up, nothing typed, no
  bot check bypassed. Header values were not recorded; response bodies were kept up to 64 KB.
- Raw REA output (temporary, may be cleared): `/private/tmp/claude-501/s/265108108178/scratchpad/rea_work/` (2.2 MB):
  `home_bundle.json`, `home_webmcp.json`, `composer_bundle.json`, `portal_bundle.json`, `portal_scenario.json`.

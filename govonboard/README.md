# govonboard

A new government website link goes in. Code and small AI models work out how a program can search it for companies,
test that, judge it, and then make it live or park it with the reason. No person in the loop. The design is in
[PLAN.md](PLAN.md).

**Status (2026-12-12):** every step is built: inbox, probe and rules (1-2), recipes, planner + executor and the code
path (3), tests T1-T7 (4), judge (5), gate (6), weekly re-test (7) and `export`. Offline tests cover each module and
the whole chain; the first real-site trial is in PLAN.md section 12. Not done yet: the bake-offs of section 9 for the
planner and the judge.

## Separate from the pipeline

- Nothing in the pipeline imports govonboard, and govonboard imports nothing from the pipeline.
- It only reads `govportal/sites.json`, `govportal/specs/*.json` and `registry/sources.json`, to skip sites already read.
  The bake-off also reads govportal's routing, for its labels.
- Its data lives in `$GOVONBOARD_DIR` (default `$PX_WORK/govonboard`, that is `project-x/work/govonboard`), never in git.
- `export` writes the live specs in govportal's formats to `$GOVONBOARD_DIR/export/` for review in a pull request; it
  never writes inside `govportal/` or `registry/`.

## Commands

```bash
python -m govonboard add https://example.gov/register       # steps 1-2 for one or more links
python -m govonboard run                                     # every link in 1_inbox without a step-2 file
python -m govonboard status --costs                          # sites per step; money per step, model and run
python -m govonboard show example.gov                        # one site's files, short
python -m govonboard eval labels                             # bake-off labels from govportal's 869 sites
python -m govonboard eval classifier --limit 60              # the bake-off on a sample (--probe-only: no model)
python -m govonboard onboard https://example.gov/register   # every step: 1-2, then 3-6 (live or parked)
python -m govonboard spec example.gov                        # steps 3-6 for a site that has its step-2 file
python -m govonboard code https://example.gov/register      # step 3, code path: AI-written connector, then 4-6
python -m govonboard retest                                  # step 7: re-test the live sites that are due
python -m govonboard export                                  # live specs as govportal files, for review
python govonboard/tests/test_govonboard.py                   # offline tests: no internet, no model
```

## Folders in $GOVONBOARD_DIR

| Folder | What is in it |
|---|---|
| `1_inbox/` | one file per link: the cleaned link, and whether govportal or the registry already reads the host |
| `2_probe/` | what code collected about the site, the classifier's answer (rules or model) and the next step |
| `3_spec/` to `6_live/` | later phases |
| `7_parked/` | parked sites with the reason; `parked.csv` lists them; `replaced/` keeps old parking files |
| `calls.csv` | every model call: site, step, model, tokens (cached, reasoning), cost, seconds, ok or the error |
| `cache/` | website answers (7 days) and OpenRouter's model list with prices (7 days) |
| `eval/` | the bake-off's probes and model answers, one file per site and model |

## Safety, in code

- `fetch.py`: only the site's own organisation, robots.txt for every path (a robots.txt answering 401/403/429 means
  nothing is fetched, as in govportal), the site's Crawl-delay honoured up to 120 s, one request per second per host, a
  request budget and a size cap, no cookies, TLS checked, no credentials. A bot check, CAPTCHA, login, 403, 429 or a
  certificate that cannot be checked parks the site; nothing works around them.
- `s2_probe.py`: to find APIs a site advertises in its own code, the probe reads the page's inline scripts and up to
  three of the site's own script files (same organisation only, robots.txt gating each, within the request budget) and
  pulls out URLs by pattern. It never runs the scripts and never calls the endpoints it finds; they are evidence only.
- `sandbox.py` + `sandbox_child.py`: AI-written connector code is read before it runs (imports from a short list,
  nothing starting with "_", no eval/exec/open), then runs in a separate process with an audit hook, CPU and memory
  limits and, on macOS, no network and no file writes. Its only way to the web is `fetch()`, answered by `fetch.py`, so
  every rule above holds for it too; a bot check stops it and parks the site.
- `llm.py`: answers only in a JSON schema, checked again in code; page text is passed as data; money limits per site
  ($0.15) and per run ($10), checked before each call; the OpenRouter key is never printed or written.
- `s2_classify.py`: a model cannot claim a platform the code did not see answer, and cannot overrule a block found by
  the rules (blocked sites never reach the model).

## Models

Every model id is in `settings.json` (OpenRouter ids). Step 2 runs on rules only by default (`models.classifier` is
""; since 2026-12-12 the rules route 340 of govportal's 513 readable sites right, PLAN.md 4b). The probe (version 7) also follows a stub front page's one redirect,
opens the company-search link to check it is open, asks an ArcGIS Hub's search API, and tries the www. twin when a
bare name times out (PLAN.md 4b). Set `models.classifier` to a model id
(`classifier_if_wanted` keeps `openai/gpt-6-luna`) to send the sites the rules cannot settle to the classifier
model. The bake-off of 2026-12-11 (849 sites govportal has labelled, $1.03) chose it: the five
candidates scored within 2 points of each other, and Luna was the cheapest ($0.00016 a site) and the fastest (1.7 s).
Escalation to a bigger model is off: it gained nothing. Results: `eval/results/`.

Low-cost models only: `llm.py` refuses any model above `max_model_price` in `settings.json` ($0.30 input / $1.00
output per million tokens). The code writer's three tries use Luna, Haiku 5.5 and DeepSeek v4.1 Flash.

# govonboard: notes for an AI tool working in this folder

Read PLAN.md (the design) and README.md (commands, folders) first.

## Rules that must stay true

1. Separate package. The pipeline does not import govonboard, and govonboard does not import pipeline code. It only
   reads govportal/sites.json, govportal/specs/*.json and registry/sources.json. eval/classifier.py may import
   govportal.runner, for labels only.
2. The AI writes (JSON specs, or connector code that only runs in sandbox.py) and judges; code decides. Only code
   (rules, tests, gate) puts a site live or parks it. Anything in a model answer that code can check is checked
   (s2_classify.apply_facts, s3_code.judge).
3. Every step leaves a file in its folder.
4. Safety lives in fetch.py and llm.py: one organisation per site, robots.txt, rate limit, size cap, no cookies or
   credentials, bot check/CAPTCHA/login = park, JSON-schema answers, money limits before every call. sandbox.py keeps
   AI-written code behind fetch.py. Never weaken them to make a site work.
5. Models are settings (settings.json), prompts are files (prompts/), answer formats are files (schemas/). Low-cost
   models only: llm.ask refuses a model above settings max_model_price ($0.30 in / $1.00 out per million tokens).
6. Never print or write the OpenRouter key; it stays in company-finder/.env.

## Map

| File | Step |
|---|---|
| stages/s1_inbox.py | 1: clean the link, skip known sites |
| stages/s2_probe.py | 2a: collect evidence (code, five to twelve requests; reads the site's own scripts for API links, never calls them; follows a stub's one redirect, opens the company-search link, ArcGIS Hub check, www. twin on a timeout) |
| stages/s2_classify.py | 2b: rules (first pass); rules only by default, the classifier model when models.classifier is set |
| stages/s2_refine.py | 2b: second pass of the rules (generic signals from the 849 labelled sites; never past a gate) |
| stages/s3_recipes.py | 3: candidate specs from code (saved recipes, platforms, OpenAPI, search forms, code-found endpoints, data files) |
| stages/s3_planner.py, s3_executor.py | 3: planner tries (models.planner) with fixed tools; reader model for trimmed HTML; POST only to code-seen targets |
| stages/s3_code.py | 3, code path: a model writes `search(query, fetch)`, the sandbox runs it, code checks the rows |
| spec_run.py, digest.py | run a spec for one term (every kind, through fetch.py); code readers for JSON, XML, CSV, OpenAPI, HTML |
| stages/s4_tests.py | 4: tests T1-T7 (code) |
| stages/s5_judge.py | 5: judge model, another family than the spec's author; escalation, spot check |
| stages/s6_gate.py | 6: code decides live, retry or park; 6_live/live.json; saves the recipe |
| stages/s7_retest.py | 7: weekly re-test; two failures = broken (back to step 3); blocked = parked at once |
| export.py | live specs in govportal's formats, to $GOVONBOARD_DIR/export/ (never into govportal/) |
| sandbox.py, sandbox_child.py | the locked room for AI-written code; its only way out is fetch.py. Never loosen it |
| pipeline.py | the order of steps (onboard_all, step3to6, code_checked, retest_all), money limits, parking, status |
| fetch.py, llm.py, core.py | polite fetcher, OpenRouter client, settings and folders |
| eval/classifier.py | the step-2 bake-off on govportal's labelled sites |
| tests/test_govonboard.py | offline tests (stand-in website and stand-in OpenRouter) |

## Before and after a change

- Run `python3 govonboard/tests/test_govonboard.py`. It runs every test file in tests/ and must print "all passed".
- After a change to the probe, the rules or the prompt, run `python -m govonboard eval classifier --limit 60` and compare
  with the latest file in eval/results/. Probes and answers are kept, so a re-run only pays for new answers.

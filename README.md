# project-x

Cited evidence about private companies, built from public records: SEC filings that mention the company, Form N-PORT,
Form D and DOL Form 5500. Every number comes from code (string match, table rules, structured records), not from a model.
A language model is used to decide who "it", "its", "they" or "the company" refers to (indirect mentions) and, in the
string-match evidence, whether a printed name is the company.

The output for a company is one workbook, `<Name>_findings.xlsx`: All evidence, Indirect mentions, Indirect test,
About, Holdings (filings), N-PORT holdings, Form D offerings, DOL 401(k). Every row has the value as written in the
source and a link that opens the filing at that text.

## Layout

```
tools/                          getting the data (SEC client: User-Agent, 5 requests/s, retries)
  download_sources.py           step 0 in one command: every source in registry/sources.json (SEC filings + government sources)
  download_filings.py           EDGAR full-text search on the config's names -> dumps/<company>/ + manifest (addresses from the registry)
  download_sec_comments.py      exchanges only (SEC SRO list): rule filings + public comment letters -> the same dumps folder and manifest
  build_formd_db.py             the company's own Form D notices -> input/formd/formd.duckdb
  make_companies_file.py        pipeline/config/<company>.json -> company-finder's companies file
  sec_http.py                   shared SEC access
company-finder/                 finds mentions of a company in filings (string match; optional look-alike check)
pipeline/
  paths.py                      every folder the pipeline reads or writes (environment variables, see below)
  config/<company>.json         everything company-specific (name regex, aliases, CIK, split, 401(k) plan ...)
  string_match.py               string-match evidence from the company card: download -> match -> model check -> workbook
  run_company.py                one command per company: records -> evidence -> prepare -> indirect -> workbook
  sources/nport.py              Form N-PORT: list, download, parse, build nport_holdings.csv
  sources/records.py            N-PORT price marks, DOL Form 5500 rows, Form D offerings
  evidence/                     rule-based evidence (no model)
    evidence_tables.py          reads every filing: table rows, iXBRL tags, N-CEN XML, PDF lines, sentences that name the company
    second_reader.py            second table reader for rows the first one holds back for their layout
    evidence_build.py           grades rows (N-PORT, printed unit), sets aside look-alike filings (finder_verdicts.py)
    evidence_holdings.py        one row per position
    validate_all.py             every number checked against the filing text: printed, unit, date, sums
    evidence_facts.py           dated numbers stated in sentences
    locate.py                   printed page and search text of every row
  prepare_filings.py            each filing with its company-finder mentions (input of the indirect step)
  indirect/                     indirect mentions (language model)
    run_all.py                  runs indirect_mentions.py over all prepared filings of a company
    indirect_mentions.py        trigger words -> rules -> model (GPT-4.1) -> code check -> second model
    scope.py, mentions_map.py, text_llm.py   paragraphs, company mentions per paragraph, model calls
    html_reader/                pinned copy of company-finder's HTML reader, so the paragraphs the indirect step
                                works on (and its page numbers) do not change when company-finder changes
    locate_mentions.py          printed page and highlight link of each indirect mention
  pages.py                      printed page numbers (shared by locate.py and locate_mentions.py)
  findings_excel.py             the findings workbook
registry/sources.json           the source registry: every URL/API the pipeline downloads from, how a file is recognised (unique_key)
                                and when it is fetched again (refresh); read by tools/download_filings.py and govsources (registry/README.md)
govsources/                     DOL, SBIR, SEC IAPD ... read by identifier (EIN, UEI, CRD) as listed in the registry (govsources/README.md)
govportal/                      government websites of the company's countries searched for the company; isolated
                                (never imported by pipeline/), off unless switched on: see govportal/README.md
```

## Folders

Data is never in this repo. Folders are set in `pipeline/paths.py` and can be moved with environment variables:

| Variable | Default | Holds |
|---|---|---|
| `PX_DATA` | the folder above this checkout | `dumps/` and `input/formd/formd.duckdb` |
| `PX_DUMPS` | `$PX_DATA/dumps` | downloaded filings and their manifests, `<company>_nport/nport_holdings.csv` |
| `PX_FINDER_ROOT` | `$PX_DATA` | company-finder runs: `out/<folder>*/` (or `<run>/out/<folder>_*/`) and `input/<company>_input.csv` |
| `PX_WORK` | `<repo>/work` | everything the pipeline builds: `prepared/`, `inputs/<company>/data/`, `out/<company>/` |

## Flow for one company

1. **Config.** Write `pipeline/config/<company>.json` (copy an existing one: name, aliases, `name_regex`, CIK).
2. **Download.**
   `tools/download_filings.py <company>` (and `<company>_ncsr` with `--term` for fund reports),
   `tools/build_formd_db.py <company>`,
   `pipeline/sources/nport.py list|download|build --dump $PX_DUMPS/<company>_nport --out $PX_DUMPS/<company>_nport/nport_holdings.csv`.
3. **String match.** `tools/make_companies_file.py <company>`, then company-finder on each dump folder, writing
   `$PX_FINDER_ROOT/out/<folder>/<folder>_mentions.csv` (with `--llm-disambiguate` it also drops look-alike names and
   lists them in `<folder>_dropped.csv`).
4. **Everything else.** `pipeline/run_company.py <company> --cik ... --name "..." --dest <folder> [--indirect]`:
   records -> evidence (no model) -> prepare -> indirect (only with `--indirect`, costs money) -> workbook.

## String-match evidence (one command, from the company card)

`pipeline/string_match.py` lists every printed mention of the company in its SEC filings, one row per paragraph, each
checked by a language model:

```
python pipeline/string_match.py <company> --card <company card.xlsx> --dest <folder>
```

1. **Card.** Reads the company card workbook: every name of the company and of its group entities is searched; every fact
   of the card is the model's context.
2. **Form D and N-PORT.** Both come from the team database (`pipeline/sources/formd_db.py`: `PX_FORMD_DSN`, or AWS SSM
   with the AWS CLI), never from SEC. When the database does not answer, the run goes on and `summary.json` says so.
3. **Download.** EDGAR full-text search for every searched name, once a day per list of names (`--download` forces it,
   `--no-download` skips it).
4. **String match.** Whole words, any case; text that is not printed in the filing is left out. One row per paragraph
   inside a filing.
5. **Model.** Answers yes, no or unsure for every row, 20 rows per call. The model alone decides; no rule drops a row.
   Answers are kept in `<PX_WORK>/out/<company>/string_match/`, so a repeat run pays only for new rows (a changed card,
   prompt or Form D data asks every row again). The card and the instructions are marked for the provider's prompt cache,
   so the calls of a run after the first read them at a tenth of the input price.
6. **Workbook.** `<Name>_string_match.xlsx`: Evidence (yes), LLM unsure or no (with the reason), Form D, N-PORT and the
   card's own sheets; a summary with counts, tokens and cost beside it.

`--aliases-only` prints the names that are searched; `--scan-only` counts the rows without calling the model. Needs
`OPENROUTER_API_KEY` and `SEC_USER_AGENT`.

## Setup

```
cd company-finder
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp ../.env.example .env        # fill OPENROUTER_API_KEY and SEC_USER_AGENT (or export them)
```

## Example

```
company-finder/.venv/bin/python pipeline/run_company.py databricks \
  --cik 0001587468 --name "Databricks, Inc." --dest ../Databricks_Verification --indirect
```

Steps can be run on their own, e.g. the indirect step for one filing without a model call:

```
company-finder/.venv/bin/python pipeline/indirect/indirect_mentions.py <filing> --mentions <filing>_mentions.csv \
  --filer "<filer>" --filer-implicit off --dry-run
```

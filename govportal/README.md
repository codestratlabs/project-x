# govportal: government websites searched for one company

For a company, `govportal` goes through the master list of government websites (869 websites, `sites.json`), keeps the
ones of the company's countries, asks each one whether it holds records of the company, and saves what it finds.

It is **isolated from the main pipeline**: nothing in `pipeline/`, `tools/` or `deploy/` imports it. `run_company.py`
only starts `python -m govportal run <company> --from-pipeline`, which does nothing while the switch is off (it is on, for the websites in `enabled_hosts`).

## Switch

| Where | What |
|---|---|
| `govportal/settings.json` `"enabled"` | the pipeline step on or off (now **on**) |
| `settings.json` `"enabled_hosts"` | only these websites are searched (now 82 websites, the 53 selected sources); an empty list = every website. `--only` is not narrowed by it |
| `settings.json` `"llm_check"`, `"llm_review"` | the two language-model look-alike checks (now **off**: their default model is costly; set `"model"` before switching them on) |
| env `PX_GOV_PORTALS=1` / `0` | overrides `"enabled"` |
| `run_company.py --gov-portals` / `--skip-gov-portals` | on (or never) for one run |
| `settings.json` `"connectors"` | each connector type on or off (`socrata`, `legistar`, `ckan`, `ods`, `rest`, `html`) |
| env `PX_GOV_CONNECTORS=rest,socrata` | only these connector types |
| `settings.json` `"disabled_hosts"` | websites never called |

`python -m govportal status` prints the switch state.

## Countries

Each website has a country (`sites.json` `country`, from the master list's Level and Jurisdiction): an ISO code
(`US`, `CA`, `GB`, `FR` ...), `EU` for EU institutions, `INTL` for global bodies (GLEIF, World Bank, WIPO).
The company's countries come from its **company card** (`Company Cards .xlsx`, from Form D): where it is incorporated
(`Legal_Entities.jurisdiction_country`) and where its principal place of business is (`Addresses`,
`Company_Card_View.fd_principal_place_of_business_latest`). A run calls only:

- the websites of those countries (a U.S. company: U.S. federal, state and city sites),
- international bodies (`"include_international"`, default on: GLEIF gives the LEI),
- EU institutions when one of the countries is an EU member (`"include_eu"`).

Lungpacer (incorporated in British Columbia, place of business in Pennsylvania) gets Canadian and U.S. sites.
Websites of other countries are listed as `other country` and never called.

The card: `--card <Company Cards .xlsx>`, or env `PX_COMPANY_CARD`, or `<PX_DATA>/input/formd/company_cards_*.xlsx`
(as `pipeline/sources/card_profile.py`). Without a card holding the company's CIK: `--country US,CA`, the config's
`"countries"`, or `--all-countries`; from the pipeline a missing location is a warning and nothing is called.

## Connector types

| Type | Websites | How a company is searched |
|---|---|---|
| `socrata` | open-data portals (data.ny.gov ...) | the portal's catalog (`/api/catalog/v1?domains=`): data sets with an organisation-name column (vendor, payee, business, licensee ...), ranked; the top 25 searched with SoQL `$q`; rows kept when they hold the company's name |
| `legistar` | council legislation (cabq.legistar.com ...) | Web API `matters?$filter=substringof('<name>',MatterTitle)` |
| `ckan` | data.ca.gov, open.canada.ca ... | `package_search` (data sets naming the company) and `datastore_search` in payment / contract / business tables |
| `ods` | BODACC, BOAMP | Opendatasoft `records?where=search(*,"<name>")` |
| `rest` | one spec per API in `specs/rest.json` (SEC, USAspending, FPDS, GLEIF, openFDA, ClinicalTrials.gov, GovInfo ...) | URL or POST template with the name or an identifier |
| `html` | search pages in `specs/html.json` | the result page against a control search for a random word (a page that only repeats the query is not data); robots.txt respected |
| `manual` | CAPTCHA or login, paid, refused scripts, no search URL yet, bulk files only | not called; the reason is in the outputs |
| `skip` | not government, inactive, reference data without company search | not called |

`python -m govportal list --summary` shows how many websites each type serves and why the rest are not searched.

Identifiers first: the EIN (and a UEI or LEI, if given) comes from the company config; USAspending contracts give the
UEI and GLEIF the LEI (only from records that carry the company's own name, not funds or SPVs named after it); specs
that need them (FPDS by UEI) run after.

No duplicate calls: sites the main pipeline already calls, or whose data it already reads, are not searched here
(EDGAR full-text search and submissions, Form 5500 / EFAST2). They are listed as "covered by the main pipeline" in
specs/overrides.json.

Each record is marked `id match` (an identifier), `name match` (a field starts with the company's name),
`mentions name` (the name inside a longer field, e.g. a fund named after the company), `full-text hit` (the API
searched text the record does not carry) or `page mention` (search page).

## Run

```
company-finder/.venv/bin/python -m govportal run databricks --card "Company Cards .xlsx"
company-finder/.venv/bin/python -m govportal run lungpacer --country CA,US --only orgbook.gov.bc.ca,clinicaltrials.gov
company-finder/.venv/bin/python pipeline/run_company.py databricks ... --gov-portals --card "Company Cards .xlsx"
```

Outputs in `<PX_WORK>/out/<company>/govportal/`: `websites.csv` (every website: status, records, requests, note),
`records.csv` / `records.jsonl` (each record, the full JSON in the .jsonl), `requests.csv` (every request, keys
redacted), `identity.json`, `summary.json`, `<Name>_gov_portals.xlsx`. With `--workbook`, the findings workbook gets
"Gov portals" and "Gov portal records" sheets. Answers are cached for 7 days in `<PX_DATA>/govportal_cache/`
(`PX_GOV_CACHE`); `--no-cache` asks again.

Statuses: `data`, `no data` (every request was answered), `incomplete` (nothing found, but some requests failed), `blocked` (403/429 to every request), `unreachable`, `needs key`, `needs identifier`,
`no API`, `robots.txt`, `error`, `manual`, `skip`, `other country`.

## Keys (optional, free sign-up; environment or company-finder/.env, never written to an output)

| Variable | Serves |
|---|---|
| `API_DATA_GOV_KEY` | Regulations.gov, FEC, GovInfo, FAC, FTC, FCC ECFS (without it: `DEMO_KEY`, 30 requests an hour) |
| `SAM_API_KEY` | SAM.gov entities and exclusions |
| `USPTO_API_KEY` | USPTO Open Data Portal |
| `DOL_API_KEY` | DOL enforcement (WHD, OSHA) |
| `TRADE_GOV_KEY` | Consolidated Screening List |
| `CH_API_KEY` | UK Companies House |
| `ABR_GUID` | Australian Business Register |
| `NVD_API_KEY` | NVD (higher rate) |
| `SOCRATA_APP_TOKEN` | Socrata portals (higher rate) |
| `SEC_USER_AGENT` | SEC (required by SEC, as for the pipeline) |

## Files

| File | |
|---|---|
| `sites.json` | the master list, one entry per website (`python -m govportal import-master Gov_Websites_Master.xlsx`) |
| `specs/rest.json`, `specs/html.json`, `specs/ods.json`, `specs/ckan.json` | how each API or search page is asked |
| `specs/overrides.json` | websites kept out on purpose, with the reason |
| `settings.json` | switch, connector types, limits, politeness (one request at a time per host, 0.5 s apart) |
| `core.py` | settings, keys, company, HTTP client (pacing, retries, cache, robots.txt), matching |
| `location.py` | countries of websites and of the company (card) |
| `runner.py` | which connector serves each website; the run |
| `report.py` | outputs and workbook sheets |
| `connectors/` | one module per connector type |
| `tests/test_govportal.py` | offline checks (`python govportal/tests/test_govportal.py`) |

## Overlap with govsources/

`govsources/` (same repo, separate package) reads DOL Form 5500, DOL enforcement, SBIR awards and SEC IAPD by
identifier (EIN, UEI, CRD) and keeps every raw file in a manifest. Its config (`govsources/sources.json`) replaces these
specs here for those sources: `specs/rest.json` `sbir` (the SBIR API answers 403; govsources reads the award file with
the UEI column), `iapd` (govsources adds the firm detail) and `dol_enforcement`. Nothing here was changed: with both
switched on, those three APIs are asked twice.

Not done yet: search URL templates for the 89 search pages and 118 refused-scripts sites that have none
(`manual` with that reason), a bulk-file connector (55 bulk-only sites), a browser for JavaScript-only pages.

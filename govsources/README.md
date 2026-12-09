# govsources: government data sources read by identifier

For a company, `govsources` reads a fixed list of government data sources (DOL, SBIR, SEC IAPD for now) and keeps the
records that belong to the company. **Identifier first**: a record counts as the company's when its EIN, UEI or CRD is
the one in the company config; a record that only carries the company's name is kept as `name match (review)`, never
mixed in. Every file and request is listed in a manifest, raw answers are kept as returned, and values stay as filed.

It is **separate from the rest of the pipeline**: nothing in `pipeline/`, `tools/`, `govportal/` or `deploy/` imports it,
and it only reads the company config (`pipeline/config/<company>.json`) and `pipeline/paths.py`.

## Run

```
company-finder/.venv/bin/python -m govsources list                       # sources and their state
company-finder/.venv/bin/python -m govsources check kalshi               # identifiers and what each source will use
company-finder/.venv/bin/python -m govsources run kalshi                 # every dataset switched on
company-finder/.venv/bin/python -m govsources run kalshi --sources dol sbir/awards --years 2022 2023 2024
company-finder/.venv/bin/python govsources/tests/test_govsources.py      # offline checks
company-finder/.venv/bin/python tools/download_sources.py kalshi        # SEC filings + these sources in one step
```

## Sources (registry/sources.json)

The source list is the shared registry `registry/sources.json` (also read by `tools/download_filings.py` for SEC; see
`registry/README.md`). govsources downloads the datasets whose `runner` is `govsources`. The registry is the configuration: a source has datasets, each with a `kind` (how it is read) and `match` rules.
Switch a source or dataset off with `"enabled": false`; change years, files, URLs or match columns there. No code change.

| Source / dataset | Kind | Match | Access (tested 2026-12-07) |
|---|---|---|---|
| `dol/form5500` | bulk_table | EIN (`SPONS_DFE_EIN`, `SF_SPONS_EIN`) | DOL FOIA ZIPs, Form 5500 + 5500-SF per year (EFAST2 search refuses scripts: 403) |
| `dol/enforcement` | rest_search | name (review) | DOL Data API v4, WHD cases + OSHA inspections; needs `DOL_API_KEY` |
| `sbir/awards` | bulk_table | UEI, else name (review) | SBIR award CSV with a UEI column (~400 MB; the SBIR API answers 403) |
| `sec_iapd/firms` | rest_search | CRD, else name (review) | IAPD JSON API, firm search + firm detail, no key |
| `sec_iapd/individuals` | rest_search | searched person (review) | off until `company.key_people` is filled |

### Adding a source
1. **Same kind** (another published file, another JSON search API): add an entry to `registry/sources.json` (files or search URL,
   match columns, record id, link). `python -m govsources list` and the tests check it.
2. **New kind** (e.g. HTML pages, XLSX files, an API that needs paging): add `connectors/<kind>.py` with
   `run(source, dataset, ident, ctx) -> list[dict]` and register it in `connectors/__init__.py`.
3. **New identifier** (e.g. LEI, DUNS): add it to the company config and to `core.company()` / `MATCH_BY`.

## Company config fields used
`company.ein` (one or a list), `company.uei`, `company.crd`, `company.name_regex`, `name`, `company.legal_name`,
`company.aliases`, `company.key_people`. A dataset whose identifier is missing runs on the name only and says so.

## Outputs

| Where | What |
|---|---|
| `<PX_GOV_BULK>/<source>/` (default `<PX_WORK>/gov_bulk/`) | bulk files, shared by every company, with `<file>.meta.json` (server ETag, Last-Modified, size, sha256); fetched again only as the dataset's `refresh` says (`--refresh` forces it) |
| `<PX_WORK>/out/<company>/govsources/<source>/<dataset>.csv` | kept rows: every column as filed + `_matched_by`, `_matched_value`, `_record_id`, `_link` (+ `_file`, `_year` for files; `_search`, `_term`, `_detail_file` for APIs) |
| `<PX_WORK>/out/<company>/govsources/raw/` | API answers as returned; reused while younger than the dataset's `refresh: days:N` |
| `<PX_WORK>/out/<company>/govsources/manifest.csv` | every download, reuse, scan and request: url, status, file, bytes, sha256, rows scanned and kept |
| `<PX_WORK>/out/<company>/govsources/summary.json` | rows per dataset and per match kind |

## Keys and contact (environment or `company-finder/.env`, never written to an output)
| Variable | For |
|---|---|
| `DOL_API_KEY` | `dol/enforcement` (free key, DOL Open Data Portal) |
| `SEC_USER_AGENT` | the User-Agent of every request (a contact, as SEC asks); a generic one is used when unset |

## Relation to code already in the repo
- `govportal/` (another connector set, searched by name across 869 websites) has REST specs for SBIR, IAPD and DOL
  enforcement. Those overlap with this package; govsources replaces them for these three sources (SBIR by the bulk file
  because the API answers 403, IAPD with the firm detail added, everything matched by identifier). govportal is not
  changed; its overlapping specs are noted in `govportal/README.md`.
- `tools/dol_rows.py` reads the same DOL ZIPs from a local folder into the pipeline's DOL row files (used by
  `pipeline/sources/records.py` for the DOL 401(k) sheet). govsources downloads the ZIPs and keeps the company's rows;
  feeding `records.py` from govsources is a later step.

## Result of the first run (2026-12-08, DOL plan year 2024)
| Company | dol/form5500 | sbir/awards | sec_iapd/firms |
|---|---|---|---|
| kalshi | 2 (EIN) | 0 | 1: Kalshi Securities LLC, CRD 332916 (name, review: an affiliate) |
| horizon3_ai | 2 (EIN) | 0 | 0 |
| arize_ai | 0 | 1 (UEI): Air Force SBIR Phase II, $1,196,635, 2025-07-22 | 0 |

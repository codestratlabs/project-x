# govsources: government data sources read by identifier

For a company, `govsources` reads a fixed list of government data sources (DOL, SBIR, SEC IAPD, USAspending, USCIS for
now) and keeps the records that belong to the company. **Identifier first**: a record counts as the company's when its
EIN, UEI or CRD is the one in the company config; a record that only carries the company's name is kept as
`name match (review)`, never mixed in. Where a file has only the last 4 digits of the tax ID (USCIS), a row whose name
fits *and* whose 4 digits end one of the company's EINs is kept as `id match: ein last 4 + name`, a weaker identifier
match that says what it is. Every file and request is listed in a manifest, raw answers are kept as returned, and values stay as filed.

It is **separate from the rest of the pipeline**: nothing in `pipeline/`, `tools/`, `govportal/` or `deploy/` imports it,
and it only reads the company config (`pipeline/config/<company>.json`) and `pipeline/paths.py`.

## Run

```
company-finder/.venv/bin/python -m govsources list                       # sources and their state
company-finder/.venv/bin/python -m govsources check kalshi               # identifiers and what each source will use
company-finder/.venv/bin/python -m govsources run kalshi                 # every dataset switched on
company-finder/.venv/bin/python -m govsources run kalshi --sources dol sbir/awards --years 2022 2023 2024
company-finder/.venv/bin/python -m govsources run kalshi --sources usaspending uscis sec_iapd/firms    # no large download
company-finder/.venv/bin/python govsources/tests/test_govsources.py      # offline checks
company-finder/.venv/bin/python tools/download_sources.py kalshi        # SEC filings + these sources in one step
```

## Sources (registry/sources.json)

The source list is the shared registry `registry/sources.json` (also read by `tools/download_filings.py` for SEC; see
`registry/README.md`). govsources downloads the datasets whose `runner` is `govsources`. The registry is the configuration: a source has datasets, each with a `kind` (how it is read) and `match` rules.
Switch a source or dataset off with `"enabled": false`; change years, files, URLs or match columns there. No code change.

| Source / dataset | Kind | Match | Access (tested 2026-12-10) |
|---|---|---|---|
| `dol/form5500` | bulk_table | EIN (`SPONS_DFE_EIN`, `SF_SPONS_EIN`) | DOL FOIA ZIPs, Form 5500 + 5500-SF per plan year 2009 to 2025 (EFAST2 search refuses scripts: 403) |
| `dol/schedule_h` | bulk_table | EIN (`SCH_H_EIN`) | DOL FOIA ZIPs `F_SCH_H_<year>_Latest.zip`, 2009 to 2025: plan financials (large plans). Not yet run, see below |
| `dol/schedule_a` | bulk_table | EIN (`SCH_A_EIN`) | DOL FOIA ZIPs `F_SCH_A_<year>_Latest.zip`, 2009 to 2025: insurance contracts and carriers. Not yet run, see below |
| `dol/enforcement` | rest_search | name (review) | DOL Data API v4, WHD cases + OSHA inspections; needs `DOL_API_KEY` |
| `sbir/awards` | bulk_table | UEI, else name (review) | SBIR award CSV with a UEI column (~400 MB; the SBIR API answers 403) |
| `sec_iapd/firms` | rest_search | CRD, else name (review) | IAPD JSON API, firm search + firm detail, no key |
| `sec_iapd/individuals` | rest_search | searched person (review) | off until `company.key_people` is filled |
| `usaspending/awards` | rest_search (POST, paged) | UEI (`Recipient UEI`), else name (review) | api.usaspending.gov, no key: award search by UEI and by each name, six award-type groups, + recipient profile |
| `usaspending/subawards` | rest_search (POST, paged) | UEI (`Sub-Recipient UEI`), else name (review) | the same search with `"subawards": true`: sub-contracts and sub-grants to the company under someone else's prime award |
| `usaspending/mentions` | rest_search (POST, paged) | `mention (review)`, never an award to the company | the same search with the `keywords` filter: awards to other recipients (resellers ...) whose description names the company |
| `uscis/h1b_employers` | bulk_table | EIN last 4 + name, else name (review) | H-1B Employer Data Hub, one CSV per fiscal year 2009 to 2023 (2 to 6 MB each) |

Access notes (2026-12-10):
- **USAspending** `POST /api/v2/search/spending_by_award/` answers 200 without a key. The API wants one award-type group
  per request (contracts, IDVs, grants, direct payments, loans, other), so each term is asked six times; pages of 100
  are read while `page_metadata.hasNext` is true, at most `paging.max_pages` (20) pages per term and group; when that
  cap stops the reading the manifest has a `capped` row. The search reaches back to 2007-10-01 only (an earlier start
  date answers 422) and covers prime awards, not sub-awards. Its text search is loose (`Arize` also returns
  `Solarize`, `AeroPace` returns `Aerospace`): only recipients whose name fits `company.name_regex` are kept. The
  record id is the award id (PIID / FAIN); `_link` is the award's page on usaspending.gov. The recipient profile
  (`GET /api/v2/recipient/<recipient_id>/`: address, parent, UEI, totals) of every kept recipient is saved in `raw/`.
- **USAspending sub-awards**: with `"subawards": true` the same endpoint returns sub-awards (`Sub-Award ID`,
  `Sub-Awardee Name`, `Sub-Recipient UEI`, `Sub-Award Amount`, `Prime Award ID`, `Prime Recipient Name` ...) and
  `recipient_search_text` is compared with the sub-recipient. `award_type_codes` is required (422 without it); asked
  for contracts, IDVs and grants. `_link` is the prime award's page: a sub-award has none of its own.
- **USAspending mentions**: the `keywords` filter finds awards whose record contains a name. It is loose (`Arize` also
  finds `ARIZED`) and looks at fields the answer does not return, so a hit is kept only when its `Description` fits
  `company.name_regex`; hits whose recipient is the company itself (UEI or name) are left to `usaspending/awards`. Every
  row says `mention (review): award text names the company, recipient is another party`: the amounts are money paid to
  the recipient in the row, not to the company, and must never be added to the company's own awards.
- **DOL years and disk** (HEAD of every file, 2026-12-10): plan years 2009 to 2025 exist for all four files; 2008 and
  2026 answer 404. All years together are about 2.7 GB:

  | File | Per year | 2009 to 2025 |
  |---|---|---|
  | `F_5500_SF_<year>_Latest.zip` | 69 MB (2009) rising to 130 MB (2024) | 1.64 GB |
  | `F_5500_<year>_Latest.zip` | 22 to 49 MB | 0.54 GB |
  | `F_SCH_H_<year>_Latest.zip` | 12 to 15 MB | 0.25 GB |
  | `F_SCH_A_<year>_Latest.zip` | 14 to 18 MB | 0.29 GB |

  A file is downloaded only when the disk keeps `defaults.min_free_gb` (1.5) free afterwards; otherwise the manifest
  has a `no space` row for it and the run goes on. `--years` reads fewer years (it applies to every yearly dataset of
  the run, so give it together with `--sources dol`).
- **DOL Schedule H and A**: the EIN and key columns (`ACK_ID`, `SCH_H_EIN`, `SCH_H_PN`; `ACK_ID`, `FORM_ID`,
  `SCH_A_EIN`, `SCH_A_PLAN_NUM`, `INS_CARRIER_NAME`) are taken from DOL's published layout files
  (`F_SCH_H_<year>_Latest_layout.txt`, `F_SCH_A_<year>_Latest_layout.txt`), which name them the same in every year 2009
  to 2025. The data files themselves have not been read yet (no disk on the machine of 2026-12-10): check the first
  run. `ACK_ID` joins a schedule row to its Form 5500 row. Plans that file the 5500-SF have neither schedule.
- **USCIS** has no search API. The yearly files `h1b_datahubexport-<year>.csv` exist for fiscal years 2009 to 2023;
  2024 and later answer 404, the files page is archived, and those years are only in the interactive Data Hub
  (a Tableau view with a manual "Download to Excel"), which this package does not drive. A file exported there by hand
  can be read: save it as `<PX_GOV_BULK>/uscis/h1b_datahubexport-<year>.csv`, add the year to `years`, and add its
  column names to the candidate lists in the registry if they differ. The count columns changed name in 2020
  (`Initial Approvals` -> `Initial Approval` ...): rows keep their columns as filed, so the CSV has both sets.
- **Large files on a poor line**: a download whose connection breaks (seen here as TLS "record layer failure" after a
  few MB of the DOL and SBIR files) is continued from the bytes already on disk (Range + If-Range) and the finished
  size is compared with the server's; it is not started again.

### Adding a source
1. **Same kind** (another published file, another JSON search API): add an entry to `registry/sources.json` (files or search URL,
   match columns, record id, link). `python -m govsources list` and the tests check it.
2. **New kind** (e.g. HTML pages, XLSX files): add `connectors/<kind>.py` with
   `run(source, dataset, ident, ctx) -> list[dict]` and register it in `connectors/__init__.py` and `registry.KINDS`.
3. **New identifier** (e.g. LEI, DUNS): add it to the company config and to `core.company()` / `MATCH_BY`.

`rest_search` covers GET and POST searches, with or without paging (USAspending needed no new kind): see the search
fields in `registry/README.md`. Examples of "same kind, registry only": the DOL schedules (another yearly ZIP with an
EIN column), USAspending sub-awards (the award search with one more body field and other field names) and USAspending
mentions (the `keywords` filter with a `term` match rule). Records that are *about* the company but not *its own*
(mentions) go in a dataset of their own with a `term` rule and its `label`, never into the dataset of its own records.

## Company config fields used
`company.ein` (one or a list), `company.uei`, `company.crd`, `company.name_regex`, `name`, `company.legal_name`,
`company.aliases`, `company.key_people`. A dataset whose identifier is missing runs on the name only and says so.

## Outputs

| Where | What |
|---|---|
| `<PX_GOV_BULK>/<source>/` (default `<PX_WORK>/gov_bulk/`) | bulk files, shared by every company, with `<file>.meta.json` (server ETag, Last-Modified, size, sha256); fetched again only as the dataset's `refresh` says (`--refresh` forces it) |
| `<PX_WORK>/out/<company>/govsources/<source>/<dataset>.csv` | kept rows: every column as filed + `_matched_by`, `_matched_value`, `_record_id`, `_link` (+ `_file`, `_year` for files; `_search`, `_term`, `_detail_file`, the search's `columns` and the whole hit in `_record_json` for APIs) |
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

## Result of the run of 2026-12-10 (configs of this branch: every company has its EIN; all but kalshi a UEI)
**Run here**: `usaspending/*`, `uscis/h1b_employers` (fiscal years 2009 to 2023), `sbir/awards`, `sec_iapd/firms`, and
`dol/form5500` for **plan year 2024 only**. **Not run, left for a machine with about 3 GB free**: `dol/form5500` for the
other plan years (2009 to 2023, 2025), `dol/schedule_h` and `dol/schedule_a` (no year). `dol/enforcement` did not run
(no `DOL_API_KEY`). `sec_iapd/firms`: kalshi 1 name match (Kalshi Securities LLC), the others 0.

| Company | dol/form5500, plan year 2024 only | sbir/awards | usaspending/awards | usaspending/subawards | usaspending/mentions | uscis/h1b_employers |
|---|---|---|---|---|---|---|
| kalshi | 2 (EIN): 401(k) plans of Kalshi Inc and Kalshi Trading LLC | 0 | 0 (names only: no UEI) | 0 | 0 | 1 (EIN last 4 + name): FY2022 |
| databricks | 3 (EIN): plans 001, 501, 502 | 0 | 7 (UEI): Databricks Federal LLC, 5 contracts + 2 IDVs | 0 | 73 mentions: 72 contracts + 1 IDV to 27 other recipients (resellers), 2017 to 2026 | 21 (EIN last 4 + name), FY2014 to FY2023; 1 name match (review) |
| lungpacer | 2 (EIN): welfare plan 501, 401(k) plan 001 | 0 | 2 (UEI): HHS contract, DoD grant; 1 name match (review): SBA loan without a UEI | 0 | 0 | 0 |
| horizon3_ai | 2 (EIN): plan 501 (5500), 401(k) plan 001 (5500-SF) | 0 | 0 of its own; 5 name matches (review) that are other firms (Horizon31, Horizon327 LLC) | 1 (UEI): P139626, $498,310, 2023-09-08, under GSA order 47QFCA22F0019 | 1 mention: a USDA order for "HORIZON3 SOFTWARE" (to review) | 0 |
| arize_ai | 0 | 1 (UEI): Air Force SBIR Phase II | 2 (UEI): two DoD contracts; 19 name matches (review) that are other firms named Arize | 0 of its own; 4 name matches (review): Arize Contracting, another firm | 2 mentions: "ARIZE LYNK LED" lamps, another product (to review) | 1 (EIN last 4 + name): FY2023 |

`dol/schedule_h` and `dol/schedule_a`: not run for any company.

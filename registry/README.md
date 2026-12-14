# registry: every outside source the pipeline downloads from

`sources.json` lists each source (SEC, DOL, SBIR, SEC IAPD, USAspending, USCIS ...) and its datasets: the URLs or API, how they are asked,
how a company's records are recognised, and when a file is downloaded again. It is the stand-in for a `sources` table
in a database later: the code reads it only through `registry/__init__.py` (`load`, `source`, `dataset`), so moving it to
a database changes that module only. `PX_SOURCES=<file>` points to another copy.

**What goes here:** URLs and URL templates, search settings, rate limits, file formats, match rules, `unique_key`, `refresh`,
the program that downloads the dataset (`runner`), and the *name* of the environment variable that holds a key.
**What does not:** secrets, and logic (paging, date-range splitting, short-name learning, parsing) — that stays in code.

| Field | Meaning |
|---|---|
| `runner` | the program that downloads it: `tools/download_filings.py` (SEC filings), `tools/download_sec_comments.py` (an exchange's SEC rule filings and comment letters) or `govsources` |
| `kind` | `sec_fulltext`, `bulk_table` (published files), `rest_search` (JSON API asked per search term, GET or POST, one page or several) |
| `match` | how a record is recognised, identifier rules first: `by` = `ein`, `uei`, `crd` (bulk_table: `columns`; rest_search: the hit's `id`, or `field` = where the hit carries the identifier), `ein_last4` (bulk_table only: `columns` hold the last 4 digits of the tax ID, `name_columns` the name; both must fit -> `id match: ein last 4 + name`), `name` (-> `name match (review)`) |
| `by: term` (rest_search match) | for searches whose hits are about the company without being its own records (a keyword search): a hit is kept under the rule's `label` when one of the rule's `fields` fits the name pattern (without `fields`: every hit); `skip_own: true` leaves out hits that an identifier or name rule of the same dataset recognises as the company's own (another dataset reads those) |
| `defaults.min_free_gb` | a bulk file is downloaded only if the disk keeps this much free afterwards; else the manifest says `no space` and the run goes on |
| `columns`, `name_columns` (in a match) | lists of candidate column names: the first one filled in a row is used, so a column renamed from one year's file to the next needs no code |
| `terms_from` (rest_search) | what is searched, one or a list, in order: `names` (default), `uei`, `ein`, `crd`, `key_people` |
| `search` / `search_common` (rest_search) | the searches of a dataset; `search_common` holds what they share. Per search: `label`, `url`, `items` (where the hits are in the answer), `id` (the record id of a hit), `name` (fields compared with the name pattern), `link_id` (the field put in the dataset's `link`; default `id`), `columns` (fields of the hit copied to the CSV) |
| `method`, `body` (search) | `"POST"` sends `body` as JSON. Placeholders in `url`, `filter` and `body`: `{term}` / `{name}` (the search term), `{page}`, and every key of the search's `vars` (e.g. the award-type codes of one group); a value that is exactly one placeholder keeps its type (number, list) |
| `paging` (search) | `next` = where the answer says another page exists; `max_pages` = the cap (default 20; reaching it is written to the manifest as `capped`) |
| `detail` (rest_search) | `url` fetched for every kept hit, once per id; `id` = the field of the hit that holds that id (default: the record id) |
| `unique_key` | what makes a downloaded file unique: SEC `accession` + `file`; a bulk file its URL (`file`, `year`); an API answer its `request` |
| `refresh` | when a file already on disk is fetched again: `never` (SEC filings never change), `if_changed` (the server's ETag / Last-Modified / size differ, checked with a HEAD request), `days:N` (API answers) |

Download everything for a company: `python tools/download_sources.py <company>` (SEC filings, then the government
sources). Each runner writes a manifest of every file (URL, status, size, sha256). Checked by `registry.check()` at every
load and by `govsources/tests/test_govsources.py`.

Not yet: the check against the copy on S3 before downloading (deploy `download` task); today a file is skipped when it is
on local disk.

## Exchanges: SEC rule filings and comment letters (`sec/comments`)
Only for a company that is an exchange: one of its names or aliases is an organisation on SEC's list of self-regulatory
organisations (e.g. "KalshiEX LLC", "Bitnomial Exchange, LLC"), or `company.sec_sro` names its SRO page. Every rule
filing on the exchange's SRO page (notice + exhibits) and every comment letter on each filing's comments page is
downloaded into the company's SEC folder (`<PX_DUMPS>/<company>/SRO-NOTICE|SRO-EXHIBIT|SEC-COMMENT/`) and added to
`<company>_manifest.csv` with an id `SECWEB-<file>` (no EDGAR accession), so the company finder and the evidence steps
read them like any filing. `tools/download_filings.py` keeps these rows when it rewrites the manifest. Any other company
is skipped (one request: the SRO list).

# registry: every outside source the pipeline downloads from

`sources.json` lists each source (SEC, DOL, SBIR, SEC IAPD ...) and its datasets: the URLs or API, how they are asked,
how a company's records are recognised, and when a file is downloaded again. It is the stand-in for a `sources` table
in a database later: the code reads it only through `registry/__init__.py` (`load`, `source`, `dataset`), so moving it to
a database changes that module only. `PX_SOURCES=<file>` points to another copy.

**What goes here:** URLs and URL templates, search settings, rate limits, file formats, match rules, `unique_key`, `refresh`,
the program that downloads the dataset (`runner`), and the *name* of the environment variable that holds a key.
**What does not:** secrets, and logic (paging, date-range splitting, short-name learning, parsing) — that stays in code.

| Field | Meaning |
|---|---|
| `runner` | the program that downloads it: `tools/download_filings.py` (SEC filings) or `govsources` |
| `kind` | `sec_fulltext`, `bulk_table` (published files), `rest_search` (JSON API per name) |
| `unique_key` | what makes a downloaded file unique: SEC `accession` + `file`; a bulk file its URL (`file`, `year`); an API answer its `request` |
| `refresh` | when a file already on disk is fetched again: `never` (SEC filings never change), `if_changed` (the server's ETag / Last-Modified / size differ, checked with a HEAD request), `days:N` (API answers) |

Download everything for a company: `python tools/download_sources.py <company>` (SEC filings, then the government
sources). Each runner writes a manifest of every file (URL, status, size, sha256). Checked by `registry.check()` at every
load and by `govsources/tests/test_govsources.py`.

Not yet: the check against the copy on S3 before downloading (deploy `download` task); today a file is skipped when it is
on local disk.

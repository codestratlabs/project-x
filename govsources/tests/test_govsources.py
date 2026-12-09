"""Offline checks for govsources (no network): the configuration, identity, matching and the bulk-file reader.

    python govsources/tests/test_govsources.py
"""
from __future__ import annotations

import csv
import io
import re
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from govsources import core  # noqa: E402
from govsources.connectors import KINDS, bulk_table  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


cfg = core.load_sources()
check("sources.json is valid", core.check_sources(cfg) == [])
check("every govsources dataset kind has a connector", all(d["kind"] in KINDS for s, d in core.datasets(cfg, [x["id"] for x in cfg["sources"]])))
check("SEC filings are in the registry and left to tools/download_filings.py",
      core.registry.dataset("sec", "filings")["runner"] == "tools/download_filings.py" and
      all(s["id"] != "sec" for s, _ in core.datasets(cfg, [x["id"] for x in cfg["sources"]])))
check("every dataset says what makes a file unique and when to fetch again",
      all(d.get("unique_key") and d.get("refresh") for s in cfg["sources"] for d in s["datasets"]))
bad = {"defaults": {}, "sources": [{"id": "x", "datasets": [{"id": "y", "kind": "nope", "match": [{"by": "zip"}]}]}]}
check("an invalid source is reported", len(core.check_sources(bad)) >= 2)

ident = {"ein": {"832967353"}, "uei": {"ZJELG4MBDA87"}, "crd": set(), "name_regex": r"\bkalshi", "names": ["Kalshi"], "key_people": []}
rx = re.compile(ident["name_regex"], re.I)
rules = [{"by": "ein", "columns": ["EIN"]}, {"by": "name", "columns": ["NAME"]}]
check("EIN with a dash matches", core.match_row({"EIN": "83-2967353", "NAME": "x"}, rules, ident, rx)[0] == "id match: ein")
check("identifier wins over name", core.match_row({"EIN": "832967353", "NAME": "Kalshi"}, rules, ident, rx)[0] == "id match: ein")
check("name only is a review match", core.match_row({"EIN": "1", "NAME": "KALSHI TRADING"}, rules, ident, rx)[0] == "name match (review)")
check("look-alike name is not matched", core.match_row({"EIN": "1", "NAME": "Arizeke Pharma"}, [{"by": "name", "columns": ["NAME"]}],
                                                       {**ident, "name_regex": r"\barize\b"}, re.compile(r"\barize\b", re.I))[0] == "")
check("UEI compared without case", core.match_row({"UEI": "zjelg4mbda87"}, [{"by": "uei", "columns": ["UEI"]}], ident, rx)[0] == "id match: uei")

with tempfile.TemporaryDirectory() as t:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerows([["EIN", "NAME"], ["832967353", "KALSHI INC"], ["111", "OTHER"]])
    z = Path(t) / "f.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("f.csv", buf.getvalue())
    rows = list(bulk_table.rows_of(z, "zip_csv", "utf-8"))
    check("zip_csv is read as rows", len(rows) == 2 and rows[0]["NAME"] == "KALSHI INC")
    years = bulk_table.files_for({"files": [{"url": "https://x/{year}/a.zip"}], "years": [2023]}, [2024, 2025])
    check("--years overrides the dataset years", [y for _, y, _ in years] == [2024, 2025])

with tempfile.TemporaryDirectory() as t:
    f = Path(t) / "x.zip"

    class H:                                             # a server that answers with fixed headers
        timeout = 1
        def _wait(self): pass
        class s:
            @staticmethod
            def head(url, **kw):
                class R:
                    status_code = 200
                    headers = {"ETag": '"abc"', "Content-Length": "3"}
                return R()
    check("not on disk: download", bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    f.write_bytes(b"abc")
    check("on disk, refresh never: reuse", not bulk_table.need_download(f, "u", "never", H(), False)[0])
    check("on disk, same size as server: reuse", not bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    (Path(t) / "x.zip.meta.json").write_text('{"etag": "\\"old\\"", "size": "3"}')
    check("ETag changed on the server: download", bulk_table.need_download(f, "u", "if_changed", H(), False)[0])
    check("--refresh: download", bulk_table.need_download(f, "u", "never", H(), True)[0])

print(f"failures: {len(FAILS)}")
sys.exit(1 if FAILS else 0)

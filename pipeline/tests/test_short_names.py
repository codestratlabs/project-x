"""tools/download_filings.short_names: the short name a filer defines for the company, learned from its own text.

    python pipeline/tests/test_short_names.py      (no network: only the text reader is tested)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
sys.argv = sys.argv[:1]
from download_filings import short_names  # noqa: E402

CASES = [
    # Dynatrace 10-Q, 2026-11-03: the definition that ties its earnings release ("the Arize acquisition") to Arize AI
    ("Acquisition of Arize AI, Inc. (&#8220;Arize&#8221;) On October 1, 2026, the Company acquired", ["Arize AI"], {("Arize", "Arize AI")}),
    ('<p>Arize AI, Inc.</p> (<b>"Arize"</b>)', ["Arize AI"], {("Arize", "Arize AI")}),
    ("Horizon3 AI, Inc. (“Horizon3”)", ["Horizon3 AI"], {("Horizon3", "Horizon3 AI")}),
    ('Databricks, Inc. ("Databricks")', ["Databricks Inc"], {("Databricks", "Databricks Inc")}),
    # generic defined terms are not the company's short name
    ('Arize AI, Inc., a Delaware corporation (the "Company")', ["Arize AI"], set()),
    ("Arize AI, Inc. (the &#8220;Borrower&#8221;)", ["Arize AI"], set()),
    ('Arize AI, Inc. ("Target")', ["Arize AI"], set()),
    # a one-word name has nothing shorter; repeating the full name teaches nothing
    ('Kalshi Inc. ("Kalshi")', ["Kalshi"], set()),
    ('Arize AI ("Arize AI")', ["Arize AI"], set()),
    # another organisation whose name only contains the company's words is not a definition of the company
    ('Horizon3 Investment Management LLP ("Horizon3")', ["Horizon3 AI"], set()),
]

failures = 0
for text, terms, want in CASES:
    got = short_names(text, terms)
    if got != want:
        failures += 1
        print(f"FAIL {text[:70]!r}: got {sorted(got)}, want {sorted(want)}")
print(f"{len(CASES)} cases, failures: {failures}")
sys.exit(1 if failures else 0)

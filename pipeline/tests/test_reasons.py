"""Why a row is not the company, from the row's own text (finder_verdicts.row_reason / precise). Cases cut from real filings:
Australian Canadian Oil Royalties 10-KSB 0001061288-03-000003 (a PDF text layer that splits "summ arize"), GoAmerica 10-K
0000891092-08-001788 and T. Rowe Price N-CSR 0001206774-19-002278 (the word split in the HTML, shown whole on the page),
Bayer 20-F 0001326932-06-000060, 0001156973-05-000310 and 6-K 0001326932-06-000270 (the Arize rice seed trademark),
Acuity Brands 10-Q 0001144215-24-000044 (the Arize lighting brand, once with its mark, once without).

    python pipeline/tests/test_reasons.py
"""
import ast
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "evidence"))
sys.path.insert(0, str(HERE))
import finder_verdicts as F  # noqa: E402

FAILS = []


def check(name, got, want):
    ok = got == want
    print("OK " if ok else "BAD", name, "" if ok else f"\n    got  {got!r}\n    want {want!r}")
    if not ok:
        FAILS.append(name)


ARIZE, HORIZON3, KALSHI = r"\barize\b", "horizon ?3", r"\bkalshi"
pdf = ("All significant deficiencies in the design or operation of internal controls which could adversely affect the registrant's "
       "ability to record, process, summ arize and report financial data and have identified for the registrant's auditors")
html = "adversely affect the registrant's ability to record, process, summarize and report financial information; and"
rice = "Arizetm is the trademark for our hybrid rice seed offering a high-yield, high quality solution requiring less seeds per hectare."

# 1. letters inside an ordinary word: split by a space in a PDF text layer, or in the filing's code and joined on the page
check("PDF text layer: 'summ arize'", F.row_reason(ARIZE, pdf), ("split", "summ arize"))
check("split in the code, whole on the page: 'summarize'", F.row_reason(ARIZE, html), ("split", "summarize"))
check("... with letters after it: 'summarized'", F.row_reason(ARIZE, "The Statement of Operations is summarized in the following table."),
      ("split", "summarized"))
check("PDF pieces: 's umm arize d'", F.row_reason(ARIZE, "the respective items ar e s umm arize d a s f o ll ow s"), ("split", "umm arize"))
check("a split word, then the name as a name: not split", F.row_reason(ARIZE, "process, summ arize and report. Arize AI, Inc. is a customer."),
      ("", ""))

# 2. the name followed by a trademark mark written as text
check("'Arizetm' (™ read as tm)", F.row_reason(ARIZE, rice), ("brand", "Arizetm"))
check("'Arize(tm)'", F.row_reason(ARIZE, "Arize(tm) is the trademark for our hybrid rice seed."), ("brand", "Arize(tm)"))
check("'Arize®'", F.row_reason(ARIZE, "thanks largely to good business with vegetable seeds and our hybrid seed Arize®."), ("brand", "Arize®"))
check("'Arize™', 'Arize (TM)', 'Arize TM'", [F.row_reason(ARIZE, f"the {x} seed")[1] for x in ("Arize™", "Arize (TM)", "Arize TM")],
      ["Arize™", "Arize (TM)", "Arize TM"])
check("the brand named twice in one row, once with its mark", F.row_reason(ARIZE, "Arize Assets On January 19, 2024, we acquired certain "
      "assets related to Arize® horticulture lighting products."), ("brand", "Arize®"))

# 3. everything else keeps the finder's reason: other names, a capital, a word that merely follows the name
for name, key, text in [("a person", ARIZE, "By: | /s/ Arize Agumadu"), ("a credit union in capitals", ARIZE, "ARIZE FEDERAL CREDIT UNION"),
                        ("another company", ARIZE, "changed its name to Arize Therapeutics, Inc."),
                        ("a split word with a capital (start of a heading)", ARIZE, "Summ arize d Financial Data"),
                        ("a web address", ARIZE, "see arize.com for details"), ("a web address after a word", ARIZE, "contact arize.com"),
                        ("the name in lower case after a common word", KALSHI, "prediction markets such as kalshi or others"),
                        ("... after 'the'", ARIZE, "the arize platform"),
                        ("'Time horizon' and footnote 3", HORIZON3, "Value chain step Time horizon3 Type Description"),
                        ("a missing space after the name", HORIZON3, "while Horizon3and Welton were negative"),
                        ("a name the pattern matches whole ('KalshiEX')", KALSHI, "KalshiEX LLC operates the exchange"),
                        ("'tm' that starts a word", ARIZE, "Arize tmx")]:
    check(f"kept: {name}", F.row_reason(key, text), ("", ""))
check("no name in the row", F.row_reason(ARIZE, "Item 9A. Controls and Procedures"), ("", ""))

# 4. per filing: the reason changes only when every row listed for it agrees; the filings set aside stay the same
look = {"split": "look-alike name: x", "brand": F.NO_MENTION, "mixed": "look-alike name: y", "none": "look-alike name: z", "name": "look-alike name: w"}
texts = {"split": [pdf, html], "brand": [rice], "mixed": ["Arize Assets", "we acquired certain assets related to Arize® horticulture lighting"],
         "name": ["By: | /s/ Arize Agumadu"]}
got = F.precise(look, texts, ARIZE)
check("same filings set aside", sorted(got), sorted(look))
check("every row split: the split-word reason", got["split"],
      'split word: the name pattern matched only letters inside "summ arize", an ordinary word split in the filing\'s text, not a name')
check("every row the name with a mark: the trademark reason (Bayer 20-F row 12)", got["brand"],
      "trademark: the filing prints the name with a trademark mark (\"Arizetm\"): another company's brand or trademark")
check("rows that differ (Acuity: mark in the sentence, none in the table cell): reason kept", got["mixed"], look["mixed"])
check("no row listed: reason kept", got["none"], look["none"])
check("the name as a name: reason kept", got["name"], look["name"])
check("most rows decide the quote", F.precise({"a": "x"}, {"a": [html, html, pdf]}, ARIZE)["a"], F.SPLIT.format("summarize"))

# 5. the workbook shows the reason whole: findings_excel.lookalike_text cuts only a trailing "(e.g. ...)" example
ns = {"re": re}
for node in ast.parse((HERE / "findings_excel.py").read_text(encoding="utf-8")).body:
    if isinstance(node, ast.FunctionDef) and node.name == "lookalike_text":
        exec(compile(ast.Module([node], []), "findings_excel.py", "exec"), ns)
for k in ("split", "brand"):
    check(f"shown as written: {k}", ns["lookalike_text"](got[k], []), got[k])

print("failures:", len(FAILS))
sys.exit(1 if FAILS else 0)

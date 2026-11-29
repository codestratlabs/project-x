"""A PDF's machine-read text that is not words: the text layer of a scanned page reads a notary stamp ("Notarized online
using audio-video communication ... Notary Public") as symbols (Bryan Garnier Securities X-17A-5 0001478318-23-000002,
page 2, row 222 of the Arize AI workbook). Readable text, with a stray misread or with symbols printed text does use, is
not flagged (Kalshi 8-Ks 0001193125-26-061469 and -369668, 424B3 0001213900-26-086707, Roivant 8-K 0001193125-21-284927).

    python pipeline/tests/test_garble.py
"""
import ast
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "evidence"))
import prose_reader as P  # noqa: E402

FAILS = []


def check(name, got, want):
    ok = got == want
    print("OK " if ok else "BAD", name, "" if ok else f"\n    got  {got!r}\n    want {want!r}")
    if not ok:
        FAILS.append(name)


# 1. the stamp, as the scan joined it with the readable lines around the name (Arize AI workbook, All evidence row 222)
STAMP = ("r '~'{;I;// 1&Hni ~ COMHIHk>ttlJU191CS .._.....JO. ?Ol .. o arize on inc using au 10-v1 co communication Notary Publ.fc "
         "This filing** contains (check all applicable boxes): ~ (a) Statement of financial condition.")
check("stamp: 6 noise tokens in 8", P.garble(STAMP), 6)
check("stamp: unreadable", P.unreadable(STAMP), True)
check("stamp: its own kind", P.pdf_kind(STAMP), "pdf unreadable")
NEXT = ("~ COMHIHk>ttlJU191CS .._.....JO. ?Ol .. o arize on inc using au 10-v1 co communication Notary Publ.fc This filing** "
        "contains (check all applicable boxes): ~ (a) Statement of financial condition.")
check("the same stamp seen from the line below: unreadable", P.unreadable(NEXT), True)
for tok in ("'~'{;I;//", "1&Hni", "~", "}", "COMHIHk>ttlJU191CS", ".._.....JO.", "?Ol", "l•l"):
    check(f"noise: {tok}", P.noise_token(tok), True)

# 2. symbols printed text does use, and tokens that count neither way
for tok in ("S&P", "AT&T’s", "~$350", ">$50B", "~2.5×", "P<0.0001", "2016;17:87–97;", "us-gaap:InvestmentOwnedAtFairValue", "401(k)s,",
            "ndhalluin@bryangarnier.com", "filing**", "Arize®.", "(n/k/a", "“[o]ur", "$(27,901)", "U.S.-based", "__________British"):
    check(f"word: {tok}", P.noise_token(tok), False)
for tok in ("|", "$", "—", "......", "____", "..", "D", "o", "(a)", "x"):
    check(f"counts neither way: {tok}", P.noise_token(tok), None)

# 3. readable text is not flagged: a stray misread in a readable line, words the PDF split, symbols in real text
READABLE = {
    "stray misreads (same page)": "**To request confidential treatment of certain portions of this filing, see 17 CFR 240.17a-5{e)(3) or 17 CFR 240.18a-7(d){2), as applicable.",
    "a brace for a bracket": "I, Nicolas D'Halluin swear (or affirm} that, to the best of my knowledge and belief, the financial report pertaining to the firm",
    "words split by the PDF": "I have disclosed, based on m y most recent evaluation, to the registrant's auditors and the audit comm ittee of the registrant's board of directors (or persons performing the equivalent function): a) All significant deficiencies in the design or operation of internal controls which could adversely affect the registrant's ability to record, process, summ arize and report financial data",
    "approximately, more than": "Non-election political markets generated ~$3.5B in 2025. Political and macro contracts hold ~2.5× more open interest than sports contracts on Kalshi. The category: >$50B of prediction-market volume, ~$156 on Polymarket and ~$350 on Kalshi",
    "table row with footnote marks": "Kalshi, Inc. *(C),(D) | 9,352 | 6,044,478",
    "iXBRL tags": "iXBRL tags (scale and sign applied): us-gaap:InvestmentOwnedAtFairValue = 1000000 | us-gaap:InvestmentOwnedBalanceShares = 5000",
    "p-values in a row": "Week 12 †P<0.0001 †P<0.0001 †P<0.0001 †P<0.0001 †P<0.0001 †P<0.0001 †P<0.0001 †P<0.0001 vs placebo",
    "dot leader to a page number": "CAUTIONARY NOTE CONCERNING FORWARD-LOOKING STATEMENTS ....................................................i",
    "form blanks": "__________British Columbia, Canada_____________ (Province or other jurisdiction of incorporation)",
    "ratio table": "Ratio of allowance for loan and lease losses to: Net charge-offs x 1.84 x 2.29 2.18 x 2.61 x 3.04 x",
    "checkbox list read from a scan": "D (c) Statement of income (loss) or, if there is other comprehensive income in the period(s) presented, a statement of comprehensive income (as defined in§ 210.1-02 of Regulation S-X). i!!il (t) Independent public accountant's report",
}
for name, s in READABLE.items():
    check(f"readable: {name}", P.unreadable(s), False)
check("kind: a PDF sentence", P.pdf_kind("Arize Assets On January 19, 2024, we acquired certain assets related to Arize® horticulture lighting products from Current Lighting Solutions, LLC."), "pdf line")
check("kind: a PDF table line", P.pdf_kind("N/K/A ARIZE THERAPEUTICS, INC."), "pdf table line")
check("kind: a dot-leader row", P.pdf_kind("Horizon3 ............................................. 1990 1,354 Bermuda, Caribbean"), "pdf table line")

# 4. the workbook names the kind and labels the text (findings_excel.py is a script: take only its wording)
src = (HERE / "findings_excel.py").read_text(encoding="utf-8")
ns = {}
for node in ast.parse(src).body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", "") in ("SCAN", "NOT_PRINTED", "KIND") for t in node.targets):
        exec(compile(ast.Module([node], []), "findings_excel.py", "exec"), ns)
check("workbook: every PDF kind has a row label", all(k in ns["KIND"] for k in ("pdf line", "pdf table line", "pdf unreadable")), True)
check("workbook: the kind says unreadable", ns["KIND"]["pdf unreadable"][0], "PDF text, unreadable")
check("workbook: the text is labelled not as printed", ns["NOT_PRINTED"],
      "NOT AS PRINTED (scanned page: the PDF's machine-read text is unreadable; the printed words differ): ")
check("workbook: held back with the reason", bool(re.match(r"Held back: scanned page: ", ns["KIND"]["pdf unreadable"][1])), True)

print("failures:", len(FAILS))
sys.exit(1 if FAILS else 0)

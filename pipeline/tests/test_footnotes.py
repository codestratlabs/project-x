"""evidence/footnotes.py: footnote marks of a row and their legends as printed."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evidence"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import footnotes as F  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("OK  " if ok else "FAIL") + f" {name}" + ("" if ok else f"\n     got:  {got!r}\n     want: {want!r}"))


check("marks after a name", F.marks_of("Databricks, Inc. - Series I † (a) (c) (d) | 83,793 | 6,047,341"), ["†", "(a)", "(c)", "(d)"])
check("marks in another cell", F.marks_of("Databricks, Inc. | Software | First Lien(5) - Undrawn | — |"), ["(5)"])
check("marks after a number", F.marks_of("Databricks, Series F, Cost $2,194 (1) (2)(3) 153,273 11,266"), ["(1)", "(2)", "(3)"])
check("two symbols are two marks", F.marks_of("Databricks, Inc., Series C*#(a)(b) | 120,150"), ["*", "#", "(a)", "(b)"])
check("a negative amount is not a mark", F.marks_of("Databricks Inc | 1/5/2032 | 30,583 | (153) | (107)"), [])
check("S+ (SOFR plus) is not a mark", F.marks_of("Databricks, Inc. | First lien senior secured loan | S+ | 5.50%"), [])
text = ("Databricks Inc Series G (b)(c)(d)\n37,815\n(f) Deep Instinct Ltd., (Acquired 09/20/22, cost $0) .........\n(b) Non-income\nproducing security.\n"
        "†\nOn August 8, 2022, Databricks Inc. completed a 3-for-1 stock split.\n(6) Position or portion thereof is an unfunded loan commitment.\n"
        "Statement of Assets and Liabilities\n(c) Separate certifications by the registrant.")
check("legend over two lines", F.legend(text, "(b)", 0), "(b) Non-income producing security.")
check("legend laid out as a table", F.legend(text, "†", 0), "† On August 8, 2022, Databricks Inc. completed a 3-for-1 stock split.")
check("unfunded commitment legend", F.legend(text, "(6)", 0), "(6) Position or portion thereof is an unfunded loan commitment.")
check("a schedule row is not a legend", F.legend(text, "(f)", 0), "")
check("nothing after the next statement", F.legend(text, "(c)", 0), "")
print("failures:", fails)
sys.exit(1 if fails else 0)

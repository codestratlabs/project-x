"""Link text that lands on its own row (evidence/fragments.py, evidence/locate.py), for rows whose first text is printed
elsewhere too. Cases cut from real filings: a SunTrust Bank signature block in PPL's credit agreements (10-K
0000922224-18-000023, exhibits 10(f)4, 10(g)4, 10(h)4: "By:" and "Name:" are printed by every signer, and each exhibit is
a file of its own), and Acuity Brands' DEF 14A 0001144215-24-000112 (Workiva draws every run of text as a box of its own,
and prints the same sentence twice; the first copy breaks its line after "$64").

    python pipeline/tests/test_links.py
"""
import ast
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "evidence"))
sys.path.insert(0, str(HERE))
import fragments as FR  # noqa: E402

FAILS = []


def check(name, got, want):
    ok = got == want
    print("OK " if ok else "BAD", name, "" if ok else f"\n    got  {got!r}\n    want {want!r}")
    if not ok:
        FAILS.append(name)


def ol(pg, own, st, prefix=""):
    r = FR.own_link(pg, own, st, prefix)
    return (r["mode"], r["start"], r["end"])


def row_of(h, cells):
    """('row', start, end) of the <tr> whose cells are exactly these."""
    for m in re.finditer(r"<tr\b[^>]*>(.*?)</tr>", h, re.S):
        if [c.strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", m[1], re.S)] == cells:
            return ("row", m.start(), m.end())
    raise ValueError(cells)


def block(lender, signer, title):
    return (f"<p>{lender}, as a Lender</p><table><tr><td>By:</td><td>/s/ {signer}</td></tr>"
            f"<tr><td>Name:</td><td>{signer}</td></tr><tr><td>Title:</td><td>{title}</td></tr></table>")


# 1. a signature row: its first cell "By:" is printed by every signer
sig = ("<p>IN WITNESS WHEREOF, the parties have caused this Agreement to be executed.</p>"
       + block("PPL ELECTRIC UTILITIES CORPORATION", "John Smith", "Treasurer")
       + block("SUNTRUST BANK", "Arize Agumadu", "Director")
       + block("OTHER BANK", "Jane Doe", "Vice President"))
pg = FR.Page(sig)
check("'By:' is printed by every signer", pg.count("By:"), 3)
check("table row whose first cell is not unique: the cell printed only on this row",
      ol(pg, row_of(sig, ["By:", "/s/ Arize Agumadu"]), "By:"), ("text", "/s/ Arize Agumadu", ""))
check("the row below: its other cell is inside the signature above, so the signature starts a range ending at the row",
      ol(pg, row_of(sig, ["Name:", "Arize Agumadu"]), "Name:"), ("range", "/s/ Arize Agumadu", "Name:"))
check("the first signer's row is the first 'By:': kept", ol(pg, row_of(sig, ["By:", "/s/ John Smith"]), "By:"), ("keep", "", ""))

# 2. the same signature block printed twice: nothing in the second copy's row is printed only there. A text printed once
#    just above starts a range when no other "By:" lies between; else the link opens the filing without a search (never
#    at the first copy)
def second_by(h):
    m = list(re.finditer(r"<tr><td>By:</td><td>/s/ Arize Agumadu</td></tr>", h))[1]
    return ("row", m.start(), m.end())


twice = sig + block("SUNTRUST BANK", "Arize Agumadu", "Director")
check("signature printed again after another signer: the title just above starts a range",
      ol(FR.Page(twice), second_by(twice), "By:"), ("range", "President", "By:"))
back = (block("PPL ELECTRIC UTILITIES CORPORATION", "John Smith", "Treasurer") + block("OTHER BANK", "Jane Doe", "Vice President")
        + block("SUNTRUST BANK", "Arize Agumadu", "Director") * 2)
check("signature printed twice in a row: the second copy's row is a plain link", ol(FR.Page(back), second_by(back), "By:"), ("plain", "", ""))

# 3. Workiva's drawn pages: each line is a box and each run of text in it a box of its own (position: var(--position),
#    --position: absolute set on the page). A browser finds no text that runs over two boxes.
def line(*runs):
    return ('<div style="line-height: 8.2pt; position: var(--position); top: 1pt;">'
            + "".join(f'<span style="font-size: 8.2pt; left: {k}pt; position: var(--position); white-space: pre;">{r}</span>' for k, r in enumerate(runs))
            + "</div>")


wk = ('<div style="--justify: justify; --position: absolute; position: relative; height: 774pt;">'
      + line("§We generated significant cash flow, including &#8212; we invested $64")
      + line("million in capital expenditures, ", "and acquired certain assets of", " Arize horticulture ", "lighting. We increased our dividend")
      + "</div>"
      + '<div style="--justify: justify; --position: absolute; position: relative; height: 774pt;">'
      + line("§We generated significant cash flow, including &#8212; we")
      + line("invested $64 million in capital expenditures, ", "and acquired certain assets of", " Arize horticulture ", "lighting. We")
      + "</div>")
pg = FR.Page(wk)
st = "certain assets of Arize horticulture lighting."
check("a text over several boxes is found nowhere", pg.count(st), 0)
check("a text inside one box is found in both copies", pg.count("Arize horticulture"), 2)
check("'$64 million' runs over a line break in the first copy only", pg.count("$64 million in capital expenditures,"), 1)
names = [m.start() for m in re.finditer("Arize", wk)]
check("drawn page, first copy: the part of its text printed in its own box",
      ol(pg, ("pos", names[0]), st), ("text", "Arize horticulture", ""))
check("drawn page, second copy: a text printed once just above, then its own box",
      ol(pg, ("pos", names[1]), st), ("range", "$64 million in capital expenditures,", "Arize horticulture"))
rel = '<p><span style="position: relative; top: 1pt">alpha</span> beta, <span style="position:absolute">gamma</span> delta</p>'
pg = FR.Page(rel)
check("a box placed relative stays in its line", pg.count("alpha beta,"), 1)
check("a box placed absolute is a block of its own", (pg.count("beta, gamma"), pg.count("gamma delta"), pg.count("gamma")), (0, 0, 1))
check("var(--position) set to static is no box", FR.boxes('<div style="--position: static"><span style="position: var(--position)">x</span></div>'), [])

# 4. locate.py places a row in its own file. NRUC's 10-Q 0000070502-18-000004 holds exhibits 10.1 and 10.2; the signature
#    rows of 10.2 were looked for in 10.1, so their links were never checked and kept the first cell, "By:"
src = (HERE / "evidence" / "locate.py").read_text(encoding="utf-8")
ns = {}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef) and node.name == "own_html":   # locate.py is a script: take only this function
        exec(compile(ast.Module([node], []), "locate.py", "exec"), ns)
with tempfile.TemporaryDirectory() as d:
    files = [Path(d) / x for x in ("q_ex101.htm", "q_ex102.htm", "q_slides.pdf")]
    for f in files:
        f.write_text("x")
    by_url = {"https://www.sec.gov/x/" + f.name: f for f in files}
    oh = ns["own_html"]
    check("locate: a row of the second exhibit is placed in that exhibit", oh("https://www.sec.gov/x/q_ex102.htm", files, by_url), files[1])
    check("locate: a url no manifest names gets the first HTML file, as before", oh("https://www.sec.gov/x/other.htm", files, by_url), files[0])
    check("locate: a row of the PDF has no HTML file", oh("https://www.sec.gov/x/q_slides.pdf", files, by_url), None)

print("failures:", len(FAILS))
sys.exit(1 if FAILS else 0)

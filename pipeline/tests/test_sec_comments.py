"""tools/download_sec_comments.py: which companies are exchanges, and how the SEC pages are read (offline).

    python pipeline/tests/test_sec_comments.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "pipeline" / "evidence"))
import download_sec_comments as C  # noqa: E402

FAILS = []


def check(name, cond):
    print(("OK  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


SROS = [("kalshiex", "KalshiEX LLC"), ("btnl", "Bitnomial Exchange, LLC"), ("ogm", "North American Derivatives Exchange, Inc."),
        ("cfe", "CBOE Futures Exchange"), ("cme", "Chicago Mercantile Exchange")]
check("KalshiEX LLC alias -> kalshiex", C.find_sro(["Kalshi", "Kalshi Inc", "KalshiEX", "KalshiEX LLC"], SROS) == [("kalshiex", "KalshiEX LLC")])
check("bare 'KalshiEX' alias -> kalshiex", C.find_sro(["KalshiEX"], SROS) == [("kalshiex", "KalshiEX LLC")])
check("'Bitnomial' -> Bitnomial Exchange, LLC", C.find_sro(["Bitnomial"], SROS) == [("btnl", "Bitnomial Exchange, LLC")])
check("'Bitnomial Exchange' -> btnl", C.find_sro(["Bitnomial Exchange"], SROS) == [("btnl", "Bitnomial Exchange, LLC")])
check("Arize AI is not an exchange", C.find_sro(["Arize AI", "Arize", "Arize AI, Inc."], SROS) == [])
check("'Cboe' alone is not CBOE Futures Exchange", C.find_sro(["Cboe"], SROS) == [])
check("an unrelated 'Exchange' name is not matched", C.find_sro(["Acme Exchange Corp"], SROS) == [])

idx = '<a href="/rules-regulations/self-regulatory-organization-rulemaking/kalshiex" hreflang="en">KalshiEX LLC</a>'
check("SRO index is read", C.parse_sro_index(idx, "/rules-regulations/self-regulatory-organization-rulemaking/") == [("kalshiex", "KalshiEX LLC")])
row = ('<tr><td>34-106841</td><td>Nov 6, 2026</td><td>SR-KALSHIEX-2026-03</td><td>KalshiEX LLC</td><td>Notice ... '
       '<a href="/files/rules/sro/kalshiex/2026/34-106841.pdf">n</a> <a href="https://www.sec.gov/rules-regulations/public-comments/sr-kalshiex-2026-03">c</a>'
       '<a href="/files/rules/sro/kalshiex/2026/34-106841-ex4.pdf">e</a></td></tr>')
f = C.parse_sro_page("<table>" + row + "</table>")
check("SRO page: one rule filing with notice, exhibit and comments page",
      len(f) == 1 and f[0]["file_number"] == "SR-KALSHIEX-2026-03" and len(f[0]["documents"]) == 2 and f[0]["comments_page"].endswith("sr-kalshiex-2026-03"))
com = ('<tr><td>Nov. 2, 2026</td><td>Public Comment</td><td>Capital Markets Alliance</td>'
       '<td><a href="/comments/SR-OGM-2026-001/srogm2026001-1115859-3971586_0.pdf">x</a></td></tr>')
L = C.parse_comments_page("<table>" + com + "</table>")
check("comments page: letter with date, commenter and link", L == [{"date": "Nov. 2, 2026", "type": "Public Comment", "commenter": "Capital Markets Alliance",
                                                                     "url": "/comments/SR-OGM-2026-001/srogm2026001-1115859-3971586_0.pdf"}])
check("dates as written on the pages", C.iso("Nov. 2, 2026") == "2026-11-02" and C.iso("Sep 18, 2026") == "2026-09-18")
did = C.doc_id("https://www.sec.gov/comments/SR-OGM-2026-001/srogm2026001-1115859-3971586_0.pdf")
check("document id has no underscore and starts SECWEB-", did == "SECWEB-srogm2026001-1115859-3971586-0")
ACC = re.compile(r"(\d{10}-\d{2}-\d{6}|SECWEB-[A-Za-z0-9-]+)")
check("finder_verdicts reads the id back from the file name", ACC.search(f"{did}_srogm2026001-1115859-3971586_0.pdf").group(1) == did)
src = (ROOT / "pipeline" / "evidence" / "finder_verdicts.py").read_text()
check("finder_verdicts accepts SECWEB ids", "SECWEB-" in src)
print(f"failures: {len(FAILS)}")
sys.exit(1 if FAILS else 0)

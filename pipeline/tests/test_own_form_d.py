"""tools/download_filings.py: the company's own Form D notices are not downloaded (own_form_d)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import download_filings as DF  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("OK  " if ok else "FAIL") + f" {name}" + ("" if ok else f": got {got!r}, want {want!r}"))


check("own D notice", DF.own_form_d("D", "1803829", "0001803829"), True)
check("own D/A notice", DF.own_form_d("D/A", "0001803829", "0001803829"), True)
check("another issuer's D (an SPV naming the company) is kept", DF.own_form_d("D", "1999999", "0001803829"), False)
check("the company's own 10-K is kept", DF.own_form_d("10-K", "1803829", "0001803829"), False)
check("no CIK in the config: nothing left out", DF.own_form_d("D", "1803829", ""), False)
print("failures:", fails)
sys.exit(1 if fails else 0)

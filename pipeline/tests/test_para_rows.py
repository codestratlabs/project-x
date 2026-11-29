"""One row per paragraph: join_sentences (evidence/prose_reader.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evidence"))
import prose_reader as PR  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("OK  " if ok else "FAIL") + f" {name}" + ("" if ok else f"\n     got:  {got!r}\n     want: {want!r}"))


blk = "A bought X for $1. The shares vest later. These are expensed. At closing, A also paid X staff $2."
check("not next to each other: marked", PR.join_sentences("A bought X for $1.", "At closing, A also paid X staff $2.", blk),
      "A bought X for $1. […] At closing, A also paid X staff $2.")
blk2 = "A bought X for $1. X staff got $2. Other text."
check("next to each other: joined as printed", PR.join_sentences("A bought X for $1.", "X staff got $2.", blk2), "A bought X for $1. X staff got $2.")
check("already in the row: unchanged", PR.join_sentences("A bought X for $1. X staff got $2.", "X staff got $2.", blk2), "A bought X for $1. X staff got $2.")
check("third sentence after a marked one", PR.join_sentences("A bought X for $1. […] At closing, A also paid X staff $2.", "Done with X.",
                                                            blk + " Done with X."), "A bought X for $1. […] At closing, A also paid X staff $2. Done with X.")
print("failures:", fails)
sys.exit(1 if fails else 0)

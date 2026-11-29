"""Text-fragment links (#:~:text=[prefix-,]text[,-suffix]) that are checked against the page before they are used.

How a browser finds the text (WICG scroll-to-text; checked in headless Firefox on test pages, 27 Nov):
  - the text is found inside ONE block (paragraph, table cell, positioned <div>, line), at word boundaries;
    an invisible zero-width non-joiner (U+200C) printed right after a number counts as part of the word, so "168,950"
    does not match "168,950‌" and the link must carry the U+200C too;
  - a prefix ends just before the text, in the same block or at the end of an earlier block (only whitespace between);
  - a suffix starts just after the text, in the same block or at the start of a later block;
  - the browser scrolls to the FIRST place in the page that fits all parts.
choose() picks the shortest directive whose first place is the row's own number; check() says where a directive lands."""
import html
import re
import urllib.parse

HIDDEN = re.compile(r"(?is)<ix:header\b.*?</ix:header>|<head\b.*?</head>|<(script|style)\b.*?</\1>")
VBLOCK = re.compile(r"<(?:/?(?:p|div|tr|td|th|li|h[1-6]|table|center|section|blockquote|pre|ul|ol|body)\b[^>]*|br\s*/?)>", re.I)
W = r"[\w​‌]"                     # word characters for the boundary test (U+200C: see above)


def blocks(t: str) -> list:
    """[(html offset, text)] of every visible block, in page order. Whitespace collapsed, no-break space as space."""
    t = HIDDEN.sub(lambda m: " " * len(m[0]), t)
    out, last = [], 0
    for m in list(VBLOCK.finditer(t)) + [None]:
        end = m.start() if m else len(t)
        s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", t[last:end])).replace("\xa0", " ")).strip()
        if s:
            out.append((last, s))
        last = m.end() if m else len(t)
    return out


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def first_place(B: list, text: str, prefix: str = "", suffix: str = ""):
    """(block index, start) of the first place in the page that fits the directive, or None."""
    text, prefix, suffix = _ws(text), _ws(prefix), _ws(suffix)
    if not text:
        return None
    pat = re.compile(r"(?<!" + W + ")" + re.escape(text) + r"(?!" + W + ")")
    for i, (_, s) in enumerate(B):
        for m in pat.finditer(s):
            if prefix:
                before = s[:m.start()].rstrip()
                if not before:
                    before = B[i - 1][1] if i else ""
                if not before.endswith(prefix):
                    continue
                k = len(before) - len(prefix)
                if k > 0 and re.match(W, before[k - 1]) and re.match(W, prefix[0]):
                    continue
            if suffix:
                after = s[m.end():].lstrip()
                if not after:
                    after = B[i + 1][1] if i + 1 < len(B) else ""
                if not after.startswith(suffix):
                    continue
                k = len(suffix)
                if k < len(after) and re.match(W, after[k]) and re.match(W, suffix[-1]):
                    continue
            return (i, m.start())
    return None


def target(B: list, pos: int, number: str, name_re, look: int = 40):
    """(block index, start, the number as printed) of the row's number: the first block from the row's place in the
    html (pos) on that prints the number as a word (a U+200C after it is kept) with the company name printed in one of
    the `look` blocks up to it."""
    num = re.compile(r"(?<!" + W + ")" + re.escape(number) + "‌?" + r"(?![\w​])")
    i0 = next((i for i, (o, _) in enumerate(B) if o >= pos), None)
    if i0 is None:
        return None
    i0 = max(0, i0 - 1)
    for i in range(i0, min(len(B), i0 + 4000)):     # EC-38: a long table with empty (U+200B) cells: the row can be thousands of blocks after the table start
        m = num.search(B[i][1])
        if m and any(name_re.search(B[j][1]) for j in range(max(0, i - look), i + 1)):
            return (i, m.start(), m[0])
    return None


def target_text(B: list, pos: int, text: str, look: int = 4000):
    """(block index, start, text) of the first block from the row's place in the html (pos) on that prints `text` as
    whole words (a row with no amount: its printed name)."""
    text = _ws(text)
    if not text:
        return None
    pat = re.compile(r"(?<!" + W + ")" + re.escape(text) + r"(?!" + W + ")")
    i0 = next((i for i, (o, _) in enumerate(B) if o >= pos), None)
    if i0 is None:
        return None
    for i in range(max(0, i0 - 1), min(len(B), i0 + look)):
        m = pat.search(B[i][1])
        if m:
            return (i, m.start(), m[0])
    return None


def _last_words(s: str, n: int) -> str:
    return " ".join(s.split()[-n:])


def _first_words(s: str, n: int) -> str:
    return " ".join(s.split()[:n])


def choose(B: list, tgt) -> tuple:
    """(prefix, text, suffix, verdict) for the row's number at tgt. verdict 'lands on the row' when the browser's first
    place is the row's number, else 'first place is elsewhere: use Ctrl+F' (the most specific directive is returned)."""
    i, st, text = tgt
    s = B[i][1]
    before = s[:st].rstrip() or (B[i - 1][1] if i else "")
    after = s[st + len(text):].lstrip() or (B[i + 1][1] if i + 1 < len(B) else "")
    cands = [("", text, "")]
    for n in (1, 2, 3):
        cands.append((_last_words(before, n), text, ""))
    for n in (1, 2, 3):
        for k in (1, 2):
            cands.append((_last_words(before, n), text, _first_words(after, k)))
    for p, t, sx in cands:
        if p and not p.strip():
            continue
        if first_place(B, t, p, sx) == (i, st):
            return p, t, sx, "lands on the row"
    # EC-38: a cell like "(135)" or "0.1" printed the same way in an earlier row: the whole cell as the text, with words of
    # the cells before and after it (a prefix may end in the block before, a suffix may start in the block after)
    if len(re.sub(r"[\W_]", "", s[:st] + s[st + len(text):])) == 0:
        prev = B[i - 1][1] if i else ""
        nxt = B[i + 1][1] if i + 1 < len(B) else ""
        for n in (1, 2, 3):
            for k in (0, 1, 2):
                p, sx = _last_words(prev, n), _first_words(nxt, k) if k else ""
                if p.strip("\u200b") and first_place(B, s, p, sx) == (i, 0):
                    return p, s, sx, "lands on the row"
    p, t, sx = cands[-1]
    return p, t, sx, "first place is elsewhere: use Ctrl+F"


def choose_in_row(B: list, i: int, name_re, back: int = 15):
    """EC-38: when the row's number is printed the same way in an earlier row, another cell of the same row (walking back
    from the number's block i to the row's name) as the link's text, with words of the cells around it.
    (prefix, text, suffix, 'lands on the row') or None."""
    for j in range(i - 1, max(-1, i - back), -1):
        x = B[j][1]
        if len(x) <= 80 and re.search(r"[A-Za-z0-9]", x):
            prev = B[j - 1][1] if j else ""
            nxt = B[j + 1][1] if j + 1 < len(B) else ""
            for n in (0, 1, 2, 3):
                for k in (0, 1, 2):
                    p, sx = _last_words(prev, n) if n else "", _first_words(nxt, k) if k else ""
                    if (n and not p.strip("\u200b")) or (k and not sx.strip("\u200b")):
                        continue
                    if first_place(B, x, p, sx) == (j, 0):
                        return p, x, sx, "lands on the row"
        if name_re.search(x):
            break                      # the row's name: the row starts here
    return None


def check(B: list, text: str, prefix: str = "", suffix: str = "", tgt=None) -> str:
    fp = first_place(B, text, prefix, suffix)
    if fp is None:
        return "text not found: opens the top of the filing"
    if tgt is None:
        return "found"
    return "lands on the row" if fp == tgt[:2] else "first place is elsewhere: use Ctrl+F"


def enc(x: str) -> str:
    return urllib.parse.quote(x, safe="").replace("-", "%2D")


def directive(prefix: str, text: str, suffix: str) -> str:
    """The part after '#:~:text='."""
    return (enc(_ws(prefix)) + "-," if prefix else "") + enc(_ws(text)) + (",-" + enc(_ws(suffix)) if suffix else "")

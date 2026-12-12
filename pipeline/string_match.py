#!/usr/bin/env python3
"""String-match evidence: every printed mention of the company's aliases in its downloaded SEC filings, one row per
paragraph, each row checked by a language model, written to one workbook.

    python pipeline/string_match.py <company> --card <company card.xlsx> --dest <folder> [--name "Example AI"]

Steps (nothing else decides a row):
  1. card        the company card (S3 Documents card workbook, given by --card). Read from it: the aliases to search
                 (Names_Aliases rows with alias_polarity "alias", plus every spelling the row's notes list after
                 "Also written:"), and the card context for the model (see card_facts / card_context).
                 A card in another layout is read generically (card_facts_any): every sheet with its headers goes to
                 the model, the names and their roles are found by what the columns hold; its Form D offerings come from
                 the team database (formd_from_db).
                 Searched: every name of the company and of its group entities (a group name that contains another
                 searched name is found through it). Anti-aliases and context guards are not searched: they are told to the model.
  2. download    EDGAR full-text search for every searched name and download of the filings found (tools/download_filings.py;
                 files on disk are kept; once a day per list of names, --download forces it, --no-download skips it).
  3. string match   each filing in <PX_DUMPS>/<company>*_manifest.csv (N-PORT and Form D left out) is searched for every
                 alias as whole words (no letter or digit right before or after, also behind a formatting tag; any case;
                 "X AI, Inc." also matches "X AI Inc"). A match inside an HTML tag or a part of the file that is not
                 printed (ix:header, script, display:none) is counted and left out. For each printed mention: its
                 sentence and its paragraph (a table row for a table cell), the text just before and after, its page.
  4. dedup       inside one filing only: one row per paragraph (further sentences of the paragraph join its row with
                 " […] "), and the same paragraph text printed again in the same filing is listed once, with every page.
  5. model       Claude Haiku 5.5 through OpenRouter (--model), reasoning effort high (--effort); rows in batches
                 (--batch, default 20) per call; the whole card context in the system message, each row with the card's
                 own note on its filing when the card has one. Answer per row: a one-sentence reason first, then
                 yes / no / unsure.
  6. workbook    <name>_string_match.xlsx, one file. Sheet "Evidence": rows the model answered yes. Sheet "LLM unsure or no":
                 the others, with its reason. Sheets "Form D filings / offerings / people" and "N-PORT": the company's Form D
                 and its N-PORT positions (one row per fund and filing), both from the team database (never SEC). Sheets "Card - <sheet>": the company card, copied as it is.
                 summary.json beside it: counts of every step, per alias, and the model's calls, tokens and cost.
"""
from __future__ import annotations

import argparse
import bisect
import collections
import concurrent.futures
import csv
import hashlib
import html
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "evidence"))
sys.path.insert(0, str(HERE / "indirect"))
import pages as PG  # noqa: E402  page number printed on the page of a position
import paths as px  # noqa: E402
import prose_reader as PR  # noqa: E402  Doc: blocks, hidden parts, sentence and paragraph of a position
import sentences as S  # noqa: E402
import textlink as TL  # noqa: E402

GAP = r"(?:[\s,.\-&'’/\xa0]|&nbsp;|&#160;|&#xa0;|&amp;|</?(?:b|i|u|em|strong|font|span|a|sup|sub|ix:[a-z]+)\b[^>]*>)+"
SYSTEM = """You check mentions of a company's name that an exact string search found in SEC filings.
You are given the target company's card and numbered ROWS. Each row is one paragraph or table row of an SEC filing that prints
one of the company's names, with the filing's details and the text printed just before and after it.

Judge each row on its own: never carry a verdict, a reading or a context from one row to another. For every row use the card
and the text printed before and after it, not the row's own words alone.
For each row decide one thing: does the name, as used here, stand for the target company?
The card is the company's researched profile: its names, group companies, people, addresses, products, events, investment
vehicles, and notes on SEC filings that name it. Use all of it. When a row comes with the card's note on that same filing, weigh
it, but decide from the row's text.

What stands for the target company:
- The name in any role and in a passing mention as much as in a full description: the subject of the text, an item in a list
  (investments, customers, partners, vendors, tools, competitors, creditors), a line in a biography, a footnote, a table row,
  an example, a point of comparison, the venue where something trades, or the company that a fund, vehicle or contract holds,
  tracks or gives exposure to. What the paragraph is mainly about does not matter.
- What belongs to it: its group companies, units and brands; its products, platform and services wherever another business
  names them, also as a skill, a practice or an area of expertise; its former names and other spellings of its name (other capitals, the name split into its words or broken by
  punctuation) when they are used as a name; its web or e-mail domain; deal or contract terms built on its name when the deal
  or contract is with it.
- A longer company name built on the name (another legal ending, a group or holding name, a share class or series) is the
  target company or one of its group companies, unless the card lists that name as NOT the target company or the text shows a
  different business behind it. That the card does not list a name is not a reason for doubt.
- A holding of the target company through a separate vehicle (a special purpose vehicle, a series LLC, a feeder fund) names
  the target company, even when the card lists the vehicle as a separate issuer. Card notes on how a holding is counted (direct
  or indirect, to be investigated separately) decide how it is added up, not whether the row names the company.
- A filing may call the company listed, traded or newly launched while the card shows it private: a prospectus can be written
  before a listing. That is not a reason for doubt.

What does not stand for the target company (each needs a sign in the text or the card):
- a person's name, or letters inside a person's name or signature;
- a misprint of an ordinary word, a piece of a longer word split by a space, a line break or a hyphen, or ordinary words used
  in their ordinary sense;
- another business's brand, trademark or product that only shares the name;
- another business with the same or a similar name: one the card lists as NOT the target company, or one the text shows doing
  a business that conflicts with what the target company does while nothing in the text ties the name to the target company;
- a name in a filing dated well before the target company was founded, when the text does not tie the name to it;
- a name that scanned or garbled text breaks so that it cannot be read as the name. A name printed whole among readable words
  is decided like any other row, even if other parts of the text are garbled.
The card's notes on reading the context describe situations in which a name means something else: apply such a note only when
the text shows that situation. A note that asks for more proof before a name counts (a vendor, a platform, a document) does not
change who must show what (below). What this filing shows about the name outweighs a general listing in the card: when the filing
shows a different business behind the name, the answer is "no" even if the card lists a vehicle or term with that name.

A mention of the target company is never lost because the text around it is mixed or mistaken: when the text ties the name to
the target company (its products, people, identifiers, deals or other facts of the card), the answer is "yes", even if the same
text also says something about it that is wrong, conflicts with the card or belongs to another company.

Who must show what: "no" needs a sign, in the text or the card, of what else the name stands for. Not knowing is never a reason
for "no" or "unsure". When nothing shows anything else behind the name, it stands for the target company, and the reason says
why: what ties it to the target company, or that it is used as a name in the target company's field and nothing points
elsewhere. This does not make every row "yes": a row that the text shows to be something else is "no".

Answer:
- "yes": the name stands for the target company.
- "no": the text or the card shows that it stands for something else.
- "unsure": only when nothing in the text ties the name to the target company and it stays open whether the name is the target
  company or a different business of the same name, with a sign for each. A text that ties the name to the target company is
  "yes", whatever else it says. A name missing from the card, another spelling, a short row
  (a table line, a heading, a list item) or missing detail is not such a sign.

Answer every row exactly once, by its number. For each, first give the reason in one sentence that quotes the words that decided
it, then the verdict that follows from that reason."""
SCHEMA = {"name": "mention_checks", "strict": True, "schema": {"type": "object", "additionalProperties": False,
          "properties": {"rows": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                         "properties": {"row": {"type": "integer"}, "reason": {"type": "string"},
                                        "verdict": {"type": "string", "enum": ["yes", "no", "unsure"]}},
                         "required": ["row", "reason", "verdict"]}}},
          "required": ["rows"]}}


def card_facts(card: Path) -> dict:
    """Names and facts of the card's company (S3 Documents card). The model gets: Company_Profiles (the card's own profile of every
    part of the card), Names_Aliases (every name with its role), X_Search_Terms, X_SPV_Vehicles and the SEC_Filings rows that carry
    a reading, in full; Company_Card_View, FormD_Offerings and X_FormD_People for the search and the summary. Left out: the card's
    bookkeeping (Sources, Source_Usage, X_Verification_Log, X_Alias_Coverage, Data_Dictionary, Controlled_Enums,
    Normalization_Rules) and SEC_Filings rows that were only listed, never read.
    This is the first card layout (Company_Card_View with company_id, Company_Profiles, Names_Aliases with alias_polarity).
    A card in any other layout is read by card_facts_any, which needs no particular sheet or column."""
    import openpyxl
    wb = openpyxl.load_workbook(card, read_only=True)

    def sheet(name: str) -> list:
        if name not in wb.sheetnames:
            return []
        rows = list(wb[name].iter_rows(values_only=True))
        return [dict(zip(rows[0], r)) for r in rows[1:]] if rows else []
    view = sheet("Company_Card_View")
    first_layout = (view and "company_id" in view[0] and "Company_Profiles" in wb.sheetnames
                    and any(r.get("alias_polarity") for r in sheet("Names_Aliases")))
    if not first_layout:                                        # any other card: read by what its sheets hold
        return card_facts_any(card.name, wb)
    v = view[0]
    cid = v["company_id"]
    names = [r for r in sheet("Names_Aliases") if r.get("company_id") == cid]
    if not any(r.get("alias_polarity") for r in names):
        raise SystemExit(f"{card.name}: Names_Aliases has no alias_polarity column values for {cid}")
    txt = lambda x: re.sub(r"\s+", " ", str(x or "")).strip()   # noqa: E731
    aliases, seen = [], set()                                   # each alias row: its name, then every spelling its notes list
    for r in names:                                             # after "Also written:" ('Horizon 3 AI, Inc.'); one per set of words
        if r.get("alias_polarity") != "alias":
            continue
        also = re.findall(r"'([^']+)'", txt(r.get("notes")).partition("Also written:")[2])
        for a in [txt(r["name"]), *map(txt, also)]:
            k = tuple(re.findall(r"[a-z0-9]+", a.lower()))
            if k and k not in seen:
                seen.add(k)
                aliases.append(a)
    group = [f"{txt(r['name'])} ({txt(r.get('reason'))}; {txt(r.get('required_check'))})" for r in names if r.get("alias_polarity") == "alias_group_entity"]
    group_names = [n for r in names if r.get("alias_polarity") == "alias_group_entity"
                   for n in [txt(r["name"]), *map(txt, re.findall(r"'([^']+)'", txt(r.get("notes")).partition("Also written:")[2]))]]
    anti = [f"{txt(r['name'])}: {txt(r.get('reason'))}. {txt(r.get('required_check'))}" for r in names if r.get("alias_polarity") == "anti_alias"]
    guards = [f"{txt(r['name'])}: {txt(r.get('reason'))}. {txt(r.get('required_check'))}" for r in names if r.get("alias_polarity") == "context_guard"]
    people = [txt(r.get("person_name_as_filed")) + (f" ({txt(r.get('relationships_on_form_d'))})" if r.get("relationships_on_form_d") else "")
              for r in sheet("X_FormD_People")]
    day = lambda x: str(x or "")[:10]                           # noqa: E731
    money = lambda x: f"${float(x):,.0f}" if re.fullmatch(r"\d+(\.\d+)?", str(x or "")) else txt(x)   # noqa: E731
    offs = [r for r in sheet("FormD_Offerings") if r.get("company_id") in (None, cid)]
    formd = [f"{txt(o.get('filing_type'))} filed {day(o.get('filed_date'))}: first sale {day(o.get('first_sale_date_start'))}, {txt(o.get('security_type'))}, "
             f"{money(o.get('amount_offered'))} offered, {money(o.get('amount_sold')) or 'amount not stated'} sold, {txt(o.get('investor_count'))} investors"
             for o in sorted(offs, key=lambda o: day(o.get("filed_date")))]
    le = next(iter(sheet("Legal_Entities")), {})
    legal = (f"{txt(le.get('legal_name'))}, {txt(le.get('entity_form'))} incorporated in {txt(le.get('jurisdiction_state') or le.get('jurisdiction_country'))}"
             + next((f" in {o['year_of_incorporation']}" for o in offs if re.fullmatch(r"\d{4}", str(o.get("year_of_incorporation") or ""))), "")
             + next((f"; Form D industry group: {txt(o['industry_group'])}" for o in reversed(offs) if o.get("industry_group")), "")) if le else ""
    mine = lambda rows: [r for r in rows if r.get("company_id") in (None, "", cid)]   # noqa: E731
    untag = lambda x: re.sub(r"\s*\[S\d+\]", "", txt(x))       # noqa: E731  the card's source tags ([S293]) say nothing to the model
    # the card's own profile: every part of the card (overview, people, entities, places, web, e-mails, events, patents and papers,
    # SEC filings and Form D, market data, open issues, names), one line per field; the list of source ids is left out
    profile = [f"{txt(r.get('section'))} | {txt(r.get('field'))}: {untag(r.get('value'))}" for r in mine(sheet("Company_Profiles"))
               if r.get("field") and r.get("value") not in (None, "") and txt(r.get("field")) != "All sources behind this company"]
    # parts the profile shortens, given in full
    terms = list(dict.fromkeys(f"{txt(r.get('term'))} ({txt(r.get('term_kind'))}" + (f": {txt(r.get('interpretation'))})" if r.get("interpretation") else ")")
                               for r in mine(sheet("X_Search_Terms")) if r.get("term")))
    spvs = list(dict.fromkeys(txt(r.get("vehicle_name")) for r in mine(sheet("X_SPV_Vehicles")) if r.get("vehicle_name")))
    # the card's SEC_Filings rows that say something (a role, a note or an excerpt); rows the card only listed, with no reading, are left out
    secf, by_acc = [], {}
    for r in sheet("SEC_Filings"):
        if r.get("mentioned_company_id") not in (None, "", cid) or not (r.get("mention_role") or r.get("notes") or r.get("evidence_excerpt")):
            continue
        line = (f"{txt(r.get('form_type'))} filed {day(r.get('filing_date_start'))} by {txt(r.get('filer_name'))}: "
                + "; ".join(x for x in (txt(r.get("relationship_to_company")).replace("_", " "), txt(r.get("mention_role")), untag(r.get("notes")),
                                        f'excerpt "{untag(r.get("evidence_excerpt"))[:300]}"' if r.get("evidence_excerpt") else "") if x))
        secf.append(line)
        if r.get("accession_number"):
            by_acc[txt(r["accession_number"])] = line
    return {"company_id": cid, "name": txt(v.get("canonical_name")), "aliases": aliases, "group": group, "group_names": group_names, "anti": anti, "guards": guards, "formd": formd, "legal": legal,
            "profile": profile, "terms": terms, "spvs": spvs, "secf": secf, "secf_by_acc": by_acc,
            "does": txt(v.get("what_company_does")), "address": untag(v.get("formd_address_latest")), "domains": txt(v.get("verified_domains")),
            "ciks": txt(next((x for k, x in v.items() if "cik" in str(k).lower() and x), "")), "people": [p for p in people if p]}


# ---------------------------------------------------------------- a card in any other layout
# Read by what its sheets hold, not by their names: every sheet is taken with its own header row and given to the model whole.
# Nothing below needs a particular sheet or column to exist; what is not found is named in a warning on stderr.
CARD_CELL = " ¦ "                                      # between the cells of a row (the cards' own texts use | and ;)
CARD_ANTI, CARD_GUARD, CARD_GROUP = re.compile(r"anti|exclud|negativ|\bnot\b|collision", re.I), re.compile(r"guard|caution|warning", re.I), \
    re.compile(r"group|affiliat|subsidiar", re.I)


def warn(msg: str) -> None:
    print(f"card: {msg}", file=sys.stderr, flush=True)


def card_facts_any(card_name: str, wb) -> dict:
    """card_facts for a card that is not in the first layout. Generic; every fact about the company goes to the model, in full:
    - every sheet goes with its name, its columns once and every non-empty cell, never cut or sampled. Only what loses
      nothing is shortened: empty cells and columns are skipped, a column with the same value in every row is said once, rows
      that are exactly the same are given once with their count, a long text the card holds several times is written once.
    - left out is only metadata about the card itself, known by header meaning plus content (see metadata()): internal keys
      and hashes, links and titles that only say where a fact was read, places inside a source document, when the card was
      built, method / confidence / verification fields; and sheets that describe the workbook (its columns, its list of
      sources). Dates, links and numbers that are facts of the company stay; a column in doubt stays.
    - in facts["card_reading"] (written to the summary): per sheet the columns kept, the columns dropped, the characters it adds;
      self-check: every distinct non-empty value of every kept column is in the text (a line on stderr if one is missing).
    - structured, found by meaning with fallbacks: the company name; from the sheet of names (sheet name with the word "alias", else
      "name", that lists the company's own name) the names to search, the names that are not the company, the cautions and the group entities, by a column of
      polarity words; without one, by a column that says whom each name belongs to (the company itself: searched; another
      entity: group entity); without either, every name is searched; without a sheet of names, the company name. The
      company's own SEC CIKs (for Form D from the team database): any row of one of its own names with a value labelled CIK."""
    import datetime as dt
    txt = lambda x: re.sub(r"\s+", " ", str(x if x is not None else "")).strip()                      # noqa: E731
    key = lambda x: re.sub(r"[^a-z0-9]+", " ", txt(x).lower()).strip()                                 # noqa: E731

    def val(x) -> str:                                   # a cell as text: white space as one space, a date without an empty time
        if isinstance(x, dt.datetime):
            x = x.isoformat(sep=" ")
        elif isinstance(x, dt.date):
            x = x.isoformat()
        elif isinstance(x, float) and x == int(x) and abs(x) < 1e15:
            x = int(x)
        return re.sub(r"^(\d{4}-\d{2}-\d{2})[ T]00:00:00$", r"\1", txt(x))

    # every sheet: its header row as it is, its rows
    sheets = {}
    for ws in wb.worksheets:
        try:
            rows = [[val(x) for x in r] for r in ws.iter_rows(values_only=True)]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            width = max(map(len, rows))
            rows = [r + [""] * (width - len(r)) for r in rows]
            head, seen_h = [], collections.Counter()
            for i, h in enumerate(rows[0]):
                h = h or f"column {i + 1}"
                seen_h[h] += 1
                head.append(h if seen_h[h] == 1 else f"{h} ({seen_h[h]})")
            sheets[ws.title] = (head, [dict(zip(head, r)) for r in rows[1:]], rows[0])
        except Exception as e:                           # noqa: BLE001  a sheet that cannot be read: said, the rest goes on
            warn(f"{card_name}: sheet {ws.title!r} could not be read ({type(e).__name__}: {e}): NOT in the context")
    if not sheets:
        raise SystemExit(f"{card_name}: no sheet with any cell could be read")
    col = lambda sn, c: [r[c] for r in sheets[sn][1] if r.get(c)]                                       # noqa: E731
    share = lambda xs, f: sum(1 for x in xs if f(x)) / len(xs) if xs else 0.0                           # noqa: E731

    # the company's name
    name = ""
    for sn, (head, body, _) in sheets.items():           # 1. a column of the canonical name
        c = next((h for h in head if re.search(r"canonical", h, re.I) and re.search(r"name|company", h, re.I)), None)
        if c and col(sn, c):
            name = col(sn, c)[0]
            break
    if not name:                                         # 2. a one-row sheet (the card's summary) with a name column
        for sn, (head, body, _) in sheets.items():
            c = next((h for h in head if re.fullmatch(r"(company[ _]?)?name|company", h, re.I)), None)
            if len(body) == 1 and c and body[0].get(c):
                name = body[0][c]
                break
    if not name:                                         # 3. the company most rows are said to belong to
        cnt = collections.Counter(x for sn, (head, _, _) in sheets.items() for h in head
                                  if re.search(r"company|belongs", h, re.I) and not re.search(r"source|type|kind|role|cik|url", h, re.I) for x in col(sn, h))
        name = cnt.most_common(1)[0][0] if cnt else ""
        if name:
            warn(f"{card_name}: no canonical name column; company name taken as the most frequent company value: {name!r}")
    if not name:
        raise SystemExit(f"{card_name}: the company's name was not found in the card (no canonical-name column, no one-row sheet with a name "
                         "column, no company column): this card cannot be used")

    # the names: searched / not the company / cautions / group entities
    aliases, seen, group, anti, guards = [], set(), {}, [], []
    word = lambda sn, w: any(re.fullmatch(w, t, re.I) for t in re.split(r"[^A-Za-z]+", sn))             # noqa: E731
    cands = [s for s in sheets if word(s, r"alias(es)?")] + [s for s in sheets if word(s, r"names?") and not word(s, r"alias(es)?")]
    ns = nc = None

    def add_alias(n: str) -> None:
        k = tuple(re.findall(r"[a-z0-9]+", n.lower()))
        if k and k not in seen:
            seen.add(k)
            aliases.append(n)
    for sn in cands:                                     # the sheet of names: one whose column of names holds the company's own name
        head = sheets[sn][0]
        bad = r"type|kind|normal|key|canon|compact|belongs|owner|method|status|note|source|quote|title|url|flag|valid|date"
        c = (next((c for c in head if col(sn, c) and re.fullmatch(r"(alias[ _]?)?name|alias|name[ _]?alias", c, re.I)), None)
             or next((c for c in head if col(sn, c) and re.search(r"alias", c, re.I) and not re.search(bad, c, re.I)), None)
             or next((c for c in head if col(sn, c) and re.search(r"name", c, re.I) and not re.search(bad, c, re.I)), None))
        if c and any(key(x) == key(name) for x in col(sn, c)):
            ns, nc = sn, c
            break
        warn(f"{card_name}: sheet {sn!r} not taken as the sheet of names (" + ("no column of names" if not c else f"column {c!r} does not hold the company name {name!r}") + ")")
    if ns:
        head, body, _ = sheets[ns]
        all_names = {key(x) for x in col(ns, nc)} | {key(name)}
        pol = next((c for c in head if c != nc and 0 < len(set(col(ns, c))) <= 12 and max(map(len, col(ns, c))) <= 40
                    and any(CARD_ANTI.search(x) or CARD_GUARD.search(x) for x in set(col(ns, c)))), None)
        own = None if pol else next((c for c in head if c != nc and any(key(x) == key(name) for x in col(ns, c))
                                     and share(col(ns, c), lambda x: key(x) in all_names) >= 0.7
                                     and share(body, lambda r: key(r.get(c)) == key(r.get(nc))) < 0.9), None)
        if pol:
            warn(f"{card_name}: names from sheet {ns!r}, column {nc!r}; the role of each name from column {pol!r}")
        elif own:
            warn(f"{card_name}: names from sheet {ns!r}, column {nc!r}; no polarity column. Column {own!r} says whom a name belongs to: "
                 f"the names of {name!r} and of its other entities (group entities) are all searched")
        else:
            warn(f"{card_name}: names from sheet {ns!r}, column {nc!r}; no polarity column and no column saying whom a name belongs to: "
                 "EVERY listed name is searched")
        for r in body:
            n = r.get(nc)
            if not n:
                continue
            role, owner = (r.get(pol) or "") if pol else "", (r.get(own) or "") if own else ""
            if pol and CARD_ANTI.search(role):
                anti.append(n)
            elif pol and CARD_GUARD.search(role):
                guards.append(n)
            elif (pol and CARD_GROUP.search(role)) or (own and owner and key(owner) != key(name)):
                group.setdefault(owner or n, [])
                if n != (owner or n):
                    group[owner or n].append(n)
            else:
                add_alias(n)
    else:
        warn(f"{card_name}: no sheet of names found (a sheet named with 'alias' or 'name' that lists the company's own name): "
             f"only the company name {name!r} is searched")
    if not aliases:
        if ns:
            warn(f"{card_name}: no name to search by found in sheet {ns!r}: the company name {name!r} is searched")
        add_alias(name)
    own_names = {key(name)} | {key(a) for a in aliases} | {key(o) for o in group} | {key(m) for xs in group.values() for m in xs}
    group_names = [n for o, xs in group.items() for n in (o, *xs)]
    group = [o + (f" (also written: {'; '.join(xs)})" if xs else "") for o, xs in group.items()]

    # the company's own CIKs: a row of one of its own names with a value labelled CIK (by its header, or by a cell of the row)
    ciks, has_formd = [], any(re.search(r"form[ _]?d", sn, re.I) for sn in sheets)
    for sn, (head, body, _) in sheets.items():
        for r in body:
            if key(next((x for x in r.values() if x), "")) not in own_names:    # the row is about one of the company's own names (its first cell)
                continue
            labelled = any(len(x) < 80 and re.search(r"\bCIK\b|central index key", x, re.I) for x in r.values())
            for c in head:
                if re.fullmatch(r"\d{4,10}", r[c]) and (re.search(r"(^|[^a-z])cik([^a-z]|$)", c, re.I) or (labelled and re.fullmatch(r"0\d{9}", r[c]))):
                    if r[c].zfill(10) not in ciks:
                        ciks.append(r[c].zfill(10))

    # what is metadata about the card or the record, not a fact of the company (when unsure, a column is kept)
    parts = lambda x: [p for p in x.split(" || ") if p]                                                # noqa: E731
    is_url = lambda x: all(re.match(r"https?://", p) for p in parts(x))                                # noqa: E731
    is_key = lambda x: bool(re.fullmatch(r"[A-Za-z]{1,8}[-_ ]?[0-9A-Fa-f]*\d[0-9A-Fa-f]*|[0-9A-Fa-f]{32,}", x))   # noqa: E731  C013, LE_0007, GS-3824cb0b2f68, a hash
    sheet_names = {key(sn) for sn in sheets}
    key_cols = {(sn, c): set(col(sn, c)) for sn, (head, _, _) in sheets.items() for c in head if share(col(sn, c), is_key) >= 0.8}
    skip = {}
    for sn, (head, body, _) in sheets.items():
        if len(body) >= 5 and any(share(col(sn, c), lambda x: key(x) in sheet_names) >= 0.6 and len(set(col(sn, c))) >= 3 for c in head):
            skip[sn] = "describes the workbook: a column of it lists the card's own sheet names"
        elif (any(len(ids) == len(body) >= 5 and sum(1 for (s2, _), o in key_cols.items() if s2 != sn and o <= ids) >= 2 for (s1, _), ids in key_cols.items() if s1 == sn)
              and any(share(col(sn, c), is_url) >= 0.8 for c in head)):
            skip[sn] = "the list of sources: its keys are the ones the other sheets point to, with links"
        elif re.fullmatch(r"sources?|source[ _]?(list|usage|registry)|(data[ _]?)?dictionary|(controlled[ _]?)?enums?|read[ _]?me|change[ _]?log", sn.strip(), re.I):
            skip[sn] = "describes the workbook (generic sheet name)"
    listed = [sn for sn, why in skip.items() if why.startswith("the list of sources")]
    source_urls = {p for sn in listed for r in sheets[sn][1] for x in r.values() for p in parts(x) if re.match(r"https?://", p)}
    source_words = {key(x)[:40] for sn in listed for r in sheets[sn][1] for x in r.values() if len(x) >= 50 and not is_url(x)}

    def metadata(sn: str, c: str) -> str:
        """The rule by which a column is metadata ('' when it is data)."""
        vals = col(sn, c)
        distinct = set(vals)
        if share(vals, is_key) >= 0.8 and re.search(r"(^|[ _])(ids?|keys?|uuid|guid|sha\d*|hash|md5)($|[ _])", c, re.I) and (
                len(distinct) == len(sheets[sn][1]) or any(distinct <= o for (s2, _), o in key_cols.items() if s2 != sn) or all(len(x) >= 32 for x in distinct)):
            return "internal key, pointer to a row of the card's own tables, or hash"
        if share(vals, is_url) >= 0.8:
            if source_urls and share([p for x in vals for p in parts(x)], lambda p: p in source_urls) >= 0.8:
                return "provenance link: the links of the card's list of sources"
            if re.search(r"(^|[ _])(sources?|provenance|citation|evidence|reference)($|[ _])", c, re.I):
                return "provenance link (header says source)"
            return ""
        long = [x for x in vals if len(x) >= 50]
        if source_words and len(long) >= 0.8 * len(vals) and share(long, lambda x: key(parts(x)[0])[:40] in source_words) >= 0.8:
            return "pointer to the source document: repeats titles of the card's list of sources"
        if re.search(r"locator|pinpoint", c, re.I):
            return "place inside the source document (page, path)"
        if re.search(r"retriev|created|updated|modified|ingest|fetched|crawl|scrap|loaded[ _]at|observed[ _]at$|(^|[ _])run([ _]|$)|version", c, re.I) and (
                share(vals, lambda x: bool(re.match(r"\d{4}-\d{2}-\d{2}", x))) >= 0.8 or len(distinct) <= 6):
            return "when or by which run the card was built"
        if re.search(r"verif|confiden|review|(^|[ _])method($|[ _])|eligib|sensitiv|stale|(^|[ _])tier($|[ _])|(^|[ _])flag($|[ _])", c, re.I) and len(distinct) <= 6 \
                and max(map(len, distinct)) <= 40:
            return "extraction method, confidence, verification or review field"
        return ""

    # a long text printed more than once in the kept cells: written once under a mark, the mark alone where it occurs again
    keep = {sn: [c for c in head if col(sn, c) and not metadata(sn, c)] for sn, (head, _, _) in sheets.items() if sn not in skip}
    times = collections.Counter(r[c] for sn, cs in keep.items() for r in sheets[sn][1] for c in cs if len(r[c]) >= 80)
    mark = {}

    def cell(x: str) -> str:
        if times.get(x, 0) < 2:
            return x
        if x in mark:
            return mark[x]
        mark[x] = f"[T{len(mark) + 1}]"
        return f"{mark[x]} {x}"

    lines, audit = [], {}
    for sn, (head, body, head_row) in sheets.items():
        if sn in skip:
            audit[sn] = {"sheet_left_out": skip[sn], "rows": len(body)}
            continue
        full = keep[sn]
        const = {c: body[0][c] for c in full if len(body) >= 2 and len({r[c] for r in body}) == 1}
        cols = [c for c in full if c not in const]
        out = [f"SHEET {sn}: {len(body)} rows"]
        out += [f"Column {c} = {cell(x)} in all {len(body)} rows" for c, x in const.items()]
        if cols:
            out.append(f"Rows, cells in this order ({CARD_CELL.strip()} between cells, nothing where a cell is empty): {CARD_CELL.join(cols)}")
            cnt = collections.Counter(tuple(r[c] for c in cols) for r in body)
            for cells, n in cnt.items():
                if any(cells):
                    out.append(re.sub(r"(?:\s*¦)+\s*$", "", CARD_CELL.join(map(cell, cells))) + (f"  (this exact row {n} times)" if n > 1 else ""))
        audit[sn] = {"rows": len(body), "chars_in_context": sum(len(x) + 1 for x in out), "columns_kept": full,
                     "columns_dropped_as_metadata": [c for c in head if col(sn, c) and c not in full]}
        lines += out + [""]
    if mark:
        lines.insert(0, "A text that the card holds more than once is written once, after a mark like [T1]; a cell that holds only the mark holds that same text.")
    # self-check: every distinct non-empty value of every kept column is in the text
    text = re.sub(r"\s+", " ", "\n".join(lines))
    values = {r[c] for sn, cs in keep.items() for r in sheets[sn][1] for c in cs if r[c]} | {c for cs in keep.values() for c in cs}
    missing = sorted(x for x in values if x not in text)
    if missing:
        warn(f"{card_name}: self-check FAILED: {len(missing)} of {len(values)} values of the kept columns are not in the context: " + " || ".join(m[:120] for m in missing[:50]))
    return {"layout": "sheets", "company_id": "", "name": name, "aliases": aliases, "group": group, "group_names": group_names, "anti": anti, "guards": guards, "formd": [], "legal": "",
            "profile": lines, "terms": [], "spvs": [], "secf": [], "secf_by_acc": {}, "does": "", "address": "", "domains": "", "ciks": "; ".join(ciks),
            "own_ciks": ciks, "card_has_formd_sheet": has_formd, "people": [],
            "card_reading": {"sheets": audit, "texts_written_once": len(mark), "distinct_values_checked": len(values), "values_missing": len(missing)}}


def from_db(cache: Path, get, limit: int, refresh: bool) -> tuple:
    """(data, error) of one question to the team database: kept in `cache`, asked again only with --refresh-db or when the
    file is not there. The question runs in a thread with a time limit: the run goes on whatever happens."""
    import threading
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8")), ""
    box = {}

    def run():
        try:
            box["data"] = get()
        except BaseException as e:                           # noqa: BLE001  SystemExit too: the run must go on
            box["error"] = f"{type(e).__name__}: {e}"
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(limit)
    if "data" not in box:
        if cache.exists():                                   # a refresh that failed: the rows fetched before are used
            return json.loads(cache.read_text(encoding="utf-8")), f"not refreshed ({box.get('error', f'no answer in {limit} s')}): the rows fetched before are used"
        return None, box.get("error", f"no answer in {limit} s")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(box["data"], ensure_ascii=False, default=str), encoding="utf-8")
    return box["data"], ""


def formd_from_db(facts: dict, work: Path, refresh: bool = False) -> None:
    """Form D of the company's own CIKs from the team database (sources/formd_db.py: RDS, never SEC). The rows go to the
    workbook's Form D sheets (facts["formd_sheets"]) for every card; they go to the model's context (facts["formd"],
    facts["people"]) only for a card that carries no Form D sheet itself. The fetched rows are kept in
    <work>/formd_db_<cik>.json. Whatever goes wrong (no CIK in the card, the database not reached) is a warning and
    facts["formd_note"]: the run goes on."""
    in_context = facts.get("layout") == "sheets" and not facts.get("card_has_formd_sheet")
    ciks = facts.get("own_ciks") or [c.zfill(10) for c in dict.fromkeys(re.findall(r"(?<!\d)\d{4,10}(?!\d)", facts.get("ciks", "")))]
    facts["formd_sheets"] = {}
    if not ciks:
        facts["formd_note"] = "no CIK of the company found in the card: Form D not fetched"
        warn(facts["formd_note"])
        return
    sys.path.insert(0, str(HERE / "sources"))
    notes, lines, people = [], [], {}
    money = lambda x: f"${float(x):,.0f}" if re.fullmatch(r"\d+(\.\d+)?", str(x if x is not None else "")) else ""   # noqa: E731
    for cik in ciks:
        def get(cik=cik):
            import formd_db
            return formd_db.fetch(cik)
        data, err = from_db(work / f"formd_db_{cik}.json", get, 240, refresh)
        if data is None:
            notes.append(f"CIK {cik}: Form D NOT fetched from the team database ({err})")
            warn(notes[-1])
            continue
        try:
            import formd_db
            shaped = formd_db.shape(data)
            filings, persons = shaped["in_FORMD_filings"][1], shaped["in_FORMD_people"][1]
        except Exception as e:                           # noqa: BLE001
            notes.append(f"CIK {cik}: the database rows could not be read ({type(e).__name__}: {e})")
            warn(notes[-1])
            continue
        for title, k in (("Form D filings", "in_FORMD_filings"), ("Form D offerings", "in_FORMD_offerings"), ("Form D people", "in_FORMD_people")):
            cols, rws = shaped[k]
            facts["formd_sheets"].setdefault(title, (cols, []))[1].extend({**r, "cik": r.get("cik") or cik} for r in rws)
        for f in filings:
            offered = money(f.get("total_offering_amount_usd")) or ("indefinite amount" if str(f.get("offering_amount_indefinite")) == "True" else "amount not stated")
            inv = f.get("investors_already_invested")
            lines.append(f"{f.get('issuer_name') or ''} (CIK {cik}), {f.get('form')} filed {f.get('filing_date')}: first sale {f.get('date_of_first_sale') or 'not stated'}, "
                         f"{f.get('securities') or 'security type not stated'}, {offered} offered, "
                         f"{money(f.get('total_amount_sold_usd')) or 'amount not stated'} sold, {inv if inv is not None else 'not stated'} investors")
        for p in persons:
            n = re.sub(r"\s+", " ", str(p.get("name") or "")).strip()
            if n:
                rel = people.setdefault(n.lower(), [n, []])[1]       # the same person in other capitals: once
                rel += [x for x in str(p.get("relationship") or "").split("; ") if x and x not in rel]
        notes.append(f"CIK {cik}: {len(filings)} Form D filings, {len(persons)} related-person rows" + (f" ({err})" if err else ""))
    if in_context:
        facts["formd"], facts["people"] = lines, [n + (f" ({', '.join(rel)})" if rel else "") for n, rel in people.values()]
        facts["formd_note"] = "; ".join(notes)
    else:
        facts["formd_note"] = "context: the card's own Form D facts; sheets from the team database: " + "; ".join(notes)


NPORT_TABLE = "pipeline_dev.nport_positions"   # the team database's N-PORT table per company (by its Form D CIK): one row per fund and filing; PX_NPORT_TABLE names another
NPORT_QUERY = """
out = {"key": ARGS["key"],
       "rows": rows("select * from " + ARGS["table"] + " where cik = any(%s) order by report_date, fund_name, accession_number, kind", (ARGS["ciks"],))}
"""


def nport_from_db(facts: dict, work: Path, refresh: bool = False) -> None:
    """N-PORT of the company from the team database (never SEC), for the workbook's N-PORT sheet: facts["nport"] =
    (columns, rows) and facts["nport_note"]. The rows are the team's table of the company's positions, found by the
    company's CIKs: one row per fund and filing. Structured rows: no model reads them. Kept in <work>/nport_db.json
    (asked again when the CIKs change, or with --refresh-db)."""
    import os
    sys.path.insert(0, str(HERE / "sources"))
    table = os.environ.get("PX_NPORT_TABLE", NPORT_TABLE)
    if not re.fullmatch(r"[A-Za-z_][\w.]*", table):
        raise SystemExit(f"PX_NPORT_TABLE {table!r} is not a table name")
    ciks = facts.get("own_ciks") or [c.zfill(10) for c in dict.fromkeys(re.findall(r"(?<!\d)\d{4,10}(?!\d)", facts.get("ciks", "")))]
    facts["nport"] = ([], [])
    if not ciks:
        facts["nport_note"] = "no CIK of the company found in the card: N-PORT not fetched"
        warn(facts["nport_note"])
        return
    key = f"{table}|{sorted(ciks)}"
    cache = work / "nport_db.json"
    if cache.exists() and json.loads(cache.read_text(encoding="utf-8")).get("key") != key:
        refresh = True                                       # other CIKs than last time

    def get():
        import formd_db
        return formd_db.query(NPORT_QUERY, {"table": table, "ciks": ciks, "key": key})
    data, err = from_db(cache, get, 300, refresh)
    if data is None or data.get("key") != key:
        facts["nport_note"] = f"N-PORT NOT fetched from the team database ({(err or 'the rows kept are for other CIKs').splitlines()[0][:300]})"
        warn(facts["nport_note"])
        return
    rws = [{k: (v.strip() if isinstance(v, str) else v) for k, v in r.items()} for r in data["rows"]]
    facts["nport"] = (list(rws[0]) if rws else [], rws)
    last = max((str(r.get("filing_date") or "")[:10] for r in rws), default="")
    facts["nport_note"] = f"{len(rws)} rows from {table} (CIK {', '.join(ciks)}; filings to {last or 'none'})" + (f" ({err})" if err else "")


def alias_re(alias: str, raw: bool) -> re.Pattern:
    """The alias as whole words: its words in order, with spaces / punctuation (in raw HTML also inline tags and
    entities) between them, and no letter or digit right before or after."""
    if re.search(r"[^\W\d_]", re.sub(r"[A-Za-z]", "", alias)):        # a name with letters of another script: its own words in order;
        words = re.findall(r"\w+", alias)                             # the word-edge rule only where the name starts or ends in A-Z / 0-9
        edge = lambda ch, look: look if re.fullmatch(r"[A-Za-z0-9]", ch) else ""   # noqa: E731
        return re.compile(edge(words[0][0], r"(?<![A-Za-z0-9])") + r"[\W_]+".join(map(re.escape, words)) + edge(words[-1][-1], r"(?![A-Za-z0-9])"), re.I)
    words = re.findall(r"[A-Za-z0-9]+", alias)
    gap = GAP if raw else r"[\s,.\-&'’/]+"
    return re.compile(r"(?<![A-Za-z0-9])" + gap.join(map(re.escape, words)) + r"(?![A-Za-z0-9])", re.I)


def search_names(facts: dict) -> tuple:
    """(names searched, names found through another searched name). Searched: every name the card gives the company and
    its group entities (not the names the card says are NOT the company, and not its cautions). A group name that
    already contains another searched name as whole words ("Acme Federal LLC" beside "Acme") needs no search of its own:
    every text that prints it is found by the name inside it."""
    key = lambda n: tuple(re.findall(r"\w+", n.lower()))   # noqa: E731
    own, seen = [], set()
    for n in facts["aliases"]:
        seen.add(key(n))
        own.append(n)
    extra = []
    for n in facts.get("group_names", []):
        if key(n) and key(n) not in seen:
            seen.add(key(n))
            extra.append(n)
    kept, through = list(own), []
    for n in sorted(extra, key=lambda n: (len(key(n)), len(n))):       # shorter names first: a longer one can be found through them
        by = next((m for m in kept if alias_re(m, False).search(n)), None)
        if by:
            through.append(f"{n} (found by {by})")
        else:
            kept.append(n)
    return own + [n for n in extra if n in kept], through


def download(co: str, names: list, work: Path, force: bool) -> str:
    """The filings to read: EDGAR full-text search for every searched name (tools/download_filings.py: all forms from 2001,
    N-PORT and Form D left out, files already on disk kept, each filer's own short name for the company searched too).
    Run once a day per list of names (<work>/downloaded.json), again with --download. Returns a note for the summary."""
    import datetime as dt
    import subprocess
    mark, today = work / "downloaded.json", dt.date.today().isoformat()
    last = json.loads(mark.read_text(encoding="utf-8")) if mark.exists() else {}
    if not force and last.get("names") == sorted(names) and last.get("date") == today:
        return f"searched and downloaded earlier today: {last.get('result', '')}"
    cmd = [sys.executable, str(HERE.parent / "tools" / "download_filings.py"), co, "--only-terms", "--skip-forms", ",".join(sorted(LEFT_OUT_FORMS)), "--skip-all-files"]
    for n in names:
        cmd += ["--term", n]
    r = subprocess.run(cmd, capture_output=True, text=True)
    tail = (r.stdout.strip().splitlines() or [""])[-1]
    if r.returncode != 0:
        note = f"DOWNLOAD FAILED (exit {r.returncode}): {(r.stderr.strip().splitlines() or [tail])[-1][:300]}: the filings already on disk are read"
        warn(note)
        return note
    mark.write_text(json.dumps({"names": sorted(names), "date": today, "result": tail}, ensure_ascii=False), encoding="utf-8")
    return tail


def inside_word(t: str, a: int, b: int) -> bool:
    """The match t[a:b] is a piece of a longer printed word: formatting tags sit inside the word ("under<b>stand</b>"
    prints "understand"), so the letter before or after it is hidden behind a tag in the file."""
    before = html.unescape(PR.INLINE.sub("", t[max(0, a - 400):a]))
    after = html.unescape(PR.INLINE.sub("", t[b:b + 400]))
    return bool(re.search(r"[A-Za-z0-9]$", before) or re.match(r"[A-Za-z0-9]", after))


def row_text(doc, pos: int):
    """(start, text) of the table row that holds pos: its cells joined with ' | '. None when pos is not inside an open
    row (the last <tr> before it is already closed)."""
    a = doc.t.rfind("<tr", 0, pos)
    if a < 0 or max(doc.t.find("</tr", a, pos), doc.t.find("</table", a, pos)) >= 0:
        return None
    z = min([k for k in (doc.t.find("</tr", pos), doc.t.find("</table", pos), doc.t.find("<tr", pos)) if k >= 0] or [len(doc.t)])
    cells = [PR.clean(c).strip() for c in re.split(r"<t[dh]\b[^>]*>", doc.t[a:z])[1:]]
    return a, " | ".join(c for c in cells if c), z


def tiny_para(doc, span: tuple, pos: int, end: int):
    """(place, sentence, paragraph) of a name in a text layer too small to read (a slide's text printed under its
    picture): its sentence, and the whole sentences within 1,200 characters of the name."""
    a, b = span
    before, after = PR.clean(doc.t[a:pos]), PR.clean(doc.t[pos:b])
    full, i = before + after, len(before)
    j = i + len(PR.clean(doc.t[pos:end]))
    s0, s1 = S.bounds(full, i, j)
    lo, hi = max(0, i - 1200), min(len(full), j + 1200)
    lo = min(S.bounds(full, lo)[1], s0) if lo else 0             # whole sentences only: the cut one at each end is left out
    hi = max(S.bounds(full, hi - 1)[0], s1) if hi < len(full) else hi
    return (a, lo), full[s0:s1].strip(), full[lo:hi].strip()


def after_text(doc, end: int) -> str:
    """The printed words just after a paragraph (context for the model only)."""
    s = PR.HIDDEN.sub(" ", doc.t[end:end + 6000])
    return PR.clean(re.sub(r"^[^<]*>", " ", s) if s[:1] != "<" else s).strip()[:600]


def before_text(doc, start: int) -> str:
    """The printed words just before a paragraph (context for the model only)."""
    s = PR.HIDDEN.sub(" ", doc.t[max(0, start - 6000):start])
    return PR.clean(re.sub(r"^[^<]*>", " ", s)).strip()[-600:]


def html_mentions(t: str, one: re.Pattern, names: list) -> tuple:
    """([mention], hidden count) of one HTML filing."""
    t = re.sub(r"</?(?:table|tr|td|th)\b", lambda x: x[0].lower(), t, flags=re.I)
    if not one.search(t):
        return [], 0, None
    doc, out, hidden = PR.Doc(t), [], 0
    breaks = PG.breaks_of(t)
    for m in one.finditer(t):
        if inside_word(t, m.start(), m.end()):
            hidden += 10**6                                     # counted apart (see scan): not a whole word
            continue
        x = doc.mention(m.start(), m.end())
        if x["kind"] == "hidden":
            hidden += 1
            continue
        printed = PR.clean(m[0]).strip()
        j = bisect.bisect_left(doc.bstart, m.start())
        end = doc.bstart[j] if j < len(doc.bstart) else len(doc.t)   # where the name's block ends
        if x["kind"] == "sentence" or x["kind"] == "list item":
            place, para = doc.para_start(m.start()), x["block"]
        elif x["kind"] == "hidden text":
            place, x["sentence"], para = tiny_para(doc, x["span"], m.start(), m.end())
            end = x["span"][1]
            x["kind"] = "text layer under a picture, too small to read"
        elif doc.in_cell(m.start()) and row_text(doc, m.start()):
            place, para, end = row_text(doc, m.start())
            x["kind"] = "table row"
        else:
            place, para = doc.block_start(m.start()), x["block"]
            x["kind"] = "heading or label"                      # a "table cell" whose row is already closed is not in a table
        if len(para) > 6000:                                    # a very long row: the 6,000 characters around the name
            k = max(para.find(printed), 0)
            para = ("…" if k > 3000 else "") + para[max(0, k - 3000):k + 3000] + ("…" if k + 3000 < len(para) else "")
        out.append({"pos": m.start(), "alias": which(printed, names), "printed": printed, "kind": x["kind"], "sentence": x["sentence"] or printed,
                    "paragraph": para or x["sentence"] or printed, "place": place, "before": before_text(doc, place[0] if isinstance(place, tuple) else place),
                    "after": after_text(doc, end), "page": PG.page_at(t, breaks, m.start())})
    return out, hidden, doc


def which(printed: str, names: list) -> str:
    """The card's alias a printed name is (the longest that matches all of it, else the longest inside it)."""
    full = [a for a, rx in names if rx.fullmatch(printed)]
    part = [a for a, rx in names if rx.search(printed)]
    return max(full or part or [printed], key=len)


def pdf_mentions(p: Path, one: re.Pattern, names: list) -> list:
    import pypdfium2
    out = []
    pdf = pypdfium2.PdfDocument(str(p))
    for i in range(len(pdf)):
        txt = pdf[i].get_textpage().get_text_range().replace("￾", "-").replace("\r", "")
        for m in one.finditer(txt):
            if re.search(r"[A-Za-z]-\s*\n\s*$", txt[:m.start()]) or re.match(r"-\s*\n\s*[a-z]", txt[m.end():]):
                continue                                        # a word broken over two lines with a hyphen ("under-" / "stand")
            a = max(txt.rfind("\n\n", 0, m.start()), m.start() - 1500, 0)
            z = txt.find("\n\n", m.end())
            z = min(len(txt) if z < 0 else z, m.end() + 1500)
            para = re.sub(r"\s+", " ", txt[a:z]).strip()
            k = max(para.lower().find(re.sub(r"\s+", " ", m[0]).lower()), 0)
            printed = re.sub(r"\s+", " ", m[0])
            out.append({"pos": i * 10**7 + m.start(), "alias": which(printed, names), "printed": printed, "kind": "pdf text", "page": i + 1, "pdf_page": i + 1,
                        "sentence": S.sentence_at(para, k, k + len(printed)), "paragraph": para, "place": (i, a),
                        "before": re.sub(r"\s+", " ", txt[max(0, a - 600):a]).strip(), "after": re.sub(r"\s+", " ", txt[z:z + 600]).strip()})
    return out


def xml_mentions(t: str, one: re.Pattern, names: list) -> list:
    out = []
    for m in one.finditer(t):
        a, z = t.rfind(">", 0, m.start()) + 1, t.find("<", m.end())
        z = len(t) if z < 0 else z
        if t.rfind("<", 0, m.start()) > t.rfind(">", 0, m.start()):
            continue                                            # inside a tag
        val = re.sub(r"\s+", " ", html.unescape(t[a:z])).strip()
        tag = re.search(r"<([\w:.-]+)[^>]*>$", t[:a])
        printed = re.sub(r"\s+", " ", m[0])
        out.append({"pos": m.start(), "alias": which(printed, names), "printed": printed, "kind": "xml value", "sentence": val[:32000],
                    "paragraph": (f"<{tag[1]}> " if tag else "") + val[:6000], "place": a, "before": "", "after": "", "page": "data file, no pages"})
    return out


def link(url: str, doc, B: list, m: dict) -> tuple:
    """(link, where it lands): a text-fragment link to the printed name when the browser's first place for it is this
    mention, else the filing's own link."""
    if m["kind"] == "pdf text":
        return f"{url}#page={m['pdf_page']}", "PDF page"
    if doc is None or m["kind"] == "xml value":
        return url, "top of the filing"
    tgt = TL.target_text(B, m["pos"], m["printed"], look=3)
    if tgt:
        p, t, sx, verdict = TL.choose(B, tgt)
        if verdict == "lands on the row":
            return f"{url}#:~:text={TL.directive(p, t, sx)}", "the mention"
    return url, "top of the filing (search the name with Ctrl+F)"


SCAN_V = "1"                                         # raise when the reading of a filing changes: cached readings are then redone


# N-PORT holdings are not wanted in this sheet; the company's own Form D comes from AWS (the card), not from SEC files
LEFT_OUT_FORMS = {"NPORT-P", "NPORT-P/A", "D", "D/A"}


def scan(co: str, facts: dict) -> tuple:
    """(raw mentions, per-filing counts) of every filing in the company's manifests. The reading of each file is kept in
    <work>/scan_cache (by file, its size and date, and the aliases), so a second run or a run stopped half-way reads only
    the files not read yet."""
    cache = px.OUT / co / "string_match" / "scan_cache"
    cache.mkdir(parents=True, exist_ok=True)
    names = [(a, alias_re(a, False)) for a in facts["search"]]
    one = re.compile("|".join(alias_re(a, True).pattern for a in sorted(facts["search"], key=len, reverse=True)), re.I)
    one_txt = re.compile("|".join(alias_re(a, False).pattern for a in sorted(facts["search"], key=len, reverse=True)), re.I)
    raw, files, seen = [], [], set()
    for man in sorted(px.DUMPS.glob(f"{co}*_manifest.csv")):
        folder = px.DUMPS / man.name.replace("_manifest.csv", "")
        for r in csv.DictReader(open(man, encoding="utf-8")):
            p = folder / r["file"]
            if r["sec_url"] in seen:
                continue
            seen.add(r["sec_url"])
            f = {"form": r["form"], "filer": re.sub(r"\s+", " ", r["filer"]).strip(), "date": r["file_date"], "url": r["sec_url"], "file": str(p),
                 "status": "", "mentions": 0, "hidden": 0, "in_word": 0}
            files.append(f)
            if r["form"].strip().upper() in LEFT_OUT_FORMS:
                f["status"] = "form left out: N-PORT and Form D are not part of this sheet"
                continue
            if not p.exists():
                f["status"] = "file not downloaded"
                continue
            st = p.stat()
            cf = cache / (hashlib.sha1(f"{SCAN_V}|{p}|{st.st_size}|{int(st.st_mtime)}|{sorted(facts['search'])}".encode()).hexdigest() + ".json")
            if cf.exists():
                d = json.loads(cf.read_text(encoding="utf-8"))
                f.update(d["f"])
                raw.extend(d["raw"])
                continue
            ext, doc, B, ms, n0 = p.suffix.lower(), None, None, [], len(raw)
            if ext in (".htm", ".html", ".txt"):
                ms, h, doc = html_mentions(p.read_text(encoding="utf-8", errors="ignore"), one, names)
                f["in_word"], f["hidden"] = divmod(h, 10**6)
                B = TL.blocks(doc.t) if doc else None
            elif ext == ".pdf":
                ms = pdf_mentions(p, one_txt, names)
                f["status"] = "" if ms else "PDF: no alias in its text layer (a scanned PDF has none)"
            elif ext == ".xml":
                ms = xml_mentions(p.read_text(encoding="utf-8", errors="ignore"), one_txt, names)
            else:
                f["status"] = f"file type {ext} not read"
            for m in ms:
                m["link"], m["link_lands"] = link(r["sec_url"], doc, B, m)
                m["place"] = str(m["place"])
                m.pop("span", None)
                raw.append({**{k: f[k] for k in ("form", "filer", "date", "url")}, **m})
            f["mentions"] = len(ms)
            f["status"] = f["status"] or ("read" if ms else "read: no printed mention")
            cf.write_text(json.dumps({"f": {k: f[k] for k in ("status", "mentions", "hidden", "in_word")}, "raw": raw[n0:]}, ensure_ascii=False), encoding="utf-8")
            if len(files) % 50 == 0:
                print(f"  read {len(files)} filings, {len(raw)} mentions", file=sys.stderr, flush=True)
    return raw, files


def dedup(raw: list) -> tuple:
    """One row per paragraph inside a filing; the same paragraph text printed again in the filing is listed once."""
    norm = lambda s: re.sub(r"\W+", " ", s.lower()).strip()     # noqa: E731
    rows, by_place, by_text, n = [], {}, {}, collections.Counter()
    for m in sorted(raw, key=lambda m: (m["date"], m["url"], m["pos"])):
        kp, kt = (m["url"], str(m["place"])), (m["url"], norm(m["paragraph"]))
        row = by_place.get(kp) or by_text.get(kt)
        if row is None:
            row = {**m, "sentences": [m["sentence"]], "aliases": [m["alias"]], "n_mentions": 1, "pages": [str(m["page"])]}
            rows.append(row)
            by_place[kp] = by_text[kt] = row
            continue
        n["another mention in a paragraph already listed" if kp in by_place else "same paragraph text printed again in the filing"] += 1
        by_place[kp] = row
        row["n_mentions"] += 1
        if str(m["page"]) not in row["pages"]:                  # the paragraph printed again on another page: every page is listed
            row["pages"].append(str(m["page"]))
        if m["alias"] not in row["aliases"]:
            row["aliases"].append(m["alias"])
        if norm(m["sentence"]) not in {norm(s) for s in row["sentences"]}:
            row["sentences"].append(m["sentence"])
    for r in rows:
        r["sentence"] = " […] ".join(r["sentences"])[:32000]
    return rows, dict(n)


def card_context(facts: dict) -> str:
    """The card as the model reads it: the same text for every row of a company, sent in the system message (so it is cached)."""
    lst = lambda xs, none="- none listed": [f"- {x}" for x in xs] or [none]   # noqa: E731
    if facts.get("layout") == "sheets":                         # a card read generically: see card_facts_any
        part = lambda head, xs: [head, *lst(xs)] if xs else []  # noqa: E731  a heading the card has nothing for is left out
        return "\n".join([
            "TARGET COMPANY CARD",
            f"Name: {facts['name']}",
            f"Names it is searched by: {'; '.join(facts.get('search') or facts['aliases'])}",
            *part("Its own group (legal entities and their other names; a mention of one of these counts as the target company):", facts["group"]),
            *part("Names that are NOT the target company itself (another business, or a separate vehicle that issues its own securities;"
                  " a holding of the target company through such a vehicle still names the target company):", facts["anti"]),
            *part("Notes from the card on reading the context (cautions only; they do not say the name is another company):", facts["guards"]),
            *part("Form D offerings (from the team database):", facts["formd"]),
            *part("Related persons named on these Form D filings:", ["; ".join(facts["people"])] if facts["formd"] and facts["people"] else []),
            "",
            "THE CARD'S SHEETS (every sheet of the card, whole)",
            *facts["profile"],
        ])
    return "\n".join([
        "TARGET COMPANY CARD",
        f"Name: {facts['name']}",
        f"Names it is searched by: {'; '.join(facts.get('search') or facts['aliases'])}",
        "Its own group (subsidiaries, exchange, units, brands; a mention of one of these counts as the target company):", *lst(facts["group"]),
        "Names that are NOT the target company itself (another business, or a separate vehicle that issues its own securities;"
        " a holding of the target company through such a vehicle still names the target company):", *lst(facts["anti"]),
        "Notes from the card on reading the context (cautions only; they do not say the name is another company):", *lst(facts["guards"], "- none"),
        "",
        "PROFILE (section | field: value)", *lst(facts["profile"]),
        "",
        "Products, fund labels and other terms of the company (term (kind): the card's reading):", *lst(facts["terms"]),
        "Investment vehicles named after it, set up to hold its shares (separate issuers; a fund holding one gives exposure to the "
        "target company):", *lst(facts["spvs"]),
        "The card's notes on SEC filings that name the company:", *lst(facts["secf"]),
    ])


def system_text(facts: dict) -> str:
    return SYSTEM + "\n\n" + card_context(facts)


def prompt(facts: dict, r: dict) -> str:
    """One row as the model reads it (without its number; the number is added per batch)."""
    acc = next(iter(re.findall(r"\d{10}-?\d{2}-?\d{6}", r["url"])), "")
    if acc and "-" not in acc:
        acc = f"{acc[:10]}-{acc[10:12]}-{acc[12:]}"
    note = facts["secf_by_acc"].get(acc, "")
    return "\n".join([
        f"FILING: Form {r['form']}, filed {r['date']} by {r['filer']}",
        f"THE CARD'S NOTE ON THIS FILING: {note or '(none)'}",
        f"NAME FOUND: {r['printed']}",
        f"TEXT PRINTED JUST BEFORE (context only): {r['before'] or '(none)'}",
        f"PARAGRAPH ({r['kind']}): {r['paragraph']}",
        f"TEXT PRINTED JUST AFTER (context only): {r['after'] or '(none)'}",
    ])


def judge(facts: dict, rows: list, cache_file: Path, model: str, workers: int, rpm: int, batch: int, effort: str = "high") -> dict:
    """Each row's verdict. Rows go to the model in batches of `batch` (in filing order), each batch with the whole card in the system
    message; every answer is cached per row (model + system + row text), so a row is asked again only when it or the card changes.
    A row a batch answer leaves out, or answers twice, is asked again on its own."""
    import text_llm as L
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    lim, cost, calls, tokens, cached = L.RateLimiter(rpm), 0.0, 0, 0, 0
    system = system_text(facts)
    keyed = [(r, prompt(facts, r)) for r in rows]
    keyed = [(r, u, hashlib.sha1(f"{model}|{effort}\n{system}\n{u}".encode()).hexdigest()) for r, u in keyed]
    extra = {"reasoning": {"effort": effort}} if effort != "none" else None
    todo = [x for x in keyed if x[2] not in cache]

    def ask(group: list):
        user = "\n\n".join(f"ROW {i}\n{u}" for i, (_, u, _) in enumerate(group, 1))
        # thinking shares max_tokens with the answer: leave room for both
        res = L.call_llm(user, model, max_tokens=(8000 + 800 * len(group)) if extra else 200 + 220 * len(group), timeout=300,
                         limiter=lim, system=system, schema=SCHEMA, extra=extra,
                         label=group[0][0]["url"])
        got = {}
        try:
            seen = collections.Counter(int(d["row"]) for d in json.loads(res.content)["rows"])
            for d in json.loads(res.content)["rows"]:
                i = int(d["row"])
                if 1 <= i <= len(group) and seen[i] == 1 and d.get("verdict") in ("yes", "no", "unsure"):
                    got[group[i - 1][2]] = {"verdict": d["verdict"], "reason": str(d.get("reason", "")).strip()}
        except (ValueError, KeyError, TypeError):
            pass
        return group, got, res

    def run(groups: list) -> list:
        nonlocal cost, calls, tokens, cached
        missed = []
        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for group, got, res in ex.map(ask, groups):
                calls += 1
                cost += res.cost
                tokens += res.prompt_tokens
                cached += getattr(res, "cached_tokens", 0)
                cache.update(got)
                missed += [x for x in group if x[2] not in got]
        return missed
    missed = run([todo[i:i + batch] for i in range(0, len(todo), batch)])
    retried = len(missed)
    missed = run([[x] for x in missed]) if missed else []        # left out or doubled in a batch: asked on its own
    for r, _, k in keyed:
        if k in cache:
            r["verdict"], r["reason"] = cache[k]["verdict"], cache[k]["reason"]
        else:                                                    # no usable answer: never counted as a yes, never cached
            r["verdict"], r["reason"] = "unsure", "The model gave no usable answer: not checked."
    cache_file.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"model": model, "reasoning_effort": effort, "rows_per_call": batch, "calls_now": calls, "rows_asked_now": len(todo), "rows_from_cache": len(rows) - len(todo),
            "rows_asked_again_alone": retried, "rows_without_answer": len(missed), "prompt_tokens": tokens, "prompt_tokens_read_from_cache": cached, "cost_usd": round(cost, 4),
            "card_context_chars": len(card_context(facts))}


def workbook(path: Path, rows: list, tables: list, card: Path) -> None:
    """One workbook. Sheet "Evidence": the rows the model answered yes. Sheet "LLM unsure or no": the other rows, with the
    model's reason. Then one sheet per table of `tables` (title, columns, rows of dicts): the Form D and N-PORT rows from
    the team database, as filed. Then the company card itself: each of its sheets copied as it is ("Card - <sheet>")."""
    import datetime as dt
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.utils import get_column_letter as L
    wb = Workbook()

    def sheet(ws, cols: list, body: list, wrap: bool) -> None:
        """cols: (header, width); body: rows of values, a value may be (text, url) for a link."""
        for i, (h, wd) in enumerate(cols, 1):
            c = ws.cell(1, i, h)
            c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF", size=10), PatternFill("solid", fgColor="1F3864")
            c.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[L(i)].width = wd
        for j, vals in enumerate(body, 2):
            for i, v in enumerate(vals, 1):
                v, url = v if isinstance(v, tuple) else (v, None)
                if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                    v = dt.date.fromisoformat(v)
                c = ws.cell(j, i, ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v)  # control characters (e.g. from PDF text) are not allowed in Excel
                if isinstance(v, str) and v.startswith("="):
                    c.data_type = "s"  # text that starts with "=" (e.g. a footnote mark in a holdings table) stays text, not a formula
                c.font, c.alignment = Font(name="Arial", size=9), Alignment(vertical="top", wrap_text=wrap)
                if isinstance(v, dt.date):
                    c.number_format = "yyyy-mm-dd"
                if url:
                    c.hyperlink, c.font = url, Font(name="Arial", size=9, color="0563C1", underline="single")
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = f"A1:{L(len(cols))}{max(ws.max_row, 1)}"

    label = {"yes": "Yes", "unsure": "Unsure", "no": "No"}
    for title, part, reason in (("Evidence", [r for r in rows if r["verdict"] == "yes"], False),
                                ("LLM unsure or no", [r for r in rows if r["verdict"] != "yes"], True)):
        ws = wb.active if title == "Evidence" else wb.create_sheet(title)
        ws.title = title
        sheet(ws, [("#", 5), ("Form", 10), ("Filer", 30), ("Filing date", 12), ("Matched alias", 18), ("Sentence", 70), ("Paragraph", 90), ("LLM verdict", 11)]
              + ([("LLM reason", 60)] if reason else []) + [("Page", 14), ("Link", 16)],
              [[j, r["form"], r["filer"], r["date"], "; ".join(r["aliases"]), r["sentence"], r["paragraph"][:32000], label[r["verdict"]]]
               + ([r["reason"]] if reason else []) + ["; ".join(r["pages"]), ("Open filing", r["link"])] for j, r in enumerate(part, 1)], True)
    edgar = lambda cik, acc: (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{str(acc).replace('-', '')}/"      # noqa: E731
                              if str(cik or "").strip().isdigit() and re.fullmatch(r"\d{10}-\d{2}-\d{6}", str(acc or "")) else None)
    for title, cols, body in tables:
        ws = wb.create_sheet(title)
        width = lambda c: min(max([len(str(r.get(c) or "")) for r in body[:2000]] + [len(c)]) + 2, 48)   # noqa: E731
        cell = lambda r, c: ((r.get(c), edgar(r.get("cik") or r.get("registrant_cik"), r.get(c))) if c in ("accession_number", "offering_id")   # noqa: E731
                             else (r.get(c), r.get(c)) if str(r.get(c) or "").startswith("https://") else r.get(c))
        sheet(ws, [("#", 6)] + [(c, width(c)) for c in cols], [[j] + [cell(r, c) for c in cols] for j, r in enumerate(body, 1)], False)
    from openpyxl import load_workbook
    src, used = load_workbook(card, read_only=True, data_only=True), {x.lower() for x in wb.sheetnames}
    for cs in src.worksheets:                                # the card, sheet by sheet, values as they are (nothing left out, nothing changed)
        title = ("Card - " + re.sub(r"[\[\]:*?/\\]", " ", cs.title))[:31]
        n = 2
        while title.lower() in used:                         # sheet names are at most 31 characters: two that end the same get a number
            title, n = title[:31 - len(str(n)) - 1] + f" {n}", n + 1
        used.add(title.lower())
        ws = wb.create_sheet(title)
        for j, vals in enumerate(cs.iter_rows(values_only=True), 1):
            for i, v in enumerate(vals, 1):
                if v is None:
                    continue
                c = ws.cell(j, i, ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v)
                if isinstance(v, str) and v.startswith("="):
                    c.data_type = "s"
                c.font = Font(name="Arial", size=9, bold=j == 1)
        ws.freeze_panes = "A2"
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("company")
    ap.add_argument("--card", required=True, help="the company's card workbook (S3 Documents card)")
    ap.add_argument("--dest", required=True, help="folder for the workbook")
    ap.add_argument("--name", default="", help="name in the workbook's file name (default: the card's name)")
    ap.add_argument("--model", default="anthropic/claude-haiku-5.5")
    ap.add_argument("--effort", default="high", help="model reasoning effort (low/medium/high, or none)")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--rpm", type=int, default=30)
    ap.add_argument("--batch", type=int, default=20, help="rows per model call (each call carries the whole card)")
    ap.add_argument("--download", action="store_true", help="search EDGAR and download again even if it was done today for the same names")
    ap.add_argument("--no-download", action="store_true", help="read only the filings already on disk")
    ap.add_argument("--refresh-db", action="store_true", help="ask the team database again for Form D and N-PORT (default: the rows kept from the last run)")
    ap.add_argument("--aliases-only", action="store_true", help="print the names that are searched and stop")
    ap.add_argument("--scan-only", action="store_true", help="string match and dedup only: count the rows, call no model, write no workbook")
    a = ap.parse_args()
    csv.field_size_limit(10**9)
    facts = card_facts(Path(a.card))
    facts["search"], through = search_names(facts)
    if a.aliases_only:
        print(json.dumps({"searched": facts["search"], "found_through_another_searched_name": through}, indent=1, ensure_ascii=False))
        return
    work = px.OUT / a.company / "string_match"
    work.mkdir(parents=True, exist_ok=True)
    formd_from_db(facts, work, a.refresh_db)
    got = "not asked (--no-download): the filings on disk are read" if a.no_download else download(a.company, facts["search"], work, a.download)
    raw, files = scan(a.company, facts)
    cols = ["form", "filer", "date", "url", "pos", "page", "alias", "printed", "kind", "sentence", "paragraph", "link", "link_lands"]
    with open(work / "raw_mentions.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(raw)
    rows, merged = dedup(raw)
    if a.scan_only:
        chars = -(-len(rows) // a.batch) * len(system_text(facts)) + sum(len(prompt(facts, r)) for r in rows)
        print(json.dumps({"filings_in_manifest": len(files), "filings_with_a_printed_mention": sum(f["mentions"] > 0 for f in files),
                          "printed_mentions": len(raw), "piece_of_a_longer_word_left_out": sum(f["in_word"] for f in files),
                          "merged_by_dedup": merged, "rows_after_dedup": len(rows), "model_calls_needed": -(-len(rows) // a.batch),
                          "prompt_tokens_estimate": chars // 4, "card_context_chars": len(card_context(facts)),
                          "download": got, "form_d_from_database": facts.get("formd_note", "from the card")}, indent=1))
        return
    llm = judge(facts, rows, work / "llm_cache.json", a.model, a.workers, a.rpm, a.batch, a.effort)
    with open(work / "rows_checked.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, cols + ["n_mentions", "verdict", "reason"], extrasaction="ignore")
        w.writeheader()
        w.writerows([{**r, "alias": "; ".join(r["aliases"]), "page": "; ".join(r["pages"])} for r in rows])
    per = []
    for al in facts["search"]:
        rx = alias_re(al, False)
        mine = [r for r in rows if rx.search(r["paragraph"]) or rx.search(r["sentence"])]
        per.append({"alias": al, "printed_mentions": sum(bool(rx.search(m["printed"])) for m in raw),
                    "filings": len({m["url"] for m in raw if rx.search(m["printed"])}), "paragraphs": len(mine),
                    **{f"llm_{v}": sum(r["verdict"] == v for r in mine) for v in ("yes", "no", "unsure")}})
    v = collections.Counter(r["verdict"] for r in rows)
    name = re.sub(r"[^\w.-]+", "_", a.name or facts["name"]).strip("_")
    dest = Path(a.dest)
    dest.mkdir(parents=True, exist_ok=True)
    out, old = dest / f"{name}_string_match.xlsx", dest / f"{name}_string_match_LLM_unsure_or_no.xlsx"
    nport_from_db(facts, work, a.refresh_db)
    tables = [(t, c, b) for t, (c, b) in [*facts["formd_sheets"].items(), ("N-PORT", facts["nport"])]]
    workbook(out, rows, tables, Path(a.card))
    if old.exists():
        old.unlink()                                     # the second workbook of earlier runs: its rows are now a sheet of the one workbook
    summary = {"company": facts["name"], "card": Path(a.card).name, "card_company_id": facts["company_id"],
               "aliases_searched": facts["search"], "found_through_another_searched_name": through,
               "not_searched_told_to_the_model": {"anti_aliases": facts["anti"], "context_guards": facts["guards"]},
               "download": got,
               "filings_in_manifest": len(files), "filings_with_a_printed_mention": sum(f["mentions"] > 0 for f in files),
               "filings_not_read": [f"{f['form']} {f['date']} {f['url']}: {f['status']}" for f in files if not f["status"].startswith("read")],
               "string_matches_all": len(raw) + sum(f["hidden"] + f["in_word"] for f in files),
               "piece_of_a_longer_word_left_out": sum(f["in_word"] for f in files),
               "not_printed_on_the_page_left_out": sum(f["hidden"] for f in files),
               "printed_mentions": len(raw), "merged_by_dedup": merged, "rows_after_dedup": len(rows),
               "form_d_from_database": facts.get("formd_note", "from the card"), "card_reading": facts.get("card_reading", "first card layout"),
               "n_port_from_database": facts["nport_note"],
               "sheets": {"Evidence": v["yes"], "LLM unsure or no": v["no"] + v["unsure"], **{t: len(b) for t, _, b in tables}, "company card": "every sheet, as Card - <sheet>"},
               "llm": llm, "llm_yes": v["yes"], "llm_no": v["no"], "llm_unsure": v["unsure"],
               "per_alias": per, "links": dict(collections.Counter(r["link_lands"] for r in rows)),
               "workbook": str(out), "work_files": str(work)}
    (dest / f"{name}_string_match_summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Countries: of each website (from the master list) and of the company (from its company card).

Website: Level + Jurisdiction of the master list -> country code (ISO 3166 alpha-2; EU for EU institutions; INTL for
global bodies such as GLEIF, the World Bank, WIPO) and, for U.S. state and local sites, the state.

Company: the company card (Company Cards workbook, built from SEC Form D) -> the countries where the company is
incorporated (Legal_Entities.jurisdiction_country) and has its principal place of business (Addresses, and the card
view's fd_principal_place_of_business_latest). A run calls only the websites of those countries, plus INTL bodies
(settings "include_international") and EU institutions when a country is an EU member ("include_eu").
"""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

from .core import px

COUNTRY = {
    "UNITED STATES": "US", "USA": "US", "US": "US", "U.S.": "US", "UNITED STATES OF AMERICA": "US",
    "ARGENTINA": "AR", "AUSTRALIA": "AU", "AUSTRIA": "AT", "BELGIUM": "BE", "BRAZIL": "BR", "CANADA": "CA",
    "CHILE": "CL", "CHINA": "CN", "COLOMBIA": "CO", "CZECHIA": "CZ", "CZECH REPUBLIC": "CZ", "DENMARK": "DK",
    "ESTONIA": "EE", "FINLAND": "FI", "FRANCE": "FR", "GERMANY": "DE", "GHANA": "GH", "INDIA": "IN", "INDONESIA": "ID",
    "IRELAND": "IE", "ISRAEL": "IL", "ITALY": "IT", "JAPAN": "JP", "KENYA": "KE", "LUXEMBOURG": "LU", "MALAYSIA": "MY",
    "MAURITIUS": "MU", "MEXICO": "MX", "NETHERLANDS": "NL", "THE NETHERLANDS": "NL", "NEW ZEALAND": "NZ", "NZ": "NZ",
    "NIGERIA": "NG", "NORWAY": "NO", "PERU": "PE", "PHILIPPINES": "PH", "POLAND": "PL", "PORTUGAL": "PT",
    "SAUDI ARABIA": "SA", "SINGAPORE": "SG", "SOUTH AFRICA": "ZA", "SOUTH KOREA": "KR", "KOREA, REPUBLIC OF": "KR",
    "KOREA": "KR", "SPAIN": "ES", "SWEDEN": "SE", "SWITZERLAND": "CH", "TAIWAN": "TW", "UK": "GB",
    "UNITED KINGDOM": "GB", "GREAT BRITAIN": "GB", "ENGLAND": "GB", "SCOTLAND": "GB", "WALES": "GB",
    "UNITED ARAB EMIRATES": "AE", "UAE": "AE", "HONG KONG": "HK", "CAYMAN ISLANDS": "KY", "BERMUDA": "BM",
    "BRITISH VIRGIN ISLANDS": "VG", "VIRGIN ISLANDS, BRITISH": "VG", "JERSEY": "JE", "GUERNSEY": "GG",
    "CYPRUS": "CY", "GREECE": "GR", "HUNGARY": "HU", "ICELAND": "IS", "LATVIA": "LV", "LITHUANIA": "LT", "MALTA": "MT",
    "ROMANIA": "RO", "SLOVAKIA": "SK", "SLOVENIA": "SI", "BULGARIA": "BG", "CROATIA": "HR", "TURKEY": "TR",
    "UKRAINE": "UA", "EGYPT": "EG", "THAILAND": "TH", "VIETNAM": "VN", "PAKISTAN": "PK", "BANGLADESH": "BD",
}
EU = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT",
      "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"}
INTL_WORDS = ("global", "international", "asia-pacific", "latin america")
US_STATES = {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
             "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
             "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR", "GU", "VI",
             "AS", "MP"}
US_STATE_NAMES = {"ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA", "COLORADO": "CO",
                  "CONNECTICUT": "CT", "DELAWARE": "DE", "DISTRICT OF COLUMBIA": "DC", "FLORIDA": "FL", "GEORGIA": "GA",
                  "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS",
                  "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA",
                  "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO", "MONTANA": "MT",
                  "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH", "NEW JERSEY": "NJ", "NEW MEXICO": "NM",
                  "NEW YORK": "NY", "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK",
                  "OREGON": "OR", "PENNSYLVANIA": "PA", "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC",
                  "SOUTH DAKOTA": "SD", "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT",
                  "VIRGINIA": "VA", "WASHINGTON": "WA", "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
                  "PUERTO RICO": "PR"}
CA_PROVINCES = {"ALBERTA": "AB", "BRITISH COLUMBIA": "BC", "MANITOBA": "MB", "NEW BRUNSWICK": "NB",
                "NEWFOUNDLAND AND LABRADOR": "NL", "NOVA SCOTIA": "NS", "ONTARIO": "ON", "PRINCE EDWARD ISLAND": "PE",
                "QUEBEC": "QC", "SASKATCHEWAN": "SK", "NORTHWEST TERRITORIES": "NT", "NUNAVUT": "NU", "YUKON": "YT"}


# ----------------------------------------------------------------------------------------------- websites
def site_country(level: str, jurisdiction: str, host: str = "") -> tuple[str, str]:
    """(country code, state or province) of a website from the master list's Level and Jurisdiction."""
    lv, j = (level or "").strip(), (jurisdiction or "").strip()
    if lv in ("Federal (US)", "State (US)", "City / county (US)") or j.startswith("US"):
        m = re.match(r"(?:US\s*-?\s*)?([A-Z]{2})\b", j.replace("US -", "").strip()) if j not in ("US", "") else None
        st = m.group(1) if m and m.group(1) in US_STATES else ""
        if lv == "Federal (US)":
            st = ""
        return "US", st
    if lv == "International body" or any(w in j.lower() for w in INTL_WORDS):
        return ("EU", "") if re.match(r"EU\b", j) or host.endswith("europa.eu") else ("INTL", "")
    base, _, rest = j.partition(" - ")
    code = COUNTRY.get(base.strip().upper(), "")
    if not code and lv == "Not government":
        m = re.match(r"([A-Z]{2})\b", j)
        if m and m.group(1) in US_STATES:
            return "US", m.group(1)
    return code, rest.strip()


# ----------------------------------------------------------------------------------------------- the company
def country_code(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip().upper().rstrip(".")
    if not t:
        return ""
    if t in COUNTRY:
        return COUNTRY[t]
    if t in US_STATE_NAMES or t in US_STATES:
        return "US"
    if t in CA_PROVINCES:
        return "CA"
    return ""


def card_files(card: str | None = None) -> list:
    if card:
        return [Path(card).expanduser()]
    env = os.environ.get("PX_COMPANY_CARD", "")
    if env:
        return [Path(env).expanduser()]
    return [Path(p) for p in sorted(glob.glob(str(px.DATA / "input" / "formd" / "company_cards_*.xlsx")))]


def _rows(wb, name: str):
    if name not in wb.sheetnames:
        return
    it = wb[name].iter_rows(values_only=True)
    head = next(it, None)
    for r in it:
        if any(x not in (None, "") for x in r):
            yield dict(zip(head, r))


GONE = re.compile(r"dissolv|inactive|struck|withdrawn|merged|cancel|revoked|forfeit|terminat", re.I)
ID_KIND = [("lei", re.compile(r"\blei\b|legal entity identifier", re.I), re.compile(r"^[0-9A-Z]{20}$")),
           ("uei", re.compile(r"\buei\b|unique entity id", re.I), re.compile(r"^[0-9A-Z]{12}$")),
           ("ein", re.compile(r"\bein\b|employer identification", re.I), re.compile(r"^\d{9}$")),
           ("cik", re.compile(r"\bcik\b|central index key", re.I), re.compile(r"^\d{1,10}$"))]


def _id_of(row: dict) -> tuple:
    """(kind, value) of an Identifiers row the searches use (LEI, UEI, EIN, CIK), else ("", ""). The kind comes from
    identifier_type ("EIN (federal tax ID)", "Unique Entity ID (SAM)", "SEC Central Index Key"), or for a type "other"
    from the authority (SAM.gov: a UEI; GLEIF: an LEI); the value must have that identifier's form."""
    typ, auth = str(row.get("identifier_type") or ""), str(row.get("authority") or "")
    val = re.sub(r"[^0-9A-Za-z]", "", str(row.get("identifier_value") or "")).upper()
    for kind, rx, form in ID_KIND:
        by_auth = typ.strip().lower() == "other" and {"uei": "sam.gov", "lei": "gleif"}.get(kind, "~") in auth.lower()
        if (rx.search(typ) or by_auth) and form.match(val):
            return kind, val.lstrip("0") if kind == "cik" else val
    return "", ""


def address_place(text: str) -> tuple:
    """(country, state) of a one-line address: '..., CITY, STATE 94111, COUNTRY [source]', or a U.S. one with no
    country ('..., Exton, PA, 19341; phone ...', '..., San Francisco, CA 94111'). ("", "") when it is not clear."""
    parts = [p.strip() for p in re.split(r"[;\[]", str(text or ""))[0].split(",") if p.strip()]
    toks_of = lambda s: [t for t in s.upper().split() if not any(ch.isdigit() for ch in t)]      # noqa: E731
    if not parts:
        return "", ""
    cc = country_code(parts[-1])
    if cc:
        st = " ".join(toks_of(parts[-2])) if len(parts) > 1 else ""
        return cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or (st if st in US_STATES and cc == "US" else "")
    for p in reversed(parts[-3:]):                    # no country: a U.S. state code or name with the ZIP code
        st = " ".join(toks_of(p))
        if st in US_STATES or st in US_STATE_NAMES:
            return "US", US_STATE_NAMES.get(st, st)
    return "", ""


def read_card(cik: str, card: str | None = None) -> dict:
    """What the government searches take from the company card: {'countries', 'states', 'detail', 'source',
    'company_id', 'names', 'anti', 'ids'} from the first card that holds the CIK; countries [] when none does.
    Three layouts:
      Form D card (Company Cards .xlsx, many companies): Company_Card_View row by CIKs, its legal entities by
        Company_Legal_Entities, names and identifiers by subject_id.
      S3 card of one company (company_card_C0NN_<Name>.xlsx): the same sheets, plus Names_Aliases.alias_polarity
        (alias, alias_group_entity, anti_alias, context_guard).
      S3 card of one company, Dec 2026 (<Name>_Company_Card.xlsx): no company_id; names by belongs_to, identifiers by
        legal_entity; the CIK must be one of its Identifiers.
    countries: where its legal entities are registered (not dissolved) and its principal place of business.
    names: the company's names and its group entities' (anti_alias and context_guard left out, evidence_eligible False
    left out). anti: names the card says are not the company. ids: {'cik', 'ein', 'uei', 'lei': [...]}."""
    from openpyxl import load_workbook
    want = str(cik or "").lstrip("0")
    for path in card_files(card):
        if not path.exists():
            continue
        wb = load_workbook(path, read_only=True)
        views = list(_rows(wb, "Company_Card_View"))
        keyed = bool(views) and "company_id" in views[0]
        if keyed:
            view = next((r for r in views if want and want in
                         {c.strip().lstrip("0") for c in re.split(r"[;,|\s]+", str(r.get("CIKs") or ""))}), None)
            if not view:
                continue
            cid = view.get("company_id")
            les = {r["legal_entity_id"] for r in _rows(wb, "Company_Legal_Entities") if r.get("company_id") == cid}
            mine = lambda r: (r.get("legal_entity_id") in les or r.get("subject_id") in les | {cid}      # noqa: E731
                              or r.get("company_id") == cid)
        else:                                            # one company per file: every row is the company's
            ids_rows = list(_rows(wb, "Identifiers"))
            if not want or not any(_id_of(r) == ("cik", want) for r in ids_rows):
                continue
            view, cid, les = (views[0] if views else {}), "", set()
            mine = lambda r: True                        # noqa: E731
        countries, states, detail = [], [], []

        def add(cc: str, st: str, what: str):
            if cc and cc not in countries:
                countries.append(cc)
            if st and (cc, st) not in states:
                states.append((cc, st))
            detail.append(f"{what}: {cc or '?'}{('/' + st) if st else ''}")

        for le in _rows(wb, "Legal_Entities"):
            if mine(le) and not GONE.search(str(le.get("legal_status") or "")):
                cc = country_code(le.get("jurisdiction_country")) or country_code(le.get("jurisdiction_state"))
                st = str(le.get("jurisdiction_state") or "").upper()
                if cc:
                    add(cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or "", f"incorporated ({le.get('legal_name')})")
        cc, st = address_place(view.get("fd_principal_place_of_business_latest") or view.get("formd_address_latest")
                               or view.get("hq_current") or "")
        if cc:
            add(cc, st, "principal place of business")
        for a in _rows(wb, "Addresses"):
            if mine(a) and "principal" in str(a.get("address_type") or "").lower():
                cc = country_code(a.get("country"))
                st = str(a.get("state") or "").upper()
                if cc and cc not in countries:
                    add(cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or "", "place of business")
        names, anti = [], []
        for n in _rows(wb, "Names_Aliases"):
            nm = re.sub(r"\s+", " ", str(n.get("name") or "")).strip()
            if not nm or not mine(n):
                continue
            pol = str(n.get("alias_polarity") or n.get("name_type") or "").lower()
            if pol == "anti_alias":
                anti.append(nm)
            elif pol != "context_guard" and str(n.get("evidence_eligible")) != "False":
                names.append(nm)
        ids = {"cik": [], "ein": [], "uei": [], "lei": []}
        for r in _rows(wb, "Identifiers"):
            kind, val = _id_of(r) if mine(r) else ("", "")
            if kind and val not in ids[kind]:
                ids[kind].append(val)
        return {"countries": countries, "states": [f"{c}/{s}" for c, s in states], "source": f"company card {path.name}", "path": str(path),
                "detail": detail, "company_id": cid, "names": list(dict.fromkeys(names)), "anti": list(dict.fromkeys(anti)),
                "ids": ids}
    return {"countries": [], "states": [], "source": "", "detail": [], "names": [], "anti": [], "ids": {}}


def company_location(cik: str, card: str | None = None) -> dict:
    """read_card (kept under its first name: the countries were all it gave)."""
    return read_card(cik, card)


def allowed_countries(countries: list, settings: dict) -> set:
    out = set(countries)
    if settings.get("include_international", True):
        out.add("INTL")
    if settings.get("include_eu", True) and out & EU:
        out.add("EU")
    return out

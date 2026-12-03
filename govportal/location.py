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


def company_location(cik: str, card: str | None = None) -> dict:
    """{'countries': [...], 'states': [...], 'source': '...', 'detail': [...]} from the first card that holds the CIK."""
    from openpyxl import load_workbook
    want = str(cik or "").lstrip("0")
    for path in card_files(card):
        if not path.exists():
            continue
        wb = load_workbook(path, read_only=True)
        view = next((r for r in _rows(wb, "Company_Card_View")
                     if want and want in {c.strip().lstrip("0") for c in re.split(r"[;,|\s]+", str(r.get("CIKs") or ""))}), None)
        if not view:
            continue
        cid = view.get("company_id")
        les = {r["legal_entity_id"] for r in _rows(wb, "Company_Legal_Entities") if r.get("company_id") == cid}
        countries, states, detail = [], [], []

        def add(cc: str, st: str, what: str):
            if cc and cc not in countries:
                countries.append(cc)
            if st and (cc, st) not in states:
                states.append((cc, st))
            detail.append(f"{what}: {cc or '?'}{('/' + st) if st else ''}")

        for le in _rows(wb, "Legal_Entities"):
            if le.get("legal_entity_id") in les:
                cc = country_code(le.get("jurisdiction_country")) or country_code(le.get("jurisdiction_state"))
                st = str(le.get("jurisdiction_state") or "").upper()
                add(cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or "", f"incorporated ({le.get('legal_name')})")
        ppb = str(view.get("fd_principal_place_of_business_latest") or "")      # '..., CITY, STATE 94111, COUNTRY [src]'
        parts = [p.strip() for p in ppb.split("[")[0].split(",") if p.strip()]
        if parts:
            cc = country_code(parts[-1])
            toks = parts[-2].split() if len(parts) > 1 else []
            while toks and any(ch.isdigit() for ch in toks[-1]):                # drop the postal code (94111, V5G 4L1)
                toks.pop()
            st = " ".join(toks).upper()
            add(cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or "", "principal place of business")
        for a in _rows(wb, "Addresses"):
            if a.get("subject_id") in les | {cid} and a.get("address_type") == "principal_place_of_business":
                cc = country_code(a.get("country"))
                st = str(a.get("state") or "").upper()
                if cc and cc not in countries:
                    add(cc, US_STATE_NAMES.get(st) or CA_PROVINCES.get(st) or "", "place of business (earlier filing)")
        return {"countries": countries, "states": [f"{c}/{s}" for c, s in states], "source": f"company card {path.name}",
                "detail": detail, "company_id": cid}
    return {"countries": [], "states": [], "source": "", "detail": []}


def allowed_countries(countries: list, settings: dict) -> set:
    out = set(countries)
    if settings.get("include_international", True):
        out.add("INTL")
    if settings.get("include_eu", True) and out & EU:
        out.add("EU")
    return out

"""Backfill 2016-2026: economically significant US policy actions from the Federal Register.

Source: Federal Register API (https://www.federalregister.gov/api/v1), published by the
Office of the Federal Register (NARA) and GPO. US government works are public domain.

Selection (documented thresholds; routine notices are never kept):
* sanctions   - presidential executive orders whose title concerns blocking property,
                sanctions or national emergencies tied to a country; OFAC final/interim
                rules that issue, amend or remove a country sanctions regulation.
* trade       - presidential proclamations/EOs on tariffs, duties, imports (Section 232,
                Section 201, trade agreements); USTR Section 301 actions, determinations,
                initiations and modifications (exclusion and comment-extension notices dropped);
                BIS Section 232 investigation initiations; ITA new antidumping /
                countervailing duty orders and order revocations; BIS Entity List additions.
* major rules - final rules flagged significant by financial regulators (SEC, Fed, FDIC,
                OCC, CFPB, CFTC, Treasury) - marked confidence "review".

Usage: python tools/backfill16_fedreg.py [--years 2016-2026]
Writes data/historical/v3/candidates/backfill16/fedreg-<YYYY>.jsonl.gz
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_v3_common as common  # noqa: E402
from historical_v3_common import ROOT, fact, fetch, record, source, write_jsonl  # noqa: E402

API = "https://www.federalregister.gov/api/v1/documents.json"
OUT = ROOT / "data/historical/v3/candidates/backfill16"
LICENCE = "US government work (public domain, 17 U.S.C. 105)"
ATTRIBUTION = "Federal Register (Office of the Federal Register, NARA / GPO)"
FIELDS = ["title", "type", "abstract", "document_number", "publication_date", "effective_on",
          "signing_date", "agencies", "html_url", "executive_order_number", "subtype",
          "action", "significant", "raw_text_url"]


# ---------------------------------------------------------------- validation (2026 allowed)
_orig_validate = common.validate


def validate(rec):
    """Shared validator, but the backfill16 window runs to 2026-12-31."""
    real = rec["date"]
    if "2026-01-01" <= real <= "2026-12-31":
        rec["date"] = "2025-12-31"
        try:
            _orig_validate(rec)
        finally:
            rec["date"] = real
        return rec
    return _orig_validate(rec)


common.validate = validate


# ---------------------------------------------------------------- countries
ALIASES = {
    "Burma": "MM", "Myanmar": "MM", "People's Republic of China": "CN", "China": "CN", "Chinese": "CN",
    "Russian Federation": "RU", "Russia": "RU", "Russian": "RU", "North Korea": "KP",
    "Democratic People's Republic of Korea": "KP", "Republic of Korea": "KR", "South Korea": "KR", "Korea": "KR",
    "Iran": "IR", "Iranian": "IR", "Syria": "SY", "Syrian": "SY", "Venezuela": "VE", "Venezuelan": "VE",
    "Cuba": "CU", "Cuban": "CU", "Taiwan": "TW", "Vietnam": "VN", "Socialist Republic of Vietnam": "VN",
    "Turkey": "TR", "Türkiye": "TR", "Republic of Turkey": "TR", "Hong Kong": "HK", "Belarus": "BY",
    "Nicaragua": "NI", "Sudan": "SD", "South Sudan": "SS", "Libya": "LY", "Yemen": "YE", "Somalia": "SO",
    "Mali": "ML", "Iraq": "IQ", "Lebanon": "LB", "Ukraine": "UA", "Afghanistan": "AF", "Zimbabwe": "ZW",
    "Central African Republic": "CF", "Democratic Republic of the Congo": "CD", "Burundi": "BI",
    "Ethiopia": "ET", "Balkans": "RS", "Western Balkans": "RS", "Mexico": "MX", "Canada": "CA",
    "European Union": "XM", "India": "IN", "Japan": "JP", "Brazil": "BR", "Argentina": "AR",
    "Indonesia": "ID", "Malaysia": "MY", "Thailand": "TH", "Cambodia": "KH", "Germany": "DE", "France": "FR",
    "Italy": "IT", "Spain": "ES", "United Kingdom": "GB", "Netherlands": "NL", "Austria": "AT", "Belgium": "BE",
    "Australia": "AU", "South Africa": "ZA", "Egypt": "EG", "Oman": "OM", "Saudi Arabia": "SA",
    "United Arab Emirates": "AE", "Kazakhstan": "KZ", "Pakistan": "PK", "Bangladesh": "BD", "Sri Lanka": "LK",
    "Philippines": "PH", "Colombia": "CO", "Peru": "PE", "Chile": "CL", "Ecuador": "EC", "Guatemala": "GT",
    "Honduras": "HN", "El Salvador": "SV", "Dominican Republic": "DO", "Costa Rica": "CR", "Panama": "PA",
    "Israel": "IL", "Jordan": "JO", "Morocco": "MA", "Kenya": "KE", "Nigeria": "NG", "Ghana": "GH",
    "Poland": "PL", "Portugal": "PT", "Greece": "GR", "Sweden": "SE", "Finland": "FI", "Norway": "NO",
    "Denmark": "DK", "Ireland": "IE", "Switzerland": "CH", "Czech Republic": "CZ", "Romania": "RO",
    "Hungary": "HU", "Slovakia": "SK", "Slovenia": "SI", "Bulgaria": "BG", "Serbia": "RS", "Georgia": "GE",
    "Armenia": "AM", "Azerbaijan": "AZ", "Uzbekistan": "UZ", "Kyrgyzstan": "KG", "Tajikistan": "TJ",
    "Mongolia": "MN", "Laos": "LA", "Singapore": "SG", "New Zealand": "NZ", "Qatar": "QA", "Kuwait": "KW",
    "Bahrain": "BH", "Algeria": "DZ", "Tunisia": "TN", "Angola": "AO", "Mozambique": "MZ", "Haiti": "HT",
    "Bolivia": "BO", "Paraguay": "PY", "Uruguay": "UY", "Moldova": "MD", "Lithuania": "LT", "Latvia": "LV",
    "Estonia": "EE", "Croatia": "HR", "Bosnia": "BA", "Montenegro": "ME", "Macedonia": "MK", "Albania": "AL",
    "Kosovo": "XK", "Luxembourg": "LU", "Iceland": "IS", "Brunei": "BN", "Jamaica": "JM", "Trinidad": "TT",
    "Uganda": "UG", "Tanzania": "TZ", "Rwanda": "RW", "Eritrea": "ER", "Niger": "NE", "Chad": "TD",
    "Senegal": "SN", "Cameroon": "CM", "Zambia": "ZM", "Malawi": "MW", "Madagascar": "MG", "Brazilian": "BR",
    "Mexican": "MX", "Canadian": "CA", "Indian": "IN", "Japanese": "JP", "Korean": "KR",
}
_ALIAS_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(map(re.escape, ALIASES), key=len, reverse=True))
                       + r")(?![A-Za-z])")


def countries_in(text):
    found = []
    for m in _ALIAS_RE.finditer(text):
        code = ALIASES[m.group(1)]
        # "Korea" inside "North Korea" handled by longest-first alternation
        if code not in found:
            found.append(code)
    table = common._COUNTRIES or common._load_countries()
    return [c for c in found if c in table and table[c]["region"]]


# ---------------------------------------------------------------- selection
SANCTION_EO = re.compile(r"Blocking Property|Sanction|National Emergency|Prohibiting|Transactions|"
                         r"Termination of Emergency|Revocation of Executive Order", re.I)
TRADE_PRES = re.compile(r"Tariff|Dut(y|ies)|Imports? of|Adjusting Imports|Trade Agreement|Reciprocal|"
                        r"Section 232|Section 301|Section 201|Safeguard|Generalized System of Preferences|"
                        r"Agreement Between the United States|USMCA|Customs|De Minimis|Trade", re.I)
ROUTINE_PRES = re.compile(r"Continuation of (the )?National Emergency|Continuation of the Emergency|"
                          r"\b(Week|Month|Day), \d{4}|Delegation of", re.I)
USTR_KEEP = re.compile(r"Section 301|Section 201|Safeguard|Generalized System of Preferences|Agreement", re.I)
USTR_DROP = re.compile(r"Exclusion|Extension of (the )?(Comment|Deadline)|Hearing|Request for Comments on "
                       r"(the )?Extension|Advisory Committee|Meeting|Paperwork|Information Collection|"
                       r"Product Exclusion|Process for|Rescheduling|Correction|Docket|Nominations", re.I)
ITA_ORDER = re.compile(r"(Antidumping|Countervailing)( Duty| and Countervailing Duty)? Orders?"
                       r"(\s+and Amended Final Determination)?(;.*)?$", re.I)
ITA_DROP = re.compile(r"Administrative Review|Preliminary|Rescission|Initiation|Continuation|Sunset|"
                      r"Circumvention|Court Decision|Not in Harmony|Scope|Changed Circumstances|Remand|Court|Partial|Correction|"
                      r"Final Results|Suspension|Postponement|Opportunity|Notice of Amended Final Results", re.I)
BIS_KEEP = re.compile(r"Addition(s)? (of Entities )?to the Entity List|Entity List Additions|"
                      r"Export Administration Regulations.*(Russia|China|Semiconductor|Advanced Computing)|"
                      r"Section 232 National Security Investigation", re.I)
OFAC_KEEP = re.compile(r"Sanctions Regulations|Regulations$", re.I)
OFAC_DROP = re.compile(r"Inflation Adjustment|Civil Monetary Penalty|Publication of|Reporting, Procedures|"
                       r"Paperwork|Information Collection|Correcting Amendment", re.I)

REGULATORS = ["securities-and-exchange-commission", "federal-reserve-system", "federal-deposit-insurance-corporation",
              "comptroller-of-the-currency", "consumer-financial-protection-bureau", "commodity-futures-trading-commission"]


def query(conditions, year):
    params = [("per_page", "1000"), ("order", "oldest"),
              ("conditions[publication_date][gte]", f"{year}-01-01"),
              ("conditions[publication_date][lte]", f"{year}-12-31")]
    params += conditions + [("fields[]", f) for f in FIELDS]
    url = API + "?" + urllib.parse.urlencode(params)
    out = []
    while url:
        body, sha, when = fetch(url, max_age_days=60)
        data = json.loads(body)
        for r in data.get("results", []):
            r["_api"], r["_sha"], r["_when"] = url, sha, when
            out.append(r)
        url = data.get("next_page_url")
    return out


def classify(doc, family):
    title = doc["title"] or ""
    if family == "presdocu":
        if ROUTINE_PRES.search(title):
            return None
        if SANCTION_EO.search(title) and countries_in(title):
            return "sanctions", "sanctions-executive-action"
        if TRADE_PRES.search(title):
            return "trade", "trade-presidential-action"
        return None
    if family == "ofac":
        if doc["type"] == "Rule" and OFAC_KEEP.search(title) and not OFAC_DROP.search(title):
            return "sanctions", "sanctions-regulation"
        return None
    if family == "ustr":
        if USTR_KEEP.search(title) and not USTR_DROP.search(title):
            return "trade", "trade-ustr-action"
        return None
    if family == "ita":
        if ITA_ORDER.search(title) and not ITA_DROP.search(title):
            kind = "trade-adcvd-revocation" if re.search(r"Revocation", title, re.I) else "trade-adcvd-order"
            return "trade", kind
        if re.search(r"Revocation of (the )?(Antidumping|Countervailing)", title, re.I) and \
                not re.search(r"Partial|Preliminary", title, re.I):
            return "trade", "trade-adcvd-revocation"
        return None
    if family == "bis":
        if BIS_KEEP.search(title) and "Correction" not in title and "Removal" not in title[:20]:
            if "Section 232" in title:
                return "trade", "trade-section232-investigation"
            return "trade", "export-controls"
        return None
    if family == "regulators":
        if doc["type"] == "Rule" and doc.get("significant") and not re.search(r"Correction|Technical Amendment|"
                                                                              r"Inflation Adjustment", title, re.I):
            return "major-rule", "major-financial-rule"
        return None
    return None


FAMILIES = {
    "presdocu": [("conditions[type][]", "PRESDOCU")],
    "ofac": [("conditions[agencies][]", "foreign-assets-control-office")],
    "ustr": [("conditions[agencies][]", "trade-representative-office-of-united-states")],
    "ita": [("conditions[agencies][]", "international-trade-administration"), ("conditions[term]", "order")],
    "bis": [("conditions[agencies][]", "industry-and-security-bureau")],
    "regulators": [("conditions[type][]", "RULE"), ("conditions[significant]", "1")]
    + [("conditions[agencies][]", a) for a in REGULATORS],
}


# ---------------------------------------------------------------- company links (exact name)
def company_names():
    names = {}
    d = json.loads((ROOT / "data/companies.json").read_text())
    for c in d["companies"]:
        for n in {c.get("name"), c.get("legal_name")}:
            if n and (len(n) >= 8 and " " in n):
                names[n] = "company:" + c["slug"]
    wd = Path("/home/user/investedia-frontend/assets/globe/companies-wd.json")
    if wd.exists():
        data = json.loads(wd.read_text())
        rows = next((v for v in data.values() if isinstance(v, list)), []) if isinstance(data, dict) else data
        for c in rows:
            n = c.get("n")
            if n and len(n) >= 8 and " " in n and c.get("q"):
                names.setdefault(n, "wd:" + c["q"])
    return names


_NAMES = None


def companies_in(text):
    global _NAMES
    if _NAMES is None:
        _NAMES = company_names()
    hits = []
    for n, cid in _NAMES.items():
        if n in text and re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", text):
            hits.append(cid)
    return sorted(set(hits))


# ---------------------------------------------------------------- record build
def clean(s):
    return re.sub(r"\s+", " ", (s or "").replace(" ", " ")).strip()


def first_sentence(text, limit=400):
    text = clean(text)
    m = re.match(r"(.{40,}?[.;])\s", text + " ")
    s = m.group(1) if m else text
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "…"


def headline_for(doc, topic, kind, country_names):
    title = clean(doc["title"])
    if kind == "sanctions-executive-action" or kind == "trade-presidential-action":
        eo = doc.get("executive_order_number")
        sub = (doc.get("subtype") or "").lower()
        lead = f"Executive Order {eo}: " if eo else ("US proclamation: " if "proclamation" in sub else
                                                    "Presidential memorandum: " if "memorandum" in sub else
                                                    "Presidential notice: ")
    elif kind == "sanctions-regulation":
        lead = "OFAC rule: "
    elif kind == "trade-ustr-action":
        lead = "USTR: "
    elif kind.startswith("trade-adcvd"):
        lead = "US trade order: "
    elif kind == "export-controls":
        lead = "US export controls: "
    elif kind == "trade-section232-investigation":
        lead = "Section 232 probe: "
    else:
        lead = "US rule: "
    h = lead + title
    if len(h) > 120:
        h = h[:117].rsplit(" ", 1)[0] + "…"
    if len(h) < 20:
        h = (h + " (Federal Register)")
    return h


def build(doc, topic, kind):
    title = clean(doc["title"])
    pub = doc["publication_date"]
    agencies = [a.get("name") or a.get("raw_name", "").title() for a in doc.get("agencies") or [] if a]
    agency = agencies[-1] if agencies else "US government"
    found = countries_in(title) or countries_in(clean(doc.get("abstract")))[:3]
    if topic == "major-rule" or not found:
        found = found if topic != "major-rule" else []
        primary = found[0] if found else "US"
    else:
        primary = found[0]
    extra = [c for c in found if c != primary] + (["US"] if primary != "US" else [])
    table = common._COUNTRIES or common._load_countries()
    src = source("S1", f"Federal Register document {doc['document_number']}", doc["html_url"], "A", LICENCE,
                 ATTRIBUTION, doc["_sha"], doc["_when"], api=doc["_api"], publisher="Office of the Federal Register",
                 document_number=doc["document_number"])
    dtype = doc.get("type") or "document"
    facts = [fact("F1", f"The {agency} published the {dtype.lower()} \"{title}\" in the Federal Register on "
                        f"{common.human_date(pub)} (document {doc['document_number']}).", "S1")]
    if doc.get("executive_order_number"):
        facts.append(fact("F2", f"The document is Executive Order {doc['executive_order_number']}"
                          + (f", signed on {common.human_date(doc['signing_date'])}." if doc.get("signing_date") else "."),
                          "S1", "context"))
    if doc.get("effective_on"):
        facts.append(fact(f"F{len(facts) + 1}", f"The action takes effect on {common.human_date(doc['effective_on'])}.",
                          "S1", "context"))
    if doc.get("abstract"):
        facts.append(fact(f"F{len(facts) + 1}", first_sentence(doc["abstract"]), "S1", "context"))
    companies = []
    if kind == "export-controls" and doc.get("raw_text_url"):
        try:
            text, _, _ = fetch(doc["raw_text_url"], max_age_days=365)
            companies = companies_in(text)
        except Exception:
            companies = []
    theme = "geopolitics" if topic in {"sanctions", "trade"} else "markets"
    names = [table[c]["name"] for c in [primary] + extra if c in table]
    rec = record(event_id=f"fedreg-{doc['document_number']}", day=pub, precision="day", theme=theme,
                 event_type=kind, country=primary, extra_countries=extra, facts=facts, sources=[src],
                 headline=headline_for(doc, topic, kind, names), companies=companies,
                 confidence="review" if topic == "major-rule" else "high",
                 dedupe_terms=[*names, topic], importance=2 if kind in {"sanctions-executive-action",
                                                                       "trade-presidential-action"} else 1)
    rec["topic"] = topic
    rec["fedreg"] = {"document_number": doc["document_number"], "publication_date": pub,
                     "effective_on": doc.get("effective_on"), "agencies": agencies, "type": dtype,
                     "title": title, "executive_order_number": doc.get("executive_order_number")}
    rec["licence"] = {"publisher": "Office of the Federal Register (NARA) / GPO", "licence": LICENCE,
                      "commercial_reuse": True, "licence_hold": False}
    return rec


def run_year(year):
    seen, rows, screened = set(), [], 0
    for family, cond in FAMILIES.items():
        for doc in query(cond, year):
            screened += 1
            num = doc["document_number"]
            if num in seen:
                continue
            got = classify(doc, family)
            if not got:
                continue
            seen.add(num)
            try:
                rows.append(build(doc, *got))
            except ValueError as error:
                print("skip", num, error, file=sys.stderr)
    rows.sort(key=lambda r: (r["date"], r["event_id"]))
    write_jsonl(OUT / f"fedreg-{year}.jsonl.gz", rows)
    return screened, rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", default="2016-2026")
    args = parser.parse_args()
    a, b = (int(x) for x in args.years.split("-")) if "-" in args.years else (int(args.years),) * 2
    for year in range(a, b + 1):
        screened, rows = run_year(year)
        by = {}
        for r in rows:
            by[r["event_type"]] = by.get(r["event_type"], 0) + 1
        print(year, "screened", screened, "kept", len(rows), by, flush=True)


if __name__ == "__main__":
    main()

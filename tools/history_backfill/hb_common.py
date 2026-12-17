"""Shared helpers for the controlled History backfill queue (no model calls).

The queue tools read the published History set, the held and withdrawn lists,
and candidate source records collected from licence-cleared sources. They never
call a language model, never write to production and never publish anything.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path(os.environ.get("HISTORY_BACKFILL_CACHE", "/tmp/history-backfill-cache"))
USER_AGENT = "Investedia historical research (contact via repository owner)"
# www.sec.gov and efts.sec.gov refuse agents without a contact-style address.
SEC_USER_AGENT = "Investedia historical research research@investedia.invalid"

YEAR_MIN, YEAR_MAX = 2000, 2025          # archive range used for gap targets
REGION_NAMES = {"asia": "Asia", "eu": "Europe", "na": "North America", "af": "Africa",
                "latam": "Latin America", "me": "Middle East", "oc": "Oceania"}
OCEANIA = {"AU", "NZ", "PG", "FJ", "SB", "VU", "WS", "TO", "KI", "TV", "NR", "FM", "MH", "PW", "NC", "PF", "GU",
           "AS", "MP"}
NORTH_AFRICA = {"EG", "MA", "DZ", "TN", "LY", "DJ"}


# ---------------------------------------------------------------- io
def read_jsonl(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- fetching
def fetch(url, *, max_age_days=60, retries=3, pause=0.0, agent=None, timeout=90):
    """GET with an on-disk cache. Returns (text, sha256, retrieved_on)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    path, meta = CACHE / key, CACHE / (key + ".json")
    if path.exists() and meta.exists() and time.time() - path.stat().st_mtime < max_age_days * 86400:
        info = json.loads(meta.read_text())
        return path.read_bytes().decode("utf-8", "replace"), info["sha256"], info["retrieved_at"]
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": agent or USER_AGENT,
                                                       "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            break
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403, 404):
                raise
            last = error
        except Exception as error:  # network errors are retried, then raised
            last = error
        time.sleep(2 * (attempt + 1))
    else:
        raise last
    info = {"url": url, "sha256": hashlib.sha256(data).hexdigest(), "retrieved_at": date.today().isoformat()}
    path.write_bytes(data)
    meta.write_text(json.dumps(info))
    if pause:
        time.sleep(pause)
    return data.decode("utf-8", "replace"), info["sha256"], info["retrieved_at"]


DISPLAY = {"Bahamas, The": "The Bahamas", "Congo, Dem. Rep.": "Democratic Republic of the Congo",
           "Congo, Rep.": "Republic of the Congo", "Egypt, Arab Rep.": "Egypt", "Micronesia, Fed. Sts.": "Micronesia",
           "Gambia, The": "The Gambia", "Hong Kong SAR, China": "Hong Kong", "Iran, Islamic Rep.": "Iran",
           "Korea, Rep.": "South Korea", "Macao SAR, China": "Macao", "Korea, Dem. People's Rep.": "North Korea",
           "Somalia, Fed. Rep.": "Somalia", "Turkiye": "Türkiye", "Venezuela, RB": "Venezuela", "Yemen, Rep.": "Yemen",
           "Russian Federation": "Russia", "Slovak Republic": "Slovakia", "Kyrgyz Republic": "Kyrgyzstan",
           "Lao PDR": "Laos", "Viet Nam": "Vietnam", "Syrian Arab Republic": "Syria", "Czechia": "Czech Republic",
           "Brunei Darussalam": "Brunei", "St. Lucia": "Saint Lucia", "St. Kitts and Nevis": "Saint Kitts and Nevis",
           "St. Vincent and the Grenadines": "Saint Vincent and the Grenadines", "Cabo Verde": "Cape Verde",
           "West Bank and Gaza": "Palestinian territories", "Puerto Rico (US)": "Puerto Rico"}


# ---------------------------------------------------------------- countries
def countries(root=ROOT):
    """ISO2 -> {name, region, iso3} from the World Bank country list kept in the repo."""
    rows = json.loads((Path(root) / "tools/globe-news/wb-countries.json").read_text())[1]
    out = {}
    for e in rows:
        if e["region"]["id"] == "NA":
            continue
        iso2, reg = e["iso2Code"], e["region"]["id"]
        if iso2 in OCEANIA:
            region = "oc"
        elif iso2 in NORTH_AFRICA or reg == "SSF":
            region = "af"
        else:
            region = {"EAS": "asia", "SAS": "asia", "ECS": "eu", "LCN": "latam", "MEA": "me", "NAC": "na"}.get(reg)
        out[iso2] = {"iso2": iso2, "iso3": e["id"], "name": DISPLAY.get(e["name"].strip(), e["name"].strip()), "region": region}
    out.setdefault("TW", {"iso2": "TW", "iso3": "TWN", "name": "Taiwan", "region": "asia"})
    out.setdefault("XK", {"iso2": "XK", "iso3": "XKX", "name": "Kosovo", "region": "eu"})
    return out


# ---------------------------------------------------------------- text normalisation
STOP = {"the", "a", "an", "of", "in", "on", "for", "to", "and", "with", "by", "at", "from", "its", "as", "is",
        "inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "sa", "ag", "nv", "llc", "lp",
        "holdings", "holding", "group", "project", "program", "programme", "billion", "million", "bn", "m", "us"}


def fold(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def tokens(text):
    return {w for w in fold(text).split() if w not in STOP and not w.isdigit() and len(w) > 1}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def norm_entity(name):
    return " ".join(w for w in fold(name).split() if w not in STOP)


def norm_url(url):
    """Comparable form of a source URL (scheme, www, trailing slash and case removed).

    World Bank project pages are reduced to their P-code; d-portal activity pages to the aid;
    Federal Register documents to their document number."""
    if not url:
        return ""
    u = url.strip()
    m = re.search(r"(?:project-detail/|worldbank\.org/)(P\d{6})", u, re.I) or re.search(r"[?&]id=(P\d{6})", u, re.I)
    if m:
        return "wb:" + m.group(1).upper()
    m = re.search(r"[#&?]aid=([^&]+)", u)
    if m and "d-portal" in u:
        return "iati:" + urllib.request.unquote(m.group(1))
    m = re.search(r"sec\.gov/Archives/edgar/data/(\d+)/(\d{18})", u)
    if m:
        return f"sec:{int(m.group(1))}:{m.group(2)}"
    m = re.search(r"federalregister\.gov/(?:documents|d)/(?:\d{4}/\d{2}/\d{2}/)?([0-9]{2,4}-[0-9]+|E\d-[0-9]+|[0-9]{2}-[0-9]+)", u)
    if m:
        return "fr:" + m.group(1)
    if re.search(r"//(data\.sec\.gov|data\.worldbank\.org|data\.bis\.org|www\.eia\.gov/opendata)", u):
        return ""  # dataset-level pages are shared by many records: never a duplicate key
    u = re.sub(r"^https?://", "", u, flags=re.I)
    u = re.sub(r"^www\.", "", u, flags=re.I)
    return u.rstrip("/").lower()


# ---------------------------------------------------------------- event families
FAMILY_RULES = [
    ("default-bankruptcy", r"bankrupt|default|debt-service|external-debt|restructur|insolven"),
    ("crisis", r"macro-stress|crisis|bank-npl|banking|bank-failure|conservatorship|recession|stress"),
    ("ipo-listing", r"^ipo$|listing|delisting|ipo"),
    ("m-and-a", r"acquisition|ownership-change|divestiture|spin_off|spin-off|merger|deal-agreement|agreement$"),
    ("monetary-policy", r"central-bank|policy-rate"),
    ("trade-sanctions-policy", r"sanction|export-control|trade-(remedy|ustr|adcvd|presidential|section|dispute)|"
                               r"^trade-dispute|tariff"),
    ("regulation-reform", r"economic-reform|major-financial-rule|major-rule|reform|regulation"),
    ("project-finance", r"project-finance|wb-approval|private-investment|^investment$|transport-asset|energy-asset|"
                        r"iati-commitment|budget-support|major-financing"),
    ("corporate-results", r"earnings|revenue|buyback|dividend|annual-results"),
    ("markets-fx-commodities", r"currency|fx|commodit|cereal|property-prices|corporate-credit|credit-|consumer-prices|"
                               r"inflation|savings|investment-share|nominal-income|agriculture"),
    ("trade-flows", r"^trade-(up|down)|export|import|port-|air-"),
    ("energy-tech-milestones", r"energy-shift|electricity|internet|mobile|milestone|faostat|energy"),
    ("elections", r"election"),
]
FAMILY_LABELS = {
    "default-bankruptcy": "Default, debt distress or bankruptcy",
    "crisis": "Economic or banking crisis",
    "ipo-listing": "IPO, listing or delisting",
    "m-and-a": "M&A and ownership change",
    "monetary-policy": "Monetary policy",
    "trade-sanctions-policy": "Trade policy and sanctions",
    "regulation-reform": "Regulation and economic reform",
    "project-finance": "Project and development finance",
    "corporate-results": "Corporate results",
    "markets-fx-commodities": "Markets, FX and commodities",
    "trade-flows": "Trade flows and transport",
    "energy-tech-milestones": "Energy, technology and production milestones",
    "elections": "Elections",
    "other": "Other",
}


def family(event_type):
    et = (event_type or "").lower()
    for fam, pattern in FAMILY_RULES:
        if re.search(pattern, et):
            return fam
    return "other"


def decade(year):
    return f"{int(year) // 10 * 10}s"

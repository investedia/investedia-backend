"""Shared helpers for the Global Company Intelligence pipeline (deterministic, no network here).

Everything in this package is deterministic: the same inputs give the same outputs.
Network adapters live in their own modules and write raw snapshots with a retrieval date and SHA-256,
so every later step can be re-run offline.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

# Owner's priority groups (2 Dec 2026). ISO 3166-1 alpha-2, upper case.
SOUTHEAST_ASIA = set("BN KH ID LA MY MM PH SG TH TL VN".split())
EASTERN_EUROPE = set("AL AM AZ BA BG BY CZ EE GE HR HU LT LV MD ME MK PL RO RS RU SI SK UA XK".split())
MIDDLE_EAST = set("AE BH EG IL IQ IR JO KW LB OM PS QA SA SY TR YE".split())
CARIBBEAN = set("AG AI AW BB BS BZ CU CW DM DO GD GY HT JM KN KY LC SR TC TT VC VG".split())
LATIN_AMERICA = set("AR BO BR CL CO CR EC GT HN MX NI PA PE PY SV UY VE".split())
OCEANIA = set("AU NZ FJ PG WS TO VU SB KI MH FM NR PW TV".split())

PRIORITY_ORDER = ["Africa", "Latin America", "Southeast Asia", "Middle East", "Eastern Europe", "Oceania", "Caribbean"]

# Legal-form suffixes removed for name matching only (never for display).
_SUFFIX = re.compile(
    r"\b(plc|ltd|limited|inc|incorporated|corp|corporation|co|company|sa|s\.a|sab de cv|sa de cv|s\.a\.b|ag|nv|bv|ab|asa|as|oyj|spa|s\.p\.a|"
    r"se|kk|tbk|pt|bhd|berhad|jsc|pjsc|ojsc|oao|pao|llc|lp|holdings?|group|grupo|groupe|cia|companhia|compania|sociedade anonima|sociedad anonima|"
    r"public company|anonim sirketi|a s|t a s|sanayi ve ticaret|ve ticaret|sanayi|the)\b\.?"
)


# Legal forms in non-Latin scripts, removed for matching only (Japanese, Chinese, Korean, Thai, Arabic, Cyrillic, Hebrew).
_SUFFIX_INTL = re.compile(r"株式会社|有限会社|合同会社|合名会社|合資会社|股份有限公司|有限责任公司|有限責任公司|有限公司|集团|集團|公司|"
                          r"주식회사|\(주\)|บริษัท|จำกัด|มหาชน|شركة|ش\.?م\.?ع|ش\.?م\.?ح|ذ\.?م\.?م|"
                          r"публичное акционерное общество|акционерное общество|общество с ограниченной ответственностью|пао|ао|ооо|בע\"?מ")


def norm_name(name: str) -> str:
    """Lower-case, strip accents, punctuation and common legal forms. Keeps letters of every script
    (an ASCII-only key would turn Japanese, Chinese or Arabic names into empty strings). Matching key only."""
    s = unicodedata.normalize("NFKC", str(name or ""))
    s = _SUFFIX_INTL.sub(" ", s)
    s = unicodedata.normalize("NFKD", s)
    out, base_latin = [], False
    for ch in s:  # drop accents on Latin letters only (keep Japanese voicing marks, Arabic vowels...)
        if unicodedata.combining(ch):
            if not base_latin:
                out.append(ch)
            continue
        base_latin = ord(ch) < 0x0250
        out.append(ch)
    s = unicodedata.normalize("NFKC", "".join(out)).casefold()
    s = s.replace("&", " and ").replace("ı", "i")
    s = re.sub(r"[^\w ]+|_", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\b([a-z])(?: ([a-z]))(?: ([a-z]))?\b(?= |$)", lambda m: "".join(x for x in m.groups() if x), s)  # "s a" -> "sa", "a s" -> "as"
    s = _SUFFIX.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_domain(url: str | None) -> str | None:
    if not url:
        return None
    s = str(url).strip().lower()
    s = re.sub(r"^[a-z]+://", "", s)
    s = s.split("/")[0].split("?")[0]
    s = re.sub(r"^www\d?\.", "", s)
    return s or None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_json(obj, path: Path, compact: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


class Countries:
    """ISO2 <-> name <-> World Bank region, from the World Bank country list (CC BY 4.0)."""

    ALIASES = {
        "united states of america": "US", "usa": "US", "united kingdom": "GB", "uk": "GB", "south korea": "KR",
        "korea, rep.": "KR", "russia": "RU", "turkey": "TR", "turkiye": "TR", "türkiye": "TR", "iran": "IR",
        "egypt": "EG", "vietnam": "VN", "viet nam": "VN", "czech republic": "CZ", "czechia": "CZ", "taiwan": "TW",
        "hong kong": "HK", "macau": "MO", "ivory coast": "CI", "cote d'ivoire": "CI", "côte d'ivoire": "CI",
        "democratic republic of the congo": "CD", "republic of the congo": "CG", "slovakia": "SK", "syria": "SY",
        "laos": "LA", "venezuela": "VE", "yemen": "YE", "bahamas": "BS", "gambia": "GM", "kyrgyzstan": "KG",
        "north macedonia": "MK", "palestine": "PS", "state of palestine": "PS", "brunei": "BN", "cape verde": "CV",
        "east timor": "TL", "timor-leste": "TL", "micronesia": "FM", "saint lucia": "LC", "curacao": "CW",
        "curaçao": "CW", "eswatini": "SZ", "swaziland": "SZ", "people's republic of china": "CN", "kingdom of the netherlands": "NL",
    }

    def __init__(self, wb_countries_json: Path):
        rows = load_json(wb_countries_json)[1]
        self.by_iso2, self.by_name = {}, {}
        for r in rows:
            if r["region"]["value"] == "Aggregates":
                continue
            iso2 = r["iso2Code"].upper()
            self.by_iso2[iso2] = {"iso2": iso2, "iso3": r["id"], "name": r["name"], "wb_region": r["region"]["value"],
                                  "income": r["incomeLevel"]["value"]}
            self.by_name[r["name"].lower()] = iso2
        for k, v in self.ALIASES.items():
            self.by_name.setdefault(k, v)
        self.by_iso2.setdefault("TW", {"iso2": "TW", "iso3": "TWN", "name": "Taiwan", "wb_region": "East Asia & Pacific", "income": "High income"})

    def iso2(self, value: str | None) -> str | None:
        if not value:
            return None
        v = str(value).strip()
        if len(v) == 2 and v.upper() in self.by_iso2:
            return v.upper()
        return self.by_name.get(v.lower())

    def name(self, iso2: str) -> str:
        return self.by_iso2.get(iso2, {}).get("name", iso2)

    def group(self, iso2: str | None) -> str:
        """Owner priority group, else a broad region name."""
        if not iso2:
            return "Unknown"
        if iso2 in SOUTHEAST_ASIA:
            return "Southeast Asia"
        if iso2 in CARIBBEAN:
            return "Caribbean"
        if iso2 in LATIN_AMERICA:
            return "Latin America"
        if iso2 in MIDDLE_EAST:
            return "Middle East"
        if iso2 in EASTERN_EUROPE:
            return "Eastern Europe"
        if iso2 in OCEANIA:
            return "Oceania"
        wb = self.by_iso2.get(iso2, {}).get("wb_region", "").strip()
        if wb.startswith("Sub-Saharan") or iso2 in {"DZ", "LY", "MA", "TN", "MR", "SD", "DJ"}:
            return "Africa"
        if iso2 in {"MT", "CY", "GI"}:
            return "Western Europe & Central Asia"  # World Bank files Malta under MENA; it is an EU financial centre
        if wb.startswith("Middle East"):
            return "South Asia" if iso2 in {"AF", "PK"} else "Middle East"
        if wb.startswith("Latin America"):
            return "Latin America"
        if wb == "North America":
            return "North America"
        if wb == "Europe & Central Asia":
            return "Western Europe & Central Asia"
        if wb == "South Asia":
            return "South Asia"
        if wb == "East Asia & Pacific":
            return "East Asia"
        return wb or "Unknown"

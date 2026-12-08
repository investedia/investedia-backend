"""Deterministic enrichment: source policy, display names, Investedia sector mapping, HQ verification, Wikidata name index."""
from __future__ import annotations

import math
import re
import unicodedata

from common import norm_name

# ------------------------------------------------------------------ source policy (rights decisions, 2 Dec 2026)
# publication_evidence=True: may count toward "verified" and be shown/attributed in published records.
SOURCE_POLICY = {
    "GLEIF": {"publication_evidence": True, "licence": "CC0 1.0", "note": "Golden Copy L1/L2 and ISIN mapping"},
    "Wikidata": {"publication_evidence": True, "licence": "CC0 1.0", "note": "structured data only (not images, not Wikipedia text)"},
    "GeoNames": {"publication_evidence": True, "licence": "CC BY 4.0", "note": "city coordinates; attribution required"},
    "NTA Japan": {"publication_evidence": True, "licence": "Public Data License v1.0 (Japan, CC BY 4.0 compatible)",
                  "note": "national corporate-number register; cite the NTA site and say the data was processed"},
    "ACRA Singapore": {"publication_evidence": True, "licence": "Singapore Open Data Licence v1.0",
                       "note": "ACRA corporate entities via data.gov.sg; commercial use allowed with the ODL attribution"},
    "CVM": {"publication_evidence": False, "licence": "ODbL 1.0 + CVM portal terms",
            "note": "a published directory built from CVM records is a Derivative Database: ODbL 4.4 share-alike + 4.6 offer. Held until the owner decides"},
    "ASX": {"publication_evidence": False, "licence": "site terms", "note": "commercial use needs ASX written consent"},
    "Borsa Istanbul / KAP": {"publication_evidence": False, "licence": "site terms", "note": "information purposes only; KAP terms not determined"},
    "NGX": {"publication_evidence": False, "licence": "site terms", "note": "republication prohibited without written permission"},
    "NSE Kenya": {"publication_evidence": False, "licence": "not determined", "note": "terms not found"},
    "GSE Ghana": {"publication_evidence": False, "licence": "not determined", "note": "terms PDF unreadable"},
    "BRVM": {"publication_evidence": False, "licence": "site terms", "note": "reproduction needs written authorisation"},
}


def exchange_policy_key(exchange: str) -> str:
    e = (exchange or "").lower()
    for k, v in (("asx", "ASX"), ("istanbul", "Borsa Istanbul / KAP"), ("kap", "Borsa Istanbul / KAP"), ("nigerian", "NGX"),
                 ("nairobi", "NSE Kenya"), ("ghana", "GSE Ghana"), ("brvm", "BRVM"), ("cvm", "CVM")):
        if k in e:
            return v
    return "unknown-exchange"


def allowed(source_key: str) -> bool:
    return SOURCE_POLICY.get(source_key, {}).get("publication_evidence", False)


# ------------------------------------------------------------------ display names
KEEP_UPPER = {"SA", "S.A.", "S/A", "AB", "AS", "ASA", "AG", "NV", "PLC", "LTD", "JSC", "PJSC", "LLC", "SE", "BV", "OYJ", "KK", "TBK", "BHD",
              "A.Ş.", "D.D.", "A.D.", "SPA", "S.P.A.", "SAB", "CV", "UK", "USA", "EU"}
TITLE_SUFFIX = {"INC": "Inc", "CO": "Co", "CORP": "Corp", "CORPORATION": "Corporation", "COMPANY": "Company", "GROUP": "Group", "LIMITED": "Limited"}
SMALL = {"ve", "and", "de", "da", "do", "dos", "das", "del", "la", "le", "les", "e", "of", "the", "y", "i", "et", "und", "van", "von", "für", "for"}


def display_name(s: str | None) -> str | None:
    """Readable name for ALL-CAPS registry names. Short all-caps tokens (≤4 letters, no vowels or known acronyms) stay upper."""
    if not s:
        return s
    s = re.sub(r"\s+", " ", re.sub(r"(\w)(S/A\.?)$", r"\1 \2", s.strip()))
    letters = [c for c in s if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) < 0.7 * len(letters):
        return s
    out = []
    for i, w in enumerate(s.split(" ")):
        core = w.strip(".,()-")
        if core.upper() in TITLE_SUFFIX:
            out.append(w.replace(core, TITLE_SUFFIX[core.upper()]))
        elif w.upper() in KEEP_UPPER or core.upper() in KEEP_UPPER:
            out.append(w)
        elif i and w.lower() in SMALL:
            out.append(w.lower())
        elif len(core) <= 4 and core.isalpha() and (not re.search(r"[AEIOUÁÉÍÓÚÂÊÔÃÕÄÖÜ]", core) or len(core) <= 3):
            out.append(w)  # acronym such as PLDT, BRD, IRB, YPF
        else:
            low = w.lower().replace("i̇", "i")
            out.append(low[:1].upper() + low[1:])
    return " ".join(out).replace(" - ", " – ")


# ------------------------------------------------------------------ sectors (Investedia's 20 sectors)
SECTOR_RULES = [
    ("Semiconductors", r"semiconduct|microchip|integrated circuit|wafer"),
    ("AI & software", r"software|internet|information technology|it services|computer|data processing|telecommunication equipment|electronics|technology|tecnologia|bilişim|yaz[iı]l[iı]m|video game"),
    ("Telecoms", r"telecom|mobile phone|wireless|cable television|telecomunica|iletişim|iletisim"),
    ("Banking & fintech", r"bank|banco|banca|banka|credit|leasing|financial service|financial sector|fintech|payment|consumer finance|brokerage|stock exchange|securities|intermedia|factoring|finans"),
    ("Insurance", r"insur|seguro|resseguro|sigorta|reinsur|assurance"),
    ("Real estate", r"real estate|property|properties|reit|imobili|inmobili|gayrimenkul|equity real estate"),
    ("Construction & cement", r"construct|cement|building material|engineering|infrastructure|constru|in[sş]aat|çimento"),
    ("Oil & gas", r"petroleum|oil|gas|refin|petrol|energy equipment|fuel"),
    ("Renewables & utilities", r"electric|utilit|renewable|solar|wind|hydro|power|energy|energia|enerji|water supply|saneamento|distribution of electricity"),
    ("Mining & metals", r"mining|mineral|metal|steel|iron|gold|copper|aluminium|aluminum|minera|madencilik|siderurg|extração"),
    ("Automotive & EVs", r"automotive|automobile|car |vehicle|auto part|otomotiv|veículo"),
    ("Airlines", r"airline|aviation|air transport|aerospace|aircraft|defen[cs]e"),
    ("Airports & ports", r"airport|port operat|seaport|harbour|harbor|terminal"),
    ("Transport & logistics", r"transport|logistic|shipping|railway|freight|courier|postal|trucking|transporte|lojist|ta[sş][iı]mac"),
    ("Hotels & tourism", r"hotel|tourism|travel|resort|hospitality|casino|leisure|turizm"),
    ("Healthcare & pharma", r"pharma|health|hospital|medical|biotech|drug|clinic|saúde|farmac|ila[cç]|sağl[iı]k|diagnost"),
    ("Agriculture & food", r"food|beverage|brew|dairy|agricult|agro|sugar|meat|poultry|fish|tobacco|alimento|gıda|tar[iı]m|bebida|drink|plantation|palm oil"),
    ("Media & entertainment", r"media|publish|broadcast|newspaper|television|entertainment|film|music|advertis|yay[iı]n"),
    ("Consumer goods & retail", r"retail|wholesale|consumer|textile|apparel|clothing|furniture|cosmetic|perfume|household|supermarket|varejo|comércio|tekstil|perakende|shopping"),
    ("Industrials & chemicals", r"chemical|plastic|paper|packaging|machinery|industrial|manufactur|capital goods|materials|glass|rubber|fertili|química|kimya|makine|holding|conglomerate|diversified"),
]
SECTOR_RULES = [(s, re.compile(p, re.I)) for s, p in SECTOR_RULES]


def sector_of(industries: list[str] | None, name: str | None = None) -> tuple[str | None, str | None]:
    """Return (sector, source) using industry labels first, then the company name. None if nothing matches."""
    for lab in industries or []:
        for sec, rx in SECTOR_RULES:
            if rx.search(lab) or rx.search(ascii_fold(lab)):
                return sec, f"industry: {lab}"
    for sec, rx in SECTOR_RULES:
        if name and (rx.search(name) or rx.search(ascii_fold(name))) and sec != "Industrials & chemicals":
            return sec, "name keyword"
    return None, None


# ------------------------------------------------------------------ geography helpers
def km(a: dict | None, b: dict | None) -> float | None:
    if not a or not b or a.get("lat") is None or b.get("lat") is None:
        return None
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def hq_verification(wd_geo: dict | None, gleif_hq_geo: dict | None, ro_geo: dict | None) -> dict:
    """Headquarters checked separately from the registered office.
    two-sources-agree: Wikidata P159 and GLEIF headquarters address within 40 km.
    conflict: both present and > 80 km apart (needs review).
    single-source: only one of them."""
    d = km(wd_geo, gleif_hq_geo)
    if d is not None:
        state = "two-sources-agree" if d <= 40 else ("conflict" if d > 80 else "near (40–80 km)")
    else:
        state = "single-source"
    ro = km(gleif_hq_geo or wd_geo, ro_geo)
    return {"state": state, "distance_km": round(d, 1) if d is not None else None,
            "registered_office_differs": (ro is not None and ro > 40)}


# ------------------------------------------------------------------ Wikidata exact-name index (listed/public companies)
def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


class WikidataNameIndex:
    """(normalised name, country) -> QID, only when unique in that country."""

    def __init__(self, items: list[tuple[str, str]], details: dict):
        counts, first = {}, {}
        for qid, cc in items:
            d = details.get(qid)
            if not d or not d.get("label") or re.match(r"^Q\d+$", d["label"]):
                continue
            k = (norm_name(d["label"]), cc)
            if not k[0]:
                continue
            counts[k] = counts.get(k, 0) + 1
            first.setdefault(k, qid)
        self.map = {k: q for k, q in first.items() if counts[k] == 1}

    def get(self, names: list[str | None], cc: str) -> str | None:
        hits = {self.map.get((norm_name(n), cc)) for n in names if n}
        hits.discard(None)
        return hits.pop() if len(hits) == 1 else None


# ------------------------------------------------------------------ ownership type (kept distinct, as the owner asked)
STATE_WORDS = re.compile(r"state[- ]owned|government[- ]owned|national oil|public sector undertaking|crown corporation|"
                         r"empresa (estatal|p[uú]blica)|state enterprise|ministry of finance|government of", re.I)


def ownership_type(listings, isin_domestic: bool, wd_types: list[str], owned_by: list[str], parent_lei_country: str | None,
                   hq_cc: str, has_parent: bool) -> tuple[str, str]:
    """listed | state-owned | multinational subsidiary | domestic subsidiary | private (with the reason)."""
    if any(STATE_WORDS.search(t) for t in wd_types) or any(STATE_WORDS.search(o) for o in owned_by):
        return "state-owned", "Wikidata type/owner"
    if listings:
        return "listed", "stock exchange listing (Wikidata)"
    if has_parent and parent_lei_country and parent_lei_country != hq_cc:
        return "multinational subsidiary", f"GLEIF parent registered in {parent_lei_country}"
    if has_parent:
        return "domestic subsidiary", "GLEIF parent in the same country"
    if isin_domestic:
        return "securities issuer (listing not confirmed)", "issues securities in its home market"
    return "private", "no listing, no parent reported"

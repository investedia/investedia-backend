"""Global Company Intelligence pipeline: classify, score, geocode, deduplicate, verify (deterministic, offline).

Inputs (all snapshots with SHA-256 in the run manifest):
  work/gleif-l1.json, gleif-rr.json, gleif-isin.json   GLEIF Golden Copy L1 + L2 + ISIN map (CC0)
  work/wd-lei-match.json, wd-details.json, wd-type-labels.json   Wikidata (CC0)
  dl/cvm_cad.csv          CVM registered companies (ODbL)
  dl/cities1000.zip        GeoNames cities (CC BY 4.0) for city-level coordinates
  raw/*                    existing Investedia company sets + exchange lists + World Bank

Status ladder (counts are reported separately):
  discovered         every economically plausible GENERAL entity in the priority countries
  candidate          discovered + relevance score >= 4 + commercial class
  verified           candidate + GLEIF FULLY_CORROBORATED + an independent second identity source
                     (Wikidata LEI link, CVM CNPJ, or exchange directory) + HQ country agrees
  publication_ready  verified + city-level HQ coordinates + not already in Investedia + rights OK

Usage:
  python3 tools/companies/intel/pipeline.py CI_DIR OUT_DIR
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import io
import json
import re
import sys
import unicodedata
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import PRIORITY_ORDER, Countries, dump_json, load_json, norm_domain, norm_name  # noqa: E402
from enrich import (SOURCE_POLICY, WikidataNameIndex, allowed, display_name, exchange_policy_key,  # noqa: E402
                    hq_verification, ownership_type, sector_of)

TARGET_GROUPS = PRIORITY_ORDER + ["East Asia", "South Asia"]

# ---------------------------------------------------------------- classification
EXCLUDE_NAME = [
    (r"\b(fund|fonds?|fondo|fundo|fundusz|fond|sicav|sicaf|ucits|etf|unit trust|investment trust|mutual)\b|yat[iı]r[iı]m fonu|portf[oö]y .*fon|menkul k[iı]ymet yat[iı]r[iı]m ortakl|gir[iı][sş]im sermayesi yat[iı]r[iı]m ortakl|\bfii\b|\bfidc\b|\bfip\b|\bfiagro\b", "fund"),
    (r"\bnfi\b|narodowy fundusz|\binvestments? (limited|ltd|s\.?a\.?|plc|ag|as|a\.s\.)\b|global investments|investi[cč]n[ií] spole[cč]nost|investment company", "investment-company"),
    (r"\bnominees?\b|\bthe trustee for\b|\b(topco|bidco|holdco|finco|propco|midco|spv)\b|\([a-z]{2,3} (one|two|three|four|five|six|seven|eight|nine|ten|[ivx]+|\d+)\)", "project-or-holding-vehicle"),
    (r"\b(pension|emeklilik|previd[eê]ncia|aposentadoria|fundacja|nadace|stiftung|foundation|fundaci[oó]n|funda[cç][aã]o|vakf[ıi])\b", "pension-or-foundation"),
    (r"\b(nemocnice|hospital|hospitals|szpital|hastane|klinik)\b", "public-institution"),
    (r"\b(institute of technology|higher education|instituto tecnol[oó]gico|polytechnic|polit[eé]cnico|university|universit|universidad|universidade|uniwersytet|college|school|academy|akademi|lyceum|gymnasium)\b", "education"),
    (r"\b(ministry|ministerio|minist[eé]rio|government|gobierno|governo|municipal|municipality|munic[ií]pio|prefeitura|city of|county|obec|m[eě]sto|gmina|powiat|republic of|state of|province of|authority)\b", "government"),
    (r"\b(central bank|banco central|bank negara|reserve bank|national bank of)\b", "central-bank"),
    (r"\b(parish|church|farnost|diocese|mosque|temple|association|asociaci[oó]n|associa[cç][aã]o|stowarzyszenie|spolek|club|union|federation|chamber of)\b", "nonprofit"),
    (r"securiti[sz]|securitiza[cç]|\(rf\)|\bissuer\b|\bscc\b|\bpcc\b|\bicc\b|collective investment|varl[iı]k kiralama|yat[iı]r[iı]m ortakl[iı][gğ][iı]|titulariza|\bspv\b|special purpose|\bdac\b|issuer designated|\bfunding\b|\bfinance (b\.?v|ltd|limited|plc|corp)|capital markets? (dac|ltd)|receivables|\btrust\b", "financing-vehicle"),
]
EXCLUDE_NAME = [(re.compile(p, re.I), c) for p, c in EXCLUDE_NAME]
NUMBERED = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty)\b")
OFFSHORE = set("KY VG BM BS MH JE GG IM AI TC".split())
WD_BAD_TYPE_WORDS = re.compile(r"municipal|parish|church|fund|university|school|hospital|government|ministry|central bank|nonprofit|foundation|association|city|town|district|village|kirch|research institution|stock exchange|regulated market|political|club|svěřenský", re.I)


def ascii_lower(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower().strip()


def classify(e: dict, wd: dict | None, type_labels: dict, has_children: bool) -> tuple[str, str | None]:
    """Return (class, reason). Classes other than 'commercial' are kept out of the commercial directory."""
    if e["category"] != "GENERAL":
        return {"FUND": "fund", "RESIDENT_GOVERNMENT_ENTITY": "government", "BRANCH": "branch",
                "SOLE_PROPRIETOR": "sole-proprietor", "INTERNATIONAL_ORGANIZATION": "international-org"}.get(e["category"], "other"), "gleif category"
    name = " ".join([e["name"] or ""] + (e.get("other_names") or []))
    for rx, cls in EXCLUDE_NAME:
        if rx.search(ascii_lower(name)) or rx.search(name):
            return cls, f"name matches {cls}"
    if wd:
        bad = [type_labels.get(t, "") for t in wd["types"] if WD_BAD_TYPE_WORDS.search(type_labels.get(t, ""))]
        good = [t for t in wd["types"] if not WD_BAD_TYPE_WORDS.search(type_labels.get(t, ""))]
        if bad and not good:
            return "non-commercial", "wikidata type: " + ", ".join(sorted(set(bad)))[:80]
    hq = e["headquarters"]["country"] or e["registered_office"]["country"]
    if e["jurisdiction"] in OFFSHORE and hq in OFFSHORE and not wd and not has_children:
        return "offshore-vehicle", "offshore registration and HQ, no other evidence"
    return "commercial", None


# ---------------------------------------------------------------- geocoding (GeoNames cities1000, CC BY 4.0)
# District / suburb / municipality names that GeoNames cities1000 lacks -> the city they belong to (hand-checked, 3 Dec 2026).
# Plotted at the city with precision "city (district alias)"; never finer than the city.
DISTRICTS = {
    "NG": {"victoria island": "Lagos", "ikoyi": "Lagos", "lekki": "Lagos", "ikeja": "Ikeja", "arepo": "Lagos", "edo": "Benin City"},
    "ZA": {"gauteng": "Johannesburg", "bryanston": "Sandton", "benmore": "Sandton", "sunninghill": "Sandton", "woodmead": "Sandton",
           "melrose": "Johannesburg", "waterfall": "Midrand", "ekurhuleni": "Germiston", "kempton park": "Kempton Park",
           "isando": "Kempton Park", "glen erasmia": "Kempton Park", "pinelands": "Cape Town", "bellville": "Bellville",
           "elsies river": "Cape Town", "parow east": "Cape Town", "umhlanga ridge": "Umhlanga", "new germany": "Pinetown",
           "hillcrest": "Durban", "waltloo": "Pretoria"},
    "MU": {"grand bay": "Grand Baie", "trianon": "Quatre Bornes"},
    "CL": {"las condes": "Santiago", "vitacura": "Santiago", "huechuraba": "Santiago", "santaigo de chile": "Santiago",
           "comuna de pudahuel": "Santiago", "pudahuel": "Santiago"},
    "AR": {"ciudad autonoma buenos aires": "Buenos Aires", "caba": "Buenos Aires", "vicente lopez": "Olivos"},
    "CO": {"bogota d.c.": "Bogotá", "bogotá d.c.": "Bogotá"}, "PE": {"surquillo": "Lima"},
    "BB": {"saint michael": "Bridgetown", "atlantic shores": "Oistins", "warrens": "Bridgetown", "christ church": "Oistins",
           "saint thomas": "Bridgetown"},
    "KY": {"camana bay": "George Town", "grand cayman": "George Town"}, "CW": {"curaçao": "Willemstad", "curacao": "Willemstad"},
    "IL": {"petach-tikva": "Petah Tikva"}, "TZ": {"kinondoni": "Dar es Salaam"}, "CD": {"gombe": "Kinshasa"},
    "KW": {"sharq": "Kuwait City"}, "BH": {"السيف": "Manama"}, "TN": {"ضفاف البحيرة": "Tunis", "المرسى": "La Marsa"},
    "EG": {"sharkiya": "Zagazig"}, "SC": {"providence": "Victoria"}, "DO": {"bavaro": "Punta Cana"},
}
# Batch-4 review (8 Dec 2026): GLEIF headquarters strings the city index does not resolve (prefecture + ward, district names).
for _cc, _m in {"JP": {"愛知県 名古屋市東区": "Nagoya", "愛知県 名古屋市熱田区": "Nagoya", "chiyoda ku": "Tokyo", "東京都": "Tokyo",
                       "神奈川県 横浜市西区": "Yokohama", "大阪府 大阪市住之江区": "Osaka", "広島県 安芸郡府中町": "Hiroshima",
                       "周南市": "Shunan", "宇部市": "Ube"},
                "CZ": {"praha 4": "Prague"}, "HK": {"central and western district": "Hong Kong"},
                "IN": {"jegurupadu": "Rajahmundry"}, "ID": {"jakarta pusat": "Jakarta"},
                "CN": {"peking": "Beijing", "浦东新区": "Shanghai"}}.items():
    DISTRICTS.setdefault(_cc, {}).update(_m)
# Batch-6 review (8 Dec 2026): city-level names only; addresses that give just a state, region or an ambiguous ward stay in review.
for _cc, _m in {"ID": {"jakarta selatan": "Jakarta"}, "KR": {"incheon metropolitan city": "Incheon", "daegu metropolitan city": "Daegu",
                       "busan metropolitan city": "Busan", "ulsan metropolitan city": "Ulsan", "sejong special autonomous city": "Sejong"},
                "LA": {"vientiane capital": "Vientiane"}, "IN": {"ranchi sadar": "Ranchi", "bhubneshwar": "Bhubaneswar", "bhubneswar": "Bhubaneswar"},
                "BG": {"столична": "Sofia"}, "CZ": {"praha 9": "Prague", "praha 10": "Prague"},
                "JP": {"koto ku": "Tokyo", "兵庫県 姫路市飾磨区": "Himeji", "静岡県 静岡市駿河区": "Shizuoka", "福岡県 福岡市博多区": "Fukuoka"},
                "PH": {"taguig city": "Taguig"}, "KW": {"safat": "Kuwait City"}, "DK": {"aalborg øst": "Aalborg", "kobenhavn k": "Copenhagen",
                       "københavn k": "Copenhagen", "københavn v": "Copenhagen", "nordhavn": "Copenhagen"},
                "EG": {"6th october city": "6th of October City"}, "KZ": {"asthana": "Astana"}, "AT": {"st.pölten": "Sankt Pölten"},
                "TW": {"taipei city": "Taipei"}, "TH": {"กรุงเทมหานคร": "Bangkok"}, "AU": {"barangaroo": "Sydney"}, "BH": {"الواجهة البحرية": "Manama"}, "AE": {"جزيرة ابوظبي": "Abu Dhabi"}}.items():
    DISTRICTS.setdefault(_cc, {}).update(_m)
# Batch-6 review round 2 (8 Dec 2026): GLEIF locality, suburb or misspelt town names mapped to the containing or adjacent
# municipality in GeoNames cities1000 (within about 15 km).
# Region- or state-only values (Kerala, East Java, Berkshire, Gyeonggi-do ...) are deliberately absent and stay in review.
for _cc, _m in {"AE": {"al maria island": "Abu Dhabi", "الفجير": "Fujairah"}, "AR": {"autonomous city of buenos aires": "Buenos Aires",
                       "rio grance": "Río Grande"},
                "AU": {"kwinana beach": "Kwinana"}, "BH": {"awali": "Riffa"}, "CA": {"saint-john": "Saint John"},
                "CH": {"le lignon": "Vernier"}, "CN": {"滨海新区": "Tianjin"}, "DE": {"ludwigsfelde ot genshagen": "Ludwigsfelde"},
                "DK": {"klampenborg": "Charlottenlund", "søborg": "Copenhagen"}, "ES": {"lemoa": "Bilbao", "valle de trápaga-trapagaran": "Bilbao"},
                "FR": {"oudalle": "Le Havre", "rives de l'yon": "La Roche-sur-Yon"}, "GR": {"lykobrysi": "Lykovrysi"},
                "ID": {"jakarta timur": "Jakarta", "kota jakarta pusat": "Jakarta", "tanjung enim": "Muara Enim"},
                "IL": {"hertzliya": "Herzliya"}, "IN": {"rangareddi": "Hyderabad", "rajnandgaon": "Rāj Nāndgaon", "umiam": "Shillong"},
                "IT": {"peschiera borromeo": "Milan"}, "JO": {"fuhaise": "Al Fuḩayş"},
                "JP": {"chuo ku": "Tokyo", "tokyo chiyoda-ku": "Tokyo"}, "KR": {"mapo-gu": "Seoul"},
                "KZ": {"rudniy": "Rudnyy"}, "MT": {"mriehel": "Birkirkara", "portomaso business tower, st julians": "San Ġiljan"},
                "NG": {"maitama": "Abuja"}, "NO": {"avaldsnes": "Kopervik", "paradis": "Bergen"},
                "PL": {"chorula": "Gogolin"}, "US": {"wall": "Belmar"}, "ZA": {"illovo": "Sandton", "lonehill": "Sandton", "melrose north": "Johannesburg"}
                }.items():
    DISTRICTS.setdefault(_cc, {}).update(_m)


PARTIAL_OK_REGIONS = {"Africa", "Latin America", "Caribbean", "Middle East"}


class Geo:
    def __init__(self, zip_path: Path):
        self.idx: dict[tuple, list] = collections.defaultdict(list)
        with zipfile.ZipFile(zip_path) as z:
            with z.open("cities1000.txt") as f:
                for row in csv.reader(io.TextIOWrapper(f, encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
                    gid, name, asc, alt, lat, lon, cc, pop = row[0], row[1], row[2], row[3], float(row[4]), float(row[5]), row[8], int(row[14] or 0)
                    rec = (pop, gid, name, lat, lon)
                    raw = [name, asc] + [a for a in alt.split(",") if 1 < len(a) < 40]
                    keys = {ascii_lower(x) for x in raw} | {unicodedata.normalize("NFKC", x).casefold().strip() for x in raw}
                    for k in keys:
                        if k:
                            self.idx[(cc, k)].append(rec)

    def city(self, cc: str | None, city: str | None):
        if not cc or not city:
            return None
        city = unicodedata.normalize("NFKC", str(city)).strip()
        cands = [city, re.sub(r"\s*[-,(].*$", "", city), city.split()[-1] if " " in city else city] + \
            [x.strip() for x in re.split(r"[,/]", city) if x.strip()]
        if " " in city and city.isascii():  # "Trith Saint Leger" -> Trith-Saint-Léger, "Pangkal Pinang" -> Pangkalpinang (8 Dec 2026)
            cands += [city.replace(" ", "-"), city.replace(" ", "")]
        if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", city):  # Japanese/Chinese: also try without the ward/city suffix
            # Japanese "prefecture city-市 ward-区": the city comes first. The ward alone is ambiguous (Kita-ku, Chūō-ku exist in many cities)
            # and was dropped on 8 Dec 2026 after it put Osaka and Fukuoka companies in Tokyo wards.
            cities = [m.group(1) for c in [city] for m in re.finditer(r"(?:^|[\s県府都道])([^\s県府都道市]+?)市", c)]
            cands = [city] + cities + cands[1:] + [re.sub(r"[区市町村]$", "", c) for c in list(cands) if not re.search(r"市.+区$", c)]
        for c in cands:
            hits = self.idx.get((cc, c.casefold())) or self.idx.get((cc, ascii_lower(c)))
            if hits:
                break
        else:
            hits = None
        k = ascii_lower(re.sub(r"\s*[-,(].*$", "", city))
        k = re.sub(r"^(city of|cidade de|ciudad de)\s+", "", k)
        hits = hits or self.idx.get((cc, k)) or self.idx.get((cc, ascii_lower(city)))
        alias = None
        if not hits:
            dm = DISTRICTS.get(cc, {})
            for c in [city] + [x.strip() for x in re.split(r"[,/-]", city)]:
                alias = dm.get(unicodedata.normalize("NFKC", c).casefold().strip())
                if alias:
                    hits = self.idx.get((cc, alias.casefold())) or self.idx.get((cc, ascii_lower(alias)))
                    break
        if not hits:
            return None
        hits = sorted(set(hits), key=lambda r: (-r[0], r[1]))
        top = hits[0]
        return {"lat": round(top[3], 4), "lon": round(top[4], 4), "geonames_id": top[1], "matched": top[2],
                "precision": "city (district alias)" if alias else "city", "confidence": "unique" if len(hits) == 1 else "most-populous-of-%d" % len(hits),
                "source": "GeoNames cities1000 (CC BY 4.0)"}


def wd_coord(wd: dict | None):
    if not wd:
        return None
    for hq_id, h in sorted(wd["hq"].items()):
        m = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", h.get("coord") or "")
        if m:
            return {"lat": round(float(m.group(2)), 4), "lon": round(float(m.group(1)), 4), "wikidata_hq": hq_id, "matched": h.get("label"),
                    "precision": "city-or-site", "confidence": "wikidata-p159", "source": "Wikidata P159/P625 (CC0)"}
    return None


# ---------------------------------------------------------------- existing Investedia companies
def existing_keys(raw: Path, C: Countries):
    qids, names, domains = set(), set(), set()
    for x in load_json(raw / "companies-wd.json")["companies"]:
        qids.add(x.get("q"))
        names.add((norm_name(x.get("n")), (x.get("cc") or "").upper()))
        if norm_domain(x.get("w")): domains.add(norm_domain(x.get("w")))
    for x in load_json(raw / "companies-more.json")["companies"]:
        names.add((norm_name(x.get("name")), C.iso2(x.get("country")) or ""))
    for x in load_json(raw / "companies.json")["companies"]:
        names.add((norm_name(x.get("name")), (x.get("cc") or "").upper()))
        if norm_domain(x.get("website")): domains.add(norm_domain(x.get("website")))
    return qids, names, domains


GENERIC_WORDS = set("""banco bank banka banca bancorp group grupo groupe holding holdings global international internacional
national nacional industries industrias industria industrial company companhia compania corporation corp foods food
de do da del la le the and of y e et participacoes participaciones investimentos financial finance financeira
services servicos servicios co inc limited plc sa ltd tbk bhd pcl jsc""".split())


class DupIndex:
    """Exact and conservative fuzzy duplicate detection against existing Investedia companies (never merges, only flags)."""

    def __init__(self, names: set):
        self.exact = {n for n in names if n[0]}
        # index every significant word (>= 4 letters) so 'banco bradesco' finds existing 'bradesco'
        self.by_word = collections.defaultdict(list)
        for n, cc in names:
            toks = set(n.split())
            for t in toks:
                if len(t) >= 4:
                    self.by_word[(cc, t)].append(toks)

    def check(self, cands: list[str], cc: str, country: str | None = None):
        keys = [norm_name(c) for c in cands if c]
        generic = GENERIC_WORDS | set(norm_name(country or "").split())
        keys = [k for k in keys if k]
        for k in keys:
            if (k, cc) in self.exact:
                return "same normalised name + country already in Investedia"
        for k in sorted(set(keys)):
            toks = set(k.split())
            if not toks:
                continue
            seen = []
            for t in sorted(toks):
                seen += self.by_word.get((cc, t), [])
            for ex in sorted(seen, key=lambda s: " ".join(sorted(s))):
                # containment counts only when the extra words are generic ("banco bradesco" ~ "bradesco"),
                # not when they name something else ("vale fertilizantes" is not "vale")
                if ex < toks and (toks - ex) <= generic:
                    return "possible duplicate: existing name '%s' is contained in this name (review)" % " ".join(sorted(ex))
                if toks < ex and (ex - toks) <= generic and len(k) >= 4:
                    return "possible duplicate: this name is contained in existing '%s' (review)" % " ".join(sorted(ex))
        return None


def exchange_lists(raw: Path, C: Countries):
    out = {}
    country_of = {"brvm": None, "gse-gh": "GH", "ngx": "NG", "nse-ke": "KE"}
    for f in sorted((raw / "listed-companies").glob("*.json")):
        d = load_json(f)
        for x in d["listings"]:
            name = x.get("CompanyName") or x.get("name") or x.get("Name") or x.get("company") or ""
            sym = x.get("Symbol") or x.get("symbol") or x.get("ticker") or ""
            cc = (country_of.get(f.stem) or C.iso2(x.get("country") or x.get("Country")) or "")
            out.setdefault((norm_name(name), cc), []).append({"exchange": d.get("exchange"), "ticker": sym, "source_url": d.get("source_url"),
                                                              "checked_at": d.get("checked_at"), "name": name})
    for f in sorted((raw.parent / "dl/exchanges").glob("*.json")) if (raw.parent / "dl/exchanges").exists() else []:
        d = load_json(f)
        for x in d["issuers"]:
            out.setdefault((norm_name(x["name"]), d["country"]), []).append({"exchange": d["exchange"], "ticker": x.get("ticker"), "source_url": d["source_url"],
                                                                             "checked_at": d["retrieved_at"][:10], "name": x["name"], "city": x.get("city"),
                                                                             "industry": x.get("industry"), "rights": d.get("rights")})
    return out


def cvm_registry(path: Path):
    out = {}
    with open(path, encoding="latin1") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if r["SIT"] != "ATIVO":
                continue
            cnpj = re.sub(r"\D", "", r["CNPJ_CIA"])
            out[cnpj] = {"cnpj": cnpj, "cvm_code": r["CD_CVM"], "name": r["DENOM_SOCIAL"], "trade_name": r["DENOM_COMERC"],
                         "sector": r["SETOR_ATIV"], "category": r["CATEG_REG"], "market": r["TP_MERC"], "issuer_status": r["SIT_EMISSOR"],
                         "city": r["MUN"], "state": r["UF"], "control": r["CONTROLE_ACIONARIO"]}
    return out


# ---------------------------------------------------------------- main build
# ---------------------------------------------------------------- record building (v2)
SSIC = [("01", "03", "Agriculture & food"), ("05", "09", "Mining & metals"), ("10", "12", "Agriculture & food"),
        ("13", "18", "Consumer goods & retail"), ("19", "19", "Oil & gas"), ("20", "20", "Industrials & chemicals"),
        ("21", "21", "Healthcare & pharma"), ("22", "25", "Industrials & chemicals"), ("26", "26", "Semiconductors"),
        ("27", "28", "Industrials & chemicals"), ("29", "29", "Automotive & EVs"), ("30", "33", "Industrials & chemicals"),
        ("35", "39", "Renewables & utilities"), ("41", "43", "Construction & cement"), ("45", "45", "Automotive & EVs"),
        ("46", "47", "Consumer goods & retail"), ("49", "50", "Transport & logistics"), ("51", "51", "Airlines"),
        ("52", "53", "Transport & logistics"), ("55", "56", "Hotels & tourism"), ("58", "60", "Media & entertainment"),
        ("61", "61", "Telecoms"), ("62", "63", "AI & software"), ("64", "64", "Banking & fintech"), ("65", "65", "Insurance"),
        ("66", "66", "Banking & fintech"), ("68", "68", "Real estate"), ("86", "88", "Healthcare & pharma")]


def ssic_sector(code: str | None) -> str | None:
    """Singapore SSIC 2020 division (first two digits) -> Investedia sector; ISIC-aligned divisions."""
    d = (code or "")[:2]
    return next((s for a, b, s in SSIC if a <= d <= b), None) if d.isdigit() else None


def relevance(listings, wd, isin_n, kids, emp) -> int:
    score = 3 if listings else 0
    score += 2 if wd and wd.get("enwiki") else 0
    score += 2 if isin_n else 0
    score += 2 if kids["direct"] + kids["ultimate"] >= 2 else 0
    score += 2 if emp >= 250 else (1 if emp >= 50 else 0)
    score += 1 if wd and wd.get("web") else 0
    score += 1 if wd and wd.get("industry") else 0
    score += 1 if wd else 0
    return score


def decide_status(cls, score, validation, publishable_second, country_ok, hq, hq_check, dup, offshore_reg) -> str:
    """The status ladder. Only publication-permitted sources can make a record 'verified'."""
    if cls != "commercial" or score < 4:
        return "discovered"
    if not (validation == "FULLY_CORROBORATED" and publishable_second and country_ok):
        return "candidate"
    if hq and hq.get("lat") is not None and not dup and not offshore_reg and hq_check["state"] != "conflict":
        return "publication_ready"
    return "verified"


def build(ci: Path, out: Path):
    C = Countries(ci / "raw/wb-countries.json")
    W = ci / "work"
    L1 = load_json(W / "gleif-l1.json")["entities"]
    RR = load_json(W / "gleif-rr.json")
    ISIN = load_json(W / "gleif-isin.json")["issuers"]
    WDM = load_json(W / "wd-lei-match.json")
    JPM = load_json(W / "wd-jp-match.json") if (W / "wd-jp-match.json").exists() else {}
    WDD = load_json(W / "wd-details.json"); WDD.pop("_meta", None)
    TL = load_json(W / "wd-type-labels.json")
    NAMEIDX = WikidataNameIndex([tuple(x) for x in load_json(W / "wd-listed-target.json")], WDD) if (W / "wd-listed-target.json").exists() else None
    geo = Geo(ci / "dl/cities1000.zip")
    ex_qids, ex_names, ex_domains = existing_keys(ci / "raw", C)
    DUP = DupIndex(ex_names)
    ex_leis = set()  # LEIs of companies already in Investedia, through their Wikidata items (catches other-language names)
    ex_sector_by_qid = {x["q"]: x.get("s") for x in load_json(ci / "raw/companies-wd.json")["companies"] if x.get("s")}
    ex_sector_by_lei = {}
    if (W / "wd-lei.tsv").exists():
        for line in (W / "wd-lei.tsv").read_text().splitlines()[1:]:
            a, b = (line.split("\t") + [""])[:2]
            q = a.strip("<>").rsplit("/", 1)[-1]
            if q in ex_qids:
                ex_leis.add(b.strip('"'))
                if ex_sector_by_qid.get(q):
                    ex_sector_by_lei[b.strip('"')] = ex_sector_by_qid[q]
    reuse = {x["q"]: {"description": x.get("d"), "logo": x.get("lg")} for x in load_json(ci / "raw/companies-wd.json")["companies"] if x.get("d") or x.get("lg")}
    exch = exchange_lists(ci / "raw", C)
    cvm = cvm_registry(ci / "dl/cvm_cad.csv") if (ci / "dl/cvm_cad.csv").exists() else {}  # internal evidence only (ODbL, held)
    # official national registries with commercial-reuse licences (work/registry-<CC>.json, built by registry adapters)
    REG = {}
    for f in sorted(W.glob("registry-*.json")):
        d = load_json(f)
        for l, rec in d["matches"].items():
            REG[l] = dict(rec, _source=d["source"], _policy=d["policy"], _licence=d["licence"], _attribution=d["attribution"], _retrieved=d["retrieved"])
    PARENTS = load_json(W / "gleif-parents.json") if (W / "gleif-parents.json").exists() else {}
    EXTRA = load_json(W / "wd-release-extra.json") if (W / "wd-release-extra.json").exists() else {}
    today = dt.date.today().isoformat()
    stats, classes = collections.Counter(), collections.Counter()
    records = []
    linked_qids = set()

    for lei in sorted(L1):
        e = L1[lei]
        hq_cc = e["headquarters"]["country"] or e["registered_office"]["country"]
        if C.group(hq_cc) not in TARGET_GROUPS:
            stats["skipped_outside_target"] += 1
            continue
        stats["discovered_total"] += 1
        # Wikidata identity: LEI link > Japan corporate number > unique exact name (listed/public companies)
        qids, how = WDM.get(lei, []), "P1278 LEI"
        if not qids and lei in JPM:
            qids, how = [JPM[lei]], "P3225 Japanese corporate number = GLEIF registry ID"
        if not qids and NAMEIDX:
            q = NAMEIDX.get([e["name"]] + (e.get("other_names") or []), hq_cc)
            if q:
                qids, how = [q], "unique exact normalised name + country (listed/public company)"
        wd = WDD.get(qids[0]) if len(qids) == 1 else None
        if wd:
            linked_qids.add(qids[0])
        kids = RR["children"].get(lei, {"direct": 0, "ultimate": 0})
        cls, why = classify(e, wd, TL, kids["direct"] + kids["ultimate"] >= 2)
        exl = exch.get((norm_name(e["name"]), hq_cc), [])
        if cls == "commercial" and any((x.get("industry") or "").startswith("Not Applic") for x in exl):
            cls, why = "investment-company", "listed investment vehicle (exchange industry 'Not Applicable')"
        classes[cls] += 1
        stats["discovered_commercial"] += cls == "commercial"
        cnpj = re.sub(r"\D", "", e["registry"]["id"] or "") if hq_cc == "BR" else ""
        cv = cvm.get(cnpj) if cnpj else None
        # evidence, with the rights policy applied per source
        evidence = [{"source": "GLEIF Golden Copy L1", "policy": "GLEIF", "id": lei, "validation": e["validation"], "counts": True, "retrieved": today}]
        if wd:
            evidence.append({"source": "Wikidata", "policy": "Wikidata", "id": qids[0], "match": how, "counts": True, "retrieved": today})
        if ISIN.get(lei):
            evidence.append({"source": "GLEIF–ANNA ISIN-LEI mapping", "policy": "GLEIF", "id": f"{len(ISIN[lei])} ISIN(s)", "counts": True, "retrieved": today})
        reg = REG.get(lei)
        if reg and not reg.get("closed") and allowed(reg["_policy"]):
            evidence.append({"source": reg["_source"], "policy": reg["_policy"], "id": reg["id"], "match": "registry number = GLEIF registration ID",
                             "counts": True, "licence": reg["_licence"], "retrieved": reg["_retrieved"]})
        internal = []
        if cv:
            internal.append({"source": "CVM cadastro (internal check only)", "policy": "CVM", "id": f"CNPJ {cnpj}", "counts": False})
        for x in exl:
            internal.append({"source": x["exchange"] + " directory (internal check only)", "policy": exchange_policy_key(x["exchange"]), "id": x["ticker"], "counts": False})
        listings = [{"exchange": a, "ticker": b or None, "source": "Wikidata P414/P249"} for a, b in (wd or {}).get("listings", [])]
        emp = max([float(x) for x in (wd or {}).get("emp", []) if re.match(r"^[\d.]+$", x)] or [0])
        score = relevance(listings, wd, len(ISIN.get(lei, [])), kids, emp)
        if any(i[:2] == hq_cc for i in ISIN.get(lei, [])):
            score += 2  # issues securities in its home market (exchange-listed shares or local bonds)
        rel = RR["parents"].get(lei, {})
        if reg and not reg.get("closed"):
            score += 2  # confirmed in the official national register
            if rel:
                score += 1  # part of a reporting group (GLEIF Level 2): significant subsidiary
        if reg and reg.get("closed"):
            cls, why = "closed", "closed in the national register"
        # Tier D: subsidiary of a known group (GLEIF Level 2 consolidation): parent already in Investedia or a group of >= 20 entities
        up = rel.get("ultimate") or rel.get("direct")
        gsize = RR.get("group_size", {}).get(up, 0) if up else 0
        group_known = bool(up) and up != lei and (up in ex_leis or gsize >= 20)
        if group_known and cls == "commercial" and NUMBERED.search(ascii_lower(e["name"] or "")):
            cls, why = "project-or-holding-vehicle", "numbered project company inside a group"
        # Tier E: member of any consolidated group of >= 3 entities (GLEIF Level 2 alone; no Wikidata dependency)
        group_member = (not group_known) and bool(up) and up != lei and gsize >= 3
        if group_member and cls == "commercial" and NUMBERED.search(ascii_lower(e["name"] or "")):
            cls, why = "project-or-holding-vehicle", "numbered project company inside a group"
        if group_member:
            score += 4
            evidence.append({"source": "GLEIF Level 2 consolidation (accounting parent)", "policy": "GLEIF", "id": f"ultimate parent {up}",
                             "group_size": gsize, "parent_in_investedia": False, "counts": True, "retrieved": today})
        if group_known:
            score -= 3
            score += 4 if up in ex_leis else 3  # parent already on Investedia = significant on its own
            evidence.append({"source": "GLEIF Level 2 consolidation (accounting parent)", "policy": "GLEIF", "id": f"ultimate parent {up}",
                             "group_size": gsize, "parent_in_investedia": up in ex_leis, "counts": True, "retrieved": today})
            score += 3
        # locations: HQ verified separately from registered office
        wd_geo = wd_coord(wd)
        gl_hq = geo.city(hq_cc, e["headquarters"]["city"])
        ro = geo.city(e["registered_office"]["country"], e["registered_office"]["city"])
        hq_check = hq_verification(wd_geo, gl_hq, ro)
        hq = wd_geo or gl_hq
        if hq and not wd_geo:
            hq = dict(hq, from_address="GLEIF headquarters address")
        if not hq and reg:
            rg = geo.city(hq_cc, (reg.get("address") or {}).get("city_en")) or geo.city(hq_cc, (reg.get("address") or {}).get("city"))
            if rg:
                hq = dict(rg, from_address="national register head-office address")
        names = [e["name"], (wd or {}).get("label")] + (e.get("other_names") or [])
        website = sorted((wd or {}).get("web") or [None])[0]
        dup = None
        if wd and qids[0] in ex_qids:
            dup = "wikidata-id already in Investedia"
        elif lei in ex_leis:
            dup = "LEI of an existing Investedia company (via Wikidata)"
        else:
            dup = DUP.check(names, hq_cc, C.name(hq_cc)) or (("same official domain already in Investedia") if website and norm_domain(website) in ex_domains else None)
        offshore_reg = e["jurisdiction"] in OFFSHORE or e["registered_office"]["country"] in OFFSHORE
        country_ok = (e["registered_office"]["country"] == hq_cc) or bool(wd)
        publishable_second = any(ev["counts"] for ev in evidence[1:])
        status = decide_status(cls, score, e["validation"], publishable_second, country_ok, hq, hq_check, dup, offshore_reg)
        # priority regions (owner, 3 Dec 2026): GLEIF "partially corroborated" records are accepted only for members of a
        # GLEIF-reported corporate group with HQ and legal seat in the same country; flagged in the record
        partial_ok = (status == "candidate" and e["validation"] == "PARTIALLY_CORROBORATED" and (group_known or group_member)
                      and e["registered_office"]["country"] == hq_cc and C.group(hq_cc) in PARTIAL_OK_REGIONS)
        if partial_ok:
            status = decide_status(cls, score, "FULLY_CORROBORATED", publishable_second, country_ok, hq, hq_check, dup, offshore_reg)
        stats["stage_" + status] += 1
        stats["duplicate_of_existing"] += bool(dup)
        if status == "discovered" and cls == "commercial":
            continue
        label = (wd or {}).get("label")
        name = display_name(label) if label and not re.match(r"^Q\d+$", label) else display_name(e["name"])
        if not re.search(r"[A-Za-z]", name or ""):  # non-Latin legal name: prefer a Latin-script name GLEIF holds
            alt = next((o for o in (e.get("other_names") or []) if re.search(r"[A-Za-z]{3}", o or "")), None)
            if alt:
                name = display_name(alt)
        industries = (wd or {}).get("industry") or []
        sector, sector_src = sector_of(industries, e["name"])
        if not sector and reg and reg.get("ssic"):
            sector = ssic_sector(reg["ssic"][0][0])
            sector_src = f"official industry code SSIC {reg['ssic'][0][0]} ({reg['_source']})" if sector else sector_src
        if not sector:
            pl0 = rel.get("ultimate") or rel.get("direct")
            if pl0 and ex_sector_by_lei.get(pl0):
                sector, sector_src = ex_sector_by_lei[pl0], "inherited from parent company on Investedia"
        pl = rel.get("direct") or rel.get("ultimate")
        own, own_why = ownership_type(listings, any(i[:2] == hq_cc for i in ISIN.get(lei, [])), [TL.get(t, "") for t in (wd or {}).get("types", [])],
                                      (EXTRA.get(qids[0]) or {}).get("owned_by", []) if wd else [], (PARENTS.get(pl) or {}).get("country"), hq_cc, bool(pl))
        ex = EXTRA.get(qids[0]) if wd else None
        records.append({
            "id": f"lei:{lei}", "name": name, "legal_name": e["name"], "iso2": hq_cc, "country": C.name(hq_cc), "group": C.group(hq_cc),
            "class": cls, "class_reason": why, "status": status, "relevance": score, "duplicate": dup,
            "tier": "A: registry + Wikidata" if wd else ("C: GLEIF + national register" if reg and not reg.get("closed") else ("B: registry + securities-issuer mapping" if ISIN.get(lei) else ("D: registry + subsidiary of a known group" if group_known else
                     ("E: registry + member of a consolidated group" if group_member else None)))),
            "corporate_group": {"ultimate_parent": up, "size": gsize, "parent_in_investedia": up in ex_leis} if up else None,
            "ownership": own, "ownership_reason": own_why,
            "parent": ({"lei": pl, "name": display_name((PARENTS.get(pl) or {}).get("name")), "country": (PARENTS.get(pl) or {}).get("country"),
                        "source": "GLEIF Level 2 (CC0)"} if pl else None),
            "description": ({"text": ex["desc"], "source": "Wikidata description (CC0)"} if ex and ex.get("desc") else
                            ({"text": reuse[qids[0]]["description"], "source": "existing Investedia record (Codex enrichment)"} if wd and (reuse.get(qids[0]) or {}).get("description") else None)),
            "logo": ({"file": ex["logo"], "source": "Wikimedia Commons", "licence": "PENDING per-file check (not publishable until checked)"} if ex and ex.get("logo") else None),
            "registry": ({"source": reg["_source"], "id": reg["id"], "kind": reg.get("kind"), "address": reg.get("address"),
                          "address_role": reg.get("address_role"), "attribution": reg["_attribution"],
                          "ssic": reg.get("ssic"), "status": reg.get("status")} if reg else None),
            "ids": {"lei": lei, "wikidata": qids[0] if len(qids) == 1 else None, "wikidata_match": how if wd else None,
                    "registry": e["registry"], "isin_count": len(ISIN.get(lei, []))},
            "hq": {"city": e["headquarters"]["city"], "address_country": hq_cc, **(hq or {}), "verification": hq_check},
            "registered_office": {k: e["registered_office"][k] for k in ("city", "region", "country", "postal")},
            "listings": listings, "website": website, "industry": industries or None, "sector": sector, "sector_source": sector_src,
            "employees": int(emp) or None,
            "founded": (sorted(wd["inception"])[0] if wd and wd.get("inception") else e["created"]),
            "private": not listings and not ISIN.get(lei),
            "relationships": {"gleif_direct_parent": rel.get("direct"), "gleif_ultimate_parent": rel.get("ultimate"),
                              "gleif_children": kids, "wikidata_parent": (wd or {}).get("parent") or None},
            "enwiki": (wd or {}).get("enwiki"),
            "evidence": evidence, "internal_evidence": internal,
            "reused": reuse.get(qids[0]) if wd else None,
            "validation_note": ("GLEIF record partially corroborated; accepted as a member of a GLEIF-reported group (priority region rule)"
                                if partial_ok else None),
            "needs": (["review: registered offshore, operating HQ elsewhere"] if offshore_reg else []) + (["review: HQ sources conflict"] if hq_check["state"] == "conflict" else []),
            "rights": {"identity": "CC0 (GLEIF, Wikidata)" + (f" + {reg['_licence']}" if reg else ""), "coordinates": hq["source"] if hq else None,
                       "logo": "reused from existing Investedia record" if wd and reuse.get(qids[0], {}).get("logo") else "not collected",
                       "description": "reused" if wd and reuse.get(qids[0], {}).get("description") else "not generated (no AI spend)"},
            "links": {"news": [], "events": [], "projects": [], "parent_in_directory": None, "subsidiaries_in_directory": []},
        })

    # rights-held records: official registers/exchanges whose terms do not allow publication use (kept for the owner, never verified)
    used = {(norm_name(r["legal_name"]), r["iso2"]) for r in records}
    held = collections.Counter()
    for cnpj, cv in cvm.items():
        if cv["category"] == "Categoria A" and (norm_name(cv["name"]), "BR") not in used:
            held["CVM"] += 1
    for (nk, cc), xs in exch.items():
        if (nk, cc) not in used:
            held[exchange_policy_key(xs[0]["exchange"])] += 1
    stats.update({f"held_for_rights_{k}": v for k, v in held.items()})

    # within-run duplicates (same name + country across LEIs): keep the best, others related
    groups = collections.defaultdict(list)
    for r in records:
        if r["status"] in ("verified", "publication_ready"):
            groups[(norm_name(r["legal_name"]), r["iso2"])].append(r)
    for g in groups.values():
        if len(g) > 1:
            g.sort(key=lambda r: (-r["relevance"], r["ids"]["lei"]))
            for r in g[1:]:
                if r["status"] == "publication_ready":
                    stats["stage_publication_ready"] -= 1; stats["stage_verified"] += 1
                r["status"], r["duplicate"] = "verified", f"same name + country as {g[0]['ids']['lei']} (related entity)"
                stats["within_run_name_duplicates"] += 1
    records.sort(key=lambda r: (r["group"], r["country"], -r["relevance"], r["name"] or "", r["id"]))
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": "investedia.company-intel-run/v2", "built": today, "stats": dict(stats), "classes": dict(classes),
                "source_policy": SOURCE_POLICY, "wikidata_items_linked": len(linked_qids)}
    dump_json(manifest, out / "run-manifest.json")
    dump_json({"schema": "investedia.company-intel/v2", "companies": records}, out / "companies-intel.json", compact=True)
    return manifest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ci", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    m = build(a.ci, a.out)
    print(json.dumps(m["stats"], indent=1, sort_keys=True))


if __name__ == "__main__":
    main()

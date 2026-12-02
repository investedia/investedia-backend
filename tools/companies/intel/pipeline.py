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

# ---------------------------------------------------------------- classification
EXCLUDE_NAME = [
    (r"\b(fund|fonds?|fondo|fundo|fundusz|fond|sicav|sicaf|ucits|etf|unit trust|investment trust|mutual)\b|yat[iı]r[iı]m fonu|portf[oö]y .*fon|menkul k[iı]ymet yat[iı]r[iı]m ortakl|gir[iı][sş]im sermayesi yat[iı]r[iı]m ortakl|\bfii\b|\bfidc\b|\bfip\b|\bfiagro\b", "fund"),
    (r"\bnfi\b|narodowy fundusz|\binvestments? (limited|ltd|s\.?a\.?|plc|ag|as|a\.s\.)\b|global investments|investi[cč]n[ií] spole[cč]nost|investment company", "investment-company"),
    (r"\b(pension|emeklilik|previd[eê]ncia|aposentadoria|fundacja|nadace|stiftung|foundation|fundaci[oó]n|funda[cç][aã]o|vakf[ıi])\b", "pension-or-foundation"),
    (r"\b(nemocnice|hospital|hospitals|szpital|hastane|klinik)\b", "public-institution"),
    (r"\b(university|universit|universidad|universidade|uniwersytet|college|school|academy|akademi|lyceum|gymnasium)\b", "education"),
    (r"\b(ministry|ministerio|minist[eé]rio|government|gobierno|governo|municipal|municipality|munic[ií]pio|prefeitura|city of|county|obec|m[eě]sto|gmina|powiat|republic of|state of|province of|authority)\b", "government"),
    (r"\b(central bank|banco central|bank negara|reserve bank|national bank of)\b", "central-bank"),
    (r"\b(parish|church|farnost|diocese|mosque|temple|association|asociaci[oó]n|associa[cç][aã]o|stowarzyszenie|spolek|club|union|federation|chamber of)\b", "nonprofit"),
    (r"securiti[sz]|securitiza[cç]|titulariza|\bspv\b|special purpose|\bdac\b|issuer designated|\bfunding\b|\bfinance (b\.?v|ltd|limited|plc|corp)|capital markets? (dac|ltd)|receivables|\btrust\b", "financing-vehicle"),
]
EXCLUDE_NAME = [(re.compile(p, re.I), c) for p, c in EXCLUDE_NAME]
OFFSHORE = set("KY VG BM BS MH JE GG IM AI TC".split())
WD_BAD_TYPE_WORDS = re.compile(r"municipal|parish|church|fund|university|school|hospital|government|ministry|central bank|nonprofit|foundation|association|city|town|district|village|kirch|research institution|stock exchange|regulated market|political|club|svěřenský", re.I)


def display_name(s: str | None) -> str | None:
    """Readable name for ALL-CAPS registry names; legal name is always kept separately."""
    if not s or sum(c.isupper() for c in s) < 0.7 * sum(c.isalpha() for c in s):
        return s
    small = {"ve", "and", "de", "da", "do", "dos", "das", "e", "of", "the", "y", "i"}
    keep = {"A.Ş.", "S.A.", "S.A", "SA", "AB", "AS", "PLC", "LTD", "NV", "AG", "SE"}
    out = []
    for i, w in enumerate(s.split()):
        if w in keep:
            out.append(w)
        elif i and w.lower() in small:
            out.append(w.lower())
        else:
            out.append(w[:1] + w[1:].replace("I", "ı").lower().replace("ı", "i") if "İ" not in w else w[:1] + w[1:].lower().replace("i̇", "i"))
    return " ".join(out)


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
class Geo:
    def __init__(self, zip_path: Path):
        self.idx: dict[tuple, list] = collections.defaultdict(list)
        with zipfile.ZipFile(zip_path) as z:
            with z.open("cities1000.txt") as f:
                for row in csv.reader(io.TextIOWrapper(f, encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE):
                    gid, name, asc, alt, lat, lon, cc, pop = row[0], row[1], row[2], row[3], float(row[4]), float(row[5]), row[8], int(row[14] or 0)
                    rec = (pop, gid, name, lat, lon)
                    keys = {ascii_lower(name), ascii_lower(asc)} | {ascii_lower(a) for a in alt.split(",") if 2 < len(a) < 40}
                    for k in keys:
                        if k:
                            self.idx[(cc, k)].append(rec)

    def city(self, cc: str | None, city: str | None):
        if not cc or not city:
            return None
        k = ascii_lower(re.sub(r"\s*[-,(].*$", "", city))
        k = re.sub(r"^(city of|cidade de|ciudad de)\s+", "", k)
        hits = self.idx.get((cc, k)) or self.idx.get((cc, ascii_lower(city)))
        if not hits:
            return None
        hits = sorted(set(hits), key=lambda r: (-r[0], r[1]))
        top = hits[0]
        return {"lat": round(top[3], 4), "lon": round(top[4], 4), "geonames_id": top[1], "matched": top[2],
                "precision": "city", "confidence": "unique" if len(hits) == 1 else "most-populous-of-%d" % len(hits),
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


class DupIndex:
    """Exact and conservative fuzzy duplicate detection against existing Investedia companies (never merges, only flags)."""

    def __init__(self, names: set):
        self.exact = names
        self.by_cc_first = collections.defaultdict(list)
        for n, cc in names:
            toks = n.split()
            if toks:
                self.by_cc_first[(cc, toks[0])].append(set(toks))

    def check(self, cands: list[str], cc: str):
        keys = [norm_name(c) for c in cands if c]
        for k in keys:
            if (k, cc) in self.exact:
                return "same normalised name + country already in Investedia"
        for k in keys:
            toks = k.split()
            if not toks:
                continue
            for ex in self.by_cc_first.get((cc, toks[0]), []):
                if ex <= set(toks) and len(" ".join(sorted(ex))) >= 4:
                    return "possible duplicate: existing name '%s' is contained in this name (review)" % " ".join(sorted(ex))
            # also: this name's tokens contained in an existing longer name (e.g. 'bradesco' vs existing 'banco bradesco')
            for ex in self.by_cc_first.get((cc, toks[0]), []):
                if set(toks) <= ex and len(k) >= 4:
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
def build(ci: Path, out: Path):
    C = Countries(ci / "raw/wb-countries.json")
    W = ci / "work"
    L1 = load_json(W / "gleif-l1.json")["entities"]
    RR = load_json(W / "gleif-rr.json")
    ISIN = load_json(W / "gleif-isin.json")["issuers"]
    WDM = load_json(W / "wd-lei-match.json")
    WDD = load_json(W / "wd-details.json"); WDD.pop("_meta", None)
    TL = load_json(W / "wd-type-labels.json")
    geo = Geo(ci / "dl/cities1000.zip")
    ex_qids, ex_names, ex_domains = existing_keys(ci / "raw", C)
    DUP = DupIndex(ex_names)
    exch = exchange_lists(ci / "raw", C)
    cvm = cvm_registry(ci / "dl/cvm_cad.csv")
    today = dt.date.today().isoformat()

    stats = collections.Counter()
    classes = collections.Counter()
    records = []
    for lei in sorted(L1):
        e = L1[lei]
        hq_cc = e["headquarters"]["country"] or e["registered_office"]["country"]
        if C.group(hq_cc) not in PRIORITY_ORDER:
            stats["skipped_hq_outside_priority"] += 1
            continue
        qids = WDM.get(lei, [])
        wd = WDD.get(qids[0]) if len(qids) == 1 else None
        kids = RR["children"].get(lei, {"direct": 0, "ultimate": 0})
        cls, why = classify(e, wd, TL, kids["direct"] + kids["ultimate"] >= 2)
        classes[cls] += 1
        stats["discovered_total"] += 1
        stats["discovered_commercial"] += cls == "commercial"
        # independent identity evidence
        evidence = [{"source": "GLEIF Golden Copy L1", "id": lei, "validation": e["validation"], "lei_status": e["lei_status"],
                     "licence": "CC0 1.0", "retrieved": today}]
        if wd:
            evidence.append({"source": "Wikidata", "id": qids[0], "match": "P1278 LEI", "licence": "CC0 1.0", "retrieved": today})
        cnpj = re.sub(r"\D", "", e["registry"]["id"] or "") if hq_cc == "BR" else ""
        cv = cvm.get(cnpj) if cnpj else None
        if cv:
            evidence.append({"source": "CVM cadastro de companhias abertas", "id": f"CNPJ {cnpj} / CVM {cv['cvm_code']}", "match": "CNPJ",
                             "licence": "ODbL 1.0", "retrieved": today})
        exl = exch.get((norm_name(e["name"]), hq_cc), [])
        for x in exl:
            evidence.append({"source": x["exchange"] + " issuer directory", "id": x["ticker"], "match": "normalised name + country",
                             "source_url": x["source_url"], "retrieved": x["checked_at"]})
        listings = []
        if wd:
            listings += [{"exchange": a, "ticker": b or None, "source": "Wikidata P414/P249"} for a, b in wd["listings"]]
        listings += [{"exchange": x["exchange"], "ticker": x["ticker"], "source": "exchange directory"} for x in exl]
        if cv and cv["category"] == "Categoria A":
            listings.append({"exchange": "CVM Categoria A (B3-eligible)", "ticker": None, "source": "CVM", "market": cv["market"]})
        # relevance score (deterministic)
        emp = max([float(x) for x in (wd or {}).get("emp", []) if re.match(r"^[\d.]+$", x)] or [0])
        score = 0
        score += 3 if listings else 0
        score += 2 if wd and wd.get("enwiki") else 0
        score += 2 if lei in ISIN else 0
        score += 2 if kids["direct"] + kids["ultimate"] >= 2 else 0
        score += 2 if emp >= 250 else (1 if emp >= 50 else 0)
        score += 1 if wd and wd.get("web") else 0
        score += 1 if wd and wd.get("industry") else 0
        score += 1 if wd else 0
        # locations
        hq_geo = wd_coord(wd) or geo.city(hq_cc, e["headquarters"]["city"]) or next((geo.city(hq_cc, x["city"]) for x in exl if x.get("city")), None)
        if hq_geo and wd_coord(wd) is None:
            hq_geo["from_address"] = "GLEIF headquarters address"
        website = (wd or {}).get("web", [None])[0] if wd and wd.get("web") else None
        name_key = (norm_name(e["name"]), hq_cc)
        dup = None
        if wd and qids[0] in ex_qids:
            dup = "wikidata-id already in Investedia"
        elif DUP.check([e["name"], (wd or {}).get("label")] + (e.get("other_names") or []) + [x["name"] for x in exl] + ([cv["trade_name"], cv["name"]] if cv else []), hq_cc):
            dup = DUP.check([e["name"], (wd or {}).get("label")] + (e.get("other_names") or []) + [x["name"] for x in exl] + ([cv["trade_name"], cv["name"]] if cv else []), hq_cc)
        elif website and norm_domain(website) in ex_domains:
            dup = "same official domain already in Investedia"
        independent = len([x for x in evidence if x["source"] != "GLEIF Golden Copy L1"]) > 0
        country_ok = (e["registered_office"]["country"] == hq_cc) or bool(wd) or bool(cv)
        if cls == "commercial" and any((x.get("industry") or "").startswith("Not Applic") for x in exl):
            cls, why = "investment-company", "ASX industry 'Not Applicable' (listed investment vehicle)"
        offshore_reg = e["jurisdiction"] in OFFSHORE or e["registered_office"]["country"] in OFFSHORE
        status = "discovered"
        if cls == "commercial" and score >= 4:
            status = "candidate"
            if e["validation"] == "FULLY_CORROBORATED" and independent and country_ok:
                status = "verified"
                if hq_geo and not dup and not offshore_reg:
                    status = "publication_ready"
        stats["stage_" + status] += 1
        if dup:
            stats["duplicate_of_existing"] += 1
        if status == "discovered" and cls == "commercial":
            continue  # keep the output small: low-relevance commercial entities stay in the raw snapshot only
        records.append({
            "id": f"lei:{lei}", "name": (wd or {}).get("label") if wd and wd.get("label") and not re.match(r"^Q\d+$", wd["label"]) else display_name(e["name"]),
            "needs": (["review: registered offshore, operating HQ elsewhere"] if offshore_reg else []),
            "legal_name": e["name"], "iso2": hq_cc, "country": C.name(hq_cc), "group": C.group(hq_cc),
            "class": cls, "class_reason": why, "status": status, "relevance": score, "duplicate": dup,
            "ids": {"lei": lei, "wikidata": qids[0] if len(qids) == 1 else None, "wikidata_candidates": qids if len(qids) > 1 else None,
                    "registry": e["registry"], "cnpj": cnpj or None, "cvm": cv["cvm_code"] if cv else None, "isin_count": len(ISIN.get(lei, []))},
            "hq": {"city": e["headquarters"]["city"], "address_country": hq_cc, **(hq_geo or {})},
            "registered_office": {k: e["registered_office"][k] for k in ("city", "region", "country", "postal")},
            "listings": listings, "website": website,
            "industry": ((wd or {}).get("industry") or ([cv["sector"]] if cv and cv["sector"] else []) or [x["industry"] for x in exl if x.get("industry")][:1]) or None,
            "employees": int(emp) or None, "founded": ((wd or {}).get("inception") or [e["created"]])[0] if (wd and wd.get("inception")) or e["created"] else None,
            "relationships": {"gleif_direct_parent": RR["parents"].get(lei, {}).get("direct"), "gleif_ultimate_parent": RR["parents"].get(lei, {}).get("ultimate"),
                              "gleif_children": kids, "wikidata_parent": (wd or {}).get("parent") or None},
            "enwiki": (wd or {}).get("enwiki"),
            "evidence": evidence,
            "rights": {"identity": "CC0 (GLEIF, Wikidata)", "cvm": "ODbL 1.0: attribute CVM; share-alike applies to derived databases" if cv else None,
                       "coordinates": hq_geo["source"] if hq_geo else None, "logo": "not collected (needs per-file licence and trademark review)",
                       "description": "not generated (no AI spend)"},
            "future": {"news_links": [], "events": [], "projects": [], "subsidiaries": []},
        })
    # ---------------- second pass: official regulator / exchange records with no GLEIF match (no LEI)
    used_names = {(norm_name(r["legal_name"]), r["iso2"]) for r in records}
    used_cnpj = {r["ids"]["cnpj"] for r in records if r["ids"].get("cnpj")}
    wd_cnpj = {}
    if (W / "wd-cnpj.tsv").exists():
        for line in (W / "wd-cnpj.tsv").read_text().splitlines()[1:]:
            a, b = line.split("\t")
            wd_cnpj[re.sub(r"\D", "", b)] = a.strip("<>").rsplit("/", 1)[-1]
    official = []
    for cnpj, cv in sorted(cvm.items()):
        if cnpj in used_cnpj or cv["category"] != "Categoria A" or "OPERACIONAL" not in (cv["issuer_status"] or "").upper():
            continue
        official.append(("BR", cv["trade_name"] or cv["name"], cv["name"], cv["city"], [cv["sector"]] if cv["sector"] else None,
                          [{"exchange": "CVM Categoria A (B3-eligible)", "ticker": None, "source": "CVM", "market": cv["market"]}],
                          [{"source": "CVM cadastro de companhias abertas", "id": f"CNPJ {cnpj} / CVM {cv['cvm_code']}", "status": "ATIVO, fase operacional",
                            "licence": "ODbL 1.0", "retrieved": today}], {"cnpj": cnpj, "cvm": cv["cvm_code"], "wikidata": wd_cnpj.get(cnpj)}, None))
    for (nk, cc), xs in sorted(exch.items()):
        if not cc or (nk, cc) in used_names or C.group(cc) not in PRIORITY_ORDER:
            continue
        x = xs[0]
        official.append((cc, x["name"], x["name"], x.get("city"), [x["industry"]] if x.get("industry") else None,
                         [{"exchange": y["exchange"], "ticker": y["ticker"], "source": "exchange directory"} for y in xs],
                         [{"source": y["exchange"] + " issuer directory", "id": y["ticker"], "source_url": y["source_url"], "retrieved": y["checked_at"]} for y in xs],
                         {"cnpj": None, "cvm": None, "wikidata": None}, None))
    for cc, name, legal, city, industry, listings, evidence, ids, _ in official:
        stats["official_only_discovered"] += 1
        e_like = {"category": "GENERAL", "name": legal, "other_names": [name], "jurisdiction": cc, "headquarters": {"country": cc}, "registered_office": {"country": cc}}
        cls, why = classify(e_like, None, TL, False)
        key = (norm_name(legal), cc)
        dup = DUP.check([legal, name], cc)
        if ids.get("wikidata") and ids["wikidata"] in ex_qids:
            dup = "wikidata-id already in Investedia"
        geo_hit = geo.city(cc, city)
        status = "discovered"
        if cls == "commercial":
            status = "verified"
            if geo_hit and not dup:
                status = "publication_ready"
        stats["official_only_" + status] += 1
        stats["stage_" + status] += 1
        if dup:
            stats["duplicate_of_existing"] += 1
        records.append({
            "id": ("cnpj:" + ids["cnpj"]) if ids.get("cnpj") else f"listing:{cc}:{listings[0].get('ticker') or norm_name(name)}",
            "name": display_name(str(name)),
            "legal_name": legal, "iso2": cc, "country": C.name(cc), "group": C.group(cc),
            "class": cls, "class_reason": why, "status": status, "relevance": 3 + (1 if industry else 0), "duplicate": dup,
            "ids": {"lei": None, "wikidata": ids.get("wikidata"), "cnpj": ids.get("cnpj"), "cvm": ids.get("cvm"), "registry": None, "isin_count": 0},
            "hq": {"city": city.title() if city else None, "address_country": cc, **(geo_hit or {}), **({"from_address": "regulator/exchange record"} if geo_hit else {})},
            "registered_office": None, "listings": listings, "website": None, "industry": industry, "employees": None, "founded": None,
            "relationships": {}, "enwiki": None, "evidence": evidence,
            "rights": {"identity": "official regulator/exchange record (facts)", "cvm": "ODbL 1.0: attribute CVM" if ids.get("cnpj") else None,
                       "coordinates": geo_hit["source"] if geo_hit else None, "logo": "not collected", "description": "not generated (no AI spend)"},
            "needs": [] if geo_hit else ["headquarters city"],
            "future": {"news_links": [], "events": [], "projects": [], "subsidiaries": []},
        })
    records.sort(key=lambda r: (PRIORITY_ORDER.index(r["group"]) if r["group"] in PRIORITY_ORDER else 99, r["country"], -r["relevance"], r["name"] or ""))
    # within-run duplicate groups (same normalised name + country across LEIs): keep the highest score as primary
    groups = collections.defaultdict(list)
    for r in records:
        if r["status"] in ("verified", "publication_ready"):
            groups[(norm_name(r["legal_name"]), r["iso2"])].append(r)
    for g in groups.values():
        if len(g) > 1:
            g.sort(key=lambda r: (-r["relevance"], r["ids"]["lei"]))
            for r in g[1:]:
                if r["status"] == "publication_ready":
                    stats["stage_publication_ready"] -= 1
                    stats["stage_verified"] += 1
                r["status"] = "verified"
                r["duplicate"] = f"same name + country as {g[0]['ids']['lei']} (kept as related entity)"
                stats["within_run_name_duplicates"] += 1
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": "investedia.company-intel-run/v1", "built": today, "stats": dict(stats), "classes": dict(classes),
                "sources": json.loads((ci / "dl/SOURCES.json").read_text()) if (ci / "dl/SOURCES.json").exists() else None}
    dump_json(manifest, out / "run-manifest.json")
    dump_json({"schema": "investedia.company-intel/v1", "companies": records}, out / "companies-intel.json", compact=True)
    return manifest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ci", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    m = build(a.ci, a.out)
    print(json.dumps(m["stats"], indent=1))
    print(json.dumps(m["classes"], indent=1))


if __name__ == "__main__":
    main()

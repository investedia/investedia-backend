"""Batch 4: verified owners of GEM power facilities -> release batch in the pipeline record format.

  python3 tools/companies/intel/facility_owner_release.py CI_DIR CANDIDATES_JSON LINKS_JSON REGISTRY_ENTITIES OUT_JSON

Tier F: identity from the GEM Global Energy Ownership Tracker (CC BY 4.0) entity -> LEI or Wikidata ID (exact ID, no name match),
confirmed by the identifier's own registry: GLEIF Level 1 + Level 2 (CC0) for LEIs, Wikidata (CC0, local snapshot) for QIDs.
Lanes: ready (GLEIF ACTIVE + ISSUED/PENDING_TRANSFER/PENDING_ARCHIVAL, HQ geocoded), review (lapsed registration or no HQ point),
historical (GLEIF entity INACTIVE / RETIRED / MERGED), duplicate (already in the registry by LEI or Wikidata ID).
Deterministic; GLEIF API at <= 1 request/second.
"""
import json
import re, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Countries, norm_name  # noqa
from pipeline import Geo, classify  # noqa

BATCH = "release-batch-4-facility-owners"
# Batch 6 (8 Dec 2026) reuses this builder for owners of other GEM-tracked assets: --batch NAME --cache FILE.
# Their links carry gem_assets {type: [GEM asset IDs]} instead of map facilities.
for _i, _a in enumerate(sys.argv):
    if _a == "--batch":  # also --holdings FILE (batch 6)
        BATCH = sys.argv[_i + 1]
CACHE = next((sys.argv[_i + 1] for _i, _a in enumerate(sys.argv) if _a == "--cache"), None)
H = {"Accept": "application/vnd.api+json", "User-Agent": "InvestediaCompanyIntel/1.0"}


def api(url):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(5 * (attempt + 1))
        except Exception:
            time.sleep(5 * (attempt + 1))
        finally:
            time.sleep(1)
    return None


def parent(lei, kind):
    j = api(f"https://api.gleif.org/api/v1/lei-records/{lei}/{kind}")
    if not j or not j.get("data"):
        return None
    a = j["data"]["attributes"]
    return {"lei": a["lei"], "name": a["entity"]["legalName"]["name"], "country": a["entity"]["headquartersAddress"]["country"]}


def guard_overwrite(out, rows, allow_shrink=False):
    """Never shrink an existing batch file silently: a rerun that would drop companies stops unless allow_shrink."""
    if Path(out).exists() and not allow_shrink:
        prev = {c["id"] for c in json.load(open(out))["companies"]}
        lost = prev - {r["id"] for r in rows}
        if lost:
            raise SystemExit(f"refusing to overwrite {out}: {len(lost)} companies would be dropped (e.g. {sorted(lost)[:3]}); "
                             "rerun with --allow-shrink after review")


ASSET_MGR = re.compile(r"asset management|investment management|private equity|capital partners|infrastructure (?:partners|investors)|"
                       r"fund management|\bcarlyle\b|digitalbridge|\baberdeen\b|\bbrookfield\b|\bpartners group\b", re.I)



LEGAL_TOKENS = {"pty", "pte", "proprietary", "limited", "limted", "ltd", "tbk", "pt", "p", "t", "corporation", "corp", "company", "co", "inc",
                "incorporated", "llc", "l", "plc", "sa", "s", "a", "ag", "gmbh", "bv", "b", "v", "nv", "ab", "as", "asa", "oy", "oyj", "spa", "srl",
                "sl", "kk", "jsc", "joint", "stock", "akcionernoe", "obshchestvo", "publichnoe", "s", "ogranichennoy", "otvetstvennostyu", "pjsc", "ojsc", "ooo", "ao", "pao", "the", "private", "public"}

_CYR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                                                    "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


def translit(x):
    return "".join(_CYR.get(ch, ch) for ch in (x or "").lower())


def gem_identity_ok(fac, e, iso2, lei=None):
    """Lapsed-LEI corroboration without Wikidata (owner rule, 8 Dec 2026): GLEIF entity status ACTIVE (checked by the caller's lane order),
    the GEM entity that carries this LEI has the same name (normalised, or 75% of name tokens) and the same headquarters country,
    and GEM's Nov 2026 tracker lists it as a current owner (it has holdings)."""
    if not fac.get("gem_name") or e.get("status") != "ACTIVE" or not fac.get("gem_iso2") \
            or fac["gem_iso2"] not in (iso2, (e.get("legalAddress") or {}).get("country")):  # GEM sometimes gives the registration country
        return False
    names = [e["legalName"]["name"]] + [o["name"] for o in e.get("otherNames") or []]
    # GEM's own full, local-script, other and former names for the entity (sheet All Entities), so a company GEM lists as
    # "China Huadian" matches GLEIF's 中国华电集团有限公司 through GEM's Name Local column; "[former]" marks a renamed company.
    gem_names = [fac["gem_name"]] + [re.sub(r"\s*\[[^\]]*\]\s*$", "", x) for x in GEM_NAMES.get(lei or "", [])]
    return any(_same_entity(norm_name(g), names, g) for g in gem_names if g)


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _same_entity(a, names, raw=None):
    core = lambda x: {t for t in x.split() if t not in LEGAL_TOKENS}
    if raw and _CJK.search(raw):  # Chinese, Japanese, Korean: exact match only (norm_name drops 集团 and 股份, so a group and its
        bare = lambda x: re.sub(r"[\W_]", "", x).replace("（", "").replace("）", "")  # listed subsidiary would otherwise collide)
        return any(bare(raw) == bare(n) for n in names)
    for n in names:
        b = norm_name(n)
        if a and a == b:
            return True
        if core(a) and core(a) == core(b):  # equal once legal-form words are ignored (Pty, Pte, Tbk, Corporation, typo Limted)
            return True
        ca, cb = " ".join(sorted(core(a))), " ".join(sorted(core(norm_name(translit(n)))))
        if ca and cb and __import__("difflib").SequenceMatcher(None, ca, cb).ratio() >= 0.9:  # Cyrillic transliterated; near-identical spelling
            return True
        ta, tb = set(a.split()), set(b.split())
        if ta and tb and len(ta & tb) / len(ta | tb) >= 0.75:
            return True
    return False



REG_IDS = set()
GEM_NAMES = {k: v["names"] for k, v in json.load(open(Path(__file__).resolve().parents[3] / "data/company-intel/release/evidence/gem-entity-names.json"))["by_lei"].items()}
ROLE_TEXT = {"direct_owner": "Direct owner: owner of record of the assets (GEM)",
             "parent_company": "Parent company: controls owning companies (at least 50% through the GEM ownership chain)",
             "indirect_shareholder": "Indirect shareholder: holds shares in the companies that own the assets",
             "asset_manager": "Asset manager or financial shareholder: holds stakes through funds or investments, not owner of record"}


def attach_holdings(r, h, top=25):
    """GEM ownership detail with shares, paths and source dates (owner request 8 Dec 2026). Direct and indirect holdings stay
    separate; links.gem_assets keeps only assets the company owns directly, so indirect holdings never read as direct ownership."""
    d = [a for a in h.get("assets", []) if a["direct"]]
    ind = [a for a in h.get("assets", []) if not a["direct"]]
    key = lambda a: (-(a["share"] or 0), a["type"], a["id"])
    cnt = lambda xs: dict(sorted(__import__("collections").Counter(a["type"] for a in xs).items()))
    r["gem_holdings"] = {"as_of": "GEM Global Energy Ownership Tracker, November 2026 release", "retrieved": "2026-12-03", "licence": "CC BY 4.0",
                         "share_note": "share = effective % of the asset held through the ownership chain, as reported by GEM; null when GEM gives none",
                         "counts": {"direct": cnt(d), "indirect": cnt(ind)},
                         "direct": [{k: a[k] for k in ("type", "id", "name", "share", "status")} for a in sorted(d, key=key)[:top]],
                         "indirect": [{**{k: a[k] for k in ("type", "id", "name", "share", "status", "via", "path")},
                                       # owners of record of the asset that are Investedia companies (see attach_power): counted there, not twice
                                       "via_in_investedia": sorted("lei:" + x for x in a.get("via_leis") or [] if "lei:" + x in REG_IDS)}
                                      for a in sorted(ind, key=key)[:top]],
                         "stakes": [{k: x[k] for k in ("name", "share", "imputed", "source")} for x in
                                    sorted(h.get("stakes", []), key=lambda x: -(x["share"] or 0))[:top]]}
    gl = {}
    for a in d:
        gl.setdefault(a["type"], []).append(a["id"])
    r["links"]["gem_assets"] = {k: sorted(v) for k, v in sorted(gl.items())}
    r["ownership_role"] = "direct_owner" if d else "indirect_shareholder"
    if r.get("ownership_model") == "asset_manager" and d:
        r["ownership_role"] = "asset_manager"


def attach_power(r, fac, gp, paths, top=25):
    """Batch-4 power owners (8 Dec 2026): same distinctions as batch 6. links.facilities keeps only plants the company owns of record;
    plants it holds only as a parent go to links.facilities_indirect. Shares from GEM's power tracker, paths from the GEM ownership sheets
    (coal, gas and bioenergy plants only; GEM publishes no paths for other fuels)."""
    eids = sorted({m for f in fac["facilities"] for m in __import__("re").findall(r"E\d{12}", f.get("evidence") or "")})
    d, ind = [], []
    for f in fac["facilities"]:
        g = gp.get(f["id"]) or {}
        a = {"type": "power_plant", "id": f["id"], "name": g.get("name"), "fuel": g.get("fuel"), "mw": f.get("mw"), "share": f.get("share"),
             "status": f.get("status")}
        if f.get("role") == "parent":
            pth = next((paths.get(f"{e}|{f['id']}") for e in eids if paths.get(f"{e}|{f['id']}")), None)
            a.update({"path": pth and pth[0], "via": pth and pth[2],
                      # owners of record of the same plant that are Investedia companies: the plant is counted there as direct ownership,
                      # here only as an indirect holding, so parent and subsidiary never add up the same plant twice
                      "via_in_investedia": sorted({o["id"] for o in g.get("owners_verified") or [] if o.get("role") == "owner" and o["id"] != r["id"]})})
            if a["share"] is None and pth:
                a["share"] = pth[1]
            ind.append(a)
        else:
            d.append(a)
    key = lambda a: (-(a["share"] or 0), -(a["mw"] or 0), a["id"])
    r["links"]["facilities"] = sorted(a["id"] for a in d)
    r["links"]["facilities_indirect"] = sorted(a["id"] for a in ind)
    r["gem_holdings"] = {"as_of": "GEM Global Integrated Power Tracker, September 2026; Global Energy Ownership Tracker, November 2026", "retrieved": "2026-12-03",
                         "licence": "CC BY 4.0", "share_note": "share = % reported by GEM (owners of record: direct share; parents: effective share); null when GEM gives none",
                         "counts": {"direct": {"power_plant": len(d)} if d else {}, "indirect": {"power_plant": len(ind)} if ind else {}},
                         "mw": {"direct": round(sum(a["mw"] or 0 for a in d)), "indirect": round(sum(a["mw"] or 0 for a in ind))},
                         "direct": sorted(d, key=key)[:top], "indirect": sorted(ind, key=key)[:top], "stakes": []}
    if d:
        r["ownership_role"] = "asset_manager" if r.get("ownership_model") == "asset_manager" else "direct_owner"
    else:
        top_share = max((a["share"] or 0) for a in ind) if ind else 0
        r["ownership_role"] = "asset_manager" if r.get("ownership_model") == "asset_manager" else "parent_company" if top_share >= 50 else "indirect_shareholder"
    r["gem_role"] = "direct" if d else "indirect"
    r["ownership_role_text"] = ROLE_TEXT[r["ownership_role"]]
    r["facility_link_type"] = ("managed_assets: stakes held through funds or investment vehicles, as reported by GEM" if r["ownership_role"] == "asset_manager"
                               else "direct_ownership: owner of record in GEM" if d else "indirect_interest: " + ROLE_TEXT[r["ownership_role"]].split(": ", 1)[1])


def enrich(rows, ci):
    """Sector from verified evidence (Wikidata P452, CC0) and the asset-manager flag (8 Dec 2026).
    Asset managers stay in the registry; their GEM facility links are labelled managed assets, not direct ownership."""
    from enrich import sector_of
    lei_q = json.load(open(ci / "work/wd-lei-match.json"))
    ind = json.load(open(ci / "work/wd-industry-batch4.json"))["industry"]
    for r in rows:
        m = lei_q.get(r["ids"]["lei"] or "") or []
        q = r["ids"]["wikidata"] or (m[0] if len(m) == 1 else None)  # an LEI on two Wikidata items is ambiguous: no link
        labels = ind.get(q, []) if q else []
        if q and not r["ids"]["wikidata"]:
            r["ids"]["wikidata"] = q
        if labels:
            sec, why = sector_of(labels)
            if not sec:  # Wikidata labels the keyword rules do not cover
                extra = {"heavy industry": "Industrials & chemicals", "finance": "Banking & fintech", "sōgō shōsha": "Consumer goods & retail",
                         "trade": "Consumer goods & retail", "waste management": "Renewables & utilities"}
                lab = next((x for x in labels if x in extra), None)
                sec, why = (extra[lab], f"industry: {lab}") if lab else (None, None)
            r["industry"] = labels[0]
            if sec:
                r["sector"], r["sector_source"] = sec, f"Wikidata P452 {why} (CC0, retrieved 2026-12-08)"
        fin = re.compile(r"asset management|investment management|private equity|financial services|investment|finance", re.I)
        # By industry only when every Wikidata industry is financial (En+ lists asset management next to mining and metals).
        am = bool(ASSET_MGR.search(r["name"]) or (labels and any(ASSET_MGR.search(x) for x in labels) and all(fin.search(x) for x in labels)))
        r["ownership_model"] = "asset_manager" if am else "direct_owner"
        r["facility_link_type"] = ("managed_assets: stakes held through funds or investment vehicles, as reported by GEM" if am
                                   else "direct_ownership: owner of record in GEM")
        if am:
            r["sector"], r["sector_source"] = "Banking & fintech", "asset manager (Wikidata P452 or legal name)"
            r["release"]["flags"].append("asset_manager_managed_assets")
    return rows


def main(ci, cand_path, links_path, reg_path, out):
    ci = Path(ci)
    C, G = Countries(ci / "raw/wb-countries.json"), Geo(ci / "dl/cities1000.zip")
    cands = json.load(open(cand_path))["candidates"]
    links = json.load(open(links_path))["links"]
    reg = json.load(open(reg_path))["entities"]
    # Regression guard (8 Dec 2026): companies that came from this batch are not "duplicates" of themselves, so a rerun against
    # a registry that already contains batch 4 gives the same result as the first run.
    reg = [e for e in reg if e.get("batch") != BATCH]
    have_lei = {e["ids"].get("lei") for e in reg if e["ids"].get("lei")}
    have_q = {e["ids"].get("wikidata") for e in reg if e["ids"].get("wikidata")}
    cache_p = Path(CACHE) if CACHE else ci / "work/gleif-batch4.json"
    cache = json.load(open(cache_p)) if cache_p.exists() else {}
    leis = [c["id"][4:] for c in cands if c["id"].startswith("lei:") and c["id"][4:] not in cache]
    for i in range(0, len(leis), 100):
        j = api("https://api.gleif.org/api/v1/lei-records?page[size]=100&filter[lei]=" + ",".join(leis[i:i + 100]))
        for x in (j or {}).get("data", []):
            cache[x["id"]] = {"l1": x["attributes"]}
    for lei, v in cache.items():
        if "dp" not in v:
            v["dp"], v["up"] = parent(lei, "direct-parent"), parent(lei, "ultimate-parent")
            json.dump(cache, open(cache_p, "w"), ensure_ascii=False)
    json.dump(cache, open(cache_p, "w"), ensure_ascii=False)
    wd = {}
    raw = json.load(open(ci / "raw/companies-wd.json"))
    for r in raw["companies"] if isinstance(raw, dict) else raw:
        wd[r["q"]] = r
    for r in json.load(open(Path(__file__).resolve().parents[3] / "data/company-intel/release/evidence/wd-extra-hq.json"))["companies"]:  # SPARQL P159 for owners missing from the snapshot
        wd.setdefault(r["q"], r)
    wd_extra = json.load(open(ci / "work/wikidata-owner-labels.json"))
    # Lapsed LEI = renewal fee unpaid, not a closed company. Accepted only when GLEIF still says ACTIVE and the Wikidata item
    # linked by this LEI (P1278) records no dissolution (P576) and no successor (P1366). Checked 8 Dec 2026.
    lapsed_ok = {k for k, v in json.load(open(Path(__file__).resolve().parents[3] / "data/company-intel/release/evidence/wd-lapsed-check.json"))["by_lei"].items()
                 if not v.get("dissolved") and not v.get("replaced_by")}
    rows, lanes = [], {}
    for c in cands:
        fac = links[c["id"]]
        evid_gem = {"counts": True, "id": c["id"], "policy": "GEM", "source": "GEM Global Energy Ownership Tracker, Nov 2026 (CC BY 4.0): entity -> " +
                    ("LEI" if c["id"].startswith("lei:") else "Wikidata ID"), "retrieved": "2026-12-03",
                    "facilities": len(fac["facilities"]), "total_mw": fac["total_mw"]}
        if fac.get("gem_assets"):
            evid_gem["source"] = "GEM Global Energy Ownership Tracker, Nov 2026 (CC BY 4.0): entity -> LEI; owner of GEM-tracked assets"
            evid_gem["gem_assets"] = {k: len(v) for k, v in fac["gem_assets"].items()}
        base = {"class": "commercial", "description": None, "duplicate": None, "links": {"events": [], "news": [], "projects": [],
                "subsidiaries_in_directory": [], "parent_in_directory": None, "facilities": [f["id"] for f in fac["facilities"]],
                          **({"gem_assets": fac["gem_assets"]} if fac.get("gem_assets") else {})},
                "listings": [], "logo": None, "industry": None, "sector": None, "sector_source": None, "relevance": 7, "private": False,
                "website": None, "sec_status": None, "_batch": BATCH}
        if c["id"].startswith("lei:"):
            lei = c["id"][4:]
            v = cache.get(lei)
            if not v:
                lanes[c["id"]] = "review: no GLEIF record"; continue
            a = v["l1"]; e = a["entity"]; reg_ = a["registration"]
            iso2 = e["headquartersAddress"]["country"]; city = e["headquartersAddress"]["city"]
            geo = G.city(iso2, city)
            geo_from_ro = False
            if not geo and BATCH != "release-batch-4-facility-owners" and e["legalAddress"]["country"] == iso2:
                geo = G.city(iso2, e["legalAddress"]["city"])  # HQ line gives only a region: use the registered office city, same country
                geo_from_ro = bool(geo)
            ent_status, reg_status = e.get("status"), reg_.get("status")
            cls, why = classify({"category": e.get("category") or "GENERAL", "name": e["legalName"]["name"],
                                 "other_names": [o["name"] for o in e.get("otherNames") or []],
                                 "headquarters": {"country": iso2}, "registered_office": {"country": e["legalAddress"]["country"]},
                                 "jurisdiction": (e.get("jurisdiction") or "")[:2]}, None, {}, False)
            if lei in have_lei:
                lane = "duplicate"
            elif cls != "commercial":
                lane = f"excluded: {cls} ({why})"
            elif ent_status != "ACTIVE":
                lane = "historical"
            elif geo and (reg_status in ("ISSUED", "PENDING_TRANSFER", "PENDING_ARCHIVAL") or (reg_status == "LAPSED" and (lei in lapsed_ok or gem_identity_ok(fac, e, iso2, lei)))):
                lane = "ready"
            else:
                lane = "review"
            lanes[c["id"]] = lane
            lapsed_how = None if reg_status != "LAPSED" else ("wikidata" if lei in lapsed_ok else "gem")
            if lane != "ready":
                continue
            name = e["legalName"]["name"]
            dp, up = v.get("dp"), v.get("up")
            hq = {**{k: geo[k] for k in ("lat", "lon", "geonames_id", "matched", "precision", "confidence")}, "city": city, "address_country": iso2,
                  "from_address": "GLEIF legal (registered office) address; headquarters address gives only a region" if geo_from_ro else "GLEIF headquarters address",
                  "source": "GeoNames cities1000 (CC BY 4.0)",
                  "verification": {"state": "two-source", "registered_office_differs": e["legalAddress"]["country"] != iso2 or e["legalAddress"]["city"] != city}}
            rows.append({**base, "id": c["id"], "iso2": iso2, "country": C.name(iso2), "group": C.group(iso2), "legal_name": name,
                         "name": name.title() if name.isupper() and name.isascii() else name, "hq": hq,
                         "ids": {"lei": lei, "cik": None, "wikidata": None, "isin_count": 0, "tickers": []},
                         "evidence": [evid_gem, {"counts": True, "id": lei, "policy": "GLEIF", "source": "GLEIF API Level 1/2 (CC0)", "retrieved": "2026-12-08",
                                                 "entity_status": ent_status, "registration_status": reg_status}],
                         "ownership": "subsidiary" if dp else "independent / parent", "parent": dp and {**dp, "source": "GLEIF Level 2 (CC0)"},
                         "relationships": {"gleif_direct_parent": dp and dp["lei"], "gleif_ultimate_parent": up and up["lei"], "wikidata_parent": None,
                                           "gleif_children": {"direct": 0, "ultimate": 0}},
                         "corporate_group": {"parent_in_investedia": False, "size": 1, "ultimate_parent": up and up["lei"]},
                         "registered_office": {"country": e["legalAddress"]["country"], "city": e["legalAddress"]["city"]},
                         "status": "publication_ready", "tier": "F: GEM ownership ID + GLEIF",
                         "lifecycle": {"code": "active_legal_entity", "text": "Legal entity active (GLEIF)", "gleif_entity_status": ent_status},
                         "rights": {"identity": "CC0 (GLEIF) + CC BY 4.0 (GEM)", "coordinates": "GeoNames cities1000 (CC BY 4.0)"},
                         "release": {"lane": "ready", "gleif_checked": "2026-12-08 API",
                                     "flags": [] if reg_status != "LAPSED" else
                                     ["lei_lapsed: entity active in GLEIF, Wikidata item has no dissolution or successor"] if lapsed_how == "wikidata" else
                                     ["lei_lapsed: LEI renewal lapsed; company active per GLEIF entity status; name and country match the GEM entity; "
                                      "current owner per GEM ownership tracker Nov 2026"]}})
        else:
            q = c["id"][2:]
            w = wd.get(q)
            if q in have_q:
                lanes[c["id"]] = "duplicate"; continue
            cls, why = classify({"category": "GENERAL", "name": (w or {}).get("n") or wd_extra.get(q, ""), "other_names": [],
                                 "headquarters": {"country": None}, "registered_office": {"country": None}, "jurisdiction": ""}, None, {}, False)
            if cls != "commercial":
                lanes[c["id"]] = f"excluded: {cls} ({why})"; continue
            if not w or not w.get("cc"):
                lanes[c["id"]] = "review: no Wikidata HQ"; continue
            iso2 = w["cc"].upper()
            geo = {"lat": w["la"], "lon": w["lo"], "precision": "Wikidata P159/P625", "source": "Wikidata (CC0)"} if w.get("la") is not None else G.city(iso2, w.get("city"))
            if not geo:
                lanes[c["id"]] = "review: no HQ point"; continue
            lanes[c["id"]] = "ready"
            rows.append({**base, "id": c["id"], "iso2": iso2, "country": C.name(iso2), "group": C.group(iso2), "legal_name": w["n"], "name": w["n"],
                         "hq": {**geo, "city": w.get("city"), "address_country": iso2, "from_address": "Wikidata headquarters (P159)",
                                "verification": {"state": "wikidata", "registered_office_differs": None}},
                         "ids": {"lei": None, "cik": None, "wikidata": q, "isin_count": 0, "tickers": []},
                         "website": w.get("w") and {"url": w["w"], "source": "Wikidata P856 (CC0)"},
                         "evidence": [evid_gem, {"counts": True, "id": q, "policy": "Wikidata", "source": "Wikidata (CC0), local snapshot", "retrieved": "2026-11"}],
                         "ownership": "independent / parent", "parent": None,
                         "relationships": {"gleif_direct_parent": None, "gleif_ultimate_parent": None, "wikidata_parent": None,
                                           "gleif_children": {"direct": 0, "ultimate": 0}},
                         "corporate_group": {"parent_in_investedia": False, "size": 1, "ultimate_parent": None},
                         "registered_office": {"country": iso2}, "status": "publication_ready", "tier": "F: GEM ownership ID + Wikidata",
                         "lifecycle": {"code": "active", "text": "Active (Wikidata, GEM Nov 2026 owner)"},
                         "rights": {"identity": "CC0 (Wikidata) + CC BY 4.0 (GEM)", "coordinates": "Wikidata (CC0)"},
                         "release": {"lane": "ready", "flags": [], "wikidata_checked": "snapshot"}})
    enrich(rows, ci)
    if BATCH == "release-batch-4-facility-owners":
        gp = {x["id"]: x for x in json.load(open(Path(__file__).resolve().parents[3] / "data/facilities/gem-power.json"))["facilities"]}
        paths = json.load(open(ci / "work/power-paths.json"))
        mp = Path(__file__).resolve().parents[3] / "data/company-intel/release/evidence/lei-merges.json"
        merges = json.load(open(mp)) if mp.exists() else {}
        for r in rows:
            attach_power(r, links[r["id"]], gp, paths)
            if r["id"] in merges and not r["ids"].get("lei"):  # same company found again with an LEI in batch 6
                r["ids"]["lei"] = merges[r["id"]]["lei"]
                r["evidence"].append({"counts": True, "id": merges[r["id"]]["lei"], "policy": "GLEIF", "source": "GLEIF golden copy 2026-12-02 (CC0)",
                                      "rule": merges[r["id"]]["rule"]})
    REG_IDS.update(e["id"] for e in json.load(open(reg_path))["entities"])
    REG_IDS.update(r["id"] for r in rows)
    hold_p = next((sys.argv[_i + 1] for _i, _a in enumerate(sys.argv) if _a == "--holdings"), None)
    if hold_p:
        H = json.load(open(hold_p))
        for r in rows:
            attach_holdings(r, H.get(r["id"]) or {})
    for r in rows:  # batch 6: GEM ownership role. Indirect = only a parent/shareholder higher in the chain, never owner of record.
        g = links[r["id"]].get("gem_role")
        if g:
            r["gem_role"] = g
        if g == "indirect":
            r["facility_link_type"] = "indirect_interest: holds shares in the companies that own these assets (GEM ownership chain)"
            r["release"]["flags"].append("indirect_owner_only")
    ASSET_SECTOR = {"coal_mine": "Mining & metals", "iron_mine": "Mining & metals", "steel_plant": "Mining & metals",
                    "cement_plant": "Construction & cement", "chemical_plant": "Industrials & chemicals",
                    "gas_pipeline": "Oil & gas", "oil_pipeline": "Oil & gas", "lng_terminal": "Oil & gas"}
    for r in rows:
        d = links[r["id"]].get("gem_assets_direct") or {}
        secs = {ASSET_SECTOR[k] for k in d}
        if not r.get("sector") and len(secs) == 1:  # fallback only when every directly owned asset type points to one sector
            r["sector"], r["sector_source"] = secs.pop(), "GEM-tracked assets owned directly (" + ", ".join(sorted(d)).replace("_", " ") + "; CC BY 4.0)"
    have_name = {}
    ORDER = ["release-batch-1", "release-batch-2", "release-batch-3-sec", "release-batch-4-facility-owners", "release-batch-6-gem-owners"]
    rank = lambda b: ORDER.index(b) if b in ORDER else -1
    for e_ in [e for e in reg if rank(e.get("batch")) < rank(BATCH)]:  # name checks look only at earlier batches (a later batch never displaces an earlier one)
        for x in (e_.get("name"), e_.get("legal_name")):
            if x:
                have_name.setdefault((norm_name(x), e_["iso2"]), e_)
    merges = {}
    PUBLIC_FUND = re.compile(r"social security|seguridad social|^anses$|สำนักงานประกันสังคม", re.I)
    SOV = re.compile(r"^(the )?(kingdom|republic|state|government|commonwealth|emirate|sultanate) of\b|\bministry of\b", re.I)
    FIN = re.compile(r"\b(bank|banco|banque|banca|custod\w*|securities|trust (?:company|bank)|nominees?|vanguard|fmr|blackrock|state street|"
                     r"insurance|assurance|life insurance|pension|capital management|asset management|investment management|advisors?|"
                     r"paribas|agricole|citigroup|ubs|standard chartered|capital group|infrastructure management|finlease|financial holdings|"
                     r"partners management)\b|アセットマネジメント|カストディ|銀行|银行|保险|証券|证券", re.I)
    keep = []
    for r in rows:
        if r["ids"].get("wikidata") in have_q and r["ids"].get("wikidata"):
            lanes[r["id"]] = "duplicate (same Wikidata item already in the registry)"; continue
        m = have_name.get((norm_name(r["name"]), r["iso2"])) or have_name.get((norm_name(r.get("legal_name") or ""), r["iso2"]))
        if m:
            mlei = m["ids"].get("lei")
            par = {(r.get("relationships") or {}).get("gleif_direct_parent"), (r.get("relationships") or {}).get("gleif_ultimate_parent")}
            if not mlei and r["ids"].get("lei"):  # same company listed by Wikidata ID only: give it the LEI instead of a second record
                merges[m["id"]] = {"lei": r["ids"]["lei"], "from": r["id"], "name": r["legal_name"], "rule": "same name and country; existing record has no LEI"}
                lanes[r["id"]] = f"duplicate of {m['id']} (LEI added to the existing record)"; continue
            if not (mlei and mlei in par):  # a different LEI is a separate legal entity only when GLEIF links the two
                lanes[r["id"]] = "review: possible duplicate (same name and country as a registry company)"; continue
        if SOV.search(r["name"]) or SOV.search(r.get("legal_name") or ""):
            lanes[r["id"]] = "excluded: government (sovereign state named as owner)"; continue
        if PUBLIC_FUND.search(r["name"]) or PUBLIC_FUND.search(r.get("legal_name") or "") or PUBLIC_FUND.search(r.get("gem_name") or ""):
            lanes[r["id"]] = "excluded: government (state social security or pension administration)"; continue
        if r.get("gem_role") == "indirect" and not r.get("gem_holdings", {}).get("indirect"):
            lanes[r["id"]] = "review: indirect holder without an ownership path in GEM"; continue
        if r.get("gem_role") == "indirect":
            fin = r["ownership_model"] == "asset_manager" or r.get("sector") in ("Banking & fintech", "Insurance") \
                or bool(FIN.search(r["name"]) or FIN.search(r.get("legal_name") or ""))
            top = max((a["share"] or 0) for a in r["gem_holdings"]["indirect"])
            r["ownership_role"] = "parent_company" if top >= 50 and not fin else "asset_manager" if fin else "indirect_shareholder"
            if fin:
                r["ownership_model"] = "asset_manager"
        keep.append(r)
    rows = keep
    if merges:
        mp = Path(__file__).resolve().parents[3] / "data/company-intel/release/evidence/lei-merges.json"
        prev = json.load(open(mp)) if mp.exists() else {}
        prev.update(merges)
        json.dump(prev, open(mp, "w"), ensure_ascii=False, indent=1)
    for r in rows:
        if r.get("ownership_role"):
            r["ownership_role_text"] = ROLE_TEXT[r["ownership_role"]]
            if r["ownership_role"] == "asset_manager":
                r["facility_link_type"] = "managed_assets: stakes held through funds or investment vehicles, as reported by GEM"
            elif r["ownership_role"] != "direct_owner" and r.get("gem_role") == "indirect":
                r["facility_link_type"] = "indirect_interest: " + ROLE_TEXT[r["ownership_role"]].split(": ", 1)[1]
    guard_overwrite(out, rows, "--allow-shrink" in sys.argv)
    json.dump({"schema": "investedia.release-batch/v1", "name": BATCH, "count": len(rows), "companies": rows},
              open(out, "w"), ensure_ascii=False)
    import collections
    rep = collections.Counter("duplicate" if v.startswith("duplicate") else v.split(":")[0] for v in lanes.values())
    json.dump({"lanes": dict(rep), "by_id": lanes}, open(Path(out).with_name(BATCH.replace("-facility-owners", "").replace("-gem-owners", "") + "-report.json"), "w"), ensure_ascii=False, indent=1)
    print(len(rows), dict(rep))


if __name__ == "__main__":
    main(*[a for i, a in enumerate(sys.argv[1:], 1) if not a.startswith("--") and sys.argv[i - 1] not in ("--batch", "--cache", "--holdings")][:5])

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



def gem_identity_ok(fac, e, iso2):
    """Lapsed-LEI corroboration without Wikidata (owner rule, 8 Dec 2026): GLEIF entity status ACTIVE (checked by the caller's lane order),
    the GEM entity that carries this LEI has the same name (normalised, or 75% of name tokens) and the same headquarters country,
    and GEM's Nov 2026 tracker lists it as a current owner (it has holdings)."""
    if not fac.get("gem_name") or e.get("status") != "ACTIVE" or not fac.get("gem_iso2") or fac["gem_iso2"] != iso2:
        return False
    a = norm_name(fac["gem_name"])
    names = [e["legalName"]["name"]] + [o["name"] for o in e.get("otherNames") or []]
    for n in names:
        b = norm_name(n)
        if a and a == b:
            return True
        ta, tb = set(a.split()), set(b.split())
        if ta and tb and len(ta & tb) / len(ta | tb) >= 0.75:
            return True
    return False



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
                         "indirect": [{k: a[k] for k in ("type", "id", "name", "share", "status", "via", "path")} for a in sorted(ind, key=key)[:top]],
                         "stakes": [{k: x[k] for k in ("name", "share", "imputed", "source")} for x in
                                    sorted(h.get("stakes", []), key=lambda x: -(x["share"] or 0))[:top]]}
    gl = {}
    for a in d:
        gl.setdefault(a["type"], []).append(a["id"])
    r["links"]["gem_assets"] = {k: sorted(v) for k, v in sorted(gl.items())}
    r["ownership_role"] = "direct_owner" if d else "indirect_shareholder"
    if r.get("ownership_model") == "asset_manager" and d:
        r["ownership_role"] = "asset_manager"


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
            elif geo and (reg_status in ("ISSUED", "PENDING_TRANSFER", "PENDING_ARCHIVAL") or (reg_status == "LAPSED" and (lei in lapsed_ok or gem_identity_ok(fac, e, iso2)))):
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
                  "from_address": "GLEIF headquarters address", "source": "GeoNames cities1000 (CC BY 4.0)",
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
    have_name = {(norm_name(x), e["iso2"]) for e in reg for x in (e.get("name"), e.get("legal_name")) if x}
    SOV = re.compile(r"^(the )?(kingdom|republic|state|government|commonwealth|emirate|sultanate) of\b|\bministry of\b", re.I)
    FIN = re.compile(r"\b(bank|banco|banque|banca|custod\w*|securities|trust (?:company|bank)|nominees?|vanguard|fmr|blackrock|state street|"
                     r"insurance|assurance|life insurance|pension|capital management|asset management|investment management|advisors?|"
                     r"paribas|agricole|citigroup|ubs|standard chartered|capital group|infrastructure management|finlease|financial holdings|"
                     r"partners management)\b|アセットマネジメント|カストディ|銀行|银行|保险|証券|证券", re.I)
    keep = []
    for r in rows:
        if r["ids"].get("wikidata") in have_q and r["ids"].get("wikidata"):
            lanes[r["id"]] = "duplicate (same Wikidata item already in the registry)"; continue
        if (norm_name(r["name"]), r["iso2"]) in have_name or (norm_name(r.get("legal_name") or ""), r["iso2"]) in have_name:
            lanes[r["id"]] = "review: possible duplicate (same name and country as a registry company)"; continue
        if SOV.search(r["name"]) or SOV.search(r.get("legal_name") or ""):
            lanes[r["id"]] = "excluded: government (sovereign state named as owner)"; continue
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
    for r in rows:
        if r.get("ownership_role"):
            r["ownership_role_text"] = ROLE_TEXT[r["ownership_role"]]
            if r["ownership_role"] != "direct_owner" and r.get("gem_role") == "indirect":
                r["facility_link_type"] = "indirect_interest: " + ROLE_TEXT[r["ownership_role"]].split(": ", 1)[1]
    guard_overwrite(out, rows, "--allow-shrink" in sys.argv)
    json.dump({"schema": "investedia.release-batch/v1", "name": BATCH, "count": len(rows), "companies": rows},
              open(out, "w"), ensure_ascii=False)
    import collections
    rep = collections.Counter(v.split(":")[0] for v in lanes.values())
    json.dump({"lanes": dict(rep), "by_id": lanes}, open(Path(out).with_name(BATCH.replace("-facility-owners", "").replace("-gem-owners", "") + "-report.json"), "w"), ensure_ascii=False, indent=1)
    print(len(rows), dict(rep))


if __name__ == "__main__":
    main(*[a for i, a in enumerate(sys.argv[1:], 1) if not a.startswith("--") and sys.argv[i - 1] not in ("--batch", "--cache", "--holdings")][:5])

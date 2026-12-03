"""Non-US SEC registrants (from corporate-event CIKs) -> registry candidates with status, dedupe and corroboration.

  python3 tools/companies/intel/sec_registry.py SUBS_DIR CI_DIR CROSSWALK_JSON FRONTEND_DIR OUT_JSON

Sources: SEC EDGAR submissions (US public domain): legal name, business address, SIC, incorporation, filings by form.
Corroboration (required for 'verified'): exactly one GLEIF record (CC0) with the same normalised legal name (or GLEIF other
name) whose legal or headquarters country equals the SEC business-address country or SEC incorporation country (first the
local L1 snapshot with a city check, then api.gleif.org full-text results cached by gleif_lookup.py). Its LEI is attached.
The SEC business address must geocode to a city. Otherwise 'unverified' (kept as a candidate, not counted).
Status (filings only; a delisting never means the company stopped operating):
  sec_reporting      annual report (20-F/40-F/10-K) filed 2025 or later, no later deregistration
  deregistered       Form 15/15F after the last annual report -> "No longer reports to the SEC (date); operating status not verified"
  delisted           Form 25 after the last annual report     -> "Delisted from a US exchange (date); operating status not verified"
  inactive_filer     no annual report since 2024              -> historical record
Dedupe: CIK already aliased; LEI already in the registry or Globe; same normalised name + country as an existing
company -> 'possible_duplicate' (held, never merged automatically).
"""
from __future__ import annotations

import collections
import glob
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Countries, norm_name  # noqa: E402
from pipeline import Geo  # noqa: E402

CA_PROV = ("British Columbia", "Ontario", "Alberta", "Quebec", "Manitoba", "Saskatchewan", "Nova Scotia", "New Brunswick",
           "Newfoundland", "Prince Edward Island", "Yukon")
SIC_SECTOR = [((100, 999), "Agriculture"), ((1000, 1099), "Metals & mining"), ((1220, 1241), "Coal"), ((1311, 1389), "Oil & gas"),
              ((1400, 1499), "Metals & mining"), ((1500, 1799), "Construction"), ((2000, 2199), "Food & beverages"),
              ((2200, 2399), "Textiles & apparel"), ((2800, 2829), "Chemicals"), ((2830, 2836), "Pharmaceuticals"),
              ((2837, 2899), "Chemicals"), ((2900, 2999), "Oil & gas"), ((3300, 3399), "Metals & mining"),
              ((3570, 3579), "Technology hardware"), ((3600, 3669), "Electrical equipment"), ((3670, 3679), "Semiconductors"),
              ((3700, 3799), "Automotive & transport equipment"), ((3800, 3851), "Medical devices"), ((4000, 4799), "Transport & logistics"),
              ((4800, 4899), "Telecommunications"), ((4900, 4999), "Utilities"), ((5000, 5199), "Wholesale"), ((5200, 5999), "Retail"),
              ((6000, 6199), "Banking & finance"), ((6200, 6299), "Financial services"), ((6300, 6411), "Insurance"),
              ((6500, 6599), "Real estate"), ((6770, 6770), "Blank check (SPAC)"), ((7370, 7379), "Software & IT services"),
              ((8000, 8099), "Healthcare"), ((8200, 8299), "Education"), ((2000, 3999), "Manufacturing"), ((7000, 8999), "Services")]


def sic_sector(sic):
    try:
        n = int(sic)
    except (TypeError, ValueError):
        return None
    return next((s for (a, b), s in SIC_SECTOR if a <= n <= b), None)


def iso(C, desc):
    if not desc:
        return None
    if any(desc.startswith(p) for p in CA_PROV) or desc.endswith(", Canada"):
        return "CA"
    if len(desc) == 2 and desc.isupper():
        return "US"
    return C.iso2(desc) or C.iso2(desc.split(",")[-1].strip())


def status(s):
    lf = s["last_by_form"]
    ann = max([lf.get(f) or "" for f in ("20-F", "40-F", "10-K", "20-F/A", "40-F/A", "10-K/A")])
    dereg = max([lf.get(f) or "" for f in ("15-12B", "15-12G", "15F-12B", "15F-12G", "15F-15D", "15-15D")])
    delist = max([lf.get(f) or "" for f in ("25-NSE", "25")])
    if dereg and dereg >= ann:
        return "deregistered", f"No longer reports to the SEC (deregistration filed {dereg}); operating status not verified", dereg
    if delist and delist >= ann:
        return "delisted", f"Delisted from a US exchange ({delist}); operating status not verified", delist
    if ann >= "2025":
        return "sec_reporting", f"Files annual reports with the SEC (latest {ann})", ann
    return "inactive_filer", f"No SEC annual report since {ann or 'unknown'}; historical record", ann


def run(subs, ci, xw_p, fe, out):
    ci = Path(ci)
    C = Countries(ci / "raw/wb-countries.json")
    geo = Geo(ci / "dl/cities1000.zip")
    xw = json.load(open(xw_p))
    have_lei = {e["lei"] for e in xw["entities"].values() if e.get("lei") and not e.get("cik")}  # own SEC batch is not a duplicate of itself
    name_cc = {(norm_name(e.get("name")), e.get("iso2")) for e in xw["entities"].values() if e.get("kind") == "company" and not e.get("cik")}
    L1 = json.load(open(ci / "work/gleif-l1.json"))["entities"]
    fe_cik = {c.get("cik") for c in json.load(open(Path(fe) / "data/registry.json"))["companies"].values() if c.get("cik")}
    by_name = collections.defaultdict(list)
    for lei, e in L1.items():
        by_name[norm_name(e["name"])].append(e)
        for o in e.get("other_names") or []:
            by_name[norm_name(o if isinstance(o, str) else o.get("name"))].append(e)
    cp = Path(subs).parent / "gleif-cache.json"
    cache = json.load(open(cp)) if cp.exists() else {}
    rows, stats = [], collections.Counter()
    seen_name = {}
    for f in sorted(glob.glob(f"{subs}/*.json")):
        s = json.load(open(f))
        if s.get("missing"):
            stats["sec_record_missing"] += 1
            continue
        a = (s.get("addresses") or {}).get("business") or {}
        if not a.get("stateOrCountryDescription"):
            a = (s.get("addresses") or {}).get("mailing") or {}
        cc = iso(C, a.get("stateOrCountryDescription"))
        if not cc:
            stats["unknown_address"] += 1
            continue
        city = (a.get("city") or "").title() or None
        g = geo.city(cc, city)
        st, st_text, st_date = status(s)
        nn = norm_name(s["name"])
        cands = [e for e in {x["lei"]: x for x in by_name.get(nn, [])}.values()]
        match = None
        for e in cands:
            for addr in (e.get("headquarters") or {}, e.get("registered_office") or {}):
                g2 = geo.city(addr.get("country"), addr.get("city"))
                if addr.get("country") == cc and g and g2 and g2["geonames_id"] == g["geonames_id"]:
                    match = e if match in (None, e) else "ambiguous"
        lei = match["lei"] if isinstance(match, dict) else None
        gl_state = None
        if lei:
            h = next((h for h in cache.get(s["name"], []) if h["lei"] == lei), None)
            gl_state = (h["status"], h["reg"]) if h else ((L1.get(lei) or {}).get("entity_status") or "ACTIVE", (L1.get(lei) or {}).get("lei_status"))
        how = "GLEIF same legal name, country and city" if lei else None
        if not lei:
            inc = iso(C, s.get("stateOfIncorporationDescription"))
            api = [h for h in cache.get(s["name"], []) if nn in {norm_name(h["name"])} | {norm_name(o) for o in h["other"]}
                   and {h["legal_cc"], h["hq_cc"]} & {cc, inc}]
            api = list({h["lei"]: h for h in api}.values())
            if len(api) == 1:
                lei, how = api[0]["lei"], "GLEIF same legal name and country (head office or incorporation)"
                gl_state = (api[0]["status"], api[0]["reg"])
        dup = None
        if str(s["cik"]).zfill(10) in fe_cik:
            dup = "already on Investedia (frontend registry, same SEC CIK)"
        elif lei and lei in have_lei:
            dup = f"lei:{lei} already in Investedia"
        elif (nn, cc) in name_cc:
            dup = "possible duplicate: same name and country as an existing company"
        elif (nn, cc) in seen_name:
            dup = f"possible duplicate of cik:{seen_name[(nn, cc)]}"
        seen_name.setdefault((nn, cc), s["cik"])
        verified = bool(lei and g)
        gl_active = bool(gl_state) and gl_state[0] == "ACTIVE" and gl_state[1] not in ("RETIRED", "MERGED", "ANNULLED", "DUPLICATE")
        life = ("active" if st == "sec_reporting" and gl_active else
                "active_legal_entity" if gl_active else
                "merged_or_retired" if gl_state and gl_state[1] in ("MERGED", "RETIRED") else
                "inactive_legal_entity" if gl_state else "unknown")
        lane = ("duplicate" if dup else "ready" if verified and life in ("active", "active_legal_entity") else
                "historical" if verified else "unverified")
        stats[lane] += 1
        rows.append({"id": f"lei:{lei}" if lei else f"cik:{str(s['cik']).zfill(10)}", "name": s["name"], "iso2": cc,
                     "former_names": [x["name"] for x in s.get("formerNames") or []][:5],
                     "hq": {"city": city, "street": a.get("street1"), **(g or {}), "source": "SEC EDGAR business address"},
                     "sector": sic_sector(s.get("sic")), "sic": s.get("sic"), "sic_description": s.get("sicDescription"),
                     "incorporation": s.get("stateOfIncorporationDescription"),
                     "ids": {"cik": str(s["cik"]).zfill(10), "lei": lei, "tickers": s.get("tickers"), "exchanges": s.get("exchanges")},
                     "website": s.get("website") or None,
                     "status": {"code": st, "text": st_text, "date": st_date},
                     "lifecycle": {"code": life, "gleif_entity_status": gl_state[0] if gl_state else None,
                                   "gleif_registration_status": gl_state[1] if gl_state else None,
                                   "text": {"active": "Active: files with the SEC and GLEIF lists the legal entity as active",
                                            "active_legal_entity": "Legal entity active (GLEIF); no longer reporting to the SEC",
                                            "merged_or_retired": "GLEIF registration merged or retired (entity may have been acquired or dissolved)",
                                            "inactive_legal_entity": "Legal entity inactive (GLEIF)", "unknown": "Not verified"}[life]},
                     "verification": (f"verified: SEC registrant + {how}" if verified else
                                      "unverified: " + ("no unique GLEIF record with the same name, country and city" if not lei else "city not geocoded")),
                     "lane": lane, "duplicate": dup,
                     "sources": [f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={s['cik']}"]})
    res = {"schema": "investedia.sec-registrants/v1", "counts": dict(stats),
           "lifecycle": dict(collections.Counter((r["lane"], r["lifecycle"]["code"]) for r in rows).most_common()) and
                        {f"{a}/{b}": n for (a, b), n in collections.Counter((r["lane"], r["lifecycle"]["code"]) for r in rows).items()},
           "by_status": dict(collections.Counter(r["status"]["code"] for r in rows)),
           "ready_by_country": dict(collections.Counter(r["iso2"] for r in rows if r["lane"] == "ready").most_common()),
           "records": rows}
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=0)
    print(json.dumps({k: res[k] for k in ("counts", "by_status", "ready_by_country")}))


if __name__ == "__main__":
    run(*sys.argv[1:6])

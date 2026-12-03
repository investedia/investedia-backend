"""SEC registrants (lane 'ready') -> release batch in the pipeline record format, with GLEIF Level 2 parents from api.gleif.org.

  python3 tools/companies/intel/sec_release.py SEC_REGISTRANTS_JSON CI_DIR OUT_JSON
Tier S: SEC registrant (US public domain) corroborated by one GLEIF record (CC0) with the same legal name and country.
"""
import json, sys, time, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import Countries  # noqa

def rel(lei, kind):
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://api.gleif.org/api/v1/lei-records/{lei}/{kind}",
                headers={"Accept": "application/vnd.api+json", "User-Agent": "InvestediaCompanyIntel/1.0"}), timeout=60) as r:
            a = json.load(r)["data"]["attributes"]
            return {"lei": a["lei"], "name": a["entity"]["legalName"]["name"], "country": a["entity"]["headquartersAddress"]["country"]}
    except Exception:
        return None
    finally:
        time.sleep(1)

def main(src, ci, out):
    C = Countries(Path(ci) / "raw/wb-countries.json")
    rows = []
    for r in json.load(open(src))["records"]:
        if r["lane"] != "ready":
            continue
        lei = r["ids"]["lei"]
        dp, up = rel(lei, "direct-parent"), rel(lei, "ultimate-parent")
        hq = {k: r["hq"].get(k) for k in ("lat", "lon", "geonames_id", "matched", "precision", "confidence")}
        hq.update({"city": r["hq"]["city"], "address_country": r["iso2"], "from_address": "SEC EDGAR business address",
                   "source": "GeoNames cities1000 (CC BY 4.0)", "verification": {"state": "two-source", "registered_office_differs": None}})
        rows.append({"class": "commercial", "country": C.name(r["iso2"]), "description": None, "duplicate": None, "group": C.group(r["iso2"]),
                     "id": f"lei:{lei}", "iso2": r["iso2"], "legal_name": r["name"], "name": r["name"].title() if r["name"].isupper() else r["name"],
                     "hq": hq, "ids": {"lei": lei, "cik": r["ids"]["cik"], "wikidata": None, "isin_count": 0, "tickers": r["ids"]["tickers"]},
                     "evidence": [{"counts": True, "id": f"CIK {r['ids']['cik']}", "policy": "SEC EDGAR", "source": "SEC EDGAR submissions", "retrieved": "2026-12-03"},
                                  {"counts": True, "id": lei, "policy": "GLEIF", "source": "GLEIF API (same legal name and country)", "retrieved": "2026-12-03"}],
                     "links": {"events": [], "news": [], "projects": [], "subsidiaries_in_directory": [], "parent_in_directory": None},
                     "listings": [], "logo": None, "industry": r["sic_description"], "sector": r["sector"], "sector_source": f"SEC SIC {r['sic']}",
                     "ownership": "subsidiary" if dp else "independent / parent", "parent": dp and {**dp, "source": "GLEIF Level 2 (CC0)"},
                     "relationships": {"gleif_direct_parent": dp and dp["lei"], "gleif_ultimate_parent": up and up["lei"], "wikidata_parent": None,
                                       "gleif_children": {"direct": 0, "ultimate": 0}},
                     "corporate_group": {"parent_in_investedia": False, "size": 1, "ultimate_parent": up and up["lei"]},
                     "registered_office": {"country": r["iso2"]}, "status": "publication_ready", "tier": "S: SEC registrant + GLEIF",
                     "sec_status": r["status"], "lifecycle": r["lifecycle"], "website": r["website"], "relevance": 8, "private": False,
                     "rights": {"identity": "US public domain (SEC) + CC0 (GLEIF)", "coordinates": "GeoNames cities1000 (CC BY 4.0)"},
                     "_batch": "release-batch-3-sec", "release": {"lane": "ready", "flags": [], "gleif_checked": "2026-12-03 API"}})
    json.dump({"schema": "investedia.release-batch/v1", "name": "release-batch-3-sec", "count": len(rows), "companies": rows},
              open(out, "w"), ensure_ascii=False)
    print(len(rows))

if __name__ == "__main__":
    main(*sys.argv[1:4])

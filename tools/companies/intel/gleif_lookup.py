"""Look up GLEIF records (CC0, api.gleif.org) by exact legal name for SEC registrants. Resumable cache, 1 request/s.

  python3 tools/companies/intel/gleif_lookup.py SEC_REGISTRANTS_JSON CACHE_JSON
"""
import json, sys, time, urllib.parse, urllib.request
from pathlib import Path

def main(src, cache_p):
    cache = json.load(open(cache_p)) if Path(cache_p).exists() else {}
    for r in json.load(open(src))["records"]:
        if r["ids"].get("lei") or r["name"] in cache:
            continue
        names = [r["name"]] + r.get("former_names", [])[:1]
        hits = []
        for n in names:
            q = urllib.parse.urlencode({"filter[fulltext]": n, "page[size]": 10})
            for a in range(4):
                try:
                    with urllib.request.urlopen(urllib.request.Request(f"https://api.gleif.org/api/v1/lei-records?{q}",
                            headers={"Accept": "application/vnd.api+json", "User-Agent": "InvestediaCompanyIntel/1.0"}), timeout=60) as x:
                        d = json.load(x); break
                except Exception:
                    time.sleep(5 * (a + 1)); d = {"data": []}
            for e in d.get("data", []):
                at = e["attributes"]; en = at["entity"]
                hits.append({"lei": at["lei"], "name": en["legalName"]["name"], "other": [o["name"] for o in en.get("otherNames") or []],
                             "legal_cc": en["legalAddress"]["country"], "hq_cc": en["headquartersAddress"]["country"],
                             "hq_city": en["headquartersAddress"]["city"], "status": en["status"], "reg": at["registration"]["status"],
                             "corroboration": at["registration"].get("corroborationLevel")})
            time.sleep(1)
        cache[r["name"]] = hits
        if len(cache) % 25 == 0:
            json.dump(cache, open(cache_p, "w"))
    json.dump(cache, open(cache_p, "w"))
    print(len(cache))

if __name__ == "__main__":
    main(*sys.argv[1:3])

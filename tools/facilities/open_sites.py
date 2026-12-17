"""Public-domain facility sources -> Facilities layer site files (same shape as denue-mx.json).

  python3 tools/facilities/open_sites.py airports OURAIRPORTS_CSV OUT_JSON
  python3 tools/facilities/open_sites.py mines MRDS_CSV OUT_JSON [WB_COUNTRIES_JSON]

OurAirports (airports.csv, "All data is released to the Public Domain", ourairports.com/data, read 3 Dec 2026):
  large and medium airports flagged with scheduled service. Status = "Listed with scheduled service (OurAirports, <date>)":
  a community-maintained listing, not an operator confirmation. Closed airports are not included.
USGS Mineral Resources Data System (mrds.csv, US Government public domain; USGS states MRDS is current only as of its source
  reports and is no longer updated, publication 2005): sites recorded as Producer with large or medium production size,
  and Past Producer with large size. All are shown as dated historical records, never as current operations:
  "Recorded producer (USGS MRDS, to about 2005); current status not verified" / "Past producer (USGS MRDS)".
No owner or operator links are made (MRDS operator names are kept as text only).
"""
from __future__ import annotations

import collections
import csv
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "companies/intel"))


def cc_map():
    from common import Countries  # noqa
    return Countries(Path("/home/user/ci/raw/wb-countries.json") if len(sys.argv) < 5 else Path(sys.argv[4]))


def airports(src, out):
    today = dt.date.today().isoformat()
    rows = []
    for r in csv.DictReader(open(src, encoding="utf-8")):
        if r["type"] not in ("large_airport", "medium_airport") or r["scheduled_service"] != "yes":
            continue
        rows.append({"id": f"oa:{r['ident']}", "name": r["name"], "kind": "airport", "employees_band": None,
                     "size": r["type"].split("_")[0], "iata": r["iata_code"] or None, "icao": r["icao_code"] or None,
                     "city": r["municipality"] or None, "la": round(float(r["latitude_deg"]), 5), "lo": round(float(r["longitude_deg"]), 5),
                     "iso2": r["iso_country"], "status": f"Listed with scheduled service (OurAirports, {today})",
                     "status_code": "listed", "last_verified": today, "operator_name": None})
    return rows, {"source": "OurAirports open data", "licence": "Public Domain", "attribution": "OurAirports (ourairports.com), public domain"}


def mines(src, out):
    name2cc = {}
    try:
        C = cc_map()
        name2cc = dict(C.by_name)
    except Exception:
        pass
    extra = {"united states": "US", "russia": "RU", "bolivia": "BO", "venezuela": "VE", "iran": "IR", "south korea": "KR", "north korea": "KP",
             "tanzania": "TZ", "congo (kinshasa)": "CD", "democratic republic of the congo": "CD", "laos": "LA", "vietnam": "VN", "syria": "SY",
             "united kingdom": "GB", "czech republic": "CZ", "taiwan": "TW", "macedonia": "MK", "ivory coast": "CI", "cote d'ivoire": "CI"}
    rows, miss = [], collections.Counter()
    for r in csv.DictReader(open(src, encoding="latin-1")):
        prod = r["dev_stat"] == "Producer" and r["prod_size"] in ("L", "M")
        past = r["dev_stat"] == "Past Producer" and r["prod_size"] == "L"
        if not (prod or past) or not r["latitude"] or not r["longitude"]:
            continue
        cn = r["country"].strip().lower()
        cc = extra.get(cn) or name2cc.get(cn)
        if not cc:
            miss[r["country"]] += 1
            continue
        commods = [c.strip() for c in (r["commod1"] or "").split(",") if c.strip()][:3]
        rows.append({"id": f"mrds:{r['dep_id']}", "name": r["site_name"], "kind": "mine", "employees_band": None,
                     "commodities": commods, "size": {"L": "large", "M": "medium"}[r["prod_size"]],
                     "la": round(float(r["latitude"]), 5), "lo": round(float(r["longitude"]), 5), "iso2": cc,
                     "status": ("Recorded producer (USGS MRDS, to about 2005); current status not verified" if prod else "Past producer (USGS MRDS)"),
                     "status_code": "historical_record" if prod else "historical", "last_verified": "2005",
                     "operator_name": None, "source_url": r["url"] or None})
    if miss:
        print("unmapped countries:", miss.most_common(10))
    return rows, {"source": "USGS Mineral Resources Data System (MRDS)", "licence": "US Government work, public domain",
                  "attribution": "U.S. Geological Survey, Mineral Resources Data System (MRDS)"}


def main():
    kind, src, out = sys.argv[1:4]
    rows, meta = {"airports": airports, "mines": mines}[kind](src, out)
    res = {"schema": "investedia.facility-sites/v1", **meta, "count": len(rows),
           "by_kind_country": dict(collections.Counter(r["iso2"] for r in rows).most_common(15)), "facilities": rows}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(kind, len(rows), list(res["by_kind_country"].items())[:8])


if __name__ == "__main__":
    main()

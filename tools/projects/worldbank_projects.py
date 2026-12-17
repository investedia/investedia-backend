"""World Bank Projects & Operations (CC BY 4.0) -> country-level investment programmes for the projects layer.

  python3 tools/projects/worldbank_projects.py OUT_JSON [--since 2018]

Licence (read 3 Dec 2026): datacatalog.worldbank.org dataset 0037800 "License: Creative Commons Attribution 4.0";
World Bank dataset terms: CC BY 4.0 plus a mediation clause for disputes. Attribution: "World Bank Projects & Operations (CC BY 4.0)".
Scope: infrastructure and productive sectors only (energy, extractives, transport, water, digital, industry/trade), status Active
or Pipeline, or approved since --since. The API gives no site coordinates, so records carry country only: never placed as a
map point at a country centroid. Implementing agency / borrower names are kept as company-link candidates (not matched here).
Polite: 500 rows per request, 3 s pause, retries with backoff.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://search.worldbank.org/api/v2/projects"
UA = "InvestediaProjects/1.0 (research; contact via investedia.com)"
FIELDS = ("id,project_name,countryshortname,countrycode,regionname,status,boardapprovaldate,closingdate,totalamt,totalcommamt,"
          "lendprojectcost,sector1,sector,mjsector_namecode,borrower,impagency,lendinginstr,url")
SECTOR_MAP = [  # World Bank sector name prefix -> Investedia project type
    ("Renewable Energy", "Renewable energy"), ("Energy Transmission", "Power grids"), ("Non-Renewable Energy", "Thermal power"),
    ("Other Energy and Extractives", "Energy & extractives"), ("Mining", "Mining"), ("Oil and Gas", "Oil & gas"),
    ("Rural and Inter-Urban Roads", "Roads"), ("Urban Transport", "Urban transport"), ("Railways", "Railways"), ("Ports", "Ports & logistics"), ("Other Water Supply", "Water"),
    ("Aviation", "Airports"), ("Other Transportation", "Transport"), ("Water Supply", "Water"), ("Sanitation", "Water"),
    ("Irrigation", "Water"), ("Flood Protection", "Water"), ("ICT Infrastructure", "Digital infrastructure"), ("ICT Services", "Digital infrastructure"),
    ("Manufacturing", "Manufacturing"), ("Agricultural Extension", None), ("Trade", "Trade & industry"), ("Other Industry", "Trade & industry"),
]


def kind(sector_name: str) -> str | None:
    for pre, t in SECTOR_MAP:
        if sector_name.startswith(pre):
            return t
    return None


def amount(s) -> float | None:
    try:
        v = float(str(s).replace(",", ""))
        return v if v > 0 else None
    except ValueError:
        return None


def get(params: dict) -> dict:
    url = API + "?" + urllib.parse.urlencode(params)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=90) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            time.sleep(10 * (attempt + 1))
    raise RuntimeError("World Bank API failed")


def run(out: Path, since: int = 2018):
    rows, os_ = {}, 0
    while True:
        d = get({"format": "json", "rows": 500, "os": os_, "fl": FIELDS, "frmYear": since, "srt": "id", "order": "asc"})
        page = list((d.get("projects") or {}).values())
        if not page:
            break
        for p in page:
            rows[p["id"]] = p
        os_ += 500
        print(f"  fetched {len(rows)}/{d.get('total')}", flush=True)
        if os_ >= int(d.get("total") or 0):
            break
        time.sleep(3)
    keep = []
    for p in rows.values():
        s1 = (p.get("sector1") or {}).get("Name") or ""
        t = kind(s1)
        if not t:  # primary sector blank (common for pipeline projects): first infrastructure/productive sector in the list
            for sec in p.get("sector") or []:
                if kind(sec.get("Name") or ""):
                    s1, t = sec["Name"], kind(sec["Name"])
                    break
        if not t:
            continue
        status = p.get("status")
        approved = (p.get("boardapprovaldate") or "")[:10] or None
        if status not in ("Active", "Pipeline") and not (approved and approved[:4] >= str(since)):
            continue
        cc = p.get("countrycode")
        keep.append({
            "id": f"wb:{p['id']}", "name": p.get("project_name"), "type": t, "wb_sector": s1, "sector_share": (p.get("sector1") or {}).get("Percent"),
            "country": p.get("countryshortname"), "iso2": cc[0] if isinstance(cc, list) and len(cc) == 1 else None,
            "multi_country": isinstance(cc, list) and len(cc) > 1, "region": p.get("regionname"), "status": status,
            "approved": approved, "closing": p.get("closingdate"), "commitment_usd": amount(p.get("totalcommamt")) or amount(p.get("totalamt")),
            "project_cost_usd": amount(p.get("lendprojectcost")), "instrument": p.get("lendinginstr"),
            "borrower": p.get("borrower"), "implementing_agency": p.get("impagency"),
            "location": {"precision": "country", "point": None, "note": "no site coordinates in the source; not placed at a centroid"},
            "source": {"name": "World Bank Projects & Operations", "url": p.get("url"), "licence": "CC BY 4.0",
                       "retrieved": time.strftime("%Y-%m-%d")}})
    keep.sort(key=lambda x: x["id"])
    res = {"schema": "investedia.wb-investment-programmes/v1", "count": len(keep), "fetched": len(rows), "since": since,
           "attribution": "World Bank Projects & Operations (CC BY 4.0)", "programmes": keep}
    json.dump(res, open(out, "w"), ensure_ascii=False)
    print(json.dumps({"fetched": len(rows), "kept": len(keep)}))


if __name__ == "__main__":
    a = sys.argv[1:]
    since = 2018
    if "--since" in a:
        i = a.index("--since"); since = int(a[i + 1]); del a[i:i + 2]
    run(Path(a[0]), since)

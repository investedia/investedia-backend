"""Further country-year energy shifts from US EIA International Energy Statistics (2000-2025), 8 Dec 2026.

Built for wider country coverage (owner, 8 Dec: "less US, more underserved areas"). Same key-free, public-domain
EIA bulk file and the same event rules as ``historical_v3_energy2.py`` (25%+ change that is unusual for the
country, global top-10 entry or exit, first-ever round milestone; per-country caps; zeros treated as gaps).
Only families that neither ``historical_v3_energy.py`` nor ``historical_v3_energy2.py`` covers:

  electricity-imports / -exports   electricity imports / exports, billion kilowatthours (2-3 / 2-4)
  solar-capacity / wind-capacity   installed capacity, million kilowatts (116-7 / 37-7)
  hydro-capacity                   hydroelectric installed capacity, million kilowatts (33-7)
  biofuels-production              biofuels production, thousand barrels per day (79-1)

Event ids ``eia-<family>-<ISO2>-YYYY``; dedup keys ``energy3|<family>|<ISO2>|<year>``. Records already present
in any other candidates file or the pool (by id or dedup key) are skipped.

    python tools/historical_v3_energy3.py --from 2000 --to 2025
"""
from __future__ import annotations

import argparse
from collections import Counter

import historical_v3_energy2 as e2
from historical_v3_common import countries, fetch, write_jsonl
from historical_v3_economy import income_levels

e2.FAMILIES = {
    "electricity-imports": ("2-3", "BKWH", "infrastructure", 1, "billion kilowatthours", 1,
                            "electricity imports", "power imports", True),
    "electricity-exports": ("2-4", "BKWH", "infrastructure", 1, "billion kilowatthours", 1,
                            "electricity exports", "power exports", True),
    "solar-capacity": ("116-7", "MK", "infrastructure", 1, "million kilowatts", 2,
                       "solar electricity installed capacity", "solar capacity", False),
    "wind-capacity": ("37-7", "MK", "infrastructure", 1, "million kilowatts", 2,
                      "wind electricity installed capacity", "wind capacity", False),
    "hydro-capacity": ("33-7", "MK", "infrastructure", 1, "million kilowatts", 2,
                       "hydroelectricity installed capacity", "hydropower capacity", False),
    "biofuels-production": ("79-1", "TBPD", "commodities", 1, "thousand barrels per day", 1,
                            "biofuels production", "biofuel output", False),
}
e2.SIZE = {"electricity-imports": 2, "electricity-exports": 2, "solar-capacity": 0.5, "wind-capacity": 0.5,
           "hydro-capacity": 1, "biofuels-production": 5}
e2.MILESTONES = {"electricity-imports": (5, 10, 20, 50), "electricity-exports": (5, 10, 20, 50),
                 "solar-capacity": (1, 5, 10, 50, 100), "wind-capacity": (1, 5, 10, 50, 100),
                 "hydro-capacity": (5, 10, 20, 50, 100), "biofuels-production": (10, 50, 100, 500)}
e2.COVERED = {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", type=int, default=2000)
    parser.add_argument("--to", dest="end", type=int, default=2025)
    parser.add_argument("--out", default="data/historical/v3/candidates/energy3-2000-2025.jsonl.gz")
    args = parser.parse_args()
    from historical_v3_wdi import WDI
    blob, sha, retrieved = fetch(e2.URL, binary=True)
    table = countries()
    data = e2.load(blob, {i["iso3"] for i in table.values()})
    try:
        wdi = WDI()
    except Exception as error:  # macro context is optional
        print(f"WDI context unavailable: {error}")
        wdi = None
    rows = e2.build(data, table, args.start, args.end, (sha, retrieved), e2.existing_keys(skip=("energy3-",)),
                    income_levels(), wdi)
    for r in rows:
        r["dedup_keys"] = [k.replace("energy2|", "energy3|", 1) for k in r["dedup_keys"]]
    ids = [r["event_id"] for r in rows]
    assert len(ids) == len(set(ids))
    write_jsonl(args.out, rows)
    print(f"{len(rows)} records -> {args.out}")
    print("by family:", dict(Counter(r["event_id"][4:].rsplit("-", 2)[0] for r in rows).most_common()))
    print("by region:", dict(Counter(r["location"]["region"] for r in rows).most_common()))
    print("countries:", len({c for r in rows for c in r["countries"]}))
    print("flagged:", sum("review_flags" in r for r in rows))


if __name__ == "__main__":
    main()

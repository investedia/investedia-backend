"""Country review batches, milestone selection, lightweight globe index and lazy-load profile shards.

Deterministic. Reads OUT_DIR/companies-intel.json (from pipeline.py) and writes:
  batches/<ISO2>.json          per-country review batch (publication_ready first, then verified needing data)
  milestone-1.json             first 1,000 additional companies, balanced across countries (round-robin by
                               priority group order, highest relevance first, per-country cap)
  globe-index.json             tiny array for the globe: [id, name, lat, lon, iso2, sector, listed] (milestone only)
  profiles/<ISO2>.json         full profiles for lazy loading, one file per country (milestone only)

Usage:
  python3 tools/companies/intel/batches.py OUT_DIR [--target 1000] [--cap 120]
"""
from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import PRIORITY_ORDER, dump_json, load_json  # noqa: E402


def sector_of(r: dict) -> str | None:
    return (r.get("industry") or [None])[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--target", type=int, default=1000)
    ap.add_argument("--cap", type=int, default=120)
    a = ap.parse_args()
    R = load_json(a.out / "companies-intel.json")["companies"]
    by_cc = collections.defaultdict(list)
    for r in R:
        if r["status"] in ("publication_ready", "verified") and not r.get("duplicate") and r["class"] == "commercial":
            by_cc[r["iso2"]].append(r)
    for cc, rows in by_cc.items():
        rows.sort(key=lambda r: (r["status"] != "publication_ready", -r["relevance"], r["name"] or "", r["id"]))
        dump_json({"schema": "investedia.company-batch/v1", "iso2": cc, "country": rows[0]["country"], "group": rows[0]["group"],
                   "counts": dict(collections.Counter(r["status"] for r in rows)), "companies": rows}, a.out / "batches" / f"{cc}.json")
    # balanced milestone: round-robin across countries, groups in owner priority order
    ready = {cc: [r for r in rows if r["status"] == "publication_ready"] for cc, rows in by_cc.items()}
    order = sorted(ready, key=lambda cc: (PRIORITY_ORDER.index(ready[cc][0]["group"]) if ready[cc] and ready[cc][0]["group"] in PRIORITY_ORDER else 99, -len(ready[cc]), cc))
    picked, taken = [], collections.Counter()
    while len(picked) < a.target:
        progress = False
        for cc in order:
            if taken[cc] < min(a.cap, len(ready[cc])) and len(picked) < a.target:
                picked.append(ready[cc][taken[cc]])
                taken[cc] += 1
                progress = True
        if not progress:
            break
    picked.sort(key=lambda r: (r["iso2"], -r["relevance"], r["id"]))
    dump_json({"schema": "investedia.company-milestone/v1", "target": a.target, "per_country_cap": a.cap, "count": len(picked),
               "by_country": dict(sorted(taken.items())), "by_group": dict(collections.Counter(r["group"] for r in picked)),
               "companies": picked}, a.out / "milestone-1.json")
    index = [[r["id"], r["name"], r["hq"]["lat"], r["hq"]["lon"], r["iso2"], sector_of(r), 1 if r["listings"] else 0] for r in picked]
    dump_json({"schema": "investedia.company-globe-index/v1",
               "fields": ["id", "name", "lat", "lon", "iso2", "sector", "listed"], "rows": index}, a.out / "globe-index.json", compact=True)
    shard = collections.defaultdict(list)
    for r in picked:
        shard[r["iso2"]].append(r)
    for cc, rows in shard.items():
        dump_json({"schema": "investedia.company-profiles/v1", "iso2": cc, "companies": rows}, a.out / "profiles" / f"{cc}.json", compact=True)
    print("milestone", len(picked), "from", len(taken), "countries;", dict(collections.Counter(r["group"] for r in picked)))
    print("index bytes", (a.out / "globe-index.json").stat().st_size)


if __name__ == "__main__":
    main()

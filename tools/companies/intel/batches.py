"""Country review batches, balanced milestone selection, light globe index and lazy profile shards (deterministic).

Diversity first: countries are visited round-robin in the owner's priority order and each country has a cap that
depends on its region (well-covered regions get small caps), so the total never comes from a handful of countries.

Usage:
  python3 tools/companies/intel/batches.py OUT_DIR --name milestone-1 --target 1000 [--exclude PREV_MILESTONE.json ...]
"""
from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import dump_json, load_json  # noqa: E402

# Owner priorities (3 Dec 2026): Africa, SE Asia, Middle East, Latin America; then Japan/Korea/India/other Asia;
# then Oceania and the Caribbean. Eastern Europe is already strongly covered after milestone 1.
GROUP_ORDER = ["Africa", "Southeast Asia", "Middle East", "Latin America", "East Asia", "South Asia", "Oceania", "Caribbean", "Eastern Europe"]
GROUP_CAP = {"Africa": 250, "Southeast Asia": 250, "Middle East": 200, "Latin America": 200, "East Asia": 200, "South Asia": 200,
             "Oceania": 150, "Caribbean": 150, "Eastern Europe": 46}


def default_cap(cc: str, group: str) -> int:
    return GROUP_CAP.get(group, 40)


def select(rows: list[dict], target: int, cap=default_cap) -> list[dict]:
    """Round-robin across countries (group order, then larger pools first), best relevance first. Deterministic."""
    by_cc = collections.defaultdict(list)
    per_group = collections.Counter()
    for r in sorted(rows, key=lambda r: (str(r.get("tier") or "A")[:1], -r["relevance"], r["id"])):
        g = (r.get("corporate_group") or {}).get("ultimate_parent")
        if g and str(r.get("tier") or "").startswith("D"):
            per_group[(g, r["iso2"])] += 1
            if per_group[(g, r["iso2"])] > 3:
                continue  # at most 3 subsidiaries of one group per country
        by_cc[r["iso2"]].append(r)
    for v in by_cc.values():
        v.sort(key=lambda r: ("ACBD".find(str(r.get("tier") or "A")[:1]), -r["relevance"], r.get("name") or "", r["id"]))  # Tier A, C, B, D
    def gidx(cc):
        g = by_cc[cc][0]["group"]
        return GROUP_ORDER.index(g) if g in GROUP_ORDER else 99
    order = sorted(by_cc, key=lambda cc: (gidx(cc), -len(by_cc[cc]), cc))
    picked, taken = [], collections.Counter()
    while len(picked) < target:
        moved = False
        for cc in order:
            lim = min(cap(cc, by_cc[cc][0]["group"]), len(by_cc[cc]))
            if taken[cc] < lim and len(picked) < target:
                picked.append(by_cc[cc][taken[cc]]); taken[cc] += 1; moved = True
        if not moved:
            break
    return sorted(picked, key=lambda r: (r["iso2"], -r["relevance"], r["id"]))


def write_outputs(out: Path, name: str, picked: list[dict]):
    dump_json({"schema": "investedia.company-milestone/v2", "name": name, "count": len(picked),
               "by_country": dict(sorted(collections.Counter(r["iso2"] for r in picked).items())),
               "by_group": dict(collections.Counter(r["group"] for r in picked)), "companies": picked}, out / f"{name}.json")
    index = [[r["id"], r["name"], r["hq"]["lat"], r["hq"]["lon"], r["iso2"], r.get("sector"), 1 if r["listings"] else 0] for r in picked]
    dump_json({"schema": "investedia.company-globe-index/v1", "fields": ["id", "name", "lat", "lon", "iso2", "sector", "listed"], "rows": index},
              out / f"{name}-globe-index.json", compact=True)
    shard = collections.defaultdict(list)
    for r in picked:
        shard[r["iso2"]].append({k: v for k, v in r.items() if k not in ("internal_evidence",)})
    for cc, rows in shard.items():
        dump_json({"schema": "investedia.company-profiles/v1", "iso2": cc, "companies": rows}, out / f"{name}-profiles" / f"{cc}.json", compact=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--name", default="milestone-1")
    ap.add_argument("--target", type=int, default=1000)
    ap.add_argument("--exclude", type=Path, nargs="*", default=[])
    a = ap.parse_args()
    R = load_json(a.out / "companies-intel.json")["companies"]
    skip = {r["id"] for p in a.exclude for r in load_json(p)["companies"]}
    ready = [r for r in R if r["status"] == "publication_ready" and r["id"] not in skip]
    by_cc = collections.defaultdict(list)
    for r in R:
        if r["status"] in ("publication_ready", "verified") and not r.get("duplicate") and r["class"] == "commercial":
            by_cc[r["iso2"]].append(r)
    for cc, rows in by_cc.items():
        rows.sort(key=lambda r: (r["status"] != "publication_ready", -r["relevance"], r["name"] or "", r["id"]))
        dump_json({"schema": "investedia.company-batch/v2", "iso2": cc, "country": rows[0]["country"], "group": rows[0]["group"],
                   "counts": dict(collections.Counter(r["status"] for r in rows)), "companies": rows}, a.out / "batches" / f"{cc}.json", compact=True)
    picked = select(ready, a.target)
    write_outputs(a.out, a.name, picked)
    print(a.name, len(picked), "from", len({r["iso2"] for r in picked}), "countries;", dict(collections.Counter(r["group"] for r in picked)))


if __name__ == "__main__":
    main()

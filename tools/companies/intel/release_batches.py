"""Write release batches from the lanes file and a fresh pipeline run.

  python3 tools/companies/intel/release_batches.py GLEIF_L1_JSON FRESH_companies-intel.json OUT_DIR --cap 150 MILESTONE_JSON...

batch 1 = existing validated companies in lane "ready"
batch 2 = new publication-ready companies from the fresh run in lane "ready", highest relevance first, keeping each country's
          total (batch 1 + batch 2) at or below --cap so one country cannot dominate. The rest are listed as "over-cap".
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import release as R  # noqa: E402


def main(l1: Path, fresh: Path, out: Path, cap: int, milestones: list[Path]):
    L1 = json.load(open(l1))["entities"]
    lanes = {r["id"]: r for r in json.load(open(out / "release-lanes.json"))}
    b1, old = [], set()
    for m in milestones:
        for r in json.load(open(m))["companies"]:
            old.add(r["id"])
            ln = lanes[r["id"]]
            if ln["lane"] == "ready":
                b1.append({**r, "release": {"lane": "ready", "flags": ln["flags"], "latin_name": ln["latin_name"],
                                            "gleif_checked": "2026-12-02 Golden Copy"}})
    per = collections.Counter(r["iso2"] for r in b1)
    cand = [r for r in json.load(open(fresh))["companies"] if r["status"] == "publication_ready" and r["id"] not in old]
    cand.sort(key=lambda r: (-r["relevance"], r["iso2"], r["name"]))
    b2, over, lane_count = [], collections.Counter(), collections.Counter()
    for r in cand:
        ln, why = R.lane(r, L1.get(r["ids"]["lei"]))
        lane_count[ln] += 1
        if ln != "ready":
            continue
        if per[r["iso2"]] >= cap:
            over[r["iso2"]] += 1
            continue
        per[r["iso2"]] += 1
        b2.append({**r, "release": {"lane": "ready", "flags": R.flags(r, L1.get(r["ids"]["lei"])), "gleif_checked": "2026-12-02 Golden Copy"}})
    for name, rows in (("release-batch-1", b1), ("release-batch-2", b2)):
        json.dump({"schema": "investedia.company-intel-release-batch/v1", "name": name, "count": len(rows),
                   "by_country": dict(collections.Counter(r["iso2"] for r in rows).most_common()), "companies": rows},
                  open(out / f"{name}.json", "w"), ensure_ascii=False)
    rep = {"batch_1": len(b1), "batch_2": len(b2), "new_candidates_by_lane": dict(lane_count), "over_cap": dict(over), "cap": cap,
           "countries_total": len(per)}
    json.dump(rep, open(out / "release-batches-report.json", "w"), indent=1)
    print(json.dumps(rep))


if __name__ == "__main__":
    a = sys.argv[1:]
    cap = 150
    if "--cap" in a:
        i = a.index("--cap"); cap = int(a[i + 1]); del a[i:i + 2]
    main(Path(a[0]), Path(a[1]), Path(a[2]), cap, [Path(x) for x in a[3:]])

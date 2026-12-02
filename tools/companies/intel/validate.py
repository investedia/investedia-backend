"""Publication gate: automated checks every record must pass before the owner reviews a batch.

Usage: python3 tools/companies/intel/validate.py BATCH_JSON [--report OUT_JSON]
Exit code 1 if any record fails.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrich import allowed  # noqa: E402


def problems(r: dict) -> list[str]:
    p = []
    if not (r.get("name") or "").strip():
        p.append("empty display name")
    if r.get("status") != "publication_ready":
        p.append(f"status {r.get('status')}")
    if r.get("class") != "commercial":
        p.append(f"class {r.get('class')}")
    if r.get("duplicate"):
        p.append("duplicate: " + str(r["duplicate"]))
    hq = r.get("hq") or {}
    lat, lon = hq.get("lat"), hq.get("lon")
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        p.append("missing or invalid HQ coordinates")
    if (hq.get("verification") or {}).get("state") == "conflict":
        p.append("HQ sources conflict")
    if not hq.get("source"):
        p.append("HQ coordinates without a source")
    ev = r.get("evidence") or []
    if not ev or ev[0].get("policy") != "GLEIF" and not (r.get("ids") or {}).get("lei"):
        p.append("no registry identity")
    for e in ev:
        if e.get("counts") and not allowed(e.get("policy", "")):
            p.append(f"restricted source used as evidence: {e.get('source')}")
    if sum(1 for e in ev if e.get("counts")) < 2:
        p.append("fewer than two publishable evidence sources")
    if any(n.startswith("review") for n in r.get("needs") or []):
        p.append("open review item: " + "; ".join(r["needs"]))
    if not r.get("iso2") or len(r["iso2"]) != 2:
        p.append("bad country code")
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("batch", type=Path)
    ap.add_argument("--report", type=Path)
    a = ap.parse_args()
    rows = json.load(open(a.batch))["companies"]
    fails = {r["id"]: problems(r) for r in rows}
    fails = {k: v for k, v in fails.items() if v}
    ids = collections.Counter(r["id"] for r in rows)
    dupe_ids = [k for k, v in ids.items() if v > 1]
    rep = {"checked": len(rows), "failed": len(fails), "duplicate_ids": dupe_ids,
           "problems": dict(collections.Counter(x.split(":")[0] for v in fails.values() for x in v)), "failures": fails}
    if a.report:
        json.dump(rep, open(a.report, "w"), indent=1, ensure_ascii=False)
    print(f"checked {len(rows)}, failed {len(fails)}, duplicate ids {len(dupe_ids)}", rep["problems"])
    sys.exit(1 if fails or dupe_ids else 0)


if __name__ == "__main__":
    main()

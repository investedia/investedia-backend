"""Re-run the news duplicate check on backfill16 SEC records after the name-at-filing fix (8 Dec 2026).

historical_v3_dupcheck.corp_verdict now tests both the name in force at filing and the current name.
* Generation packets (not 0300/0301, already generated): an SEC record whose news verdict is now
  "duplicate" or "possible" moves to holds/duplicates-recheck.jsonl.gz (kept, never deleted); the packet
  and its review manifest are rewritten (new SHA-256, same review note).
* Hold files: SEC records previously decided by a news match get a recheck verdict recorded in
  dedupe_v2.name_recheck; they stay held.
Does NOT re-run backfill16_final_review.py (superseded). No network, no models.
Usage: python tools/backfill16_name_recheck.py <frontend origin/main checkout>
"""
from __future__ import annotations

import collections
import glob
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_dupcheck as D  # noqa: E402
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
DONE = {"v3-batch-0300", "v3-batch-0301"}
STATS = collections.Counter()


def rows_of(p):
    return [json.loads(x) for x in gzip.open(p, "rt")]


def write(p, rows):
    with gzip.open(p, "wt") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    archive = D.Archive(Path(sys.argv[1]) / "assets/globe/library-index")
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    moved = []
    for name in sorted(seg["packets"]):
        if name in DONE:
            continue
        path = V3 / f"packets/{name}.jsonl.gz"
        rows, keep = rows_of(path), []
        for r in rows:
            if r.get("source_key") == "sec":
                v, ref = D.check(r, archive)
                if v in ("duplicate", "possible"):
                    STATS[f"packets: moved ({v})"] += 1
                    r = dict(r, hold_reason=f"name-at-filing recheck: news {v}",
                             dedupe_v2=dict(r.get("dedupe_v2") or {}, name_recheck={"news": v, "matches": ref}))
                    moved.append(r)
                    continue
            keep.append(r)
        note = json.loads((V3 / f"packets/{name}.review.json").read_text())["review"]
        plan.write_packet(name, keep, note)   # rewrites SHA-256 and estimate: the facts changed
        seg["packets"][name] = len(keep)
    seg["events"] = sum(seg["packets"].values())
    held = V3 / "backfill16/holds/duplicates-recheck.jsonl.gz"
    write(held, rows_of(held) + moved)
    for p in sorted(glob.glob(str(V3 / "backfill16/holds/*.jsonl.gz"))):
        rows, changed = rows_of(p), False
        for r in rows:
            dv = r.get("dedupe_v2") or {}
            if r.get("source_key") != "sec" or dv.get("news") in (None, "distinct") or "name_recheck" in dv:
                continue
            v, ref = D.check(r, archive)
            dv["name_recheck"] = {"news": v, "matches": ref}
            r["dedupe_v2"] = dv
            changed = True
            STATS[f"holds rechecked: {dv['news']} -> {v}"] += 1
        if changed:
            write(p, rows)
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
    print(json.dumps(dict(sorted(STATS.items())), indent=1), "packet events now", seg["events"])


if __name__ == "__main__":
    main()

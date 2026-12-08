"""Hold SEC records that repeat another record's results: parent and subsidiary filing the same figures (8 Dec 2026).

Batches 0301/0302 produced near-identical articles for NCL Corp / Norwegian Cruise Line Holdings, EP Energy
LLC / EP Energy Corp and ONEOK Inc / ONEOK Partners: both entities file a 10-K with the same consolidated figures.
Key: filing date + event type + the dollar figures and percentage in F1 and F2. In each group one record stays:
an already-generated one (0302) if any, else one not named LLC/LP (the parent), else one with a ticker,
else the lowest CIK.
The others move to holds/duplicates-recheck.jsonl.gz (kept, never deleted); packets and manifests are rewritten.
Deterministic; no network, no models.
"""
from __future__ import annotations

import collections
import gzip
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
GENERATED = {"v3-batch-0302"}


def key(r):
    # the event fact and its first context fact (revenue and its change, or net result and prior year):
    # a subsidiary's own net income can differ slightly from the parent's even when revenue is identical
    figs = tuple(re.findall(r"\$[\d.,]+ (?:billion|million)|\d+\.\d%", " ".join(f["text"] for f in r["facts"][:2])))
    return (r["date"], r["event_type"], figs) if len(figs) >= 2 else None


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    rows = {n: [json.loads(x) for x in gzip.open(V3 / f"packets/{n}.jsonl.gz", "rt")] for n in seg["packets"]}
    groups = collections.defaultdict(list)
    for n, rs in rows.items():
        for r in rs:
            if r.get("source_key") == "sec" and key(r):
                groups[key(r)].append((n, r))
    drop, moved = set(), []
    for g in groups.values():
        if len(g) < 2:
            continue
        sub = lambda r: bool(re.search(r"\b(LLC|L\.?P\.?|Lp)\b", r["entity"].get("name_at_filing") or ""))
        g.sort(key=lambda x: (x[0] not in GENERATED, sub(x[1]), not x[1]["entity"].get("tickers"),
                              int(x[1]["entity"]["cik"])))
        keep = g[0][1]
        for n, r in g[1:]:
            if n in GENERATED:
                continue
            drop.add(r["event_id"])
            moved.append(dict(r, hold_reason=f"same results as {keep['event_id']} ({keep['entity'].get('name_at_filing')}), "
                                             "parent/subsidiary filing; editorial check"))
            print(r["entity"].get("name_at_filing"), "->", keep["entity"].get("name_at_filing"), r["date"])
    for n, rs in rows.items():
        keep = [r for r in rs if r["event_id"] not in drop]
        if len(keep) != len(rs):
            note = json.loads((V3 / f"packets/{n}.review.json").read_text())["review"]
            plan.write_packet(n, keep, note)
            seg["packets"][n] = len(keep)
    seg["events"] = sum(seg["packets"].values())
    held = V3 / "backfill16/holds/duplicates-recheck.jsonl.gz"
    prev = [json.loads(x) for x in gzip.open(held, "rt")]
    with gzip.open(held, "wt") as f:
        for r in prev + moved:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
    print("moved", len(moved), "packet events now", seg["events"])


if __name__ == "__main__":
    main()

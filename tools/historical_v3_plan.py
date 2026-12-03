"""Plan v3 batches: stratified pilot, ordered production packets and cost estimates.

    python tools/historical_v3_plan.py pilot --size 100
    python tools/historical_v3_plan.py packets --size 400
    python tools/historical_v3_plan.py estimate

A packet is a gzipped JSONL file of eligible evidence records plus a review
manifest (<name>.review.json) whose SHA-256 the ledger records for automatic
reservations. Packets never contain duplicates or records already in an
earlier packet. Priority follows the owner's order (corporate events, economic
crises, monetary policy, commodities, geopolitics, technology, infrastructure),
then oldest years first, with regions interleaved so every packet is global.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict, deque
from decimal import ROUND_UP, Decimal
from pathlib import Path

from historical_v3_common import ROOT, read_jsonl, write_jsonl
from historical_v3_generate import PROMPT_VERSION, prompt_for, response_format

V3 = ROOT / "data/historical/v3"
PRIORITY = ["corporate", "economic-crisis", "monetary-policy", "commodities", "geopolitics", "technology",
            "infrastructure", "markets"]
PRICES = {"gpt-4.1-nano": (Decimal("0.10"), Decimal("0.40")), "gpt-4.1-mini": (Decimal("0.40"), Decimal("1.60"))}
OUTPUT_TOKENS_EXPECTED, OUTPUT_TOKENS_MAX = 420, 900


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def eligible():
    rows = [r for r in read_jsonl(V3 / "pool.jsonl.gz") if r["status"] == "eligible"]
    used = set()
    for manifest in sorted((V3 / "packets").glob("*.review.json")):
        used.update(json.loads(manifest.read_text())["event_ids"])
    return [r for r in rows if r["event_id"] not in used]


def interleave(rows):
    """Round-robin over (theme priority, region) buckets, oldest first inside a bucket."""
    buckets = defaultdict(deque)
    for r in sorted(rows, key=lambda r: (r["date"], r["id"])):
        buckets[(PRIORITY.index(r["theme"]), r["location"]["region"])].append(r)
    order = sorted(buckets)
    out = []
    while any(buckets.values()):
        for key in order:
            if buckets[key]:
                out.append(buckets[key].popleft())
    return out


def stratified(rows, size):
    """Spread a small sample over theme x region x period, deterministic."""
    buckets = defaultdict(deque)
    for r in sorted(rows, key=lambda r: hashlib.sha1(r["event_id"].encode()).hexdigest()):
        period = "2000-04" if r["date"] < "2005" else "2005-09" if r["date"] < "2010" else "2010-15" \
            if r["date"] < "2016" else "2016-25"
        buckets[(r["theme"], r["location"]["region"], period)].append(r)
    out, keys = [], sorted(buckets)
    while len(out) < size and any(buckets.values()):
        for key in keys:
            if buckets[key] and len(out) < size:
                out.append(buckets[key].popleft())
    return out


def write_packet(name, rows, note, *, directory=V3 / "packets"):
    path = directory / f"{name}.jsonl.gz"
    write_jsonl(path, rows, deterministic=True)
    manifest = {"packet": path.name, "packet_sha256": sha256(path), "records": len(rows),
                "prompt_version": PROMPT_VERSION, "event_ids": [r["event_id"] for r in rows],
                "themes": dict(Counter(r["theme"] for r in rows)),
                "regions": dict(Counter(r["location"]["region"] for r in rows)),
                "years": dict(sorted(Counter(r["date"][:4] for r in rows).items())),
                "countries": len({c for r in rows for c in r["countries"]}),
                "all_eligible_after_dedupe": all(r["status"] == "eligible" for r in rows),
                "review": note, "estimate": estimate(rows)}
    review = directory / f"{name}.review.json"
    review.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
    return path, review


def micro(value):
    return int((value * 1_000_000).to_integral_value(rounding=ROUND_UP))


def packet_prompt_bytes(row):
    return len(prompt_for(row).encode()) + len(json.dumps(response_format(row)).encode()) + 64


def estimate(rows):
    """Expected (chars/4) and ledger-style worst case (bytes as tokens) per model."""
    prompt_bytes = [packet_prompt_bytes(row) for row in rows]
    expected_in = sum(b // 4 for b in prompt_bytes)
    worst_in = sum(prompt_bytes)
    result = {"records": len(rows), "expected_input_tokens": expected_in,
              "expected_output_tokens": OUTPUT_TOKENS_EXPECTED * len(rows)}
    for model, (pin, pout) in PRICES.items():
        expected = (Decimal(expected_in) * pin + Decimal(OUTPUT_TOKENS_EXPECTED * len(rows)) * pout) / 1_000_000
        worst = (Decimal(worst_in) * pin + Decimal(OUTPUT_TOKENS_MAX * len(rows)) * pout) / 1_000_000
        result[model] = {"expected_usd": float(round(expected, 6)), "ceiling_microusd": micro(worst)}
    return result


def refresh(candidate_files, prefix):
    """Replace packet records whose evidence changed in regenerated candidates (same event_id);
    drop records the adapter no longer emits. Rewrites packet SHA-256 in the manifests."""
    new = {r["event_id"]: r for f in candidate_files for r in read_jsonl(f)}
    changed, dropped = [], []
    for path in sorted((V3 / "packets").glob("*.jsonl.gz")):
        rows, out = read_jsonl(path), []
        for r in rows:
            e = r["event_id"]
            if not e.startswith(prefix):
                out.append(r)
            elif e not in new:
                dropped.append(e)
            else:
                n = new[e]
                if n["facts"] != r["facts"] or n["headline_seed"] != r["headline_seed"]:
                    changed.append(e)
                    r = dict(n, status=r.get("status", "eligible"), dedupe=r.get("dedupe"))
                out.append(r)
        if out != rows:
            write_jsonl(path, out)
            manifest = path.with_name(path.name.replace(".jsonl.gz", ".review.json"))
            m = json.loads(manifest.read_text())
            m.update(packet_sha256=sha256(path), records=len(out), event_ids=[r["event_id"] for r in out],
                     estimate=estimate(out))
            manifest.write_text(json.dumps(m, indent=1) + "\n")
    return changed, dropped


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["pilot", "packets", "estimate", "refresh"])
    parser.add_argument("--size", type=int, default=100)
    parser.add_argument("--limit", type=int, default=0, help="max packets to write (0 = all)")
    parser.add_argument("--extra", default="", help="pilot only: extra comparison records (e.g. PR #370 sample)")
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--prefix", default="wdi-stress-")
    args = parser.parse_args()
    if args.command == "refresh":
        changed, dropped = refresh(args.files, args.prefix)
        print(json.dumps({"changed": changed, "dropped": dropped}))
        return
    rows = eligible()
    if args.command == "pilot":
        extra = read_jsonl(args.extra) if args.extra else []
        chosen = stratified(rows, args.size - len(extra)) + extra
        path, review = write_packet("v3-compare-001", chosen,
                                    "Three-way comparison packet: deterministic, Nano and Mini on identical evidence.")
        print(json.dumps(json.loads(review.read_text())["estimate"], indent=1), path)
    elif args.command == "packets":
        ordered = interleave(rows)
        existing = [int(p.name[9:13]) for p in (V3 / "packets").glob("v3-batch-*.review.json")]
        count = max(existing, default=0)
        first = count
        for start in range(0, len(ordered), args.size):
            count += 1
            write_packet(f"v3-batch-{count:04d}", ordered[start:start + args.size],
                         "Production packet: eligible after deduplication; machine checks plus editorial sample.")
            if args.limit and count - first >= args.limit:
                break
        print(f"{count - first} new packets (v3-batch-{first + 1:04d} to v3-batch-{count:04d})")
    else:
        print(json.dumps(estimate(rows), indent=1))


if __name__ == "__main__":
    main()

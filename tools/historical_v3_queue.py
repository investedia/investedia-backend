"""Validate expansion candidates against the checkpoint and stage Nano packets locally.

    python tools/historical_v3_queue.py CANDIDATES... --out DIRECTORY
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from decimal import Decimal
from pathlib import Path

from historical_v3_common import ROOT, read_jsonl, stable_id, validate
from historical_v3_dedupe import tokens
from historical_v3_plan import OUTPUT_TOKENS_MAX, PRICES, estimate, interleave, packet_prompt_bytes, write_packet

V3 = ROOT / "data/historical/v3"
MODEL = "gpt-4.1-nano"
MAX_CALLS = 100
MAX_MICROUSD = 60_000


def packet_manifests(v3):
    for path in sorted((v3 / "packets").glob("*.review.json")):
        yield path, json.loads(path.read_text(encoding="utf-8"))


def existing_event_ids(v3):
    return {r["event_id"] for r in read_jsonl(v3 / "pool.jsonl.gz")} | {
        event_id for _, manifest in packet_manifests(v3) for event_id in manifest["event_ids"]
    }


def event_key(row):
    return row["event_type"], tuple(sorted(row["countries"])), row["date"], tuple(row["links"]["assets"][:1])


def external_keys(row):
    """Canonical identity for overlapping frontend and backend evidence families."""
    identifier = row.get("event_id") or row.get("draft_id") or ""
    match = re.fullmatch(r"fx-([a-z]{2})-[a-z]{3}-(\d{4}-\d{2})", identifier, re.I)
    if match:
        return {f"bilateral-fx|{match[1].upper()}|{match[2]}"}
    return {key.removeprefix("bis-more|").removeprefix("wdi-more|")
            for key in [*row.get("keys", ()), *row.get("dedup_keys", ())]}


class ExternalIndex:
    def __init__(self, rows):
        self.ids, self.keys, self.headlines = set(), set(), defaultdict(set)
        for row in rows:
            self.ids.update(row[key] for key in ("id", "event_id", "draft_id") if row.get(key))
            self.keys.update(external_keys(row))
            headline = row.get("headline") or row.get("h") or row.get("title")
            day = row.get("date") or row.get("t")
            if headline and isinstance(day, str):
                self.headlines[tuple(sorted(tokens(headline)))].add(day[:10])

    def match(self, row):
        if {row["id"], row["event_id"]} & self.ids or external_keys(row) & self.keys:
            return True
        days = self.headlines.get(tuple(sorted(tokens(row["headline_seed"]))), ())
        length = {"day": 10, "month": 7, "year": 4}.get(row.get("date_precision"), 10)
        return any(day[:length] == row["date"][:length] for day in days)


def select(paths, v3, *, external=None):
    ids = existing_event_ids(v3)
    pool = read_jsonl(v3 / "pool.jsonl.gz")
    keys = {event_key(row) for row in pool}
    dedup_keys = {key for row in pool for key in row.get("dedup_keys", ())}
    selected, rejected = [], Counter()
    seen = {}
    for path in sorted(paths):
        for row in sorted(read_jsonl(path), key=lambda r: (r["date"], r["event_id"])):
            validate(row)
            event_id = row["event_id"]
            if row["id"] != stable_id(event_id):
                raise ValueError(f"{event_id}: stable ID mismatch")
            if sum(f["kind"] == "context" for f in row["facts"]) < 2:
                raise ValueError(f"{event_id}: fewer than two context facts")
            if len({f["text"] for f in row["facts"]}) != len(row["facts"]):
                raise ValueError(f"{event_id}: repeated fact")
            if any(not s["rights"]["commercial_reuse"] or s["rights"]["tier"] not in {"A", "B"}
                   or not s["rights"]["attribution"] or not s.get("terms")
                   for s in row["sources"]):
                raise ValueError(f"{event_id}: missing reuse terms or attribution")
            digest = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).digest()
            if event_id in seen and seen[event_id] != digest:
                raise ValueError(f"{event_id}: conflicting candidate evidence")
            seen[event_id] = digest
            key, semantic = event_key(row), set(row["dedup_keys"])
            if external and external.match(row):
                rejected["external_duplicate"] += 1
                continue
            if event_id in ids or key in keys or semantic & dedup_keys:
                rejected["duplicate"] += 1
                continue
            if row.get("review_flags"):
                rejected["needs_review"] += 1
                continue
            selected.append(dict(row, status="eligible", dedupe=None))
            ids.add(event_id)
            keys.add(key)
            dedup_keys.update(semantic)
    return selected, rejected


def batches(rows):
    input_rate, output_rate = PRICES[MODEL]
    batch, cost = [], Decimal(0)
    for row in interleave(rows):
        price = packet_prompt_bytes(row) * input_rate + OUTPUT_TOKENS_MAX * output_rate
        if price > MAX_MICROUSD:
            raise ValueError(f"{row['event_id']}: exceeds packet cap on its own")
        if batch and (len(batch) == MAX_CALLS or cost + price > MAX_MICROUSD):
            yield batch
            batch, cost = [], Decimal(0)
        batch.append(row)
        cost += price
    if batch:
        yield batch


def prioritize_coverage(rows, baseline, limit):
    """Round-robin with the least represented region, period and country first."""
    def coverage(row):
        return row["location"]["region"], int(row["date"][:4]) // 5, tuple(row["countries"])

    region_count, period_count, country_count = Counter(), Counter(), Counter()
    for row in baseline:
        region, period, country = coverage(row)
        region_count[region] += 1
        period_count[period] += 1
        country_count[country] += 1
    buckets = defaultdict(deque)
    for row in sorted(rows, key=lambda row: (-row["importance"], row["date"], row["event_id"])):
        buckets[coverage(row)].append(row)
    chosen = []
    while buckets and len(chosen) < limit:
        order = sorted(buckets, key=lambda key: (region_count[key[0]], period_count[key[1]],
                                                 country_count[key[2]], key))
        for region, period, country in order[:limit - len(chosen)]:
            key = region, period, country
            chosen.append(buckets[key].popleft())
            region_count[region] += 1
            period_count[period] += 1
            country_count[country] += 1
            if not buckets[key]:
                del buckets[key]
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True, help="new directory for staged packets")
    parser.add_argument("--external", type=Path, action="append", default=[],
                        help="additional published or pending article or registry JSONL")
    parser.add_argument("--limit", type=int, help="cap staged records, prioritizing gaps in existing coverage")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    external = ExternalIndex(row for path in args.external for row in read_jsonl(path))
    rows, rejected = select(args.candidates, V3, external=external)
    if args.limit is not None and len(rows) > args.limit:
        baseline = {r["event_id"]: r for r in read_jsonl(V3 / "pool.jsonl.gz") if r["status"] == "eligible"}
        for packet in sorted((V3 / "packets").glob("v3-batch-*.jsonl.gz")):
            baseline.update((row["event_id"], row) for row in read_jsonl(packet))
        rejected["beyond_limit"] = len(rows) - args.limit
        rows = prioritize_coverage(rows, baseline.values(), args.limit)
    start = max((int(path.name.split("-")[2].split(".")[0])
                 for path, _ in packet_manifests(V3) if path.name.startswith("v3-batch-")), default=0)
    chunks = list(batches(rows))
    if start + len(chunks) > 9999:
        raise ValueError("packet numbering exceeds the workflow naming contract")
    ceilings = [estimate(batch)[MODEL]["ceiling_microusd"] for batch in chunks]
    if any(not 0 < price <= MAX_MICROUSD for price in ceilings):
        raise ValueError("packet estimate exceeds the configured cap")
    args.out.mkdir(parents=True, exist_ok=False)
    for number, batch in enumerate(chunks, start + 1):
        write_packet(f"v3-batch-{number:04d}", batch,
                     "Expansion evidence passed deterministic deduplication. Staged for review.",
                     directory=args.out)
    print(json.dumps({"eligible": len(rows), "excluded": dict(rejected), "packets": len(chunks),
                      "total_reservation_ceiling_microusd": sum(ceilings), "output": str(args.out)}))


if __name__ == "__main__":
    main()

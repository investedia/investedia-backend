"""Turn reviewed PR #370 articles (rule-built) into v3 fact packets for comparison.

Each sentence of the reviewed body becomes one numbered fact tied to the
article's own sources, so a model can only rearrange and connect what the
rule-built article already states. Used only for the rule-built / Nano / Mini
comparison (review artifact). The PR #370 batches are never modified.

    python tools/historical_v3_from370.py --batches <dir with pr370-batch-*.json> --size 40 \
        --out data/historical/v3/candidates/from370-sample.jsonl.gz
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import re
from collections import defaultdict

from historical_v3_common import countries, record, source, write_jsonl

THEME = {"companies": "corporate", "economy": "economic-crisis", "geopolitics": "geopolitics",
         "commodities": "commodities", "markets": "markets", "technology": "technology"}


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z“\"])", text) if len(s.strip()) > 20]


def convert(article, table):
    iso2 = (article.get("countries") or [None])[0]
    if iso2 not in table or not article.get("sources"):
        return None
    theme = "infrastructure" if article.get("projects") else THEME.get(article["category"], "economic-crisis")
    if article.get("event_type", "").startswith(("policy-rate", "rate")):
        theme = "monetary-policy"
    srcs = [source(f"S{i}", s["name"][:160], s["url"], article["rights"]["tier"] if article["rights"]["tier"] in "AB" else "B",
                   "; ".join(article["rights"].get("basis", []))[:200] or "see attribution", article["attribution"],
                   "pr370:" + hashlib.sha256(json.dumps(article, sort_keys=True).encode()).hexdigest(), "2026-12-03")
            for i, s in enumerate(article["sources"][:3], 1) if s["url"].startswith("https://")]
    if not srcs:
        return None
    facts = []
    for index, paragraph in enumerate(article["body"]):
        for text in sentences(paragraph):
            facts.append({"id": f"F{len(facts) + 1}", "kind": "event" if not facts else "context",
                          "text": text, "source": "S1"})
    if len(facts) < 2 or len(facts) > 14:
        return None
    try:
        return record(event_id="pr370:" + article["draft_id"], day=article["date"], precision="day",
                      theme=theme, event_type=article.get("event_type", "event"), country=iso2,
                      place=article["location"].get("place"), lat=article["location"].get("lat"),
                      lon=article["location"].get("lon"), facts=facts, sources=srcs,
                      headline=article["headline"][:120], companies=[c if isinstance(c, str) else c.get("id", "") for c in article.get("companies", [])],
                      confidence="high", dedupe_terms=[])
    except ValueError:
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--batches", required=True)
    parser.add_argument("--size", type=int, default=40)
    parser.add_argument("--out", default="data/historical/v3/candidates/from370-sample.jsonl.gz")
    args = parser.parse_args()
    table = countries()
    buckets = defaultdict(list)
    for path in sorted(glob.glob(f"{args.batches}/pr370-batch-*.json")):
        data = json.load(open(path))
        for article in (data["articles"] if isinstance(data, dict) else data):
            rec = convert(article, table)
            if rec:
                key = (path.rsplit("batch-", 1)[1][:1], rec["location"]["region"])
                buckets[key].append(rec)
    chosen, keys = [], sorted(buckets)
    for rows in buckets.values():
        rows.sort(key=lambda r: hashlib.sha1(r["event_id"].encode()).hexdigest())
    while len(chosen) < args.size and any(buckets.values()):
        for key in keys:
            if buckets[key] and len(chosen) < args.size:
                chosen.append(buckets[key].pop(0))
    for rec in chosen:
        rec["status"], rec["dedupe"] = "eligible", None
        rec["comparison_only"] = True
    write_jsonl(args.out, chosen)
    print(len(chosen), "->", args.out)


if __name__ == "__main__":
    main()

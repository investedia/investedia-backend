"""Measure a review-only GDELT artifact after a reviewer checks every candidate."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from news_core import canon  # noqa: E402


def measure(report, articles, reviews, known_ids):
    if report.get("state") not in {"dry_run_complete", "dry_run_partial"}:
        raise ValueError("expected a generation-only report")
    if report.get("new_articles") != len(articles):
        raise ValueError("article count does not match the report")
    if set(reviews) != {article["id"] for article in articles} or len(reviews) != len(articles):
        raise ValueError("expected exactly one manual assessment per article")
    signatures = set()
    counts = Counter()
    quality = Counter()
    accepted_hosts = Counter()
    for article in articles:
        key = article["id"]
        decision = reviews[key]
        source_quality = decision.get("source_quality")
        factual = decision.get("factual")
        if type(factual) is not bool or source_quality not in {"primary", "reputable_secondary", "insufficient"}:
            raise ValueError(f"{key}: expected a factual assessment and source-quality tier")
        if not str(decision.get("evidence") or "").strip():
            raise ValueError(f"{key}: cite the source evidence used for review")
        uri = article["source"]["url"]
        url = canon(uri)
        host = urlsplit(uri).hostname
        if not host or not url:
            raise ValueError(f"{key}: missing original publisher URL")
        duplicate = key in known_ids or url in signatures or decision.get("duplicate") is True
        signatures.add(url)
        quality[source_quality] += 1
        counts["factually_supported"] += factual
        counts["duplicate"] += duplicate
        if factual and source_quality != "insufficient" and not duplicate:
            counts["accepted"] += 1
            accepted_hosts[host] += 1
    total = len(articles)
    accepted = counts["accepted"]
    usage = report.get("gemini_usage_reported", {})
    reconciled = not report.get("azure_unreconciled_usd") and bool(usage.get("input_tokens"))
    cost = report.get("cost_usd") if reconciled else None
    discovered = report.get("discovered")
    dedupe = report.get("rejections", {}).get("dedupe", {})
    pre_model_duplicates = sum(value for key, value in dedupe.items() if key.startswith("duplicate_"))
    return {"generated": total, "accepted": accepted, "rejected": total - accepted,
            "known_usage_cost_usd": report.get("cost_usd"),
            "usage_complete": reconciled, "reported_usd_per_accepted": cost / accepted if cost is not None and accepted else None,
            "accuracy_rate": counts["factually_supported"] / total if total else None,
            "duplicate_rate": counts["duplicate"] / total if total else None,
            "pre_model_duplicate_rate": pre_model_duplicates / discovered if discovered else None,
            "source_quality": dict(quality), "accepted_by_publisher_domain": dict(accepted_hosts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("reviews", type=Path)
    parser.add_argument("baseline_index", type=Path)
    args = parser.parse_args()
    known_ids = {row["id"] for path in args.baseline_index.glob("page-*.json")
                 for row in json.loads(path.read_bytes())}
    print(json.dumps(measure(json.loads((args.artifact / "report.json").read_bytes()),
                             json.loads((args.artifact / "new-articles.json").read_bytes()),
                             json.loads(args.reviews.read_bytes()), known_ids), indent=2))


if __name__ == "__main__":
    main()

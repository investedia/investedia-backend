"""Export article sidecars linked to evidence-reviewed canonical events."""
import argparse
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from article_intelligence import VERSION, audit, fingerprint
from historical_article_metadata import TAXONOMY_PATH, load, reviewed_catalog, save


def enrichment_queue(events, index):
    """Emit deterministic, generation-only tasks keyed to reviewed evidence revisions."""
    by_event = defaultdict(list)
    for row in index:
        by_event[row["event_id"]].append({"id": row["id"], "revision": row["revision"]})
    tasks = []
    for event_id, articles in sorted(by_event.items()):
        event = events[event_id]
        anchor = date.fromisoformat(event["date"])
        primary = sorted({source["url"] for source in event["sources"] if source.get("primary") is True})
        tasks.append({
            "event_id": event_id,
            "discovery_window": [(anchor - timedelta(days=1)).isoformat(),
                                 (anchor + timedelta(days=1)).isoformat()],
            "primary_sources": primary,
            "articles": sorted(articles, key=lambda article: article["id"]),
            "generation_only": True,
        })
    return tasks


def export(archive, pack, evidence, output):
    if output.exists():
        raise ValueError("use a new output directory")
    records = list(pack.values()) if isinstance(pack, dict) else pack
    report = audit(archive, [{**record, "draft": record["paragraphs"]} for record in records])
    ids = {record["id"] for record in records}
    events, links, reactions, comparisons = reviewed_catalog(evidence, ids, load(TAXONOMY_PATH))
    if reactions or comparisons:
        raise ValueError("use the historical event exporter for market reactions or comparisons")
    linked_events = {row["event_id"] for associated in links.values() for row in associated}
    if set(events) != linked_events:
        raise ValueError("every exported event needs an article link")
    article_index = []
    output_records = []
    for record in records:
        article_id = record["id"]
        associated = links.get(article_id, [])
        if len(associated) != 1:
            raise ValueError(f"{article_id}: exactly one canonical event association required")
        event_id = associated[0]["event_id"]
        event = events[event_id]
        if not any(primary.get("primary") is True and primary["url"] == record["source"]["url"]
                   for primary in event["sources"]):
            raise ValueError(f"{article_id}: canonical event needs the original primary source")
        output_records.append({
            **{field: record[field] for field in ("id", "category", "headline", "published_at",
                                                   "source", "original", "paragraphs")},
            "event_id": event_id,
            "review": {key: event[key] for key in ("verified_by", "verified_at")},
            "revision": fingerprint(record, {"paragraphs": record["paragraphs"], "event": event}),
        })
        article_index.append({"id": article_id, "event_id": event_id, "revision": output_records[-1]["revision"]})
    for record in output_records:
        save(output / "articles" / (record["id"] + ".json"), record)
    save(output / "events.json", list(events.values()))
    save(output / "enrichment-queue.json", {"schema": "investedia.reviewed-enrichment-queue.v1",
                                           "tasks": enrichment_queue(events, article_index)})
    save(output / "index.json", {"schema": VERSION, "articles": article_index,
                                  "review_pack_sha256": report["pack_sha256"]})
    return len(output_records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("archive", "pack", "evidence", "output"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    print("Reviewed article sidecars:", export(args.archive, load(args.pack), args.evidence, args.output))

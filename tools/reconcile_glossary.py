"""Audit the recovered glossary and extract unambiguous draft linking vocabulary."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re


def audit(data):
    entries = data["entries"]
    if data["count"] != len(entries):
        raise ValueError("glossary metadata count disagrees with entries")
    if any(not entry["term"].strip() or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", entry["slug"])
           for entry in entries):
        raise ValueError("term and URL-safe slug required")
    counts = Counter(entry["slug"] for entry in entries)
    candidates = [{"id": entry["slug"], "label": entry["term"]} for entry in entries
                  if counts[entry["slug"]] == 1 and entry.get("checked") is True]
    terms = {entry["term"].casefold() for entry in entries}
    dangling = sorted({related for entry in entries for related in entry.get("related", ())
                       if related.casefold() not in terms})
    return {"entries": len(entries), "levels": dict(Counter(entry["level"] for entry in entries)),
            "unchecked": [entry["slug"] for entry in entries if entry.get("checked") is not True],
            "duplicate_slugs": sorted(slug for slug, count in counts.items() if count > 1),
            "unresolved_related_labels": dangling, "draft_link_candidates": len(candidates)}, candidates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glossary", type=Path)
    parser.add_argument("--draft-links", type=Path)
    args = parser.parse_args()
    report, candidates = audit(json.loads(args.glossary.read_bytes()))
    if args.draft_links:
        args.draft_links.write_text(json.dumps(candidates, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

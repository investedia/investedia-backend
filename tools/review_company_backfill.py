"""Reconcile an existing company snapshot against the current directory without publishing it."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit


def load(path):
    def unique_keys(pairs):
        values = {}
        for key, value in pairs:
            if key in values:
                raise ValueError(f"duplicate JSON key {key} in {path.name}")
            values[key] = value
        return values

    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def entity_id(record):
    ids = set()
    for source in record.get("sources", []):
        url = urlsplit(source.get("url", ""))
        match = re.fullmatch(r"/wiki/(Q[1-9][0-9]*)/?", url.path)
        if url.scheme == "https" and url.netloc in {"www.wikidata.org", "wikidata.org"} and match:
            ids.add(match[1])
    if len(ids) != 1:
        return None
    return next(iter(ids))


def name_keys(row):
    country = row.get("country")
    if not country:
        return set()
    return {(country.casefold(), " ".join(re.findall(r"[^\W_]+",
                unicodedata.normalize("NFKC", name).casefold())))
            for name in (row.get("name"), row.get("legal_name")) if name}


def review(directory, snapshot, details):
    candidate = {}
    for file in sorted(details.glob("*.json")):
        for slug, record in load(file).items():
            if slug in candidate or record.get("slug") != slug:
                raise ValueError(f"duplicate or mismatched detail slug: {slug}")
            candidate[slug] = record
    short = load(snapshot)
    listed = [row["slug"] for row in short["companies"]]
    if len(listed) != len(set(listed)) or len(listed) != short["count"] or set(listed) != set(candidate):
        raise ValueError("company summary and detail shards disagree")

    existing_ids, existing_names = defaultdict(set), defaultdict(set)
    existing_slugs = set()
    for row in load(directory)["companies"]:
        slug = row["slug"]
        existing_slugs.add(slug)
        qid = entity_id(row)
        if qid:
            existing_ids[qid].add(slug)
        for key in name_keys(row):
            existing_names[key].add(slug)

    batch_ids = Counter(entity_id(row) for row in candidate.values())
    counts = Counter()
    rows = []
    for slug, row in sorted(candidate.items()):
        qid = entity_id(row)
        existing = existing_ids.get(qid, set())
        possible = {item for key in name_keys(row) for item in existing_names.get(key, ())}
        if len(existing) == 1:
            decision = "already_in_directory"
        elif not qid or slug in existing_slugs or batch_ids[qid] > 1 or existing or possible:
            decision = "identity_review"
        else:
            decision = "candidate_for_editorial_review"
        counts[decision] += 1
        rows.append({"slug": slug, "qid": qid, "decision": decision,
                     "existing_slugs": sorted(existing | possible | ({slug} if slug in existing_slugs else set())),
                     "sources": row.get("sources", []),
                     "record_sha256": hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()})
    return {"schema": "investedia.company-backfill-review.v1", "count": len(rows),
            "decisions": dict(counts), "records": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("directory", "snapshot", "details", "output"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    result = review(args.directory, args.snapshot, args.details)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps({"count": result["count"], "decisions": result["decisions"]}))


if __name__ == "__main__":
    main()

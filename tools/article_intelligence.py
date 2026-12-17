"""Audit Article Intelligence V2 editorial review packs against a local archive."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from statistics import mean

VERSION = "investedia.article-intelligence.v2-draft.1"
GUIDELINES = {"brief": (50, 100), "standard": (200, 400), "significant": (400, 800),
              "deep_dive": (800, 1500)}


def words(text):
    return len(re.findall(r"\b[\w]+(?:[.,'’\-][\w]+)*\b", text))


def fingerprint(article, evidence):
    payload = json.dumps([VERSION, article["id"], article["published_at"], article["source"], evidence],
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def audit(archive, examples):
    per_category = Counter()
    before = []
    after = []
    seen = set()
    revisions = {}
    for example in examples:
        article_id = example["id"]
        if not re.fullmatch(r"n[0-9a-f]{10}", article_id) or article_id in seen:
            raise ValueError(f"{article_id}: invalid or duplicate archive ID")
        seen.add(article_id)
        original = json.loads((archive / (article_id + ".json")).read_bytes())
        for field in ("id", "category", "headline", "published_at", "source"):
            if example[field] != original[field]:
                raise ValueError(f"{article_id}: changed {field}")
        source_copy = {"summary": original["summary"], "context": original.get("why", "")}
        if source_copy != example["original"]:
            raise ValueError(f"{article_id}: comparison baseline does not match the archive")
        draft = example["draft"]
        if not isinstance(draft, list) or not draft or any(
                not isinstance(paragraph, str) or not paragraph.strip() for paragraph in draft):
            raise ValueError(f"{article_id}: expected original prose in nonempty paragraphs")
        if draft[0].strip().casefold().rstrip(".") == original["headline"].casefold().rstrip("."):
            raise ValueError(f"{article_id}: opening repeats headline")
        revisions[article_id] = fingerprint(original, {"baseline": source_copy, "draft": draft})
        per_category[example["category"]] += 1
        before.append(words(" ".join(source_copy.values())))
        after.append(words(" ".join(draft)))
    if not seen:
        raise ValueError("review pack is empty")
    return {"schema": VERSION, "count": len(seen), "categories": dict(sorted(per_category.items())),
            "original_words_mean": round(mean(before), 1), "draft_words_mean": round(mean(after), 1),
            "draft_word_range": [min(after), max(after)],
            "guidelines_words": GUIDELINES,
            "pack_sha256": hashlib.sha256(json.dumps(revisions, sort_keys=True).encode()).hexdigest(),
            "independent_review_required": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("examples", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.archive, json.loads(args.examples.read_bytes())), indent=2))


if __name__ == "__main__":
    main()

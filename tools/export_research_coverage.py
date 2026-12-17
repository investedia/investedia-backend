"""Export offline headline coverage for the Explore pane of frontend draft PR #335."""
import argparse
from collections import defaultdict
from datetime import date
from pathlib import Path
import re

from historical_article_metadata import load, save, tokens


def build(archive, reference, output):
    if output.exists():
        raise ValueError("use a new output directory")
    catalog = load(archive / "meta.json")
    terms = [dict(term) for term in load(reference)["terms"]]
    lookup = defaultdict(list)
    for term in terms:
        slug = term["f"]
        label = tokens(term["k"])
        if not label or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ValueError("invalid frontend label or slug")
        lookup[label].append(slug)
    if len({term["f"] for term in terms}) != len(terms):
        raise ValueError("duplicate frontend file slug")

    lengths = sorted({len(label) for label in lookup})
    counts, matched = defaultdict(int), defaultdict(lambda: defaultdict(int))
    samples = defaultdict(lambda: defaultdict(list))
    seen = set()
    for page in range(1, catalog["pages"] + 1):
        for row in load(archive / f"page-{page}.json"):
            article = row["id"]
            if article in seen:
                raise ValueError("duplicate archive article")
            seen.add(article)
            published = date.fromisoformat(row["t"][:10])
            month = published.isoformat()[:7]
            counts[month] += 1
            words = tokens(row["h"])
            keys = {key for start in range(len(words)) for length in lengths
                    for key in lookup.get(words[start:start + length], ()) if start + length <= len(words)}
            for key in keys:
                matched[key][month] += 1
                if len(samples[key][month]) < 30:
                    samples[key][month].append({"id": article, "h": row["h"], "c": row["c"],
                                                "d": published.isoformat(), "s": row.get("s"), "n": row.get("n")})
    if len(seen) != catalog["total"]:
        raise ValueError("archive count disagrees with catalog")
    months = sorted(counts)
    for term in terms:
        key = term["f"]
        series = [matched[key][month] for month in months]
        term["n"] = sum(series)
        save(output / "terms" / (key + ".json"),
             {"k": term["k"], "s": series, "h": {str(i): samples[key][month]
                                                for i, month in enumerate(months) if month in samples[key]}})
    save(output / "index.json", {"months": months, "tot": [counts[month] for month in months],
                                 "total": len(seen), "terms": terms,
                                 "coverage_method": "exact_normalized_headline_label",
                                 "catalog_sha256": catalog.get("catalog_sha256")})
    return len(seen), len(terms)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "reference", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print("Archive articles and research terms:", *build(args.archive, args.reference, args.output))

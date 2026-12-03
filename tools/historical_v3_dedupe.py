"""Deduplicate v3 candidates against the archive and every other acquisition stream.

Inputs
* candidates: data/historical/v3/candidates/*.jsonl.gz (all adapters)
* --archive: the site's library index (investedia-frontend/assets/globe/library-index)
* --external: any number of JSON/JSONL exports from other workstreams (PR #370
  batches, Claude/Codex accepted exports, company and project reviews). Each
  item needs a headline and a date or an event_id ending in YYYY-MM-DD.

Rules, in order
1. same event_id or stable id as an existing item -> duplicate;
2. inside the candidate pool: same event type, country and date -> keep one;
3. same country (or no country on the other side) within +/-3 days and a
   headline that shares the record's dedupe terms, or a headline token overlap
   of 0.5 or more -> duplicate, with the matching item recorded for review.

Output: data/historical/v3/pool.jsonl.gz (status eligible|duplicate) and
data/historical/v3/coverage.json (counts by year, theme and region).

    python tools/historical_v3_dedupe.py --archive ../investedia-frontend/assets/globe/library-index \
        --external scratch/pr370/*.json scratch/other/*.json
"""
from __future__ import annotations

import argparse
import glob
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from historical_v3_common import ROOT, countries, read_jsonl, write_jsonl

STOP = {"the", "a", "an", "of", "in", "on", "to", "for", "and", "its", "at", "by", "with", "as", "from", "is",
        "after", "over", "into", "rate", "rates", "policy", "says", "new", "year"}
WINDOW = 3


def tokens(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP and len(w) > 2}


def parse_day(item):
    for key in ("date", "t", "event_date"):
        value = item.get(key)
        if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value[:10])
    match = re.search(r"(\d{4}-\d{2}-\d{2})$", str(item.get("event_id") or item.get("draft_id") or ""))
    return date.fromisoformat(match.group(1)) if match else None


def load_items(path):
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".jsonl"):
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
        rows = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
    return [r for r in rows if isinstance(r, dict)]


class Index:
    def __init__(self):
        self.ids = set()
        self.by_day = defaultdict(list)

    def add(self, item, origin, names):
        for key in ("id", "event_id", "draft_id"):
            if item.get(key):
                self.ids.add(item[key])
        day = parse_day(item)
        if day is None:
            return
        country = item.get("n") or (item.get("location") or {}).get("country") or ""
        codes = set(item.get("countries") or [])
        if country in names:
            codes.add(names[country])
        headline = item.get("h") or item.get("headline") or item.get("title") or ""
        self.by_day[day].append({"ref": item.get("id") or item.get("event_id"), "origin": origin,
                                 "headline": headline, "tokens": tokens(headline), "countries": codes})

    def match(self, rec):
        if rec["id"] in self.ids or rec["event_id"] in self.ids:
            return {"rule": "same_id"}
        day = date.fromisoformat(rec["date"])
        if rec["date_precision"] != "day":
            return None  # monthly/annual data records are checked by id only
        terms = {t for term in rec["dedupe_terms"] for t in tokens(term)}
        own = tokens(rec["headline_seed"])
        for offset in range(-WINDOW, WINDOW + 1):
            for other in self.by_day.get(day + timedelta(days=offset), ()):
                if other["countries"] and not other["countries"] & set(rec["countries"]):
                    continue
                overlap = len(own & other["tokens"]) / max(1, len(own | other["tokens"]))
                if (terms and terms <= other["tokens"]) or overlap >= 0.5:
                    return {"rule": "near_date_headline", "ref": other["ref"], "origin": other["origin"],
                            "headline": other["headline"], "offset_days": offset}
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", default=str(ROOT / "data/historical/v3/candidates"))
    parser.add_argument("--archive", required=True)
    parser.add_argument("--external", nargs="*", default=[])
    parser.add_argument("--out", default=str(ROOT / "data/historical/v3/pool.jsonl.gz"))
    args = parser.parse_args()
    names = {info["name"]: code for code, info in countries().items()}
    names.update({"United States of America": "US", "Turkey": "TR", "Russia": "RU", "South Korea": "KR",
                  "Iran": "IR", "Egypt": "EG", "Vietnam": "VN", "Czechia": "CZ"})
    index = Index()
    archive_count = 0
    for path in sorted(glob.glob(str(Path(args.archive) / "all-*.json"))):
        for item in load_items(path):
            index.add(item, "archive", names)
            archive_count += 1
    external_count = Counter()
    for path in args.external:
        for item in load_items(path):
            index.add(item, Path(path).name, names)
            external_count[Path(path).name] += 1
    pool, seen = [], set()
    status = Counter()
    for path in sorted(glob.glob(str(Path(args.candidates) / "*.jsonl.gz"))):
        for rec in read_jsonl(path):
            key = (rec["event_type"], tuple(rec["countries"]), rec["date"], tuple(rec["links"]["assets"][:1]))
            hit = {"rule": "duplicate_in_pool"} if key in seen or rec["id"] in index.ids else index.match(rec)
            seen.add(key)
            rec["dedupe"] = hit
            rec["status"] = "duplicate" if hit else "eligible"
            status[rec["status"]] += 1
            pool.append(rec)
    write_jsonl(args.out, pool)
    eligible = [r for r in pool if r["status"] == "eligible"]
    coverage = {
        "archive_items": archive_count, "external_items": dict(external_count),
        "candidates": len(pool), "status": dict(status),
        "eligible_by_year": dict(sorted(Counter(r["date"][:4] for r in eligible).items())),
        "eligible_by_theme": dict(Counter(r["theme"] for r in eligible).most_common()),
        "eligible_by_region": dict(Counter(r["location"]["region"] for r in eligible).most_common()),
        "eligible_by_source": dict(Counter(r["event_id"].split("-")[0] for r in eligible).most_common()),
        "eligible_countries": len({c for r in eligible for c in r["countries"]}),
        "duplicates_by_rule": dict(Counter(r["dedupe"]["rule"] for r in pool if r["dedupe"])),
    }
    Path(args.out).with_name("coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    print(json.dumps(coverage, indent=2))


if __name__ == "__main__":
    main()

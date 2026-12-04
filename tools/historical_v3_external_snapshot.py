"""Build a deduplication index from pinned frontend published and pending Git refs."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from collections import Counter
from pathlib import Path

INDEX_PATH = re.compile(r"data/historical-articles/(?:batch-[^/]+/articles|integration/search)\.json$")
PUBLISHED_PATHS = {
    "assets/globe/library-index/all.json",
    "assets/globe/news-archive.json",
    "assets/globe/news-live.json",
    "assets/globe/news-48h.json",
}
FIELDS = ("id", "event_id", "draft_id", "headline", "h", "title", "date", "t", "keys", "dedup_keys")


def snapshot(frontend, refs):
    repository = frontend.resolve()
    git = ["git", "-c", f"safe.directory={repository.as_posix()}", "-C", str(repository)]
    seen_blobs, rows, sources = set(), [], {}
    for ref in refs:
        revision = subprocess.check_output([*git, "rev-parse", "--verify", f"{ref}^{{commit}}"], text=True).strip()
        paths = subprocess.check_output([*git, "ls-tree", "-r", "--name-only", revision], text=True).splitlines()
        files = [p for p in paths if INDEX_PATH.fullmatch(p) or p in PUBLISHED_PATHS]
        if not files:
            raise ValueError(f"{ref}: no frontend archive or historical article indexes")
        counts = Counter()
        for path in files:
            selector = f"{revision}:{path}"
            blob = subprocess.check_output([*git, "rev-parse", selector], text=True).strip()
            if blob in seen_blobs:
                continue
            seen_blobs.add(blob)
            data = json.loads(subprocess.check_output([*git, "show", selector]))
            articles = data if isinstance(data, list) else next(
                (data[key] for key in ("articles", "rows", "items", "events", "results", "stories") if key in data), None)
            if not isinstance(articles, list) or any(not isinstance(article, dict) for article in articles):
                raise ValueError(f"{ref}:{path}: invalid article index")
            counts[path] = len(articles)
            rows.extend({key: article[key] for key in FIELDS if key in article} for article in articles)
        sources[ref] = {"revision": revision, "indexed_rows_by_file": dict(counts)}
    return rows, sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend", type=Path, required=True)
    parser.add_argument("--ref", action="append", required=True, help="fetched branch ref or immutable commit")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows, sources = snapshot(args.frontend, args.ref)
    # Snapshot bytes are stable on Windows and Linux.
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    print(json.dumps({"sources": sources, "sha256": hashlib.sha256(args.out.read_bytes()).hexdigest(),
                      "rows": len(rows)}, indent=2))


if __name__ == "__main__":
    main()

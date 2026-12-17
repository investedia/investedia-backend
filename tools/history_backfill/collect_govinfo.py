"""Cross-check Federal Register backfill items against govinfo (GPO), no model calls.

api.govinfo.gov is blocked in the cloud sessions, so this runs from GitHub Actions
(.github/workflows/history-backfill-collect.yml). It needs an api.data.gov key
(free; GitHub secret GOVINFO_API_KEY, falls back to DEMO_KEY with a low rate limit).
Nothing is paid and nothing is published.

For every Federal Register candidate (event id ``fedreg-<document number>``) it reads
the govinfo granule summary of package FR-<publication date>, granule <document
number>, and records the official govinfo page and PDF plus a title match. The queue
builder uses a match as a second official source (Federal Register / govinfo licence
verdict: allowed, US Government work, credit the agency).

    python tools/history_backfill/collect_govinfo.py --candidates DIR [DIR ...] --out DIR
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import urllib.error
from pathlib import Path

import hb_common as H

API = "https://api.govinfo.gov/packages/FR-{date}/granules/{num}/summary?api_key={key}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", nargs="+", required=True, help="directories with fedreg-*.jsonl.gz")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pause", type=float, default=float(os.environ.get("GOVINFO_PAUSE", "1.0")))
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    key = os.environ.get("GOVINFO_API_KEY") or "DEMO_KEY"
    recs = []
    for d in a.candidates:
        for f in sorted(glob.glob(str(Path(d) / "fedreg-*.jsonl.gz"))):
            recs += H.read_jsonl(f)
    if a.limit:
        recs = recs[:a.limit]
    out, stats = [], {"checked": 0, "found": 0, "title_match": 0, "errors": 0}
    for r in recs:
        fr = r.get("fedreg") or {}
        num, pub = fr.get("document_number"), fr.get("publication_date") or r["date"]
        if not num:
            continue
        url = API.format(date=pub, num=num, key=key)
        stats["checked"] += 1
        try:
            body, sha, when = H.fetch(url, max_age_days=90, pause=a.pause)
            data = json.loads(body)
        except (urllib.error.HTTPError, ValueError) as error:
            stats["errors"] += 1
            out.append({"source_id": f"fr:{num}", "found": False, "error": str(error)[:200]})
            continue
        stats["found"] += 1
        same = H.jaccard(H.tokens(data.get("title")), H.tokens(fr.get("title"))) >= 0.6
        stats["title_match"] += int(same)
        out.append({"source_id": f"fr:{num}", "found": True, "title_match": same,
                    "govinfo_url": f"https://www.govinfo.gov/app/details/FR-{pub}/{num}",
                    "pdf_url": (data.get("download") or {}).get("pdfLink", "").split("?")[0] or None,
                    "title": data.get("title"), "retrieved_at": when, "sha256": sha})
        if stats["checked"] % 100 == 0:
            print(stats, flush=True, file=sys.stderr)
            time.sleep(0)
    H.write_jsonl(Path(a.out) / "govinfo-fr-check.jsonl.gz", out)
    H.write_json(Path(a.out) / "govinfo-fr-check-stats.json", stats)
    print(stats)


if __name__ == "__main__":
    main()

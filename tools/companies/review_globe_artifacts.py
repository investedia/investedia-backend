"""Compare extracted company backfill artifacts without publishing or calling Azure."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlparse


def review(directories):
    summaries = defaultdict(dict)
    logos = defaultdict(dict)
    costs = []
    for directory in directories:
        report = json.loads((directory / "report.json").read_text())
        costs.append({"artifact": directory.name, "reported_usd_estimate": report.get("usd"),
                      "by_country": report.get("by_country", {})})
        for qid, row in json.loads((directory / "summaries.json").read_text()).items():
            if not re.fullmatch(r"Q[1-9]\d*", qid):
                raise ValueError(f"Invalid company ID: {qid}")
            source = urlparse(row.get("source") or "")
            if source.scheme != "https" or not source.hostname:
                raise ValueError(f"Missing evidence URL for {qid}")
            fingerprint = json.dumps(row, sort_keys=True, ensure_ascii=False)
            summaries[qid].setdefault(fingerprint, []).append(directory.name)
        for file in sorted((directory / "logos").glob("*.png")):
            if not re.fullmatch(r"Q[1-9]\d*", file.stem):
                raise ValueError(f"Invalid logo name: {file.name}")
            data = file.read_bytes()
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"Invalid PNG signature: {file}")
            logos[file.stem].setdefault(hashlib.sha256(data).hexdigest(), []).append(directory.name)

    shared_images = defaultdict(list)
    for qid, images in logos.items():
        for digest in images:
            shared_images[digest].append(qid)
    return {
        "summary_overlap": sum(sum(map(len, rows.values())) - len(rows) for rows in summaries.values()),
        "logo_overlap": sum(sum(map(len, rows.values())) - len(rows) for rows in logos.values()),
        "summaries": {
            qid: {"status": "conflict" if len(rows) > 1 else "editorial_review",
                  "versions": [{"record": json.loads(row), "artifacts": files}
                               for row, files in sorted(rows.items())]}
            for qid, rows in sorted(summaries.items())
        },
        "logos": {
            qid: {"status": "conflict" if len(rows) > 1 else "rights_review", "versions": rows}
            for qid, rows in sorted(logos.items())
        },
        "shared_image_hashes": {digest: sorted(qids) for digest, qids in shared_images.items()
                                if len(qids) > 1},
        "reported_costs": costs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if len({directory.name for directory in args.artifacts}) != len(args.artifacts):
        parser.error("Use a distinct directory name for each artifact")
    result = review(args.artifacts)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2, sort_keys=True)
        file.write("\n")


if __name__ == "__main__":
    main()

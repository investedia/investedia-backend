"""Offline catalog capacity evidence from committed saved rows. Never writes site data."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

def measure(checkout, copies=2):
    if copies not in (1, 2):
        raise ValueError("Only baseline and double-size rehearsals are supported")
    checkout = checkout.resolve()
    raw = subprocess.check_output(["git", "-c", "safe.directory=" + str(checkout),
                                   "-C", str(checkout), "show",
                                   "HEAD:assets/globe/library-index/all.json"])
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing real committed catalog")
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Duplicate saved catalog IDs")
    digest = hashlib.sha256(raw).hexdigest()
    encoded_bytes = 2
    for copy in range(copies):
        for row in rows:
            value = dict(row)
            if copy:
                value["id"] = "synthetic-capacity-test-" + str(copy) + "-" + row["id"]
            encoded_bytes += len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
    encoded_bytes -= 1
    total = len(rows) * copies
    return {"source_sha256": digest, "saved_rows": len(rows), "test_rows": total,
            "synthetic_rows": total - len(rows), "serialized_bytes": encoded_bytes,
            "pages": (total + 23) // 24,
            "current_row_limit": 100000, "current_page_limit": 4167,
            "current_file_limit": 32 * 1024 * 1024,
            "fits_current_limits": total <= 100000 and (total + 23) // 24 <= 4167
                                  and encoded_bytes <= 32 * 1024 * 1024}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frontend", type=Path)
    parser.add_argument("--copies", type=int, default=2, choices=(1, 2))
    args = parser.parse_args()
    print(json.dumps(measure(args.frontend, args.copies), sort_keys=True))

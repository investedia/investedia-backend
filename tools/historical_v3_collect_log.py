"""Rebuild a historical-v3 run's results.jsonl.gz from its job log and ingest the drafts (8 Dec 2026).

The workflow prints the results file as `V3LOG <name> <i>/<n> <sha256> <base64>` lines (commit 543cd28b) because
the reviewing session cannot reach the artifact store. This tool fetches the log with `gh api`, reassembles and
verifies the SHA-256, writes the drafts (event_id, headline, paragraphs) for the packet, then runs
historical_v3_produce `screen` and `ingest` (writer azure, model gpt-4.1-nano). Ingest re-applies the current
machine checks; failing drafts fall back to the deterministic article. Nothing publishes.

    python tools/historical_v3_collect_log.py <packet> <run_id>
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_produce as produce  # noqa: E402

REPO = "repos/investedia/investedia-backend"


def gh(path):
    return subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout


def main(packet, run_id):
    jobs = json.loads(gh(f"{REPO}/actions/runs/{run_id}/jobs"))["jobs"]
    job = next(j for j in jobs if j["name"] == "historical-v3")
    log = gh(f"{REPO}/actions/jobs/{job['id']}/logs")
    parts, digest = {}, None
    for m in re.finditer(r"V3LOG results\.jsonl\.gz (\d+)/(\d+) ([0-9a-f]{64}) (\S+)", log):
        parts[int(m.group(1))] = m.group(4)
        total, digest = int(m.group(2)), m.group(3)
    if not parts or len(parts) != total:
        raise SystemExit(f"{packet}: full results not in the log ({len(parts)} parts)")
    raw = base64.b64decode("".join(parts[i] for i in range(1, total + 1)))
    if hashlib.sha256(raw).hexdigest() != digest:
        raise SystemExit(f"{packet}: SHA-256 mismatch")
    results = [json.loads(x) for x in gzip.decompress(raw).decode().splitlines() if x.strip()]
    drafts = [{"event_id": r["event_id"], "headline": r["draft"]["headline"], "paragraphs": r["draft"]["paragraphs"],
               "run": run_id} for r in results if isinstance(r.get("draft"), dict)]
    out = ROOT / f"data/historical/v3/drafts/{packet}.run{run_id}.jsonl"
    out.write_text("".join(json.dumps(d, sort_keys=True) + "\n" for d in drafts))
    produce.screen(packet)
    produce.ingest(packet, str(out), writer="azure", model="gpt-4.1-nano")
    out.unlink()


if __name__ == "__main__":
    main(*sys.argv[1:3])

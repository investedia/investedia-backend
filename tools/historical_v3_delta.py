"""Incremental export of v3 historical articles for Release 2 (no full rebuild).

    python tools/historical_v3_delta.py BASE_COMMIT OUT_DIR [--name NAME]

Compares data/historical/v3/articles/*.jsonl.gz at BASE_COMMIT with the working tree and writes:
  OUT_DIR/added.jsonl.gz     articles that are new since BASE_COMMIT
  OUT_DIR/changed.jsonl.gz   articles whose content changed (full new record)
  OUT_DIR/removed.json       ids no longer produced (evidence dropped or record withdrawn)
  OUT_DIR/manifest.json      counts, audit status, sha256 of each file, base and head commits
Every exported record keeps published=false and editorial_status awaiting_owner_approval.
"verified" means the record passes historical_v3_audit (Claude-written, reviewer-accepted, zero/percent
and licence checks); rule-built records are exported but marked verified=false.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = "data/historical/v3/articles"
sys.path.insert(0, str(ROOT / "tools"))
from historical_v3_audit import audit_record  # noqa: E402


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def load_at(commit):
    out = {}
    for name in git("ls-tree", "--name-only", f"{commit}:{ART}").decode().split():
        if name.endswith(".jsonl.gz"):
            for line in gzip.open(io.BytesIO(git("show", f"{commit}:{ART}/{name}")), "rt"):
                rec = json.loads(line)
                out[rec["id"]] = rec
    return out


def load_now():
    out, packets = {}, {}
    for path in sorted((ROOT / ART).glob("*.jsonl.gz")):
        packet = path.name.replace(".jsonl.gz", "")
        evidence = {json.loads(l)["id"]: json.loads(l) for l in gzip.open(ROOT / "data/historical/v3/packets" / path.name, "rt")}
        for line in gzip.open(path, "rt"):
            rec = json.loads(line)
            out[rec["id"]] = rec
            packets[rec["id"]] = (packet, evidence.get(rec["id"]))
    return out, packets


def digest(rec):
    # rights.no_paywall is now always true at the source; Release 2 already sets it in its copy,
    # so a change to that flag alone is not sent as a changed article
    rec = dict(rec, rights={k: v for k, v in rec.get("rights", {}).items() if k != "no_paywall"})
    return hashlib.sha256(json.dumps(rec, sort_keys=True).encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    args = ap.parse_args()
    base = load_at(args.base)
    now, packets = load_now()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    added, changed = [], []
    for rid, rec in sorted(now.items()):
        packet, evidence = packets[rid]
        reasons = audit_record(evidence, rec) if evidence else ["missing evidence"]
        rec = dict(rec, verified=not reasons, audit_reasons=reasons, packet=packet,
                   review_flags=(evidence or {}).get("review_flags", []), published=False)
        if rid not in base:
            added.append(rec)
        elif digest(base[rid]) != digest(now[rid]):
            changed.append(rec)
    removed = sorted(set(base) - set(now))
    files = {}
    for name, rows in (("added", added), ("changed", changed)):
        path = out / f"{name}.jsonl.gz"
        with gzip.GzipFile(path, "wb", mtime=0) as fh:
            for r in rows:
                fh.write((json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n").encode())
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / "removed.json").write_text(json.dumps(removed, indent=0) + "\n")
    files["removed.json"] = hashlib.sha256((out / "removed.json").read_bytes()).hexdigest()
    head = git("rev-parse", "HEAD").decode().strip()
    manifest = {
        "schema": "investedia.history-delta/v1", "published": False,
        "source": "investedia-backend claude/intelligent-maxwell-olydby data/historical/v3/articles",
        "base_commit": git("rev-parse", args.base).decode().strip(), "head_commit": head,
        "note": "head_commit is the last commit before this export; the exported files reflect the working tree "
                "committed immediately after it",
        "counts": {"added": len(added), "changed": len(changed), "removed": len(removed),
                   "added_verified": sum(r["verified"] for r in added),
                   "changed_verified": sum(r["verified"] for r in changed),
                   "total_now": len(now), "verified_now": None},
        "changed_fields": dict(Counter(k for r in changed for k in r if k in base.get(r["id"], {})
                                       and k != "rights" and base[r["id"]][k] != now[r["id"]].get(k))),
        "by_region_added": dict(Counter(r["location"]["region"] for r in added)),
        "files_sha256": files,
        "rules": "verified = Claude-written, independent reviewer accepted, machine checks, zero/missing, "
                 "percentage recomputation and licence checks passed (tools/historical_v3_audit.py)",
    }
    audit = json.loads((ROOT / "data/historical/v3/audit.json").read_text())
    manifest["counts"]["verified_now"] = audit["final_articles"]
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(json.dumps(manifest["counts"], indent=1))
    print(json.dumps(manifest["changed_fields"]))


if __name__ == "__main__":
    main()

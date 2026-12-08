"""Exact eligible-event count for the authoritative Azure queue (read-only; writes data/historical/v3/QUEUE-ELIGIBLE.json).

Excludes, in order: event already a verified/pending article, licence-held series cited (historical_v3_audit.LICENCE_HOLD),
confidence=review, an event marked held, duplicate event_id or dedup key across the whole queue (first occurrence kept,
2016-2026 segments first), and the explicit exclude lists in AZURE-QUEUE.json.
"""
import collections
import gzip
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from historical_v3_audit import LICENCE_HOLD  # noqa: E402

V3 = ROOT / "data/historical/v3"
CODEX = "origin/codex/azure-historical-expansion"


def git_jsonl(ref, path):
    raw = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, cwd=ROOT).stdout
    return [json.loads(x) for x in gzip.decompress(raw).decode().splitlines() if x.strip()] if raw else []


def local_jsonl(path):
    return [json.loads(x) for x in gzip.open(path, "rt") if x.strip()]


def series(rec):
    out = set()
    for s in rec.get("sources", []):
        for m in re.finditer(r"\(([A-Z][A-Z0-9_.]+)\)", s.get("name", "") + " " + s.get("url", "")):
            out.add(m.group(1))
        for code in LICENCE_HOLD:
            if code in s.get("url", "") or code in s.get("name", ""):
                out.add(code)
    return out


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = {s["name"]: s for s in q["segments"]}
    # only articles that pass the audit count as done; failing/stale placeholders are exactly what rewrites replace
    audit = json.loads((V3 / "audit.json").read_text())
    failing = set(audit["failures"]) | set(json.loads((V3 / "stale-drafts.json").read_text()))
    done = set()
    for p in (V3 / "articles").glob("*.jsonl.gz"):
        done |= {r.get("draft_id") for r in local_jsonl(p)} - failing
    # segments in priority order: 2016-2026 first
    plan = []
    for name in ("backfill16-2016-2026",):
        for p, _ in sorted(seg[name]["packets"].items()):
            plan += [(name, p, r) for r in local_jsonl(V3 / f"packets/{p}.jsonl.gz")]
    excl = set(seg["azure-codex-rewrites"].get("exclude_event_ids", []))
    for name in ("azure-codex-rewrites", "azure-codex-15000"):
        for p, _ in sorted(seg[name]["packets"].items()):
            plan += [(name, p, r) for r in git_jsonl(CODEX, f"data/historical/v3/packets/{p}.jsonl.gz")]
    plan += [("energy2-markets", "unpacked", r) for r in local_jsonl(ROOT / seg["energy2-markets"]["file"])]
    seen_id, seen_key, kept = {}, {}, []
    drops = collections.Counter()
    held_series = collections.Counter()
    for name, packet, r in plan:
        eid, why = r["event_id"], None
        hs = sorted(series(r) & set(LICENCE_HOLD))
        if eid in excl:
            why = "excluded: already verified (queue list)"
        elif eid in done:
            why = "already a verified article"
        elif hs:
            why = "licence hold"
            for h in hs:
                held_series[h] += 1
        elif r.get("licence_hold"):
            why = "licence hold (record)"
        elif r.get("confidence") == "review":
            why = "editorial review"
        elif eid in seen_id:
            why = f"duplicate event_id of {seen_id[eid]}"
        else:
            keys = [k for k in r.get("dedup_keys", []) if k]
            hit = next((k for k in keys if k in seen_key), None)
            if hit:
                why = f"duplicate dedup key of {seen_key[hit]}"
        if why:
            drops[(name, why.split(" of ")[0])] += 1
            continue
        seen_id[eid] = name
        for k in r.get("dedup_keys", []):
            seen_key.setdefault(k, name)
        kept.append((name, packet, r))
    by_seg = collections.Counter(n for n, _, _ in kept)
    by_year = collections.Counter(r.get("date", "")[:4] for _, _, r in kept)
    by_packet = collections.defaultdict(int)
    for n, p, _ in kept:
        by_packet[p] += 1
    out = {"as_of": "2026-12-08", "queued": len(plan), "eligible": len(kept), "eligible_by_segment": by_seg,
           "eligible_2016_2026": sum(v for y, v in by_year.items() if "2016" <= y <= "2026"),
           "eligible_by_year": dict(sorted(by_year.items())),
           "excluded": {f"{a} | {b}": v for (a, b), v in sorted(drops.items())},
           "licence_held_series_in_queue": held_series, "eligible_by_packet": dict(sorted(by_packet.items()))}
    (V3 / "QUEUE-ELIGIBLE.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "eligible_by_packet"}, indent=1))


if __name__ == "__main__":
    main()

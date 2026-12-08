"""Article production for v3 packets without Azure: Claude-written drafts plus
deterministic fallback, with a cross-workstream duplicate screen before every batch.

    python tools/historical_v3_produce.py screen  v3-batch-0001
    python tools/historical_v3_produce.py prompts v3-batch-0001 OUT.jsonl
    python tools/historical_v3_produce.py ingest  v3-batch-0001 [DRAFTS.jsonl]
    python tools/historical_v3_produce.py status

`ingest` refuses to run unless `screen` passed for the same packet against a
registry fetched within the last 6 hours. Each draft line is
{"event_id", "headline", "paragraphs": [{"text", "facts"}]}; drafts go through
the same machine checks as Azure drafts; failures fall back to the
deterministic article. Output: data/historical/v3/articles/<packet>.jsonl.gz
plus data/historical/v3/production-state.json (resumable checkpoint).
Nothing here publishes: every article stays awaiting_owner_approval.
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from historical_v3_common import ROOT, read_jsonl, render_deterministic, to_article, validate, write_jsonl
from historical_v3_generate import check_draft, paragraph_bounds, word_bounds
from historical_v3_registry import event_keys

V3 = ROOT / "data/historical/v3"
STATE = V3 / "production-state.json"
CACHE = V3 / "registry-cache"
DOCS = "investedia/investedia-investedia-docs"
REGISTRIES = [  # (branch, path) of other workstreams' shared registries
    ("claude/loving-allen-bys9s2", "design/historical-evidence/shared/dedup-registry-historical.json"),
]
MAX_AGE = 6 * 3600


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def state():
    return json.loads(STATE.read_text()) if STATE.exists() else {"packets": {}}


def save(st):
    STATE.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n")


def keys_for(rec):
    _, own, related = event_keys(rec)
    return set(own), set(related)


def fetch_registries():
    """Fetch every shared registry through the GitHub API (cached copy kept for audit)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    rows = []
    for branch, path in REGISTRIES:
        out = subprocess.run(["gh", "api", f"repos/{DOCS}/contents/{path}?ref={branch}", "--jq", ".content"],
                             capture_output=True, text=True, timeout=120)
        if out.returncode != 0 or not out.stdout.strip():
            # large files: fall back to the git blob API
            sha = subprocess.run(["gh", "api", f"repos/{DOCS}/contents/{path}?ref={branch}", "--jq", ".sha"],
                                 capture_output=True, text=True, timeout=120).stdout.strip()
            out = subprocess.run(["gh", "api", f"repos/{DOCS}/git/blobs/{sha}", "--jq", ".content"],
                                 capture_output=True, text=True, timeout=300)
        if out.returncode != 0:
            raise SystemExit(f"registry fetch failed for {branch}:{path}: {out.stderr.strip()[:200]}")
        data = json.loads(base64.b64decode(out.stdout))
        (CACHE / Path(path).name).write_text(json.dumps(data))
        rows += data["rows"]
    return rows


def screen(packet):
    st = state()
    other = fetch_registries()
    keys = {k: r["workstream"] for r in other for k in r["keys"]}
    ids = {r["id"] for r in other} | {r.get("draft_id") for r in other}
    recs = read_jsonl(V3 / "packets" / f"{packet}.jsonl.gz")
    drop, related = [], 0
    for rec in recs:
        own, rel = keys_for(rec)
        if own & set(keys) or rec["id"] in ids or rec["event_id"] in ids:
            drop.append(rec["event_id"])
        related += bool(rel & set(keys))
    entry = st["packets"].setdefault(packet, {})
    entry["screen"] = {"at": now(), "epoch": time.time(), "registry_rows": len(other), "records": len(recs),
                       "duplicates": drop, "related_links": related}
    save(st)
    print(json.dumps({k: v for k, v in entry["screen"].items() if k != "duplicates"} | {"duplicates": len(drop)}))
    return drop


def prompts(packet, out):
    rows = []
    for rec in read_jsonl(V3 / "packets" / f"{packet}.jsonl.gz"):
        lo, hi = word_bounds(rec)
        p0, p1 = paragraph_bounds(rec)
        rows.append({"event_id": rec["event_id"], "date": rec["date"], "precision": rec["date_precision"],
                     "country": rec["location"]["country"], "place": rec["location"]["place"],
                     "theme": rec["theme"], "headline_seed": rec["headline_seed"],
                     "words": [lo, hi], "paragraphs": [p0, p1],
                     "facts": {f["id"]: f["text"] for f in rec["facts"]}})
    write_jsonl(out, rows)
    print(len(rows), out)


def ingest(packet, drafts_path=None, review_path=None, writer="claude", model="claude-max"):
    st = state()
    entry = st["packets"].get(packet, {})
    scr = entry.get("screen")
    if not scr or time.time() - scr["epoch"] > MAX_AGE:
        raise SystemExit("run `screen` first (registry older than 6 h or missing)")
    drafts = {d["event_id"]: d for d in read_jsonl(drafts_path)} if drafts_path else {}
    stale = set(json.loads((V3 / "stale-drafts.json").read_text())) if (V3 / "stale-drafts.json").exists() else set()
    drafts = {k: v for k, v in drafts.items() if k not in stale}  # evidence changed after the draft was written
    if drafts_path:  # keep the drafts with the packet for reproducibility
        write_jsonl(V3 / "drafts" / f"{packet}.jsonl.gz", sorted(drafts.values(), key=lambda d: d["event_id"]))
    review = {r["event_id"]: r for r in read_jsonl(review_path)} if review_path else {}
    if review_path:
        write_jsonl(V3 / "drafts" / f"{packet}.review.jsonl.gz", sorted(review.values(), key=lambda r: r["event_id"]))
    articles, reasons_all = [], Counter()
    counts = Counter()
    excl_path = V3 / "backfill16/EXPORT-EXCLUSIONS.json"   # owner exclusions (Unified Library, 8 Dec 2026)
    excluded = set()
    if excl_path.exists():
        data = json.loads(excl_path.read_text())
        excluded = {e["event_id"] if isinstance(e, dict) else e for e in data.get("events", data.get("exclusions", []))}
    for rec in read_jsonl(V3 / "packets" / f"{packet}.jsonl.gz"):
        if rec["event_id"] in excluded:
            counts["excluded_by_owner"] += 1
            continue
        if rec["event_id"] in scr["duplicates"]:
            counts["skipped_duplicate"] += 1
            continue
        try:
            validate(rec)
        except ValueError:
            counts["invalid_record"] += 1
            continue
        draft = drafts.get(rec["event_id"])
        reasons = check_draft(rec, draft) if draft else ["no_draft"]
        verdict = review.get(rec["event_id"], {})
        if not reasons and verdict.get("verdict") == "reject":
            reasons = ["editorial_review:" + verdict.get("reason", "")[:60]]
            counts["review_rejected"] += 1
        if not reasons:
            art = to_article(rec, draft["headline"].strip(), [p["text"].strip() for p in draft["paragraphs"]],
                             writer=writer, model=model,
                             fact_citations=[sorted(set(p["facts"])) for p in draft["paragraphs"]])
            counts["claude_accepted"] += 1
        else:
            art = render_deterministic(rec)
            counts["deterministic"] += 1
            reasons_all.update(r.split(":")[0] for r in reasons)
        art["review"] = {"machine_checks": "pass" if not reasons else "fallback", "reasons": reasons}
        articles.append(art)
    write_jsonl(V3 / "articles" / f"{packet}.jsonl.gz", articles)
    entry.update({"ingested_at": now(), "articles": len(articles), "counts": dict(counts),
                  "fallback_reasons": dict(reasons_all.most_common(12)), "editorial_review": {"reviewed": len(review),
                  "rejected": sum(v.get("verdict") == "reject" for v in review.values())} if review else None})
    st["packets"][packet] = entry
    st["total_articles"] = sum(p.get("articles", 0) for p in st["packets"].values())
    save(st)
    print(json.dumps({"packet": packet, **dict(counts), "total": st["total_articles"]}))


def check(packet, drafts_path):
    """Writer self-check: print the rejection reasons for every draft (no state change)."""
    drafts = {d["event_id"]: d for d in read_jsonl(drafts_path)}
    bad = 0
    for rec in read_jsonl(V3 / "packets" / f"{packet}.jsonl.gz"):
        reasons = check_draft(rec, drafts.get(rec["event_id"])) if rec["event_id"] in drafts else ["no_draft"]
        if reasons:
            bad += 1
            print(rec["event_id"], reasons)
    print(f"{bad} failing of {len(drafts)} drafts")


def status():
    st = state()
    agg = Counter()
    for p in st["packets"].values():
        agg.update(p.get("counts", {}))
    print(json.dumps({"packets_done": sum("articles" in p for p in st["packets"].values()),
                      "total_articles": st.get("total_articles", 0), **agg}, indent=1))


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:]
    {"check": check, "screen": screen, "prompts": prompts, "ingest": ingest, "status": status}[cmd](*rest)

"""Parent/subsidiary near-duplicates in the backfill16 queue (owner approval, 8 Dec 2026).

A parent and its consolidated subsidiary (or the two parties to one completed deal) can file the same event with
the SEC under different CIKs, which would give two near-identical articles: Zayo Group LLC / Zayo Group Holdings,
NCL Corp / Norwegian Cruise Line Holdings, ONEOK Inc / ONEOK Partners, Exelon / Pepco Holdings LLC.
historical_v3_dupcheck.same_event_groups finds them (identical event facts once each filer's names are removed;
details in its docstring). Distinct subsidiaries' own events, with different figures or counterparty, are never
grouped.

Per group, one record is kept (the representative):
  1. a member already held as a duplicate of an existing article (the event already exists), else
  2. a member that can still be generated (packet, editorial-review, sec-original-review), preferring the listed
     parent (historical_v3_dupcheck.parent_score), then the generation packets, else
  3. any member.
Every other member that could still be generated moves, unchanged except for a `parent_subsidiary` note, to
  holds/parent-subsidiary-duplicates.jsonl.gz   ('same' groups; kept, never deleted, names the kept record)
'possible' groups (one rounded figure in common, names unrelated, e.g. Noble Corp and Denbury on 31 July 2020)
move nothing: both events stay where they are and are listed in parent-subsidiary-report.json for an editor.
Changed packets are rewritten with historical_v3_plan.write_packet (new SHA-256, estimate; same review note).
Records already held elsewhere stay where they are. No network, no models. Idempotent.
"""
from __future__ import annotations

import gzip
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_dupcheck as D  # noqa: E402
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
HOLDS = V3 / "backfill16/holds"
SAME, REVIEW = "parent-subsidiary-duplicates", "parent-subsidiary-review"
EXISTING = {"duplicates-to-confirm", "duplicates-recheck"}          # the event already has an article
GENERATABLE = {"editorial-review", "sec-original-review"}           # could still be generated after review
# Packets already generated (Azure session, 8 Dec 2026): their records never move and are kept first, so a
# generated article is never orphaned and a packet that ran is never rewritten.
GENERATED = {"v3-batch-0300", "v3-batch-0301", "v3-batch-0302", "v3-batch-0303"}


def rows_of(p):
    return [json.loads(x) for x in gzip.open(p, "rt")] if p.exists() else []


def write(p, rows):
    with gzip.open(p, "wt") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    where, rows_by = {}, {}
    for name in sorted(seg["packets"]):
        rows_by[name] = rows_of(V3 / f"packets/{name}.jsonl.gz")
        for r in rows_by[name]:
            where[r["event_id"]] = name
    for p in sorted(HOLDS.glob("*.jsonl.gz")):
        key = p.name[:-len(".jsonl.gz")]
        rows_by[key] = rows_of(p)
        for r in rows_by[key]:
            where[r["event_id"]] = key
    records = [r for rows in rows_by.values() for r in rows]
    by_id = {r["event_id"]: r for r in records}

    def origin(r):
        return r.get("parent_subsidiary", {}).get("from") or where[r["event_id"]]

    def rank(r):
        o = origin(r)
        tier = 4 if o in GENERATED else 3 if o in EXISTING else 2 if (o.startswith("v3-batch-") or o in GENERATABLE) else 1
        return (tier, D.parent_score(r), o.startswith("v3-batch-"), [-ord(c) for c in r["event_id"]])

    moves, stats, groups_out = {}, Counter(), []
    for strength, group in D.same_event_groups(records):
        group = [by_id[r["event_id"]] for r in group]
        keep = max(group, key=rank)
        target = SAME if strength == "same" else REVIEW
        stats[f"groups {strength}"] += 1
        members = []
        for r in group:
            loc, org = where[r["event_id"]], origin(r)
            movable = (org.startswith("v3-batch-") or org in GENERATABLE) and org not in GENERATED
            if r is keep or not movable or strength == "possible":
                members.append({"event_id": r["event_id"], "file": loc, "action": "kept" if r is keep and strength == "same" else
                                "flagged for an editor (not moved)" if strength == "possible" else "unchanged"})
                continue
            moves[r["event_id"]] = (target, {
                "rule": "parent/subsidiary same underlying event (owner, 8 Dec 2026)" if strength == "same"
                        else "possible parent/subsidiary duplicate: one rounded figure in common, names unrelated",
                "strength": strength, "kept": keep["event_id"], "kept_file": where[keep["event_id"]],
                "kept_name": (keep.get("entity") or {}).get("name_at_filing") or (keep.get("entity") or {}).get("name"),
                "from": org})
            members.append({"event_id": r["event_id"], "file": loc, "action": f"held in {target}"})
        groups_out.append({"strength": strength, "members": members,
                           "event_text": D.event_text(group[0])[:200]})

    # Apply: remove moved records from their current file, add them (annotated) to the target hold file.
    new_rows = {k: [] for k in rows_by}
    new_rows.setdefault(SAME, [])
    for key, rows in rows_by.items():
        for r in rows:
            mv = moves.get(r["event_id"])
            if mv and mv[0] != key:
                r = dict(r, parent_subsidiary=mv[1])
                if key.startswith("v3-batch-"):
                    r["status"] = "held"
                new_rows[mv[0]].append(r)
                stats[f"moved {key.split('-0')[0] if key.startswith('v3-batch-') else key} -> {mv[0]}"] += 1
            else:
                new_rows[key].append(r)
    changed_packets = []
    for key, rows in new_rows.items():
        if key.startswith("v3-batch-"):
            if [r["event_id"] for r in rows] != [r["event_id"] for r in rows_by[key]]:
                note = json.loads((V3 / f"packets/{key}.review.json").read_text())["review"]
                plan.write_packet(key, rows, note)
                changed_packets.append(key)
            seg["packets"][key] = len(rows)
        elif [r["event_id"] for r in rows] != [r["event_id"] for r in rows_by.get(key, [])] or key == SAME:
            write(HOLDS / f"{key}.jsonl.gz", sorted(rows, key=lambda r: (r["date"], r["event_id"])))
    seg["events"] = sum(seg["packets"].values())
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))

    idx_path = HOLDS / "index.json"
    idx = json.loads(idx_path.read_text())
    h8 = idx.setdefault("holds_8dec", {"files": {}})
    for key in rows_by:
        if key in h8["files"]:
            h8["files"][key] = len(new_rows[key])
    h8["files"][SAME] = len(new_rows[SAME])
    h8["total"] = sum(h8["files"].values())
    h8["parent_subsidiary_note"] = (
        "8 Dec 2026 (owner approval): parent/subsidiary filings of the same underlying event "
        "(tools/backfill16_parent_subsidiary.py). One record per event stays; the others are held in "
        f"{SAME} (same event), kept, never deleted. Possible pairs (one rounded figure in common, names unrelated) "
        "are only listed in backfill16/parent-subsidiary-report.json for an editor; nothing moved.")
    for st, key in (("editorial_review", "editorial-review"),):
        idx["holds"][st] = len(new_rows[key])
    idx["generation_ready"]["events"] = seg["events"]
    idx_path.write_text(json.dumps(idx, indent=1, ensure_ascii=False))
    report = {"schema": "investedia.backfill16-parent-subsidiary/v1", "stats": dict(stats),
              "changed_packets": changed_packets, "groups": groups_out}
    (V3 / "backfill16/parent-subsidiary-report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print(json.dumps({"stats": dict(stats), "changed_packets": changed_packets,
                      "generation_ready": seg["events"]}, indent=1))


if __name__ == "__main__":
    main()

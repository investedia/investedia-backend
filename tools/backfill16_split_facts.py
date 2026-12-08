"""Split single-fact backfill16 records into facts that each come from the same verified source record (8 Dec 2026).

Prompt historical-v3.3 needs at least two paragraphs, F1 in the first and 70% of facts used, so a one-fact record
can only fail or be padded. Rules agreed with the unified library session:
* only fields already in the record's own source (the same 8-K accession and EDGAR submissions entry; the same
  Federal Register document); never inferred or padded facts;
* a record that cannot yield a second verifiable fact stays single, is flagged, and moves out of the packets into
  backfill16/holds/single-fact.jsonl.gz (kept, never deleted).
Deterministic; no network, no models. Also sets status="eligible" on packet events (never on hold files).
"""
from __future__ import annotations

import collections
import gzip
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_common as common  # noqa: E402

V3 = ROOT / "data/historical/v3"
STATS = collections.Counter()
ITEM_NAMES = {"2.01": "Completion of Acquisition or Disposition of Assets", "1.03": "Bankruptcy or Receivership"}
RE_8K = re.compile(r"^In a Form 8-K filed with the SEC on (?P<day>[^,]+), (?P<name>.+?) reported under Item "
                   r"(?P<item>\d\.\d\d) that it had (?P<what>.+)$")
RE_BK = re.compile(r"^(?P<name>.+?) reported under Item 1\.03 \(Bankruptcy or Receivership\) of a Form 8-K filed with "
                   r"the SEC on (?P<day>.+?) that it had (?P<what>.+)$")
RE_FR = re.compile(r'^(?P<who>.+?) published the (?P<kind>[a-z ]+?) "(?P<title>.+)" in the Federal Register on '
                   r"(?P<day>.+?) \(document (?P<num>[^)]+)\)\.$")


def accession(rec):
    m = re.search(r"accession (\d{10}-\d\d-\d{6})", rec["sources"][0]["name"])
    return m.group(1) if m else None


def split(rec):
    """New fact list, or None if no second verifiable fact exists."""
    text = rec["facts"][0]["text"]
    sid = rec["facts"][0]["source"]
    ent = rec.get("entity") or {}
    if rec.get("source_key") == "sec":
        m = RE_8K.match(text) or RE_BK.match(text)
        if not m:
            return None
        item = m.groupdict().get("item") or "1.03"
        acc = accession(rec)
        what = m.group("what").rstrip(".")
        facts = [common.fact("F1", f"{m.group('name')} reported that it had {what}.", sid),
                 common.fact("F2", f"The company disclosed this under Item {item} ({ITEM_NAMES.get(item, 'of Form 8-K')})"
                                   f" of a Form 8-K filed with the SEC on {m.group('day')}"
                                   + (f" (accession {acc})." if acc else "."), sid, "context")]
        if ent.get("sic_description") and ent.get("sic"):
            facts.append(common.fact("F3", f"EDGAR lists {m.group('name')} under standard industrial classification "
                                           f"{ent['sic']}, {ent['sic_description']}.", sid, "context"))
        return facts
    if rec.get("source_key") == "fedreg":
        m = RE_FR.match(text)
        fr = rec.get("fedreg") or {}
        if not m:
            return None
        extra = []
        if fr.get("executive_order_number"):
            extra.append(f"It was issued as Executive Order {fr['executive_order_number']}")
        if fr.get("effective_on"):
            extra.append(f"it took effect on {common.human_date(fr['effective_on'])}")
        facts = [common.fact("F1", f'{m.group("who")} published the {m.group("kind")} "{m.group("title")}" in the '
                                   f"Federal Register on {m.group('day')}.", sid)]
        second = f"The Federal Register document number is {m.group('num')}"
        if extra:
            second += "; " + "; ".join(e[0].lower() + e[1:] for e in extra)
        facts.append(common.fact("F2", second + ".", sid, "context"))
        agencies = [a for a in fr.get("agencies") or [] if a]
        if len(agencies) > 1:
            facts.append(common.fact("F3", "The agencies named on the document were " + ", ".join(agencies) + ".",
                                     sid, "context"))
        return facts
    return None


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    held = []
    for packet in sorted(seg["packets"]):
        path = V3 / f"packets/{packet}.jsonl.gz"
        rows = [json.loads(x) for x in gzip.open(path, "rt")]
        out = []
        for r in rows:
            fr = r.get("fedreg") or {}
            if r.get("source_key") == "fedreg" and (
                    (fr.get("document_number") or "").startswith(("C1-", "C2-", "R1-", "R2-"))
                    or re.search(r"technical amendment|correction", fr.get("title") or "", re.I)):
                STATS["held: Federal Register correction/reprint/technical amendment"] += 1
                held.append(dict(r, hold_reason="Federal Register correction, reprint or technical amendment, "
                                                "not the original action; editorial review"))
                continue
            if len(r["facts"]) == 1:
                facts = split(r)
                if facts and len(facts) >= 2:
                    r = dict(r, facts=facts, facts_split="same-source split, 8 Dec 2026")
                    STATS[f"split:{r['event_type']}"] += 1
                else:
                    STATS[f"single-fact held:{r['event_type']}"] += 1
                    held.append(dict(r, hold_reason="single verifiable fact; historical-v3.3 needs >= 2", single_fact=True))
                    continue
            r["status"] = "eligible"
            out.append(r)
        with gzip.open(path, "wt") as f:
            for r in out:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        seg["packets"][packet] = len(out)
    p = V3 / "backfill16/holds/single-fact.jsonl.gz"
    prev = [json.loads(x) for x in gzip.open(p, "rt")] if p.exists() else []
    with gzip.open(p, "wt") as f:
        for r in prev + held:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    seg["events"] = sum(seg["packets"].values())
    (V3 / "AZURE-QUEUE.json").write_text(json.dumps(q, indent=1))
    print(json.dumps(dict(sorted(STATS.items())), indent=1), "packet events now", seg["events"])


if __name__ == "__main__":
    main()

"""Normalise EDGAR all-capitals words in backfill16 SEC company names (8 Dec 2026).

EDGAR stores many names in capitals ("MULTI COLOR Corp", "KEMPER Corp"); the package gate rejects them. In packets
not yet generated (and not in flight), each all-capitals word of 4+ letters in entity.name_at_filing (or name) is
title-cased unless it is a brand or acronym written in capitals (KEEP). Every exact occurrence of the old name in
facts and headline_seed is replaced. Deterministic; no network, no models. Packets already generated are untouched.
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
import historical_v3_plan as plan  # noqa: E402

V3 = ROOT / "data/historical/v3"
KEEP = {"EPAM", "FTAI", "REIT", "SS&C", "MUFG", "XPLR", "YETI", "CBIZ", "MACOM", "ASGN", "AGNT", "AZEK", "PACS",
        "PROG", "ARKO", "JOYY", "CURO", "PG&E", "NICE", "ZEEKR", "JELD-WEN", "CONMED", "ACCO", "CONSOL", "OUTFRONT",
        "SITE", "SMART", "INNOVATE", "BILL", "PENN", "AECOM", "NVIDIA", "JOANN", "AT&T"}
SPECIAL = {"KOHLS": "Kohl's"}
STATS = collections.Counter()


def fix_case(name):
    def word(m):
        w = m.group(0)
        if w in KEEP:
            return w
        return SPECIAL.get(w) or "-".join(p.capitalize() for p in w.split("-"))
    return re.sub(r"\b[A-Z][A-Z&\-]{3,}\b", word, name)


def main(skip):
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    for name in sorted(seg["packets"]):
        if name in skip:
            continue
        rows = [json.loads(x) for x in gzip.open(V3 / f"packets/{name}.jsonl.gz", "rt")]
        out = []
        for r in rows:
            if r.get("source_key") == "sec":
                old = r["entity"].get("name_at_filing") or r["entity"]["name"]
                new = fix_case(old)
                if new != old:
                    r = json.loads(json.dumps(r).replace(old, new))
                    r["entity"]["name_at_filing"] = new
                    STATS["recased"] += 1
            out.append(r)
        if out != rows:
            note = json.loads((V3 / f"packets/{name}.review.json").read_text())["review"]
            plan.write_packet(name, out, note)
    print(json.dumps(dict(STATS)))


if __name__ == "__main__":
    main(set(sys.argv[1:]))

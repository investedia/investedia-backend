"""Use the company name in force on the filing date for backfill16 SEC records (8 Dec 2026).

Problem fixed: the SEC adapter named each company by its CURRENT EDGAR name, so a 2016 filing by
Chesapeake Energy read "Expand Energy" (renamed 2024). EDGAR submissions list formerNames with from/to dates.

Per SEC record in the generation packets AND the hold files:
* entity.name_at_filing = the EDGAR name whose period covers the filing date (current name if none);
* entity.former_names = every EDGAR name, for duplicate matching; entity.name keeps the current name;
* where the name differs, every exact occurrence of the old display name in facts and headline_seed is replaced.
Also rewords the annual-results percentage fact so it names its subject ("Revenue was 39.5% lower ...")
instead of "That was ...", which became ambiguous when the model reordered sentences.
Deterministic; network only to data.sec.gov; no models. Writes a rename list to backfill16/NAME-AT-FILING.json.
"""
from __future__ import annotations

import collections
import glob
import gzip
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import backfill16_sec as sec  # noqa: E402

V3 = ROOT / "data/historical/v3"
STATS = collections.Counter()
_names = {}


def display(name):
    """Same formatting as backfill16_sec.Builder.display."""
    name = re.sub(r"\s*/[A-Za-z]{2,3}/?$", "", name).strip()
    if name.isupper():
        name = " ".join(w if len(w) <= 3 and w in {"IBM", "AT&T", "CVS", "HP", "AES", "PPG", "LLC", "USA"}
                        else w.capitalize() for w in name.split())
    name = re.sub(r"\s*/[A-Z]{2}/?$", "", name).strip()
    return re.sub(r"( Inc| Corp| Co)\.? (De|Md|Nv|Ny|Pa|Oh|Tx|Va|New)$", r"\1", name)


def same(a, b):
    """Case- and punctuation-only difference: not a rename. A change of legal form (Inc to LLC,
    Corp to LLC, Co LLC to Corp) IS a rename: the name in force at filing must keep its legal form."""
    k = lambda s: re.sub(r"[^a-z0-9]", "", s.lower().replace("&", "and").replace("corporation", "corp")
                         .replace("company", "co").replace("limited", "ltd").replace("incorporated", "inc"))
    return k(a) == k(b)


def edgar_names(cik):
    if cik not in _names:
        try:
            d, _, _ = sec.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
            _names[cik] = (d.get("name"), [(f["name"], f["from"][:10], f["to"][:10]) for f in d.get("formerNames") or []])
        except Exception:  # noqa: BLE001
            _names[cik] = None
    return _names[cik]


def name_on(cik, day):
    got = edgar_names(cik)
    if not got:
        return None, []
    current, former = got
    for name, start, end in former:
        if start <= day <= end:
            return display(name), [display(n) for n, _, _ in former]
    return display(current), [display(n) for n, _, _ in former]


def fix(rec, renames):
    ent = rec["entity"]
    if ent.get("name_at_filing") and ent["name_at_filing"] != ent["name"]:
        return rec   # already renamed by name; only the unchanged ones are re-checked for legal form
    at, former = name_on(int(ent["cik"]), rec["date"])
    if not at:
        STATS["edgar unavailable (name kept)"] += 1
        at = ent["name"]
    rec = json.loads(json.dumps(rec))
    old = ent["name"]
    rec["entity"]["name_at_filing"] = at
    rec["entity"]["former_names"] = [n for n in former if n != old]
    if same(at, old):
        at = rec["entity"]["name_at_filing"] = old
    else:
        STATS["renamed"] += 1
        renames.append({"event_id": rec["event_id"], "cik": ent["cik"], "date": rec["date"], "current": old, "at_filing": at})
        for f in rec["facts"]:
            f["text"] = f["text"].replace(old, at)
        rec["headline_seed"] = rec["headline_seed"].replace(old, at)
        if any(old in f["text"] for f in rec["facts"]):
            STATS["old name still in facts"] += 1
    if rec["event_type"] in ("revenue-surge", "revenue-slump") and len(rec["facts"]) > 1 \
            and rec["facts"][1]["text"].startswith("That was "):
        rec["facts"][1]["text"] = "Revenue was " + rec["facts"][1]["text"][len("That was "):]
        STATS["percentage fact reworded"] += 1
    return rec


def main():
    q = json.loads((V3 / "AZURE-QUEUE.json").read_text())
    seg = next(s for s in q["segments"] if s["name"] == "backfill16-2016-2026")
    done = set(sys.argv[1:])   # packets already generated: never rewritten
    files = [V3 / f"packets/{p}.jsonl.gz" for p in sorted(seg["packets"]) if p not in done] + \
        sorted(Path(p) for p in glob.glob(str(V3 / "backfill16/holds/*.jsonl.gz")))
    renames = []
    for path in files:
        rows = [json.loads(x) for x in gzip.open(path, "rt")]
        out = [fix(r, renames) if r.get("source_key") == "sec" else r for r in rows]
        if out != rows:
            with gzip.open(path, "wt") as f:
                for r in out:
                    f.write(json.dumps(r, sort_keys=True) + "\n")
        print(path.name, dict(STATS), flush=True)
    out = V3 / "backfill16/NAME-AT-FILING.json"
    prev = json.loads(out.read_text()) if out.exists() else {"renames": []}
    seen = {r["event_id"] for r in renames}
    out.write_text(json.dumps({"generated": "2026-12-08", "stats": dict(STATS),
                               "renames": [r for r in prev["renames"] if r["event_id"] not in seen] + renames}, indent=1))


if __name__ == "__main__":
    main()

"""Write this workstream's shared dedup registry (schema investedia.history-dedup/v1)
and screen it against another workstream's registry.

    python tools/historical_v3_registry.py OUT.json [--against OTHER.json]

Keys: commodity-episode|<asset>|YYYY-MM and economic-stress|<ISO2>|YYYY. Monthly
Pink Sheet episodes also carry the related annual key used by the Historical
Intelligence registry (commodity-prices|cmo-<asset>|YYYY) under "related", so
either side can link the two articles instead of treating them as duplicates.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from historical_v3_common import ROOT, read_jsonl

CMO = {"aluminium": "aluminum", "aus-coal": "coal-australian", "brent": "crude-oil-brent", "coffee": "coffee-arabica",
       "dubai-crude": "crude-oil-dubai", "eu-gas": "natural-gas-europe", "henry-hub": "natural-gas-us",
       "jp-lng": "liquefied-natural-gas-japan", "phosphate": "phosphate-rock", "rice": "rice-thai-5",
       "rice-vn": "rice-viet-namese-5", "robusta": "coffee-robusta", "rubber": "rubber-tsr20",
       "shrimp": "shrimps-mexican", "sugar": "sugar-world", "tea": "tea-avg-3-auctions", "tea-kolkata": None,
       "wheat": "wheat-us-hrw", "wti": "crude-oil-wti"}


def event_keys(rec):
    """(family, own keys, related keys) for a record, derived from its event_id."""
    e = rec["event_id"]
    if e.startswith("pink-"):
        asset, month = e[5:-8], e[-7:]
        cmo = CMO.get(asset, asset)
        return ("commodity-episode", [f"commodity-episode|{asset}|{month}"],
                [f"commodity-prices|cmo-{cmo}|{month[:4]}"] if cmo else [])
    parts = e.split("-")
    iso2, year = parts[-2], parts[-1]
    if e.startswith("wdi-stress-"):
        return "economic-stress", [f"economic-stress|{iso2}|{year}"], []
    if e.startswith("wdi-"):
        family = "-".join(parts[1:-2])
        return family, [f"{family}|{iso2}|{year}"], []
    if e.startswith("eia-"):
        return "energy-shift", [f"energy-shift|{iso2}|{'-'.join(parts[1:-2])}|{year}"], []
    keys = rec.get("dedup_keys") or [f"{e}"]
    return keys[0].split("|")[0], keys, rec.get("related_keys", [])


def rows():
    seen = {}
    for path in sorted((ROOT / "data/historical/v3/packets").glob("*.jsonl.gz")):
        for r in read_jsonl(path):
            if r.get("comparison_only") or r["event_id"].startswith("pr370:"):
                continue  # PR #370's own articles, used only for the writer comparison
            seen.setdefault(r["event_id"], (r, path.name[:-9]))
    for r, batch in seen.values():
        family, keys, related = event_keys(r)
        e = r["event_id"]
        yield {"workstream": "historical-azure", "batch": batch, "id": r["id"], "draft_id": e, "family": family,
               "date": r["date"], "precision": r["date_precision"], "identities": [], "keys": keys,
               "related": related, "published": False}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--against")
    a = p.parse_args()
    out = sorted(rows(), key=lambda r: (r["date"], r["draft_id"]))
    reg = {"schema": "investedia.history-dedup/v1", "workstream": "historical-azure", "count": len(out),
           "rules": "Same key = same event. 'related' keys point to a coarser article on the same subject "
                    "(link, do not drop).", "rows": out}
    Path(a.out).write_text(json.dumps(reg, indent=0) + "\n")
    if a.against:
        other = json.loads(Path(a.against).read_text())["rows"]
        theirs = {k for r in other for k in r["keys"]}
        ids = {r["id"] for r in other}
        print(json.dumps({"rows": len(out), "same_key": sum(bool(set(r["keys"]) & theirs) for r in out),
                          "same_id": sum(r["id"] in ids for r in out),
                          "related_link": sum(bool(set(r["related"]) & theirs) for r in out),
                          "families": Counter(r["family"] for r in out)}))


if __name__ == "__main__":
    main()

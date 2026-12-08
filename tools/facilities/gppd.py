"""WRI Global Power Plant Database v1.3.0 (CC BY 4.0) -> existing power facilities with owner-to-company candidates.

  python3 tools/facilities/gppd.py GPPD_CSV REGISTRY_DIR INVESTEDIA_COMPANIES_WD_JSON OUT_JSON

Source: github.com/wri/global-power-plant-database (README: CSV under CC BY 4.0; not maintained since early 2022). These are
existing plants (facilities), not new projects: never shown as "under development". Coordinates are the database's own.
Owner links: exact normalised-name match inside the same country only, stored as `owner_candidates` with status
"unverified-name-match"; nothing is shown as a confirmed owner until an ID-based check (Wikidata P127/P137 or a registry)
confirms it.
"""
from __future__ import annotations

import collections
import csv
import json
import re
import sys
import unicodedata
from pathlib import Path

SUFFIX = (r"\b(limited|ltd|plc|inc|corp|corporation|co|company|sa|sas|ag|gmbh|spa|nv|bv|ab|asa|oyj|llc|pjsc|ojsc|jsc|bhd|"
          r"berhad|tbk|pt|sae|group|holding|holdings)\b")
NAME_FIX = {"united states of america": "united states", "russia": "russian federation", "south korea": "korea, republic of",
            "democratic republic of the congo": "congo, the democratic republic of the", "syrian arab republic": "syria",
            "czech republic": "czechia", "slovakia": "slovak republic"}


def norm(n: str) -> str:
    n = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(SUFFIX, " ", n)
    return " ".join(n.split())


DIRECT = {"afghanistan": "AF", "myanmar": "MM", "jordan": "JO", "north korea": "KP", "laos": "LA", "fiji": "FJ", "macedonia": "MK",
          "tajikistan": "TJ", "kuwait": "KW", "congo": "CG", "cote divoire": "CI", "kyrgyzstan": "KG", "mongolia": "MN", "lebanon": "LB",
          "turkmenistan": "TM", "yemen": "YE", "french guiana": "GF", "swaziland": "SZ", "bhutan": "BT", "brunei darussalam": "BN",
          "gambia": "GM", "liberia": "LR", "palestine": "PS", "saint lucia": "LC", "western sahara": "EH"}


def country_map(ents: list[dict], inv: list[dict]) -> dict:
    m = dict(DIRECT)
    for c in inv:
        if c.get("c") and c.get("cc"):
            m.setdefault(c["c"].lower(), c["cc"].upper())
    for e in ents:
        if e.get("country"):
            m.setdefault(e["country"].lower(), e["iso2"])
    for a, b in NAME_FIX.items():
        if b in m:
            m.setdefault(a, m[b])
        elif a in m:
            m.setdefault(b, m[a])
    return m


def build(csv_path: Path, registry: Path, inv_path: Path, out: Path) -> dict:
    ents = json.load(open(registry / "entities.json"))["entities"]
    inv = json.load(open(inv_path))["companies"]
    cmap = country_map(ents, inv)
    names = collections.defaultdict(set)
    for e in ents:
        for n in {e["name"], e.get("legal_name") or ""}:
            if len(norm(n)) >= 4:
                names[(e["iso2"], norm(n))].add(e["id"])
    for c in inv:
        if len(norm(c["n"])) >= 4 and c.get("cc"):
            names[(c["cc"].upper(), norm(c["n"]))].add(f"q:{c['q']}")
    rows, linked, no_cc = [], 0, collections.Counter()
    for r in csv.DictReader(open(csv_path, encoding="utf-8")):
        cc = cmap.get((r["country_long"] or "").lower())
        if not cc:
            no_cc[r["country_long"]] += 1
        try:
            la, lo, mw = float(r["latitude"]), float(r["longitude"]), float(r["capacity_mw"] or 0)
        except ValueError:
            continue
        cand = sorted(names.get((cc, norm(r["owner"])), ())) if r["owner"] and cc else []
        linked += bool(cand)
        yr = r["commissioning_year"]
        cap_year = r.get("year_of_capacity_data") or None
        gen_years = [y for y in range(2013, 2020) if r.get(f"generation_gwh_{y}")]
        yrs = ([int(float(cap_year))] if cap_year else []) + gen_years
        verified = max(yrs) if yrs else None
        rows.append({"id": f"gppd:{r['gppd_idnr']}", "name": r["name"], "iso2": cc, "country": r["country_long"],
                     "fuel": r["primary_fuel"], "capacity_mw": mw,
                     "technology": [f for f in (r["primary_fuel"], r["other_fuel1"], r["other_fuel2"], r["other_fuel3"]) if f],
                     "status": "operational", "status_basis": "listed as operating in GPPD v1.3.0 (snapshot; not re-checked)",
                     "last_verified_year": verified, "data_source_of_record": r["source"] or None, "commissioned": int(float(yr)) if yr else None,
                     "la": round(la, 4), "lo": round(lo, 4), "owner_name": r["owner"] or None,
                     "owner_candidates": [{"id": i, "status": "unverified-name-match"} for i in cand]})
    res = {"schema": "investedia.facilities-power/v1", "count": len(rows), "with_owner_candidates": linked,
           "status": "existing facilities; database snapshot not maintained since 2022; not projects",
           "status_values": {"operational": "operating at the source's last check", "historical": "retired/decommissioned",
                             "under_construction": "construction confirmed by a dated source", "announced": "announced/planned, not started"},
           "attribution": "Global Power Plant Database v1.3.0, World Resources Institute (CC BY 4.0)",
           "source": "https://github.com/wri/global-power-plant-database", "unmapped_countries": dict(no_cc.most_common()),
           "facilities": rows}
    json.dump(res, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: v for k, v in res.items() if k != "facilities"})[:1200])
    return res


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:5]))

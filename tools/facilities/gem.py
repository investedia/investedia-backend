"""Global Energy Monitor trackers -> Facilities layer (CC BY 4.0 per tracker 'About' sheet) with identifier-only owner links.

  python3 tools/facilities/gem.py power GIPT_XLSX GEOT_XLSX CROSSWALK_JSON OUT_JSON

Power: Global Integrated Power Tracker (Sept 2026 V2). Units are grouped by GEM location ID into one facility.
  Excluded: units whose 'Other IDs (unit/phase)' carry a TransitionZero 'TZ' ID (CC BY-NC 4.0 per the About sheet),
  and locations whose units are all cancelled/shelved (never built; kept only in counts).
Status (from GEM unit statuses, best unit wins): operating -> operational; construction -> under_construction;
  pre-construction / announced -> announced; mothballed / retired -> closed. Text says "GEM <release>".
Owners: GEM entity IDs of owners/parents -> GEM Ownership Tracker 'All Entities' identifiers (LEI, SEC CIK) -> Investedia
  canonical company id via the crosswalk. Name-only owners are kept as text and never linked.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

import openpyxl

RANK = {"operating": 4, "construction": 3, "pre-construction": 2, "announced": 2, "mothballed": 1, "retired": 1}
CODE = {4: "operational", 3: "under_construction", 2: "announced", 1: "closed"}
TEXT = {"operational": "Operating (GEM, {r})", "under_construction": "Under construction (GEM, {r})",
        "announced": "Announced or in pre-construction (GEM, {r})", "closed": "Retired or mothballed (GEM, {r})"}


def entities(geot):
    wb = openpyxl.load_workbook(geot, read_only=True)
    it = wb["All Entities"].iter_rows(values_only=True)
    h = next(it)
    ix = {k: h.index(k) for k in ("Entity ID", "Name", "Global Legal Entity Identifier Index", "US SEC Central Index Key")}
    out = {}
    for r in it:
        lei = (r[ix["Global Legal Entity Identifier Index"]] or "").strip() or None
        cik = r[ix["US SEC Central Index Key"]]
        out[r[ix["Entity ID"]]] = {"name": r[ix["Name"]], "lei": lei, "cik": str(int(cik)).zfill(10) if str(cik or "").strip().isdigit() else None}
    return out


def resolver(xw_p):
    xw = json.load(open(xw_p))
    canon, alias = xw["entities"], xw["aliases"]
    sec = Path(xw_p).parent / "aliases-sec.json"
    if sec.exists():
        alias = {**alias, **json.load(open(sec))["aliases"]}
    lei2 = {e["lei"]: k for k, e in canon.items() if e.get("lei")}

    def res(ent):
        if not ent:
            return None, None
        if ent["lei"] and ent["lei"] in lei2:
            return lei2[ent["lei"]], "LEI"
        if ent["cik"] and f"cik:{ent['cik']}" in alias:
            return alias[f"cik:{ent['cik']}"], "SEC CIK"
        return None, None
    return res


def power(gipt, geot, xw, out):
    E = entities(geot)
    res = resolver(xw)
    wb = openpyxl.load_workbook(gipt, read_only=True)
    it = wb["Power facilities"].iter_rows(values_only=True)
    h = next(it)
    c = {k: h.index(k) for k in h}
    loc = {}
    skipped = collections.Counter()
    for r in it:
        if re.search(r"\bTZ", str(r[c["Other IDs (unit/phase)"]] or "")):
            skipped["transitionzero_cc_by_nc"] += 1
            continue
        st = str(r[c["Status"]] or "").split(" - ")[0].strip().lower()
        if r[c["Latitude"]] is None:
            skipped["no_coordinates"] += 1
            continue
        L = loc.setdefault(r[c["GEM location ID"]], {"id": f"gem:{r[c['GEM location ID']]}", "name": r[c["Plant / Project name"]],
                           "kind": "power plant", "fuel": r[c["Type"]], "country": r[c["Country/area"]], "la": round(float(r[c["Latitude"]]), 5),
                           "lo": round(float(r[c["Longitude"]]), 5), "location_accuracy": r[c["Location accuracy"]], "units": 0,
                           "mw": {}, "rank": 0, "start": [], "owner_ids": set(), "owner_text": set(), "url": r[c["GEM.Wiki URL"]]})
        L["units"] += 1
        L["mw"][st] = L["mw"].get(st, 0) + float(r[c["Capacity (MW)"]] or 0)
        L["rank"] = max(L["rank"], RANK.get(st, 0))
        if r[c["Start year"]]:
            L["start"].append(int(float(r[c["Start year"]])))
        for col in ("Owner(s) GEM Entity ID", "Parent(s) GEM Entity ID"):
            for eid in re.findall(r"E\d{12}", str(r[c[col]] or "")):
                L["owner_ids"].add(eid)
        if r[c["Owner(s)"]]:
            L["owner_text"].add(str(r[c["Owner(s)"]])[:120])
    rows, stats = [], collections.Counter()
    for L in loc.values():
        if not L["rank"]:
            stats["never_built_cancelled_or_shelved"] += 1
            continue
        code = CODE[L["rank"]]
        links = []
        for eid in sorted(L["owner_ids"]):
            cid, via = res(E.get(eid))
            if cid and cid not in [x["id"] for x in links]:
                links.append({"id": cid, "via": f"GEM Ownership Tracker entity {eid} -> {via}"})
        stats[code] += 1
        stats["with_verified_owner"] += bool(links)
        cap_op = sum(v for k, v in L["mw"].items() if k == "operating")
        rows.append({"id": L["id"], "name": L["name"], "kind": "power plant", "fuel": L["fuel"], "country": L["country"],
                     "la": L["la"], "lo": L["lo"], "location_accuracy": L["location_accuracy"], "units": L["units"],
                     "capacity_mw": round(sum(L["mw"].values()), 1), "capacity_operating_mw": round(cap_op, 1),
                     "first_start_year": min(L["start"]) if L["start"] else None,
                     "status_code": code, "status": TEXT[code].format(r="Sept 2026"),
                     "owners_verified": links, "owner_names_unverified": sorted(L["owner_text"])[:3], "source_url": L["url"]})
    meta = {"schema": "investedia.facilities-gem/v1", "source": "Global Energy Monitor, Global Integrated Power Tracker, September 2026 release",
            "licence": "CC BY 4.0 (About sheet); TransitionZero-sourced units (CC BY-NC 4.0) excluded",
            "attribution": "Global Energy Monitor, Global Integrated Power Tracker, September 2026 release (CC BY 4.0); ownership: Global Energy Monitor, Global Energy Ownership Tracker, November 2026 (CC BY 4.0)",
            "counts": dict(stats), "skipped_units": dict(skipped), "facilities": rows}
    json.dump(meta, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({"facilities": len(rows), **stats, "skipped_units": dict(skipped)}))


if __name__ == "__main__":
    {"power": power}[sys.argv[1]](*sys.argv[2:6])

"""Audit existing company coverage (deterministic, offline).

Inputs (snapshots, see README): frontend assets/globe/companies-wd.json (live globe set),
frontend data/companies-more.json from PR #291 (draft), frontend data/companies.json (profiles),
frontend data/listed-companies/*.json (exchange lists), World Bank CM.MKT.LDOM.NO and country list.

Usage:
  python3 tools/companies/intel/audit.py RAW_DIR OUT_JSON [--extra NEW_JSON]
"""
from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import PRIORITY_ORDER, Countries, dump_json, load_json, norm_name  # noqa: E402


def wb_listed(raw: Path) -> dict[str, dict]:
    """Latest available World Bank listed domestic companies count per ISO3 (2015-2024)."""
    out: dict[str, dict] = {}
    for r in load_json(raw / "wb-listed.json")[1] or []:
        if r["value"] is None:
            continue
        k = r["countryiso3code"]
        if k and (k not in out or r["date"] > out[k]["year"]):
            out[k] = {"listed": int(r["value"]), "year": r["date"]}
    return out


def existing_records(raw: Path, C: Countries) -> list[dict]:
    """One row per existing company, from every current source, with the fields the audit needs."""
    rows = []
    for x in load_json(raw / "companies-wd.json")["companies"]:
        rows.append({"set": "globe-live", "name": x.get("n"), "iso2": C.iso2(x.get("cc")) or C.iso2(x.get("c")), "qid": x.get("q"),
                     "city": x.get("city"), "lat": x.get("la"), "lon": x.get("lo"), "website": x.get("w"),
                     "sector": x.get("s"), "listed": x.get("l") == 1, "logo": bool(x.get("lg")), "desc": bool(x.get("d"))})
    for x in load_json(raw / "companies-more.json")["companies"]:
        rows.append({"set": "pr291-draft", "name": x.get("name"), "iso2": C.iso2(x.get("country")), "qid": None,
                     "city": x.get("city"), "lat": x.get("lat"), "lon": x.get("lon"), "website": None,
                     "sector": x.get("sector"), "listed": bool(x.get("tk")), "logo": bool(x.get("logo")), "desc": False})
    for x in load_json(raw / "companies.json")["companies"]:
        rows.append({"set": "profiles", "name": x.get("name"), "iso2": (x.get("cc") or "").upper() or C.iso2(x.get("country")),
                     "qid": None, "city": (x.get("hq") or "").split(",")[0] or None, "lat": None, "lon": None,
                     "website": x.get("website"), "sector": x.get("sector"), "listed": bool(x.get("public")),
                     "logo": True, "desc": bool(x.get("description"))})
    return rows


def unique_companies(rows: list[dict]) -> dict[tuple, dict]:
    """Deduplicate the existing sets by Wikidata ID, else by (normalised name, country). Keeps the most complete row."""
    seen: dict[tuple, dict] = {}
    by_name: dict[tuple, tuple] = {}
    for r in rows:
        nk = (norm_name(r["name"]), r["iso2"])
        key = ("q", r["qid"]) if r["qid"] else by_name.get(nk, ("n",) + nk)
        by_name.setdefault(nk, key)
        cur = seen.get(key)
        if cur is None:
            seen[key] = dict(r, sets=[r["set"]])
            continue
        cur["sets"].append(r["set"])
        for f in ("city", "lat", "lon", "website", "sector", "qid"):
            cur[f] = cur.get(f) or r.get(f)
        for f in ("listed", "logo", "desc"):
            cur[f] = cur.get(f) or r.get(f)
    return seen


def audit(raw: Path, extra: Path | None = None) -> dict:
    C = Countries(raw / "wb-countries.json")
    rows = existing_records(raw, C)
    if extra:
        for x in load_json(extra)["companies"]:
            rows.append({"set": "new", "name": x["name"], "iso2": x["iso2"], "qid": x.get("ids", {}).get("wikidata"),
                         "city": x.get("hq", {}).get("city"), "lat": x.get("hq", {}).get("lat"), "lon": x.get("hq", {}).get("lon"),
                         "website": x.get("website"), "sector": x.get("industry"), "listed": bool(x.get("listings")),
                         "logo": False, "desc": False})
    uniq = unique_companies(rows)
    wb = wb_listed(raw)
    per = collections.defaultdict(lambda: collections.Counter())
    for c in uniq.values():
        k = c["iso2"] or "??"
        p = per[k]
        p["companies"] += 1
        p["listed"] += c["listed"]
        p["with_hq_coords"] += c["lat"] is not None
        p["with_website"] += bool(c["website"])
        p["with_sector"] += bool(c["sector"])
        p["with_wikidata"] += bool(c["qid"])
        p["with_logo"] += bool(c["logo"])
        p["with_description"] += bool(c["desc"])
        p["live_on_globe"] += "globe-live" in c["sets"]
    countries = []
    for iso2, p in per.items():
        meta = C.by_iso2.get(iso2, {})
        b = wb.get(meta.get("iso3", ""), {})
        countries.append({"iso2": iso2, "country": C.name(iso2), "group": C.group(iso2 if iso2 != "??" else None),
                          **dict(p), "wb_listed_domestic": b.get("listed"), "wb_year": b.get("year"),
                          "listed_coverage": round(p["listed"] / b["listed"], 3) if b.get("listed") else None})
    # Countries with WB listed data but no companies at all
    have = {c["iso2"] for c in countries}
    for iso2, meta in C.by_iso2.items():
        b = wb.get(meta["iso3"])
        if b and iso2 not in have:
            countries.append({"iso2": iso2, "country": meta["name"], "group": C.group(iso2), "companies": 0, "listed": 0,
                              "wb_listed_domestic": b["listed"], "wb_year": b["year"], "listed_coverage": 0.0})
    countries.sort(key=lambda r: (-r["companies"], r["country"]))
    groups = collections.defaultdict(collections.Counter)
    for c in countries:
        g = groups[c["group"]]
        g["countries"] += 1
        g["companies"] += c["companies"]
        g["listed"] += c.get("listed", 0)
        g["wb_listed_domestic"] += c.get("wb_listed_domestic") or 0
        g["countries_with_zero"] += c["companies"] == 0
    total = collections.Counter()
    for c in uniq.values():
        total["unique_companies"] += 1
        total["listed"] += c["listed"]
        total["with_hq_coords"] += c["lat"] is not None
        total["with_wikidata"] += bool(c["qid"])
        total["with_website"] += bool(c["website"])
        total["with_logo"] += bool(c["logo"])
        total["with_description"] += bool(c["desc"])
    return {"schema": "investedia.company-coverage/v1",
            "inputs": sorted(set(r["set"] for r in rows)),
            "rows_in": len(rows), "totals": dict(total),
            "by_group": {k: dict(v) for k, v in sorted(groups.items(), key=lambda kv: (kv[0] not in PRIORITY_ORDER, kv[0]))},
            "by_country": countries}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--extra", type=Path)
    a = ap.parse_args()
    res = audit(a.raw, a.extra)
    dump_json(res, a.out)
    t = res["totals"]
    print(f"rows {res['rows_in']} -> unique {t['unique_companies']}; listed {t['listed']}; hq coords {t['with_hq_coords']}")
    for g, v in res["by_group"].items():
        print(f"  {g:32} countries {v['countries']:3}  companies {v['companies']:6}  listed {v['listed']:5} / WB {v['wb_listed_domestic']:6}  zero-coverage countries {v['countries_with_zero']}")


if __name__ == "__main__":
    main()

"""Build the frontend integration package for the company hierarchy (Option B default, Option A optional).

  python3 tools/companies/intel/package.py REGISTRY_DIR FACILITIES_JSON WB_PROGRAMMES_JSON OUT_DIR

Load order (incremental, nothing heavy at start):
  1. manifest.json                 tiny: versions, counts per country, file list with sizes and sha256
  2. globe-groups.json             Globe points and country clusters (Option B) - loaded when the company layer is switched on
  3. profiles/<CC>.json            company cards for one country - loaded when a country cluster is opened
  4. groups/<bucket>.json          group trees (parent -> subsidiaries -> local units, international presence) - loaded when a
                                   group is opened; bucket = first 2 hex chars of sha1(group_id), 256 buckets
  5. facilities/<CC>.json          existing power plants (WRI GPPD) and World Bank programmes (country level) per country
  6. links-news.json / links-events.json   small ID-only indexes
Option A (international connections) reuses groups/<bucket>.json: arcs are drawn from the parent HQ to each country in
`presence`, only for the one open group, so no global arc file is shipped.
"""
from __future__ import annotations

import collections
import hashlib
import json
import shutil
import sys
from pathlib import Path


def bucket(gid: str) -> str:
    return hashlib.sha1(gid.encode()).hexdigest()[:2]


def dump(obj, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    json.dump(obj, open(path, "w"), ensure_ascii=False, separators=(",", ":"))


def build(reg: Path, facilities: Path, wb: Path, out: Path) -> dict:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    ents = json.load(open(reg / "entities.json"))["entities"]
    groups = json.load(open(reg / "groups.json"))["groups"]
    by_id = {e["id"]: e for e in ents}
    shutil.copy(reg / "globe-groups.json", out / "globe-groups.json")
    for f in (reg / "profiles").glob("*.json"):
        dst = out / "profiles" / f.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, dst)
    for f in ("links-news.json", "links-events.json", "../ids/links-corporate-events.json"):
        if (reg / f).exists():
            shutil.copy(reg / f, out / Path(f).name)
    # group trees
    buckets = collections.defaultdict(dict)
    for g in groups:
        members = [by_id[m] for m in g.get("members", []) if m in by_id]
        tree = collections.defaultdict(list)
        for m in members:
            tree[(m.get("relationship") or {}).get("direct_parent_id") or g["group_id"]].append(m["id"])
        buckets[bucket(g["group_id"])][g["group_id"]] = {
            "parent": g.get("parent"), "presence": g.get("presence"), "countries": g.get("countries"), "roles": g.get("roles"),
            "children": dict(tree),
            "members": {m["id"]: {"n": m["name"], "r": m["role"], "o": m["office"]["type"], "s": m["significance"]["level"], "cc": m["iso2"],
                                  "city": m["hq"].get("city"), "la": m["hq"].get("lat"), "lo": m["hq"].get("lon"),
                                  "v": (m.get("verification") or {}).get("level", "verified")[0]} for m in members}}
    for b, rows in buckets.items():
        dump({"schema": "investedia.company-group-trees/v1", "bucket": b, "groups": rows}, out / "groups" / f"{b}.json")
    # facilities + programmes per country
    fac = collections.defaultdict(lambda: {"power_plants": [], "wb_programmes": []})
    fd = json.load(open(facilities)) if facilities.exists() else {"facilities": []}
    for f in fd["facilities"]:
        if f["iso2"]:
            fac[f["iso2"]]["power_plants"].append([f["id"], f["name"], f["fuel"], f["capacity_mw"], f["commissioned"], f["la"], f["lo"],
                                                   {"reported_operating": "r", "operating_corroborated": "o", "historical": "h"}.get(f.get("status"), "r"), f.get("last_verified_year"),
                                                   [o["id"] for o in f.get("owners_verified") or []]])
    wd = json.load(open(wb)) if wb.exists() else {"programmes": []}
    for p in wd["programmes"]:
        if p.get("iso2"):
            fac[p["iso2"]]["wb_programmes"].append([p["id"], p["name"], p["type"], p["status"], p["approved"], p["commitment_usd"],
                                                    (p.get("source") or {}).get("url")])
    for extra in sorted(list(Path(facilities).parent.glob("denue-*.json")) + list(Path(facilities).parent.glob("sites-*.json"))):
        xd = json.load(open(extra))
        for f in xd["facilities"]:
            fac[f["iso2"]].setdefault("sites", []).append([f["id"], f["name"], f["kind"], f["employees_band"], f["la"], f["lo"], f["status"],
                                                            f["last_verified"], f.get("operator_name")])
            atts = fac[f["iso2"]].setdefault("sites_attribution", [])
            if xd["attribution"] not in atts:
                atts.append(xd["attribution"])
    gem = Path(facilities).parent / "gem-power.json"
    gem_meta = None
    if gem.exists():
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from common import Countries
        C = Countries(Path(__file__).resolve().parents[3] / "data/company-intel/wb-countries.json") if (Path(__file__).resolve().parents[3] / "data/company-intel/wb-countries.json").exists() else Countries(Path("/home/user/ci/raw/wb-countries.json"))
        gd = json.load(open(gem))
        gem_meta = {"attribution": gd["attribution"], "licence": gd["licence"], "counts": gd["counts"]}
        SC = {"operational": "o", "under_construction": "c", "announced": "a", "closed": "x"}
        GEM_CC = {"Puerto Rico": "PR", "DR Congo": "CD", "North Korea": "KP", "Réunion": "RE", "French Guiana": "GF", "Western Sahara": "EH",
                  "The Gambia": "GM", "Guadeloupe": "GP", "Martinique": "MQ", "Åland Islands": "AX", "Somalia": "SO", "Jersey": "JE",
                  "Saint Kitts and Nevis": "KN", "Mayotte": "YT", "Macao": "MO", "Guernsey": "GG", "Montserrat": "MS", "Norfolk Island": "NF",
                  "Cook Islands": "CK", "Nauru": "NR", "Bonaire, Sint Eustatius, and Saba": "BQ",
                  "Saint Helena, Ascension, and Tristan da Cunha": "SH", "Saint Vincent and the Grenadines": "VC", "Saint Pierre and Miquelon": "PM"}
        gem_unmapped = 0
        for f in gd["facilities"]:
            cc = GEM_CC.get(f["country"]) or C.iso2(f["country"])
            gem_unmapped += not cc
            if not cc:
                continue
            fac[cc].setdefault("power_gem", []).append([f["id"], f["name"], f["fuel"], f["capacity_mw"], f["capacity_operating_mw"],
                                                       f["first_start_year"], f["la"], f["lo"], SC[f["status_code"]], [o["id"] for o in f["owners_verified"]]])
    dd_p = Path(facilities).parent / "dedupe-gem-gppd.json"
    rel2c = None
    if dd_p.exists() and gem_meta:
        dd = json.load(open(dd_p))
        keep = set(dd["gppd_kept"])
        for cc, v in fac.items():
            v["power_wri_not_in_gem"] = [r for r in v["power_plants"] if r[0] in keep]
        rel2c = {"power_gem": sum(len(v.get("power_gem", [])) for v in fac.values()),
                 "power_wri_not_in_gem": sum(len(v["power_wri_not_in_gem"]) for v in fac.values()),
                 "gppd_duplicates_of_gem": dd["gppd_duplicates_of_gem"], "sites": sum(len(v.get("sites", [])) for v in fac.values()),
                 "rule": dd["rule"]}
        rel2c["physical_sites_total"] = rel2c["power_gem"] + rel2c["power_wri_not_in_gem"] + rel2c["sites"]
    for cc, v in fac.items():
        dump({"schema": "investedia.country-facilities/v1", "iso2": cc,
              "power_plants_fields": ["id", "name", "fuel", "mw", "commissioned", "lat", "lon", "status", "last_verified_year",
                                      "owners_verified_by_id"],
              "status_codes": {"r": "Reported operating (GPPD <year>); current status not verified",
                               "o": "Operating (Wikidata)", "h": "Decommissioned (Wikidata)"},
              "note": "unverified owner-name candidates are not shipped to the frontend",
              "sites_fields": ["id", "name", "kind", "employees_band", "lat", "lon", "status", "last_verified", "operator_name (not a verified link)"],
              "power_gem_fields": ["id", "name", "type", "mw_total", "mw_operating", "first_start_year", "lat", "lon", "status", "owners_verified_by_id"],
              "power_gem_status_codes": {"o": "Operating (GEM, Sept 2026)", "c": "Under construction (GEM, Sept 2026)",
                                         "a": "Announced or in pre-construction (GEM, Sept 2026)", "x": "Retired or mothballed (GEM, Sept 2026)"},
              "power_gem_note": "supersedes power_plants (WRI GPPD 2021) from the next release; keep one of the two layers on, not both",
              "wb_programmes_fields": ["id", "name", "type", "status", "approved", "commitment_usd", "url"],
              "attribution": [fd.get("attribution"), wd.get("attribution")] + ([gem_meta["attribution"]] if gem_meta and v.get("power_gem") else []), **v}, out / "facilities" / f"{cc}.json")
    per_cc = collections.Counter(e["iso2"] for e in ents)
    files = []
    for f in sorted(out.rglob("*.json")):
        b = f.read_bytes()
        files.append({"path": str(f.relative_to(out)), "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()})
    big = {k: sum(x["bytes"] for x in files if x["path"].startswith(k)) for k in ("profiles/", "groups/", "facilities/")}
    manifest = {"schema": "investedia.company-package/v1", "default_view": "B: country clusters + group tree",
                "optional_view": "A: international connections (arcs for the open group only)",
                "counts": {"entities": len(ents), "groups": len(groups), "countries": len(per_cc),
                           "power_plants": len(fd["facilities"]), "wb_programmes": len(wd["programmes"]),
                           "power_gem": sum(len(v.get("power_gem", [])) for v in fac.values()),
                           "sites": sum(len(v.get("sites", [])) for v in fac.values()),
                           "physical_sites_excluding_gem": sum(len(v["power_plants"]) + len(v.get("sites", [])) for v in fac.values())},
                "release_2c": rel2c and {**rel2c, "layers": ["power_gem", "power_wri_not_in_gem", "sites"],
                                          "note": "Release 2a/2b keep power_plants (GPPD); Release 2c shows power_gem + power_wri_not_in_gem instead"},
                "facility_reconciliation": "Release 2 figure 47,372 = 34,934 GPPD plants with a country + 5,718 DENUE + 3,269 OurAirports + 2,426 USGS MRDS sites + 1,025 World Bank programmes (programmes are not physical sites; 2 GPPD plants without a country are not packaged)",
                "entities_per_country": dict(per_cc.most_common()), "group_bucket": "sha1(group_id)[:2]",
                "load_order": ["manifest.json", "globe-groups.json", "profiles/<CC>.json", "groups/<bucket>.json",
                               "facilities/<CC>.json", "links-news.json", "links-events.json"],
                "bytes_by_folder": big, "files": files}
    dump(manifest, out / "manifest.json")
    print(json.dumps({k: manifest[k] for k in ("counts", "bytes_by_folder")}))
    return manifest


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:5]))

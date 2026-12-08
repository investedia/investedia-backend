"""Independent status check for GPPD power plants. A historical operating record is never shown as confirmed current operation.

  python3 tools/facilities/verify_status.py POWER_PLANTS_JSON FRONTEND_DIR SCALE_CACHE_DIR CROSSWALK_JSON

Second source: Wikidata power-station items (CC0) from Investedia's verified project layer (assets/globe/projects.json,
validation_status=verified) and the reviewed scale caches (data/projects/cache/scale-*.json, with P5817 status, P730 retirement,
P137 operator, P127 owner). Match = same fuel family, distance <= 3 km; when several match, the nearest wins.

status_display (what the Globe may say):
  "Decommissioned"                 Wikidata records a retirement date or a closed/demolished status
  "Operating (Wikidata, checked <date>)"  Wikidata status says in use / operational, no retirement
  "Reported operating (GPPD <year>); current status not verified"  everything else
Owner/operator: Wikidata P127/P137 QIDs that resolve to a company in the ID crosswalk become *verified* links (source cited);
GPPD owner-name matches stay `owner_candidates` (unverified, never shown as owners).
"""
from __future__ import annotations

import glob
import json
import math
import re
import sys
from pathlib import Path

FAMILY = {"Hydro": "hydro", "Wind": "wind", "Solar": "solar", "Nuclear": "nuclear", "Coal": "coal", "Gas": "gas", "Oil": "gas",
          "Geothermal": "geothermal"}
LAYER_T = {"Hydro energy": "hydro", "Wind energy": "wind", "Solar energy": "solar", "Nuclear energy": "nuclear"}
CLOSED = re.compile(r"decommission|demolish|closed|retired|abandon|dismantl|shut", re.I)
OPEN = re.compile(r"in use|operational|in operation|active", re.I)


def km(a, b, c, d):
    p = math.pi / 180
    x = (d - b) * p * math.cos((a + c) / 2 * p)
    y = (c - a) * p
    return 6371 * math.hypot(x, y)


def qid(v):
    return (v or {}).get("value", "").rsplit("/", 1)[-1] or None


def load_refs(frontend: Path, cache_dir: Path) -> list[dict]:
    refs = {}
    for p in json.load(open(frontend / "assets/globe/projects.json"))["projects"]:
        fam = LAYER_T.get(p.get("t"))
        if fam and p.get("la") is not None and p.get("validation_status") == "verified":
            refs[p["k"]] = {"q": p["k"], "fam": fam, "la": p["la"], "lo": p["lo"], "name": p["n"], "status": None, "retired": None,
                            "owner": [], "operator": [], "checked": (p.get("src") or [{}])[0].get("checked_at")}
    for f in glob.glob(str(cache_dir / "scale-*.json")):
        d = json.load(open(f))
        fam = Path(f).stem.split("-", 1)[1]
        if fam not in set(FAMILY.values()):
            continue
        for rows in d["results"].values():
            for r in rows:
                q = qid(r.get("item"))
                m = re.match(r"Point\(([-\d.]+) ([-\d.]+)\)", (r.get("coord") or {}).get("value", ""))
                rec = refs.setdefault(q, {"q": q, "fam": fam, "la": None, "lo": None, "name": (r.get("itemLabel") or {}).get("value"),
                                          "status": None, "retired": None, "owner": [], "operator": [], "checked": None})
                if m and rec["la"] is None:
                    rec["lo"], rec["la"] = float(m.group(1)), float(m.group(2))
                rec["status"] = rec["status"] or (r.get("statusLabel") or {}).get("value")
                rec["retired"] = rec["retired"] or (r.get("retirement") or {}).get("value")
                for k in ("owner", "operator"):
                    if qid(r.get(k)) and qid(r.get(k)) not in rec[k]:
                        rec[k].append(qid(r.get(k)))
                rec["checked"] = rec["checked"] or (r.get("__checked_at") or {}).get("value") if isinstance(r.get("__checked_at"), dict) else rec["checked"] or r.get("__checked_at")
    return [r for r in refs.values() if r["la"] is not None]


def verify(plants_path: Path, frontend: Path, cache_dir: Path, crosswalk: Path) -> dict:
    d = json.load(open(plants_path))
    refs = load_refs(frontend, cache_dir)
    cw = json.load(open(crosswalk)) if crosswalk.exists() else {"aliases": {}, "entities": {}}
    resolve = lambda q: cw["aliases"].get(f"q:{q}") or (f"q:{q}" if f"q:{q}" in cw["entities"] else None)  # noqa: E731
    grid = {}
    for r in refs:
        grid.setdefault((round(r["la"]), round(r["lo"])), []).append(r)
    stats = {"matched": 0, "decommissioned": 0, "operating_wikidata": 0, "reported_only": 0, "verified_owner_links": 0}
    for f in d["facilities"]:
        fam = FAMILY.get(f["fuel"])
        best, bd = None, 3.0
        if fam:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for r in grid.get((round(f["la"]) + dy, round(f["lo"]) + dx), []):
                        if r["fam"] == fam:
                            dist = km(f["la"], f["lo"], r["la"], r["lo"])
                            if dist <= bd:
                                best, bd = r, dist
        f.pop("status_basis", None)
        f["status"] = "reported_operating"
        f["status_display"] = f"Reported operating (GPPD{' ' + str(f['last_verified_year']) if f.get('last_verified_year') else ''}); current status not verified"
        f["verification"] = None
        f["owners_verified"] = []
        if best:
            stats["matched"] += 1
            f["verification"] = {"wikidata": best["q"], "distance_km": round(bd, 2), "source": "Wikidata (CC0)", "checked": best["checked"]}
            if best["retired"] or CLOSED.search(best["status"] or ""):
                f["status"], f["status_display"] = "historical", "Decommissioned (Wikidata)"
                stats["decommissioned"] += 1
            elif OPEN.search(best["status"] or ""):
                f["status"] = "operating_corroborated"
                f["status_display"] = f"Operating (Wikidata{', checked ' + best['checked'][:10] if best['checked'] else ''})"
                stats["operating_wikidata"] += 1
            for role in ("owner", "operator"):
                for q in best[role]:
                    cid = resolve(q)
                    if cid:
                        f["owners_verified"].append({"id": cid, "role": role, "source": f"Wikidata {best['q']} P{'127' if role == 'owner' else '137'} (CC0)"})
                        stats["verified_owner_links"] += 1
        if f["status"] == "reported_operating":
            stats["reported_only"] += 1
    d["status_values"] = {"reported_operating": "listed as operating in GPPD (2013-2019 data); not confirmed current",
                          "operating_corroborated": "Wikidata records an in-use status", "historical": "retired/decommissioned per Wikidata",
                          "under_construction": "construction confirmed by a dated source", "announced": "announced/planned, not started"}
    d["verification_stats"] = stats
    json.dump(d, open(plants_path, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(stats))
    return stats


if __name__ == "__main__":
    verify(*map(Path, sys.argv[1:5]))

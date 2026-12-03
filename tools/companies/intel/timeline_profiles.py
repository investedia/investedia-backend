#!/usr/bin/env python3
"""Company profiles for companies that have a corporate timeline in the historical data but no registry profile.
Facts only from identifier records, no AI text, no name matching:
  LEI  -> GLEIF lei-records (CC0): legal name, entity/registration status, HQ city + country
  QID  -> Wikidata (CC0): label, country (P17), HQ (P159) with coordinates (P625), industry (P452), CIK (P5531), dissolved (P576)
  HQ coordinates: Wikidata HQ item P625; else GeoNames cities1000 (CC BY 4.0) by exact city name + country,
  most populous match. Nothing guessed: no HQ city -> no map point (flag), GLEIF DUPLICATE -> held.
Usage: build_timeline_profiles.py GAP_JSON GLEIF_JSON WIKIDATA_JSON CITIES1000_TXT REGISTRY_ENTITIES TIMELINE_DIR OUT_JSON"""
import collections, glob, json, sys, unicodedata
gap, gleif, wd = json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), json.load(open(sys.argv[3]))
reg = json.load(open(sys.argv[5])); reg = reg if isinstance(reg, list) else reg.get("entities", reg)
cname = {e.get("iso2"): e.get("country") for e in reg if e.get("iso2")}
def fold(s): return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().strip()
city = collections.defaultdict(list)
for line in open(sys.argv[4], encoding="utf-8"):
    f = line.split("\t")
    for n in {f[1], f[2]}: city[(fold(n), f[8])].append((int(f[14] or 0), float(f[4]), float(f[5]), f[1], f[0]))
by_lei = {d["lei"]: d for d in wd.values() if d.get("lei")}
tl = {}
for f in glob.glob(sys.argv[6] + "/*.json"):
    d = json.load(open(f)); tl[d["id"]] = d
out, held = [], collections.Counter()
def pt(s):  # "Point(lon lat)"
    lon, lat = s[s.index("(") + 1:-1].split(); return round(float(lat), 4), round(float(lon), 4)
for gid in gap:
    kind, key = gid.split(":", 1)
    g = gleif.get(key) if kind == "lei" else None
    w = (by_lei.get(key) if kind == "lei" else wd.get(key)) or {}
    if kind == "lei" and not g: held["lei_not_in_gleif"] += 1; continue
    if g and g["reg_status"] == "DUPLICATE": held["gleif_duplicate"] += 1; continue
    if kind == "q" and not w: held["wikidata_missing"] += 1; continue
    cc = (g or {}).get("country") or w.get("hcc") or w.get("cc")
    if not cc: held["no_country"] += 1; continue
    hq, flags = None, []
    if w.get("hqc") and (w.get("hcc") or cc) == cc:
        lat, lon = pt(w["hqc"]); hq = {"city": w.get("hql"), "lat": lat, "lon": lon, "precision": "city", "source": "Wikidata P159/P625 (CC0)"}
    elif (g or {}).get("city"):
        m = sorted(city.get((fold(g["city"]), cc), []), reverse=True)
        if m: hq = {"city": m[0][3], "lat": round(m[0][1], 4), "lon": round(m[0][2], 4), "precision": "city", "source": f"GeoNames cities1000 (CC BY 4.0), id {m[0][4]}; city from GLEIF"}
    if not hq: flags.append("no_hq_point")
    dissolved = (w.get("dissolved") or "")[:4] or None
    lei_inactive = bool(g and (g["status"] == "INACTIVE" or g["reg_status"] == "RETIRED"))
    status = "dissolved" if dissolved else ("lei_inactive" if lei_inactive else "active")
    name = w.get("label") or (tl.get(gid) or {}).get("name") or (g or {}).get("legal_name")
    place = ", ".join(x for x in ((hq or {}).get("city"), cname.get(cc, cc)) if x)
    facts = [f"{name} is a company headquartered in {place}." if hq else f"{name} is a company registered in {cname.get(cc, cc)}."]
    if w.get("ind"): facts.append(f"Industry (Wikidata): {', '.join(w['ind'][:3])}.")
    if w.get("inc"): facts.append(f"Founded {w['inc'][:4]} (Wikidata).")
    if dissolved: facts.append(f"Dissolved {dissolved} (Wikidata).")
    elif lei_inactive: facts.append("This legal-entity identifier is inactive or retired in GLEIF; the business may continue under another entity.")
    ev = (tl.get(gid) or {}).get("events", [])
    out.append({"id": gid, "name": name, "legal_name": (g or {}).get("legal_name"), "iso2": cc, "country": cname.get(cc, cc),
        "hq": hq, "status": status,
        "industry": w.get("ind", []), "founded": (w.get("inc") or "")[:4] or None,
        "ids": {"lei": key if kind == "lei" else w.get("lei"), "wikidata": w.get("q") if w else (key if kind == "q" else None), "cik": w.get("cik")},
        "description": {"text": " ".join(facts), "source": "composed from GLEIF (CC0) / Wikidata (CC0) facts; no AI text"},
        "timeline": {"events": len(ev), "first": min((e["date"] for e in ev), default=None), "last": max((e["date"] for e in ev), default=None)},
        "verification": {"level": "verified", "basis": ("GLEIF " + g["reg_status"]) if g else "Wikidata item with country", "flags": flags},
        "rights": {"basis": ["GLEIF (CC0)" if g else None, "Wikidata (CC0)" if w else None, "GeoNames (CC BY 4.0)" if hq and "GeoNames" in hq["source"] else None]},
        "published": False})
for o in out: o["rights"]["basis"] = [b for b in o["rights"]["basis"] if b]
json.dump({"schema": "investedia.company-profiles/timeline-batch-v1", "count": len(out), "held": dict(held), "published": False,
           "note": "Companies with a corporate timeline but no registry profile (Release 2b candidate). pending_review.",
           "companies": out}, open(sys.argv[7], "w"), ensure_ascii=False, indent=0)
print({"profiles": len(out), "held": dict(held), "with_point": sum(1 for o in out if o["hq"]), "status": dict(collections.Counter(o["status"] for o in out)),
       "countries": len({o["iso2"] for o in out}), "point_source": collections.Counter((o["hq"] or {}).get("source", "none")[:9] for o in out)})

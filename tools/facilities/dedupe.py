"""Deduplicate GEM power sites against WRI GPPD plants (Release 2c). Spatial grid, same fuel family, within 2 km.

  python3 tools/facilities/dedupe.py GEM_POWER_JSON GPPD_JSON OUT_JSON
A GPPD plant matching a GEM site is a duplicate: GEM (newer, with status) is kept, and the GPPD id is recorded on the GEM site
as an alias. GPPD plants with no GEM match are kept as "Reported operating (GPPD year); not in GEM; current status not verified".
Capacity, technology, owners and attribution of each kept record are not changed.
"""
import collections, json, math, sys

FAM = {"utility-scale solar": "solar", "wind": "wind", "oil/gas": "fossil-og", "coal": "coal", "hydropower": "hydro", "bioenergy": "bio",
       "nuclear": "nuclear", "geothermal": "geo", "Solar": "solar", "Wind": "wind", "Gas": "fossil-og", "Oil": "fossil-og", "Petcoke": "fossil-og",
       "Cogeneration": "fossil-og", "Coal": "coal", "Hydro": "hydro", "Biomass": "bio", "Waste": "bio", "Nuclear": "nuclear", "Geothermal": "geo"}


def km(a, b):
    dl, dp = math.radians(b[1] - a[1]), math.radians(b[0] - a[0])
    h = math.sin(dp / 2) ** 2 + math.cos(math.radians(a[0])) * math.cos(math.radians(b[0])) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def main(gem_p, gppd_p, out):
    G = json.load(open(gem_p))["facilities"]
    P = json.load(open(gppd_p))["facilities"]
    grid = collections.defaultdict(list)
    for g in G:
        grid[(round(g["la"] * 20), round(g["lo"] * 20))].append(g)
    dup, keep = {}, []
    for p in P:
        fam = FAM.get(p["fuel"])
        best = None
        if fam and p["la"] is not None:
            ky, kx = round(p["la"] * 20), round(p["lo"] * 20)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    for g in grid.get((ky + dy, kx + dx), []):
                        if FAM.get(g["fuel"]) == fam:
                            d = km((p["la"], p["lo"]), (g["la"], g["lo"]))
                            if d <= 2 and (best is None or d < best[0]):
                                best = (d, g["id"])
        if best:
            dup[p["id"]] = {"gem_id": best[1], "km": round(best[0], 2)}
        else:
            keep.append(p["id"])
    res = {"rule": "same fuel family, within 2 km; GEM kept", "gem_sites": len(G), "gppd_plants": len(P), "gppd_duplicates_of_gem": len(dup),
           "gppd_kept_not_in_gem": len(keep), "combined_power_sites": len(G) + len(keep), "duplicates": dup, "gppd_kept": keep}
    json.dump(res, open(out, "w"), separators=(",", ":"))
    print(json.dumps({k: v for k, v in res.items() if not isinstance(v, (dict, list))}))


if __name__ == "__main__":
    main(*sys.argv[1:4])

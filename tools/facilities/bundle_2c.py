"""Release 2c facility bundle in the format agreed with Globe Performance.

out/c0.json c1.json c2.json   clusters  [lat, lon, count, {kind:n}]  (cells 12/4/1 degrees)
out/p/<row>_<col>.json         30-degree position tiles {batch, published, xy:[lat,lon,kind,status,flags,...]}
out/t/<row>_<col>_<n>.json     detail cards, same order as p/, cut at ~900 KB
flags: bit1 (1) = approximate coordinates, bit2 (2) = owner verified by ID.
status: o operational, c construction, a announced/planned, x retired/closed/historical.
Restricted rows (GEM TransitionZero, CC BY-NC) were dropped upstream and are re-checked here.
Deterministic; no network.
"""
import json, os, sys, math, collections

BE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
F = f"{BE}/data/facilities"
OUT = os.environ.get("OUT", f"{F}/release-2c")
GIPT = "/home/user/ci/dl/gem/Global.Integrated.Power.September.2026.V2.xlsx"
OPS = "/home/user/ci/work/gem-operators.json"
CAP = 900_000
BATCH = "release-2c-draft"
SRC = {
 "gem": {"name": "Global Energy Monitor, Global Integrated Power Tracker", "date": "2026-09", "licence": "CC BY 4.0",
         "attribution": "Global Energy Monitor, Global Integrated Power Tracker, September 2026 (CC BY 4.0); ownership: GEM Global Energy Ownership Tracker, November 2026 (CC BY 4.0)"},
 "gppd": {"name": "WRI Global Power Plant Database v1.3.0", "date": "2021 (plant data to 2017-2019)", "licence": "CC BY 4.0",
          "attribution": "Global Power Plant Database v1.3.0, World Resources Institute (CC BY 4.0)"},
 "oa": {"name": "OurAirports", "date": "2026-12-03", "licence": "Public domain", "attribution": "OurAirports (ourairports.com), public domain"},
 "mrds": {"name": "USGS Mineral Resources Data System", "date": "about 2005", "licence": "Public domain",
          "attribution": "U.S. Geological Survey, Mineral Resources Data System (public domain)"},
 "denue": {"name": "INEGI DENUE", "date": "2026-11", "licence": "INEGI free use with attribution",
           "attribution": "Fuente: INEGI, Directorio Estadistico Nacional de Unidades Economicas (DENUE) 11/2026"},
}
KIND = {"power plant": "pw", "airport": "ap", "mine": "mn", "factory": "fc"}
STATUS_TEXT = {"o": "Operational", "c": "Under construction", "a": "Announced / planned", "x": "Retired, closed or historical"}


def J(p):
    return json.load(open(p))


def gem_operators():
    if os.path.exists(OPS):
        return J(OPS)
    import openpyxl
    wb = openpyxl.load_workbook(GIPT, read_only=True)
    out = {}
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        h = next(it, None)
        if not h or "GEM location ID" not in h or "Operator(s)" not in h:
            continue
        i, o = h.index("GEM location ID"), h.index("Operator(s)")
        for r in it:
            if r[i] and r[o]:
                s = out.setdefault("gem:" + str(r[i]), [])
                for n in str(r[o]).split(";"):
                    n = n.strip()
                    if n and n not in s:
                        s.append(n)
    json.dump(out, open(OPS, "w"))
    return out


def names():
    out = {e["id"]: e["name"] for e in J(f"{BE}/data/company-intel/registry/entities.json")["entities"]}
    g = "/home/user/ci/work/gleif-owner-names.json"  # GLEIF legal names (CC0) for owners outside the registry
    if os.path.exists(g):
        for lei, n in J(g).items(): out.setdefault("lei:" + lei, n)
    w = "/home/user/ci/work/wikidata-owner-labels.json"
    if os.path.exists(w):
        for q, n in J(w).items(): out.setdefault("q:" + q, n)
    return out


def country_codes():
    sys.path.insert(0, f"{BE}/tools/companies/intel")
    from common import Countries
    from pathlib import Path
    wb = Path(f"{BE}/data/company-intel/wb-countries.json")
    C = Countries(wb if wb.exists() else Path("/home/user/ci/raw/wb-countries.json"))
    src = open(f"{BE}/tools/companies/intel/package.py").read()
    i = src.index("GEM_CC = {"); gem_cc = eval(src[i + 9: src.index("}", i) + 1])
    return lambda name: gem_cc.get(name) or C.iso2(name)


def records():
    to_cc = country_codes()
    nm, ops = names(), gem_operators()
    gst = {"operational": "o", "under_construction": "c", "announced": "a", "closed": "x"}
    for r in J(f"{F}/gem-power.json")["facilities"]:
        if "transitionzero" in json.dumps(r).lower():
            continue
        ov = [{"id": o["id"], "name": nm.get(o["id"], o["id"]), "evidence": o.get("via")} for o in r["owners_verified"]]
        yield dict(cty=to_cc(r.get("country")), id=r["id"], src="gem", name=r["name"], kind="pw", sub=r["fuel"], la=r["la"], lo=r["lo"],
                   approx=r.get("location_accuracy") != "exact", st=gst.get(r["status_code"], "o"),
                   status_label=r["status"], mw=r["capacity_mw"], mw_op=r["capacity_operating_mw"],
                   start=r["first_start_year"], ov=ov, op=ops.get(r["id"], []),
                   unconf=r["owner_names_unverified"] if not ov else [n for n in r["owner_names_unverified"]],
                   url=r["source_url"], url_type="secondary (GEM.wiki)")
    kept = set(J(f"{F}/dedupe-gem-gppd.json")["gppd_kept"])
    for r in J(f"{F}/power-plants.json")["facilities"]:
        if r["id"] not in kept:
            continue
        yield dict(cty=r.get("iso2") or to_cc(r.get("country")) or ("AQ" if r.get("country") == "Antarctica" else None), id=r["id"], src="gppd", name=r["name"], kind="pw", sub=r["fuel"], la=r["la"], lo=r["lo"], approx=False,
                   st="o", status_label=r["status_display"], mw=r["capacity_mw"], start=r.get("commissioned"),
                   ov=[{"id": o["id"], "name": nm.get(o["id"], o["id"]), "evidence": o.get("via")} for o in r["owners_verified"]],
                   op=[], unconf=[r["owner_name"]] if r.get("owner_name") else [],
                   url=f"https://www.wikidata.org/wiki/{r['verification']['wikidata']}" if r.get("verification") else None,
                   url_type="corroboration (Wikidata)" if r.get("verification") else None)
    for f, src in (("sites-airports.json", "oa"), ("sites-mines-mrds.json", "mrds"), ("denue-mx.json", "denue")):
        for r in J(f"{F}/{f}")["facilities"]:
            st = "x" if r.get("status_code") in ("historical_record", "historical") else "o"
            yield dict(cty=r.get("iso2"), id=r["id"], src=src, name=r["name"], kind=KIND.get(r["kind"], "fc"),
                       sub=", ".join(r.get("commodities") or []) or r.get("activity") or r.get("size"),
                       la=r["la"], lo=r["lo"], approx=False, st=st,
                       status_label=r.get("status_display") or r.get("status"), ov=[],
                       op=[r["operator_name"]] if r.get("operator_name") else [], unconf=[],
                       url=r.get("source_url") or (f"https://ourairports.com/airports/{r['id'][3:]}/" if src == "oa" else None),
                       url_type="official record" if src in ("mrds", "denue") else ("source page" if src == "oa" else None))


def card(r):
    c = {"id": r["id"], "n": r["name"], "k": r["kind"], "sub": r["sub"], "s": r["st"], "sl": r["status_label"],
         "loc": "approximate" if r["approx"] else "exact", "src": r["src"], "cty": r["cty"]}
    for k in ("mw", "mw_op", "start"):
        if r.get(k):
            c[k] = r[k]
    if r["ov"]: c["owners_verified"] = r["ov"]
    if r["op"]: c["operators_reported"] = r["op"]
    if r["unconf"] and not r["ov"]: c["ownership_unconfirmed"] = r["unconf"]
    if r["url"]: c["url"], c["url_type"] = r["url"], r["url_type"]
    return c


def main():
    R = [r for r in records() if r["la"] is not None and r["lo"] is not None]
    os.makedirs(f"{OUT}/p", exist_ok=True); os.makedirs(f"{OUT}/t", exist_ok=True)
    for d in ("p", "t"):
        for x in os.listdir(f"{OUT}/{d}"): os.remove(f"{OUT}/{d}/{x}")
    tiles = collections.defaultdict(list)
    for r in R:
        tiles[(min(5, int((r["la"] + 90) // 30)), min(11, int((r["lo"] + 180) // 30)))].append(r)
    index, files = {}, 0
    for (row, col), L in sorted(tiles.items()):
        L.sort(key=lambda r: r["id"])
        xy = []
        for r in L:
            xy += [round(r["la"], 4), round(r["lo"], 4), r["kind"], r["st"], (1 if r["approx"] else 0) | (2 if r["ov"] else 0)]
        key = f"{row}_{col}"
        json.dump({"batch": BATCH, "published": False, "xy": xy}, open(f"{OUT}/p/{key}.json", "w"), separators=(",", ":"))
        chunks, cur, size, start = [], [], 2, 0
        for r in L:
            s = json.dumps(card(r), ensure_ascii=False, separators=(",", ":"))
            if cur and size + len(s.encode()) + 1 > CAP:
                chunks.append((start, cur)); start += len(cur); cur, size = [], 2
            cur.append(s); size += len(s.encode()) + 1
        if cur: chunks.append((start, cur))
        for i, (st, c) in enumerate(chunks):
            open(f"{OUT}/t/{key}_{i}.json", "w").write('{"from":%d,"rows":[%s]}' % (st, ",".join(c)))
        index[key] = {"n": len(L), "t": [[st, st + len(c)] for st, c in chunks]}
        files += 1 + len(chunks)
    for lvl, cell in (("c0", 12), ("c1", 4), ("c2", 1)):
        g = collections.defaultdict(lambda: [0, 0, 0, collections.Counter()])
        for r in R:
            k = (math.floor(r["la"] / cell), math.floor(r["lo"] / cell)); a = g[k]
            a[0] += r["la"]; a[1] += r["lo"]; a[2] += 1; a[3][r["kind"]] += 1
        json.dump([[round(a[0] / a[2], 3), round(a[1] / a[2], 3), a[2], dict(a[3])] for a in g.values()],
                  open(f"{OUT}/{lvl}.json", "w"), separators=(",", ":"))
    files += 3
    cov = collections.Counter(); bysrc = collections.defaultdict(collections.Counter)
    for r in R:
        b = bysrc[r["src"]]; b["records"] += 1
        for k, v in (("exact_coordinates", not r["approx"]), ("approximate_coordinates", r["approx"]),
                     ("owner_verified", bool(r["ov"])), ("operator_reported", bool(r["op"])),
                     ("ownership_unconfirmed", bool(r["unconf"]) and not r["ov"]), ("capacity", bool(r.get("mw"))),
                     ("source_link", bool(r["url"])), ("official_document", r.get("url_type") == "official record"),
                     ("licensed_site_photo", False), ("status_" + r["st"], True)):
            if v: b[k] += 1
    manifest = {"schema": "facilities-2c/1", "batch": BATCH, "published": False, "records": len(R), "files": files,
                "tile_deg": 30, "detail_cap_bytes": CAP, "tiles": index,
                "xy": ["lat", "lon", "kind", "status", "flags"], "flags": {"1": "approximate coordinates", "2": "owner verified by LEI/Wikidata ID"},
                "status": STATUS_TEXT,
                "kinds": {"pw": "power plant", "ap": "airport", "mn": "mine", "fc": "factory",
                          "reserved": {"st": "steel", "cm": "cement", "lng": "LNG terminal", "gp": "gas pipeline", "op": "oil pipeline",
                                       "cl": "coal mine", "tr": "transmission", "pt": "port", "rf": "refinery", "pg": "programme"}},
                "sources": SRC, "excluded": "GEM TransitionZero-sourced units (CC BY-NC 4.0): 18,732 units",
                "coverage": {k: dict(v) for k, v in bysrc.items()}}
    json.dump(manifest, open(f"{OUT}/manifest.json", "w"), indent=1)
    print(len(R), "records", files, "files"); print(json.dumps(manifest["coverage"], indent=0)[:2500])


if __name__ == "__main__":
    main()

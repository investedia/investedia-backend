"""Deterministic infrastructure data-quality and coverage audit (no network, no AI).

Reads the Release 2 / 2c layers and the frontend project files and writes
data/facilities/audit-coverage.json. Coverage = share of records where the field
is present and non-empty. 'Verified' means independently corroborated (owner by
LEI/Wikidata ID, or site matched to a second source); everything else is
source-reported.
"""
import json, os, sys, collections

BE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FE = os.environ.get("FRONTEND", os.path.join(os.path.dirname(BE), "investedia-frontend"))
GIPT = os.environ.get("GIPT_XLSX", "/home/user/ci/dl/gem/Global.Integrated.Power.September.2026.V2.xlsx")
FIELDS = ["owner_verified", "owner_reported", "operator", "coordinates", "coord_exact",
          "capacity", "status", "construction_date", "completion_date", "investment_value",
          "official_document", "secondary_source_url", "licensed_site_photo", "independently_verified"]


def load(p):
    return json.load(open(p))


def rows(d):
    if isinstance(d, list):
        return d
    for k in ("facilities", "projects", "items", "programmes"):
        if isinstance(d.get(k), list):
            return d[k]
    return []


def has(v):
    return v not in (None, "", [], {}, 0)


def gipt_extra():
    """Operator and start year by GEM location ID from the workbook (optional)."""
    try:
        import openpyxl
    except ImportError:
        return {}
    if not os.path.exists(GIPT):
        return {}
    wb = openpyxl.load_workbook(GIPT, read_only=True)
    out = {}
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        hdr = next(it, None)
        if not hdr or "GEM location ID" not in hdr:
            continue
        ix = {h: i for i, h in enumerate(hdr)}
        for r in it:
            lid = r[ix["GEM location ID"]]
            if not lid:
                continue
            e = out.setdefault("gem:" + str(lid), {"op": False, "start": False, "retired": False})
            if "Operator(s)" in ix and has(r[ix["Operator(s)"]]): e["op"] = True
            if "Start year" in ix and has(r[ix["Start year"]]): e["start"] = True
            if "Retired year" in ix and has(r[ix["Retired year"]]): e["retired"] = True
    return out


def tally(name, recs, f, licence, kind):
    c = collections.Counter()
    status = collections.Counter()
    for r in recs:
        v = f(r)
        status[v.pop("_status", "unknown")] += 1
        for k in FIELDS:
            if v.get(k):
                c[k] += 1
    n = len(recs)
    return {"layer": name, "kind": kind, "licence": licence, "records": n,
            "status": dict(status.most_common()),
            "coverage": {k: {"n": c[k], "pct": round(100 * c[k] / n, 1) if n else 0} for k in FIELDS}}


def main():
    out = []
    gx = gipt_extra()
    gem = rows(load(f"{BE}/data/facilities/gem-power.json"))
    out.append(tally("GEM Global Integrated Power (Sept 2026)", gem, lambda r: {
        "_status": r.get("status_code"),
        "owner_verified": has(r.get("owners_verified")),
        "owner_reported": has(r.get("owner_names_unverified")) or has(r.get("owners_verified")),
        "operator": gx.get(r["id"], {}).get("op"),
        "coordinates": r.get("la") is not None,
        "coord_exact": r.get("location_accuracy") == "exact",
        "capacity": has(r.get("capacity_mw")),
        "status": has(r.get("status_code")),
        "construction_date": False,  # GIPT has no construction-start column
        "completion_date": has(r.get("first_start_year")) or gx.get(r["id"], {}).get("start"),
        "secondary_source_url": has(r.get("source_url")),
        "independently_verified": has(r.get("owners_verified")),
    }, "CC BY 4.0 (TZ rows excluded)", "power"))

    dd = load(f"{BE}/data/facilities/dedupe-gem-gppd.json")
    kept = set(dd.get("gppd_kept") or [])
    gppd = [r for r in rows(load(f"{BE}/data/facilities/power-plants.json")) if r["id"] in kept]
    out.append(tally("WRI GPPD not in GEM", gppd, lambda r: {
        "_status": r.get("status"),
        "owner_verified": has(r.get("owners_verified")),
        "owner_reported": has(r.get("owner_name")) or has(r.get("owners_verified")),
        "coordinates": r.get("la") is not None, "coord_exact": True,
        "capacity": has(r.get("capacity_mw")), "status": True,
        "completion_date": has(r.get("commissioned")),
        "independently_verified": has(r.get("verification")) or has(r.get("owners_verified")),
    }, "CC BY 4.0", "power"))

    out.append(tally("INEGI DENUE Mexico (251+ staff)", rows(load(f"{BE}/data/facilities/denue-mx.json")), lambda r: {
        "_status": r.get("status"), "operator": has(r.get("operator_name")),
        "owner_reported": False, "coordinates": r.get("la") is not None, "coord_exact": True,
        "status": True, "official_document": True,  # national statistical register entry
    }, "INEGI free use with attribution", "industrial"))

    out.append(tally("OurAirports", rows(load(f"{BE}/data/facilities/sites-airports.json")), lambda r: {
        "_status": r.get("status_code"), "operator": has(r.get("operator_name")),
        "coordinates": True, "coord_exact": True, "status": True,
    }, "Public domain", "airport"))

    out.append(tally("USGS MRDS mines", rows(load(f"{BE}/data/facilities/sites-mines-mrds.json")), lambda r: {
        "_status": r.get("status_code"), "operator": has(r.get("operator_name")),
        "coordinates": True, "coord_exact": True, "status": True,
        "official_document": has(r.get("source_url")),
    }, "Public domain", "mine"))

    out.append(tally("World Bank programmes", rows(load(f"{BE}/data/projects/worldbank/programmes.json")), lambda r: {
        "_status": r.get("status"), "operator": has(r.get("implementing_agency")),
        "owner_reported": has(r.get("borrower")),
        "coordinates": bool((r.get("location") or {}).get("point")), "status": has(r.get("status")),
        "construction_date": has(r.get("approved")), "completion_date": has(r.get("closing")),
        "investment_value": has(r.get("commitment_usd")) or has(r.get("project_cost_usd")),
        "official_document": has((r.get("source") or {}).get("url")),
    }, "CC BY 4.0", "programme"))

    # Frontend curated project files (already live; audited, not changed)
    g = f"{FE}/assets/globe"
    def photo_ok(imgs):
        imgs = imgs if isinstance(imgs, list) else ([imgs] if imgs else [])
        out = []
        for i in imgs:  # Sentinel before/now pairs are site-specific satellite crops
            out += [v for v in i.values() if isinstance(v, dict)] if isinstance(i, dict) and ("now" in i or "before" in i) else [i]
        return any(isinstance(i, dict) and (i.get("licence") or i.get("credit")) and i.get("depicts_site") is not False for i in out)
    if os.path.exists(f"{g}/projects-invest.json"):
        out.append(tally("Frontend: projects-invest", rows(load(f"{g}/projects-invest.json")), lambda r: {
            "_status": r.get("stage"), "owner_reported": has(r.get("exposures")) or has(r.get("other_owners")),
            "coordinates": r.get("lat") is not None, "coord_exact": r.get("precision") in ("exact", "site"),
            "capacity": has(r.get("mw")), "status": has(r.get("stage")),
            "completion_date": has(r.get("expected_year")) or has(r.get("expected")),
            "investment_value": has(r.get("cost")),
            "official_document": has(r.get("source")) or has(r.get("eia_status")),
            "licensed_site_photo": photo_ok(r.get("images")),
        }, "mixed (per-item sources)", "project"))
    if os.path.exists(f"{g}/projects-datacenters.json"):
        out.append(tally("Frontend: projects-datacenters", rows(load(f"{g}/projects-datacenters.json")), lambda r: {
            "_status": r.get("stage"), "owner_reported": has(r.get("exposure")),
            "coordinates": r.get("lat") is not None, "coord_exact": r.get("precision") in ("exact", "site"),
            "capacity": has(r.get("capacity")), "status": has(r.get("stage")),
            "completion_date": has(r.get("target_open")), "investment_value": has(r.get("capex_usd_m")),
            "official_document": has(r.get("sources")), "licensed_site_photo": photo_ok(r.get("images")),
        }, "mixed (per-item sources)", "project"))
    if os.path.exists(f"{g}/projects-featured.json"):
        out.append(tally("Frontend: projects-featured", rows(load(f"{g}/projects-featured.json")), lambda r: {
            "_status": r.get("stage"), "coordinates": r.get("lat") is not None, "status": has(r.get("stage")),
            "completion_date": has(r.get("milestones")), "official_document": has(r.get("sources")),
            "licensed_site_photo": photo_ok(r.get("photo")),
            "independently_verified": r.get("review_status") in ("reviewed", "verified"),
        }, "mixed (per-item sources)", "project"))
    if os.path.exists(f"{g}/projects.json"):
        out.append(tally("Frontend: projects (globe index)", rows(load(f"{g}/projects.json")), lambda r: {
            "_status": r.get("validation_status"), "coordinates": r.get("la") is not None,
            "capacity": has(r.get("cap")), "secondary_source_url": has(r.get("src")),
            "independently_verified": r.get("validation_status") in ("verified", "validated"),
        }, "mixed", "project"))

    # Priority queue for enrichment (deterministic ranking)
    pri = collections.Counter()
    for r in gem:
        s, mw, fuel = r.get("status_code"), r.get("capacity_mw") or 0, (r.get("fuel") or "").lower()
        if s in ("announced", "under_construction"): pri["P1 announced/under construction"] += 1
        if "nuclear" in fuel and s != "closed": pri["P2 nuclear (not closed)"] += 1
        if any(k in fuel for k in ("solar", "wind", "hydro")) and mw >= 500: pri["P3 renewables >=500 MW"] += 1
        if mw >= 1000 and s in ("announced", "under_construction"): pri["P1a pipeline >=1 GW"] += 1
    res = {"schema": "infra-audit/1", "generated": "deterministic", "layers": out, "priority_pools": dict(pri)}
    p = f"{BE}/data/facilities/audit-coverage.json"
    json.dump(res, open(p, "w"), indent=1)
    for l in out:
        print(l["layer"], l["records"], {k: v["n"] for k, v in l["coverage"].items() if v["n"]})
    print(dict(pri))


if __name__ == "__main__":
    main()

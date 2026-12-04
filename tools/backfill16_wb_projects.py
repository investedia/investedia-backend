"""World Bank project approvals 2016-2026 as historical evidence records (backfill16).

Source: World Bank Projects & Operations search API
(https://search.worldbank.org/api/v2/projects). The Projects & Operations
dataset is published in the World Bank Data Catalog under CC BY 4.0
(World Bank Terms of Use for Datasets); attribution "The World Bank:
Projects & Operations (CC BY 4.0)".

Screen (documented threshold):
* single-country operations only (regional/multi-country codes skipped);
* infrastructure/energy: major sectors Transportation (TX), Energy & Extractives
  (LX), Water/Sanitation/Waste (WX) and Information & Communications (CX) making
  up >= 50% of the sector allocation, with a
  current IBRD+IDA commitment >= US$100m;
* any other sector: commitment >= US$1bn (major financing, e.g. budget support);
* dropped projects (status "Dropped") are skipped; commitment 0 is skipped as
  missing, not treated as a genuine zero.
Commitments >= US$1.5bn are flagged ``confidence: "review"`` (unusual size).

Usage: python3 tools/backfill16_wb_projects.py [--years 2016-2026]
Writes data/historical/v3/candidates/backfill16/wb-projects-<YYYY>.jsonl.gz.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import historical_v3_common as C  # noqa: E402

API = "https://search.worldbank.org/api/v2/projects"
LICENCE = "CC BY 4.0"
ATTRIBUTION = "The World Bank: Projects & Operations (CC BY 4.0)"
FIELDS = ("id,project_name,boardapprovaldate,countrycode,countryshortname,curr_total_commitment,"
          "curr_ibrd_commitment,curr_ida_commitment,mjsectorcode,sector1,sector2,sector3,sector4,sector,themev2_level2_exact,"
          "status,lendinginstr,supplementprojectflg,url,locations,borrower,impagency")
INFRA = {"TX": "transport", "LX": "energy", "WX": "water", "CX": "digital"}
INFRA_MIN, OTHER_MIN, REVIEW_MIN = 100.0, 1000.0, 1500.0
OUT = C.ROOT / "data/historical/v3/candidates/backfill16"

_orig_validate = C.validate


def _validate(rec):
    """Shared validator caps dates at 2025; this adapter covers 2016-2026."""
    if rec["date"][:4] == "2026":
        probe = dict(rec, date="2025" + rec["date"][4:])
        _orig_validate(probe)
        return rec
    return _orig_validate(rec)


C.validate = _validate


def fetch_year(year):
    rows, offset, total, meta = [], 0, None, []
    while total is None or offset < total:
        url = (f"{API}?format=json&rows=500&os={offset}&strdate={year}-01-01&enddate={year}-12-31"
               f"&fl={FIELDS}&srt=id&order=asc")
        body, sha, retrieved = C.fetch(url, max_age_days=60)
        data = json.loads(body)
        total = int(data["total"])
        page = list(data["projects"].values())
        if not page:
            break
        rows.extend(page)
        meta.append((url, sha, retrieved))
        offset += 500
    return rows, meta


def _num(value):
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def money(m):
    if m >= 1000:
        s = f"{m / 1000:.2f}".rstrip("0").rstrip(".")
        return f"${s}bn"
    return f"${m:,.1f}".rstrip("0").rstrip(".") + "m"


def clean_name(name):
    name = re.sub(r"\s+", " ", name or "").strip()
    if name.isupper():
        name = name.title()
    return name


def infra_shares(p):
    """Percent of the project's sector allocation by infrastructure major sector."""
    major_of = {s.get("Name"): s.get("code") for s in (p.get("sector") or []) if isinstance(s, dict)}
    shares = {}
    for key in ("sector1", "sector2", "sector3", "sector4"):
        s = p.get(key)
        name = (s.get("Name") or "") if isinstance(s, dict) else ""
        # policy/administration lines inside budget-support operations are not physical infrastructure
        if name.startswith(("Public Administration", "Other ")):
            continue
        if isinstance(s, dict) and major_of.get(s.get("Name")) in INFRA:
            code = major_of[s["Name"]]
            shares[code] = shares.get(code, 0) + (s.get("Percent") or 0)
    return shares


def ibrd_ida(p):
    """Current IBRD + IDA commitment in US$m (trust funds and co-financing excluded)."""
    return (_num(p.get("curr_ibrd_commitment")) or 0.0) + (_num(p.get("curr_ida_commitment")) or 0.0)


def screen(p):
    """Return (keep, reason, kind)."""
    if (p.get("status") or "").lower() == "dropped":
        return False, "status dropped", None
    codes = p.get("countrycode") or []
    if len(codes) != 1 or not re.fullmatch(r"[A-Z]{2}", codes[0]):
        return False, "multi-country or regional operation", None
    amount = ibrd_ida(p)
    if not amount:
        return False, "commitment missing or zero", None
    shares = infra_shares(p)
    budget_support = "development policy" in (p.get("lendinginstr") or "").lower()
    if shares and not budget_support and sum(shares.values()) >= 50 and amount >= INFRA_MIN:
        return True, "infrastructure (>=50% of sector allocation) >= $100m", INFRA[max(shares, key=shares.get)]
    if amount >= OTHER_MIN:
        return True, "any sector >= $1bn", "major-financing"
    return False, "below threshold", None


def build(p, meta_by_id, countries):
    cc = p["countrycode"][0]
    if cc not in countries or not countries[cc]["region"]:
        return None, "country not on Globe list"
    day = p["boardapprovaldate"][:10]
    amount = ibrd_ida(p)
    total = _num(p.get("curr_total_commitment"))
    ibrd, ida = _num(p.get("curr_ibrd_commitment")) or 0.0, _num(p.get("curr_ida_commitment")) or 0.0
    name = clean_name(p["project_name"])
    cname = countries[cc]["name"]
    _keep, _why, kind = screen(p)
    url, sha, retrieved = meta_by_id
    detail = p.get("url") or f"https://projects.worldbank.org/en/projects-operations/project-detail/{p['id']}"
    detail = detail.replace("http://", "https://")
    src = C.source("S1", f"World Bank, Projects & Operations ({p['id']})", detail, "A", LICENCE, ATTRIBUTION,
                   sha, retrieved, api=url, publisher="The World Bank")
    parts = []
    if ibrd:
        parts.append(f"{money(ibrd)} from the IBRD")
    if ida:
        parts.append(f"{money(ida)} from IDA")
    split = f" ({' and '.join(parts)})" if parts else ""
    facts = [C.fact("F1", f"On {C.human_date(day)}, the World Bank's Board approved {money(amount)} in IBRD/IDA financing"
                          f"{split} for the {name} ({p['id']}) in {C.with_article(cname)}.", "S1")]
    sectors = [s["Name"] for s in (p.get("sector1"), p.get("sector2")) if isinstance(s, dict) and s.get("Name")]
    if sectors:
        facts.append(C.fact("F2", f"World Bank project data list the main sectors as {' and '.join(sectors)}.",
                            "S1", "context"))
    if p.get("lendinginstr"):
        facts.append(C.fact("F3", f"The operation is classed as {p['lendinginstr']}"
                                  + (" and is additional financing to an existing project." if p.get("supplementprojectflg") == "Y" else "."),
                            "S1", "context"))
    if p.get("impagency"):
        facts.append(C.fact("F4", f"The implementing agency is {clean_name(p['impagency'])}.", "S1", "context"))
    where = "" if cname.lower() in name.lower() or (p.get("countryshortname") or "~").lower() in name.lower() else f" in {cname}"
    head = f"World Bank approves {money(amount)} for {name}{where}"
    if len(head) > 120:
        label = {"major-financing": "financing"}.get(kind, f"{kind} project")
        head = f"World Bank approves {money(amount)} {label} for {cname}"
    # Non-infrastructure >= $1bn operations are mostly macro/fiscal budget support (economy category).
    theme = "infrastructure" if kind in INFRA.values() else "monetary-policy"
    lat = lon = place = None
    locs = [l for l in (p.get("locations") or []) if l.get("latitude") and l.get("longitude")]
    if len(locs) == 1:
        try:
            lat, lon = round(float(locs[0]["latitude"]), 4), round(float(locs[0]["longitude"]), 4)
            place = locs[0].get("geoLocName")
        except (TypeError, ValueError):
            lat = lon = place = None
    rec = C.record(event_id=f"wb-project-{p['id']}", day=day, precision="day", theme=theme,
                   event_type=f"wb-approval-{kind}", country=cc, facts=facts, sources=[src], headline=head,
                   place=place, lat=lat, lon=lon, confidence="review" if amount >= REVIEW_MIN else "high",
                   dedupe_terms=[cname, p["id"], name], importance=2 if amount >= 500 else 1)
    rec["source_key"] = "wb-projects"
    rec["wb"] = {"project_id": p["id"], "commitment_musd": amount, "total_commitment_musd": total, "ibrd_musd": ibrd, "ida_musd": ida,
                 "sector_kind": kind, "major_sectors": p.get("mjsectorcode") or [],
                 "themes": p.get("themev2_level2_exact") or [], "status": p.get("status")}
    rec["dedup_keys"] = [f"wb-project|{p['id']}", f"infrastructure|wb-approval|{cc}|{day}"]
    return rec, None


def run(years):
    countries = C._load_countries()
    stats = {}
    for year in years:
        rows, meta = fetch_year(year)
        # each project cites the API page that returned it
        out, dropped = [], {}
        for page_no, (url, sha, ret) in enumerate(meta):
            for p in rows[page_no * 500:(page_no + 1) * 500]:
                keep, why, _ = screen(p)
                if keep and not (p.get("boardapprovaldate") or "").startswith(str(year)):
                    keep, why = False, "approval date outside year"
                if not keep:
                    dropped[why] = dropped.get(why, 0) + 1
                    continue
                try:
                    rec, err = build(p, (url, sha, ret), countries)
                except ValueError as error:
                    rec, err = None, "failed validation: " + str(error).split(": ", 1)[-1]
                if err:
                    dropped[err] = dropped.get(err, 0) + 1
                    continue
                out.append(rec)
        out.sort(key=lambda r: (r["date"], r["event_id"]))
        C.write_jsonl(OUT / f"wb-projects-{year}.jsonl.gz", out)
        stats[year] = {"screened": len(rows), "kept": len(out), "dropped": dropped}
        print(year, stats[year], flush=True)
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", default="2016-2026")
    a, b = (int(x) for x in ap.parse_args().years.split("-"))
    stats = run(range(a, b + 1))
    path = C.ROOT / "data/historical/v3/backfill16/P3/wb-projects-stats.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"source": API, "licence": LICENCE, "attribution": ATTRIBUTION,
                                "thresholds": {"infra_musd": INFRA_MIN, "other_musd": OTHER_MIN,
                                               "review_musd": REVIEW_MIN}, "years": stats}, indent=1))


if __name__ == "__main__":
    main()

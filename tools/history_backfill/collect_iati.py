"""IATI development-finance activities as backfill source items (no model calls).

Two routes to the same records:
* ``--via dportal``   d-portal.org (reachable from the cloud sessions; it is the route
                      the published IATI batches and the Context Enrichment tools use);
* ``--via datastore`` the IATI Datastore at iatidatastore.iatistandard.org (blocked in
                      the cloud sessions; run it from GitHub Actions, see
                      .github/workflows/history-backfill-collect.yml). An optional free
                      key is read from IATI_API_KEY. Used to cross-check d-portal.

Licence verdicts (owner direction 17 Dec 2026, stand-in review): IATI is allowed with
attribution per publisher licence. EBRD (ODC-BY) stays held for new material.

Screen (documented, economically significant only):
* single-country activity (one recipient country at 100%);
* start date (IATI activity-date type 2 "actual start"; d-portal's day_start
  until verified) between 2000-01-01 and 2025-12-31;
* commitment >= US$50m, or >= 0.25% of the recipient's GDP that year and >= US$5m
  (World Bank NY.GDP.MKTP.CD via coverage.json).
Verification: for kept items the activity XML is read once to confirm an actual
start date (type 2); items without one stay "needs-verification".

    python tools/history_backfill/collect_iati.py --via dportal --coverage OUT/coverage.json --out DIR
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import hb_common as H

PUBLISHERS = {
    # reporting_ref: (name, licence, verdict)
    "XM-DAC-46002": ("African Development Bank", "CC BY", "allowed"),
    "XM-DAC-46004": ("Asian Development Bank", "CC BY", "allowed"),
    "XM-DAC-46025": ("Islamic Development Bank", "CC BY", "allowed"),
    "XM-DAC-46012": ("IDB Invest", "CC BY", "allowed"),
    "GB-COH-03877777": ("British International Investment", "CC BY", "allowed"),
    "XM-DAC-46027": ("FONPLATA", "CC BY", "allowed"),
    "US-GOV-22": ("US International Development Finance Corporation", "CC0", "allowed"),
    "XI-IATI-EBRD": ("European Bank for Reconstruction and Development", "ODC-BY", "held"),
}
EPOCH = date(1970, 1, 1)
MIN_ABS, MIN_GDP_SHARE, MIN_FLOOR = 50e6, 0.0025, 5e6


def day(n):
    return (EPOCH + timedelta(days=int(n))).isoformat() if n is not None else None


def dportal_rows(ref):
    sel = "aid,reporting_ref,title,day_start,day_end,status_code,commitment,spend,country_code,country_percent"
    url = f"https://d-portal.org/q.json?from=act,country&reporting_ref={urllib.parse.quote(ref)}&select={sel}&limit=-1"
    body, sha, when = H.fetch(url, max_age_days=30, timeout=180)
    rows = json.loads(body)["rows"]
    for r in rows:
        r["_api"], r["_sha"], r["_when"] = url, sha, when
        r["start"] = day(r.get("day_start"))
    return rows


def datastore_rows(ref):
    """Same fields from the IATI Datastore (run where the host is reachable)."""
    base = "https://iatidatastore.iatistandard.org/api/activity/select"
    fl = ("iati_identifier,reporting_org_ref,title_narrative,activity_date_start_actual,activity_date_start_planned,"
          "activity_status_code,recipient_country_code,recipient_country_percentage,transaction_value_usd_sum_commitment")
    headers = {"User-Agent": H.USER_AGENT}
    if os.environ.get("IATI_API_KEY"):
        headers["Ocp-Apim-Subscription-Key"] = os.environ["IATI_API_KEY"]
    out, start = [], 0
    while True:
        q = urllib.parse.urlencode({"q": f'reporting_org_ref:"{ref}"', "fl": fl, "wt": "json", "rows": 1000,
                                    "start": start})
        req = urllib.request.Request(f"{base}?{q}", headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read())
        docs = data["response"]["docs"]
        for d in docs:
            cc = d.get("recipient_country_code") or []
            pc = d.get("recipient_country_percentage") or [100] * len(cc)
            for c, p in zip(cc, pc):
                out.append({"aid": d["iati_identifier"], "reporting_ref": ref,
                            "title": (d.get("title_narrative") or [""])[0],
                            "start": (d.get("activity_date_start_actual") or d.get("activity_date_start_planned")
                                      or [None])[0], "start_type": "2" if d.get("activity_date_start_actual") else "1",
                            "status_code": d.get("activity_status_code"), "commitment":
                            d.get("transaction_value_usd_sum_commitment"), "country_code": c, "country_percent": p,
                            "_api": f"{base}?{q}", "_sha": None, "_when": date.today().isoformat()})
        start += len(docs)
        if not docs or start >= data["response"]["numFound"]:
            break
    return out


def verify_actual_start(aid, pause=0.2):
    """Read the activity XML once; return (actual_start_date or None, xml_url, sha)."""
    url = "https://d-portal.org/q.xml?aid=" + urllib.parse.quote(aid)
    try:
        body, sha, _ = H.fetch(url, max_age_days=60, pause=pause, timeout=120)
    except Exception as error:  # record stays needs-verification
        return None, url, f"error: {error}"
    m = re.search(r'<activity-date[^>]*iso-date="(\d{4}-\d{2}-\d{2})"[^>]*type="2"', body) or \
        re.search(r'<activity-date[^>]*type="2"[^>]*iso-date="(\d{4}-\d{2}-\d{2})"', body)
    return (m.group(1) if m else None), url, sha


def screen(rows, gdp_musd):
    by_aid = {}
    for r in rows:
        by_aid.setdefault(r["aid"], []).append(r)
    kept, dropped = [], {}

    def drop(why):
        dropped[why] = dropped.get(why, 0) + 1

    for aid, group in by_aid.items():
        r = group[0]
        if len(group) != 1 or (r.get("country_percent") not in (None, 100, 100.0)):
            drop("multi-country")
            continue
        if not r.get("start") or not ("2000-01-01" <= r["start"] <= "2025-12-31"):
            drop("start outside 2000-2025 or missing")
            continue
        amount = float(r.get("commitment") or 0)
        if amount <= 0:
            drop("no commitment")
            continue
        cc = (r.get("country_code") or "").upper()
        g = (gdp_musd.get(cc) or {}).get(r["start"][:4])
        share = amount / (g * 1e6) if g else None
        if amount >= MIN_ABS or (share and share >= MIN_GDP_SHARE and amount >= MIN_FLOOR):
            r["gdp_share"] = share
            kept.append(r)
        else:
            drop("below threshold")
    return kept, dropped


def money(v):
    return f"${v / 1e9:.2f}bn".replace(".00bn", "bn") if v >= 1e9 else f"${v / 1e6:,.0f} million"


def to_item(r, verified, xml_url, xml_sha):
    name, lic, verdict = PUBLISHERS[r["reporting_ref"]]
    cc = (r.get("country_code") or "").upper()
    title = re.sub(r"\s+", " ", r.get("title") or "").strip()
    if title.isupper():                       # cleaning: all-caps IATI titles
        title = re.sub(r"\b(Prc|Ii|Iii|Iv|Sme|Smes|Ppp|Mff)\b", lambda m: m.group(1).upper(), title.title())
    date_ = verified or r["start"]
    page = "https://d-portal.org/ctrack.html#view=act&aid=" + urllib.parse.quote(r["aid"])
    return {
        "schema": "investedia.history-backfill-item/v1",
        "event_id": f"iati-{r['aid']}",
        "source_key": "iati",
        "source": f"IATI ({name})",
        "source_id": "iati:" + r["aid"],
        "source_url": page,
        "api_url": r["_api"], "evidence_url": xml_url, "sha256": xml_sha if verified else r["_sha"],
        "retrieved_at": r["_when"],
        "licence": f"{name}, IATI data ({lic})",
        "licence_verdict": verdict,
        "date": date_, "date_precision": "day",
        "date_basis": "IATI actual start (activity-date type 2)" if verified else
                      "d-portal day_start (actual start not confirmed)",
        "country": cc, "countries": [cc],
        "entity": name, "entity_counterparty": title,
        "event_type": "iati-commitment", "event_subtype": "development-finance-commitment",
        "headline_seed": f"{name} {money(float(r['commitment']))} commitment: {title}"[:160],
        "facts": {"title": title, "reporting_org": name, "reporting_ref": r["reporting_ref"],
                  "commitment_usd": float(r["commitment"]), "spend_usd": r.get("spend"),
                  "status_code": r.get("status_code"), "start": r["start"], "actual_start_verified": verified,
                  "end": day(r.get("day_end")) if r.get("day_end") is not None else None,
                  "share_of_recipient_gdp": round(r["gdp_share"], 5) if r.get("gdp_share") else None},
        "amount_usd": float(r["commitment"]),
        "confidence": "high" if verified else "review",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--via", choices=["dportal", "datastore"], default="dportal")
    ap.add_argument("--coverage", help="coverage.json (GDP lookup); without it GDP is read from the World Bank API")
    ap.add_argument("--published-ids", help="optional file of iati:<aid> ids already published (skip verification)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-verify", action="store_true")
    a = ap.parse_args()
    if a.coverage:
        gdp = json.loads(Path(a.coverage).read_text())["scoring_inputs"]["gdp_musd"]
    else:
        import coverage as cov
        raw, _ = cov.load_gdp(H.countries())
        gdp = {c: {str(y): v / 1e6 for y, v in ys.items()} for c, ys in raw.items()}
    skip = set(Path(a.published_ids).read_text().split()) if a.published_ids else set()
    items, stats = [], {}
    for ref in PUBLISHERS:
        rows = dportal_rows(ref) if a.via == "dportal" else datastore_rows(ref)
        kept, dropped = screen(rows, gdp)
        n_ver = 0
        for r in kept:
            verified, xml_url, xml_sha = None, None, None
            if a.via == "datastore":
                verified = r["start"] if r.get("start_type") == "2" else None
            elif not a.no_verify and ("iati:" + r["aid"]) not in skip and PUBLISHERS[ref][2] != "held":
                verified, xml_url, xml_sha = verify_actual_start(r["aid"])
                n_ver += 1
            items.append(to_item(r, verified, xml_url, xml_sha))
        stats[ref] = {"rows": len(rows), "kept": len(kept), "xml_checked": n_ver, "dropped": dropped}
        print(ref, stats[ref], flush=True, file=sys.stderr)
    out = Path(a.out)
    H.write_jsonl(out / f"iati-{a.via}.jsonl.gz", items)
    H.write_json(out / f"iati-{a.via}-stats.json", {"via": a.via, "thresholds": {
        "min_usd": MIN_ABS, "min_gdp_share": MIN_GDP_SHARE, "floor_usd": MIN_FLOOR}, "publishers": stats})


if __name__ == "__main__":
    main()

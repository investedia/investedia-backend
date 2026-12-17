"""Find the SEC EDGAR filing behind candidate reference events (no model calls).

Some uncovered reference events (reference_events_candidates.json) are corporate events
whose primary record is an SEC filing. This looks each one up in EDGAR full-text search
(efts.sec.gov) within a narrow date window and keeps the filing only when the filer name
matches. Every result stays "needs-verification": the event came from added public
knowledge, and the match is automatic.

    python tools/history_backfill/resolve_reference_sec.py --out DIR
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse

import hb_common as H

# reference id -> (query, forms, start, end, filer name must contain, event_type, item that must be present)
SPECS = {
    "us-enron-2001": ('"Enron Corp"', "8-K", "2001-12-01", "2001-12-31", "ENRON CORP", "bankruptcy", None),
    "us-worldcom-2002": ('"WorldCom"', "8-K", "2002-07-20", "2002-08-10", "WORLDCOM INC", "bankruptcy", None),
    "us-bear-stearns-2008": ('"Bear Stearns"', "8-K", "2008-03-14", "2008-03-31", "BEAR STEARNS COMPANIES",
                             "deal-agreement", None),
    "us-gse-2008": ('"conservatorship"', "8-K", "2008-09-06", "2008-09-15", "FEDERAL NATIONAL MORTGAGE",
                    "conservatorship", None),
    "us-lehman-2008": ('"Lehman Brothers"', "8-K", "2008-09-14", "2008-09-25", "LEHMAN BROTHERS HOLDINGS INC",
                       "bankruptcy", "1.03"),
    "us-gm-2009": ('"General Motors"', "8-K", "2009-06-01", "2009-06-12", "GENERAL MOTORS CORP", "bankruptcy",
                   "1.03"),
    "us-alibaba-ipo-2014": ('"Alibaba"', "424B4", "2014-09-15", "2014-09-30", "ALIBABA GROUP", "ipo", None),
    "us-svb-2023": ('"Silicon Valley Bank"', "8-K", "2023-03-08", "2023-03-20", "SVB FINANCIAL", "bank-failure",
                    None),
    "ch-credit-suisse-2023": ('"UBS"', "6-K", "2023-03-19", "2023-03-24", "CREDIT SUISSE GROUP", "acquisition",
                              None),
}


def search(query, forms, start, end):
    params = {"q": query, "forms": forms, "dateRange": "custom", "startdt": start, "enddt": end}
    url = "https://efts.sec.gov/LATEST/search-index?" + urllib.parse.urlencode(params)
    body, sha, when = H.fetch(url, max_age_days=60, agent=H.SEC_USER_AGENT, pause=0.2)
    return json.loads(body)["hits"]["hits"], url, sha, when


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reference", default=str(H.Path(__file__).resolve().parent / "reference_events_candidates.json"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    events = {e["id"]: e for e in json.loads(H.Path(a.reference).read_text())["events"]}
    items, report = [], {}
    for rid, (q, forms, start, end, must, etype, item_code) in SPECS.items():
        ev = events[rid]
        hits, api, sha, when = search(q, forms, start, end)
        best = None
        for h in sorted(hits, key=lambda h: h["_source"]["file_date"]):
            s = h["_source"]
            names = " ".join(s.get("display_names") or []).upper()
            if must in names and (not item_code or item_code in (s.get("items") or [])):
                best = h
                break
        if not best:
            report[rid] = "no matching filing"
            continue
        s = best["_source"]
        adsh, doc = best["_id"].split(":", 1)
        cik = int(s["ciks"][0])
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{doc}"
        filer = s["display_names"][0].split("  (")[0].strip()
        items.append({
            "schema": "investedia.history-backfill-item/v1",
            "event_id": f"ref-sec-{rid}", "source_key": "sec", "source": "SEC EDGAR",
            "source_id": f"sec:{cik}:{adsh.replace('-', '')}", "source_url": url, "api_url": api,
            "sha256": sha, "retrieved_at": when,
            "licence": "US government work (public domain), SEC EDGAR", "licence_verdict": "allowed",
            "date": s["file_date"], "date_precision": "day", "date_basis": f"SEC filing date ({s['form']})",
            "country": ev["country"], "countries": [ev["country"]],
            "entity": filer, "entity_id": f"cik:{cik}",
            "event_type": etype, "headline_seed": f"{filer}: {ev['label']}",
            "facts": {"form": s["form"], "file_date": s["file_date"], "items": s.get("items"),
                      "accession": adsh, "reference_event": ev["label"]},
            "confidence": "review", "resolved_from_reference": rid,
        })
        report[rid] = f"{filer} {s['form']} {s['file_date']} {url}"
        print(rid, report[rid], file=sys.stderr)
    H.write_jsonl(H.Path(a.out) / "reference-sec.jsonl.gz", items)
    H.write_json(H.Path(a.out) / "reference-sec-report.json", report)


if __name__ == "__main__":
    main()

"""Fetch SEC EDGAR submissions (US public domain) for a list of CIKs. Resumable; 4 requests/s (SEC limit is 10/s).

  python3 tools/companies/intel/sec_fetch.py CIKS_JSON OUT_DIR
Keeps only registrant facts (name, former names, addresses, SIC, state/country of incorporation, tickers, exchanges,
website, last filings by form) - not the full filing list.
"""
import json, sys, time, urllib.request, urllib.error
from pathlib import Path
UA = "InvestediaCompanyIntel/1.0 research@investedia.invalid"

def slim(d):
    r = d["filings"]["recent"]
    forms = {}
    for f, dt in zip(r["form"], r["filingDate"]):
        forms.setdefault(f, dt)
    return {k: d.get(k) for k in ("cik", "name", "formerNames", "addresses", "sic", "sicDescription", "stateOfIncorporation",
            "stateOfIncorporationDescription", "tickers", "exchanges", "website", "investorWebsite", "category", "fiscalYearEnd", "ein", "entityType")} | {
            "last_by_form": forms, "last_filing": r["filingDate"][0] if r["filingDate"] else None}

def main(ciks, out):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    for c in json.load(open(ciks)):
        p = out / f"{c}.json"
        if p.exists():
            continue
        for a in range(5):
            try:
                with urllib.request.urlopen(urllib.request.Request(f"https://data.sec.gov/submissions/CIK{c}.json", headers={"User-Agent": UA}), timeout=60) as r:
                    json.dump(slim(json.load(r)), open(p, "w")); break
            except urllib.error.HTTPError as e:
                if e.code == 404: json.dump({"cik": c, "missing": True}, open(p, "w")); break
                time.sleep(10 * (a + 1))
            except Exception:
                time.sleep(10 * (a + 1))
        time.sleep(0.25)
    print(len(list(out.glob("*.json"))))

if __name__ == "__main__":
    main(*sys.argv[1:3])

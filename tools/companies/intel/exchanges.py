"""Official exchange issuer directories -> normalised snapshots (identity evidence).

Each snapshot keeps: exchange, MIC, country, source URL, retrieval time, SHA-256 of the raw file, and per issuer the
name, ticker, city and industry as published. Use as identity/listing EVIDENCE (facts). Republishing a directory as a
list needs the exchange's own terms checked (recorded per snapshot in "rights").

Usage:
  python3 tools/companies/intel/exchanges.py asx RAW_CSV OUT_JSON
  python3 tools/companies/intel/exchanges.py kap RAW_HTML OUT_JSON
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import sha256_file  # noqa: E402


def asx(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    rows = list(csv.reader(lines[2:]))[1:] if lines and lines[0].startswith("ASX listed") else list(csv.reader(lines))[1:]
    issuers = [{"name": r[0].strip(), "ticker": r[1].strip(), "industry": r[2].strip() or None, "city": None} for r in rows if len(r) >= 2]
    return {"exchange": "ASX", "mic": "XASX", "country": "AU", "source_url": "https://www.asx.com.au/asx/research/ASXListedCompanies.csv",
            "as_of_line": lines[0] if lines else None, "issuers": issuers,
            "rights": "Facts used as identity evidence. Check ASX website terms before republishing the list."}


def kap(path: Path) -> dict:
    s = path.read_text(encoding="utf-8").replace('\\"', '"')
    issuers, seen = [], set()
    for b in re.findall(r"\{[^{}]*?kapMemberTitle[^{}]*\}", s):
        try:
            d = json.loads(b)
        except json.JSONDecodeError:
            continue
        key = (d.get("kapMemberTitle"), d.get("stockCode"))
        if key in seen:
            continue
        seen.add(key)
        issuers.append({"name": d.get("kapMemberTitle"), "ticker": (d.get("stockCode") or "").split(",")[0].strip() or None,
                        "city": (d.get("cityName") or "").title() or None, "industry": None, "kap_id": d.get("mkkMemberOid")})
    return {"exchange": "Borsa Istanbul (KAP disclosure platform)", "mic": "XIST", "country": "TR",
            "source_url": "https://www.kap.org.tr/en/bist-sirketler", "issuers": issuers,
            "rights": "Facts used as identity evidence. Check KAP terms of use before republishing the list."}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["asx", "kap"])
    ap.add_argument("raw", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    res = {"asx": asx, "kap": kap}[a.kind](a.raw)
    res.update({"schema": "investedia.exchange-directory/v1", "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "raw_sha256": sha256_file(a.raw), "count": len(res["issuers"])})
    a.out.parent.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(a.kind, res["count"])


if __name__ == "__main__":
    main()

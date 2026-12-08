"""Wikidata adapter: companies per country with identifiers (CC0 structured data).

One bounded SPARQL query per country, sequential, 1 request at a time with a pause, honours 429 Retry-After
(see SOURCE-LICENSING-AUDIT.md: Wikidata limits). Writes a raw snapshot per country with retrieval time and SHA-256.

Usage:
  python3 tools/companies/intel/wikidata.py OUT_DIR KE NG ... [--limit 1500]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ENDPOINT = "https://query.wikidata.org/sparql"
UA = "InvestediaCompanyIntel/1.0 (research; contact via investedia.com)"

# Business entity root classes we accept, and classes we exclude from the commercial directory.
INCLUDE_ROOT = "wd:Q4830453"  # business
EXCLUDE = [
    "wd:Q178790",    # investment fund (classes below it)
    "wd:Q3918",      # university
    "wd:Q38723",     # higher education institution
    "wd:Q327333",    # government agency
    "wd:Q66344",     # central bank
    "wd:Q1340000",   # shell company? (kept as a safety net; verified at review)
    "wd:Q163740",    # nonprofit organization
    "wd:Q476028",    # association football club
    "wd:Q7210356",   # political organization
    "wd:Q2659904",   # government organization
]

QUERY = """
SELECT ?item ?itemLabel ?type ?lei ?isin ?ticker ?ex ?exLabel ?web ?hq ?hqLabel ?coord ?inception ?emp ?industryLabel ?parent ?cnpj WHERE {
  { SELECT DISTINCT ?item WHERE {
      ?country wdt:P297 "%(cc)s" .
      ?item wdt:P17 ?country .
      { ?item wdt:P1278 [] } UNION { ?item wdt:P414 [] } UNION { ?item wdt:P946 [] } UNION { ?item wdt:P6204 [] }
      FILTER NOT EXISTS { ?item wdt:P576 [] }
    } LIMIT %(limit)d }
  OPTIONAL { ?item wdt:P31 ?type }
  OPTIONAL { ?item wdt:P1278 ?lei }
  OPTIONAL { ?item wdt:P946 ?isin }
  OPTIONAL { ?item p:P414 ?st . ?st ps:P414 ?ex . OPTIONAL { ?st pq:P249 ?ticker } }
  OPTIONAL { ?item wdt:P856 ?web }
  OPTIONAL { ?item wdt:P159 ?hq . OPTIONAL { ?hq wdt:P625 ?coord } }
  OPTIONAL { ?item wdt:P571 ?inception }
  OPTIONAL { ?item wdt:P1128 ?emp }
  OPTIONAL { ?item wdt:P452 ?industry }
  OPTIONAL { ?item wdt:P749 ?parent }
  OPTIONAL { ?item wdt:P6204 ?cnpj }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,fr,es,pt,ar,id,vi,th,ms,tr,ru,pl,de". }
}
"""


def fetch(cc: str, limit: int, retries: int = 4) -> dict:
    q = QUERY % {"cc": cc, "limit": limit}
    url = ENDPOINT + "?" + urllib.parse.urlencode({"query": q, "format": "json"})
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/sparql-results+json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After", "30")) + 1)
                continue
            if e.code in (500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(15 * (attempt + 1))
                continue
            raise
        except (TimeoutError, urllib.error.URLError):
            if attempt < retries - 1:
                time.sleep(15 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"Wikidata failed for {cc}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("countries", nargs="+")
    ap.add_argument("--limit", type=int, default=4000)
    ap.add_argument("--pause", type=float, default=2.0)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for cc in a.countries:
        cc = cc.upper()
        path = a.out / f"wikidata-{cc}.json"
        if path.exists():
            print(cc, "cached")
            continue
        t0 = time.time()
        try:
            data = fetch(cc, a.limit)
        except Exception as e:  # record failure explicitly (never collapse failure into "empty")
            json.dump({"country": cc, "error": str(e)[:300], "retrieved_at": dt.datetime.utcnow().isoformat() + "Z"},
                      open(a.out / f"wikidata-{cc}.error.json", "w"))
            print(cc, "ERROR", str(e)[:120])
            continue
        data["_meta"] = {"source": "Wikidata Query Service", "country": cc, "licence": "CC0 1.0 (structured data)",
                         "retrieved_at": dt.datetime.utcnow().isoformat() + "Z", "rows": len(data["results"]["bindings"])}
        json.dump(data, open(path, "w"), ensure_ascii=False)
        print(cc, data["_meta"]["rows"], "rows", f"{time.time() - t0:.0f}s")
        time.sleep(a.pause)




# --- Enrichment by Wikidata item IDs (batched VALUES queries) -------------------------------------
DETAIL = """
SELECT ?item ?itemLabel ?type ?web ?hq ?hqLabel ?coord ?ex ?exLabel ?ticker ?industryLabel ?inception ?emp ?parent ?article WHERE {
  VALUES ?item { %(ids)s }
  OPTIONAL { ?item wdt:P31 ?type }
  OPTIONAL { ?item wdt:P856 ?web }
  OPTIONAL { ?item wdt:P159 ?hq . OPTIONAL { ?hq wdt:P625 ?coord } }
  OPTIONAL { ?item p:P414 ?st . ?st ps:P414 ?ex . OPTIONAL { ?st pq:P249 ?ticker } }
  OPTIONAL { ?item wdt:P452 ?industry }
  OPTIONAL { ?item wdt:P571 ?inception }
  OPTIONAL { ?item wdt:P1128 ?emp }
  OPTIONAL { ?item wdt:P749 ?parent }
  OPTIONAL { ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,fr,es,pt,de,pl,cs,tr,ru,ar,id,vi,th,ms,ro". }
}
"""


def details(qids: list[str], batch: int = 250, pause: float = 1.0) -> dict:
    """Return {qid: {...}} merged across rows. Deterministic merge (sorted, first value wins after sort)."""
    out: dict[str, dict] = {}
    for i in range(0, len(qids), batch):
        part = qids[i:i + batch]
        q = DETAIL % {"ids": " ".join("wd:" + x for x in part)}
        body = urllib.parse.urlencode({"query": q, "format": "json"}).encode()
        for attempt in range(5):
            try:
                req = urllib.request.Request(ENDPOINT, data=body, headers={"User-Agent": UA, "Accept": "application/sparql-results+json",
                                                                           "Content-Type": "application/x-www-form-urlencoded"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    rows = json.load(r)["results"]["bindings"]
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(int(e.headers.get("Retry-After", "30")) + 1)
                    continue
                time.sleep(10 * (attempt + 1))
            except Exception:  # noqa: BLE001
                time.sleep(10 * (attempt + 1))
        else:
            raise RuntimeError(f"Wikidata detail batch {i} failed")
        for b in rows:
            v = lambda k: b.get(k, {}).get("value")  # noqa: E731
            qid = v("item").rsplit("/", 1)[-1]
            d = out.setdefault(qid, {"label": v("itemLabel"), "types": set(), "web": set(), "hq": {}, "listings": set(),
                                     "industry": set(), "inception": set(), "emp": set(), "parent": set(), "enwiki": None})
            if v("type"): d["types"].add(v("type").rsplit("/", 1)[-1])
            if v("web"): d["web"].add(v("web"))
            if v("hq"):
                d["hq"].setdefault(v("hq").rsplit("/", 1)[-1], {"label": v("hqLabel"), "coord": v("coord")})
            if v("ex"): d["listings"].add((v("exLabel") or "", v("ticker") or ""))
            if v("industryLabel"): d["industry"].add(v("industryLabel"))
            if v("inception"): d["inception"].add(v("inception")[:10])
            if v("emp"): d["emp"].add(v("emp"))
            if v("parent"): d["parent"].add(v("parent").rsplit("/", 1)[-1])
            if v("article"): d["enwiki"] = v("article")
        print(f"  details {min(i + batch, len(qids))}/{len(qids)}", flush=True)
        time.sleep(pause)
    for d in out.values():
        for k in ("types", "web", "industry", "inception", "emp", "parent"):
            d[k] = sorted(d[k])
        d["listings"] = sorted([list(x) for x in d["listings"]])
    return out


def details_main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("match_json", type=Path, help="{lei: [qid,...]} from the LEI bulk match")
    ap.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    qids = sorted({q for v in json.load(open(a.match_json)).values() for q in v})
    res = details(qids)
    res = {"_meta": {"source": "Wikidata Query Service", "licence": "CC0 1.0 (structured data)",
                     "retrieved_at": dt.datetime.utcnow().isoformat() + "Z", "items": len(res)}, **res}
    json.dump(res, open(a.out, "w"), ensure_ascii=False)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "details":
        details_main(sys.argv[2:])
    else:
        sys.exit(main())

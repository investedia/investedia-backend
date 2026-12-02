"""Resumable Wikidata collection: listed/public companies per country, then batched details. Saves after every step.

Usage: python3 tools/companies/intel/wikidata_bulk.py WORK_DIR WB_COUNTRIES_JSON
"""
from __future__ import annotations

import json
import urllib.error
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import PRIORITY_ORDER, Countries  # noqa: E402
from wikidata import UA, details  # noqa: E402

import os
PAUSE = float(os.environ.get("WD_PAUSE", "61"))  # this cloud container was limited to 1 req/min (HTTP 429, 2 Dec 2026); runners use 2 s
GROUPS = set(PRIORITY_ORDER) | {"East Asia", "South Asia"}
Q = 'SELECT DISTINCT ?item WHERE { ?c wdt:P297 "%s" . ?item wdt:P17 ?c . { ?item wdt:P414 [] } UNION { ?item wdt:P31 wd:Q891723 } UNION { ?item wdt:P31 wd:Q5225895 } }'


def per_country(work: Path, C: Countries):
    d = work / "wd-country"; d.mkdir(exist_ok=True)
    for cc in sorted(k for k in C.by_iso2 if C.group(k) in GROUPS):
        f = d / f"{cc}.json"
        if f.exists():
            continue
        url = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"query": Q % cc, "format": "json"})
        for t in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/sparql-results+json"})
                r = json.load(urllib.request.urlopen(req, timeout=60))
                json.dump([b["item"]["value"].rsplit("/", 1)[-1] for b in r["results"]["bindings"]], open(f, "w"))
                break
            except urllib.error.HTTPError as e:
                wait = int(e.headers.get("Retry-After") or 65) + 2 if e.code == 429 else 20
                print(cc, "retry", t, e.code, "wait", wait, flush=True); time.sleep(wait)
            except Exception as e:  # noqa: BLE001
                print(cc, "retry", t, str(e)[:80], flush=True); time.sleep(20)
        else:
            json.dump({"error": "failed"}, open(d / f"{cc}.error.json", "w"))
        time.sleep(PAUSE)
    items = []
    for f in sorted(d.glob("??.json")):
        items += [(q, f.stem) for q in json.load(open(f))]
    json.dump(items, open(work / "wd-listed-target.json", "w"))
    print("listed/public items", len(items), flush=True)
    return items


def detail_chunks(work: Path, qids: list[str], size: int = 1500):
    d = work / "wd-detail-chunks"; d.mkdir(exist_ok=True)
    have = set(json.load(open(work / "wd-details.json")))
    need = sorted(set(qids) - have)
    for i in range(0, len(need), size):
        f = d / f"{i:06d}.json"
        if f.exists():
            continue
        json.dump(details(need[i:i + size], pause=PAUSE), open(f, "w"), ensure_ascii=False)
        print("chunk", i, "saved", flush=True)
    allx = json.load(open(work / "wd-details.json"))
    for f in sorted(d.glob("*.json")):
        allx.update(json.load(open(f)))
    json.dump(allx, open(work / "wd-details.json", "w"), ensure_ascii=False)
    print("details total", len(allx), flush=True)


if __name__ == "__main__":
    work = Path(sys.argv[1]); C = Countries(Path(sys.argv[2]))
    items = per_country(work, C)
    detail_chunks(work, [q for q, _ in items])

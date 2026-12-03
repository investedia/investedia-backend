"""Glue steps between the GLEIF/Wikidata extracts and pipeline.py (previously run by hand, now reproducible).

  python3 tools/companies/intel/glue.py match   WORK          # wd-lei.tsv ∩ gleif-l1.json -> wd-lei-match.json
  python3 tools/companies/intel/glue.py parents LEI2_ZIP WORK # names/countries of GLEIF parents -> gleif-parents.json
  python3 tools/companies/intel/glue.py extra   WORK          # Wikidata en description, logo file, owned-by -> wd-release-extra.json
  python3 tools/companies/intel/glue.py types   WORK          # labels of Wikidata P31 types -> wd-type-labels.json
  python3 tools/companies/intel/glue.py noisin  WORK          # empty ISIN map when the GLEIF-ANNA file is not available

Sources: GLEIF Golden Copy (CC0), Wikidata Query Service (CC0). Polite: batches of 200, 2 s pause, honours 429 Retry-After.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from wikidata import ENDPOINT, UA  # noqa: E402

PAUSE = 2.0


def sparql(q: str) -> list[dict]:
    body = urllib.parse.urlencode({"query": q, "format": "json"}).encode()
    for attempt in range(6):
        try:
            req = urllib.request.Request(ENDPOINT, data=body, headers={"User-Agent": UA, "Accept": "application/sparql-results+json",
                                                                       "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)["results"]["bindings"]
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After", "60")) + 1)
                continue
            time.sleep(15 * (attempt + 1))
        except Exception:  # noqa: BLE001
            time.sleep(15 * (attempt + 1))
    raise RuntimeError("Wikidata query failed after retries")


def qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def match(work: Path):
    leis = set(json.load(open(work / "gleif-l1.json"))["entities"])
    out: dict[str, list[str]] = {}
    for line in (work / "wd-lei.tsv").read_text().splitlines()[1:]:
        a, b = (line.split("\t") + [""])[:2]
        lei = b.strip('"')
        if lei in leis:
            out.setdefault(lei, []).append(qid(a.strip("<>")))
    out = {k: sorted(set(v)) for k, v in sorted(out.items())}
    json.dump(out, open(work / "wd-lei-match.json", "w"))
    print(f"LEIs in target countries with a Wikidata item: {len(out)}")


def parents(lei2_zip: Path, work: Path):
    rr = json.load(open(work / "gleif-rr.json"))
    want = set()
    for v in rr["parents"].values():
        want.update(x for x in v.values() if x)
    out = {}
    with zipfile.ZipFile(lei2_zip) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        with z.open(name) as f:
            for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", newline="")):
                lei = r["LEI"]
                if lei in want:
                    out[lei] = {"name": r["Entity.LegalName"], "country": r["Entity.HeadquartersAddress.Country"] or r["Entity.LegalAddress.Country"]}
    json.dump(out, open(work / "gleif-parents.json", "w"), ensure_ascii=False)
    print(f"parents named: {len(out)} of {len(want)}")


EXTRA = """SELECT ?item ?desc ?logo ?owner WHERE {
  VALUES ?item { %s }
  OPTIONAL { ?item schema:description ?desc FILTER(LANG(?desc) = "en") }
  OPTIONAL { ?item wdt:P154 ?logo }
  OPTIONAL { ?item wdt:P127 ?owner }
}"""


API = "https://www.wikidata.org/w/api.php"


def entities(ids: list[str], props: str) -> dict:
    """wbgetentities (Wikidata Action API, not the Query Service): serial, maxlag=5, honours Retry-After."""
    q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids), "props": props, "languages": "en",
                                "format": "json", "maxlag": "5"})
    for attempt in range(8):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{API}?{q}", headers={"User-Agent": UA}), timeout=60) as r:
                d = json.load(r)
            if "error" in d:
                if d["error"].get("code") == "maxlag":
                    time.sleep(10)
                    continue
                raise RuntimeError(d["error"])
            return d.get("entities", {})
        except urllib.error.HTTPError as e:
            time.sleep(int(e.headers.get("Retry-After", "30")) + 1 if e.code == 429 else 10 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError):
            time.sleep(10 * (attempt + 1))
    raise RuntimeError("wbgetentities failed")


def claim_ids(ent: dict, prop: str) -> list:
    out = []
    for c in ent.get("claims", {}).get(prop, []):
        v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        out.append(v["id"] if isinstance(v, dict) else v)
    return [x for x in out if x]


def extra(work: Path, batch: int = 50):
    path = work / "wd-release-extra.json"
    out = json.load(open(path)) if path.exists() else {}
    qids = sorted({q for v in json.load(open(work / "wd-lei-match.json")).values() for q in v} - set(out))
    for i in range(0, len(qids), batch):
        for q, ent in entities(qids[i:i + batch], "descriptions|claims").items():
            logo = claim_ids(ent, "P154")
            out[q] = {"desc": ent.get("descriptions", {}).get("en", {}).get("value"), "logo": logo[0] if logo else None,
                      "owned_by": claim_ids(ent, "P127")}
        if i % 1000 == 0:
            json.dump(out, open(path, "w"), ensure_ascii=False)
            print(f"  extra {min(i + batch, len(qids))}/{len(qids)}", flush=True)
        time.sleep(3)
    json.dump(out, open(path, "w"), ensure_ascii=False)


def extra_sparql(work: Path, batch: int = 400, pause: float = 65.0):
    path = work / "wd-release-extra.json"
    out = json.load(open(path)) if path.exists() else {}
    qids = sorted({q for v in json.load(open(work / "wd-lei-match.json")).values() for q in v} - set(out))
    for i in range(0, len(qids), batch):
        part = qids[i:i + batch]
        for q in part:
            out.setdefault(q, {"desc": None, "logo": None, "owned_by": []})
        for b in sparql(EXTRA % " ".join("wd:" + q for q in part)):
            d = out[qid(b["item"]["value"])]
            if "desc" in b and not d["desc"]:
                d["desc"] = b["desc"]["value"]
            if "logo" in b and not d["logo"]:
                d["logo"] = urllib.parse.unquote(b["logo"]["value"].rsplit("/", 1)[-1]).replace("_", " ")
            if "owner" in b and qid(b["owner"]["value"]) not in d["owned_by"]:
                d["owned_by"].append(qid(b["owner"]["value"]))
        json.dump(out, open(path, "w"), ensure_ascii=False)
        print(f"  extra {min(i + batch, len(qids))}/{len(qids)}", flush=True)
        time.sleep(pause)


def types(work: Path, batch: int = 50):
    det = json.load(open(work / "wd-details.json"))
    det.pop("_meta", None)
    tq = sorted({t for d in det.values() for t in d.get("types", [])} |
                {o for d in json.load(open(work / "wd-release-extra.json")).values() for o in d.get("owned_by", [])})
    out = {}
    for i in range(0, len(tq), batch):
        for q, ent in entities(tq[i:i + batch], "labels").items():
            lab = ent.get("labels", {}).get("en", {}).get("value")
            if lab:
                out[q] = lab
        time.sleep(3)
    json.dump(out, open(work / "wd-type-labels.json", "w"), ensure_ascii=False)
    print(f"type labels: {len(out)}")


def types_sparql(work: Path, batch: int = 300):
    det = json.load(open(work / "wd-details.json"))
    det.pop("_meta", None)
    tq = sorted({t for d in det.values() for t in d.get("types", [])} |
                {o for d in json.load(open(work / "wd-release-extra.json")).values() for o in d.get("owned_by", [])})
    out = {}
    for i in range(0, len(tq), batch):
        part = tq[i:i + batch]
        q = "SELECT ?t ?l WHERE { VALUES ?t { %s } ?t rdfs:label ?l FILTER(LANG(?l)='en') }" % " ".join("wd:" + x for x in part)
        for b in sparql(q):
            out[qid(b["t"]["value"])] = b["l"]["value"]
        time.sleep(PAUSE)
    json.dump(out, open(work / "wd-type-labels.json", "w"), ensure_ascii=False)
    print(f"type labels: {len(out)}")


PARENTS_Q = """SELECT ?item ?desc ?indLabel WHERE {
  VALUES ?item { %s }
  OPTIONAL { ?item schema:description ?desc FILTER(LANG(?desc) = "en") }
  OPTIONAL { ?item wdt:P452 ?ind . ?ind rdfs:label ?indLabel FILTER(LANG(?indLabel) = "en") }
}"""


def parents_wd(work: Path, batch: int = 400, pause: float = 65.0):
    """English description + industry (P452) of every GLEIF parent that has a Wikidata item -> wd-parent-desc/industry.json."""
    lei2q = {}
    for line in (work / "wd-lei.tsv").read_text().splitlines()[1:]:
        a, b = (line.split("\t") + [""])[:2]
        lei2q.setdefault(b.strip('"'), qid(a.strip("<>")))
    qs = sorted({lei2q[l] for l in json.load(open(work / "gleif-parents.json")) if l in lei2q})
    desc, ind = {}, {}
    for i in range(0, len(qs), batch):
        for b in sparql(PARENTS_Q % " ".join("wd:" + q for q in qs[i:i + batch])):
            q = qid(b["item"]["value"])
            if "desc" in b:
                desc.setdefault(q, b["desc"]["value"])
            if "indLabel" in b and b["indLabel"]["value"] not in ind.setdefault(q, []):
                ind[q].append(b["indLabel"]["value"])
        print(f"  parents {min(i + batch, len(qs))}/{len(qs)}", flush=True)
        if i + batch < len(qs):
            time.sleep(pause)
    json.dump(desc, open(work / "wd-parent-desc.json", "w"), ensure_ascii=False)
    json.dump(ind, open(work / "wd-parent-industry.json", "w"), ensure_ascii=False)


def noisin(work: Path):
    json.dump({"schema": "investedia.gleif-isin/v1", "issuers": {}, "note": "ISIN-LEI file not available in this run"},
              open(work / "gleif-isin.json", "w"))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "parents":
        parents(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        {"match": match, "extra": extra, "extra_sparql": extra_sparql, "parents_wd": parents_wd, "types": types, "noisin": noisin}[cmd](Path(sys.argv[2]))

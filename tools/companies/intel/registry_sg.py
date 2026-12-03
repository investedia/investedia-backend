"""ACRA (Singapore) corporate register adapter: official status, industry (SSIC) and address for Singapore GLEIF entities.

  python3 tools/companies/intel/registry_sg.py WORK_DIR

Source: data.gov.sg collection 2 "ACRA Information on Corporate Entities" (27 CSV datasets by first letter of the entity name),
Singapore Open Data Licence v1.0 (use "commercially or non-commercially", attribution required). Read 3 Dec 2026.
Lookup is by identifier only: GLEIF registration ID (authority RA000523, ACRA) = UEN. CKAN datastore_search with a list filter,
up to 150 UENs per request, 2 s pause, retries with backoff. Writes WORK_DIR/registry-SG.json in the registry adapter format
used by the pipeline (Tier C evidence) plus SSIC codes for sectors. Resumable.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

META = "https://api-production.data.gov.sg/v2/public/api/collections/2/metadata"
DSMETA = "https://api-production.data.gov.sg/v2/public/api/datasets/{}/metadata"
SEARCH = "https://data.gov.sg/api/action/datastore_search"
UA = "InvestediaCompanyIntel/1.0 (research; open data)"
FIELDS = ["uen", "entity_name", "entity_type_description", "company_type_description", "entity_status_description",
          "registration_incorporation_date", "street_name", "building_name", "postal_code", "primary_ssic_code",
          "primary_ssic_description", "secondary_ssic_code", "secondary_ssic_description", "no_of_officers"]


def get(url: str, params: dict | None = None) -> dict:
    if params:
        url += "?" + urllib.parse.urlencode(params)
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            time.sleep(int(e.headers.get("Retry-After", "30")) + 1 if e.code == 429 else 10 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError):
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"data.gov.sg unavailable: {url[:120]}")


def letter_of(name: str) -> str:
    c = (name or "").strip()[:1].upper()
    return c if "A" <= c <= "Z" else "OTHERS"


def run(work: Path):
    l1 = json.load(open(work / "gleif-l1.json"))["entities"]
    want = collections.defaultdict(dict)  # letter -> uen -> lei
    for lei, e in l1.items():
        reg = e.get("registry") or {}
        if reg.get("authority") == "RA000523" and reg.get("id"):
            want[letter_of(e["name"])][reg["id"].strip().upper()] = lei
    out_path = work / "registry-SG.json"
    doc = json.load(open(out_path)) if out_path.exists() else {"matches": {}, "ssic": {}, "done_letters": []}
    ds = {}
    for did in get(META)["data"]["collectionMetadata"]["childDatasets"]:
        name = get(DSMETA.format(did))["data"]["name"]
        key = name.split("('")[-1].rstrip("')") if "('" in name else "OTHERS"
        ds["OTHERS" if "other" in key.lower() else key.upper()] = did
        time.sleep(1)
    for letter, uens in sorted(want.items()):
        if letter in doc["done_letters"] or letter not in ds:
            continue
        ul = sorted(uens)
        for i in range(0, len(ul), 150):
            part = ul[i:i + 150]
            d = get(SEARCH, {"resource_id": ds[letter], "filters": json.dumps({"uen": part}), "limit": 1000,
                             "fields": ",".join(FIELDS)})
            for r in d.get("result", {}).get("records", []):
                lei = uens.get((r.get("uen") or "").upper())
                if not lei:
                    continue
                status = r.get("entity_status_description") or ""
                doc["matches"][lei] = {
                    "id": r["uen"], "name": r.get("entity_name"), "kind": r.get("company_type_description") or r.get("entity_type_description"),
                    "status": status, "closed": any(w in status.lower() for w in ("struck", "dissolved", "cancelled", "terminated", "wound up")),
                    "registered": r.get("registration_incorporation_date"),
                    "address": {"street": r.get("street_name"), "building": r.get("building_name"), "postal": r.get("postal_code"),
                                "city": "Singapore", "city_en": "Singapore"},
                    "address_role": "registered office (ACRA)",
                    "ssic": [x for x in ((r.get("primary_ssic_code"), r.get("primary_ssic_description")),
                                         (r.get("secondary_ssic_code"), r.get("secondary_ssic_description"))) if x[0] and x[0] != "na"],
                    "officers": r.get("no_of_officers")}
            time.sleep(2)
        doc["done_letters"].append(letter)
        doc.update({"source": "ACRA Information on Corporate Entities (data.gov.sg)", "policy": "ACRA Singapore", "country": "SG",
                    "licence": "Singapore Open Data Licence v1.0",
                    "attribution": "Contains information from ACRA Information on Corporate Entities, accessed from data.gov.sg, "
                                   "made available under the Singapore Open Data Licence v1.0",
                    "retrieved": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")})
        json.dump(doc, open(out_path, "w"), ensure_ascii=False)
        print(f"  {letter}: {len(doc['matches'])} matched so far", flush=True)
    print(json.dumps({"wanted": sum(len(v) for v in want.values()), "matched": len(doc["matches"]),
                      "closed": sum(1 for m in doc["matches"].values() if m["closed"])}))


if __name__ == "__main__":
    run(Path(sys.argv[1]))

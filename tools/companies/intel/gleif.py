"""GLEIF adapter (CC0): Golden Copy Level 1 (LEI2), Level 2 relationships (RR) and the ISIN-LEI mapping.

Streams the official Golden Copy CSV ZIPs (no full unpack) and writes compact per-run JSON for the
selected countries. Deterministic: same files in, same output out. Licence: GLEIF data is CC0 1.0
(https://www.gleif.org/en/meta/lei-data-terms-of-use). Keep the file SHA-256 and publish date as evidence.

Usage:
  python3 tools/companies/intel/gleif.py level1 LEI2_ZIP OUT_JSON --countries KE NG ...
  python3 tools/companies/intel/gleif.py rr RR_ZIP LEVEL1_JSON OUT_JSON
  python3 tools/companies/intel/gleif.py isin ISIN_ZIP LEVEL1_JSON OUT_JSON
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

csv.field_size_limit(10_000_000)

KEEP_STATUS = {"ISSUED", "PENDING_TRANSFER", "PENDING_ARCHIVAL"}


def _rows(zip_path: Path):
    with zipfile.ZipFile(zip_path) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        with z.open(name) as f:
            yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", newline=""))


def _addr(r: dict, prefix: str) -> dict:
    g = lambda k: (r.get(f"{prefix}.{k}") or "").strip() or None  # noqa: E731
    lines = [g("FirstAddressLine"), g("AdditionalAddressLine.1"), g("AdditionalAddressLine.2")]
    return {"lines": [x for x in lines if x], "city": g("City"), "region": g("Region"), "country": g("Country"),
            "postal": g("PostalCode")}


def level1(zip_path: Path, countries: set[str] | None) -> dict:
    out, seen = {}, 0
    for r in _rows(zip_path):
        seen += 1
        if r.get("Entity.EntityStatus") != "ACTIVE" or r.get("Registration.RegistrationStatus") not in KEEP_STATUS:
            continue
        legal_cc = r.get("Entity.LegalAddress.Country")
        hq_cc = r.get("Entity.HeadquartersAddress.Country")
        if countries and legal_cc not in countries and hq_cc not in countries:
            continue
        lei = r["LEI"]
        out[lei] = {
            "lei": lei,
            "name": r.get("Entity.LegalName"),
            "other_names": [v for k, v in r.items() if k.startswith("Entity.OtherEntityNames.OtherEntityName.") and k.endswith(("1", "2", "3")) and v and not k.endswith("type") and "@" not in k][:3],
            "category": r.get("Entity.EntityCategory") or None,
            "subcategory": r.get("Entity.EntitySubCategory") or None,
            "legal_form": {"code": r.get("Entity.LegalForm.EntityLegalFormCode") or None,
                           "other": r.get("Entity.LegalForm.OtherLegalForm") or None},
            "jurisdiction": r.get("Entity.LegalJurisdiction") or None,
            "registered_office": _addr(r, "Entity.LegalAddress"),
            "headquarters": _addr(r, "Entity.HeadquartersAddress"),
            "registry": {"authority": r.get("Entity.RegistrationAuthority.RegistrationAuthorityID") or None,
                         "id": r.get("Entity.RegistrationAuthority.RegistrationAuthorityEntityID") or None},
            "created": r.get("Entity.EntityCreationDate") or None,
            "lei_registered": r.get("Registration.InitialRegistrationDate") or None,
            "lei_updated": r.get("Registration.LastUpdateDate") or None,
            "lei_status": r.get("Registration.RegistrationStatus"),
            "validation": r.get("Registration.ValidationSources") or None,
            "managing_lou": r.get("Registration.ManagingLOU") or None,
            "associated_entity_lei": r.get("Entity.AssociatedEntity.AssociatedLEI") or None,
        }
    return {"schema": "investedia.gleif-l1/v1", "rows_scanned": seen, "kept": len(out), "entities": out}


def relationships(zip_path: Path, leis: set[str]) -> dict:
    parents, children, group_size = {}, {}, {}
    for r in _rows(zip_path):
        if r.get("Registration.RegistrationStatus") not in {"PUBLISHED", "LAPSED"}:
            continue
        a, b, t = r.get("Relationship.StartNode.NodeID"), r.get("Relationship.EndNode.NodeID"), r.get("Relationship.RelationshipType")
        if t not in {"IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY"}:
            continue
        if t == "IS_ULTIMATELY_CONSOLIDATED_BY":
            group_size[b] = group_size.get(b, 0) + 1  # every entity consolidated by this ultimate parent, worldwide
        if a in leis:
            parents.setdefault(a, {})["direct" if t.startswith("IS_DIRECTLY") else "ultimate"] = b
        if b in leis:
            children.setdefault(b, {"direct": 0, "ultimate": 0})["direct" if t.startswith("IS_DIRECTLY") else "ultimate"] += 1
    return {"schema": "investedia.gleif-rr/v2", "parents": parents, "children": children, "group_size": group_size}


def isin_map(zip_path: Path, leis: set[str]) -> dict:
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        name = z.namelist()[0]
        with z.open(name) as f:
            for row in csv.reader(io.TextIOWrapper(f, encoding="utf-8")):
                if len(row) < 2 or row[0] == "LEI":
                    continue
                lei, isin = row[0], row[1]
                if lei in leis:
                    out.setdefault(lei, []).append(isin)
    return {"schema": "investedia.gleif-isin/v1", "issuers": {k: sorted(v) for k, v in out.items()}}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("level1"); p1.add_argument("zip", type=Path); p1.add_argument("out", type=Path); p1.add_argument("--countries", nargs="*")
    p2 = sub.add_parser("rr"); p2.add_argument("zip", type=Path); p2.add_argument("level1", type=Path); p2.add_argument("out", type=Path)
    p3 = sub.add_parser("isin"); p3.add_argument("zip", type=Path); p3.add_argument("level1", type=Path); p3.add_argument("out", type=Path)
    a = ap.parse_args()
    if a.cmd == "level1":
        res = level1(a.zip, set(c.upper() for c in a.countries) if a.countries else None)
        print(f"scanned {res['rows_scanned']}, kept {res['kept']}")
    else:
        leis = set(json.load(open(a.level1))["entities"])
        res = relationships(a.zip, leis) if a.cmd == "rr" else isin_map(a.zip, leis)
        print({k: len(v) for k, v in res.items() if isinstance(v, dict)})
    a.out.parent.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(a.out, "w"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    sys.exit(main())

"""Offline GLEIF lookup (8 Dec 2026): Level 1 records and Level 2 parents for a set of LEIs from the golden-copy files
(lei2.zip, rr.zip; CC0), written in the same shape as the API cache that facility_owner_release.py reads, so large
batches need no API calls.

    python3 gleif_local.py LEI2_ZIP RR_ZIP LEIS_JSON OUT_JSON
"""
import csv, io, json, sys, zipfile

csv.field_size_limit(10 ** 8)


def rows(zp):
    with zipfile.ZipFile(zp) as z:
        n = next(n for n in z.namelist() if n.endswith(".csv"))
        with z.open(n) as f:
            yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", newline=""))


def main(lei2, rr, leis_path, out):
    want = set(json.load(open(leis_path)))
    par = {}
    for r in rows(rr):
        s, t = r["Relationship.StartNode.NodeID"], r["Relationship.RelationshipType"]
        if s in want and r["Relationship.RelationshipStatus"] == "ACTIVE" and t in ("IS_DIRECTLY_CONSOLIDATED_BY", "IS_ULTIMATELY_CONSOLIDATED_BY"):
            par.setdefault(s, {})["dp" if "DIRECTLY" in t else "up"] = r["Relationship.EndNode.NodeID"]
    need = want | {p for v in par.values() for p in v.values()}
    rec = {}
    for r in rows(lei2):
        if r["LEI"] not in need:
            continue
        rec[r["LEI"]] = {"entity": {"legalName": {"name": r["Entity.LegalName"]},
                                    "otherNames": [{"name": r[k]} for k in r if k.startswith("Entity.OtherEntityNames.OtherEntityName.") and k.count(".") == 3 and r[k]],
                                    "headquartersAddress": {"country": r["Entity.HeadquartersAddress.Country"], "city": r["Entity.HeadquartersAddress.City"]},
                                    "legalAddress": {"country": r["Entity.LegalAddress.Country"], "city": r["Entity.LegalAddress.City"]},
                                    "status": r["Entity.EntityStatus"], "category": r["Entity.EntityCategory"], "jurisdiction": r["Entity.LegalJurisdiction"]},
                         "registration": {"status": r["Registration.RegistrationStatus"]}}
    nm = lambda l: l and l in rec and {"lei": l, "name": rec[l]["entity"]["legalName"]["name"], "country": rec[l]["entity"]["headquartersAddress"]["country"]}
    out_d = {l: {"l1": rec[l], "dp": nm(par.get(l, {}).get("dp")), "up": nm(par.get(l, {}).get("up"))} for l in want if l in rec}
    json.dump(out_d, open(out, "w"), ensure_ascii=False)
    print(f"{len(out_d)} of {len(want)} LEIs found; {sum(1 for v in out_d.values() if v['dp'])} with a direct parent")


if __name__ == "__main__":
    main(*sys.argv[1:5])

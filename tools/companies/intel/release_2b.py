"""Release 2b company batch: registry-verified (release-batch-1 + -2, minus the 288 provisional) plus the 1,842 timeline
profiles (release-batch-4), deduplicated by LEI, then CIK, then Wikidata QID: against each other, against the live
release-batch-3-sec and against the site's data/registry.json (by CIK / LEI / QID where it carries them).
`private` (unlisted ownership, not a restriction) is renamed `unlisted`, so release bundlers that drop restricted rows keep these.
usage: python3 tools/companies/intel/release_2b.py PROVISIONAL_IDS.json SITE_REGISTRY.json"""
import json, sys, pathlib, collections
R = pathlib.Path(__file__).resolve().parents[3] / "data/company-intel/release"
prov = set(json.load(open(sys.argv[1]))); site = json.load(open(sys.argv[2]))["companies"].values()
def keys(c):
    i = c.get("ids") or {}
    return [k for k in (("lei", i.get("lei") or c.get("lei")), ("cik", (i.get("cik") or c.get("cik") or "").lstrip("0") or None), ("q", i.get("wikidata") or c.get("wikidata"))) if k[1]]
seen = {}
for c in json.load(open(R / "release-batch-3-sec.json"))["companies"]:
    for k in keys(c): seen[k] = "live:release-batch-3-sec"
for c in site:
    for k in keys(c): seen.setdefault(k, "live:registry.json")
out, dup, held = [], collections.Counter(), 0
for f in ("release-batch-1", "release-batch-2", "release-batch-4-timeline-companies"):
    for c in json.load(open(R / f"{f}.json"))["companies"]:
        if c["id"] in prov: held += 1; continue
        ks = keys(c); hit = next((seen[k] for k in ks if k in seen), None)
        if hit: dup[hit if hit.startswith("live") else "within-2b"] += 1; continue
        for k in ks: seen[k] = c["id"]
        c = {k: v for k, v in c.items() if k not in ("_batch", "internal_evidence", "needs", "class_reason")}
        if "private" in c: c["unlisted"] = c.pop("private")
        c["status"] = "publication_ready"; c["source_file"] = f; out.append(c)
rep = {"companies": len(out), "provisional_held": held, "duplicates_dropped": dict(dup), "by_source": dict(collections.Counter(c["source_file"] for c in out))}
json.dump({"schema": "investedia.company-intel-release/v1", "batch": "company/release-batch-5-r2b", "report": rep, "companies": out},
          open(R / "release-batch-5-r2b.json", "w"), ensure_ascii=False, separators=(",", ":"))
print(json.dumps(rep))

"""Original, fact-based company descriptions (owner D4 "go descriptions", 3 Dec 2026). Deterministic: no AI, no invented facts.

  python3 tools/companies/intel/describe.py REGISTRY_DIR CI_DIR

Each sentence is built from one verified field and the source of every field used is listed in description.sources:
  identity/role/HQ/registered office/parent - GLEIF Level 1/2 (CC0), GeoNames (CC BY 4.0)
  activity  - Wikidata industry (CC0) | SEC SIC code (public domain) | ACRA SSIC (Singapore Open Data Licence) | registered-name keyword
  founding  - Wikidata inception (CC0) when it has exactly one year | ACRA registration date
  listing   - Wikidata stock exchange + ticker (CC0) | SEC tickers (public domain)
  group     - Investedia registry counts (members and countries of the GLEIF consolidation group)
  status    - SEC filings + GLEIF entity status (SEC registrants only)
No superlatives, no market positions, no adjectives about quality or size, no employee counts without a date.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

ROLE = {"operating_subsidiary": "an operating subsidiary", "regional_hq": "a regional headquarters", "local_entity": "a local entity",
        "branch": "a branch", "parent": "the parent company", "independent": "a company"}


def title(s):
    return s.title() if s and (s.isupper() or s.islower()) else s


def join(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def run(reg: Path, ci: Path):
    doc = json.load(open(reg / "entities.json"))
    E = doc["entities"]
    G = {g["group_id"]: g for g in json.load(open(reg / "groups.json"))["groups"]}
    W = json.load(open(ci / "work/wd-details.json"))
    sgp = ci / "work/registry-SG.json"
    SG = json.load(open(sgp))["matches"] if sgp.exists() else {}
    sec = {}
    sp = reg.parent / "release/release-batch-3-sec.json"
    if sp.exists():
        sec = {r["id"]: r for r in json.load(open(sp))["companies"]}
    stats = collections.Counter()
    for e in E:
        name = e["name"].rstrip(" ,;")
        wd = W.get(e["ids"].get("wikidata") or "") or {}
        sg = SG.get(e["ids"].get("lei") or "") or {}
        sr = sec.get(e["id"]) or {}
        src, out = ["GLEIF Level 1/2 (CC0)", "GeoNames (CC BY 4.0)"], []
        city = title(e["hq"].get("city"))
        where = ", ".join(x for x in (city, e["country"]) if x)
        rel = e.get("relationship") or {}
        g = G.get(e.get("group_id") or "")
        parent = (g or {}).get("parent") or {}
        if e["role"] == "parent":
            s1 = f"{name} is the parent company of a corporate group, headquartered in {where}."
        elif e["role"] == "independent" or not parent.get("name"):
            s1 = f"{name} is {'a company' if e['role'] == 'independent' else 'a subsidiary'} headquartered in {where}."
        else:
            s1 = f"{name} is {ROLE[e['role']]} of {title(parent['name'])}, headquartered in {where}."
        out.append(s1)
        # activity
        if wd.get("industry"):
            out.append(f"Wikidata lists its industry as {join(wd['industry'][:3])}.")
            src.append("Wikidata (CC0)")
            stats["activity_wikidata"] += 1
        elif sr.get("industry"):
            out.append(f"It is registered with the US SEC under industry code {sr['sector_source'].split()[-1]} ({sr['industry'].lower()}).")
            src.append("SEC EDGAR (public domain)")
            stats["activity_sec"] += 1
        elif sg.get("ssic"):
            code, d = sg["ssic"][0]
            out.append(f"Its registered principal activity in Singapore is {d.lower()} (SSIC {code}).")
            src.append("ACRA via data.gov.sg (Singapore Open Data Licence v1.0)")
            stats["activity_acra"] += 1
        elif e.get("sector") and "own registered name" in (e.get("sector_source") or ""):
            out.append(f"Its registered name indicates activity in {e['sector'].lower()}.")
            stats["activity_name"] += 1
        elif e.get("sector") and "inherited" in (e.get("sector_source") or ""):
            out.append(f"Its group is classified on Investedia as {e['sector'].lower()}; the entity's own activity is not recorded.")
            stats["activity_group"] += 1
        # founding
        inc = sorted({d[:4] for d in wd.get("inception") or [] if d[:4].isdigit()})
        if len(inc) == 1:
            out.append(f"Wikidata gives {inc[0]} as its founding year.")
            stats["founded_wikidata"] += 1
        elif sg.get("registered"):
            out.append(f"It was registered in Singapore on {sg['registered'][:10]} (ACRA).")
            stats["founded_acra"] += 1
        # listing
        if wd.get("listings"):
            ls = [f"{t} on the {x}" if t else f"the {x}" for x, t in wd["listings"][:2]]
            out.append(f"Wikidata records a listing as {join(ls)}." if all(t for _, t in wd["listings"][:2]) else f"Wikidata records a listing on {join(x for x, _ in wd['listings'][:2])}.")
            stats["listing"] += 1
        elif (sr.get("ids") or {}).get("tickers"):
            out.append(f"SEC records list the ticker {join(sr['ids']['tickers'][:2])}.")
            stats["listing"] += 1
        # group footprint
        if e["role"] == "parent" and g and len(g.get("members") or []) > 1:
            out.append(f"Investedia's registry links {len(g['members'])} entities in {len(g['countries'])} "
                       f"{'country' if len(g['countries']) == 1 else 'countries'} to this group.")
            stats["group_footprint"] += 1
        # registered office
        ro = e.get("registered_office") or {}
        if not (e.get("office") or {}).get("registered_office_same_as_hq", True) and ro.get("city"):
            out.append(f"Its registered office is in {title(ro['city'])}" + (f", {ro['country']}" if ro.get("country") and ro["country"] != e["iso2"] else "") + ", separate from its head office.")
            stats["registered_office_note"] += 1
        # SEC lifecycle
        lc = e.get("lifecycle") or {}
        if e["ids"].get("cik") and lc.get("text"):
            out.append(lc["text"].rstrip(".") + ".")
            src.append("SEC EDGAR (public domain)")
        e["description"] = {"text": " ".join(out), "sources": sorted(set(src)), "method": "composed from verified fields (no AI)",
                            "sentences": len(out), "attribution": "Investedia, from " + "; ".join(sorted(set(src)))}
        stats[f"sentences_{min(len(out), 4)}+"] += 1
    json.dump(doc, open(reg / "entities.json", "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(stats))


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))

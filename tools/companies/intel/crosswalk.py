"""Common entity identifier crosswalk across Investedia workstreams.

  python3 tools/companies/intel/crosswalk.py FRONTEND_DIR REGISTRY_DIR WD_LEI_TSV OUT_JSON

Canonical ID (one per real-world thing, never reused):
  company / legal entity   lei:<LEI>   when the entity has an LEI, else  q:<Wikidata QID>
  facility                 gppd:<id> | q:<QID of the site>
  investment programme     wb:<World Bank project id>
  historical event         event:<event id>
  article                  article:<id>
  listing (not an entity)  EQ:<MIC>:<symbol>   - a security, linked to an issuer by Wikidata P414/P249
Aliases resolve to the canonical ID: q:<QID> of an LEI holder, company:<slug> (Universal Search, company pages).
Joins between aliases come only from identifiers (Wikidata P1278 LEI, the page's own Wikidata source link), never names.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def build(frontend: Path, registry: Path, wd_lei: Path, out: Path) -> dict:
    q2lei = {}
    if wd_lei.exists():
        for line in wd_lei.read_text().splitlines()[1:]:
            a, b = (line.split("\t") + [""])[:2]
            q2lei.setdefault(a.strip("<>").rsplit("/", 1)[-1], b.strip('"'))
    canon, aliases = {}, {}

    def put(cid, **kw):
        rec = canon.setdefault(cid, {"id": cid})
        for k, v in kw.items():
            if v is not None:
                rec.setdefault(k, v)

    for e in json.load(open(registry / "entities.json"))["entities"]:
        put(e["id"], kind="company", name=e["name"], iso2=e["iso2"], wikidata=e["ids"].get("wikidata"), lei=e["ids"].get("lei"),
            registry_role=e["role"], group_id=e.get("group_id"), cik=e["ids"].get("cik"))
        if e["ids"].get("wikidata"):
            aliases[f"q:{e['ids']['wikidata']}"] = e["id"]
    for c in json.load(open(frontend / "assets/globe/companies-wd.json"))["companies"]:
        lei = q2lei.get(c["q"])
        cid = f"lei:{lei}" if lei else f"q:{c['q']}"
        put(cid, kind="company", name=c["n"], iso2=(c.get("cc") or "").upper() or None, wikidata=c["q"], lei=lei, globe=True)
        if lei:
            aliases[f"q:{c['q']}"] = cid
    wbi = Path(__file__).resolve().parents[3] / "data/projects/worldbank/project-index.json"
    wbp = Path(__file__).resolve().parents[3] / "data/projects/worldbank/programmes.json"
    infra = {p["id"]: p["type"] for p in json.load(open(wbp))["programmes"]} if wbp.exists() else {}
    if wbi.exists():
        for pid, p in json.load(open(wbi))["projects"].items():
            put(f"wb:{pid}", kind="programme", name=p["name"], iso2=p["iso2"], status=p["status"], approved=p["approved"],
                url=p["url"], infra_type=infra.get(f"wb:{pid}"), borrower_text=p["borrower"], implementing_agency_text=p["implementing_agency"])
    pages = json.load(open(frontend / "data/companies.json"))["companies"]
    unlinked = 0
    for p in pages:
        q = next((m.group(1) for s in p.get("sources") or [] for m in [re.search(r"wikidata\.org/wiki/(Q\d+)", s.get("url") or "")] if m), None)
        if not q:
            unlinked += 1
            continue
        lei = q2lei.get(q)
        cid = aliases.get(f"q:{q}") or (f"lei:{lei}" if lei else f"q:{q}")
        put(cid, kind="company", name=p["name"], wikidata=q, lei=lei, slug=p["slug"])
        aliases[f"company:{p['slug']}"] = cid
        if lei:
            aliases[f"q:{q}"] = cid
    res = {"schema": "investedia.entity-crosswalk/v1",
           "rules": {"company": "lei:<LEI> else q:<QID>", "facility": "gppd:<id> | q:<QID>", "programme": "wb:<id>",
                     "event": "event:<id>", "article": "article:<id>", "listing": "EQ:<MIC>:<symbol> (security, not entity)",
                     "joins": "identifiers only (Wikidata P1278, page Wikidata source); no name matching"},
           "counts": {"programmes": sum(1 for k in canon if k.startswith("wb:")), "canonical": len(canon), "aliases": len(aliases), "company_pages_linked": len(pages) - unlinked,
                      "company_pages_without_wikidata": unlinked},
           "aliases": dict(sorted(aliases.items())), "entities": dict(sorted(canon.items()))}
    out.parent.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(out, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps(res["counts"]))
    return res


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:5]))

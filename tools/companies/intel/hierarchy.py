"""Hierarchical company registry: parent company -> operating subsidiary / regional headquarters -> branch or local entity -> projects.

  python3 tools/companies/intel/hierarchy.py CI_DIR RELEASE_BATCH_JSON... --out data/company-intel/registry

Every entity keeps its own ID (lei:<LEI>), its own HQ location, and a sourced relationship to its direct and ultimate parent
(GLEIF Level 2 accounting consolidation, CC0; Wikidata P749 parent organisation, CC0, when GLEIF has none).
Parents already on Investedia are linked by Wikidata ID (q:<QID>) so the Globe can open the existing profile instead of a duplicate.

Outputs
  entities.json     one row per release entity: role, parent_id, ultimate_parent_id, group_id, relationship evidence
  groups.json       one row per corporate group: parent node + international presence (countries, entities, roles, projects)
  globe-groups.json light index for the Globe: group id, parent name, member points grouped by country (no profiles)
Deterministic, no network.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from enrich import display_name  # noqa: E402

# Own-activity keywords (multilingual, registry legal names) take precedence over a sector inherited from the group.
OWN_SECTOR = [
    ("Insurance", re.compile(r"\b(insurance|assurance|reinsurance|re(?:insurance)? ?(?:company|co)\b|assicurazioni|seguros?|segurador\w*|versicherung\w*|"
                             r"pojiš\w*|poisťov\w*|ubezpiecze\w*|towarzystwo ubezpiecze\w*|sigorta|biztosít\w*|asigur\w*|zavarovalnic\w*|"
                             r"osiguranj\w*|apdrošināš\w*|draudim\w*|kindlustus\w*|takaful|life insurance|general insurance)", re.I)),
    ("Real estate", re.compile(r"\b(real estate|realty|properties|property management|nemovitost\w*|nieruchomo\w*|imobiliar\w*|inmobiliari\w*|gayrimenkul)\b", re.I)),
    ("AI & software", re.compile(r"\b(software|it services|information technology|technology services|digital services|data services|global business services|"
                                 r"technology centre|tech center|informatika|informatyka)\b", re.I)),
    ("Banking & fintech", re.compile(r"\b(bank|banka|banco|banque|banca|bankası|leasing|factoring|payments?|asset management|securities|brokerage|"
                                     r"capital markets|credit|finance company|financial services)\b", re.I)),
    ("Transport & logistics", re.compile(r"\b(logistics|logistik|freight|shipping|transport)\b", re.I)),
    ("Healthcare & pharma", re.compile(r"\b(pharma\w*|healthcare|medical|hospital)\b", re.I)),
    ("Renewables & utilities", re.compile(r"\b(energy|energie|energia|power|solar|wind|electric\w*)\b", re.I)),
    ("AI & software", re.compile(r"\b(technologies|infotech|infosystems|softech|cyber|cloud|analytics|systems india)\b", re.I)),
    ("Mining & metals", re.compile(r"\b(steel|metals?|alumin\w*|copper|zinc|mining|minerals?|ispat|alloys?)\b", re.I)),
    ("Construction & cement", re.compile(r"\b(cement|construction|constructions|infra|infrastructure|builders?|engineering projects|budownictwo|stavby?)\b", re.I)),
    ("Industrials & chemicals", re.compile(r"\b(chemicals?|chemie|chimie|plastics?|polymers?|fertili[sz]ers?|paints?|engineering|machinery|"
                                           r"manufacturing|industries|industrial|equipment|components|textiles?|tubes|packaging)\b", re.I)),
    ("Automotive & EVs", re.compile(r"\b(automotive|auto ?parts|motors?|autoipari|automobile)\b", re.I)),
    ("Agriculture & food", re.compile(r"\b(foods?|agro|agri\w*|dairy|beverages?|sugar|seeds?|plantations?|tea|coffee)\b", re.I)),
    ("Telecoms", re.compile(r"\b(telecom\w*|communications|networks|broadband|fibre|fiber)\b", re.I)),
    ("Hotels & tourism", re.compile(r"\b(hotels?|resorts?|hospitality|travels?|tours?)\b", re.I)),
    ("Consumer goods & retail", re.compile(r"\b(retail|stores|fashion|apparel|cosmetics|consumer|trading)\b", re.I)),
    ("Media & entertainment", re.compile(r"\b(media|entertainment|publishing|publications|broadcast\w*|films?|news)\b", re.I)),
    ("Oil & gas", re.compile(r"\b(oil|petroleum|gas|petro\w*|lng|refiner\w*)\b", re.I)),
]


def article(text: str) -> str:
    t = (text or "a").lower()
    if t.startswith(("eu", "uni", "use", "usu", "one", "uk")):
        return "a"
    return "an" if t[0] in "aeiou" or t.startswith(("hono", "hour")) else "a"


def own_sector(name: str, legal: str | None) -> str | None:
    for sec, rx in OWN_SECTOR:
        if rx.search(name or "") or rx.search(legal or ""):
            return sec
    return None


DENSE = 8  # more local entities than this per group and country -> one Globe node
ROLES = ("parent", "operating_subsidiary", "regional_hq", "local_entity", "branch", "independent")
REGIONAL = re.compile(
    r"\b(middle east|m\.?e\.?a|emea|apac|asia[- ]pacific|asia|africa|latin america|latam|europe|gulf|regional|oceania|"
    r"australasia|anz|nordics?|cee|south[- ]?east asia|sea|gcc|mena|americas|international holdings?)\b", re.I)


def wd_lei_map(tsv: Path) -> dict[str, str]:
    out = {}
    if not tsv.exists():
        return out
    for line in tsv.read_text().splitlines()[1:]:
        a, b = (line.split("\t") + [""])[:2]
        out.setdefault(b.strip('"'), a.strip("<>").rsplit("/", 1)[-1])
    return out


def role_of(r: dict, children_in_dir: int) -> tuple[str, str]:
    rel = r.get("relationships") or {}
    has_parent = bool(r.get("parent") or rel.get("gleif_direct_parent") or rel.get("gleif_ultimate_parent") or rel.get("wikidata_parent"))
    kids = (rel.get("gleif_children") or {}).get("direct", 0)
    if r.get("class") == "branch":
        return "branch", "GLEIF entity category BRANCH"
    if not has_parent:
        if children_in_dir or kids >= 1:
            return "parent", f"no parent on record; {max(kids, children_in_dir)} consolidated subsidiaries"
        return "independent", "no parent on record"
    if REGIONAL.search(r["name"]) and (kids >= 1 or children_in_dir):
        return "regional_hq", "regional name and own subsidiaries"
    if REGIONAL.search(r["name"]) and re.search(r"\b(dmcc|fze|fzco|difc|adgm|regional|headquarters|hq)\b", r["name"], re.I):
        return "regional_hq", "regional name registered in a regional-headquarters zone"
    if kids >= 2 or children_in_dir or (r.get("ids") or {}).get("wikidata") or (r.get("employees") or 0) and int(float(r["employees"])) >= 250:
        return "operating_subsidiary", "own subsidiaries, Wikidata item or 250+ employees"
    return "local_entity", "country unit without own subsidiaries"


OFFICE = {"parent": "global_headquarters", "independent": "global_headquarters", "regional_hq": "regional_headquarters",
          "operating_subsidiary": "subsidiary_headquarters", "local_entity": "subsidiary_headquarters", "branch": "branch"}


def significance(r: dict, role: str) -> tuple[str, str]:
    """Economic significance from recorded facts only (no revenue data is used or guessed)."""
    kids = ((r.get("relationships") or {}).get("gleif_children") or {}).get("direct", 0)
    emp = 0
    try:
        emp = int(float(r.get("employees") or 0))
    except (TypeError, ValueError):
        pass
    listed = bool(r.get("listings")) or (r.get("ownership") or "").startswith("listed")
    home_isin = (r.get("ids") or {}).get("isin_count", 0) > 0 and (r.get("tier") or "").startswith("B")
    if listed or emp >= 1000 or r.get("enwiki") or (role == "parent" and kids >= 5):
        why = "listed" if listed else f"{emp} employees" if emp >= 1000 else "Wikipedia article" if r.get("enwiki") else f"parent of {kids} subsidiaries"
        return "major", why
    if role in ("parent", "regional_hq", "independent", "operating_subsidiary") or emp >= 250 or kids >= 1 or home_isin \
            or (r.get("ids") or {}).get("wikidata"):
        return "operating", "own subsidiaries, Wikidata item, securities issuer or operating role"
    return "minor_subsidiary", "local unit of a group without further signals"


def _city_eq(a: str | None, b: str | None) -> bool:
    import difflib
    import unicodedata
    def n(x):
        x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().upper()
        return re.sub(r"[^A-Z]", "", x)
    if (a or "").strip() and (a or "").strip() == (b or "").strip():
        return True
    a, b = n(a), n(b)
    return bool(a and b) and (a == b or a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.8)


_WD = None


def _website(r):
    """Official website: SEC/registry value, else Wikidata P856 (CC0) when the item has exactly one."""
    global _WD
    if r.get("website"):
        return {"url": r["website"], "source": "SEC EDGAR" if (r.get("ids") or {}).get("cik") else "registry"}
    q = (r.get("ids") or {}).get("wikidata")
    if not q:
        return None
    if _WD is None:
        p = Path(sys.argv[1]) / "work/wd-details.json"
        _WD = json.load(open(p)) if p.exists() else {}
    web = (_WD.get(q) or {}).get("web") or []
    return {"url": web[0], "source": "Wikidata P856 (CC0)"} if len(web) == 1 else None


def office_of(role: str, gl: dict | None) -> dict:
    """What the plotted address is. GLEIF records a legal (registered) address and a headquarters address separately;
    a registered office alone is never treated as a headquarters."""
    gl = gl or {}
    ro, hq = gl.get("registered_office") or {}, gl.get("headquarters") or {}
    same = bool(ro and hq) and ro.get("country") == hq.get("country") and (
        _city_eq(ro.get("city"), hq.get("city")) or (ro.get("lines") and ro.get("lines") == hq.get("lines"))
        or (ro.get("postal") and ro.get("postal") == hq.get("postal")))
    out = {"type": OFFICE.get(role, "subsidiary_headquarters"),
           "registered_office_same_as_hq": same if ro and hq else None}
    if ro and hq and not same:
        out["registered_office_only"] = {"city": ro.get("city") or None, "country": ro.get("country"),
                                         "note": "legal seat only; not shown as a headquarters"}
    return out


def build(ci: Path, batches: list[Path], out: Path) -> dict:
    W = ci / "work"
    parents_meta = json.load(open(W / "gleif-parents.json")) if (W / "gleif-parents.json").exists() else {}
    l1 = json.load(open(W / "gleif-l1.json"))["entities"] if (W / "gleif-l1.json").exists() else {}
    lei2q = wd_lei_map(W / "wd-lei.tsv")
    inv = {x["q"]: x for x in json.load(open(ci / "raw/companies-wd.json"))["companies"]}
    # parent industries (Wikidata P452, CC0): work/wd-parent-industry.json {qid: [industry labels]}, mapped with the pipeline rules
    parent_industry = {}
    if (W / "wd-parent-industry.json").exists():
        from enrich import sector_of
        for q, labs in json.load(open(W / "wd-parent-industry.json")).items():
            sec, src = sector_of(labs)
            if sec:
                parent_industry[q] = (sec, src.replace("industry: ", ""))
    logo_ok = {}
    lic_path = Path(__file__).resolve().parents[3] / "data/company-intel/registry-logo-licences.json"
    if lic_path.exists():
        logo_ok = {k: v for k, v in json.load(open(lic_path)).items() if v.get("status") == "ok"}
    parent_desc = json.load(open(W / "wd-parent-desc.json")) if (W / "wd-parent-desc.json").exists() else {}
    rows = [r for b in batches for r in json.load(open(b))["companies"]]
    ids = {r["id"] for r in rows}
    child_count = collections.Counter()
    for r in rows:
        p = (r.get("relationships") or {}).get("gleif_direct_parent")
        if p and f"lei:{p}" in ids:
            child_count[f"lei:{p}"] += 1

    def node_for_parent(lei: str) -> dict:
        q = lei2q.get(lei)
        meta = parents_meta.get(lei) or {}
        e = l1.get(lei) or {}
        name = (inv[q]["n"] if q in inv else None) or display_name(meta.get("name") or e.get("name") or lei)
        return {"id": f"lei:{lei}", "lei": lei, "name": name, "country": meta.get("country") or (e.get("headquarters") or {}).get("country"),
                "investedia_id": f"q:{q}" if q in inv else None, "wikidata": q,
                "hq": ({"lat": inv[q]["la"], "lon": inv[q]["lo"], "city": inv[q].get("city")} if q in inv and inv[q].get("la") is not None else None),
                "sector": inv[q].get("s") if q in inv else None, "source": "GLEIF Level 1/2 (CC0)" + (" + Investedia profile" if q in inv else "")}

    entities, groups, parent_nodes = [], {}, {}
    for r in sorted(rows, key=lambda x: x["id"]):
        rel = r.get("relationships") or {}
        dp, up = rel.get("gleif_direct_parent"), rel.get("gleif_ultimate_parent") or rel.get("gleif_direct_parent")
        role, why = role_of(r, child_count[r["id"]])
        if dp or up:
            relationship = {"type": "accounting consolidation", "source": "GLEIF Level 2 relationship records (CC0)",
                            "direct_parent_id": f"lei:{dp}" if dp else None, "ultimate_parent_id": f"lei:{up}" if up else None}
            for p in {dp, up} - {None}:
                parent_nodes.setdefault(p, node_for_parent(p))
        else:
            wp = rel.get("wikidata_parent")
            wp = (wp[0] if len(wp) == 1 else None) if isinstance(wp, list) else wp  # several P749 values: ambiguous, no link
            relationship = ({"type": "parent organisation", "source": "Wikidata P749 (CC0)",
                             "direct_parent_id": f"q:{wp}", "ultimate_parent_id": f"q:{wp}"} if wp else None)
        group_id = (relationship or {}).get("ultimate_parent_id") or (r["id"] if role == "parent" else None)
        hq = r.get("hq") or {}
        ent = {"id": r["id"], "name": r["name"], "legal_name": r.get("legal_name"), "role": role, "role_reason": why,
               "iso2": r["iso2"], "country": r.get("country"), "region": r.get("group"),
               "hq": {k: hq.get(k) for k in ("city", "lat", "lon", "precision", "source")},
               "registered_office": r.get("registered_office"),
               "office": office_of(role, l1.get((r.get("ids") or {}).get("lei"))),
               "significance": dict(zip(("level", "reason"), significance(r, role))), "group_id": group_id, "relationship": relationship,
               "sector": r.get("sector"), "sector_source": r.get("sector_source"),
               "ids": {k: v for k, v in {"lei": (r.get("ids") or {}).get("lei"), "wikidata": (r.get("ids") or {}).get("wikidata"), "cik": (r.get("ids") or {}).get("cik")}.items() if v or k != "cik"},
               "website": _website(r),
               "lifecycle": r.get("lifecycle") or {"code": "active_legal_entity", "text": "Legal entity active (GLEIF)"}, "sec_status": r.get("sec_status"),
               "projects": (r.get("links") or {}).get("projects") or [],
               "logo": ({"file": (r.get("logo") or {}).get("file"), "url": logo_ok[(r.get("logo") or {}).get("file")].get("url"),
                         "licence": logo_ok[(r.get("logo") or {}).get("file")]["licence"],
                         "artist": logo_ok[(r.get("logo") or {}).get("file")].get("artist"),
                         "page": logo_ok[(r.get("logo") or {}).get("file")].get("page"),
                         "note": "logos may be trademarks; shown to identify the company only"}
                        if (r.get("logo") or {}).get("file") in logo_ok else None), "tier": r.get("tier"), "batch": r.get("_batch"),
                 "ownership_model": r.get("ownership_model"), "facility_link_type": r.get("facility_link_type"), "ownership_role": r.get("ownership_role"),
                 "gem_counts": (r.get("gem_holdings") or {}).get("counts"),
                 "verification": ({"level": "provisional", "note": r["validation_note"]} if r.get("validation_note") else {"level": "verified"})}
        entities.append(ent)
        if group_id:
            g = groups.setdefault(group_id, {"group_id": group_id, "members": [], "countries": collections.Counter(),
                                             "roles": collections.Counter(), "projects": []})
            g["members"].append(r["id"])
            g["countries"][r["iso2"]] += 1
            g["roles"][role] += 1
            g["projects"] += [dict(p, via=r["id"]) for p in ent["projects"]]
    # enrichment from verified registry facts only: sector inherited from the parent group (labelled), and a one-line
    # factual description where no sourced description exists. No AI, no invented facts.
    role_words = {"operating_subsidiary": "an operating subsidiary", "regional_hq": "a regional headquarters", "local_entity": "a local entity",
                  "branch": "a branch", "parent": "the parent company", "independent": "a company"}
    desc_by_id = {r["id"]: r.get("description") for r in rows}
    for ent in entities:
        rel = ent["relationship"] or {}
        pnode = parent_nodes.get((rel.get("ultimate_parent_id") or "")[4:]) if (rel.get("ultimate_parent_id") or "").startswith("lei:") else None
        inherited = not ent["sector"] or "inherited" in (ent["sector_source"] or "")
        if inherited:
            own = own_sector(ent["name"], ent.get("legal_name"))
            psec = (parent_industry.get(pnode.get("wikidata")) if pnode else None)
            if own:
                ent["sector"], ent["sector_source"] = own, "entity's own registered name (activity keyword)"
            elif psec:
                ent["sector"], ent["sector_source"] = psec[0], f"inherited from parent group ({pnode['name']}); parent industry Wikidata: {psec[1]}"
            elif pnode and pnode.get("sector"):
                ent["sector"], ent["sector_source"] = pnode["sector"], f"inherited from parent group ({pnode['name']}) as listed on Investedia"
        d = desc_by_id.get(ent["id"])
        if d and d.get("text"):
            ent["description"] = d
        else:
            where = ", ".join(x for x in (ent["hq"].get("city") and ent["hq"]["city"].title(), ent["country"]) if x)
            pd = parent_desc.get(pnode.get("wikidata")) if pnode else None
            of = ""
            if pnode and ent["role"] not in ("parent", "independent"):
                of = f" of {pnode['name']}" + (f", {article(pd)} {pd}" if pd else "")
            sect = f" in {ent['sector'].lower()}" if ent["sector"] and "own registered name" in (ent["sector_source"] or "") else ""
            ent["description"] = {"text": f"{ent['name'].rstrip(' ,;')} is {role_words[ent['role']]}{sect}{of}, based in {where}.",
                                  "source": "composed from registry facts (GLEIF Level 1/2, CC0)" +
                                            ("; parent activity: Wikidata description (CC0)" if pd and of else "")}
    # dense groups: many single-site local entities of one group in one country (e.g. one company per business centre or land
    # parcel) stay in the registry but are collapsed into one country node on the Globe
    by_gc = collections.defaultdict(list)
    for ent in entities:
        if ent["group_id"] and ent["role"] == "local_entity":
            by_gc[(ent["group_id"], ent["iso2"])].append(ent)
    for (gid, cc), ents in by_gc.items():
        if len(ents) > DENSE:
            for ent in ents:
                ent["globe"] = "collapsed"
    for ent in entities:
        ent.setdefault("globe", "point")
    for gid, g in groups.items():
        lei = gid.split(":", 1)[1] if gid.startswith("lei:") else None
        g["parent"] = parent_nodes.get(lei) if lei else {"id": gid, "wikidata": gid.split(":", 1)[1],
                                                           "investedia_id": gid if gid.split(":", 1)[1] in inv else None,
                                                           "name": inv.get(gid.split(":", 1)[1], {}).get("n"), "source": "Wikidata P749 (CC0)"}
        if lei and f"lei:{lei}" in ids:
            g["parent"] = dict(g["parent"] or {}, in_release=True)
        g["countries"] = dict(g["countries"].most_common())
        g["roles"] = dict(g["roles"])
        g["presence"] = {"countries": len(g["countries"]), "entities": len(g["members"])}
    # group logo: a subsidiary without its own licensed logo may show its ultimate parent's licensed logo, labelled as the
    # group's mark (never as the subsidiary's own)
    own_logo = {e["id"]: e["logo"] for e in entities if e.get("logo")}
    import urllib.parse as _up
    for g in groups.values():
        par = g.get("parent") or parent_nodes.get(g["group_id"][4:]) or {}
        q = par.get("wikidata")
        f = _up.unquote(inv[q]["lg"]) if q in inv and inv[q].get("lg") else None
        if g["group_id"] not in own_logo and f in logo_ok:
            v = logo_ok[f]
            own_logo[g["group_id"]] = {"file": f, "url": v.get("url"), "licence": v["licence"], "artist": v.get("artist"),
                                       "page": v.get("page"), "note": "logos may be trademarks; shown to identify the company only"}
    for e in entities:
        gid = e.get("group_id")
        if not e.get("logo") and gid and gid != e["id"] and gid in own_logo:
            e["group_logo"] = dict(own_logo[gid], label="group logo", group_id=gid)
    out.mkdir(parents=True, exist_ok=True)
    json.dump({"schema": "investedia.company-registry/v1", "roles": ROLES, "count": len(entities), "entities": entities},
              open(out / "entities.json", "w"), ensure_ascii=False)
    gl = sorted(groups.values(), key=lambda g: (-g["presence"]["entities"], g["group_id"]))
    json.dump({"schema": "investedia.company-groups/v1", "count": len(gl), "groups": gl}, open(out / "groups.json", "w"), ensure_ascii=False)
    # light Globe index: members as [id, name, role, lat, lon, iso2]; parent shown once per group
    members = collections.defaultdict(list)
    for e in entities:
        if e["group_id"]:
            members[e["group_id"]].append(e)
    globe = []
    for g in gl:
        ms = members[g["group_id"]]
        coll = collections.Counter(e["iso2"] for e in ms if e["globe"] == "collapsed")
        globe.append({"g": g["group_id"], "p": (g["parent"] or {}).get("name"), "pi": (g["parent"] or {}).get("investedia_id"),
                      "m": [[e["id"], e["name"], e["role"], e["hq"]["lat"], e["hq"]["lon"], e["iso2"], e["significance"]["level"][0]]
                            for e in ms if e["globe"] == "point"],
                      "c": [[cc, n] for cc, n in sorted(coll.items())]})
    json.dump({"schema": "investedia.globe-groups/v1", "groups": globe}, open(out / "globe-groups.json", "w"), ensure_ascii=False,
              separators=(",", ":"))
    # lazy per-country profile shards (what a profile view loads on click)
    shard_dir = out / "profiles"
    shard_dir.mkdir(exist_ok=True)
    for old in shard_dir.glob("*.json"):
        old.unlink()
    by_cc = collections.defaultdict(list)
    for e in entities:
        by_cc[e["iso2"]].append({k: e[k] for k in ("id", "name", "legal_name", "role", "hq", "group_id", "relationship", "sector",
                                                    "sector_source", "description", "projects", "ids", "logo", "office", "significance")} | (
                                                    {"group_logo": e["group_logo"]} if e.get("group_logo") else {}))
    for cc, rows_cc in by_cc.items():
        json.dump({"schema": "investedia.company-profiles/v1", "iso2": cc, "count": len(rows_cc), "profiles": rows_cc},
                  open(shard_dir / f"{cc}.json", "w"), ensure_ascii=False, separators=(",", ":"))
    summary = {"entities": len(entities), "roles": dict(collections.Counter(e["role"] for e in entities)), "groups": len(gl),
               "groups_with_investedia_parent": sum(1 for g in gl if (g["parent"] or {}).get("investedia_id")),
               "multi_country_groups": sum(1 for g in gl if g["presence"]["countries"] > 1),
               "sector_missing": sum(1 for e in entities if not e["sector"]),
               "sector_inherited": sum(1 for e in entities if "inherited" in (e["sector_source"] or "")),
               "logos_licensed": sum(1 for e in entities if e.get("logo")),
               "group_logos": sum(1 for e in entities if e.get("group_logo")),
               "significance": dict(collections.Counter(e["significance"]["level"] for e in entities)),
               "offices": dict(collections.Counter(e["office"]["type"] for e in entities)),
               "registered_office_elsewhere": sum(1 for e in entities if e["office"].get("registered_office_only")),
               "description_sourced": sum(1 for e in entities if "registry facts" not in e["description"]["source"]),
               "entities_with_relationship": sum(1 for e in entities if e["relationship"]),
               "globe_points": sum(1 for e in entities if e["globe"] == "point"),
               "collapsed_into_country_nodes": sum(1 for e in entities if e["globe"] == "collapsed")}
    json.dump(summary, open(out / "summary.json", "w"), indent=1)
    print(json.dumps(summary))
    return summary


if __name__ == "__main__":
    a = sys.argv[1:]
    i = a.index("--out")
    out = Path(a[i + 1]); del a[i:i + 2]
    build(Path(a[0]), [Path(x) for x in a[1:]], out)

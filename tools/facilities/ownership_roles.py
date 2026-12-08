"""Ownership roles and shares on verified power-plant owner links (8 Dec 2026, owner request).

GEM's Global Integrated Power Tracker lists, per unit, "Owner(s) GEM Entity ID" (owners of record, with share) and
"Parent(s) GEM Entity ID" (parents through the ownership chain, with effective share), e.g. "E100000000646 [50%]".
gem.py merged both into owners_verified. This annotates every existing link with:
  role  "owner"  = the company (any of its GEM entities) is an owner of record of at least one unit of the plant,
        "parent" = it appears only as a parent: an indirect holding, never shown as direct ownership;
  share = largest share across the plant's units for that role (null when GEM gives none);
  as_of = GEM tracker releases.
Links with role "operator" are left as they are. No link is added or removed.

    python3 tools/facilities/ownership_roles.py GIPT_XLSX GEM_POWER_JSON [GEM_POWER_JSON...]
"""
import collections, json, re, sys
import openpyxl

PAIR = re.compile(r"(E\d{12})\s*(?:\[([\d.]+)%\])?")


def read_gipt(path):
    wb = openpyxl.load_workbook(path, read_only=True)
    it = wb["Power facilities"].iter_rows(values_only=True)
    h = next(it)
    c = {k: h.index(k) for k in h}
    R = collections.defaultdict(lambda: collections.defaultdict(dict))  # loc -> eid -> {owner: share, parent: share}
    for r in it:
        loc = f"gem:{r[c['GEM location ID']]}"
        for col, role in (("Owner(s) GEM Entity ID", "owner"), ("Parent(s) GEM Entity ID", "parent")):
            for eid, sh in PAIR.findall(str(r[c[col]] or "")):
                v = float(sh) if sh else None
                cur = R[loc][eid].get(role, -1)
                R[loc][eid][role] = max(cur if cur is not None else -1, v if v is not None else -1)
    return R


def main(gipt, *files):
    R = read_gipt(gipt)
    for f in files:
        d = json.load(open(f))
        eid_of = collections.defaultdict(set)  # company id -> GEM entity ids (from the link evidence across the whole file)
        for r in d["facilities"]:
            for o in r.get("owners_verified") or []:
                m = re.search(r"entity (E\d{12})", o.get("via") or "")
                if m:
                    eid_of[o["id"]].add(m.group(1))
        stats = collections.Counter()
        for r in d["facilities"]:
            for o in r.get("owners_verified") or []:
                if o.get("role") == "operator":
                    stats["operator (unchanged)"] += 1
                    continue
                roles = [R[r["id"]].get(e, {}) for e in eid_of[o["id"]]]
                own = [x["owner"] for x in roles if "owner" in x]
                par = [x["parent"] for x in roles if "parent" in x]
                if own:
                    o["role"], s = "owner", max(own)
                elif par:
                    o["role"], s = "parent", max(par)
                else:
                    o["role"], s = "owner", -1  # not found in GIPT columns: keep the existing reading
                    stats["no role found (kept as owner)"] += 1
                o["share"] = None if s is None or s < 0 else round(s, 2)
                stats[o["role"]] += 1
        d["ownership_roles"] = {"note": __doc__.strip().split("\n\n")[1].replace("\n", " "), "as_of": "GEM Global Integrated Power Tracker Sept 2026; "
                                "Global Energy Ownership Tracker Nov 2026 (CC BY 4.0)", "counts": dict(stats)}
        json.dump(d, open(f, "w"), ensure_ascii=False, separators=(",", ":"))
        print(f, dict(stats))


if __name__ == "__main__":
    main(*sys.argv[1:])

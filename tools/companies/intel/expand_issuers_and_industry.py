"""Resumable offline acquisition from current GLEIF L1/L2, ISIN, GEM entity mapping and GeoNames.
Reuses existing classification, name normalization and geocoding. The result is a
candidate queue, not a publication-ready claim: existing directory LEI/Wikidata
aliases and restricted-list identity checks still need the complete pipeline.
Usage: python expand_known_groups.py SNAPSHOT_DIR INPUT_DIR OUT.json
INPUT_DIR: accepted.jsonl, existing.jsonl, known_ultimate_parents.json, countries.json
SNAPSHOT_DIR: lei2.zip, rr.zip, cities1000.zip, isin.zip, gem-lei.zip (versioned GLEIF metadata and hashes).
"""
import collections, csv, hashlib, io, json, re, sys, zipfile
from pathlib import Path
from common import norm_name, SOUTHEAST_ASIA, LATIN_AMERICA, CARIBBEAN, MIDDLE_EAST, OCEANIA
from pipeline import classify, NUMBERED, ascii_lower, OFFSHORE, DupIndex, Geo
from enrich import display_name, hq_verification, ownership_type

AFRICA = set("DZ AO BJ BW BF BI CM CV CF TD KM CG CD DJ EG GQ ER SZ ET GA GM GH GN GW CI KE LS LR LY MG MW ML MR MU MA MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW".split())
EAST_ASIA=set("CN HK JP KR MO MN TW".split())
SOUTH_ASIA=set("AF BD BT IN MV NP PK LK".split())
GROUPS=[("Africa",AFRICA),("Southeast Asia",SOUTHEAST_ASIA),("Middle East",MIDDLE_EAST),("Latin America",LATIN_AMERICA),("Caribbean",CARIBBEAN),("East Asia",EAST_ASIA),("South Asia",SOUTH_ASIA),("Oceania",OCEANIA)]
CAP={"Africa":250,"Southeast Asia":250,"Middle East":200,"Latin America":200,"Caribbean":150,"East Asia":200,"South Asia":200,"Oceania":150}
EXTRA_VEHICLES=re.compile(r"\b(?:holdings?|holding company|nominee|nominees|trustee|portfolio|special purpose|financing|property fund|spv|funding|investment vehicle|holdco|bidco|finco|propco|securiti[sz]ation)\b",re.I)
def group(cc):
    return next((g for g,cs in GROUPS if cc in cs),None)
def read_jsonl(path):
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
def rows(path):
    with zipfile.ZipFile(path) as z:
        with z.open(next(n for n in z.namelist() if n.endswith(".csv"))) as f:
            it=csv.reader(io.TextIOWrapper(f, encoding="utf-8-sig",newline=""))
            hdr=next(it); yield hdr,it
def filehash(p):
    with p.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
def main(snap, inp, out):
    snap,inp,out=map(Path,(snap,inp,out))
    accepted=read_jsonl(inp/"accepted.jsonl")
    parents=json.loads((inp/"known_ultimate_parents.json").read_text())
    cn=json.loads((inp/"countries.json").read_text())
    by_name={v.casefold():k for k,v in cn.items()}
    names=set(); unknown=set()
    for n,cc,country in read_jsonl(inp/"existing.jsonl"):
        k=norm_name(n); cc=(cc or by_name.get(str(country).casefold()) or "").upper()
        if k and cc:names.add((k,cc))
        elif k: unknown.add(k)
    exlei={r["lei"] for r in accepted}|set(parents)
    regset={(r["r"].get("authority"),r["r"].get("id")) for r in accepted if r.get("r") and r["r"].get("id")}
    for r in accepted:
        for x in [r["n"],r["legal"]]:
            if x:names.add((norm_name(x),r["cc"]))
    duplicate=DupIndex(names)
    country_count=collections.Counter(r["cc"] for r in accepted)
    group_count=collections.Counter((r["parent"],r["cc"]) for r in accepted if r.get("parent") and str(r.get("tier","")).startswith("D"))
    reasons=collections.Counter(); relation=collections.defaultdict(set); direct=collections.defaultdict(set)
    for h,it in rows(snap/"rr.zip"):
        idx={k:i for i,k in enumerate(h)}
        def get(r,k):return r[idx[k]]
        for r in it:
            if get(r,"Registration.RegistrationStatus")!="PUBLISHED" or get(r,"Relationship.RelationshipStatus")!="ACTIVE":continue
            a,b,t=(get(r,k) for k in ("Relationship.StartNode.NodeID","Relationship.EndNode.NodeID","Relationship.RelationshipType"))
            if t=="IS_ULTIMATELY_CONSOLIDATED_BY" and b in parents and a not in exlei and a!=b:relation[a].add(b)
            if t=="IS_DIRECTLY_CONSOLIDATED_BY":direct[a].add(b)
    # Two official identity crosswalks supply additional issuer / industrial-entity leads.
    isin=collections.defaultdict(collections.Counter); gems=collections.defaultdict(set)
    target_codes=set().union(*(cs for _,cs in GROUPS))
    for h,it in rows(snap/"isin.zip"):
        li,ii=h.index("LEI"),h.index("ISIN")
        for r in it:
            cc=r[ii][:2]
            if cc in target_codes and r[li] not in exlei:isin[r[li]][cc]+=1
    for h,it in rows(snap/"gem-lei.zip"):
        li,gi=h.index("LEI"),h.index("GEM")
        for r in it:
            if r[li] not in exlei:gems[r[li]].add(r[gi])
    want=set(relation)|set(parents)|set(isin)|set(gems)
    print("mapped domestic issuer leads",len(isin),"GEM entity leads",len(gems),flush=True)
    print("known parent IDs",len(parents),"current child IDs",len(relation),flush=True)
    parsed={}; scan=0
    for hdr,it in rows(snap/"lei2.zip"):
        idx={k:i for i,k in enumerate(hdr)}
        leiidx=idx["LEI"]
        ks=["LEI","Entity.LegalName","Entity.EntityStatus","Entity.EntityCategory","Entity.LegalJurisdiction","Entity.EntityCreationDate","Registration.RegistrationStatus","Registration.ValidationSources","Entity.RegistrationAuthority.RegistrationAuthorityID","Entity.RegistrationAuthority.RegistrationAuthorityEntityID"]
        for prefix in ["Entity.LegalAddress","Entity.HeadquartersAddress"]:
            ks.extend(prefix+"."+k for k in ["City","Country","Region"])
        ks.extend(k for k in hdr if re.fullmatch(r"Entity\.(?:OtherEntityNames\.OtherEntityName|TransliteratedOtherEntityNames\.TransliteratedOtherEntityName)\.\d+",k))
        ix=[(k,idx[k]) for k in ks if k in idx]
        for r in it:
            scan+=1; lei=r[leiidx]
            if lei not in want:continue
            parsed[lei]={k:r[i] for k,i in ix}
    print("scanned",scan,"matched",len(parsed),flush=True)
    geo=Geo(snap/"cities1000.zip"); candidates=[]
    for lei in sorted(want-set(parents)):
        ps=relation.get(lei,set())
        r=parsed.get(lei)
        if not r or len(ps)>1:reasons["missing or conflicting relationship identity"]+=1;continue
        parent=next(iter(ps)) if ps else None; pr=parsed.get(parent) if parent else None
        if parent and (not pr or pr.get("Entity.EntityStatus")!="ACTIVE"):parent=None;pr=None
        cc=r.get("Entity.HeadquartersAddress.Country"); g=group(cc)
        if not g or cc in OFFSHORE or r.get("Entity.LegalJurisdiction") in OFFSHORE or r.get("Entity.LegalAddress.Country")!=cc:reasons["outside target geography or HQ/registry mismatch"]+=1;continue
        issuer_count=isin.get(lei,{}).get(cc,0); gem_ids=sorted(gems.get(lei,set()));
        if not parent and not issuer_count and not gem_ids:reasons["no source-qualified relevance"]+=1;continue
        if country_count[cc]>=CAP[g]:reasons["cumulative country cap reached"]+=1;continue
        if parent and group_count[parent,cc]>=3:reasons["cumulative subsidiary cap reached"]+=1;continue
        if r.get("Entity.EntityStatus")!="ACTIVE" or r.get("Registration.RegistrationStatus")!="ISSUED" or r.get("Registration.ValidationSources")!="FULLY_CORROBORATED":reasons["not active issued fully corroborated"]+=1;continue
        legal=r.get("Entity.LegalName",""); alias=[v for k,v in r.items() if "EntityName." in k and v]
        e={"category":r.get("Entity.EntityCategory"),"name":legal,"other_names":alias,"jurisdiction":r.get("Entity.LegalJurisdiction"),"headquarters":{"country":cc},"registered_office":{"country":cc}}
        if classify(e,None,{},False)[0]!="commercial" or EXTRA_VEHICLES.search(legal) or NUMBERED.search(ascii_lower(legal)):reasons["non-commercial or potential vehicle"]+=1;continue
        if not legal or duplicate.check([legal]+alias,cc,cn.get(cc,cc)) or any(norm_name(n) in unknown for n in [legal]+alias):reasons["name duplicate candidate"]+=1;continue
        reg=(r.get("Entity.RegistrationAuthority.RegistrationAuthorityID"),r.get("Entity.RegistrationAuthority.RegistrationAuthorityEntityID"))
        if not all(reg) or reg in regset:reasons["missing or duplicate registry ID"]+=1;continue
        city=r.get("Entity.HeadquartersAddress.City"); hq=geo.city(cc,city)
        # no guessing a city by last word, multiple matches or country centroid
        if not hq or hq["confidence"]!="unique":reasons["HQ ambiguous or missing"]+=1;continue
        if not (geo.idx.get((cc,city.casefold())) or geo.idx.get((cc,ascii_lower(city)))):reasons["HQ not exact city alias"]+=1;continue
        ro=geo.city(cc,r.get("Entity.LegalAddress.City"))
        hq.update({"city":city,"address_country":cc,"verification":hq_verification(None,hq,ro),"from_address":"GLEIF headquarters address"})
        pname=(pr or {}).get("Entity.LegalName"); pc=(pr or {}).get("Entity.HeadquartersAddress.Country") or (pr or {}).get("Entity.LegalAddress.Country")
        if parent and (not pname or not pc):reasons["missing parent facts"]+=1;continue
        n=display_name(legal)
        if not re.search(r"[A-Za-z]",n or ""):
            alt=next((x for x in alias if re.search(r"[A-Za-z]{3}",x)),None)
            if alt:n=display_name(alt)
        own,why=ownership_type([],bool(issuer_count),[],[],pc,cc,bool(parent))
        if not parent and not issuer_count:own,why="ownership not established","GEM entity identifier crosswalk does not establish ownership"
        candidates.append({"id":"lei:"+lei,"name":n,"legal_name":legal,"iso2":cc,"country":cn.get(cc,cc),"group":g,"class":"commercial","status":"candidate","tier":("B: registry + securities-issuer mapping" if issuer_count else "G: registry + GEM entity mapping" if gem_ids else "D: registry + known group"),"hq":hq,"registered_office":{"country":cc,"city":r.get("Entity.LegalAddress.City"),"region":r.get("Entity.LegalAddress.Region")},"ids":{"lei":lei,"registry":{"authority":reg[0],"id":reg[1]}},"ownership":own,"ownership_reason":why,"ultimate_accounting_parent":({"lei":parent,"name":pname,"country":pc} if parent else None),"gem_entity_ids":gem_ids,"domestic_isin_count":issuer_count,"direct_accounting_parent_leis":sorted(direct.get(lei,[])),"sector":None,"description":None,"logo":None,"evidence":[{"source":"GLEIF Golden Copy L1","policy":"GLEIF","id":lei,"validation":"FULLY_CORROBORATED","publication_date":"2026-12-02T16:00:00Z"},]+([{"source":"GLEIF Golden Copy L2","policy":"GLEIF","id":parent,"relation":"IS_ULTIMATELY_CONSOLIDATED_BY","status":"ACTIVE","publication_date":"2026-12-02T16:00:00Z"}] if parent else [])+([{"source":"GLEIF–ANNA ISIN-LEI mapping","id":lei,"count":issuer_count,"as_of":"2026-12-02","note":"domestic security issuance is not a stock listing"}] if issuer_count else [])+([{"source":"GLEIF–GEM entity ID crosswalk","ids":gem_ids,"as_of":"2026-11-30","note":"entity identity, not proof of project ownership"}] if gem_ids else []),"needs":["cross-check full Wikidata LEI aliases and listed-company identity","verify economic activity; not a project or financing vehicle","final publication gate"],"rights":{"identity":"CC0","coordinates":"GeoNames CC BY 4.0; city precision"}})
    # Country round-robin: lowest current coverage first, priority region tie-breaker.
    bycc=collections.defaultdict(list)
    for r in sorted(candidates,key=lambda x:(bool(x["gem_entity_ids"]),bool(x["domestic_isin_count"]))):bycc[r["iso2"]].append(r)
    order=sorted(bycc,key=lambda c:(country_count[c],next(i for i,(g,_) in enumerate(GROUPS) if g==group(c)),c))
    selected=[]; newregs=set(); newnames=set()
    while len(selected)<1404:
        moved=False
        for cc in order:
            while bycc[cc] and country_count[cc]<CAP[group(cc)] and len(selected)<1404:
                r=bycc[cc].pop(); gk=((r["ultimate_accounting_parent"] or {}).get("lei"),cc); k=(norm_name(r["legal_name"]),cc); reg=r["ids"]["registry"]; rk=(reg["authority"],reg["id"])
                if (gk[0] and group_count[gk]>=3) or k in newnames or rk in newregs:continue
                selected.append(r);group_count[gk]+=bool(gk[0]);country_count[cc]+=1;newnames.add(k);newregs.add(rk);moved=True;break
        if not moved:break
    result={"schema":"investedia.company-acquisition-candidates/v1","publication":False,"source_hashes":{f:filehash(snap/f) for f in ["lei2.zip","rr.zip","cities1000.zip","isin.zip","gem-lei.zip"]},"scanned":scan,"known_parent_count":len(parents),"relationship_child_count":len(relation),"isin_leads":len(isin),"gem_leads":len(gems),"candidates_before_caps":len(candidates),"selected_count":len(selected),"countries":dict(collections.Counter(r["iso2"] for r in selected)),"regions":dict(collections.Counter(r["group"] for r in selected)),"held_reasons":dict(reasons),"companies":selected}
    out.write_text(json.dumps(result,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8");print({k:v for k,v in result.items() if k!="companies"},flush=True)
if __name__=="__main__":main(*sys.argv[1:])


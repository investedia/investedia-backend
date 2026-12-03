"""Reconcile candidate group caps against all current GLEIF ultimate-parent edges."""
import json,collections,sys
from pathlib import Path
from expand_issuers_and_industry import rows
def main(rr, accepted, candidates, out):
    d=json.load(open(candidates)); old=[json.loads(l) for l in open(accepted)]; want={r['lei'] for r in old}|{r['ids']['lei'] for r in d['companies']}
    rel=collections.defaultdict(set)
    for h,it in rows(Path(rr)):
        ix=[h.index(k) for k in ['Registration.RegistrationStatus','Relationship.RelationshipStatus','Relationship.RelationshipType','Relationship.StartNode.NodeID','Relationship.EndNode.NodeID']]
        for r in it:
            a,b,t,c,p=(r[i] for i in ix)
            if (a,b,t)==('PUBLISHED','ACTIVE','IS_ULTIMATELY_CONSOLIDATED_BY') and c in want and c!=p:rel[c].add(p)
    counts=collections.Counter((p,r['cc']) for r in old for p in rel[r['lei']])
    keep=[]; held=[]
    for r in d['companies']:
        ps=rel[r['ids']['lei']]; cc=r['iso2']
        if len(ps)>1 or any(counts[p,cc]>=3 for p in ps):
            held.append({'id':r['id'],'reason':'ambiguous or cumulative parent cap'});continue
        r['reported_ultimate_accounting_parent_leis']=sorted(ps)
        if ps and not r['ultimate_accounting_parent']:
            r['ownership']='accounting parent reported; identity not yet enriched'
            r['ownership_reason']='active published GLEIF ultimate accounting consolidation edge'
        counts.update((p,cc) for p in ps);keep.append(r)
    d.update(companies=keep,selected_count=len(keep),countries=dict(collections.Counter(r['iso2'] for r in keep)),regions=dict(collections.Counter(r['group'] for r in keep)),group_postcheck_held=held)
    Path(out).write_text(json.dumps(d,ensure_ascii=False,separators=(',',':'))+'\n')
    print(len(keep),len(held),d['regions'])
if __name__=='__main__':main(*sys.argv[1:])

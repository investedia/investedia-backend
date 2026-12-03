"""Small rate-respecting GEM asset identity probe. Candidate references only.
No asset redistribution or new public map points; inspect dataset rights and dedup before release."""
import json,sys,time,urllib.request,urllib.parse,urllib.error,collections
from pathlib import Path
def main(crosswalk,out):
    d=json.load(open(crosswalk)); mapping=collections.defaultdict(list)
    for r in d['rows']:
        for g in r['gem_entity_ids']:mapping[g].append(r['company_id'])
    # Select a small balanced sample, one entity per country before second passes.
    regions=collections.defaultdict(list)
    for r in d['rows']:regions[r['country']].extend(r['gem_entity_ids'])
    ids=[]
    for cc in sorted(regions,key=lambda c:(c in {'US','GB','DE','FR'},c)):
        for g in regions[cc][:1]:
            if g not in ids:ids.append(g)
    links={}; calls=[]
    for start in range(0,min(40,len(ids)),10):
        group=ids[start:start+10]
        url='https://api.globalenergymonitor.org/assets?'+urllib.parse.urlencode([('owner_entity_id',g) for g in group]+[('limit',500)])
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Investedia company project evidence review'}),timeout=30) as f:d=json.load(f)
        except (urllib.error.HTTPError,urllib.error.URLError,TimeoutError) as e:
            calls.append({'url':url,'error':str(e)});break
        calls.append({'url':url,'total':d.get('total'),'received':len(d.get('results',[]))})
        for r in d.get('results',[]):
            if not r.get('asset_id'):continue
            for owner in r.get('owners') or []:
                for company in mapping.get(owner.get('entity_id'),[]):
                    k=(company,r['asset_id'])
                    links[k]={'company_id':company,'gem_entity_id':owner['entity_id'],'asset_id':r['asset_id'],'location_id':r.get('location_id'),'asset_type':r.get('asset_type'),'country':r.get('country'),'source':r.get('wiki_url') or 'https://api.globalenergymonitor.org'+r.get('url',''),'relationship':'direct owner in source response','share':owner.get('ownership_share'),'publication':False}
        time.sleep(2)
    result={'schema':'investedia.gem-direct-link-candidates/v1','publication':False,'retrieval_date':'2026-12-03','note':'Exact owner identifier only; no inferred ownership; source reuse and cross-project canonical reconciliation pending. Partial bounded query, no pagination.','calls':calls,'links':list(links.values())}
    Path(out).write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n')
    print('calls',len(calls),'links',len(links),'companies',len({x[0] for x in links}),'assets',len({x[1] for x in links}));print(collections.Counter(r['asset_type'] for r in links.values()))
if __name__=='__main__':main(*sys.argv[1:])

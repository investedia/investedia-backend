/* Offline review only. No fetching, deployment or write to existing data.
 * Input: object holding pinned snapshots, see release README.
 * Output: additive review overlay; unresolved evidence never becomes a public claim.
 */
const normalize = s => String(s||"").normalize("NFKC").toLowerCase()
 .replace(/株式会社|有限会社|合同会社|股份有限公司|有限责任公司|有限責任公司|有限公司|주식회사/g," ")
 .replace(/\p{Script=Latin}\p{M}*/gu,m=>m.normalize("NFD").replace(/\p{M}/gu,""))
 .normalize("NFC").replace(/&/g," and ").replace(/[^\p{L}\p{N}\p{M}]+/gu," ").trim().replace(/\s+/g," ");
const keyName = s => normalize(s).replace(/\b(?:plc|ltd|limited|inc|incorporated|corp|corporation|co|company|sa|ag|nv|bv|ab|as|llc|jsc|pjsc|pt|bhd|berhad)\b/g," ").replace(/\s+/g," ").trim();
const tally=(list,fn)=>list.reduce((o,r)=>(o[fn(r)]=(o[fn(r)]||0)+1,o),{});
const unique = xs => [...new Set(xs.filter(Boolean))];
const add=(m,k,v)=>{if(k){if(!m.has(k))m.set(k,[]);m.get(k).push(v)}};
const validCoord=(lat,lon)=>typeof lat==="number"&&typeof lon==="number"&&Math.abs(lat)<=90&&Math.abs(lon)<=180;
function km(a,b){const r=Math.PI/180;const x=Math.sin((a.lat-b.lat)*r/2)**2+Math.cos(a.lat*r)*Math.cos(b.lat*r)*Math.sin((a.lon-b.lon)*r/2)**2;return 6371*2*Math.asin(Math.sqrt(Math.min(1,x)))}
function companyReview(input){
 const rows=input.batches.flatMap(b=>b.companies), existing=input.existing.flatMap(b=>b.companies), byQ=new Map(), byName=new Map(), byLEI=new Map(), byId=new Map(), byNewName=new Map(), countryNames=new Map();
 for(const r of rows){countryNames.set(normalize(r.country),r.iso2);add(byLEI,r.ids?.lei,r);add(byId,r.id,r);for(const n of unique([r.name,r.legal_name].map(keyName)))add(byNewName,r.iso2+"|"+n,r);}
 for(const r of existing){const cc=String(r.cc||countryNames.get(normalize(r.country||r.c))||"").toUpperCase();
  const id=r.q||r.sources?.map(s=>s.url?.match(/wikidata\.org\/(?:wiki|entity)\/(Q\d+)/)?.[1]).find(Boolean);
  add(byQ,id,r);for(const n of unique([r.n,r.name,r.legal_name].map(keyName)))if(cc)add(byName,cc+"|"+n,r);
 }
 const allowed=new Set(["GLEIF","Wikidata","NTA Japan","GeoNames"]);
 const company=[], holds=[], qseen=new Map(), regseen=new Map();
 for(const r of rows){add(qseen,r.ids?.wikidata,r);const reg=r.ids?.registry;if(reg?.authority&&reg.id)add(regseen,reg.authority+"|"+reg.id,r);}
 for(const r of rows){
  const flags=[];const id=r.id, h=r.hq||{}, e=(r.evidence||[]).filter(v=>v.counts), reg=r.ids?.registry;
  if(r.status!=="publication_ready"||r.class!=="commercial"||r.duplicate)flags.push("original-gate");
  if(!id||byId.get(id)?.length!==1||!r.ids?.lei||byLEI.get(r.ids.lei)?.length!==1||qseen.get(r.ids?.wikidata)?.length>1||reg&&regseen.get(reg.authority+"|"+reg.id)?.length>1)flags.push("duplicate-identity");
  if(!String(r.name||"").trim()||!validCoord(h.lat,h.lon)||!h.source||h.verification?.state==="conflict"||(h.address_country&&h.address_country!==r.iso2))flags.push("hq-or-name");
  if(e.length<2||!e.some(v=>v.policy==="GLEIF"&&v.validation==="FULLY_CORROBORATED")||e.some(v=>!allowed.has(v.policy))||(r.needs||[]).some(n=>n.startsWith("review")))flags.push("evidence");
  if(byQ.has(r.ids?.wikidata))flags.push("existing-wikidata");
  const names=unique([r.name,r.legal_name].map(keyName));
  if(names.some(n=>byName.has(r.iso2+"|"+n)))flags.push("existing-name-country");
  if(names.some(n=>unique((byNewName.get(r.iso2+"|"+n)||[]).map(x=>x.id)).length>1))flags.push("batch-name-country");
  // A vehicle can escape the original name rule, especially in translated names.
  if(/\b(?:holding vehicle|nominee|nominees|trustee for|special purpose|holdco|bidco|finco|propco|spv)\b/i.test([r.name,r.legal_name].join(" ")))flags.push("potential-vehicle");
  if(flags.length){holds.push({id,flags});continue;}
  const parent=r.parent, pLEI=r.relationships?.gleif_direct_parent||r.relationships?.gleif_ultimate_parent;
  const p=byLEI.get(pLEI);const parentLink=p?.length===1&&p[0].id!==id?{id:p[0].id,via:r.relationships.gleif_direct_parent?"GLEIF direct accounting parent":"GLEIF ultimate accounting parent"}:null;
  // No logo is carried unless independently licence-verified; original links remain candidates.
  const description=r.description?.source==="Wikidata description (CC0)"&&r.description.text?{text:r.description.text,source:r.description.source}:null;
  const facts={hq:{city:h.city,country:r.iso2,precision:h.precision,source:h.source,verification:h.verification?.state},ownership:{type:r.ownership,source:r.ownership_reason},sector:r.sector?{name:r.sector,source:r.sector_source,inherited:String(r.sector_source||"").startsWith("inherited")}:null};
  if(parent?.lei&&parent?.name&&parent.source==="GLEIF Level 2 (CC0)")facts.accounting_parent={lei:parent.lei,name:parent.name,country:parent.country,source:parent.source};
  const descriptionFacts=[];
  if(h.city&&h.source)descriptionFacts.push({label:"headquarters",value:h.city+", "+r.country,source:h.source});
  if(facts.sector&&!facts.sector.inherited&&facts.sector.source)descriptionFacts.push({label:"sector",value:facts.sector.name,source:facts.sector.source});
  if(facts.accounting_parent)descriptionFacts.push({label:"accounting parent",value:facts.accounting_parent.name,source:facts.accounting_parent.source});
  company.push({id,iso2:r.iso2,tier:r.tier,entity_type:(r.ownership||"").includes("subsidiary")?"subsidiary":"other",description,description_facts:descriptionFacts,logo:null,logo_review_pending:!!r.logo,public_sector:facts.sector,accounting_parent:facts.accounting_parent||null,parentLink,news_candidates:(r.links?.news||[]).length,project_candidates:(r.links?.projects||[]).length});
 }
 const ready=new Set(company.map(r=>r.id)), overlay=new Map(company.map(c=>[c.id,c]));
 for(const c of company){if(c.parentLink&&!ready.has(c.parentLink.id))c.parentLink=null;c.verified_project_refs=[];}
 for(const p of input.invest.projects)for(const e of p.exposures||[]){
  const matches=byLEI.get(e.lei)||[];const v=e.verification;
  if(matches.length!==1||!ready.has(matches[0].id)||!["A","B"].includes(v?.category)||!v.link?.length)continue;
  const c=overlay.get(matches[0].id);c.verified_project_refs.push({project_id:p.id,relation:"listed-company exposure",category:v.category,exposure_type:v.exposure_type,evidence_ref:p.id,verified_at:v.verified_at});
 }
 for(const p of input.projects.projects)for(const o of p.own||[]){
  if(p.validation_status!=="verified"||!o.qid||!o.role)continue;
  const matches=qseen.get(o.qid)||[];
  if(matches.length!==1||!ready.has(matches[0].id))continue;
  const source=(p.src||[]).find(s=>s.licence==="CC0 1.0"&&s.field_list?.includes("own"));
  if(source)overlay.get(matches[0].id).verified_project_refs.push({project_id:p.k,relation:o.role,category:"Wikidata owner/operator fact; not an investment-exposure verification",source_url:source.url,verified_at:source.checked_at});
 }
 return {company,holds,summary:{recovered:rows.length,countries:unique(rows.map(r=>r.iso2)).length,review_candidates:company.length,held:holds.length,hold_reasons:tally(holds.flatMap(r=>r.flags),x=>x),tiers:tally(company,r=>r.tier),regions:tally(rows,r=>r.group),review_countries:tally(company,r=>r.iso2),subsidiaries:company.filter(r=>r.entity_type==="subsidiary").length,descriptions:company.filter(r=>r.description).length,description_facts:company.filter(r=>r.description_facts.length).length,logos_held:company.filter(r=>r.logo_review_pending).length,sector_missing:company.filter(r=>!r.public_sector).length,sector_inherited:company.filter(r=>r.public_sector?.inherited).length,parent_facts:company.filter(r=>r.accounting_parent).length,parent_links:company.filter(r=>r.parentLink).length,verified_project_ref_companies:company.filter(r=>r.verified_project_refs.length).length,verified_project_refs:company.reduce((n,r)=>n+r.verified_project_refs.length,0)}};
}
function projectReview(input){
 const b=input.projects.projects.map(r=>({id:r.k,name:r.n,country:r.cc,lat:r.la,lon:r.lo})).concat(input.energy.plants.map(r=>{const f=Object.fromEntries(input.energy.fields.map((x,i)=>[x,i]));return {id:r[f.id],name:r[f.name],country:r[f.cc],lat:r[f.lat],lon:r[f.lon]}}),input.invest.projects.map(r=>({id:r.id,name:r.name,country:r.cc,lat:r.lat,lon:r.lon})));
 const ids=new Set(b.map(r=>r.id)), byCountry=new Map(), names=new Map();for(const r of b){add(byCountry,r.country,r);add(names,r.country+"|"+keyName(r.name),r)}
 const candidates=[], held=[];
 for(const r of input.scale.projects){
  const q=r.external_ids?.wikidata||r.k, source=(r.src||[]).find(s=>s.licence==="CC0 1.0"&&s.url?.endsWith("/"+q));
  let reason=null;
  if(ids.has(r.k)||ids.has(q))reason="existing-id";
  else if(names.has(r.cc+"|"+keyName(r.n)))reason="existing-name-country";
  else if(!validCoord(r.la,r.lo)||r.validation_status!=="verified"||!source||!r.status_source||!r.s||typeof r.coordinate_precision!=="number"||r.coordinate_precision>0.001)reason="missing-qualified-evidence";
  else if((byCountry.get(r.cc)||[]).some(x=>validCoord(x.lat,x.lon)&&km(x,{lat:r.la,lon:r.lo})<=5))reason="nearby-existing-site-review";
  if(reason){held.push({id:r.k,reason});continue}
  candidates.push({id:r.k,country:r.cc,name:r.n,type:r.t,source,source_as_of:source.checked_at,status_as_of:r.display_status,status_date:r.status_date||null,lat:r.la,lon:r.lo,coordinate_precision:r.coordinate_precision,source_record_ref:r.k,review_state:"candidate; current status and cross-source identity need refresh"});
  const p={id:r.k,name:r.n,country:r.cc,lat:r.la,lon:r.lo};ids.add(p.id);add(names,p.country+"|"+keyName(p.name),p);add(byCountry,p.country,p);
 }
 return {candidates,held,summary:{existing_records:b.length,source_records:input.scale.projects.length,candidate_sites:candidates.length,held:held.length,hold_reasons:tally(held,r=>r.reason),types:tally(candidates,r=>r.type),countries:tally(candidates,r=>r.country)}};
}
function historicalReview(input,company){
 const rows=input.batches.flatMap(b=>b.companies), eligible=new Set(company.company.map(r=>r.id)), byName=new Map(), byQ=new Map();
 for(const r of rows){if(!eligible.has(r.id))continue;for(const n of unique([r.name,r.legal_name].map(normalize)))add(byName,r.iso2+"|"+n,r.id);if(r.ids?.wikidata)add(byQ,r.ids.wikidata,r.id)}
 const leads=[],seen=new Set(), links=[];
 for(const doc of input.iati)for(const a of doc.articles||[]){
  const c=a.verified_claims?.[0], aid=c?.url?.match(/[?&]aid=([^&]+)/)?.[1], title=c?.statement?.match(/“([^”]+)”/)?.[1];
  if(!aid||seen.has(aid)||!a.country_code||!title||c.status!=="verified-primary"||!c.date)continue;seen.add(aid);
  const hits=unique(byName.get(a.country_code+"|"+normalize(title))||[]);
  const row={activity_id:aid,event_id:a.event_id,country:a.country_code,title,actual_start:c.date,publisher:c.source,source_url:c.url,review_state:"country-level historical activity; dataset licence, location, current status and project identity pending"};
  leads.push(row);if(hits.length===1)links.push({company_id:hits[0],event_id:a.event_id,activity_id:aid,rule:"exact full name + country; verify role before publication",source_url:c.url});
 }
 const historicalLinks=[];for(const [id,rels] of Object.entries(input.historicalLinks||{}))for(const r of rels){const ids=unique(byQ.get(r.qid)||[]);if(ids.length===1)historicalLinks.push({company_id:ids[0],event_id:id,rule:"existing reviewed Wikidata ID link",qid:r.qid});}
 return {leads,links,historicalLinks,summary:{unique_activity_leads:leads.length,countries:unique(leads.map(r=>r.country)).length,publishable_map_points:0,company_link_candidates:links.length,existing_qid_links:historicalLinks.length,by_publisher:tally(leads,r=>r.publisher)}};
}
function run(input){const companies=companyReview(input),projects=projectReview(input),historical=historicalReview(input,companies);return {companies,projects,historical};}
if(typeof module!=="undefined"){module.exports={run,companyReview,projectReview,historicalReview,normalize,keyName,km};if(require.main===module){const fs=require("node:fs");const [input,out]=process.argv.slice(2);if(!input||!out)throw Error("usage: node release_review.cjs INPUT.json OUTPUT.json");fs.writeFileSync(out,JSON.stringify(run(JSON.parse(fs.readFileSync(input,"utf8"))),null,2)+"\n");}}

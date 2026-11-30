#!/usr/bin/env python3
"""Companies globe backfill (owner, 30 Nov 2026): more companies per country and sector, logos, and short summaries.

Stages (each can be switched off):
  1. discover  Wikidata SPARQL: businesses with a headquarters that has coordinates, per country, most-linked first
               (Wikipedia sitelinks = how well known). Skips companies already in companies-wd.json. Free.
  2. logos     Wikidata P154 logo file from Wikimedia Commons, as a 128 px PNG; rejected under 64 px. Free.
               Also for existing companies that have a logo file name but no downloaded logo.
  3. summaries Azure OpenAI rewrites the company's English Wikipedia intro into one neutral sentence and picks a sector
               from the site's list. No Wikipedia intro = no summary (nothing is invented). Stops at --max-usd.
Output (review artifact, nothing is published from here): out/companies-new.json (same fields as companies-wd.json),
out/summaries.json, out/logos/<qid>.png, out/report.json. Stdlib + Pillow. Secrets are never printed.
"""
import argparse, io, json, os, re, sys, time, urllib.parse, urllib.request, urllib.error

UA = 'InvestediaCompanyBot/1.0 (https://investedia.com; data build)'
SRC = 'https://raw.githubusercontent.com/investedia/investedia-frontend/main/assets/globe/companies-wd.json'
SECTORS = ['AI & software', 'Semiconductors', 'Banking & fintech', 'Insurance', 'Telecoms', 'Airlines', 'Airports & ports', 'Hotels & tourism',
           'Real estate', 'Oil & gas', 'Renewables & utilities', 'Mining & metals', 'Agriculture & food', 'Healthcare & pharma', 'Construction & cement',
           'Transport & logistics', 'Automotive & EVs', 'Media & entertainment', 'Consumer goods & retail', 'Industrials & chemicals']
PRICES = {'gpt-4.1-mini': (0.40, 1.60), 'gpt-4.1-nano': (0.10, 0.40), 'gpt-4.1': (2.00, 8.00)}
REGION = {'Africa': 'Q15', 'Asia': 'Q48', 'Europe': 'Q46', 'North America': 'Q49', 'South America': 'Q18', 'Oceania': 'Q538'}


def http(url, data=None, headers=None, tries=4, raw=False):
    for a in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers={'User-Agent': UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=90) as r: b = r.read()
            return b if raw else json.loads(b.decode())
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return None
            time.sleep(3 * 2 ** a)
        except Exception: time.sleep(3 * 2 ** a)
    return None


def sparql(q):
    r = http('https://query.wikidata.org/sparql?' + urllib.parse.urlencode({'query': q, 'format': 'json'}), headers={'Accept': 'application/sparql-results+json'})
    return (r or {}).get('results', {}).get('bindings', [])


def countries():
    rows = sparql('SELECT ?c ?cc ?n ?cont WHERE { ?c wdt:P31 wd:Q6256; wdt:P297 ?cc; rdfs:label ?n. OPTIONAL { ?c wdt:P30 ?cont } FILTER(lang(?n)="en") }')
    inv = {v: k for k, v in REGION.items()}; out = {}
    for r in rows:
        cc = r['cc']['value'].lower(); cont = r.get('cont', {}).get('value', '').split('/')[-1]
        out.setdefault(cc, {'q': r['c']['value'].split('/')[-1], 'n': r['n']['value'], 'r': inv.get(cont, '')})
    return out


def discover(country_q, limit):
    q = f'''SELECT ?co ?coLabel ?cityLabel ?coord ?site ?logo ?indLabel ?links ?desc WHERE {{
      ?co wdt:P31/wdt:P279* wd:Q4830453; wdt:P17 wd:{country_q}; wdt:P159 ?city; wikibase:sitelinks ?links.
      ?city wdt:P625 ?coord.
      FILTER NOT EXISTS {{ ?co wdt:P576 ?dissolved }}
      OPTIONAL {{ ?co wdt:P856 ?site }} OPTIONAL {{ ?co wdt:P154 ?logo }} OPTIONAL {{ ?co wdt:P452 ?ind }}
      OPTIONAL {{ ?co schema:description ?desc FILTER(lang(?desc)="en") }}
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }} }} ORDER BY DESC(?links) LIMIT {limit * 3}'''
    seen, out = set(), []
    for r in sparql(q):
        qid = r['co']['value'].split('/')[-1]
        if qid in seen or re.fullmatch(r'Q\d+', r['coLabel']['value']): continue
        seen.add(qid); m = re.match(r'Point\(([-\d.]+) ([-\d.]+)\)', r['coord']['value'])
        if not m: continue
        out.append({'q': qid, 'n': r['coLabel']['value'], 'city': r.get('cityLabel', {}).get('value'), 'la': round(float(m[2]), 4), 'lo': round(float(m[1]), 4),
                    'w': r.get('site', {}).get('value'), 'lg': r.get('logo', {}).get('value', '').split('/')[-1] or None, 'i': r.get('indLabel', {}).get('value'),
                    'd': r.get('desc', {}).get('value'), 'links': int(r['links']['value'])})
        if len(out) >= limit: break
    return out


def logo(qid, fname, outdir):
    from PIL import Image
    b = http('https://commons.wikimedia.org/wiki/Special:FilePath/' + urllib.parse.quote(urllib.parse.unquote(fname)) + '?width=128', raw=True)
    if not b: return False
    try:
        im = Image.open(io.BytesIO(b)); im.load()
        if min(im.size) < 64 and max(im.size) < 96: return False
        im.convert('RGBA').save(os.path.join(outdir, qid + '.png')); return True
    except Exception: return False


def intros(qids):
    """English Wikipedia intro for each qid (via sitelinks), max 1,200 characters."""
    out = {}
    for i in range(0, len(qids), 40):
        r = http('https://www.wikidata.org/w/api.php?' + urllib.parse.urlencode({'action': 'wbgetentities', 'ids': '|'.join(qids[i:i + 40]), 'props': 'sitelinks', 'sitefilter': 'enwiki', 'format': 'json'})) or {}
        for q, e in (r.get('entities') or {}).items():
            t = ((e.get('sitelinks') or {}).get('enwiki') or {}).get('title')
            if not t: continue
            s = http('https://en.wikipedia.org/api/rest_v1/page/summary/' + urllib.parse.quote(t.replace(' ', '_')))
            if s and s.get('type') == 'standard' and s.get('extract'): out[q] = {'title': s['title'], 'extract': s['extract'][:1200]}
            time.sleep(.05)
    return out


class Azure:
    def __init__(s, model, max_usd):
        ep = '/'.join(os.environ['AZURE_OPENAI_ENDPOINT'].strip().split('/')[:3])
        s.url = f'{ep}/openai/deployments/{os.environ.get("AZURE_DEPLOYMENT", model)}/chat/completions?api-version=2024-10-21'
        s.key, s.model, s.max = os.environ['AZURE_OPENAI_API_KEY'], model, max_usd; s.tin = s.tout = 0

    @property
    def usd(s): pi, po = PRICES.get(s.model, PRICES['gpt-4.1-mini']); return (s.tin * pi + s.tout * po) / 1e6

    def ask(s, sysm, user):
        if s.usd > s.max - 0.05: raise RuntimeError('budget_reached')
        body = json.dumps({'messages': [{'role': 'system', 'content': sysm}, {'role': 'user', 'content': user}], 'max_tokens': 4000, 'temperature': 0.1,
                           'response_format': {'type': 'json_object'}}).encode()
        res = http(s.url, data=body, headers={'Content-Type': 'application/json', 'api-key': s.key}, tries=5)
        if not res: return {}
        u = res.get('usage') or {}; s.tin += u.get('prompt_tokens', 0); s.tout += u.get('completion_tokens', 0)
        try: return json.loads(res['choices'][0]['message']['content'])
        except Exception: return {}


SYS = ('You write neutral, factual one-sentence summaries of companies for a financial news site. Use ONLY the Wikipedia intro given. '
       'At most 22 words: what the company does and where. No opinions, rankings ("leading", "largest" unless the intro says so), prices, forecasts or advice. '
       'If the intro is not clearly about this company, use null. Also pick one sector from the list or null. '
       'Reply JSON: {"items":[{"q":"<id>","d":"<sentence or null>","s":"<sector or null>"}]}. Sectors: ' + '; '.join(SECTORS))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='out'); ap.add_argument('--per-country', type=int, default=60)
    ap.add_argument('--countries', default='', help='comma-separated ISO2 codes (default: all)')
    ap.add_argument('--stages', default='discover,logos,summaries'); ap.add_argument('--max-usd', type=float, default=5)
    ap.add_argument('--model', default='gpt-4.1-mini'); ap.add_argument('--existing-logos', type=int, default=3000)
    a = ap.parse_args(); st = set(a.stages.split(',')); os.makedirs(os.path.join(a.out, 'logos'), exist_ok=True)
    have = http(SRC) or {'companies': []}; known = {c['q'] for c in have['companies']}
    rep = {'existing': len(known), 'by_country': {}, 'new': 0, 'logos_new': 0, 'logos_existing': 0, 'summaries': 0, 'usd': 0}
    new = []
    if 'discover' in st:
        C = countries(); pick = [x.strip().lower() for x in a.countries.split(',') if x.strip()] or sorted(C)
        for cc in pick:
            if cc not in C: continue
            got = [x for x in discover(C[cc]['q'], a.per_country) if x['q'] not in known]
            for x in got: x.update({'c': C[cc]['n'], 'cc': cc, 'r': C[cc]['r'], 's': None, 'l': 1 if x['lg'] else 0, 'src': 'wikidata'})
            new += got; known |= {x['q'] for x in got}; rep['by_country'][cc] = len(got)
            print(f'{cc}: +{len(got)}', flush=True); time.sleep(1)
    rep['new'] = len(new)
    if 'logos' in st:
        ld = os.path.join(a.out, 'logos')
        for x in new:
            if x['lg'] and logo(x['q'], x['lg'], ld): rep['logos_new'] += 1
        for x in [c for c in have['companies'] if c.get('lg')][:a.existing_logos]:
            if logo(x['q'], x['lg'], ld): rep['logos_existing'] += 1
    summ = {}
    if 'summaries' in st and os.environ.get('AZURE_OPENAI_ENDPOINT'):
        az = Azure(a.model, a.max_usd)
        want = [x for x in new] + [c for c in have['companies'] if not c.get('d') or re.fullmatch(r'(\w+ )?(company|business|enterprise)', (c.get('d') or '').lower())]
        names = {x['q']: x for x in want}; ints = intros(list(names))
        batch = [q for q in names if q in ints]
        try:
            for i in range(0, len(batch), 15):
                part = batch[i:i + 15]
                user = json.dumps([{'q': q, 'name': names[q]['n'], 'country': names[q].get('c'), 'intro': ints[q]['extract']} for q in part], ensure_ascii=False)
                for it in (az.ask(SYS, user).get('items') or []):
                    if it.get('q') in names and (it.get('d') or it.get('s')):
                        summ[it['q']] = {'d': it.get('d'), 's': it.get('s') if it.get('s') in SECTORS else None, 'source': 'https://en.wikipedia.org/wiki/' + ints[it['q']]['title'].replace(' ', '_')}
                print(f'summaries {len(summ)} · ${az.usd:.2f}', flush=True)
        except RuntimeError as e: print('stopped:', e)
        rep['usd'] = round(az.usd, 3)
    for x in new:
        s = summ.get(x['q']) or {}
        if s.get('d'): x['d'] = s['d']
        x['s'] = s.get('s')
    rep['summaries'] = len(summ)
    json.dump({'companies': new}, open(os.path.join(a.out, 'companies-new.json'), 'w'), ensure_ascii=False, indent=0)
    json.dump(summ, open(os.path.join(a.out, 'summaries.json'), 'w'), ensure_ascii=False, indent=0)
    json.dump(rep, open(os.path.join(a.out, 'report.json'), 'w'), indent=1); print(json.dumps(rep)[:2000])


if __name__ == '__main__':
    main()

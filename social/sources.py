"""Turn Investedia's verified datasets into post candidates. Every number on a candidate carries the
dataset it came from; nothing is computed that the dataset does not support."""
import json, os, hashlib
from datetime import datetime, timezone, timedelta
from . import config

FRONTEND_GLOBE = os.environ.get('SOCIAL_DATA_DIR', os.path.join(os.path.dirname(config.ROOT), 'investedia-frontend', 'assets', 'globe'))


def _load(name, default=None):
    p = os.path.join(FRONTEND_GLOBE, name)
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _ts(s):
    return datetime.fromisoformat(str(s).replace('Z', '+00:00')).astimezone(timezone.utc)


def _cid(*parts):
    return 'c' + hashlib.sha1('|'.join(map(str, parts)).encode()).hexdigest()[:10]


REGION_OF = {'eu': 'eu', 'na': 'na', 'us': 'na', 'latam': 'latam', 'af': 'af', 'me': 'me', 'asia': 'asia', 'oc': 'oc', 'global': 'global'}

FORMAT_OF_EVENT = {'earnings': 'company', 'merger': 'company', 'acquisition': 'company', 'investment': 'company',
                   'ipo': 'company', 'central_bank': 'economic', 'economic_data': 'economic', 'policy': 'economic'}


def articles(now=None, hours=36):
    """Recent articles from the live news file (AI-written summaries of a linked original source)."""
    now = now or datetime.now(timezone.utc)
    d = _load('news-live.json', {}) or {}
    out = []
    for s in d.get('stories', []):
        try:
            pub = _ts(s['published_at'])
        except Exception:
            continue
        if now - pub > timedelta(hours=hours) or pub > now + timedelta(minutes=10):
            continue
        src = s.get('source') or {}
        if not src.get('url'):
            continue  # no linked original, no post
        loc = s.get('location') or {}
        region = REGION_OF.get(loc.get('region') or 'global', 'global')
        et = (s.get('event_type') or '').lower()
        fmt = FORMAT_OF_EVENT.get(et, 'company' if s.get('category') == 'companies' else 'economic' if s.get('category') == 'economy' else 'news')
        out.append({
            'id': _cid('art', s['id']), 'kind': 'article', 'format': fmt, 'category': s.get('category') or 'markets',
            'region': region, 'country': loc.get('country'), 'place': loc.get('place'),
            'lat': loc.get('lat'), 'lon': loc.get('lon'),
            'headline': s.get('headline', '').strip(), 'summary': (s.get('summary') or '').strip(),
            'why': (s.get('why') or '').strip(), 'importance': s.get('importance') or 1,
            'market_moving': bool(s.get('market_moving')), 'published_at': s['published_at'],
            'facts': [], 'ai_text': bool(s.get('ai_summary')),
            'sources': [{'name': src.get('name'), 'url': src.get('url'), 'licence': 'headline + link only'}],
            'link': f"{config.SITE}/story.html?id={s['id']}", 'ref': s['id'], 'content_hash': s.get('content_hash'),
        })
    return out


def fx_moves(now=None):
    """ECB reference rates: biggest daily moves against the euro (ECB data may be reused with the source named)."""
    d = _load('fx-ecb.json', {}) or {}
    eur = d.get('usd') or {}
    hist = d.get('usd_hist') or {}
    earlier = sorted(k for k in hist if k < str(d.get('as_of')))
    prev = hist[earlier[-1]] if earlier else {}
    prev_date = earlier[-1] if earlier else None
    out = []
    if not eur or not prev:
        return out
    moves = []
    for cur, v in eur.items():
        if cur == 'EUR':
            v, p = 1 / v, (1 / prev['EUR'] if prev.get('EUR') else None)
            cur = 'EUR (USD per EUR)'
        else:
            p = prev.get(cur)
        if p:
            moves.append((cur, v, p, (v / p - 1) * 100))
    moves.sort(key=lambda m: -abs(m[3]))
    if not moves:
        return out
    top = moves[:5]
    facts = [{'label': ('EUR/USD' if c.startswith('EUR') else f'USD/{c}'), 'value': round(v, 4), 'prev': round(p, 4),
              'change_pct': round(ch, 2), 'source': 'ECB', 'derived': d.get('method'), 'prev_date': prev_date} for c, v, p, ch in top]
    out.append({'id': _cid('fx', d.get('as_of')), 'kind': 'data', 'format': 'economic', 'category': 'economy',
                'region': 'global', 'country': None, 'headline': "Currencies against the dollar: the day's largest moves",
                'summary': f"Largest changes in ECB-derived dollar reference rates since {prev_date}.", 'why': '', 'importance': 2,
                'market_moving': False, 'published_at': d.get('as_of') + 'T16:00:00Z', 'facts': facts, 'ai_text': False,
                'sources': [{'name': 'ECB', 'url': d.get('source_url'), 'licence': d.get('terms')}],
                'link': f'{config.SITE}/markets.html', 'ref': 'fx-' + str(d.get('as_of'))})
    return out


ISO = None


def _country_name(code):
    global ISO
    if ISO is None:
        ISO = {v: k for k, v in (_load('iso.json', {}) or {}).items() if isinstance(v, str)}
        ISO.update({'US': 'United States', 'GB': 'United Kingdom', 'KR': 'South Korea', 'CD': 'DR Congo'})
    return ISO.get(code)


def economy_insights(codes=('NG', 'IN', 'BR', 'ID', 'VN', 'KE', 'EG', 'MX', 'SA', 'DE', 'JP', 'US', 'CN', 'ZA', 'PH', 'BD')):
    """World Bank series (CC BY 4.0): one 'global insight' candidate per country with a 10-year growth chart."""
    d = _load('economy.json', {}) or {}
    out = []
    for code in codes:
        c = (d.get('countries') or {}).get(code)
        if not c or not c.get('growth'):
            continue
        series = [(int(y), round(float(v), 2)) for y, v in c['growth'] if v is not None][-10:]
        if len(series) < 6:
            continue
        name = _country_name(code) or code
        avg = round(sum(v for _, v in series) / len(series), 1)
        facts = [{'label': 'GDP growth', 'series': series, 'unit': '%', 'source': 'World Bank'},
                 {'label': f'{series[0][0]}–{series[-1][0]} average', 'value': avg, 'unit': '%', 'source': 'World Bank', 'derived': 'arithmetic mean of the series shown'}]
        if c.get('infl'):
            facts.append({'label': f"Inflation {c['infl'][0]}", 'value': round(c['infl'][1], 1), 'unit': '%', 'source': 'World Bank'})
        if c.get('gdp'):
            facts.append({'label': f"GDP {c['gdp'][0]}", 'value': c['gdp'][1], 'unit': 'USD', 'source': 'World Bank'})
        out.append({'id': _cid('wb', code, series[-1][0]), 'kind': 'data', 'format': 'insight', 'category': 'economy',
                    'region': _region_of_cc(code), 'country': name, 'cc': code,
                    'headline': f'{name}: a decade of growth', 'summary': '', 'why': '', 'importance': 2,
                    'market_moving': False, 'published_at': d.get('asof', '').replace('Z', '') + ':00Z' if len(d.get('asof', '')) == 17 else d.get('asof'),
                    'facts': facts, 'ai_text': False,
                    'sources': [{'name': 'World Bank', 'url': d.get('source_url'), 'licence': d.get('license')}],
                    'link': f'{config.SITE}/globe.html', 'ref': 'wb-' + code, 'evergreen': True})
    return out


CC_REGION = {
    'af': 'NG KE EG ZA GH ET MA TZ UG CI SN DZ TN AO RW ZM ZW MZ CM BW NA MU LY SD SS ML NE BF GN BJ TG MG MW CD CG GA ER DJ SO LR SL MR',
    'latam': 'BR MX AR CL CO PE UY EC BO PY VE CR PA DO GT HN NI SV CU JM HT TT GY SR',
    'me': 'SA AE QA KW BH OM IL JO TR IR IQ SY LB YE PS',
    'asia': 'CN JP IN ID VN KR TW TH MY PH SG PK BD LK HK KZ UZ MN NP LA KH MM AF KG TJ TM BT MV BN PG',
    'oc': 'AU NZ', 'na': 'US CA',
}
_CCR = {cc: r for r, s in CC_REGION.items() for cc in s.split()}


def _region_of_cc(cc):
    if not cc:
        return 'global'
    return _CCR.get(cc.upper(), 'eu')


def energy_projects(min_mw=1000, limit=40):
    """Global Energy Monitor (CC BY 4.0): large plants under construction."""
    d = _load('projects-energy.json', {}) or {}
    rows = d.get('plants') or d.get('items') or []
    fields = d.get('fields') or []
    out = []
    for r in rows:
        p = dict(zip([f.split(' ')[0] for f in fields], r)) if isinstance(r, list) else r
        if (p.get('stage') or '').lower() not in ('under construction', 'construction'):
            continue
        if (p.get('mw') or 0) < min_mw:
            continue
        cc = p.get('cc') or ISO_REV(p.get('country')) or {'United States': 'US', 'United Kingdom': 'GB'}.get(p.get('country'), '')
        facts = [{'label': 'Capacity', 'value': p.get('mw'), 'unit': 'MW', 'source': 'Global Energy Monitor'},
                 {'label': 'Technology', 'value': p.get('kind'), 'source': 'Global Energy Monitor'},
                 {'label': 'Stage', 'value': p.get('stage'), 'source': 'Global Energy Monitor'}]
        if p.get('year'):
            facts.append({'label': 'Expected start', 'value': p.get('year'), 'source': 'Global Energy Monitor'})
        if p.get('owner'):
            facts.append({'label': 'Owner', 'value': p.get('owner'), 'source': 'Global Energy Monitor'})
        out.append({'id': _cid('gem', p.get('id')), 'kind': 'data', 'format': 'project', 'category': 'commodities',
                    'region': _region_of_cc(cc), 'country': p.get('country'), 'cc': cc, 'lat': p.get('lat'), 'lon': p.get('lon'),
                    'headline': p.get('name'), 'summary': '', 'why': '', 'importance': 2 if p.get('mw', 0) < 3000 else 3,
                    'market_moving': False, 'published_at': None, 'facts': facts, 'ai_text': False,
                    'sources': [{'name': 'Global Energy Monitor', 'url': p.get('gem_wiki') or d.get('source_url'), 'licence': d.get('licence')}],
                    'link': f'{config.SITE}/globe.html', 'ref': 'gem-' + str(p.get('id')), 'evergreen': True})
    out.sort(key=lambda c: -(c['facts'][0]['value'] or 0))
    return out[:limit]


def history_milestones(today=None):
    """Project milestones with a dated, sourced event on today's calendar date ('on this day')."""
    today = today or datetime.now(timezone.utc).date()
    d = _load('projects-featured.json', {}) or {}
    out = []
    for p in d.get('projects', []):
        for m in p.get('milestones', []):
            if m.get('precision') != 'day' or not m.get('date'):
                continue
            y, mo, da = map(int, m['date'].split('-'))
            if (mo, da) != (today.month, today.day) or y >= today.year:
                continue
            src = m.get('source') or {}
            out.append({'id': _cid('hist', p['id'], m['date']), 'kind': 'data', 'format': 'history', 'category': 'history',
                        'region': _region_of_cc(p.get('cc') or ISO_REV(p.get('country'))), 'country': p.get('country'),
                        'headline': f"{p.get('name') or p.get('location')}: {m['title']}", 'place': p.get('location'), 'lat': p.get('lat'), 'lon': p.get('lon'), 'summary': p.get('description', ''),
                        'why': '', 'importance': 2, 'market_moving': False, 'published_at': None,
                        'facts': [{'label': 'Date', 'value': m['label'], 'source': src.get('name')},
                                  {'label': 'Years ago', 'value': today.year - y, 'derived': 'from the dated milestone'}],
                        'ai_text': False, 'sources': [{'name': src.get('name'), 'url': src.get('url'), 'licence': 'facts + link'}],
                        'link': f'{config.SITE}/globe.html', 'ref': f"hist-{p['id']}-{m['date']}", 'evergreen': True})
    return out


def ISO_REV(name):
    _country_name('US')
    return {v: k for k, v in ISO.items()}.get(name, '')


def morning_brief(arts, now):
    """Three top articles of the last 12 hours from three different regions (deterministic pick)."""
    recent = [a for a in arts if now - _ts(a['published_at']) <= timedelta(hours=12) and a['importance'] >= 2]
    recent.sort(key=lambda a: (-(a['importance'] + (1 if a['market_moving'] else 0)), a['published_at']))
    pick, seen = [], set()
    for a in recent:
        if a['region'] in seen:
            continue
        pick.append(a); seen.add(a['region'])
        if len(pick) == 3:
            break
    if len(pick) < 3:
        return []
    return [{'id': _cid('brief', now.date(), *[a['ref'] for a in pick]), 'kind': 'brief', 'format': 'brief', 'category': 'markets',
             'region': 'global', 'country': None, 'headline': 'Morning Brief', 'items': pick,
             'summary': ' · '.join(a['headline'] for a in pick), 'why': '', 'importance': 3, 'market_moving': False,
             'published_at': max(a['published_at'] for a in pick), 'facts': [], 'ai_text': True,
             'sources': [s for a in pick for s in a['sources']], 'link': f'{config.SITE}/news.html', 'ref': 'brief-' + str(now.date())}]


def all_candidates(now=None):
    now = now or datetime.now(timezone.utc)
    arts = articles(now)
    return arts + fx_moves(now) + economy_insights() + energy_projects() + history_milestones(now.date())

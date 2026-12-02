"""Checks before a draft can enter the approval queue. A failed check blocks the draft; it is never fixed silently."""
import re
from . import config


def numbers_in(text):
    return set(re.findall(r'\d+(?:[.,]\d+)?', text.replace(',', '')))


def allowed_numbers(c):
    ok = set()
    def add(v):
        if isinstance(v, (int, float)):
            for fmt in ('{:g}', '{:.0f}', '{:.1f}', '{:.2f}', '{:.4f}'):
                ok.add(fmt.format(abs(v)))
            for div in (1e12, 1e9):
                if abs(v) >= div:
                    ok.add(f"{abs(v) / div:.2f}")
        elif isinstance(v, str):
            ok.update(re.findall(r'\d+(?:\.\d+)?', v.replace(',', '')))
    for x in c.get('facts', []):
        for k in ('value', 'change_pct', 'prev'):
            add(x.get(k))
        if isinstance(x.get('series'), list):
            for y, v in x['series']:
                add(y); add(v)
        add(x.get('label', '')); add(x.get('prev_date', ''))
    for field in ('headline', 'summary', 'why', 'link', 'country', 'place'):
        add(c.get(field) or '')
    return ok


def validate(c, text):
    errs = []
    if not c.get('sources') or not all(s.get('url') for s in c['sources']):
        errs.append('missing source link')
    for s in c.get('sources', []):
        if any(b.lower() in (s.get('name') or '').lower() for b in config.BLOCKED_SOURCES):
            errs.append(f"source not cleared for redistribution: {s['name']}")
    if c['kind'] == 'data':
        for s in c['sources']:
            if not any(k.lower() in (s.get('name') or '').lower() for k in config.REDISTRIBUTABLE):
                errs.append(f"data licence not on the allow-list: {s.get('name')}")
    # every number in the caption must exist in the candidate's own data (no invented figures)
    extra = numbers_in(text) - allowed_numbers(c)
    extra = {n for n in extra if not (len(n) <= 2 and n in ('1', '2'))}
    if extra:
        errs.append('numbers not in the source data: ' + ', '.join(sorted(extra)))
    for x in c.get('facts', []):
        if not x.get('source') and not x.get('derived'):
            errs.append(f"fact without source: {x.get('label')}")
    if re.search(r'\b(buy|sell|guaranteed|will (rise|fall|soar|crash))\b', text, re.I):
        errs.append('advice or prediction wording')
    if len(text) > 400:
        errs.append('caption too long')
    return errs


def check_source_page(c, text, timeout=20):
    """Optional second check for articles: every number in the caption must also appear on the original
    source page. Returns (status, missing). Pages that cannot be fetched are 'unverified' (editor decides)."""
    import urllib.request, html as _h
    url = (c.get('sources') or [{}])[0].get('url')
    if not url:
        return 'unverified', []
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; InvestediaFactCheck/1)'})
        raw = urllib.request.urlopen(req, timeout=timeout).read(2_000_000).decode('utf-8', 'replace')
    except Exception as e:
        return f'unverified ({type(e).__name__})', []
    page = _h.unescape(re.sub(r'<[^>]+>', ' ', raw)).replace(',', '')
    body = text.split('http')[0]
    missing = [n for n in numbers_in(body) if n not in page]
    return ('verified' if not missing else 'mismatch'), missing


def conflicts(c, others, overlap=0.3):
    """Flag articles about the same event that carry different figures (e.g. 30% vs 19.8%)."""
    from .dedupe import tokens, jaccard
    mine = numbers_in(c.get('headline', '') + ' ' + c.get('summary', ''))
    t = tokens(c.get('headline', ''))
    out = []
    for o in others:
        if o is c or o.get('kind') != 'article':
            continue
        if jaccard(t, tokens(o.get('headline', ''))) >= overlap:
            theirs = numbers_in(o.get('headline', '') + ' ' + o.get('summary', ''))
            pct_m = {n for n in mine if n + '%' in (c['headline'] + c['summary']).replace(' %', '%')}
            pct_t = {n for n in theirs if n + '%' in (o['headline'] + o['summary']).replace(' %', '%')}
            if pct_m and pct_t and not (pct_m & pct_t):
                out.append(f"{o['sources'][0]['name']} reports {', '.join(sorted(pct_t))}% for what looks like the same event")
    return out

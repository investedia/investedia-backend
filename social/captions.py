"""Deterministic caption templates. No AI: wording comes from the dataset fields and fixed phrases.
Optional AI polish can be added per format later; it must not add facts (validator checks numbers)."""
from . import config

FLAG_TAG = {'na': '', 'eu': '', 'asia': '', 'oc': '', 'af': '', 'latam': '', 'me': '', 'global': ''}


def _pct(v):
    return f"{v:+.2f}%".replace('-', '−')


def _num(v, unit=''):
    if unit == 'USD' and isinstance(v, (int, float)):
        for div, s in ((1e12, ' trillion'), (1e9, ' billion')):
            if v >= div:
                return f"${v / div:.2f}{s}"
        return f"${v:,.0f}"
    if isinstance(v, float):
        return f"{v:,.1f}{unit}"
    if isinstance(v, int):
        return f"{v:,}{' ' + unit if unit and unit != '%' else unit}"
    return str(v)


def _fit(text, link, limit=280, url_len=23):
    room = limit - url_len - 2
    if len(text) > room:
        text = text[:room - 1].rsplit(' ', 1)[0].rstrip(',;:.') + '…'
    return f"{text}\n\n{link}"


def caption(c, network='twitter'):
    n = config.NETWORKS[network]
    f = c['format']
    src = ', '.join(s['name'] for s in c['sources'] if s.get('name'))
    if c['kind'] == 'article':
        lead = {'breaking': 'Breaking: ', 'company': '', 'economic': ''}.get(f, '')
        place = f"{c['country']}" if c.get('country') else ''
        head = f"{lead}{c['headline']}"
        tail = f"\n\nSource: {src}"
        room = n['text_limit'] - (n['url_len'] or 0) - 2 - len(head) - len(tail) - 2
        summ = c.get('summary') or ''
        if summ and summ.lower() != c['headline'].lower() and room > 60:
            if len(summ) > room:
                summ = summ[:room - 1].rsplit(' ', 1)[0].rstrip(',;:.') + '…'
            body = f"{head}\n\n{summ}{tail}"
        else:
            body = head + tail
    elif f == 'brief':
        body = 'Morning Brief\n\n' + '\n'.join(f"• {a['country'] or config.REGIONS[a['region']]}: {a['headline']}" for a in c['items'])
        return _fit(body, c['link'], n['text_limit'], n['url_len'] or 0)
    elif f == 'economic' and c['kind'] == 'data':
        lines = [f"{x['label']} {x['value']:g} ({_pct(x['change_pct'])})" for x in c['facts'][:4]]
        body = f"{c['headline']}\n\n" + '\n'.join(lines) + f"\n\nSource: {src} reference rates, change vs {c['facts'][0]['prev_date']}."
    elif f == 'insight':
        s = c['facts'][0]['series']
        avg = c['facts'][1]['value']
        body = (f"{c['country']}: real GDP growth averaged {avg:.1f}% a year over {s[0][0]}–{s[-1][0]}, "
                f"ranging from {min(v for _, v in s):.1f}%".replace('-', '−') + f" to {max(v for _, v in s):.1f}%. Latest: {s[-1][1]:.1f}% in {s[-1][0]}.\n\nSource: {src}")
    elif f == 'project':
        fx = {x['label']: x for x in c['facts']}
        body = (f"{c['headline']}, {c['country']}: {'an' if str(fx['Capacity']['value'])[:1] in '8' or str(fx['Capacity']['value'])[:2] in ('11', '18') else 'a'} {_num(fx['Capacity']['value'], 'MW')} {str(fx['Technology']['value']).lower()} project, "
                f"{str(fx['Stage']['value']).lower()}" + (f", expected around {fx['Expected start']['value']}" if 'Expected start' in fx else '') +
                f".\n\nSource: {src}")
    elif f == 'history':
        body = f"On this day, {c['facts'][1]['value']} years ago — {c['headline']}.\n\nSource: {src}"
    else:
        body = c['headline']
    return _fit(body, c['link'], n['text_limit'], n['url_len'] or 0)


def alt_text(c):
    if c['format'] == 'insight':
        s = c['facts'][0]['series']
        return f"Bar chart of {c['country']} annual GDP growth {s[0][0]}–{s[-1][0]} from the World Bank. " + ', '.join(f"{y}: {v}%" for y, v in s)
    if c['format'] == 'economic':
        return 'Table of currency reference rates from the ECB: ' + '; '.join(f"{x['label']} {x['value']} ({x['change_pct']:+.2f}%)" for x in c['facts'])
    loc = f" Globe view centred on {c.get('place') or c.get('country')}." if c.get('lat') is not None else ''
    return f"Investedia card: {c['headline']}.{loc}"

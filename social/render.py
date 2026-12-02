"""Static graphics: HTML template -> PNG through Playwright (no video engine, no AI image generation).
Uses the website's own Inter font and Globe earth texture."""
import json, os, subprocess, tempfile
from datetime import datetime
from . import config

FRONT = os.path.join(os.path.dirname(config.ROOT), 'investedia-frontend', 'assets')
FONT = os.environ.get('SOCIAL_FONT', os.path.join(FRONT, 'fonts', 'inter-var.woff2'))
TEXTURE = os.environ.get('SOCIAL_TEXTURE', os.path.join(FRONT, 'globe', 'earth', 'earth-night-4k.jpg'))
REGION_LON = {'na': -95, 'latam': -60, 'eu': 12, 'me': 45, 'af': 20, 'asia': 105, 'oc': 140, 'global': 15}


def card_data(c, direction='A', fmt='landscape'):
    dt = c.get('published_at') or c.get('asof')
    try:
        date_label = datetime.fromisoformat(str(dt).replace('Z', '+00:00')).strftime('%-d %b %Y')
    except Exception:
        date_label = ''
    return {'dir': direction, 'size': list(config.FORMATS[fmt]), 'format': c['format'], 'kind': c['kind'],
            'headline': c['headline'], 'category': c.get('category'), 'summary': c.get('summary') if c['kind'] == 'article' else '', 'subtitle': c.get('subtitle', ''),
            'facts': c.get('facts', []), 'items': [{'h': a['headline'], 'where': a.get('country') or config.REGIONS.get(a['region']), 'lat': a.get('lat'), 'lon': a.get('lon'), 'src': a['sources'][0]['name']} for a in c.get('items', [])], 'sources': list(dict.fromkeys(s['name'] for s in c['sources'] if s.get('name'))),
            'region_label': config.REGIONS.get(c.get('region'), ''), 'region_lon': REGION_LON.get(c.get('region'), 15),
            'country': c.get('country'), 'place': c.get('place'), 'lat': c.get('lat'), 'lon': c.get('lon'),
            'date_label': date_label, 'texture': 'file://' + TEXTURE}


def render(jobs):
    """jobs: list of (candidate, direction, fmt, out_path)."""
    payload = [{'card': card_data(c, d, f), 'out': os.path.abspath(o), 'font': 'file://' + FONT} for c, d, f, o in jobs]
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as t:
        json.dump(payload, t)
    try:
        subprocess.run(['node', os.path.join(os.path.dirname(__file__), 'render.js'), t.name], check=True)
    finally:
        os.unlink(t.name)
    return [p['out'] for p in payload]

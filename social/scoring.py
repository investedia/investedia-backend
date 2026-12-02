"""Score candidates: significance, freshness, geographical diversity, visual potential."""
import math
from datetime import datetime, timezone
from . import config

VISUAL = {'economic': 1.0, 'insight': 1.0, 'project': 0.95, 'history': 0.8, 'company': 0.7, 'breaking': 0.6, 'news': 0.55}


def _age_h(c, now):
    if not c.get('published_at'):
        return None
    try:
        t = datetime.fromisoformat(str(c['published_at']).replace('Z', '+00:00'))
    except Exception:
        return None
    return max(0.0, (now - t).total_seconds() / 3600)


def score(c, now=None, region_counts=None):
    now = now or datetime.now(timezone.utc)
    sig = min(1.0, (c.get('importance') or 1) / 3) * (1.25 if c.get('market_moving') else 1.0)
    age = _age_h(c, now)
    fresh = 0.6 if c.get('evergreen') else (math.exp(-age / 10) if age is not None else 0.3)
    region = c.get('region') or 'global'
    div = config.REGION_WEIGHT.get(region, 1.0)
    if region_counts:
        div /= (1 + 0.6 * region_counts.get(region, 0))  # repeat regions lose weight
    vis = VISUAL.get(c.get('format'), 0.5) + (0.1 if c.get('lat') is not None else 0)
    parts = {'significance': round(sig, 3), 'freshness': round(fresh, 3), 'diversity': round(div, 3), 'visual': round(vis, 3)}
    total = 100 * (0.40 * sig + 0.25 * fresh + 0.20 * min(div, 1.3) / 1.3 + 0.15 * min(vis, 1.1) / 1.1)
    return round(total, 1), parts

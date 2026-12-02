"""Build a Studio data snapshot + media folder: python -m social.studio_build OUTDIR [YYYY-MM-DD]"""
import json, os, shutil, sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from . import pipeline, render, config


def build(outdir, day, now, buffer_status='not checked from this machine'):
    os.makedirs(os.path.join(outdir, 'media'), exist_ok=True)
    os.environ.setdefault('SOCIAL_STATE_DIR', os.path.join(outdir, 'state'))
    q = pipeline.plan_day(day, now=now, history=[], media_dir=os.path.join(outdir, 'media'))
    for d in q:
        d['media'] = {k: 'media/' + os.path.basename(v) for k, v in d['media'].items()}
        d.pop('candidate', None)
    week = pipeline.week_calendar(day + timedelta(days=1))
    cov_r = Counter(config.REGIONS[d['region']] for d in q)
    cov_c = Counter(d['category'].capitalize() for d in q)
    for r in week:
        if r.get('item'):
            cov_r[r['item'].split(' · ')[-1]] += 1
    hist = [{'at': d['created_at'], 'event': 'queued', 'detail': f"{d['id']} · {d['text'].splitlines()[0][:70]}"} for d in q]
    data = {'today_label': day.strftime('%A %-d %B %Y'), 'queue': q, 'week': week, 'empty_slots': 8 - len(q),
            'coverage': {'region': dict(cov_r), 'category': dict(cov_c)}, 'history': hist,
            'control': {'paused': False, 'stopped': False, 'live': config.LIVE},
            'buffer': {'status': buffer_status, 'posts_30d': 0, 'cap_30d': config.LIMITS['posts_per_30_days'], 'rate': None}}
    json.dump(data, open(os.path.join(outdir, 'studio-data.json'), 'w'), indent=1, ensure_ascii=False, default=str)
    here = os.path.dirname(__file__)
    shutil.copy(os.path.join(here, 'studio', 'index.html'), outdir)
    shutil.copy(render.FONT, os.path.join(outdir, 'inter-var.woff2'))
    return data


if __name__ == '__main__':
    out = sys.argv[1]
    day = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else datetime.now(timezone.utc).date()
    now = datetime.combine(day, datetime.max.time(), timezone.utc) - timedelta(hours=2)
    d = build(out, day, now)
    print(len(d['queue']), 'drafts')

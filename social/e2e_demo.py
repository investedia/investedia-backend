"""End-to-end demonstration against the real Buffer account, safe by construction:
plan from live data -> checks -> one draft marked approved for the test -> sent to Buffer with saveToDraft=true
(a Buffer *draft*: not scheduled, not published) -> result recorded. Text only: image hosting is not set up yet.
Prints no ids, key or email."""
import json, os
from datetime import datetime, timedelta, timezone
from . import pipeline
from .buffer_client import Buffer, BufferError

if __name__ == '__main__':
    now = datetime.now(timezone.utc)
    day = (now + timedelta(days=1)).date()
    drafts = pipeline.plan_day(day, now=now, history=[], render_media=False)
    # the live feed has no articles for tomorrow yet, so fall back to today's remaining slots
    if not drafts:
        drafts = [d for d in pipeline.plan_day(now.date(), now=now, history=[], render_media=False)]
    ready = [d for d in drafts if d['status'] == 'suggested']
    print(json.dumps({'planned': len(drafts), 'ready': len(ready), 'blocked': len(drafts) - len(ready),
                      'slots': [(d['slot'], d['region'], d['format'], d['source_check']) for d in drafts]}, indent=1))
    if not ready:
        raise SystemExit('nothing ready to send')
    d = dict(ready[0], status='approved', approved_by='test-run (Buffer draft only)')
    d['text'] = '[Test draft, do not publish] ' + d['text']
    d['due_at'] = (now + timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
    b = Buffer(max_calls=5)
    org = b.organizations()[0]['id']
    ch = next(c for c in b.channels(org) if c['service'] == 'twitter')
    try:
        p = b.create_post(d, ch['id'], None, as_draft=True)
        print(json.dumps({'sent_as_buffer_draft': True, 'buffer_status': p.get('status'), 'chars': len(d['text']), 'slot': d['slot'], 'region': d['region']}))
    except BufferError as e:
        print('Buffer refused:', e)
        raise SystemExit(1)

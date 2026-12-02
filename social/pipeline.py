"""Plan a day: slots -> best candidate per slot -> caption -> validate -> dedupe -> graphic -> approval queue."""
import json, os
from datetime import datetime, timedelta, timezone
from . import config, sources, schedule, scoring, captions, validate, dedupe

MIN_SCORE = 45  # below this a slot stays empty: no filler posts


def _path(name):
    os.makedirs(config.STATE_DIR, exist_ok=True)
    return os.path.join(config.STATE_DIR, name)


def load(name, default):
    try:
        with open(_path(name), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def save(name, data):
    tmp = _path(name) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, _path(name))


def log(event, **kw):
    with open(_path('history.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'event': event, **kw}, default=str) + '\n')


def eligible(c, slot):
    if c['format'] not in slot['formats'] and not (c['format'] in ('news', 'company', 'breaking', 'economic') and 'news' in slot['formats']):
        return False
    if c['kind'] in ('article', 'brief'):
        pub = datetime.fromisoformat(c['published_at'].replace('Z', '+00:00'))
        if pub > slot['at'] or slot['at'] - pub > timedelta(hours=14):
            return False
    return True


def plan_day(day, now=None, candidates=None, history=None, render_media=True, media_dir=None, direction='auto'):
    now = now or datetime.now(timezone.utc)
    cands = candidates if candidates is not None else sources.all_candidates(now if now.date() == day else datetime.combine(day, datetime.max.time(), timezone.utc))
    history = list(history if history is not None else load('posts.json', []))
    picked, region_counts, cat_counts = [], {}, {}
    for slot in schedule.slots_for(day):
        if len(picked) >= config.LIMITS['posts_per_day']:
            break
        best = None
        pool = cands + (sources.morning_brief([c for c in cands if c['kind'] == 'article'], slot['at']) if 'brief' in slot['formats'] else [])
        for c in pool:
            if not eligible(c, slot) or any(p['candidate']['id'] == c['id'] for p in picked):
                continue
            if dedupe.is_duplicate(c, history + [p['candidate'] for p in picked]):
                continue
            s, parts = scoring.score(c, slot['at'], region_counts)
            s -= 6 * cat_counts.get(c['category'], 0)  # category variety
            if c['format'] == slot['formats'][0]:
                s += 8  # the slot's own format first (brief in the brief slot, data in the data slot)
            if best is None or s > best[0]:
                best = (s, parts, c)
        if not best or best[0] < MIN_SCORE:
            log('slot_empty', day=str(day), slot=slot['slot'], best=best[0] if best else None)
            continue
        s, parts, c = best
        if c['kind'] == 'article' and c['importance'] >= 3 and c['market_moving'] and \
                slot['at'] - datetime.fromisoformat(c['published_at'].replace('Z', '+00:00')) <= timedelta(hours=2):
            c = dict(c, format='breaking')
        text = captions.caption(c)
        errs = validate.validate(c, text)
        check, warnings = None, []
        if c['kind'] == 'article' and os.environ.get('SOCIAL_SOURCE_CHECK', '1') == '1':
            check, missing = validate.check_source_page(c, text)
            warnings = ['check figures: ' + x for x in validate.conflicts(c, cands)]
            if check == 'mismatch':
                errs.append('numbers not found on the source page: ' + ', '.join(missing))
        d = {'source_check': check, 'warnings': warnings,'id': f"{day:%Y%m%d}-{slot['slot']}", 'day': str(day), 'slot': slot['slot'], 'purpose': slot['purpose'],
             'due_at': slot['at'].strftime('%Y-%m-%dT%H:%M:%SZ'), 'network': 'twitter', 'text': text, 'alt': captions.alt_text(c),
             'score': round(s, 1), 'score_parts': parts, 'region': c['region'], 'category': c['category'], 'format': c['format'],
             'status': 'blocked' if errs else 'suggested', 'errors': errs, 'direction': direction if direction != 'auto' else ('B' if c['kind'] == 'article' else 'A'), 'media': {}, 'candidate': c,
             'created_at': now.isoformat(timespec='seconds')}
        picked.append(d)
        region_counts[c['region']] = region_counts.get(c['region'], 0) + 1
        cat_counts[c['category']] = cat_counts.get(c['category'], 0) + 1
    if render_media and picked:
        from . import render
        media_dir = media_dir or _path('media')
        os.makedirs(media_dir, exist_ok=True)
        jobs = []
        for d in picked:
            for fmt in ('landscape', 'square'):
                out = os.path.join(media_dir, f"{d['id']}-{fmt}.png")
                d['media'][fmt] = out
                jobs.append((d['candidate'], d['direction'], fmt, out))
        render.render(jobs)
    return picked


def queue_day(day, **kw):
    q = load('queue.json', [])
    keep = [d for d in q if d['day'] != str(day) or d['status'] not in ('suggested', 'blocked')]
    new = [d for d in plan_day(day, **kw) if not any(k['id'] == d['id'] for k in keep)]
    save('queue.json', keep + new)
    log('queued', day=str(day), drafts=len(new))
    return new


def set_status(draft_id, status, by='owner', **extra):
    assert status in ('approved', 'rejected', 'suggested')
    q = load('queue.json', [])
    for d in q:
        if d['id'] == draft_id:
            if d['status'] == 'blocked' and status == 'approved':
                raise ValueError('blocked drafts cannot be approved until their errors are fixed')
            d['status'] = status
            d.update(extra)
            d[status + '_by'] = by
            save('queue.json', q)
            log(status, id=draft_id, by=by)
            return d
    raise KeyError(draft_id)


def publish_approved(channel_id, image_base_url, as_draft=True, client=None):
    """Send approved drafts to Buffer. Default sends them as Buffer *drafts* (nothing goes live).
    Live scheduling additionally needs SOCIAL_LIVE=1."""
    from .buffer_client import Buffer, BufferError
    if load('control.json', {}).get('paused'):
        return {'skipped': 'paused'}
    b = client or Buffer()
    q = load('queue.json', [])
    posts = load('posts.json', [])
    res = []
    for d in q:
        if d['status'] != 'approved':
            continue
        if datetime.fromisoformat(d['due_at'].replace('Z', '+00:00')) < datetime.now(timezone.utc) + timedelta(minutes=5):
            d['status'] = 'failed'; d['errors'] = ['slot time already passed']
            continue
        url = f"{image_base_url.rstrip('/')}/{os.path.basename(d['media'].get('landscape', ''))}" if d['media'] else None
        try:
            p = b.create_post(d, channel_id, url, as_draft=as_draft)
            d['status'] = 'scheduled' if not as_draft else 'sent_as_buffer_draft'
            d['buffer_post_id'] = p['id']
            posts.append({k: d['candidate'].get(k) for k in ('id', 'ref', 'headline', 'summary', 'content_hash')} | {'draft': d['id'], 'due_at': d['due_at']})
            log('sent', id=d['id'], live=not as_draft)
        except BufferError as e:
            d['status'] = 'failed'; d['errors'] = [str(e)]
            log('error', id=d['id'], error=str(e))
        res.append((d['id'], d['status']))
    save('queue.json', q); save('posts.json', posts)
    return res


def week_calendar(start, days=7, now=None):
    """Proposed calendar: real slot times (holidays/DST applied). News slots are filled from the live
    feed about an hour before; evergreen slots get a pre-selected, region-rotated item now."""
    from . import sources as S
    ever = S.economy_insights() + S.energy_projects(min_mw=500, limit=400)
    used, out = set(), []
    rot = ['af', 'latam', 'asia', 'me', 'eu', 'na', 'oc']
    for i in range(days):
        day = start + timedelta(days=i)
        hist = S.history_milestones(day)
        for k, slot in enumerate(schedule.slots_for(day)):
            row = {'day': str(day), 'weekday': day.strftime('%a'), 'slot': slot['slot'], 'utc': slot['at'].strftime('%H:%M'),
                   'purpose': slot['purpose'], 'exchange': slot['exchange'], 'plan': 'live pick from verified news (T−60 min)', 'item': None}
            if slot['slot'] in ('insight', 'weekend_insight', 'weekend_review'):
                pool = hist + [c for c in ever if c['id'] not in used]
                want = rot[(i * 2 + k) % len(rot)]
                pick = (hist[0] if hist and hist[0]['id'] not in used else None) or next((c for c in pool if c['region'] == want and c['id'] not in used), None) or next((c for c in pool if c['id'] not in used), None)
                if pick:
                    used.add(pick['id'])
                    row['plan'] = {'history': 'On this day', 'insight': 'Global insight (World Bank)', 'project': 'Infrastructure & energy (GEM)'}[pick['format']]
                    row['item'] = f"{pick['headline']} · {config.REGIONS.get(pick['region'])}"
            elif slot['slot'] == 'morning_brief':
                row['plan'] = 'Morning Brief: top 3 articles, 3 regions'
            elif slot['slot'] == 'data_release':
                row['plan'] = 'Economic release of the day, else ECB FX moves'
            out.append(row)
        closed = schedule.closed_markets(day)
        if closed:
            out.append({'day': str(day), 'weekday': day.strftime('%a'), 'slot': 'note', 'utc': '', 'purpose': 'Closed: ' + ', '.join(closed), 'plan': '', 'item': None})
    return out

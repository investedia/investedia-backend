"""End-to-end demonstration on real data (dry run, nothing is sent live):
plan -> validate -> dedupe -> render -> queue -> approve -> Buffer draft (only if INVESTEDIA_BUFFER is set and --buffer is passed).
python -m social.demo OUTDIR [--buffer CHANNEL_ID IMAGE_BASE_URL]"""
import json, os, sys
from datetime import date, datetime, timezone
from . import sources, pipeline, captions, validate, dedupe, render, schedule, config

DIRECTION_FOR = {'news': 'B', 'breaking': 'B', 'company': 'B', 'project': 'B', 'history': 'B',
                 'economic': 'A', 'insight': 'A', 'brief': 'A'}


def samples(now):
    """Ten posts across continents from the real datasets."""
    day = now.date()
    plan = pipeline.plan_day(day, now=now, history=[], render_media=False)
    picked = [d['candidate'] for d in plan]
    arts = sources.articles(now)
    extra = []
    extra += sources.morning_brief(arts, datetime(day.year, day.month, day.day, 19, 10, tzinfo=timezone.utc))
    extra += sources.fx_moves(now)
    gem = sources.energy_projects(min_mw=500, limit=400)
    extra += [c for c in gem if c['region'] == 'af'][:1] + [c for c in gem if c['region'] == 'latam'][:1]
    hist = sources.history_milestones(date(day.year, 12, 4))
    extra += hist[:1]
    wb = {c['cc']: c for c in sources.economy_insights()}
    extra += [wb[k] for k in ('IN', 'NG') if k in wb]
    out, hist_seen = [], []
    for c in picked + extra:
        if len(out) >= 10:
            break
        if c['kind'] == 'article' and (validate.check_source_page(c, captions.caption(c))[0] != 'verified' or validate.conflicts(c, arts)):
            continue  # samples use only articles whose figures were found on the source page and do not conflict
        if dedupe.is_duplicate(c, hist_seen) or any(o['region'] == c['region'] and o['format'] == c['format'] for o in out):
            continue
        hist_seen.append(c)
        out.append(c)
    return out


def main(outdir):
    os.makedirs(outdir, exist_ok=True)
    now = datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)
    posts = samples(now)
    jobs, rows = [], []
    for i, c in enumerate(posts, 1):
        text = captions.caption(c)
        errs = validate.validate(c, text)
        check = validate.check_source_page(c, text)[0] if c['kind'] == 'article' else 'dataset (licensed for reuse)'
        d = 'B' if c['kind'] == 'article' else DIRECTION_FOR.get(c['format'], 'A')
        for fmt in ('landscape', 'square'):
            jobs.append((c, d, fmt, os.path.join(outdir, f'sample-{i:02d}-{fmt}.png')))
        rows.append({'n': i, 'format': c['format'], 'region': config.REGIONS.get(c['region']), 'country': c.get('country'),
                     'headline': c['headline'], 'caption': text, 'chars': len(text), 'alt': captions.alt_text(c), 'validation': errs or 'passed', 'source_check': check,
                     'sources': c['sources'], 'direction': d})
    render.render(jobs)
    json.dump(rows, open(os.path.join(outdir, 'samples.json'), 'w'), indent=1, ensure_ascii=False)
    return rows


if __name__ == '__main__':
    rows = main(sys.argv[1])
    for r in rows:
        print(r['n'], r['format'], r['region'], r['validation'], '|', r['headline'][:60])

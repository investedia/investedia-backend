"""Daily posting slots that follow the global trading day. Times come from exchange calendars
(exchange_calendars, Apache-2.0: holidays, early closes and DST), so a closed exchange skips its slot."""
from datetime import datetime, date, time, timedelta, timezone
from zoneinfo import ZoneInfo

try:
    import exchange_calendars as xcals
except Exception:  # library missing: fall back to weekday-only rules
    xcals = None

_CAL = {}


def _cal(code):
    if xcals is None:
        return None
    if code not in _CAL:
        _CAL[code] = xcals.get_calendar(code, start=str(date.today().year - 1) + '-01-01')
    return _CAL[code]


def session(code, day):
    """(open_utc, close_utc) for exchange `code` on local trading date `day`, or None if closed."""
    c = _cal(code)
    if c is None:
        return None if day.weekday() >= 5 else ('fallback', 'fallback')
    ds = day.isoformat()
    if not c.is_session(ds):
        return None
    return c.session_open(ds).to_pydatetime(), c.session_close(ds).to_pydatetime()


# slot -> (anchor exchange, 'open'|'close'|local time, offset minutes, purpose, allowed formats)
SLOTS = [
    ('asia_open',   'XTKS', 'open',  20, 'Asia-Pacific open: Tokyo, Sydney, Seoul',       ['market_open', 'news', 'company', 'breaking']),
    ('morning_brief','XLON', 'open', -50, 'Morning Brief before London',                  ['brief']),
    ('europe_open', 'XLON', 'open',  25, 'European open',                                 ['market_open', 'news', 'company', 'economic']),
    ('data_release','XNYS', '08:40', 0,  'International economic releases',               ['economic', 'news']),
    ('us_open',     'XNYS', 'open',  15, 'Wall Street open',                              ['market_open', 'company', 'news']),
    ('europe_close','XLON', 'close', 15, 'European and Asian closes',                     ['market_close', 'economic', 'news', 'company']),
    ('us_close',    'XNYS', 'close', 20, 'Wall Street close',                             ['market_close', 'company', 'news']),
    ('insight',     None,   '19:30', 0,  'Historical intelligence and global insights',   ['insight', 'history', 'project', 'education']),
]
WEEKEND_SLOTS = [('weekend_insight', None, '10:00', 0, 'Weekend insight', ['insight', 'project', 'history', 'education']),
                 ('weekend_review', None, '16:00', 0, 'Week in review / education', ['insight', 'project', 'education', 'news'])]


def slots_for(day, tz_default='Europe/London'):
    """Slots (UTC datetimes) for calendar date `day`. A slot anchored to a closed exchange is dropped."""
    out = []
    weekend = day.weekday() >= 5
    for name, ex, when, off, purpose, fmts in (WEEKEND_SLOTS if weekend else SLOTS):
        if ex is None:
            t = datetime.combine(day, time.fromisoformat(when), ZoneInfo(tz_default))
            out.append({'slot': name, 'at': t.astimezone(timezone.utc), 'purpose': purpose, 'formats': fmts, 'exchange': None})
            continue
        s = session(ex, day)
        if s is None:
            continue  # holiday or weekend for that market: no slot
        if when in ('open', 'close'):
            if s[0] == 'fallback':
                continue
            base = s[0] if when == 'open' else s[1]
            t = base + timedelta(minutes=off)
        else:
            tz = {'XNYS': 'America/New_York', 'XLON': 'Europe/London', 'XTKS': 'Asia/Tokyo'}[ex]
            t = datetime.combine(day, time.fromisoformat(when), ZoneInfo(tz))
        out.append({'slot': name, 'at': t.astimezone(timezone.utc), 'purpose': purpose, 'formats': fmts, 'exchange': ex})
    out.sort(key=lambda x: x['at'])
    return out


def closed_markets(day, codes=('XNYS', 'XLON', 'XTKS', 'XHKG', 'XSHG', 'XBOM', 'XASX', 'XETR', 'XJSE', 'BVMF', 'XSAU', 'XKRX')):
    return [c for c in codes if session(c, day) is None]

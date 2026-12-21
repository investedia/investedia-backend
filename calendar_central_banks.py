"""Official central-bank meeting schedules for the economic calendar (non-US).

Every source is a separate parser in REGISTRY. A source runs only when `enabled` is True; disabled entries are inert
(no network call, never run) and document the official page to use once its host is reachable from the robot.
Rules: official central-bank pages only, never aggregators (ForexFactory, Investing.com, ...); no invented dates;
rows carry dates and times only (no forecasts or actuals). Each enabled source is fetched separately and one failing
never blocks the others. Used by calendar_official.all_official()."""
import html, re, urllib.request
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = {'User-Agent': 'Investedia calendar updater (info@investedia.com)', 'Accept-Language': 'en-GB,en;q=0.9'}

# src: label stored in each row ('src') and shown on the site; tz: the bank's local time zone (used for times and for the
# weekend guard in calendar_official.implausible); host: the only host the parser may contact.
Source = namedtuple('Source', 'key src name currency country tz host url enabled parser notes')


def _get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40).read().decode('utf-8', 'replace')


def _text(fragment):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


def _row(title, local_dt, src, imp=3, ff=''):
    # ff: words that identify the same event in the optional ForexFactory feed (update_calendar.py keeps the feed row then).
    return {'ff': ff, 't': title, 'c': src.currency, 'at': local_dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'imp': imp,
            'type': 'economic', 'country': src.country, 'actual': '', 'fc': '', 'prev': '', 'src': src.src, 'url': src.url}


# ---------------------------------------------------------------- ECB ----------------------------------------------------------------
ECB_MEETINGS = 'https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html'
ECB_WEEKLY = 'https://www.ecb.europa.eu/press/calendars/weekly/html/index.en.html'
# The ECB publishes its monetary policy decisions at 14:15 and holds the press conference at 14:45, Frankfurt time
# (ECB press-conference page; the weekly schedule repeats the times for the coming meeting, which take precedence).
ECB_DECISION, ECB_PRESS = (14, 15), (14, 45)
ECB_TITLES = (('ECB Monetary Policy Decision', 'Main Refinancing Rate'), ('ECB Press Conference', 'ECB Press Conference'))
_DT_DD = re.compile(r'<dt>\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*</dt>\s*<dd>(.*?)</dd>', re.S | re.I)


def ecb_decision_days(page):
    """Dates of monetary policy meetings that end with a decision and press conference, from the ECB's Governing Council
    meeting calendar ("Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 2), followed by press
    conference"). Day-1 rows, non-monetary policy meetings and General Council meetings are not decision days."""
    days = set()
    rows = _DT_DD.findall(page)
    if not rows: raise ValueError('ECB meeting calendar: no dated rows found (page layout changed?)')
    for d, m, y, desc in rows:
        text = _text(desc).lower()
        if 'non-monetary' in text or 'monetary policy meeting' not in text or 'press conference' not in text: continue
        days.add(date(int(y), int(m), int(d)))
    if not days: raise ValueError('ECB meeting calendar: no monetary policy meeting with press conference found')
    per_year = {}
    for d in days: per_year[d.year] = per_year.get(d.year, 0) + 1
    if max(per_year.values()) > 12: raise ValueError(f'ECB meeting calendar: implausible number of decision days {per_year}')
    return sorted(days)


def ecb_weekly_times(page):
    """{date: {'decision': (h, m), 'press': (h, m)}} from the ECB weekly schedule, which states the exact times for the
    coming meeting ("Publication of monetary policy decisions ... Time: 14:15 CET")."""
    out = {}
    for block in re.findall(r'<dt>(.*?)</dt>\s*<dd>(.*?)</dd>', page, re.S | re.I):
        day = re.search(r'(\d{1,2}) (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})', _text(block[0]))
        body = _text(block[1])
        clock = re.search(r'Time:\s*(\d{1,2}):(\d{2})', body)
        if not day or not clock or not 8 <= int(clock.group(1)) <= 20: continue
        kind = 'decision' if 'publication of monetary policy decisions' in body.lower() else \
               'press' if body.lower().startswith('event: press conference following the governing council') else ''
        if not kind: continue
        d = datetime.strptime(' '.join(day.groups()), '%d %B %Y').date()
        out.setdefault(d, {})[kind] = (int(clock.group(1)), int(clock.group(2)))
    return out


def ecb(now, src, fetch=None):
    fetch, tz = fetch or _get, ZoneInfo(src.tz)
    days = ecb_decision_days(fetch(ECB_MEETINGS))
    try: times = ecb_weekly_times(fetch(ECB_WEEKLY))
    except Exception: times = {}  # optional: the standard times apply without it
    out = []
    for d in days:
        if d.year not in (now.year, now.year + 1): continue
        t = times.get(d, {})
        for (title, ff), (h, m) in zip(ECB_TITLES, (t.get('decision', ECB_DECISION), t.get('press', ECB_PRESS))):
            local = datetime(d.year, d.month, d.day, h, m, tzinfo=tz)
            if local >= now - timedelta(days=30): out.append(_row(title, local, src, ff=ff))
    return out


# --------------------------------------------------------------- Registry ---------------------------------------------------------------
# Disabled entries: inert until their official host is reachable from the robot (proxy allowlist / runner network) and a parser
# with tests and a saved fixture exists. TODO per entry: fetch the URL, save a fixture, write the parser, add tests (timezone with
# DST, weekend guard), then set enabled=True. Times are the bank's own published announcement times; verify on the page first.
REGISTRY = [
    Source('ecb', 'ECB', 'European Central Bank', 'EUR', 'EU', 'Europe/Berlin', 'www.ecb.europa.eu', ECB_MEETINGS, True, ecb,
           'Governing Council meeting calendar; decision 14:15, press conference 14:45 Frankfurt time.'),
    Source('boe', 'Bank of England', 'Bank of England', 'GBP', 'GB', 'Europe/London', 'www.bankofengland.co.uk',
           'https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates', False, None,
           'TODO: MPC announcement dates; Bank Rate decision 12:00 UK time.'),
    Source('boj', 'Bank of Japan', 'Bank of Japan', 'JPY', 'JP', 'Asia/Tokyo', 'www.boj.or.jp',
           'https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm', False, None,
           'TODO: Monetary Policy Meeting schedule; the statement has no fixed time (published when the meeting ends): date-only rows.'),
    Source('boc', 'Bank of Canada', 'Bank of Canada', 'CAD', 'CA', 'America/Toronto', 'www.bankofcanada.ca',
           'https://www.bankofcanada.ca/press/upcoming-events/', False, None,
           'TODO: key policy rate announcement schedule (verify the yearly schedule page); announcements 09:45 Eastern.'),
    Source('rba', 'Reserve Bank of Australia', 'Reserve Bank of Australia', 'AUD', 'AU', 'Australia/Sydney', 'www.rba.gov.au',
           'https://www.rba.gov.au/schedules-events/board-meeting-schedules.html', False, None,
           'TODO: Monetary Policy Board meeting schedule; decision 14:30 Sydney time.'),
    Source('snb', 'Swiss National Bank', 'Swiss National Bank', 'CHF', 'CH', 'Europe/Zurich', 'www.snb.ch',
           'https://www.snb.ch/en/services-events/digital-services/event-schedule', False, None,
           'TODO: monetary policy assessment dates (verify page path); decision 09:30 Zurich time.'),
    Source('rbi', 'Reserve Bank of India', 'Reserve Bank of India', 'INR', 'IN', 'Asia/Kolkata', 'www.rbi.org.in',
           'https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx', False, None,
           'TODO: MPC meeting schedule is announced in a press release each year (find the current one); decision 10:00 IST.'),
    Source('rbnz', 'Reserve Bank of New Zealand', 'Reserve Bank of New Zealand', 'NZD', 'NZ', 'Pacific/Auckland', 'www.rbnz.govt.nz',
           'https://www.rbnz.govt.nz/news-and-events/how-we-release-information/schedule-of-ocr-announcements', False, None,
           'TODO: OCR announcement schedule (verify page path); decision 14:00 Wellington time.'),
    Source('norges', 'Norges Bank', 'Norges Bank', 'NOK', 'NO', 'Europe/Oslo', 'www.norges-bank.no',
           'https://www.norges-bank.no/en/topics/Monetary-policy/Monetary-policy-meetings/', False, None,
           'TODO: monetary policy meeting dates; decision 10:00 Oslo time.'),
    Source('riksbank', 'Sveriges Riksbank', 'Sveriges Riksbank', 'SEK', 'SE', 'Europe/Stockholm', 'www.riksbank.se',
           'https://www.riksbank.se/en-gb/press-and-published/calendar/', False, None,
           'TODO: monetary policy decision dates; announcement 09:30 Stockholm time.'),
]
SOURCE_TZ = {s.src: s.tz for s in REGISTRY}


def enabled_sources():
    return [s for s in REGISTRY if s.enabled and s.parser]


def all_central_banks(now):
    """(events, failure messages) from every enabled source."""
    events, failed = [], []
    for s in enabled_sources():
        try: events += s.parser(now, s)
        except Exception as e: failed.append(f'{s.name}: {e}')
    return events, failed

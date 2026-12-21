"""Official release schedules for the economic calendar: US agencies here (public-domain US government sources), central banks
outside the US in calendar_central_banks.py.

Sources: BLS release calendar (iCalendar), BEA release schedule (HTML), Federal Reserve FOMC calendar (HTML).
They list dates and times only: no forecasts, no actuals. Used by update_calendar.py to cover the weeks and months
that the weekly ForexFactory feed does not reach, and to keep working if that feed changes its terms.
Each source is fetched separately; one failing never blocks the others."""
import html, re, urllib.request
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import calendar_central_banks

ET = ZoneInfo('America/New_York')
# BLS asks automated clients to identify themselves with contact details.
UA = {'User-Agent': 'Investedia calendar updater (info@investedia.com)', 'Accept-Language': 'en-US,en;q=0.9'}
BROWSER_UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'}
MONTHS = {m: i for i, m in enumerate(['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'], 1)}

# (title keywords, impact 1-3, keyword that identifies the same release in the ForexFactory feed)
IMPACT = [
    ('Employment Situation', 3, 'Non-Farm'), ('Consumer Price Index', 3, 'CPI'), ('Gross Domestic Product', 3, 'GDP'),
    ('GDP (', 3, 'GDP'), ('Personal Income and Outlays', 3, 'PCE'), ('FOMC', 3, 'FOMC'),
    ('Producer Price Index', 2, 'PPI'), ('Job Openings', 2, 'JOLTS'), ('Employment Cost Index', 2, 'Employment Cost'),
    ('Import and Export Price', 2, 'Import Prices'), ('Productivity and Costs', 2, 'Productivity'),
    ('International Trade in Goods and Services', 2, 'Trade Balance'), ('Real Earnings', 1, 'Real Earnings'),
]
SKIP = ('State', 'County', 'Metropolitan', 'Workplace Injuries', 'Business Employment Dynamics')
OFFICIAL = ('BLS', 'BEA', 'Federal Reserve', 'FRED')  # sources whose rows are agency release dates (always weekdays)
# Central-bank schedule rows (calendar_central_banks.py) are checked too, on the bank's own local calendar day.
SOURCE_TZ = {**{s: ET for s in OFFICIAL}, **{k: ZoneInfo(v) for k, v in calendar_central_banks.SOURCE_TZ.items()}}
# A monthly or quarterly release comes out within months of its reference period. A row dated more than a year after the end
# of the period in its title (about 13-15 months after the period began) is a misdated schedule row, not a real release.
MAX_LAG = timedelta(days=366)
_M = '|'.join(MONTHS)
REF_MONTH = re.compile(rf'\b((?:{_M})(?:[\s,]+(?:and|through|to|Annual|Year|{_M}))*)\s*,?\s+(\d{{4}})\b')
REF_QUARTER = re.compile(r'\b(?:(1st|2nd|3rd|4th|First|Second|Third|Fourth)\s+Quarter|Q([1-4]))\b(?:[\s,]+(?:and|Annual|Year))*\s*,?\s+(\d{4})\b', re.I)
QUARTERS = {'1st': 1, '2nd': 2, '3rd': 3, '4th': 4, 'first': 1, 'second': 2, 'third': 3, 'fourth': 4}


def _get(url, headers):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=40).read().decode('utf-8', 'replace')


def _event(title, local_dt, source):
    imp, key = next(((i, k) for t, i, k in IMPACT if t.lower() in title.lower()), (1, ''))
    return {'t': title, 'c': 'USD', 'at': local_dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'imp': imp, 'type': 'economic',
            'country': 'US', 'actual': '', 'fc': '', 'prev': '', 'src': source, 'ff': key}


def bls(now):
    out = []
    for block in re.findall(r'BEGIN:VEVENT(.*?)END:VEVENT', _get('https://www.bls.gov/schedule/news_release/bls.ics', UA), re.S):
        start = re.search(r'DTSTART[^:\n]*:(\d{8}T\d{6})', block)
        title = re.search(r'SUMMARY:(.*)', block)
        if not start or not title: continue
        title = html.unescape(title.group(1).strip().replace('\\,', ','))
        if any(s in title for s in SKIP): continue
        d = datetime.strptime(start.group(1), '%Y%m%dT%H%M%S').replace(tzinfo=ET)
        if now - timedelta(days=30) <= d <= now + timedelta(days=120): out.append(_event(title, d, 'BLS'))
    return out


def _text(fragment):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


def _month_end(year, month):
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def reference_end(title):
    """Last day of the latest month or quarter named with a year in a release title ("October and November 2025",
    "4th Quarter and Year 2025", "Q3 2026"), or None. Titles naming only a year (annual statistics) give None."""
    ends = []
    for m in REF_MONTH.finditer(title):
        ends += [_month_end(int(m.group(2)), MONTHS[x]) for x in re.findall(_M, m.group(1))]
    for m in REF_QUARTER.finditer(title):
        q = QUARTERS[m.group(1).lower()] if m.group(1) else int(m.group(2))
        ends.append(_month_end(int(m.group(3)), q * 3))
    return max(ends) if ends else None


def _ref_ok(title, day):
    """True/False when the title's reference period fits a release on `day` (after the period, within MAX_LAG); None if unknown."""
    end = reference_end(title)
    return None if end is None else end < day <= end + MAX_LAG


def implausible(e):
    """Why an official-release row cannot be right ('' when it looks fine): agencies do not release on weekends, and a
    release comes out within about a year of the end of its reference period."""
    tz = SOURCE_TZ.get(e.get('src'))
    if tz is None: return ''
    try: local = datetime.fromisoformat(str(e['at']).replace('Z', '+00:00')).astimezone(tz)
    except (KeyError, ValueError): return ''
    if local.weekday() >= 5: return 'falls on a ' + local.strftime('%A')
    if _ref_ok(e.get('t', ''), local.date()) is False: return f'reference period ends {reference_end(e["t"])}, release {local.date()}'
    return ''


def drop_implausible(events):
    """(rows kept, one message per row dropped)."""
    kept, dropped = [], []
    for e in events:
        why = implausible(e)
        if why: dropped.append(f'{e.get("src")} {e.get("at")} {e.get("t")}: {why}')
        else: kept.append(e)
    return kept, dropped


def _schedule_year(rows, now):
    """BEA prints month and day but no year. Try last, this and next year as the year of the first row and keep the one under
    which the rows make sense: each release falls after its title's reference period (and within MAX_LAG of it) and on a weekday.
    Ties keep the current year. This replaces a rule that assumed a list starting in January seen in December was next year's,
    which shifted the whole current-year schedule forward by a year whenever BEA had not yet posted the next one."""
    best = None
    for base in (now.year, now.year + 1, now.year - 1):
        score = 0
        for offset, month, day, title in rows:
            try: d = date(base + offset, month, day)
            except ValueError: score -= 3; continue
            ok = _ref_ok(title, d)
            score += (3 if ok else -3 if ok is False else 0) + (1 if d.weekday() < 5 else -1)
        if best is None or score > best[0]: best = (score, base)
    return best[1] if best else now.year


def bea(now):
    page = _get('https://www.bea.gov/news/schedule/full', BROWSER_UA)
    found = re.findall(r'<div class="release-date">(.*?)</div>\s*<small class="text-muted">(.*?)</small>.*?release-title[^>]*>(.*?)</td>', page, re.S)
    rows, offset, last_month = [], 0, 0
    # Rows run in date order with no year printed; a drop in month number starts the following year.
    for day_text, clock, title in found:
        parts = _text(day_text).split()
        month = MONTHS.get(parts[0]) if parts else None
        t = re.match(r'(\d{1,2}):(\d{2})\s*([AP]M)', _text(clock))
        if not month or len(parts) < 2 or not parts[1].isdigit() or not t: continue
        if month < last_month: offset += 1
        last_month = month
        hour = int(t.group(1)) % 12 + (12 if t.group(3) == 'PM' else 0)
        rows.append((offset, month, int(parts[1]), _text(title), hour, int(t.group(2))))
    year, out = _schedule_year([r[:4] for r in rows], now), []
    for offset, month, day, title, hour, minute in rows:
        if any(s in title for s in SKIP): continue
        try: d = datetime(year + offset, month, day, hour, minute, tzinfo=ET)
        except ValueError: continue
        if now - timedelta(days=30) <= d <= now + timedelta(days=120): out.append(_event(title, d, 'BEA'))
    return drop_implausible(out)[0]


def fomc(now):
    page = re.sub(r'\s+', ' ', _get('https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm', BROWSER_UA))
    out = []
    for year in {now.year, now.year + 1}:
        i = page.find(f'{year} FOMC Meetings')
        if i < 0: continue
        j = page.find(' FOMC Meetings', i + 20)
        seg = page[i:j if j > 0 else i + 12000]
        for month, days in re.findall(r'<strong>\s*([A-Z][a-z]+(?:/[A-Z][a-z]+)?)\s*</strong>.*?(\d{1,2}(?:-\d{1,2})?)\*?\s*</div>', seg):
            last_month = MONTHS.get(month.split('/')[-1])
            if not last_month: continue
            d = datetime(year, last_month, int(days.split('-')[-1]), 14, 0, tzinfo=ET)
            if now - timedelta(days=30) <= d <= now + timedelta(days=365): out.append(_event('FOMC Statement and Rate Decision', d, 'Federal Reserve'))
    return out


def all_official(now):
    """US agency schedules, then every enabled central-bank schedule (calendar_central_banks.REGISTRY)."""
    events, failed = [], []
    for name, fn in (('BLS', bls), ('BEA', bea), ('Federal Reserve', fomc)):
        try: events += fn(now)
        except Exception as e: failed.append(f'{name}: {e}')
    try:
        cb_events, cb_failed = calendar_central_banks.all_central_banks(now)
        events += cb_events; failed += cb_failed
    except Exception as e: failed.append(f'central banks: {e}')
    return events, failed


def sources_label():
    """Human-readable list of the official schedules in use, for the calendar's 'sources' line."""
    banks = [s.src for s in calendar_central_banks.enabled_sources()]
    return 'US BLS, BEA and Federal Reserve schedules' + (f'; {", ".join(banks)} meeting calendar' if banks else '')

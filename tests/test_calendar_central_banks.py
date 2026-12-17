"""Central-bank schedules: ECB meeting calendar parsing (saved live page), Frankfurt time with DST, weekly-schedule times,
inert disabled sources, the implausible-row guard, and US rows unchanged."""
import json, sys, unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import calendar_central_banks as cb
import calendar_official as co

# The ECB's "Schedules for the meetings of the Governing Council and General Council" page, saved on 17 December 2026.
PAGE = (ROOT / 'tests/fixtures/calendar/ecb-mgcgc-2026-12-17.html').read_text(encoding='utf-8')
# The four relevant entries of the ECB weekly schedule as published on 17 December 2026 (excerpt; contact details left out).
WEEKLY = """<dl>
<dt>Thursday, 17 December 2026</dt>
<dd>
<strong>Event:</strong>
Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 2), followed by press conference
<br>
<small><em>Last modified: 15 December 2026, 14:50 CET</em></small>
</dd>
<dt>Thursday, 17 December 2026</dt>
<dd>
<strong>Event:</strong>
<a class="external" href="https://data.ecb.europa.eu/data/datasets/HICP">
Euro area seasonally adjusted HICP (Dataset: HICP)
</a>
<br>
<strong>Time:</strong> 12:00<br>
<small><em>Last modified: 15 December 2026, 14:50 CET</em></small>
</dd>
<dt>Thursday, 17 December 2026</dt>
<dd>
<strong>Event:</strong>
Publication of monetary policy decisions
<br>
<strong>Time:</strong> 14:15 CET<br>
<small><em>Last modified: 15 December 2026, 14:50 CET</em></small>
</dd>
<dt>Thursday, 17 December 2026</dt>
<dd>
<strong>Event:</strong>
Press conference following the Governing Council meeting of the ECB in Frankfurt
<br>
<strong>Time:</strong> 14:45 CET<br>
<small><em>Last modified: 15 December 2026, 14:50 CET</em></small>
</dd>
</dl>"""
NOW = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
ECB = cb.REGISTRY[0]
DECISIONS_2027 = ['2027-02-04', '2027-03-18', '2027-04-29', '2027-06-10', '2027-07-22', '2027-09-09', '2027-10-28', '2027-12-16']


def pages(meetings=PAGE, weekly=WEEKLY):
    def fetch(url):
        if url == cb.ECB_MEETINGS: return meetings
        if url == cb.ECB_WEEKLY:
            if isinstance(weekly, Exception): raise weekly
            return weekly
        raise AssertionError('unexpected URL ' + url)
    return fetch


class EcbMeetingCalendar(unittest.TestCase):
    def test_decision_days_from_saved_page(self):
        days = [str(d) for d in cb.ecb_decision_days(PAGE)]
        self.assertEqual([d for d in days if d < '2028'], ['2026-12-17'] + DECISIONS_2027)
        self.assertEqual(len([d for d in days if d.startswith('2028')]), 8)
        # Day-1 rows, non-monetary policy meetings and General Council meetings are not decision days.
        for not_decision in ('2027-02-03', '2027-02-24', '2027-06-23', '2027-06-24', '2027-11-24', '2027-11-25', '2028-10-11'):
            self.assertNotIn(not_decision, days)

    def test_today_is_a_decision_day(self):
        ev = cb.ecb(NOW, ECB, fetch=pages())
        today = [(e['t'], e['at']) for e in ev if e['at'].startswith('2026-12-17')]
        self.assertEqual(today, [('ECB Monetary Policy Decision', '2026-12-17T13:15:00Z'), ('ECB Press Conference', '2026-12-17T13:45:00Z')])

    def test_events_for_rest_of_2026_and_2027_only(self):
        ev = cb.ecb(NOW, ECB, fetch=pages())
        self.assertEqual(len(ev), 18)  # 1 meeting left in 2026 + 8 in 2027, two rows each
        self.assertEqual(sorted({e['at'][:10] for e in ev}), ['2026-12-17'] + DECISIONS_2027)
        for e in ev:
            self.assertEqual((e['c'], e['country'], e['imp'], e['type'], e['src'], e['url']), ('EUR', 'EU', 3, 'economic', 'ECB', cb.ECB_MEETINGS))
            self.assertEqual((e['actual'], e['fc'], e['prev']), ('', '', ''))  # dates only, no invented numbers
        self.assertEqual(len(cb.ecb(datetime(2027, 6, 1, tzinfo=timezone.utc), ECB, fetch=pages())), 2 * (5 + 8))  # 2027 rest + 2028

    def test_frankfurt_time_follows_dst(self):
        at = {(e['at'][:10], e['t']): e['at'][11:16] for e in cb.ecb(NOW, ECB, fetch=pages(weekly=RuntimeError('down')))}
        cases = [('2027-03-18', '13:15', '13:45'),   # CET (UTC+1): summer time starts 28 March 2027
                 ('2027-04-29', '12:15', '12:45'),   # CEST (UTC+2)
                 ('2027-10-28', '12:15', '12:45'),   # still CEST: summer time ends 31 October 2027
                 ('2027-12-16', '13:15', '13:45')]   # CET
        for day, decision, press in cases:
            with self.subTest(day=day):
                self.assertEqual((at[(day, 'ECB Monetary Policy Decision')], at[(day, 'ECB Press Conference')]), (decision, press))

    def test_weekly_schedule_times_take_precedence(self):
        self.assertEqual(cb.ecb_weekly_times(WEEKLY), {datetime(2026, 12, 17).date(): {'decision': (14, 15), 'press': (14, 45)}})
        moved = WEEKLY.replace('14:15 CET', '14:30 CET')
        ev = {e['t']: e['at'] for e in cb.ecb(NOW, ECB, fetch=pages(weekly=moved)) if e['at'].startswith('2026-12-17')}
        self.assertEqual(ev['ECB Monetary Policy Decision'], '2026-12-17T13:30:00Z')
        self.assertEqual(ev['ECB Press Conference'], '2026-12-17T13:45:00Z')

    def test_changed_layout_fails_loudly_and_isolated(self):
        for bad in ('<html><body>Page moved</body></html>',
                    '<dl><dt>03/02/2027</dt><dd>Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 1)</dd></dl>'):
            with self.subTest(bad=bad[:30]), self.assertRaises(ValueError):
                cb.ecb(NOW, ECB, fetch=pages(meetings=bad))
        orig = cb._get
        try:
            cb._get = lambda url: (_ for _ in ()).throw(OSError('blocked'))
            events, failed = cb.all_central_banks(NOW)
        finally:
            cb._get = orig
        self.assertEqual((events, failed), ([], ['European Central Bank: blocked']))

    def test_too_many_decision_days_rejected(self):
        rows = ''.join(f'<dt>{d:02d}/01/2027</dt><dd>Governing Council of the ECB: monetary policy meeting (Day 2), followed by press conference</dd>'
                       for d in range(1, 15))
        with self.assertRaises(ValueError): cb.ecb_decision_days(rows)

    def test_forexfactory_key_for_dedupe(self):
        ff = {e['t']: e['ff'] for e in cb.ecb(NOW, ECB, fetch=pages())}
        self.assertEqual(ff, {'ECB Monetary Policy Decision': 'Main Refinancing Rate', 'ECB Press Conference': 'ECB Press Conference'})


class Registry(unittest.TestCase):
    def test_only_ecb_is_enabled_and_disabled_sources_are_inert(self):
        self.assertEqual([s.key for s in cb.enabled_sources()], ['ecb'])
        calls, orig = [], cb._get
        try:
            cb._get = lambda url: calls.append(url) or PAGE
            events, failed = cb.all_central_banks(NOW)
        finally:
            cb._get = orig
        self.assertEqual({urlparse(u).hostname for u in calls}, {'www.ecb.europa.eu'})
        self.assertEqual((len(events), failed), (18, []))
        for s in cb.REGISTRY:
            with self.subTest(source=s.key):
                if not s.enabled: self.assertIsNone(s.parser)
                self.assertEqual(urlparse(s.url).scheme, 'https')
                self.assertEqual(urlparse(s.url).hostname, s.host)
                self.assertTrue(s.notes)
                datetime.now().astimezone(__import__('zoneinfo').ZoneInfo(s.tz))

    def test_no_unofficial_aggregators(self):
        text = (ROOT / 'calendar_central_banks.py').read_text()
        for s in cb.REGISTRY:
            for bad in ('forexfactory', 'faireconomy', 'investing.com', 'tradingeconomics', 'fxstreet'):
                self.assertNotIn(bad, s.url.lower())
        self.assertNotIn('faireconomy.media', text)

    def test_container_and_trial_runner_ship_the_module(self):
        self.assertIn('COPY calendar_central_banks.py calendar_central_banks.py', (ROOT / 'workers/news-trial/Dockerfile').read_text())
        self.assertIn('!calendar_central_banks.py', (ROOT / 'workers/news-trial/Dockerfile.dockerignore').read_text())
        self.assertIn('"calendar_central_banks.py"', (ROOT / 'workers/news-trial/runner.py').read_text())


def row(t, at, src, c='EUR'):
    return {'t': t, 'c': c, 'at': at, 'imp': 3, 'type': 'economic', 'country': '', 'actual': '', 'fc': '', 'prev': '', 'src': src}


class GuardAndUsRows(unittest.TestCase):
    def test_implausible_guard_applies_on_frankfurt_calendar_day(self):
        # 23:30 UTC on Friday 5 February 2027 is already Saturday 00:30 in Frankfurt but still Friday in New York.
        self.assertIn('Saturday', co.implausible(row('ECB Monetary Policy Decision', '2027-02-05T23:30:00Z', 'ECB')))
        self.assertEqual(co.implausible(row('Consumer Price Index', '2027-02-05T23:30:00Z', 'BLS', 'USD')), '')
        kept, dropped = co.drop_implausible([row('ECB Monetary Policy Decision', '2027-02-04T13:15:00Z', 'ECB'),
                                             row('ECB Press Conference', '2027-02-06T13:45:00Z', 'ECB')])
        self.assertEqual(([e['at'] for e in kept], len(dropped)), (['2027-02-04T13:15:00Z'], 1))
        self.assertEqual(co.drop_implausible(cb.ecb(NOW, ECB, fetch=pages()))[1], [])

    def test_us_rows_unchanged_and_central_banks_added(self):
        us = [row('Consumer Price Index', '2026-12-10T13:30:00Z', 'BLS', 'USD'), row('FOMC Statement and Rate Decision', '2027-01-27T19:00:00Z', 'Federal Reserve', 'USD')]
        ecb_rows = cb.ecb(NOW, ECB, fetch=pages())
        orig = (co.bls, co.bea, co.fomc, cb.all_central_banks)
        try:
            co.bls, co.bea, co.fomc = (lambda now: [dict(us[0])]), (lambda now: []), (lambda now: [dict(us[1])])
            cb.all_central_banks = lambda now: (ecb_rows, [])
            events, failed = co.all_official(NOW)
            cb.all_central_banks = lambda now: (_ for _ in ()).throw(RuntimeError('registry broken'))
            only_us, failed_cb = co.all_official(NOW)
        finally:
            co.bls, co.bea, co.fomc, cb.all_central_banks = orig
        self.assertEqual((events[:2], len(events), failed), (us, 20, []))
        self.assertEqual((only_us, failed_cb), (us, ['central banks: registry broken']))

    def test_sources_label_names_the_ecb(self):
        self.assertEqual(co.sources_label(), 'US BLS, BEA and Federal Reserve schedules; ECB meeting calendar')


if __name__ == '__main__':
    unittest.main()

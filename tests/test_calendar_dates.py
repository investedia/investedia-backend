"""Calendar date sanity: BEA schedule year, weekend/stale-reference guard, FRED release times and one row per release month."""
import datetime as dt_module, importlib.util, io, json, os, runpy, shutil, sys, tempfile, types, unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import calendar_fred as cf
import calendar_official as co

DEC17 = datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc)
KEY = 'abcdef0123456789abcdef0123456789'


def bea_page(*rows):
    return ''.join(f'<div class="release-date">{d}</div> <small class="text-muted">{c}</small></td><td class="release-title x">{t}</td>' for d, c, t in rows)


# BEA's 2026 schedule as its page still showed it in December 2026: January rows carry 2025 reference periods; no year printed.
BEA_2026 = bea_page(('January 8', '8:30 AM', 'U.S. International Trade in Goods and Services, October 2025'),
                    ('January 16', '10:00 AM', 'U.S. International Investment Position, 3rd Quarter 2025'),
                    ('February 20', '8:30 AM', 'GDP (Advance Estimate), 4th Quarter and Year 2025'),
                    ('March 13', '8:30 AM', 'Personal Income and Outlays, January 2026'),
                    ('November 20', '8:30 AM', 'Activities of U.S. Multinational Enterprises, 2024'),
                    ('December 18', '8:30 AM', 'U.S. International Transactions and Investment Position, 3rd Quarter 2026'),
                    ('December 23', '8:30 AM', 'Personal Income and Outlays, November 2026'))
# Once BEA posts the next year's schedule, January rows carry the previous year's reference periods.
BEA_2027 = bea_page(('January 7', '8:30 AM', 'U.S. International Trade in Goods and Services, November 2026'),
                    ('January 28', '8:30 AM', 'GDP (Advance Estimate), 4th Quarter and Year 2026'),
                    ('February 26', '8:30 AM', 'Personal Income and Outlays, January 2027'))


def row(t, at, src='BEA', **kw):
    return {'t': t, 'c': 'USD', 'at': at, 'imp': 2, 'type': 'economic', 'country': 'US', 'actual': '', 'fc': '', 'prev': '', 'src': src, **kw}


class BeaScheduleYear(unittest.TestCase):
    def setUp(self): self._get = co._get
    def tearDown(self): co._get = self._get

    def test_current_year_schedule_seen_in_december_keeps_its_year(self):
        co._get = lambda url, headers: BEA_2026
        ev = co.bea(DEC17)
        self.assertEqual([e['at'][:10] for e in ev], ['2026-11-20', '2026-12-18', '2026-12-23'])
        self.assertFalse([e for e in ev if e['at'].startswith('2027')])

    def test_next_year_schedule_is_dated_next_year(self):
        co._get = lambda url, headers: BEA_2027
        self.assertEqual([e['at'] for e in co.bea(DEC17)], ['2027-01-07T13:30:00Z', '2027-01-28T13:30:00Z', '2027-02-26T13:30:00Z'])

    def test_schedule_running_into_the_next_year(self):
        page = bea_page(('November 25', '8:30 AM', 'Personal Income and Outlays, October 2026'),
                        ('January 7', '8:30 AM', 'U.S. International Trade in Goods and Services, November 2026'))
        co._get = lambda url, headers: page
        self.assertEqual([e['at'][:10] for e in co.bea(DEC17)], ['2026-11-25', '2027-01-07'])


class ReferencePeriods(unittest.TestCase):
    def test_latest_period_named_in_a_title(self):
        cases = {'U.S. International Trade in Goods and Services, October 2025': '2025-10-31',
                 'Personal Income and Outlays, October and November 2025': '2025-11-30',
                 'U.S. International Trade in Goods and Services, December and Annual 2025': '2025-12-31',
                 'GDP (Advance Estimate), 4th Quarter and Year 2025': '2025-12-31',
                 'Gross Domestic Product, 3rd Quarter 2025 (Updated Estimate), GDP by Industry': '2025-09-30',
                 'GDP Q1 2026': '2026-03-31'}
        for title, end in cases.items():
            with self.subTest(title=title): self.assertEqual(str(co.reference_end(title)), end)

    def test_annual_and_undated_titles_have_no_reference_period(self):
        for title in ('Activities of U.S. Multinational Enterprises, 2024', 'Consumer Price Index', 'US housing starts'):
            with self.subTest(title=title): self.assertIsNone(co.reference_end(title))


class ImplausibleRows(unittest.TestCase):
    def test_weekend_and_stale_rows_are_dropped(self):
        rows = [row('U.S. International Investment Position, 3rd Quarter 2025', '2027-01-16T15:00:00Z'),        # Saturday
                row('GDP (Second Estimate), 4th Quarter and Year 2025', '2027-03-13T13:30:00Z'),                # Saturday
                row('U.S. International Trade in Goods and Services, October 2025', '2027-01-08T13:30:00Z'),    # Friday, 14 months late
                row('Personal Income and Outlays, October and November 2025', '2027-01-22T15:00:00Z'),          # Friday, 14 months late
                row('US housing starts', '2026-12-19T13:30:00Z', src='FRED')]                                    # Saturday
        kept, dropped = co.drop_implausible(rows)
        self.assertEqual((kept, len(dropped)), ([], 5))
        self.assertIn('Saturday', dropped[0])
        self.assertIn('reference period ends 2025-10-31', dropped[2])

    def test_real_releases_and_other_sources_are_kept(self):
        rows = [row('Personal Income and Outlays, November 2026', '2026-12-23T13:30:00Z'),
                row('U.S. International Trade in Goods and Services, October 2025', '2026-01-08T13:30:00Z'),  # shutdown-delayed, real
                row('Activities of U.S. Multinational Enterprises, 2024', '2026-11-20T13:30:00Z'),
                row('Consumer Price Index', '2026-12-10T13:30:00Z', src='BLS'),
                row('Some feed row', '2026-12-19T13:30:00Z', src='')]                                            # not an official schedule
        kept, dropped = co.drop_implausible(rows)
        self.assertEqual((len(kept), dropped), (5, []))

    def test_release_before_its_reference_period_ends_is_dropped(self):
        self.assertTrue(co.implausible(row('Personal Income and Outlays, December 2026', '2026-12-23T13:30:00Z')))


class FredTimes(unittest.TestCase):
    def test_known_releases_get_eastern_time_with_dst(self):
        cases = [('US retail sales', '2026-12-16', '2026-12-16T13:30:00Z'),       # 08:30 EST
                 ('US retail sales', '2026-07-16', '2026-07-16T12:30:00Z'),       # 08:30 EDT
                 ('US housing starts', '2026-12-17', '2026-12-17T13:30:00Z'),
                 ('US industrial production', '2026-12-16', '2026-12-16T14:15:00Z'),  # 09:15
                 ('US new home sales', '2026-12-23', '2026-12-23T15:00:00Z')]     # 10:00
        for title, day, at in cases:
            with self.subTest(title=title, day=day):
                e = cf.stamp(row(title, day + 'T12:00:00Z', src='FRED', dateOnly=True, when='Time not published'))
                self.assertEqual((e['at'], e['dateOnly'], 'when' in e), (at, False, False))

    def test_other_rows_are_not_restamped(self):
        e = row('Consumer Price Index', '2026-12-10T13:30:00Z', src='BLS')
        self.assertEqual(cf.stamp(dict(e)), e)


class FredOneRowPerReferenceMonth(unittest.TestCase):
    def setUp(self): self._get = cf._get
    def tearDown(self): cf._get = self._get

    def test_extra_update_days_are_not_shown_as_releases(self):
        # FRED's New Residential Construction calendar also lists the new-home-sales days (Nov 25, Dec 23).
        rows = [row('US housing starts', d + 'T13:30:00Z', src='FRED') for d in ('2026-11-18', '2026-11-25', '2026-12-17', '2026-12-23')]
        self.assertEqual([e['at'][:10] for e in cf.first_per_month(rows)], ['2026-11-18', '2026-12-17'])

    def test_first_date_is_still_known_after_it_has_passed(self):
        dates = [{'release_name': 'G.17 Industrial Production and Capacity Utilization', 'date': d} for d in ('2026-11-17', '2026-11-24', '2026-12-16')]
        cf._get = lambda path, params, key: {'release_dates': [r for r in dates if params['realtime_start'] <= r['date'] <= params['realtime_end']]}
        self.assertEqual([e['at'][:10] for e in cf.release_events(DEC17, KEY, [])], ['2026-11-17', '2026-12-16'])

    def test_released_retail_sales_gets_an_actual(self):
        old = {'observations': [{'date': '2026-10-01', 'value': '730000'}, {'date': '2026-09-01', 'value': '727000'}, {'date': '2026-08-01', 'value': '725000'}]}
        new = {'observations': [{'date': '2026-11-01', 'value': '732190'}, {'date': '2026-10-01', 'value': '730000'}, {'date': '2026-09-01', 'value': '727000'}]}
        table = {'2026-12-16': new, '2026-12-15': old}
        cf._get = lambda path, params, key: table[params['realtime_start']] if path == 'series/observations' else {'release_dates': []}
        e = row('US retail sales', '2026-12-16T13:30:00Z', src='FRED')
        self.assertEqual(cf.fill_actuals([e], DEC17, KEY)[0], 1)
        self.assertEqual((e['actual'], e['prev']), ('0.3% m/m', '0.4% m/m'))


def run_update(prev, official=([], [])):
    """Run update_calendar.py offline on a copy of the code, with a frozen clock and the given official rows. Returns (output, log)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ('update_calendar.py', 'calendar_official.py', 'calendar_fred.py', 'calendar_central_banks.py'): shutil.copyfile(ROOT / name, root / name)
        (root / 'assets').mkdir(); (root / 'assets/calendar-live.json').write_text(json.dumps(prev))
        mods = {}
        for name in ('calendar_central_banks', 'calendar_official', 'calendar_fred'):
            spec = importlib.util.spec_from_file_location(name, root / f'{name}.py'); mods[name] = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, mods): spec.loader.exec_module(mods[name])
        mods['calendar_official'].all_official = lambda now: ([dict(e) for e in official[0]], list(official[1]))
        class FrozenDatetime(dt_module.datetime):  # update_calendar.py reads the clock once at import
            @classmethod
            def now(cls, tz=None): return DEC17 if tz else DEC17.replace(tzinfo=None)
        mods['datetime'] = types.ModuleType('datetime'); mods['datetime'].__dict__.update(dt_module.__dict__); mods['datetime'].datetime = FrozenDatetime
        env = {k: v for k, v in os.environ.items() if k not in ('FRED_API_KEY', 'CALENDAR_UNLICENSED')}
        with patch.dict(sys.modules, mods), patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as log:
            runpy.run_path(str(root / 'update_calendar.py'), run_name='__main__')
        return json.loads((root / 'assets/calendar-live.json').read_text()), log.getvalue()


class SavedCalendarIsCleaned(unittest.TestCase):
    """update_calendar.py end to end, offline: bad rows saved by earlier runs are removed, FRED rows are re-timed and deduplicated."""

    def test_saved_bad_rows_are_removed(self):
        prev = {'updated_at': '2026-12-17T18:23:26Z', 'events': [
            row('US housing starts', '2026-11-18T12:00:00Z', src='FRED', dateOnly=True, when='Time not published'),
            row('US housing starts', '2026-11-25T12:00:00Z', src='FRED', dateOnly=True, when='Time not published'),
            row('US housing starts', '2026-12-17T12:00:00Z', src='FRED', dateOnly=True, when='Time not published'),
            row('Personal Income and Outlays, November 2026', '2026-12-23T13:30:00Z'),
            row('GDP (Advance Estimate), 4th Quarter and Year 2025', '2027-02-20T13:30:00Z'),
            row('U.S. International Trade in Goods and Services, October 2025', '2027-01-08T13:30:00Z')], 'earnings': []}
        out, log = run_update(prev)
        self.assertEqual([(e['at'], e['t']) for e in out['events']],
                         [('2026-11-18T13:30:00Z', 'US housing starts'), ('2026-12-17T13:30:00Z', 'US housing starts'),
                          ('2026-12-23T13:30:00Z', 'Personal Income and Outlays, November 2026')])
        self.assertEqual(log.count('dropped implausible row'), 2)

    def test_central_bank_rows_join_without_touching_us_rows(self):
        us = row('Personal Income and Outlays, November 2026', '2026-12-23T13:30:00Z')
        ecb = [{**row('ECB Monetary Policy Decision', '2026-12-17T13:15:00Z', src='ECB', c='EUR', country='EU', imp=3), 'ff': 'Main Refinancing Rate',
                'url': 'https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html'},
               {**row('ECB Press Conference', '2027-02-06T13:45:00Z', src='ECB', c='EUR', country='EU', imp=3), 'ff': 'ECB Press Conference'}]  # Saturday
        out, log = run_update({'updated_at': '2026-12-17T06:23:00Z', 'events': [dict(us)], 'earnings': []}, ([dict(us)] + ecb, []))
        self.assertEqual(out['events'][0], {k: v for k, v in ecb[0].items() if k != 'ff'})  # the ForexFactory key is not stored
        self.assertEqual(out['events'][1:], [us])
        self.assertIn('ECB Press Conference', log)  # the Saturday row was dropped by the guard
        self.assertIn('ECB meeting calendar', out['sources']['events'])


if __name__ == '__main__':
    unittest.main()

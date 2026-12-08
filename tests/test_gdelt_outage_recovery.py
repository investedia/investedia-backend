"""December 2026 outage recovery mode (owner 8 Dec 2026): bounded, all regions, normal mode unchanged."""
import importlib.util, unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gdelt_backfill_outage', ROOT/'tools/gdelt-backfill.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
UTC = timezone.utc


class OutageMode(unittest.TestCase):
    def tearDown(self): m.OUTAGE = None

    def test_normal_mode_still_rejects_outage_days(self):
        m.OUTAGE = None
        with self.assertRaises(ValueError):
            m.window('2026-12-04', '2026-12-04', today=datetime(2026, 12, 9, tzinfo=UTC))

    def test_window_clipped_to_exact_gap(self):
        m.OUTAGE = 'dec-2026'
        a, b = m.window('2026-12-04', '2026-12-04')
        self.assertEqual(a, datetime(2026, 12, 4, 10, 42, 46, tzinfo=UTC))
        self.assertEqual(b, datetime(2026, 12, 5, tzinfo=UTC))
        a, b = m.window('2026-12-08', '2026-12-08')
        self.assertEqual((a, b), (datetime(2026, 12, 8, tzinfo=UTC), datetime(2026, 12, 8, 9, 6, tzinfo=UTC)))

    def test_outside_outage_refused(self):
        m.OUTAGE = 'dec-2026'
        for start, end in (('2026-12-03', '2026-12-04'), ('2026-12-08', '2026-12-09'), ('2026-06-01', '2026-06-30')):
            with self.assertRaises(ValueError): m.window(start, end)

    def test_plan_every_quarter_hour_newest_first_inside_window(self):
        m.OUTAGE = 'dec-2026'
        a, b = m.window('2026-12-08', '2026-12-08')
        plan = m.gkg_plan(a, b, 400)
        self.assertEqual(len(plan), 37)  # 00:00 .. 09:00 every 15 minutes
        self.assertEqual(plan[0], datetime(2026, 12, 8, 9, 0, tzinfo=UTC))
        self.assertTrue(all(a.replace(minute=0) <= t < b for t in plan))
        self.assertEqual(plan, sorted(plan, reverse=True))

    def test_cli_requires_known_outage(self):
        with self.assertRaises(SystemExit):
            m.main(['--confirm', 'BACKFILL', '--outage', 'nov-2026', '--start', '2026-12-04', '--end', '2026-12-04', '--phase', 'rescue'])


if __name__ == '__main__':
    unittest.main()

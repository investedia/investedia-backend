"""Backfill capacity calculator: EUR 5 reserve, ledger USD cap, measured tokens per article, Gemini spare capacity."""
import importlib.util, io, json, pathlib, tempfile, unittest
from contextlib import redirect_stdout

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('backfill_capacity', ROOT / 'tools/backfill_capacity.py')
cap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cap)


class Capacity(unittest.TestCase):
    def test_reserve_is_kept_and_credit_binds_when_small(self):
        r = cap.capacity('8', 1000, 0, '1.0', '1.0')  # $0.001 per article, EUR 3 above the reserve at 1 EUR/USD
        self.assertEqual(r['usd_budget'], 3.0)
        self.assertEqual(r['articles'], 3000)
        self.assertEqual(r['binding_limit'], 'credit above EUR 5 reserve')
        self.assertEqual(cap.capacity('5', 1000, 0, '1', '1')['articles'], 0)
        self.assertEqual(cap.capacity('4', 1000, 0, '1', '1')['articles'], 0)

    def test_ledger_cap_binds_when_credit_is_large(self):
        r = cap.capacity('59.22', 1000, 0, '1.0', '1.0')
        self.assertEqual(r['binding_limit'], 'ledger USD cap')
        self.assertEqual(r['articles'], 5500)
        r = cap.capacity('59.22', 1000, 0, '1.0', '1.0', usd_available='0.25')
        self.assertEqual(r['articles'], 250)

    def test_measured_defaults_and_rounding_down(self):
        tin, tout, source = cap.per_article_tokens()
        self.assertEqual((tin, tout), (cap.Fraction(5_936_874, 7611), cap.Fraction(1_030_262, 7611)))
        self.assertIn('8 Dec 2026', source)
        r = cap.capacity('59.22', 775.5, 116.2, '0.11', '0.44')
        # 775.5 x 0.11 + 116.2 x 0.44 = 136.433 micro-USD per article; $5.50 / that = 40,312.5 -> 40,312
        self.assertEqual(r['articles'], 40312)
        r = cap.capacity('59.22', 1000, 0, '1', '1', acceptance_rate='0.865')
        self.assertEqual((r['articles'], r['accepted_articles']), (5500, 4757))

    def test_pilot_report_replaces_the_estimate(self):
        tin, tout, source = cap.per_article_tokens({'calls': 4, 'calls_with_usage': 4, 'input_tokens': 2400,
                                                    'output_tokens': 1800, 'run': 'r', 'model': 'm'})
        self.assertEqual((tin, tout), (600, 450))
        self.assertIn('pilot report', source)
        with self.assertRaises(ValueError):
            cap.per_article_tokens({'calls': 0, 'input_tokens': 0, 'output_tokens': 0})

    def test_gemini_spare_capacity(self):
        self.assertIsNone(cap.gemini_capacity(None, 60))
        self.assertEqual(cap.gemini_capacity(1000, 60.2, 2), 1878)
        self.assertEqual(cap.gemini_capacity(20, 60), 0)

    def test_cli_marks_unverified_credit(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            cap.main(['--credit-eur', '20', '--json'])
        out = json.loads(buf.getvalue())
        self.assertEqual(out['credit_status'], 'ESTIMATE (not verified)')
        self.assertEqual(len(out['rows']), 4)
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump({'calls': 4, 'calls_with_usage': 4, 'input_tokens': 2400, 'output_tokens': 1800}, f)
        buf = io.StringIO()
        with redirect_stdout(buf):
            cap.main(['--credit-eur', '20', '--credit-verified', '--pilot-report', f.name, '--json'])
        out = json.loads(buf.getvalue())
        self.assertEqual(out['credit_status'], 'verified')
        self.assertEqual(out['tokens_per_article'], [600.0, 450.0])
        pathlib.Path(f.name).unlink()


if __name__ == '__main__':
    unittest.main()

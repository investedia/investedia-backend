import datetime as dt
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import azure_billing_reconcile as R  # noqa: E402


def response(rows, currency="EUR"):
    return {"properties": {"columns": [{"name": "Cost"}, {"name": "CostUSD"}, {"name": "UsageDate"}, {"name": "Currency"}],
                           "rows": [[c, u, d, currency] for c, u, d in rows]}}


class Reconcile(unittest.TestCase):
    def test_rounds_up_and_groups_by_day(self):
        got = R.daily_costs(response([(0.0012341, 0.0013001, 20261201), (0.001, 0.0011, 20261201), (0.5, 0.55, 20261202)]))
        self.assertEqual(got["2026-12-01"][:2], (2401, 2235))
        self.assertEqual(got["2026-12-02"][:2], (550000, 500000))
        self.assertRegex(got["2026-12-01"][2], r"^[0-9a-f]{64}$")

    def test_fails_closed(self):
        with self.assertRaises(ValueError):
            R.daily_costs(response([(1, 1, 20261201)], currency="USD"))
        with self.assertRaises(ValueError):
            R.daily_costs(response([(-1, -1, 20261201)]))
        with self.assertRaises(ValueError):
            R.daily_costs({"properties": {"columns": [{"name": "Cost"}], "rows": []}})

    def test_only_final_days(self):
        days = R.final_days(dt.date(2026, 12, 10), 3)
        self.assertEqual(days, ["2026-12-04", "2026-12-05", "2026-12-06"])


class AzureRetry(unittest.TestCase):
    """Transient Azure errors are retried and charged at their bound; the run is not stopped."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("gdelt_backfill", ROOT / "tools/gdelt-backfill.py")
        cls.G = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.G)

    def editor(self, outcomes):
        import io, json, urllib.error
        G = self.G
        budget = G.Budget(None, 50)
        seen = []

        def opener(req, timeout=None):
            item = outcomes.pop(0)
            seen.append(item)
            if isinstance(item, int):
                raise urllib.error.HTTPError(req.full_url, item, "err", {}, io.BytesIO(b"{}"))
            if isinstance(item, Exception):
                raise item
            body = json.dumps({"model": "gpt-4.1-nano-2025-04-14", "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                               "choices": [{"finish_reason": "stop", "message": {"content": "[1]"}}]}).encode()

            class R:
                def __enter__(s): return s
                def __exit__(s, *a): return False
                def read(s): return body
            return R()
        return budget, opener, seen

    def make(self, outcomes):
        G = self.G
        budget, opener, seen = self.editor(outcomes)
        if budget is None:
            self.skipTest("Budget class not exposed")
        e = G.AzureEditor("https://investedia-openai-resource.openai.azure.com", "k", "gpt-4.1-nano", budget, 1.0,
                          model="gpt-4.1-nano", opener=opener, max_output_tokens=100)
        e.sleep = lambda s: None
        return e, budget, seen

    def test_500_is_retried_and_bounded(self):
        e, b, seen = self.make([500, "ok"])
        self.assertEqual(e("hello"), [1])
        self.assertEqual(b.bounded_calls, 1)
        self.assertEqual(b.calls, 2)
        self.assertEqual(b.usage_known_calls, 1)
        self.assertGreater(b.bounded_usd, 0)

    def test_timeout_is_not_retried(self):
        e, b, seen = self.make([TimeoutError("t"), "ok"])
        self.assertEqual(e("hello"), [])
        self.assertEqual(len(seen), 1)
        self.assertEqual(b.bounded_calls, 1)

    def test_too_many_failures_stop_the_run(self):
        e, b, seen = self.make([500, 500, 500, 500, 500, 500])
        self.assertEqual(e("a"), [])
        with self.assertRaises(self.G.BudgetExceeded):
            e("b")
        self.assertEqual(b.bounded_calls, 5)


if __name__ == "__main__":
    unittest.main()


class CreditRenewal(unittest.TestCase):
    def test_subscription_cost_fails_closed_and_rounds_up(self):
        props = lambda rows, cur="EUR": {"properties": {"columns": [{"name": "Cost"}, {"name": "Currency"}],
                                                        "rows": [[c, cur] for c in rows]}}
        original = R.post
        try:
            R.post = lambda *a, **k: (200, props([0.0000011, 1.5]))
            self.assertEqual(R.subscription_cost("t", "sub", "2026-12-01", "2026-12-05")[0], 1500002)
            R.post = lambda *a, **k: (200, props([1], "USD"))
            with self.assertRaises(ValueError):
                R.subscription_cost("t", "sub", "2026-12-01", "2026-12-05")
            R.post = lambda *a, **k: (200, props([-1]))
            with self.assertRaises(ValueError):
                R.subscription_cost("t", "sub", "2026-12-01", "2026-12-05")
            R.post = lambda *a, **k: (500, None)
            with self.assertRaises(RuntimeError):
                R.subscription_cost("t", "sub", "2026-12-01", "2026-12-05")
        finally:
            R.post = original

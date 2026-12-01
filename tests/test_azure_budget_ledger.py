import concurrent.futures
from pathlib import Path
import tempfile
import unittest

from tools.azure_budget_ledger import BudgetDenied, initialize, reserve, settle


class AzureBudgetLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "budget.sqlite"
        initialize(self.db, 1_100_000)

    def test_one_of_two_concurrent_bots_can_reserve(self):
        def attempt(run):
            try:
                reserve(self.db, run, "pilot", 100_000)
                return True
            except BudgetDenied:
                return False

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(attempt, ("one", "two"))), [False, True])

    def test_reconciled_cost_applies_to_both_ceilings(self):
        reserve(self.db, "first", "pilot", 1_000_000)
        settle(self.db, "first", 950_000, "billing export row")
        with self.assertRaisesRegex(BudgetDenied, "run_already_reserved"):
            reserve(self.db, "first", "pilot", 50_000)
        with self.assertRaisesRegex(BudgetDenied, "budget_exhausted"):
            reserve(self.db, "second", "pilot", 50_001)
        with self.assertRaisesRegex(BudgetDenied, "budget_exhausted"):
            reserve(self.db, "third", "backfill", 150_001)
        reserve(self.db, "valid", "backfill", 150_000)

    def test_unreconciled_charge_blocks_other_streams(self):
        reserve(self.db, "first", "pilot", 100_000)
        with self.assertRaisesRegex(BudgetDenied, "another_run_is_unreconciled"):
            reserve(self.db, "second", "education", 1)
        with self.assertRaisesRegex(BudgetDenied, "billing_evidence_required"):
            settle(self.db, "first", 0, "")
        settle(self.db, "first", 120_000, "provider billing showed overrun")
        with self.assertRaisesRegex(BudgetDenied, "budget_exhausted"):
            reserve(self.db, "second", "education", 980_001)

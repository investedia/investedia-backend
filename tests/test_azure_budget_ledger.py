import concurrent.futures
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from tools.azure_budget_ledger import BudgetDenied, configure_credit, initialize, reserve, settle


class AzureBudgetLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "budget.sqlite"
        initialize(self.db, 1_100_000)
        self.expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        configure_credit(self.db, 59_400_000, 1_100_000, self.expiry, "fixture only")

    def test_settlement_receipt_can_be_replayed_without_double_counting(self):
        reserve(self.db, "first", "pilot", 100_000)
        for _ in range(2):
            settle(self.db, "first", 90_000, "receipt-1", 99_000)
        with self.assertRaisesRegex(BudgetDenied, "settlement_conflicts"):
            settle(self.db, "first", 0, "receipt-1", 0)
        reserve(self.db, "second", "pilot", 910_000)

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
        settle(self.db, "first", 950_000, "billing export row", 1_045_000)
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
            settle(self.db, "first", 0, "", 0)
        settle(self.db, "first", 120_000, "provider billing showed overrun", 132_000)
        with self.assertRaisesRegex(BudgetDenied, "budget_exhausted"):
            reserve(self.db, "second", "education", 980_001)

    def test_eur_reserve_and_rounding(self):
        configure_credit(self.db, 5_110_000, 1_100_001, self.expiry, "verified fixture")
        with self.assertRaisesRegex(BudgetDenied, "eur_reserve_would_be_breached"):
            reserve(self.db, "too-much", "pilot", 100_000)
        result = reserve(self.db, "within", "pilot", 99_999)
        self.assertEqual(result["reserved_microeur"], 109_999)
        settle(self.db, "within", 99_999, "provider billing export", 109_999)
        with self.assertRaisesRegex(BudgetDenied, "eur_reserve_would_be_breached"):
            reserve(self.db, "next", "pilot", 1)

    def test_snapshot_refresh_does_not_double_count_already_billed_euros(self):
        configure_credit(self.db, 5_500_000, 1_000_000, self.expiry, "first")
        reserve(self.db, "first", "pilot", 300_000)
        settle(self.db, "first", 300_000, "first billed", 300_000)
        configure_credit(self.db, 5_200_000, 1_000_000, self.expiry, "already reflects first debit")
        self.assertEqual(reserve(self.db, "last", "pilot", 200_000)["reserved_microeur"], 200_000)

    def test_no_reservation_without_eur_credit(self):
        db = self.db.with_name("unconfigured.sqlite")
        initialize(db, 100_000)
        with self.assertRaisesRegex(BudgetDenied, "eur_credit_required"):
            reserve(db, "pilot", "pilot", 100_000)

    def test_backup_keeps_open_reservation_and_refuses_overwrite(self):
        from tools.azure_budget_ledger import backup, status

        reserve(self.db, "first", "pilot", 100_000)
        copy = self.db.with_name("backup.sqlite")
        backup(self.db, copy)
        self.assertEqual(status(copy)["open_run"], ("first", 100_000, 110_000))
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            backup(self.db, copy)

import unittest
from tools.company_v3_financial_facts import build, reconcile


class FactsTest(unittest.TestCase):
    def test_bad_row_is_quarantined_and_reconciliation_detects_changed_values(self):
        good = dict(accn='0000000001-25-000001', end='2024-12-31', filed='2025-03-01',
                    form='10-K', val=100, fy=2024, fp='FY')
        bad = dict(good, end='2026-01-01')
        snapshot = dict(cik=1, facts={'us-gaap': {'Assets': {
            'description': 'Assets', 'units': {'USD': [good, bad]}}}})
        extracted = build(snapshot, 'issuer', '1', quarantine_invalid=True)
        self.assertEqual(len(extracted['facts']), 1)
        self.assertEqual(extracted['rejected_facts'][0]['source_pointer'], '/facts/us-gaap/Assets/units/USD/1')
        self.assertEqual(reconcile(snapshot, extracted)['quarantined_rows'], 1)
        extracted['facts'][0]['value'] = '101'
        with self.assertRaisesRegex(ValueError, 'reconciliation mismatch'):
            reconcile(snapshot, extracted)

    def test_ifrs_context_and_conflicting_dates_remain_explicit(self):
        row = dict(accn='0000000001-25-000001', start='2024-01-01', end='2024-12-31',
                   filed='2025-03-01', form='20-F', val=0)
        data = dict(cik=1, facts={'ifrs-full': {'Revenue': {
            'description': 'Revenue', 'units': {'EUR': [row]}}}})
        fact = build(data, 'issuer', '1')['facts'][0]
        self.assertEqual((fact['concept'], fact['currency'], fact['value']), ('ifrs-full:Revenue', 'EUR', '0'))
        row['filed'] = '2024-01-01'
        with self.assertRaises(ValueError):
            build(data, 'issuer', '1')

    def test_retains_filing_conflicts_and_negative_values(self):
        first = dict(accn='0000000001-25-000001', start='2024-01-01', end='2024-12-31',
                     filed='2025-03-01', form='10-K', val=-1)
        amendment = dict(first, val=-2, accn='0000000001-25-000002', form='10-K/A')
        data = dict(cik=1, facts={'us-gaap': {'NetIncomeLoss': {
            'description': 'Net income', 'units': {'USD': [first, first, amendment]}}}})
        rows = build(data, 'issuer', '0001')['facts']
        self.assertEqual({row['value'] for row in rows}, {'-1', '-2'})
        self.assertEqual(len(rows), 2)
        with self.assertRaises(ValueError):
            build(data, 'issuer', '2')

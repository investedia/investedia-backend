import unittest
from tools.company_v3_financial_facts import build


class FactsTest(unittest.TestCase):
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

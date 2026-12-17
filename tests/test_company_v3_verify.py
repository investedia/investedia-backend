import json
from pathlib import Path
from unittest.mock import patch
import unittest

from tools.company_v3_verify import check_unavailable


class SourceFallbackTest(unittest.TestCase):
    def test_submissions_prove_identity_without_certifying_financial_facts(self):
        company = {'company_id': 'issuer', 'cik': '0000000001', 'name': 'Fixture'}
        raw = json.dumps({'cik': '1', 'name': 'Fixture', 'filings': {
            'recent': {'filingDate': ['2017-01-01']}}}).encode()
        with patch('tools.company_v3_verify.official_snapshot', return_value=raw):
            result = check_unavailable(company, Path('.'), 'Fixture')
        self.assertEqual(result['status'], 'identity_checked_financial_source_unavailable')
        self.assertEqual(result['fact_count'], 0)
        self.assertEqual(result['last_filing_date'], '2017-01-01')
        with patch('tools.company_v3_verify.official_snapshot', return_value=b'{"cik":2,"name":"Other"}'):
            with self.assertRaisesRegex(ValueError, 'identity mismatch'):
                check_unavailable(company, Path('.'), 'Fixture')

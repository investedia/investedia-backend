import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from tools.company_v3_roster import roster


class RosterTest(unittest.TestCase):
    def test_primary_registry_join_preserves_distinct_issuer_identity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'b').mkdir()
            entity = {'id': 'CO:CIK0000000001', 'cik': '0000000001', 'name': 'Fixture'}
            asset = {'class': 'equity', 'primary': True, 'cik': entity['cik'], 'company': entity['id'],
                     'verify': {'method': 'sec-company-tickers'}, 'country': 'US'}
            registry = root / 'registry.json'
            registry.write_text(json.dumps({'companies': {entity['id']: entity}, 'assets': {'a': asset, 'b': asset}}))
            result = roster(root, 2, registry)
            self.assertEqual(len(result['companies']), 1)
            self.assertEqual(result['companies'][0]['company_id'], entity['id'])
            self.assertEqual(result['companies'][0]['financial_readiness'], 'official_source_check_required')
            asset['cik'] = '0000000002'
            registry.write_text(json.dumps({'companies': {entity['id']: entity}, 'assets': {'a': asset}}))
            self.assertEqual(roster(root, 2, registry)['companies'], [])

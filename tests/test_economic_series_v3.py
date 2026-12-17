import json
import unittest
from tools.economic_series_v3 import normalize, SERIES


class EconomicSeriesTest(unittest.TestCase):
    def test_distinguishes_zero_from_missing_and_requires_series_match(self):
        source = {'asof': 'fixture', 'source_url': 'https://example.test', 'license': 'fixture',
                  'indicators': {k: v[0] for k, v in SERIES.items()},
                  'countries': {'US': {'growth': [[2023, 0], [2024, None]], 'infl': [2024, 1]}}}
        report = normalize(json.dumps(source).encode())
        self.assertEqual(len(report['series']), 120)
        gdp, growth = report['series'][:2]
        self.assertTrue(gdp['missing_in_snapshot'])
        self.assertEqual([x['missing'] for x in growth['observations']], [False, True])
        self.assertEqual(report['series'][3]['redistribution_review'], 'licensing_hold')
        self.assertEqual(report['series'][3]['observations'], [])
        source['indicators']['growth'] = 'other-series'
        with self.assertRaises(ValueError):
            normalize(json.dumps(source).encode())

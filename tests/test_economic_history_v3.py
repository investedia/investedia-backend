import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.economic_history_v3 import build, rights_gate


SERIES = 'NE.EXP.GNFS.CD'
PREFIX = 'https://api.worldbank.org/v2/'


def cached(root, url, data, retrieved='2026-12-04'):
    raw = json.dumps(data).encode()
    key = sha256(url.encode()).hexdigest()
    (root / key).write_bytes(raw)
    (root / (key + '.json')).write_text(json.dumps({
        'url': url, 'sha256': sha256(raw).hexdigest(), 'retrieved_at': retrieved,
    }))
    return root / key


def licensing(root, source='World Bank and national statistical offices', licence='CC BY-4.0', frequency='Annual'):
    cached(root, PREFIX + f'sources/2/series/{SERIES}/metadata?format=json', {
        'source': [{'concept': [{'variable': [{'metatype': [
            {'id': 'License_Type', 'value': licence}, {'id': 'Source', 'value': source},
            {'id': 'Periodicity', 'value': frequency},
        ]}]}]}],
    })
    cached(root, PREFIX + f'indicator/{SERIES}?format=json', [{}, [
        {'id': SERIES, 'sourceOrganization': source},
    ]])


def observation(value=0, year='2000'):
    return {'indicator': {'id': SERIES}, 'country': {'id': 'US'}, 'date': year,
            'value': value, 'obs_status': 'P', 'decimal': 0}


class CachedHistoryTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        licensing(self.root)

    def source(self, rows, suffix='', retrieved='2026-12-04'):
        return cached(self.root, PREFIX + f'country/all/indicator/{SERIES}?format=json{suffix}',
                      [{'lastupdated': '2026-12-01'}, rows], retrieved)

    def test_hash_and_series_identity_protect_observations(self):
        path = self.source([observation()])
        result = build(self.root)
        self.assertEqual(result['observations'][0]['value'], 0)
        self.assertFalse(result['observations'][0]['missing'])
        path.write_bytes(path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            build(self.root)

    def test_missing_and_source_status_do_not_become_actual_or_revised_claims(self):
        self.source([observation(), observation(None, '2001')])
        rows = build(self.root)['observations']
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(row['missing'] for row in rows), 1)
        self.assertTrue(all(row['published_at'] is None and row['revised_at'] is None for row in rows))
        self.assertTrue(all(row['value_status'] == 'source_status_unspecified' for row in rows))
        self.assertTrue(all(row['source_observation_status'] == 'P' for row in rows))
        self.assertTrue(all(row['source_last_updated'] == '2026-12-01' for row in rows))
        self.assertTrue(all(row['currency'] == 'USD' for row in rows))

    def test_restricted_publisher_and_noncommercial_terms_fail_closed(self):
        self.source([observation()])
        for source in ['International Monetary Fund', 'OECD', 'International Energy Agency']:
            with self.subTest(source=source):
                licensing(self.root, source)
                self.assertEqual(build(self.root)['observations'], [])
        licensing(self.root, licence='CC BY-NC 4.0')
        self.assertEqual(build(self.root)['licensing'][SERIES]['status'], 'licensing_hold')

    def test_bad_series_identity_and_duplicate_country_period_fail(self):
        row = observation()
        row['indicator']['id'] = 'another-series'
        self.source([row])
        with self.assertRaisesRegex(ValueError, 'series identity'):
            build(self.root)
        self.source([observation(), observation()])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            build(self.root)

    def test_different_vintages_are_retained_without_claiming_revisions(self):
        self.source([observation(1)])
        self.source([observation(2)], suffix='&snapshot=2', retrieved='2026-12-05')
        rows = build(self.root)['observations']
        self.assertEqual({row['value'] for row in rows}, {1, 2})
        self.assertTrue(all(row['revised_at'] is None for row in rows))

    def test_nan_and_bool_are_not_valid_measurements(self):
        for value in [True, float('nan'), float('inf')]:
            with self.subTest(value=value):
                self.source([observation(value)])
                with self.assertRaisesRegex(ValueError, 'Invalid source observation'):
                    build(self.root)

    def test_absent_country_and_series_have_explicit_coverage_state(self):
        self.source([observation()])
        result = build(self.root, ['US', 'BE'])
        coverage = {(row['country'], row['series_id']): row for row in result['coverage']}
        self.assertEqual(coverage['US', SERIES]['status'], 'source_rows')
        self.assertEqual(coverage['BE', SERIES]['status'], 'source_unavailable')
        self.assertEqual(coverage['US', 'NY.GDP.MKTP.CD']['status'], 'licensing_hold')
        with self.assertRaisesRegex(ValueError, 'country scope'):
            build(self.root, ['US', 'US'])

    def test_annual_frequency_and_exact_period_are_checked(self):
        self.source([observation()])
        licensing(self.root, frequency='Quarterly')
        with self.assertRaisesRegex(ValueError, 'frequency'):
            build(self.root)
        licensing(self.root)
        for year in ['02000', '2000-01', '2000Q1']:
            with self.subTest(year=year):
                self.source([observation(year=year)])
                with self.assertRaisesRegex(ValueError, 'annual observation period'):
                    build(self.root)

    def test_rights_gate_binds_the_dataset_and_requires_owner_clearance(self):
        self.source([observation()])
        dataset = build(self.root, ['US'])
        gate = rights_gate(dataset)
        expected = sha256(json.dumps(dataset, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        self.assertEqual(gate['canonical_dataset_sha256'], expected)
        self.assertFalse(gate['publication_authorized'])
        exported = next(row for row in gate['series'] if row['series_id'] == SERIES)
        self.assertEqual(exported['publication_status'], 'rights_owner_review_required')
        self.assertEqual(len(exported['metadata_evidence']), 2)
        self.assertEqual(len(exported['data_evidence']), 1)
        self.assertEqual(exported['observations'], 1)
        self.assertTrue(all(row['publication_status'] != 'authorized' for row in gate['series']))

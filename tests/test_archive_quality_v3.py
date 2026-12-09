import json
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.archive_quality_v3 import audit, accuracy_signals, quantities, review_summary, write_review_csv


class ArchiveAuditTest(unittest.TestCase):
    def test_quantity_comparison_normalizes_scales_without_claiming_an_error(self):
        self.assertEqual(quantities('$5 billion and 30.0%'), quantities('$5000 million and 30 percent'))
        row = {'headline': 'Revenue reaches USD 5 billion', 'summary': 'Revenue reached USD 4 billion.'}
        signals = accuracy_signals(row)
        self.assertEqual(signals[0][:3], ('headline_summary_quantity_disagreement', 'important', 'source_verification'))
        self.assertIn('Different quantities may describe different facts', signals[0][-1])
        self.assertEqual(accuracy_signals({'headline': '$5 billion deal', 'summary': '$5000 million deal'}), [])
        self.assertEqual(accuracy_signals({'headline': 'EUR 5 billion deal', 'summary': 'USD 5 billion deal'}), [])
        self.assertEqual(quantities('EUR 1,2 billion'), {})
        self.assertEqual(quantities('EUR 1,200 million'), {'EUR': ['1200000000']})
        self.assertEqual(quantities('$440 mn'), quantities('$440 million'))
        self.assertEqual(quantities('$400 Mln'), quantities('$400 million'))
        self.assertEqual(quantities('$4.6mil'), quantities('$4.6 million'))
        self.assertEqual(quantities('$1.4 bln'), quantities('$1.4 billion'))
        self.assertEqual(accuracy_signals({'headline': 'Production falls 5%', 'summary': 'Production falls 4.8 percent.'}), [])
        self.assertEqual(accuracy_signals({'headline': 'Deal worth $6 billion', 'summary': 'Deal worth $6.2 billion.'}), [])
        self.assertEqual(accuracy_signals({'headline': '$269 million profit', 'summary': 'A$352 million profit'}), [])

    def test_timestamp_equivalence_and_saved_attribution_conflicts(self):
        row = {'published_at': '2024-01-01T10:00:00Z',
               'backfill_provenance': {'original_published_at': '2024-01-01T11:00:00+01:00'},
               'source': {'url': 'https://example.test/a'}, 'sources': [{'url': 'https://example.test/a'}]}
        self.assertEqual(accuracy_signals(row), [])
        row['published_at'] = '2024-01-01T12:00:00Z'
        row['sources'] = [{'url': 'https://example.test/b'}]
        self.assertEqual([x[0] for x in accuracy_signals(row)], [
            'original_publication_timestamp_disagreement', 'primary_source_absent_from_source_list'])

    def test_explicit_entity_link_and_coordinate_conflicts(self):
        row = {'entities': [{'kind': 'company', 'ticker': 'ABC', 'asset': {'px': 'XYZ', 'c': 'equity'}}],
               'location': {'lat': 91, 'lon': 0}}
        self.assertEqual([x[0] for x in accuracy_signals(row)], [
            'invalid_location_coordinates', 'company_ticker_link_disagreement'])
        row['entities'][0]['asset']['site'] = 'ABC'
        row['location']['lat'] = 0
        self.assertEqual(accuracy_signals(row), [])
        self.assertEqual(accuracy_signals({'entities': [
            {'kind': 'company', 'ticker': 'BRK.B', 'asset': {'px': 'BRK-B', 'c': 'equity'}},
            {'kind': 'company', 'ticker': 'CAD=X', 'asset': {'px': 'USDCAD', 'c': 'fx'}}]}), [])

    def test_duplicates_are_proposals_and_holds_take_precedence(self):
        source = {'name': 'Fixture', 'url': 'https://example.test/a'}
        first = {'id': 'a', 'headline': 'Rates, held', 'published_at': '2024-01-01', 'source': source}
        second = dict(first, id='b', headline='Rates held', source=None, license_hold=True)
        with TemporaryDirectory() as root:
            path = Path(root) / '2024-01-01.json'
            blob = json.dumps({'a': first, 'b': second})
            path.write_text(blob, encoding='utf-8')
            result = audit(Path(root))
            self.assertEqual(path.read_text(encoding='utf-8'), blob)
        self.assertEqual(result['lanes'], {'screened_unverified': 1, 'licensing_hold': 1})
        self.assertEqual(result['findings'][0]['related_id'], 'a')
        self.assertEqual(result['findings'][0]['severity'], 'critical')
        self.assertEqual(result['findings'][0]['peer_source'], source)

    def test_review_exports_keep_original_queue_and_escape_spreadsheet_formulas(self):
        row = {'id': 'a', 'headline': '=untrusted', 'published_at': '2024-01-01'}
        with TemporaryDirectory() as root:
            directory = Path(root)
            (directory / '2024-01-01.json').write_text(json.dumps({'a': row}), encoding='utf-8')
            first = audit(directory)
            second = audit(directory)
            self.assertEqual(first, second)
            self.assertEqual(review_summary(first)['queues']['original']['candidates'], 1)
            export = directory / 'review.csv'
            write_review_csv(first, export)
            with export.open(encoding='utf-8', newline='') as handle:
                cells = list(csv.DictReader(handle))
            self.assertEqual(cells[0]['headline'], "'=untrusted")
            self.assertEqual(json.loads(cells[0]['evidence_json'])['headline'], '=untrusted')

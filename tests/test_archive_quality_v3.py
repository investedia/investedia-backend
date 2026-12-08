import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.archive_quality_v3 import audit


class ArchiveAuditTest(unittest.TestCase):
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

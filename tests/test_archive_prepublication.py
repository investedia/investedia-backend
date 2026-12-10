import importlib.util
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools.archive_prepublication import review_article, review_draft, require_article, PublicationBlocked


class PublicationGuardTest(unittest.TestCase):
    def article(self):
        return {'id': 'fixture-a', 'headline': 'Test-only sourced article', 'summary': 'A test-only summary.',
                'published_at': '2024-01-01T10:00:00Z',
                'source': {'name': 'Fixture', 'url': 'https://example.invalid/report'}}

    def test_demonstrated_proxy_attribution_and_corrupted_headline_are_blocked(self):
        row = self.article()
        row['source']['url'] = '/1794877813690/4/publisher_proxy'
        row['headline'] = '\ufffd\ufffd\ufffd title'
        result = review_article(row)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual({issue['rule'] for issue in result['issues']}, {'corrupt_headline_encoding', 'invalid_primary_source'})
        with self.assertRaises(PublicationBlocked):
            require_article(row)

    def test_existing_identity_and_date_are_protected_without_mutating_the_article(self):
        original = self.article()
        candidate = dict(original, id='other', published_at='2024-01-02T10:00:00Z')
        before = json.dumps(candidate)
        result = review_article(candidate, original)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual({issue['field'] for issue in result['issues']}, {'id', 'published_at'})
        self.assertEqual(json.dumps(candidate), before)
        self.assertFalse(result['publication_authorized'])

    def test_cited_magnitude_is_checked_beyond_numerical_token_membership(self):
        record = {'headline_seed': 'Test-only revenue', 'facts': [{'id': 'F1', 'text': 'Revenue was 5 million USD.'}]}
        draft = {'headline': 'Test-only revenue', 'paragraphs': [{'text': 'Revenue was USD 5 billion.', 'facts': ['F1']}]}
        result = review_draft(record, draft)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['issues'][0]['rule'], 'quantity_not_in_cited_evidence')
        self.assertEqual(result['issues'][0]['evidence']['cited_values'], ['5000000'])

    def test_rounding_scales_and_rate_change_units_preserve_valid_claims(self):
        record = {'facts': [{'id': 'F1', 'text': 'Revenue was 6.2 billion USD. The rate rose 50 basis points.'}]}
        draft = {'headline': 'Test-only revenue USD 6 billion', 'paragraphs': [
            {'text': 'Revenue was USD 6200 million. The rate rose 0.5 percentage points.', 'facts': ['F1']}]}
        self.assertEqual(review_draft(record, draft)['status'], 'passes_machine_checks')

    def test_currency_and_period_ambiguity_go_to_source_verification(self):
        record = {'facts': [{'id': 'F1', 'text': 'Revenue was 6 billion USD.'}]}
        draft = {'headline': 'Test-only revenue', 'paragraphs': [{'text': 'Revenue was $6 billion.', 'facts': ['F1']}]}
        self.assertEqual(review_draft(record, draft)['status'], 'requires_source_verification')
        row = self.article()
        row['headline'] = 'Test-only revenue USD 5 billion'
        row['summary'] = 'Test-only revenue USD 4 billion'
        self.assertEqual(require_article(row)['status'], 'requires_source_verification')

    def test_malformed_citations_cannot_pass_the_quantity_check(self):
        record = {'facts': [{'id': 'F1', 'text': 'Revenue was 5 million USD.'}]}
        draft = {'headline': 'Test-only revenue', 'paragraphs': [{'text': 'Revenue was USD 5 million.', 'facts': ['unknown']}]}
        self.assertEqual(review_draft(record, draft)['status'], 'blocked')

    def test_normal_backfill_provenance_entry_point_applies_the_guard(self):
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('guarded_backfill_fixture', root / 'tools/gdelt-backfill.py')
        backfill = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backfill)
        from datetime import datetime, timezone
        row = self.article()
        row['headline'] = '\ufffd\ufffd\ufffd title'
        original = {'title': row['headline'], 'published': row['published_at'], 'url': row['source']['url']}
        with self.assertRaises(backfill.publication_guard.PublicationBlocked):
            backfill.provenance(row, original, datetime(2024, 1, 2, tzinfo=timezone.utc))

    def test_publisher_intake_rejects_corrupted_title_before_model_selection(self):
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('guarded_page_fixture', root / 'tools/gdelt-backfill.py')
        backfill = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backfill)
        from datetime import datetime, timezone
        row = {'url': 'https://example.invalid/report', 'domain': 'example.invalid', 'title': 'Test-only headline',
               'gdelt_seen': '2026-09-02T12:00:00Z', 'feed_region': 'east_africa',
               'gdelt_region': 'east_africa', 'gdelt_country': 'KE'}
        page = (root / 'tests/fixtures/gdelt-backfill/publisher-page.html').read_text(encoding='utf-8')
        with patch.object(backfill, 'clean_title', return_value='\ufffd\ufffd\ufffd broken headline'):
            candidate, reason = backfill.enrich_page(row, page, datetime(2026, 9, 1, tzinfo=timezone.utc),
                                                    datetime(2026, 9, 4, tzinfo=timezone.utc))
        self.assertIsNone(candidate)
        self.assertEqual(reason, 'archive_publication_blocked:corrupt_headline_encoding')

    def test_generation_quarantines_only_the_bad_article_and_keeps_later_candidates(self):
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('guarded_batch_fixture', root / 'tools/gdelt-backfill.py')
        backfill = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backfill)
        from datetime import datetime, timezone
        when = datetime(2024, 1, 2, tzinfo=timezone.utc)
        originals, articles = [], []
        for suffix, title in [('bad', '\ufffd\ufffd\ufffd title'), ('good', 'Test-only sourced article')]:
            address = 'https://example.invalid/' + suffix
            originals.append({'url': address, 'title': title, 'published': '2024-01-01T10:00:00Z',
                              'desc': 'Test-only source description', 'gdelt_seen': '2024-01-01T12:00:00Z',
                              'gdelt_region': 'east_africa', 'gdelt_country': 'KE'})
            row = self.article()
            row.update(id=backfill.sid(address), headline=title, source={'name': 'Fixture', 'url': address})
            articles.append(row)
        def pick(*args, **kwargs):
            backfill.robot.status['gemini_ok'] = True
            return articles
        fetcher = SimpleNamespace(enrich=lambda row, start, end: (row, None))
        budget = SimpleNamespace(limit=2, calls=0, context={}, failed={})
        with patch.object(backfill.robot, 'pick_stories', side_effect=pick):
            output, sent, rejected, judged = backfill.generate(originals, when, when, when, ({}, {}, {}),
                budget, fetcher, batch_size=2, photos=False, workers=1)
        self.assertEqual([row['id'] for row in output], [articles[1]['id']], dict(rejected))
        self.assertEqual(rejected['archive_publication_blocked:corrupt_headline_encoding'], 1)

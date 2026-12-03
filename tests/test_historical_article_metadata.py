import json
from pathlib import Path
import tempfile
import unittest

from tools.historical_article_metadata import build, save
from tools.review_gdelt_pilot import measure


class HistoricalArticleMetadataTests(unittest.TestCase):
    def test_existing_event_assets_and_duplicate_candidates_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "index"
            save(archive / "meta.json", {"pages": 1, "total": 2})
            common = {"h": "Example Holdings released its annual earnings", "t": "2018-08-03T11:00:00Z",
                      "c": "companies", "n": "Belgium", "g": "eu", "s": "Example News"}
            save(archive / "page-1.json", [dict(common, id="a"), dict(common, id="b")])
            save(root / "registry.json", {"assets": {"EQ:EX": {"class": "stock", "company": "CO:EX"}},
                                          "companies": {"CO:EX": {"name": "Example Holdings"}}})
            save(root / "events/day.json", {"events": [{"id": "a", "cluster": "first", "fam": "results",
                                                         "assets": [{"id": "EQ:EX"}, {"k": "sector", "n": "Banking"}],
                                                         "url": "https://example.test/announcement"}]})
            save(root / "terms.json", [{"id": "earnings", "label": "Earnings"}])
            reviewed = root / "reviewed"
            event = {"event_id": "reviewed-event", "title": "Reviewed event", "date": "2018-08-03",
                     "type": "earnings", "verified_by": "editor", "verified_at": "2018-08-04",
                     "sources": [{"name": "Primary", "url": "https://example.test/filing", "primary": True}]}
            save(reviewed / "events.json", [event])
            save(reviewed / "article_event.json", [
                {"article_id": "a", "event_id": "reviewed-event", "confidence": 1}])
            save(reviewed / "event_reaction.json", [{"event_id": "reviewed-event", "source": "unlicensed"}])
            output = root / "output"
            with self.assertRaisesRegex(ValueError, "distribution rights"):
                build(archive, root / "registry.json", root / "events", output, root / "terms.json", reviewed)
            self.assertFalse(output.exists())
            (reviewed / "event_reaction.json").unlink()
            result = build(archive, root / "registry.json", root / "events", output, root / "terms.json", reviewed)
            pages = json.loads((output / result["months"][0]["metadata"]).read_bytes())["pages"]
            rows = json.loads((output / pages[0]).read_bytes())
            terms = json.loads((output / result["term_coverage"]).read_bytes())
            term_coverage = json.loads((output / terms["earnings"]).read_bytes())
            self.assertEqual(term_coverage["months"], [["2018-08", 2, 2]])
            self.assertEqual(result["articles"], 2)
            self.assertEqual(result["registry_asset_linked_articles"], 1)
            self.assertEqual(result["candidate_headline_groups"], 1)
            self.assertEqual(rows[0]["companies"], ["CO:EX"])
            self.assertEqual(rows[0]["taxonomy"]["section"], "companies")
            self.assertIsNone(rows[0]["taxonomy"]["legacy_event_type"])
            self.assertEqual(rows[0]["taxonomy"]["glossary_candidates"], ["earnings"])
            self.assertEqual(rows[0]["industries"], ["Banking"])
            self.assertEqual(rows[0]["term_candidates"], ["earnings"])
            self.assertEqual(rows[1]["entity_candidates"], ["CO:EX"])
            self.assertEqual(rows[0]["events"], [{"event_id": "reviewed-event", "confidence": 1}])
            event_index = json.loads((output / result["verified_events"]).read_bytes())
            self.assertEqual(event_index[0]["record"], "events/reviewed-event.json")
            self.assertNotIn("reactions", event_index[0])

    def test_registry_stamped_library_asset_keeps_its_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save(root / "index/meta.json", {"pages": 1, "total": 1})
            save(root / "index/page-1.json", [{"id": "article", "h": "Company update",
                 "t": "2018-08-03T11:00:00Z", "c": "companies"}])
            save(root / "registry.json", {"assets": {"EQ:EX": {"class": "equity"}}, "companies": {}})
            save(root / "library/n-example.json", {"id": "article", "entities": [
                {"asset": {"id": "EQ:EX"}}, {"asset": {"id": "UNKNOWN"}}]})
            output = root / "export"
            result = build(root / "index", root / "registry.json", root / "events", output,
                           library=root / "library")
            pages = json.loads((output / result["months"][0]["metadata"]).read_bytes())["pages"]
            row = json.loads((output / pages[0]).read_bytes())[0]
            self.assertEqual(row["archive_asset_ids"], ["EQ:EX"])
            self.assertEqual(row["taxonomy"]["asset_classes"], ["equities"])
            self.assertEqual(result["registry_asset_linked_articles"], 1)

    def test_review_excludes_duplicates_and_cost_requires_complete_usage(self):
        articles = [{"id": key, "source": {"url": "https://example.test/" + key}} for key in ("a", "b")]
        reviews = {key: {"source_quality": "primary", "factual": True, "evidence": "original filing"}
                   for key in ("a", "b")}
        report = {"state": "dry_run_complete", "new_articles": 2, "cost_usd": 0.02,
                  "gemini_usage_reported": {"input_tokens": 1000}}
        result = measure(report, articles, reviews, {"b"})
        self.assertEqual(result["accepted"], 1)
        self.assertEqual(result["duplicate_rate"], 0.5)
        self.assertEqual(result["reported_usd_per_accepted"], 0.02)
        report["azure_unreconciled_usd"] = 0.01
        self.assertIsNone(measure(report, articles, reviews, {"b"})["reported_usd_per_accepted"])

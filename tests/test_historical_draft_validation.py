import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from historical_draft_validation import compare_models, draft_packet, draft_response_format, prepare_evidence, render_drafts


class HistoricalDraftValidationTest(unittest.TestCase):
    def setUp(self):
        path = ROOT / "data/coverage/historical-evidence-v1.json"
        self.packet = json.loads(path.read_text())
        self.evidence = prepare_evidence(self.packet)
        self.headlines = dict(zip(self.evidence, (
            "Brazil’s Selic target during an easing cycle",
            "The Selic target in the pandemic era",
        ), strict=True))

    def test_body_preserves_values_and_turning_point(self):
        drafts, errors = render_drafts(self.headlines, self.evidence)
        self.assertEqual(errors, [])
        self.assertIn("from 9.03% to 3.66%", drafts[0]["paragraphs"][1])
        self.assertIn("3.45% in 2017", drafts[0]["paragraphs"][1])
        self.assertIn("from 6% to 2%", drafts[1]["paragraphs"][0])
        self.assertNotIn("initial cut", " ".join(drafts[1]["paragraphs"]))
        self.assertTrue(all(d["editorial_status"] == "awaiting_review" for d in drafts))

    def test_malformed_and_unsupported_headlines_fall_back(self):
        for response in ([{"headline": "Old schema"}], {"unknown": "wrong event"}, None):
            with self.subTest(response=response):
                drafts, errors = render_drafts(response, self.evidence)
                self.assertEqual(len(drafts), 2)
                self.assertTrue(errors)
                self.assertTrue(all(d["headline_source"] == "fallback" for d in drafts))
        malformed = {event: "Brazil made its initial cut to support growth" for event in self.evidence}
        drafts, errors = render_drafts(malformed, self.evidence)
        self.assertEqual(len(drafts), 2)
        self.assertTrue(all(d["headline_source"] == "fallback" for d in drafts))

    def test_archive_title_blocks_overlap_even_when_model_renames(self):
        existing = [next(iter(self.evidence.values()))["fallback_headline"]]
        drafts, errors = render_drafts(self.headlines, self.evidence, existing)
        self.assertEqual(len(drafts), 1)
        self.assertIn("overlaps archive", errors[0])

    def test_multicategory_intake_units_and_date_precision(self):
        ref = {"source": "Fixture", "url": "https://example.com/data", "rights": {"reuse": "approved"}}
        cases = [
            ("inflation", "percent", "year", {"2020": 2, "2019": 1}, {}, "rose 1 percentage points"),
            ("gdp", "percent", "year", {"2019": 1, "2020": -2}, {}, "fell 3 percentage points"),
            ("currency", "currency-per-currency", "observation-day",
             {"2020-03-20": 18, "2020-03-23": 19}, {"quote": "MXN per USD"}, "rose 1 MXN per USD"),
            ("commodity", "usd-per-barrel", "observation-day",
             {"2020-03-20": 30, "2020-03-23": 29}, {}, "fell 1 USD per barrel"),
            ("commodity", "usd-per-tonne", "year", {"2019": 6000, "2020": 6200}, {}, "rose 200 USD per tonne"),
            ("earnings", "million-usd", "period-end", {"2020-03-31": 20}, {},
             "For the period ending 31 March 2020"),
            ("monetary-policy", "basis-points", "effective-day", {"2020-03-20": 50}, {},
             "Effective 20 March 2020"),
        ]
        for category, unit, precision, values, fields, expected in cases:
            with self.subTest(category=category):
                series = {**ref, "status": "verified-data", "measure": category, "precision": precision,
                          "unit": unit, "values": values, **fields}
                row = {"event_id": category, "category": category, "archive_reviewed": True, "series": [series]}
                result = prepare_evidence({"articles": [row]})[category]
                self.assertIn(expected, " ".join(result["claims"].values()))
                with self.assertRaisesRegex(ValueError, "conflicting observations"):
                    prepare_evidence({"articles": [{**row, "series": [series, series]}]})

    def test_event_claims_require_primary_verification(self):
        fact = {"kind": "event-fact", "status": "verified-primary", "date": "2020-03-20",
                "statement": "The notice took effect.", "verified_by": "Reviewer",
                "source": "Fixture", "url": "https://example.com/notice", "rights": {"reuse": "approved"}}
        for category in ("economic-event", "geopolitical-event"):
            row = {"event_id": category, "category": category, "archive_reviewed": True, "verified_claims": [fact]}
            self.assertIn("20 March 2020", prepare_evidence({"articles": [row]})[category]["claims"]["event-1"])
            with self.assertRaisesRegex(ValueError, "verified primary"):
                prepare_evidence({"articles": [{**row, "verified_claims": [{**fact, "status": "pending"}]}]})

    def test_strict_schema_has_one_string_per_event(self):
        schema = draft_response_format(self.evidence)["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertEqual(schema["schema"]["properties"], {key: {"type": "string"} for key in self.evidence})
        self.assertFalse(schema["schema"]["additionalProperties"])
        drafts, errors = draft_packet(lambda prompt: self.headlines, self.evidence)
        self.assertEqual(len(drafts), 2)
        self.assertEqual(errors, [])

    def test_compare_models_share_identical_prompt(self):
        calls = []

        def editor(prompt):
            calls.append(prompt)
            return self.headlines

        results = compare_models({"gpt-4.1-nano": editor, "gpt-4.1-mini": editor}, self.evidence)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertTrue(all(result["passed_validation"] == 2 for result in results.values()))
        self.assertTrue(all(result["accepted_articles"] == 0 for result in results.values()))

    def test_invalid_source_dates_and_duplicate_events(self):
        self.packet["articles"].append(self.packet["articles"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate event"):
            prepare_evidence(self.packet)
        self.packet["articles"].pop()
        self.packet["articles"][0]["selic_target_percent"]["effective_date_observations"]["2018-02-31"] = 1
        with self.assertRaises(ValueError):
            prepare_evidence(self.packet)


if __name__ == "__main__":
    unittest.main()

import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from historical_draft_validation import compare_models, draft_packet, draft_response_format, prepare_evidence, validate_drafts


class HistoricalDraftValidationTest(unittest.TestCase):
    def setUp(self):
        path = ROOT / "data/coverage/historical-evidence-v1.json"
        self.packet = json.loads(path.read_text())
        self.evidence = prepare_evidence(self.packet)
        self.drafts = [
            {"event_id": event_id, "headline": headline,
             "paragraphs": [{"claim_ids": row["required_order"]}]}
            for (event_id, row), headline in zip(self.evidence.items(), (
                "Brazil’s Selic target during an easing cycle",
                "The Selic target in the pandemic era",
            ), strict=True)
        ]

    def test_correct_direction_and_amount_rendered_from_source(self):
        drafts, errors = validate_drafts(self.drafts, self.evidence)
        self.assertEqual(errors, [])
        self.assertIn("rose 0.21 percentage points, from 3.45% to 3.66%", drafts[0]["paragraphs"][0])
        self.assertIn("fell 1.5 percentage points, from 6% to 4.5%", drafts[1]["paragraphs"][0])
        self.assertTrue(all(d["editorial_status"] == "awaiting_review" for d in drafts))

    def test_wrong_order_and_unsupported_headline(self):
        self.drafts[0]["paragraphs"][0]["claim_ids"] = list(reversed(self.drafts[0]["paragraphs"][0]["claim_ids"]))
        self.drafts[1]["headline"] = "Brazil made its initial cut to support growth"
        drafts, errors = validate_drafts(self.drafts, self.evidence)
        self.assertEqual(drafts, [])
        self.assertIn("in this order", errors[0])
        self.assertIn("policy motives", errors[1])

    def test_duplicate_and_unsupported_context(self):
        bad = copy.deepcopy(self.drafts)
        bad[1]["paragraphs"][0]["context_id"] = "The pandemic caused the cut"
        _, archive_errors = validate_drafts(bad, self.evidence, [bad[0]["headline"]])
        self.assertTrue(any("duplicates" in e for e in archive_errors))
        _, errors = validate_drafts([*bad, bad[0]], self.evidence)
        self.assertTrue(any("duplicate event" in e for e in errors))
        self.assertTrue(any("approved context_id" in e for e in errors))

    def test_revision_requests_only_pending_events(self):
        bad = copy.deepcopy(self.drafts)
        bad[1]["headline"] = "Brazil cut rates in response to the pandemic"
        calls = []

        def editor(prompt):
            calls.append(prompt)
            return bad if len(calls) == 1 else [self.drafts[1]]

        drafts, errors = draft_packet(editor, self.evidence)
        self.assertEqual(len(calls), 2)
        self.assertIn("Revise only these event IDs: br-copom-easing-2019-2020", calls[-1])
        self.assertIn("policy motives", calls[-1])
        self.assertEqual(len(drafts), 2)
        self.assertEqual(errors[-1], [])

    def test_multicategory_intake_units_and_date_precision(self):
        ref = {"source": "Fixture", "url": "https://example.com/data", "rights": {"reuse": "approved"}}
        cases = [
            ("inflation", "percent", "year", {"2020": 2, "2019": 1}, {}, "rose 1 percentage points"),
            ("gdp", "percent", "year", {"2019": 1, "2020": -2}, {}, "fell 3 percentage points"),
            ("currency", "currency-per-currency", "observation-day",
             {"2020-03-20": 18, "2020-03-23": 19}, {"quote": "MXN per USD"}, "rose 1 MXN per USD"),
            ("commodity", "usd-per-barrel", "observation-day",
             {"2020-03-20": 30, "2020-03-23": 29}, {}, "fell 1 USD per barrel"),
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

    def test_strict_wrapper_and_null_context(self):
        for draft in self.drafts:
            draft["paragraphs"][0]["context_id"] = None
        schema = draft_response_format(self.evidence)["json_schema"]
        self.assertTrue(schema["strict"])
        paragraph = schema["schema"]["properties"]["drafts"]["items"]["properties"]["paragraphs"]["items"]
        self.assertEqual(paragraph["properties"]["context_id"]["type"], ["string", "null"])
        self.assertFalse(paragraph["additionalProperties"])
        drafts, errors = draft_packet(lambda prompt: {"drafts": self.drafts}, self.evidence)
        self.assertEqual(len(drafts), 2)
        self.assertEqual(errors, [[]])

    def test_compare_models_share_identical_prompt(self):
        calls = []

        def editor(prompt):
            calls.append(prompt)
            return self.drafts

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

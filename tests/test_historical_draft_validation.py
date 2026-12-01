import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from historical_draft_validation import compare_models, draft_packet, prepare_evidence, validate_drafts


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

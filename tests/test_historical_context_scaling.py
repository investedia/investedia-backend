from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from test_historical_context import REF, article, observation, prepare_package
from historical_context import changes_since, checked_claims, proposal, selection_prompt
from historical_context_cost_audit import compact_prompt, tokenized_projection
from historical_context_editorial import editor_context, investor_context
from historical_context_project_research import evidence_queue
from historical_context_sources import fact


class ScalingReviewTest(unittest.TestCase):
    def test_baseline_delta_ignores_envelope_changes_and_retains_withdrawals(self):
        def review(key):
            row = article(id=key)
            package = prepare_package(row, [observation()])
            return {"package": package, "proposal": proposal(package, [], "deterministic_preview")}

        same, removed, revised, new = map(review, ["same", "removed", "revised", "new"])
        changed = deepcopy(revised)
        changed["package"]["article_sha256"] = "new article revision"
        repackaged = deepcopy(same)
        repackaged["package"]["package_sha256"] = "new envelope"
        with tempfile.TemporaryDirectory() as temp:
            paths = [Path(temp) / name for name in ("before.jsonl", "after.jsonl")]
            for path, rows in zip(paths, [[same, removed, revised], [repackaged, changed, new]]):
                path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            delta = list(changes_since(*paths))
        self.assertEqual([(r["operation"], r.get("article_id") or r["package"]["article"]["id"]) for r in delta],
                         [("upsert", "revised"), ("upsert", "new"), ("remove", "removed")])

    def test_bis_quarter_cutoff_rejects_late_months_inside_quarter(self):
        credit = article(draft_id="bis-corporate-credit-GB-2020-09", date="2020-09-30",
                         date_precision="month", event_type="corporate-credit-fall",
                         headline="Corporate credit fell to 12% of GDP in Q3 2020")
        before, inside = observation("2020-06"), observation("2020-08")
        package = prepare_package(credit, [before, inside])
        self.assertEqual(package["article_period"], "2020-Q3")
        self.assertEqual(package["evidence"], [before])
        forged = {**package, "evidence": [inside]}
        with self.assertRaisesRegex(ValueError, "cutoff"):
            checked_claims(forged, {"claim_ids": [inside["id"]]})

    def test_conditional_review_drops_redundant_link_claim_and_zero_month_tail(self):
        pivot = article()
        item = fact("event", {"country:GB"}, "policy-decision", "2020-11-03", REF,
                    label="policy decision", text="The published rate was 9%.",
                    article_id="peer", family="central-bank-meeting")
        package = prepare_package(pivot, [item])
        self.assertEqual(investor_context(pivot, package), [item["id"]])
        self.assertEqual(investor_context(pivot, package, [{"id": "peer"}]), [])
        revised = {**pivot, "context": {"text": "The last change came in May. The rate then stayed at 9.5% for the remaining 0 months shown.",
                                        "evidence": "BIS"}}
        self.assertEqual(editor_context(revised), {"text": "The last change came in May.", "evidence": "BIS"})
        self.assertIn("0 months", revised["context"]["text"])

    def test_compact_forecast_preserves_every_evidence_field_and_live_guards(self):
        package = prepare_package(article(), [observation("2019", "2.33"), observation("2020", "1.25")])
        original = selection_prompt(package)
        compact = compact_prompt(original)
        self.assertLessEqual(len(compact.encode()), len(original.encode()))
        a = json.loads(original.split("Data: ", 1)[1])
        b = json.loads(compact.split("Data: ", 1)[1])
        if "fields" in b:
            fields = b.pop("fields")
            b["evidence"] = [dict(zip(fields, row)) for row in b["evidence"]]
        self.assertEqual(a, b)
        report = tokenized_projection([package], lambda value: len(value.encode()) // 4, eligible_count=39019)
        self.assertFalse(report["live_meter_verified"])
        self.assertFalse(report["runtime_reservation_changed"])
        self.assertGreater(report["scenarios"][0]["current_reservation_projection_usd"],
                           report["scenarios"][0]["all_get_second_pass_usd"])


class ProjectResearchTest(unittest.TestCase):
    def test_research_checks_identity_disclosure_and_receipt_hash(self):
        item = {"id": "anchor", "url": "https://example.test/anchor", "date": "2012-01-02",
                "project_ids": ["project:wb:P123456"], "countries": ["TZ"]}
        doc = {"projectid": "P123456", "docty": "Financing Agreement", "docdt": "2011-06-05T00:00:00Z",
               "disclosure_date": "2011-07-07T00:00:00Z",
               "url": "http://documents.worldbank.org/curated/en/1/pdf/P123456.pdf"}
        payload = {"total": 4, "os": 0, "rows": 4, "documents": {
            "prior": {**doc, "id": "prior"},
            "late": {**doc, "id": "late", "disclosure_date": "2012-07-07T00:00:00Z"},
            "other": {**doc, "id": "other", "projectid": "P654321"},
            "wrong-file": {**doc, "id": "wrong-file",
                           "url": "http://documents.worldbank.org/curated/en/1/pdf/P654321.pdf"}}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            content = json.dumps(payload).encode()
            (root / "response.json").write_bytes(content)
            receipts = {"response.json": {"url": "https://search.worldbank.org/api/v2/wds?projectid=P123456",
                                          "sha256": sha256(content).hexdigest(),
                                          "fetched_at": "2026-12-10", "target_project_ids": ["P123456"]}}
            leads, stats = evidence_queue([item], receipts, root)
            self.assertEqual([r["timing"] for r in leads], ["prior_public_document", "earlier_document_later_disclosure"])
            self.assertTrue(all(r["status"] == "needs_source_and_rights_review" for r in leads))
            self.assertEqual(stats["unmatched_documents"], 1)
            self.assertEqual(stats["conflicting_filename_project_id"], 1)
            (root / "response.json").write_bytes(content + b"\n")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                evidence_queue([item], receipts, root)


if __name__ == "__main__":
    unittest.main()

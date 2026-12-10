import copy
import unittest

from test_historical_context import article, prepare_package
from historical_context import proposal
from historical_context_editorial import EditorialArchive
from historical_context_sources import fact, source
from historical_context_timing import classify_timing, policy_review_holds, time_review_candidates


def company_fact(stamp, released, value, *, rights="SEC filing numerical facts"):
    ref = source("Issuer filing", "https://www.sec.gov/filing", "Issuer via EDGAR", rights,
                 retrieved_at="2026-12-10", locator="Consolidated cash flow statement",
                 verified_by="Research", review_reference="reviewed dated filing")
    return fact("company", {"company:cik123"}, "operating-cash-flow", stamp, ref,
                label="issuer operating cash flow", value=value, unit="USD", available_on=released)


class HistoricalTimeReviewTest(unittest.TestCase):
    def test_strict_dates_distinguish_public_at_time_later_development_and_later_disclosure(self):
        periods = [
            ("2019", "2020-03-01", "known_at_time"),
            ("2022", "2023-02-01", "later_development"),
            ("2020", "2022-01-01", "later_disclosure"),
            ("2020", "2021-06-15", None),
            ("2020", None, None),
        ]
        for observed, released, expected in periods:
            with self.subTest(observed=observed, released=released):
                self.assertEqual(classify_timing("2021-06-15", company_fact(observed, released, "1")), expected)
        self.assertIsNone(classify_timing("2021-Q2", company_fact("2021-03", "2021-06-01", "1")))
        self.assertIsNone(classify_timing("2021-Q2", company_fact("2021-06", "2021-07-14", "1")))

    def test_only_exact_reviewed_and_cleared_candidates_enter_dated_lanes(self):
        anchor = article(event_type="earnings", category="companies", companies=["cik123"])
        prior = company_fact("2019", "2020-03-01", "40")
        later = company_fact("2022", "2023-02-01", "50")
        held = company_fact("2023", "2024-02-01", "60", rights="hold")
        unknown = company_fact("2020", None, "20")
        package = prepare_package(anchor, [prior, unknown])
        claims, cited = time_review_candidates(anchor, package, [], [later, held], lambda _: False)
        self.assertEqual({row["timing"] for row in claims}, {"known_at_time", "later_development"})
        self.assertEqual({item["id"] for item in cited}, {prior["id"], later["id"]})
        no_binding = {**package, "evidence": [later]}
        self.assertEqual(time_review_candidates(anchor, no_binding, [], [], lambda _: False), ([], []))
        forged = copy.deepcopy(later)
        forged["statement"] = "The issuer reported 100 USD."
        with self.assertRaisesRegex(ValueError, "digest"):
            time_review_candidates(anchor, package, [], [forged], lambda _: False)

    def test_policy_holds_preserve_original_identifiers_and_withhold_bis_decision_prose(self):
        keep_id, hold_id, extra_id = "h0000000001", "h0000000002", "h0000000003"
        holds = policy_review_holds({
            "rows": [{"id": keep_id, "decision": "keep"},
                     {"id": hold_id, "decision": "withdraw (owner approval needed)"}],
            "also_withdraw_outside_list": [{"id": extra_id}],
        })
        self.assertEqual(holds, {hold_id, extra_id})
        source_refs = [{"name": "BIS", "url": "https://data.bis.org/topics/CBPOL/BIS,WS_CBPOL,1.0/D.GB"}]
        row = article(id=hold_id, headline="The bank raised rates (June 2021)", body=["Original."],
                      sources=source_refs, context={"text": "BIS month-end showed a prior cut."})
        peer = {**row, "id": keep_id, "draft_id": "another", "date": "2021-07-14"}
        package = prepare_package(row, [])
        archive = EditorialArchive([row, peer], policy_holds=holds)
        comparison = archive.preview(row, package, proposal(package, [], "deterministic_preview"))
        self.assertEqual(comparison["before"]["context"], row["context"])
        self.assertEqual(comparison["id"], hold_id)
        self.assertEqual(comparison["sources"], source_refs)
        self.assertEqual(comparison["after"]["headline"], row["headline"])
        self.assertEqual(comparison["after"]["body"], row["body"])
        self.assertIsNone(comparison["after"]["context"])
        self.assertEqual(comparison["after"]["related"], [])
        self.assertEqual(comparison["editorial_status"], "held_for_final_review")
        self.assertEqual(archive.related(peer), [])

    def test_review_withholds_bis_claim_even_outside_policy_hold_list(self):
        row = article(body=["Original body."], context={"text": "Nearest reported cut."})
        ref = source("BIS", "https://data.bis.org/topics/CBPOL", "BIS", "CC BY 4.0",
                     retrieved_at="2026-12-10", locator="monthly dataset",
                     verified_by="Research", review_reference="month-end observation verified")
        item = fact("event", {"country:GB"}, "central-bank-announcement:GBP", "2020-11-03", ref,
                    label="bank decision", text="The published rate was 9%.",
                    family="central-bank-meeting", available_on="2020-11-03")
        package = prepare_package(row, [item])
        claims, _ = time_review_candidates(row, package, [], [item], lambda _: False)
        self.assertEqual(claims, [])

    def test_only_same_country_reviewed_policy_announcements_are_eligible(self):
        row = article()
        ref = source("Central bank", "https://example.test/monetary-policy", "Central bank", "CC BY 4.0",
                     retrieved_at="2026-12-10", locator="decision section", verified_by="Research",
                     review_reference="checked official release")
        for country, expected in [("GB", 1), ("US", 0)]:
            item = fact("event", {f"country:{country}"}, "central-bank-announcement:policy", "2020-11-03", ref,
                        label="bank decision", text="The published rate was 9%.",
                        family="central-bank-meeting", available_on="2020-11-03")
            claims, _ = time_review_candidates(row, {"evidence": []}, [], [item], lambda _: False)
            self.assertEqual(len(claims), expected)


if __name__ == "__main__":
    unittest.main()

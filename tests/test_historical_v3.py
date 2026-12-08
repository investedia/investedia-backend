import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from historical_v3_common import fact, numbers_in, record, render_deterministic, source  # noqa: E402
from historical_v3_generate import check_draft, prompt_for, response_format, run_batch  # noqa: E402
from historical_v3_bis import changes, parse_switch_dates, policy_from  # noqa: E402
from historical_v3_shocks import (debt_jump, export_kind, fdi_kind, growth_kind, money,  # noqa: E402
                                  remittance_kind, reserves_kind, tourism_kind)
from decimal import Decimal  # noqa: E402
from datetime import date  # noqa: E402


def sample():
    src = source("S1", "BIS central bank policy rates", "https://data.bis.org/topics/CBPOL", "B",
                 "BIS terms", "Bank for International Settlements", "0" * 64, "2026-12-03")
    wdi = source("S2", "World Bank WDI", "https://data.worldbank.org/indicator/FP.CPI.TOTL.ZG?locations=KR", "A",
                 "CC BY 4.0", "World Bank (CC BY 4.0)", "1" * 64, "2026-12-03")
    return record(
        event_id="bis-cbpol-KR-2008-12-11", day="2008-12-11", precision="day", theme="monetary-policy",
        event_type="policy-rate-change", country="KR", headline="Bank of Korea cuts policy rate to 3% (December 2008)",
        sources=[src, wdi],
        facts=[fact("F1", "The Bank of Korea cut its policy rate from 4% to 3%, with the new rate taking effect on "
                          "11 December 2008, according to the BIS central bank policy rate series for South Korea.", "S1"),
               fact("F2", "The move was a cut of 100 basis points.", "S1", "context"),
               fact("F3", "The previous change had taken effect on 7 November 2008, when the rate moved from 4.25% "
                          "to 4%, 34 days earlier.", "S1", "context"),
               fact("F4", "World Bank data put South Korea's consumer-price inflation at 4.7% in 2008 and real GDP "
                          "growth at 3.0%.", "S2", "context")])


GOOD = {"headline": "Bank of Korea cuts its policy rate to 3% in December 2008",
        "paragraphs": [
            {"text": "The Bank of Korea cut its policy rate from 4% to 3% in December 2008. The new rate took effect "
                     "on 11 December 2008, according to the BIS central bank policy rate series for South Korea. "
                     "The move was a cut of 100 basis points.", "facts": ["F1", "F2"]},
            {"text": "The previous change had taken effect on 7 November 2008, when the rate moved from 4.25% "
                     "to 4%, 34 days earlier.", "facts": ["F3"]},
            {"text": "World Bank data put South Korea's consumer-price inflation at 4.7% in 2008 and real GDP "
                     "growth at 3.0%.", "facts": ["F4"]}]}


class FakeEditor:
    def __init__(self, draft):
        self.draft = draft

    def __call__(self, prompt):
        assert "F1:" in prompt
        return self.draft


def variant(path, value):
    import copy
    draft = copy.deepcopy(GOOD)
    target = draft
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return draft


class HistoricalV3Tests(unittest.TestCase):
    def test_record_and_deterministic_render(self):
        rec = sample()
        self.assertEqual(rec["location"]["region"], "asia")
        article = render_deterministic(rec)
        self.assertFalse(article["published"])
        self.assertFalse(article["ai_written"])
        self.assertEqual(article["rights"]["tier"], "B")
        self.assertTrue(article["rights"]["no_paywall"])

    def test_record_rejects_out_of_range_and_unsourced(self):
        with self.assertRaises(ValueError):
            record(event_id="x", day="1999-01-01", precision="day", theme="monetary-policy", event_type="x",
                   country="KR", headline="A headline long enough 1999", sources=sample()["sources"],
                   facts=[fact("F1", "x", "S1")])
        with self.assertRaises(ValueError):
            record(event_id="x", day="2005-01-01", precision="day", theme="monetary-policy", event_type="x",
                   country="KR", headline="A headline long enough 2005", sources=sample()["sources"],
                   facts=[fact("F1", "x", "S9")])

    def test_unsupported_sentence_rejected(self):
        bad = variant(["paragraphs", 1, "text"], GOOD["paragraphs"][1]["text"] +
                      " The central bank reported this decision prior to its annual review meeting.")
        self.assertTrue(any(r.startswith("sentence_not_in_facts") for r in check_draft(sample(), bad)))

    def test_title_case_and_direction_rejected(self):
        bad = variant(["headline"], "Bank of Korea Raises Its Policy Rate In December 2008")
        self.assertIn("headline_title_case", check_draft(sample(), bad))

    def test_good_draft_passes(self):
        self.assertEqual(check_draft(sample(), GOOD), [])

    def test_invented_number_rejected(self):
        bad = variant(["paragraphs", 0, "text"], GOOD["paragraphs"][0]["text"] + " Inflation was 5.1%.")
        self.assertTrue(any(r.startswith("number_not_in_cited_facts") for r in check_draft(sample(), bad)))

    def test_number_from_uncited_fact_rejected(self):
        bad = variant(["paragraphs", 1, "facts"], ["F2"])
        self.assertTrue(any(r.startswith("number_not_in_cited_facts") for r in check_draft(sample(), bad)))

    def test_invented_name_rejected(self):
        bad = variant(["paragraphs", 1, "text"], GOOD["paragraphs"][1]["text"] + " Governor Lee Seong-tae chaired it.")
        self.assertTrue(any(r.startswith("name_not_in_evidence") for r in check_draft(sample(), bad)))

    def test_causal_claim_rejected(self):
        bad = variant(["paragraphs", 2, "text"], "The cut came amid the global financial crisis, World Bank data "
                      "put South Korea's consumer-price inflation at 4.7% and real GDP growth at 3.0% in 2008, "
                      "figures that describe the year.")
        self.assertTrue(any(r.startswith("banned_wording") for r in check_draft(sample(), bad)))

    def test_lead_must_cite_event(self):
        bad = variant(["paragraphs", 0, "facts"], ["F2", "F3", "F4"])
        self.assertIn("lead_without_event_fact", check_draft(sample(), bad))

    def test_headline_number_and_year(self):
        self.assertIn("headline_number_not_in_evidence",
                      check_draft(sample(), variant(["headline"], "Bank of Korea cuts rate to 2.5% in 2008")))
        self.assertIn("headline_without_year",
                      check_draft(sample(), variant(["headline"], "Bank of Korea cuts its policy rate to 3%")))

    def test_batch_falls_back_to_deterministic(self):
        rec = sample()
        bad = variant(["paragraphs", 0, "text"], "Seoul's Governor cut sharply.")
        articles, results = run_batch([rec, rec], None, "deterministic")
        self.assertTrue(all(not a["ai_written"] for a in articles))
        articles, results = run_batch([rec], FakeEditor(GOOD), "gpt-4.1-nano")
        self.assertTrue(articles[0]["ai_written"])
        self.assertEqual(articles[0]["fact_citations"][0], ["F1", "F2"])
        articles, results = run_batch([rec], FakeEditor(bad), "gpt-4.1-nano")
        self.assertFalse(articles[0]["ai_written"])
        self.assertFalse(results[0]["accepted_by_checks"])

    def test_prompt_and_schema(self):
        rec = sample()
        self.assertIn("F4: World Bank data", prompt_for(rec))
        schema = response_format(rec)["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["paragraphs"]["items"]["properties"]["facts"]["items"]["enum"],
                         ["F1", "F2", "F3", "F4"])

    def test_numbers_and_bis_helpers(self):
        self.assertEqual(numbers_in("$1,250.50 and -3.0%"), ["1250.5", "-3"])
        self.assertEqual(changes([(date(2008, 1, 1), Decimal("5")), (date(2008, 1, 2), Decimal("5")),
                                  (date(2008, 1, 3), Decimal("4.5"))]),
                         [(date(2008, 1, 3), Decimal("5"), Decimal("4.5"))])
        self.assertIn(date(2013, 9, 13), parse_switch_dates("From 13 Sept 2013 onwards: official key rate"))
        self.assertEqual(policy_from("This rate can be considered the official policy rate as from 20 May 2010."),
                         date(2010, 5, 20))

    def test_shock_money_format(self):
        self.assertEqual(money(12_345_000_000), "US$12.3 billion")
        self.assertEqual(money(-2_060_000_000), "US$2.1 billion")
        self.assertEqual(money(640_000_000), "US$640 million")

    def test_shock_thresholds(self):
        self.assertEqual(export_kind(-15.0), "fall")
        self.assertEqual(export_kind(25.0), "surge")
        self.assertIsNone(export_kind(-14.9))
        self.assertIsNone(export_kind(None))
        self.assertTrue(debt_jump(65.0, 50.0))
        self.assertFalse(debt_jump(64.9, 50.0))
        self.assertEqual(tourism_kind(2.6e9, 2e9), "rise")
        self.assertIsNone(tourism_kind(1.3e8, 1e8))  # below US$500m change

    def test_shock_fdi_and_reserves(self):
        prior = [1e9, 2e9, 1.5e9, 3e9, 2e9, 2.5e9, 2e9, 1e9, 2e9, 2.8e9]
        self.assertEqual(fdi_kind(3.7e9, prior), "high")
        self.assertIsNone(fdi_kind(3.5e9, prior))  # under 20% above prior high
        self.assertEqual(fdi_kind(-1.2e9, prior), "negative")
        self.assertIsNone(fdi_kind(-0.5e9, prior))
        self.assertEqual(reserves_kind(7e9, 10e9, [10e9]), "fall")
        self.assertEqual(reserves_kind(13e9, 10e9, [10e9, 9e9]), "record")
        self.assertIsNone(reserves_kind(13e9, 10e9, [14e9]))

    def test_shock_growth_and_remittances(self):
        self.assertEqual(growth_kind(12.0, 3.0), "boom")
        self.assertEqual(growth_kind(12.0, -6.0), "rebound")
        self.assertIsNone(growth_kind(9.9, 3.0))
        self.assertEqual(remittance_kind(14.0, 10.5, None, None), "share-up")
        self.assertIsNone(remittance_kind(9.0, 5.0, None, None))
        self.assertEqual(remittance_kind(None, None, 3.5e9, 2.5e9), "usd-up")
        self.assertIsNone(remittance_kind(None, None, 1.3e9, 1e9))  # change below US$1bn


if __name__ == "__main__":
    unittest.main()

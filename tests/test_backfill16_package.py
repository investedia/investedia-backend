"""Publication-package gates (tools/backfill16_package.py) and the owner's export exclusion (8 Dec 2026)."""
import gzip
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import backfill16_package as P  # noqa: E402
from historical_v3_common import to_article  # noqa: E402

V3 = ROOT / "data/historical/v3"


def first_sec_results(packet="v3-batch-0304"):
    for line in gzip.open(V3 / f"packets/{packet}.jsonl.gz", "rt"):
        r = json.loads(line)
        if r["event_type"] in ("revenue-surge", "revenue-slump") and len(r["facts"]) >= 2:
            return r
    raise AssertionError("no SEC results record")


class Exclusions(unittest.TestCase):
    def test_ncl_corp_draft_is_excluded_by_name(self):
        excl = json.loads((V3 / "backfill16/EXPORT-EXCLUSIONS.json").read_text())
        ids = {e["event_id"]: e for e in excl["events"]}
        self.assertIn("sec-revenue-surge-1318742-2016-02-29", ids)
        self.assertEqual(ids["sec-revenue-surge-1318742-2016-02-29"]["kept"], "sec-revenue-surge-1513761-2016-02-29")

    def test_superseded_runs_listed(self):
        excl = json.loads((V3 / "backfill16/EXPORT-EXCLUSIONS.json").read_text())
        # 0300-0313 re-run on corrected records (owner, 8 Dec 2026): every earlier run is superseded
        self.assertEqual({s["packet"] for s in excl["superseded_runs"]}, {f"v3-batch-{n:04d}" for n in range(300, 314)})


class Gates(unittest.TestCase):
    def setUp(self):
        self.rec = first_sec_results()
        body = [f["text"] for f in self.rec["facts"]]
        self.art = to_article(self.rec, self.rec["headline_seed"], body, writer="azure-openai", model="gpt-4.1-nano",
                              fact_citations=[[f["id"]] for f in self.rec["facts"]])

    def test_faithful_article_passes(self):
        self.assertEqual(P.editorial_and_factual(self.rec, self.art), [])

    def test_invented_number_fails(self):
        art = dict(self.art, body=self.art["body"] + ["Analysts had expected 12,345,678 units."])
        self.assertTrue(any(r.startswith("factual:number") for r in P.editorial_and_factual(self.rec, art)))

    def test_rounded_number_is_supported(self):
        self.assertTrue(P.number_supported(("26", ""), [("26", "2")]))
        self.assertFalse(P.number_supported(("27", ""), [("26", "2")]))

    def test_unsupported_superlative_and_wording(self):
        art = dict(self.art, headline=self.art["headline"] + " in record story")
        reasons = P.editorial_and_factual(self.rec, art)
        self.assertIn("wording:story", reasons)
        self.assertTrue(any("unsupported 'record'" in r for r in reasons))

    def test_changed_date_and_missing_disclosure_fail(self):
        art = dict(self.art, date="1999-01-01", ai_written=False)
        reasons = P.editorial_and_factual(self.rec, art)
        self.assertIn("factual:date changed", reasons)
        self.assertIn("disclosure:ai_written not set", reasons)

    def test_later_company_name_fails(self):
        rec = json.loads(json.dumps(self.rec))
        rec["entity"].update(name_at_filing="Chesapeake Energy Corp", name="EXPAND ENERGY Corp")
        art = dict(self.art, headline="EXPAND ENERGY Corp revenue drops")
        self.assertIn("factual:later company name used", P.editorial_and_factual(rec, art))

    def test_edgar_capitals_fail_but_real_brand_caps_pass(self):
        rec = json.loads(json.dumps(self.rec))
        rec["entity"].update(name_at_filing="MULTI COLOR Corp", name="MULTI COLOR Corp")
        art = dict(self.art, headline="MULTI COLOR Corp reports 2018 revenue")
        self.assertTrue(any(r.startswith("editorial:EDGAR capitals") for r in P.editorial_and_factual(rec, art)))
        rec["entity"].update(name_at_filing="YETI Holdings, Inc.", name="YETI Holdings, Inc.")
        art = dict(self.art, headline="YETI Holdings, Inc. files IPO prospectus")
        self.assertFalse([r for r in P.editorial_and_factual(rec, art) if "capitals" in r])

    def test_lowercase_headline_start_fails_except_lowercase_brands(self):
        art = dict(self.art, headline="salesforce com inc reports 2017 revenue of $8.4 billion")
        self.assertIn("editorial:headline starts lowercase", P.editorial_and_factual(self.rec, art))
        art = dict(self.art, headline="hhgregg files for Chapter 11 protection in 2017")
        self.assertNotIn("editorial:headline starts lowercase", P.editorial_and_factual(self.rec, art))
        art = dict(self.art, headline="Smart Global Holdings files for ipo in 2017")
        self.assertIn("editorial:lowercase acronym in headline", P.editorial_and_factual(self.rec, art))

    def test_direction_contradiction_fails(self):
        art = dict(self.art, headline=self.rec["entity"]["name"] + " revenue falls")
        up = "higher" in " ".join(f["text"] for f in self.rec["facts"]) or "rose" in " ".join(f["text"] for f in self.rec["facts"])
        if up:
            self.assertIn("factual:direction contradicts evidence", P.editorial_and_factual(self.rec, art))

    def test_title_case_headline_fails(self):
        art = dict(self.art, headline="Breitburn Energy Partners LP Files for Chapter 11 Bankruptcy in 2018")
        self.assertTrue(any("title-case" in r for r in P.editorial_and_factual(self.rec, art)))

    def test_sentence_added_by_the_model_fails(self):
        art = dict(self.art, body=self.art["body"] + ["The company reported this revenue prior to its bankruptcy filing."])
        self.assertTrue(any(r.startswith("editorial:sentence not in evidence") for r in P.editorial_and_factual(self.rec, art)))

    def test_bankruptcy_waits_for_debtor_verification(self):
        rec = dict(self.rec, event_type="bankruptcy")
        self.assertIn("factual:bankruptcy debtor not verified (Item 1.03 may report an affiliate's case)",
                      P.editorial_and_factual(rec, self.art))


if __name__ == "__main__":
    unittest.main()


class SupersededRuns(unittest.TestCase):
    def test_package_never_uses_articles_from_a_superseded_run(self):
        excl = json.loads((V3 / "backfill16/EXPORT-EXCLUSIONS.json").read_text())
        for s in excl["superseded_runs"]:
            if (V3 / f"articles/{s['packet']}.jsonl.gz").exists():
                run = P.article_run(s["packet"])
                self.assertNotEqual(run, str(s["run"]).rsplit("/", 1)[-1], s["packet"])


class Rankings(unittest.TestCase):
    """energy2-markets (EIA) records state rankings; the gates must read them (8 Dec 2026)."""
    def rec(self, rank_text):
        return {"facts": [{"id": "F1", "text": "EIA data show that X's coal imports were 5.0 million metric tons in 2012."},
                          {"id": "F2", "text": rank_text}], "date": "2012", "date_precision": "year",
                "event_type": "energy-shift-top10-in", "source_key": "eia", "entity": {}}

    def art(self, headline):
        return {"headline": headline, "body": [], "date": "2012", "date_precision": "year", "attribution": "EIA",
                "sources": [{"url": "https://www.eia.gov/"}], "writer": "azure-openai", "ai_written": True}

    def test_top10_moves_supported_by_ranks(self):
        rec = self.rec("On EIA figures for coal imports, X ranked 9th among countries in 2012, against 11th in 2011.")
        self.assertEqual(P.editorial_and_factual(rec, self.art("X enters the global top 10 for coal imports in 2012")), [])
        rec = self.rec("On EIA figures for coal imports, X ranked 11th among countries in 2012, against 9th in 2011.")
        self.assertEqual(P.editorial_and_factual(rec, self.art("X drops out of the global top 10 for coal imports in 2012")), [])

    def test_largest_needs_ranked_first(self):
        ok = self.rec("On EIA figures for coal imports, X ranked 1st among countries in 2012, against 3rd in 2011.")
        self.assertEqual(P.editorial_and_factual(ok, self.art("X becomes the world's largest coal importer in 2012")), [])
        was = self.rec("On EIA figures for coal imports, X ranked 2nd among countries in 2012, against 1st in 2011.")
        self.assertIn("editorial:unsupported 'largest'",
                      P.editorial_and_factual(was, self.art("X becomes the world's largest coal importer in 2012")))

    def test_top10_not_supported_without_crossing(self):
        rec = self.rec("On EIA figures for coal imports, X ranked 4th among countries in 2012, against 6th in 2011.")
        self.assertTrue(any(r.startswith("factual:number not in evidence")
                            for r in P.editorial_and_factual(rec, self.art("X enters the global top 10 in 2012"))))


class BankruptcyEvidence(unittest.TestCase):
    """8 Dec 2026: six live articles were dated from a later 8-K or an intention-to-file notice."""
    def rec(self, date, ev):
        return {"facts": [{"id": "F1", "text": "X reported under Item 1.03 of a Form 8-K that it had filed for Chapter 11."}],
                "date": date, "date_precision": "day", "event_type": "bankruptcy", "source_key": "sec",
                "debtor_verified": True, "debtor_evidence": ev, "entity": {}}

    def art(self, date):
        return {"headline": "X files for Chapter 11 protection", "body": [], "date": date, "date_precision": "day",
                "attribution": "SEC", "sources": [{"url": "https://www.sec.gov/"}], "writer": "azure-openai", "ai_written": True}

    def test_later_8k_rereporting_the_petition_fails(self):
        r = self.rec("2017-10-13", "Item 1.03. On August 26, 2017, Perfumania Holdings, Inc. and certain subsidiaries filed voluntary petitions")
        self.assertIn("factual:bankruptcy petition date in the filing differs from the article date", P.editorial_and_factual(r, self.art("2017-10-13")))

    def test_intention_to_file_fails(self):
        r = self.rec("2019-01-14", "The Corporation and the Utility currently expect that they will file for reorganization under Chapter 11")
        self.assertIn("factual:bankruptcy filing states an intention to file, not a petition", P.editorial_and_factual(r, self.art("2019-01-14")))

    def test_petition_on_the_date_passes(self):
        r = self.rec("2016-02-02", "On February 2, 2016, Horsehead Holding Corp. and certain subsidiaries filed voluntary petitions for relief")
        self.assertFalse([x for x in P.editorial_and_factual(r, self.art("2016-02-02")) if "bankruptcy" in x])


class PublishedEventDedupe(unittest.TestCase):
    """8 Dec 2026: batch-15 repeated older published events under other source ids."""
    def pub(self):
        import datetime
        d = datetime.date
        return {"bk": {"1004980": [d(2019, 1, 29)]}, "rate": {"EA": [(d(2022, 7, 27), 0.5)], "TH": [(d(2020, 5, 20), 0.5)]}}

    def test_same_company_bankruptcy_within_120_days(self):
        rec = {"event_id": "sec-bankruptcy-1004980-2019-01-14", "event_type": "bankruptcy", "date": "2019-01-14"}
        self.assertIn("CIK 1004980", P.published_event_match(rec, self.pub()))

    def test_same_rate_level_same_area_within_31_days(self):
        rec = {"event_id": "bis-cbpol-XM-2022-07-27", "event_type": "policy-rate-hike", "date": "2022-07-27", "countries": ["XM"],
               "facts": [{"text": "The European Central Bank raised its policy rate from 0% to 0.5%, effective 27 July 2022."}]}
        self.assertIn("policy rate, XM, 2022-07-27", P.published_event_match(rec, self.pub()))

    def test_different_level_is_a_different_move(self):
        rec = {"event_id": "bis-cbpol-TH-2020-05-06", "event_type": "policy-rate-cut", "date": "2020-05-06", "countries": ["TH"],
               "facts": [{"text": "The Bank of Thailand reduced its policy rate from 1% to 0.75%."}]}
        self.assertIsNone(P.published_event_match(rec, self.pub()))


    def test_joint_8k_already_published_for_another_cik(self):
        rec = {"event_id": "sec-bankruptcy-47129-2020-05-26", "event_type": "bankruptcy", "date": "2020-05-26",
               "sources": [{"url": "https://www.sec.gov/Archives/edgar/data/47129/000110465920065674/x8k.htm"}]}
        pub = dict(self.pub(), acc={"000110465920065674": {"1657853"}})
        self.assertIn("same filing", P.published_event_match(rec, pub))



class StatisticalBreaks(unittest.TestCase):
    def rec(self):
        return {"facts": [{"id": "F1", "text": "World Bank data show Zimbabwe's exports rose 206.9% to US$12.6 billion in 2017."}],
                "date": "2017-12-31", "date_precision": "year", "event_type": "exports-value-up", "source_key": "wdi",
                "event_id": "wdi-exp-ZW-2017", "entity": {}}

    def art(self, h):
        return {"headline": h, "body": ["World Bank data show Zimbabwe's exports rose 206.9% to US$12.6 billion in 2017."],
                "date": "2017-12-31", "date_precision": "year", "attribution": "World Bank", "sources": [{"url": "https://data.worldbank.org/"}],
                "writer": "azure-openai", "ai_written": True}

    def test_extreme_statistical_change_is_held_for_review(self):
        self.assertTrue(any(r.startswith("review:extreme change") for r in P.editorial_and_factual(self.rec(), self.art("Zimbabwe's exports surged in 2017"))))

    def test_share_worded_as_generation(self):
        self.assertIn("editorial:share described as generation (say 'share of electricity')",
                      P.editorial_and_factual(self.rec(), self.art("Morocco's coal electricity generation increased to 56.8% in 2014")))



class Rounding(unittest.TestCase):
    def test_half_up(self):
        facts = P.numbers("a change of +18.5% and +36.5%, and -25.5%")
        self.assertTrue(P.number_supported(("19", ""), facts))
        self.assertTrue(P.number_supported(("37", ""), facts))
        self.assertTrue(P.number_supported(("26", ""), facts))
        # printed 25.5% may be a true 25.46%: 25% is a correct rounding of the unrounded value (no double rounding)
        self.assertTrue(P.number_supported(("25", ""), facts))
        self.assertFalse(P.number_supported(("24", ""), facts))
        self.assertFalse(P.number_supported(("27", ""), facts))



class FirstTimeSince(unittest.TestCase):
    def rec(self, last):
        return {"facts": [{"id": "F1", "text": "BIS data show that Estonia's consumer price inflation was 11.0% year on year in January 2008."},
                          {"id": "F2", "text": last}], "date": "2008-01-31", "date_precision": "month",
                "event_type": "inflation-threshold", "source_key": "bis", "event_id": "bis-cpi-EE-2008-01", "entity": {}}

    def art(self):
        return {"headline": "Estonia's inflation exceeds 10% in January 2008, first time since 1998", "body": [],
                "date": "2008-01-31", "date_precision": "month", "attribution": "BIS", "sources": [{"url": "https://data.bis.org/"}],
                "writer": "azure-openai", "ai_written": True}

    def test_supported_by_last_year(self):
        self.assertNotIn("editorial:unsupported 'first'", P.editorial_and_factual(self.rec("It was last above 10% in April 1998."), self.art()))

    def test_unsupported_without_last_year(self):
        self.assertIn("editorial:unsupported 'first'", P.editorial_and_factual(self.rec("Inflation was 9.6% in December 2007."), self.art()))

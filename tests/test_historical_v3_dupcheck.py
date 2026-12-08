"""Duplicate check (tools/historical_v3_dupcheck.py) and the backfill16 final-review queue split.

The headline cases are real archive headlines that the earlier keyword rule matched; the expected verdicts are
the editorial reading: only the same action by the same entity is a duplicate, and nothing unrelated is dropped.
"""
import gzip
import json
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import historical_v3_dupcheck as D  # noqa: E402
from historical_v3_audit import LICENCE_HOLD  # noqa: E402

V3 = ROOT / "data/historical/v3"


def rate(cc, country, bank, prev, new, day="2022-01-01"):
    return {"event_type": "policy-rate-change", "source_key": "bis-policy", "countries": [cc], "date": day,
            "location": {"country": country}, "dedupe_terms": [bank, "rate", "interest"],
            "rate": {"previous": prev, "new": new}}


def corp(name, tickers, typ, day="2022-01-01"):
    return {"event_type": typ, "source_key": "sec", "countries": ["US"], "date": day,
            "entity": {"name": name, "tickers": tickers}, "location": {"country": "United States"}}


class PolicyRate(unittest.TestCase):
    def test_same_decision_is_duplicate(self):
        r = rate("AU", "Australia", "Reserve Bank of Australia", "1.75", "1.5")
        self.assertEqual(D.verdict(r, "Australia cuts key interest rate to record-low 1.5 percent"), "duplicate")
        us = rate("US", "United States", "Federal Reserve", "0.25", "0.5")
        self.assertEqual(D.verdict(us, "Fed raises rates, drops crisis-era guidance"), "duplicate")

    def test_unrelated_rates_are_not_duplicates(self):
        kr = rate("KR", "South Korea", "Bank of Korea", "2.25", "2.5")
        self.assertNotEqual(D.verdict(kr, "South Korea records world's lowest fertility rate -- again"), "duplicate")
        pl = rate("PL", "Poland", "National Bank of Poland", "6.0", "5.75")
        self.assertNotEqual(D.verdict(pl, "Poland Inflation Rate Eases in September"), "duplicate")
        au = rate("AU", "Australia", "Reserve Bank of Australia", "4.35", "4.1")
        self.assertNotEqual(D.verdict(au, "Australia must not cut the 30% company tax rate"), "duplicate")

    def test_market_reaction_and_preview_are_related(self):
        us = rate("US", "United States", "Federal Reserve", "0.5", "0.75")
        self.assertEqual(D.verdict(us, "Gold falls to 10-month low on Fed rate hike bets"), "related")
        india = rate("IN", "India", "Reserve Bank of India", "6.25", "6.5")
        self.assertEqual(D.verdict(india, "Sensex slips from record after RBI hikes rate; bank, auto stocks drag"),
                         "related")
        kr = rate("KR", "South Korea", "Bank of Korea", "1.0", "1.25")
        self.assertEqual(D.verdict(kr, "Bank of Korea likely to hike rates again over high inflation"), "related")

    def test_opposite_direction_is_a_different_decision(self):
        gb = rate("GB", "United Kingdom", "Bank of England", "5.25", "5.0")
        self.assertEqual(D.verdict(gb, "Bank of England raises interest rates to 5.5%"), "distinct")


class Companies(unittest.TestCase):
    def test_full_name_and_action(self):
        self.assertEqual(D.verdict(corp("Sears Holdings Corp", [], "bankruptcy"),
                                   "Iconic US retailer Sears Holdings files for bankruptcy"), "duplicate")
        self.assertEqual(D.verdict(corp("Coupang, Inc.", ["CPNG"], "ipo"), "Coupang stock spikes 81% in NYSE debut"),
                         "duplicate")

    def test_common_word_names_never_drop(self):
        gold = corp("Gold.com, Inc.", ["GOLD"], "acquisition")
        self.assertNotEqual(D.verdict(gold, "China central bank buys gold for 4th month as prices hit record"),
                            "duplicate")
        news = corp("News Corp", ["NWSA"], "earnings-loss")
        self.assertNotEqual(D.verdict(news, "ECONOMIC NEWS MOSAIC: Nuclearelectrica reported a net profit up 77-fold"),
                            "duplicate")
        self.assertEqual(D.verdict(corp("American National Group Inc.", [], "revenue-surge"),
                                   "National Foods' earnings drop to Rs484m"), "distinct")

    def test_insider_trade_is_not_a_divestiture(self):
        self.assertEqual(D.verdict(corp("Century Aluminum Co", ["CENX"], "divestiture"),
                                   "Century Aluminum CEO Sells $7 Million Worth of Shares Amid Plans"), "related")

    def test_market_wrap_is_only_possible(self):
        self.assertEqual(D.verdict(corp("Amazon Com Inc", ["AMZN"], "earnings-turnaround"),
                                   "Amazon and Meta surge after results, while Apple drops"), "possible")


class QueueSplit(unittest.TestCase):
    """Invariants of the committed final-review output."""

    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((V3 / "backfill16/holds/index.json").read_text())
        cls.ready = []
        # backfill16 packets only, as listed in AZURE-QUEUE (other segments, e.g. energy3 in 0704+, share the range)
        queue = json.loads((V3 / "AZURE-QUEUE.json").read_text())
        seg = next(s for s in queue["segments"] if s["name"] == "backfill16-2016-2026")
        for name in sorted(seg["packets"]):
            cls.ready += [json.loads(line) for line in gzip.open(V3 / f"packets/{name}.jsonl.gz", "rt")]
        cls.holds = {}
        for name in ("editorial-review", "licence-pending-worldbank", "duplicates-to-confirm"):
            cls.holds[name] = [json.loads(line) for line in gzip.open(V3 / f"backfill16/holds/{name}.jsonl.gz", "rt")]
        # holds added on 8 Dec 2026 (SEC original-filing rebuild, Federal Register corrections, fiscal-year duplicates)
        cls.holds_8dec = {}
        for name in cls.index.get("holds_8dec", {}).get("files", {}):
            cls.holds_8dec[name] = [json.loads(line) for line in gzip.open(V3 / f"backfill16/holds/{name}.jsonl.gz", "rt")]

    def test_every_event_is_accounted_for_once(self):
        ids = [r["event_id"] for r in self.ready] + [r["event_id"] for v in self.holds.values() for r in v] + \
            [r["event_id"] for v in self.holds_8dec.values() for r in v]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), self.index["inputs"]["queued_events"] + self.index["inputs"]["previously_dropped"])

    def test_ready_queue_has_no_review_world_bank_or_duplicate(self):
        for r in self.ready:
            self.assertEqual(r["queue"]["status"], "generation_ready")
            self.assertNotEqual(r["confidence"], "review")
            self.assertNotEqual(r["source_key"], "wb-projects")
            self.assertNotIn("duplicate", (r["dedupe_v2"]["historical"], r["dedupe_v2"]["news"]))

    def test_world_bank_and_review_holds(self):
        self.assertEqual(len(self.holds["licence-pending-worldbank"]), 271)
        self.assertTrue(all(r["source_key"] == "wb-projects" for r in self.holds["licence-pending-worldbank"]))
        # every review-flagged event is held somewhere (8 Dec: some moved on to the parent/subsidiary hold)
        held = [r for v in list(self.holds.values()) + list(self.holds_8dec.values()) for r in v]
        flagged = [r for r in held if r["confidence"] == "review" and r.get("queue", {}).get("original_packet")]
        self.assertGreaterEqual(len(flagged), self.index["review_flagged_1394"]["total"])
        self.assertFalse([r for r in self.ready if r["confidence"] == "review"])

    def test_no_licence_held_series_anywhere(self):
        for r in self.ready + [r for v in self.holds.values() for r in v]:
            blob = json.dumps(r)
            self.assertFalse([s for s in LICENCE_HOLD if s in blob], r["event_id"])

    def test_counts_match_index(self):
        c = Counter(r["queue"]["status"] for v in self.holds.values() for r in v)
        self.assertEqual(dict(c), {k: v for k, v in self.index["holds"].items() if v})
        self.assertEqual(len(self.ready), self.index["generation_ready"]["events"])
        for name, rows in self.holds_8dec.items():
            self.assertEqual(len(rows), self.index["holds_8dec"]["files"][name])


def filing(cik, name, typ, day, facts, tickers=()):
    return {"source_key": "sec", "event_type": typ, "date": day, "event_id": f"sec-{typ}-{cik}-{day}",
            "entity": {"cik": cik, "name": name, "tickers": list(tickers)}, "facts": [{"text": t} for t in facts]}


class ParentSubsidiary(unittest.TestCase):
    """Owner, 8 Dec 2026: one article per underlying event when a parent and a subsidiary both file it."""

    def results(self, cik, name, revenue, profit, tickers=()):
        return filing(cik, name, "revenue-surge", "2016-02-29", [
            f"{name} reported revenue of {revenue} for the fiscal year ended 31 December 2015 in its 10-K filed with "
            f"the SEC on 29 February 2016.", "Revenue was 39.4% higher than the $3.1 billion of a year earlier.",
            f"The same filing reported a net profit of {profit}."], tickers)

    def test_same_results_different_profit_is_one_event(self):
        a = self.results(1, "NCL CORP Ltd.", "$4.3 billion", "$427 million")
        b = self.results(2, "Norwegian Cruise Line Holdings Ltd.", "$4.3 billion", "$339 million", ["NCLH"])
        groups = D.same_event_groups([a, b])
        self.assertEqual([(s, len(g)) for s, g in groups], [("same", 2)])
        self.assertGreater(D.parent_score(b), D.parent_score(a))   # the listed parent is kept

    def test_subsidiary_with_its_own_figures_is_preserved(self):
        a = self.results(1, "Zayo Group Holdings, Inc.", "$1.7 billion", "$9 million")
        b = self.results(2, "Zayo Group LLC", "$1.6 billion", "$9 million")
        self.assertEqual(D.same_event_groups([a, b]), [])

    def test_one_rounded_figure_and_unrelated_names_is_only_possible(self):
        text = ("{} reported under Item 1.03 (Bankruptcy or Receivership) of a Form 8-K filed with the SEC on 31 July "
                "2020 that it had filed for protection under Chapter 11. Its annual revenue was $1.3 billion.")
        a = filing(1, "Noble Corp", "bankruptcy", "2020-07-31", [text.format("Noble Corp")])
        b = filing(2, "Denbury Resources Inc", "bankruptcy", "2020-07-31", [text.format("Denbury Resources Inc")])
        self.assertEqual([s for s, _ in D.same_event_groups([a, b])], ["possible"])

    def test_generic_notices_on_the_same_day_are_different_events(self):
        a = filing(1, "Roblox Corp", "ipo", "2021-03-10", ["Roblox Corp filed its final prospectus."])
        b = filing(2, "Coupang, Inc.", "ipo", "2021-03-10", ["Coupang, Inc. filed its final prospectus."])
        self.assertEqual(D.same_event_groups([a, b]), [])

    def test_both_parties_to_one_completed_deal(self):
        t = "In a Form 8-K filed on 24 March 2016, {} reported that it had completed the acquisition of Pepco Holdings."
        a = filing(1, "Exelon Corp", "acquisition", "2016-03-24", [t.format("Exelon Corp")], ["EXC"])
        b = filing(2, "Pepco Holdings LLC", "acquisition", "2016-03-24", [t.format("Pepco Holdings LLC")])
        self.assertEqual([s for s, _ in D.same_event_groups([a, b])], ["same"])


if __name__ == "__main__":
    unittest.main()

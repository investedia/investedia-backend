import copy
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from historical_context import (EvidenceIndex, checked_claims, checkpoint, maximum_microusd,
                                open_state, package_article, prepare)
from historical_context_azure import ReservationDenied, generate, load_plan
from historical_context_sources import (
    archive_evidence, digest, eligible, fact,
    period, research_packet, source,
)


REF = source("Official release", "https://example.test/series", "Example statistical agency", "CC BY 4.0")


def article(**overrides):
    return {"id": "test-item", "draft_id": "test-draft", "canonical": "https://www.investedia.com/history?id=test-item",
            "published": True, "historical": True, "editorial_status": "published",
            "headline": "A policy decision", "date": "2021-06-15", "date_precision": "day",
            "event_type": "central-bank-meeting", "category": "economy", "attribution": "Example notice",
            "sources": [{"name": "Official notice", "url": "https://example.test/notice"}],
            "rights": {"tier": "A"}, "countries": ["GB"], "companies": ["cik123"],
            "assets": [{"id": "FX:USDGBP"}], **overrides}


def observation(stamp="2020", value="1.25", **overrides):
    return fact("economic", {"country:GB"}, "GDP", stamp, REF,
                label="annual GDP growth (GB)", value=value, unit="%", **overrides)


def prepare_package(row, observations):
    return package_article(row, EvidenceIndex(observations), digest(row))


class HistoricalContextTest(unittest.TestCase):
    def test_strict_cutoff_respects_period_precision_and_availability(self):
        day = article(date="2021-06-15", date_precision="month")
        prior = observation("2021-05", 1)
        during = observation("2021-06", 2)
        late_release = observation("2021-04", 3, available_on="2021-06-04")
        same_year = observation("2021", 4)
        package = prepare_package(day, [prior, during, late_release, same_year])
        self.assertEqual(package["article_period"], "2021-06")
        self.assertEqual(package["evidence"], [prior])
        self.assertEqual(period("2020-02")[1].isoformat(), "2020-02-29")

    def test_identity_exact_matching_and_conflicting_numeric_vintages(self):
        company = fact("company", {"company:cik123"}, "filing", "2021-01-08", REF,
                       label="issuer", text="The issuer filed a notice.")
        unrelated = fact("company", {"company:cik321", "country:GB"}, "filing", "2021-01-09", REF,
                         label="unrelated", text="A different issuer filed a notice.")
        package = prepare_package(article(), [company, unrelated, observation(), observation(value="2.50")])
        self.assertEqual(package["evidence"], [company])

    def test_suppresses_existing_numbers_text_and_duplicate_source_facts(self):
        datum = observation()
        existing_chart = {"points": [["2020", 1.25]], "unit": "%"}
        repeated = fact("event", {"country:GB"}, "candidate", "2020", REF,
                        label="event", text="The agency issued its decision.",
                        family="central-bank-meeting")
        row = article(chart=existing_chart, summary="The agency issued its decision.")
        self.assertEqual(prepare_package(row, [datum, datum, repeated])["evidence"], [])
        self.assertEqual(prepare_package(article(), [datum, datum])["evidence"], [datum])

    def test_claim_contract_rejects_prose_unknown_duplicate_future_and_tampered_facts(self):
        item = observation()
        package = prepare_package(article(), [item])
        selection = {"claim_ids": [item["id"]]}
        claims = checked_claims(package, selection)
        self.assertEqual(claims, [{"text": item["statement"], "evidence_ids": [item["id"]]}])
        for bad in ({"claim_ids": ["unknown"]}, {"claim_ids": [item["id"]] * 2},
                    {**selection, "text": "The decision caused growth."}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checked_claims(package, bad)
        with self.assertRaises(ValueError):
            checked_claims(package, selection, approved=set())
        future = observation("2022")
        with self.assertRaisesRegex(ValueError, "cutoff"):
            checked_claims({**package, "evidence": [future]}, {"claim_ids": [future["id"]]})
        with self.assertRaisesRegex(ValueError, "digest"):
            checked_claims({**package, "evidence": [{**item, "statement": "False."}]}, selection)
        with self.assertRaisesRegex(ValueError, "non-causal"):
            fact("event", {"country:GB"}, "effect", "2020", REF, label="event",
                 text="The decision caused growth.")

    def test_input_cache_invalidates_only_for_article_or_relevant_evidence(self):
        row, item = article(), observation()
        with tempfile.TemporaryDirectory() as temp, closing(open_state(Path(temp) / "state.sqlite")) as db:
            hit, before, _ = checkpoint(db, row, EvidenceIndex([item]))
            self.assertFalse(hit)
            unrelated = fact("economic", {"country:US"}, "GDP", "2020", REF, label="GDP", value=1, unit="%")
            self.assertTrue(checkpoint(db, row, EvidenceIndex([item, unrelated]))[0])
            self.assertFalse(checkpoint(db, {**row, "headline": "Updated"}, EvidenceIndex([item]))[0])
            hit, after, _ = checkpoint(db, row, EvidenceIndex([observation(value="2")]))
            self.assertFalse(hit)
            self.assertNotEqual(before["package_sha256"], after["package_sha256"])

    def test_source_attribution_and_quote_orientation_preserved(self):
        chart = {"kind": "fx", "url": "https://data.bis.org/example", "credit": "BIS source",
                 "source": "BIS", "title": "GBP per US dollar, month-end",
                 "unit": "GBP per USD", "points": [["2020-12", 0.75]]}
        row = article(chart=chart, event_type="currency-move")
        market, = list(archive_evidence(row))
        self.assertEqual(market["unit"], "GBP per USD")
        self.assertEqual(market["source"]["attribution"], "BIS source")
        self.assertEqual(market["source"]["archive_url"], row["canonical"])
        self.assertFalse(eligible(article(review_flags=["hold"])))

    def test_research_holds_unverified_source_and_inflation(self):
        row = {"status": "verified-data", "source": "World Bank WDI", "country": "GB",
               "series_id": "NY.GDP.MKTP.KD.ZG", "values": {"2019": 0.0},
               "retrieved_at": "2026-12-01",
               "url": "https://api.worldbank.org/v2/country/GB/indicator/NY.GDP.MKTP.KD.ZG",
               "rights": {"reuse": "allowed-with-credit", "licence": "CC BY 4.0",
                          "attribution": "WDI", "licence_url": "https://www.worldbank.org/datasets"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "packet.json"
            path.write_text(json.dumps([{"event_id": "event", "countries": ["GB"],
                                        "data": [row, {**row, "status": "candidate"},
                                                 {**row, "series_id": "FP.CPI.TOTL.ZG"},
                                                 {**row, "url": "https://different.test/series"}]}]))
            datum, = list(research_packet(path))
            self.assertEqual(datum["value"], "0")
            self.assertTrue(datum["retrospective"])
            self.assertEqual(datum["source"]["retrieved_at"], "2026-12-01")

    def test_dry_run_uses_snapshot_links_and_never_uses_network(self):
        row = article()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            history = root / "assets/history"
            history.mkdir(parents=True)
            index = {"schema": "investedia.history-bundle/v1",
                     "articles": [{"file": "article.json", "rows": 2}], "seo": [{"file": "seo.json", "rows": 1}]}
            (history / "index.json").write_text(json.dumps(index))
            (history / "article.json").write_text(json.dumps({"rows": [
                row, {**row, "id": "held", "review_flags": ["hold"]}]}))
            link = "https://www.investedia.com/history?id=test-item"
            (history / "seo.json").write_text(json.dumps({"rows": [{"id": "test-item", "canonical": link}]}))
            output, state = root / "output", root / "state.sqlite"
            with patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network call")):
                first = prepare(root, output, state)
                saved = (output / "review.jsonl").read_bytes()
                replay = prepare(root, output, state)
                self.assertEqual(saved, (output / "review.jsonl").read_bytes())
            self.assertEqual(first["published_articles"], 2)
            self.assertEqual(first["eligible_articles"], 1)
            self.assertEqual(first["model_calls"], 0)
            self.assertEqual(replay["checkpoint_hits"], 1)
            record = json.loads(saved)
            self.assertEqual(record["proposal"]["article"]["canonical"], link)
            self.assertEqual(record["proposal"]["article"]["sources"], row["sources"])
            self.assertEqual(record["proposal"]["status"], "abstained")


class AzureEnrichmentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = open_state(Path(folder.name) / "state.sqlite")
        self.addCleanup(self.db.close)
        self.item = observation()
        _, self.package, preview = checkpoint(self.db, article(), EvidenceIndex([self.item]))
        self.plan = json.dumps({"package": self.package, "proposal": preview}).encode()
        self.plan_hash = sha256(self.plan).hexdigest()
        self.routes = []
        self.requests = []
        self.responses = [{"claim_ids": [self.item["id"]]}] * 2
        self.fail_completion = False
        self.deny_reservation = False

    def ledger(self, route, payload):
        self.routes.append((route, payload))
        if route == "/reserve":
            if self.deny_reservation:
                raise ReservationDenied("another_run_is_unreconciled")
            return {"run": payload["run"], "reserved_microusd": payload["microusd"], "reserved_microeur": 100}
        if self.fail_completion:
            raise TimeoutError("completion reply lost")
        return {"completed": True}

    def editor_factory(self, cap, calls):
        def editor(prompt):
            self.requests.append(prompt)
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                editor.budget.call_log.append({"usage_unconfirmed": True})
                raise response
            editor.budget.call_log.append({"input_tokens": 40, "output_tokens": 10, "provider_request_id": "test"})
            return response

        editor.budget = SimpleNamespace(call_log=[])
        return editor

    def run_batch(self, cap=None, run="test-run"):
        packages = load_plan(self.db, self.plan, self.plan_hash)
        return generate(self.db, packages, run=run, allocation="historical-context-test",
                        plan_digest=self.plan_hash, max_microusd=cap or maximum_microusd(packages),
                        ledger=self.ledger, editor_factory=self.editor_factory)

    def test_reservation_precedes_writer_and_checker_and_persists_receipts(self):
        result, = self.run_batch()
        self.assertEqual(result["claims"][0]["evidence_ids"], [self.item["id"]])
        self.assertEqual([route for route, _ in self.routes], ["/reserve", "/complete"])
        self.assertEqual(self.routes[-1][1]["known_calls"], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(receipt) FROM context_calls").fetchone()[0], 2)
        self.assertEqual(self.run_batch(), [result])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.routes), 2)

    def test_completion_replay_never_repeats_a_model_request(self):
        self.fail_completion = True
        with self.assertRaises(TimeoutError):
            self.run_batch()
        self.fail_completion = False
        self.run_batch()
        self.assertEqual([r for r, _ in self.routes], ["/reserve", "/complete", "/complete"])
        self.assertEqual(self.routes[-2], self.routes[-1])
        self.assertEqual(len(self.requests), 2)

    def test_ambiguous_generation_stays_held_across_run_ids(self):
        self.responses = [TimeoutError("Azure reply lost")]
        with self.assertRaises(TimeoutError):
            self.run_batch()
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.run_batch()
        with self.assertRaisesRegex(ValueError, "already claimed"):
            self.run_batch(run="other-run")
        self.assertEqual([r for r, _ in self.routes], ["/reserve"])
        self.assertEqual(len(self.requests), 1)

    def test_conclusive_denial_frees_packages_for_a_different_approved_run(self):
        self.deny_reservation = True
        with self.assertRaises(ReservationDenied):
            self.run_batch()
        self.assertEqual(self.requests, [])
        self.deny_reservation = False
        result, = self.run_batch(run="new-approved-run")
        self.assertEqual(result["status"], "awaiting_final_review")
        self.assertEqual(len(self.requests), 2)

    def test_invalid_budget_plan_and_checker_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "cap"):
            self.run_batch(cap=1)
        self.assertEqual(self.routes, [])
        with self.assertRaisesRegex(ValueError, "digest"):
            load_plan(self.db, self.plan, "0" * 64)
        forged = copy.deepcopy(self.package)
        forged["article"]["headline"] = "Changed"
        data = json.dumps({"package": forged}).encode()
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            load_plan(self.db, data, sha256(data).hexdigest())
        self.responses[-1] = {"claim_ids": ["made-up"]}
        result, = self.run_batch()
        self.assertEqual(result["status"], "rejected_by_validation")
        self.assertEqual(result["claims"], [])


if __name__ == "__main__":
    unittest.main()

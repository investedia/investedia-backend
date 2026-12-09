"""Tests for tools/backfill_context (historical context enrichment for backfilled articles).

Synthetic fixtures only: no network, no Azure, no frontend checkout needed.
"""
import asyncio
import copy
import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from backfill_context import compose as C  # noqa: E402
from backfill_context.budget import Budget, BudgetExceeded, Halt, LEDGER_HOST, NullLedger, SharedLedger  # noqa: E402
from backfill_context.check import blocking, check  # noqa: E402
from backfill_context.common import shard_of  # noqa: E402
from backfill_context.model import DryTransport, Reply  # noqa: E402
from backfill_context.pipeline import export, work_list  # noqa: E402
from backfill_context.runner import Runner  # noqa: E402
from backfill_context.state import State, z  # noqa: E402

BIS = {"name": "BIS central bank policy rates", "url": "https://data.bis.org/topics/CBPOL"}
WDI = {"name": "World Bank, World Development Indicators", "url": "https://data.worldbank.org/"}


def make_pack(aid="ntest000001", tier="T2-context", summary=None):
    src = {"name": "Test Wire", "url": f"https://example.com/{aid}"}
    return {
        "id": aid, "date": "2023-06-15", "headline": "Kenya central bank holds its policy rate",
        "country": "Kenya", "cc": "KE", "tier": tier, "event_type": "macro-data", "category": "economy",
        "source": src, "pack_version": "test",
        "evidence": [
            {"eid": "E1", "kind": "article", "date": "2023-06-15", "time": "at_time", "field": "summary",
             "text": summary if summary is not None else "The Central Bank of Kenya kept its policy rate at 9.5% on Tuesday.",
             "record": aid, "source": src},
            {"eid": "E2", "kind": "policy-rate", "date": "2023-03-29", "time": "at_time", "record": "h000000000a",
             "text": "On 29 March 2023, the Central Bank Rate of the Central Bank of Kenya was raised by 75 basis points to 9.5%.",
             "source": BIS},
            {"eid": "E3", "kind": "policy-rate", "date": "2023-06-26", "time": "after", "record": "h000000000b",
             "text": "On 26 June 2023, the Central Bank Rate of the Central Bank of Kenya was raised by 100 basis points to 10.5%.",
             "source": BIS},
            {"eid": "E4", "kind": "indicator", "date": "2022-12-31", "time": "at_time", "record": "h000000000c",
             "text": "Real GDP growth in Kenya: 4.8% in 2022", "indicator": "growth", "year": 2022, "value": 4.8,
             "source": WDI},
            {"eid": "E5", "kind": "indicator", "date": "2023-12-31", "time": "retro", "record": "h000000000d",
             "text": "Real GDP growth in Kenya: 5.6% in 2023", "indicator": "growth", "year": 2023, "value": 5.6,
             "source": WDI},
        ],
        "links": [{"kind": "country", "id": "KE", "label": "Kenya", "href": "country.html?cc=KE", "why": "article location"},
                  {"kind": "indicator", "id": "KE:growth", "label": "Real GDP growth, Kenya",
                   "href": "country.html?cc=KE#growth", "why": "country indicator"}],
    }


def seed_state(path, packs):
    st = State(path)
    st.put_packs([(p["id"], f"dg-{p['id']}", "ix+test", p["tier"], 2023, p["cc"], len(p["evidence"]), z(p)) for p in packs])
    return st


class PaidDry(DryTransport):
    """Behaves like a paid transport (reservations, ledger) but answers with the free draft."""
    paid = True
    label = None  # results are stored under the real model name, like AzureTransport

    def __init__(self, confirm=True, fail_ids=()):
        super().__init__()
        self.confirm, self.fail_ids, self.calls = confirm, set(fail_ids), 0

    async def chat(self, model, messages, max_tokens, pack=None, kind="write"):
        self.calls += 1
        if pack["id"] in self.fail_ids:
            raise RuntimeError("http_400")  # rejected before generation: nothing billed
        r = await super().chat(model, messages, max_tokens, pack=pack, kind=kind)
        return Reply(r.text, r.tin, r.tout, usage_confirmed=self.confirm)


class FakeLedger:
    paid = True

    def __init__(self, refuse=False):
        self.reserved, self.completed, self.refuse = [], [], refuse

    def reserve(self, run, microusd):
        if self.refuse:
            raise Halt("ledger_refused_409:another_run_is_unreconciled")
        self.reserved.append((run, microusd))

    def complete(self, run, model, known_calls, tin, tout):
        self.completed.append((run, model, known_calls, tin, tout))


def run(coro):
    return asyncio.run(coro)


class ComposeAndCheck(unittest.TestCase):
    def test_free_draft_passes_checks(self):
        pack = make_pack()
        art = C.compose(pack)
        words, issues = check(pack, art)
        self.assertEqual(blocking(issues), [], issues)
        text = " ".join(p["t"] for p in art["paragraphs"])
        self.assertIn("Kenya's growth", text)  # indicator sentences always name the country
        layers = [p["l"] for p in art["paragraphs"]]
        self.assertEqual(layers[0], "event")

    def test_invented_number_and_stock_phrase_block(self):
        pack = make_pack()
        art = C.compose(pack)
        bad = copy.deepcopy(art)
        bad["paragraphs"][0]["t"] += " Shares jumped 14.2% as the move played a key role."
        rules = {i[0] for i in blocking(check(pack, bad)[1])}
        self.assertIn("N1", rules)
        self.assertIn("S1", rules)

    def test_unknown_citation_blocks(self):
        pack = make_pack()
        art = C.compose(pack)
        art["paragraphs"][0]["c"] = ["h_not_in_pack"]
        self.assertIn("R1", {i[0] for i in blocking(check(pack, art)[1])})

    def test_formatted_value_is_not_read_as_a_year(self):
        pack = make_pack()
        pack["evidence"].append({"eid": "E6", "kind": "commodity", "date": "2023-05-31", "time": "at_time",
                                 "record": "h000000000e", "source": WDI,
                                 "text": "Within 2021, the monthly price was lowest in March (1,948.00 $/mt)."})
        art = {"paragraphs": [{"l": "context", "c": ["h000000000e"],
                               "t": "Within 2021, the monthly price was lowest in March (1,948.00 $/mt)."}], "computed": []}
        self.assertNotIn("N1", {i[0] for i in check(pack, art)[1]})

    def test_stock_summary_sentences_dropped_and_empty_lede_goes_to_review(self):
        self.assertEqual(C.lede_text("Rates held. This paves the way for cuts.", "x"), "Rates held.")
        self.assertEqual(C.plain("It was a pivotal vote."), "It was an important vote.")
        pack = make_pack(summary="This paves the way for growth.")
        pack["headline"] = "A testament to resilience"
        art = C.compose(pack)
        self.assertEqual(art["paragraphs"][0]["t"], "")
        self.assertIn("X0", {i[0] for i in blocking(check(pack, art)[1])})

    def test_archive_defect_sentence_removed(self):
        r = {"text": "On 11 June 2025, the rate was cut to 2%. The rate then stayed at 2% for the remaining 0 months shown."}
        self.assertEqual(C.official_sentence(r), "On 11 June 2025, the rate was cut to 2%.")

    def test_possessive(self):
        self.assertEqual(C.possessive("United States"), "the United States'")
        self.assertEqual(C.possessive("Kenya"), "Kenya's")


class BudgetGuards(unittest.TestCase):
    def test_cap_and_unconfirmed_halt(self):
        b = Budget(0.01)
        r = b.reserve(0.006)
        with self.assertRaises(BudgetExceeded):
            b.reserve(0.005)
        b.settle(r, 0.001, confirmed=False)  # no usage reported: hold the full reservation and halt
        self.assertAlmostEqual(b.held, 0.006)
        with self.assertRaises(Halt):
            b.reserve(0.0001)

    def test_release_returns_reservation(self):
        b = Budget(0.01)
        r = b.reserve(0.009)
        b.release(r)
        b.reserve(0.009)

    def test_shared_ledger_settings_validated(self):
        tok = "t" * 40
        with self.assertRaises(ValueError):
            SharedLedger("https://example.com", tok, "historical-context-backfill")
        with self.assertRaises(ValueError):
            SharedLedger(LEDGER_HOST, "short", "historical-context-backfill")
        with self.assertRaises(ValueError):
            SharedLedger(LEDGER_HOST, tok, "anything-else")
        SharedLedger(LEDGER_HOST, tok, "historical-context-backfill-pilot")


class RunnerBehaviour(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.sqlite")
        self.packs = [make_pack(f"ntest{i:06d}") for i in range(30)]
        self.st = seed_state(self.path, self.packs)

    def tearDown(self):
        self.st.db.close()
        self.tmp.cleanup()

    def runner(self, tr, ledger, budget=1.0, **kw):
        return Runner(self.st, tr, Budget(budget), ledger, model="gpt-4.1-mini", run_id="t/run", rpm=10 ** 9,
                      tpm=10 ** 12, log=lambda *_: None, **kw)

    def test_dry_run_then_resume_skips_done(self):
        work = work_list(self.st, "gpt-4.1-mini")
        self.assertEqual(len(work), 30)
        rep = run(self.runner(DryTransport(), NullLedger(), budget=0).run(work))
        self.assertEqual(rep["pass"], 30)
        self.assertEqual(work_list(self.st, "dry:gpt-4.1-mini"), [])  # unchanged articles are skipped
        self.assertEqual(len(work_list(self.st, "gpt-4.1-mini")), 30)  # ...but free drafts never satisfy a paid run
        self.assertEqual(self.st.open_ledger_runs(), [])

    def test_paid_batches_respect_ledger_call_limit(self):
        led = FakeLedger()
        rep = run(self.runner(PaidDry(), led).run(work_list(self.st, "gpt-4.1-mini")))
        self.assertEqual(rep["pass"], 30)
        self.assertTrue(all(calls <= 100 for _, _, calls, _, _ in led.completed))
        self.assertEqual(len(led.reserved), len(led.completed))
        self.assertGreater(rep["budget"]["spent_usd"], 0)

    def test_unconfirmed_usage_halts_and_leaves_batch_open(self):
        led = FakeLedger()
        rep = run(self.runner(PaidDry(confirm=False), led).run(work_list(self.st, "gpt-4.1-mini")))
        self.assertEqual(rep.get("halted"), 1)
        self.assertEqual(led.completed, [])
        self.assertEqual(len(self.st.open_ledger_runs()), 1)  # paid runs refuse to start until reconciled

    def test_ledger_refusal_stops_cleanly(self):
        tr = PaidDry()
        rep = run(self.runner(tr, FakeLedger(refuse=True)).run(work_list(self.st, "gpt-4.1-mini")))
        self.assertEqual(rep.get("halted"), 1)
        self.assertEqual(tr.calls, 0)

    def test_failed_articles_go_to_queue_without_stopping_batch(self):
        bad = {"ntest000003", "ntest000017"}
        rep = run(self.runner(PaidDry(fail_ids=bad), FakeLedger()).run(work_list(self.st, "gpt-4.1-mini")))
        self.assertEqual(rep["pass"], 28)
        self.assertEqual(rep["error"], 2)
        self.assertEqual(rep["budget"]["held_usd"], 0)  # 4xx: released, not held

    def test_prune_drops_superseded_free_results_but_keeps_paid(self):
        run(self.runner(DryTransport(), NullLedger(), budget=0).run(work_list(self.st, "dry:gpt-4.1-mini")[:10]))
        r = self.runner(PaidDry(), FakeLedger())
        r.run_id = "t/paid"
        run(r.run(work_list(self.st, "gpt-4.1-mini")[:5]))
        self.assertEqual(self.st.prune("some-newer-prompt"), 10)
        self.assertEqual(self.st.db.execute("SELECT COUNT(*) FROM results").fetchone()[0], 5)

    def test_budget_cap_stops_run(self):
        rep = run(self.runner(PaidDry(), FakeLedger(), budget=0.002).run(work_list(self.st, "gpt-4.1-mini")))
        self.assertEqual(rep.get("stopped_budget"), 1)
        self.assertLessEqual(rep["budget"]["spent_usd"], 0.002)


class Export(unittest.TestCase):
    def test_sharded_export_and_review_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            packs = [make_pack(f"ntest{i:06d}") for i in range(12)]
            packs.append(make_pack("ntestempty01", summary="This paves the way for growth."))
            packs[-1]["headline"] = "A testament to resilience"
            st = seed_state(os.path.join(tmp, "s.sqlite"), packs)
            run(Runner(st, DryTransport(), Budget(0), NullLedger(), model="gpt-4.1-mini", run_id="t", rpm=10 ** 9,
                       tpm=10 ** 12, log=lambda *_: None).run(work_list(st, "dry:gpt-4.1-mini")))
            self.assertEqual(export(st, os.path.join(tmp, "o2"), ["gpt-4.1-mini"], log=lambda *_: None)["articles"], 0)
            man = export(st, os.path.join(tmp, "out"), ["dry:gpt-4.1-mini"], gz=True, log=lambda *_: None)
            self.assertEqual(man["articles"], 12)
            self.assertEqual(man["review_queue"], 1)
            k = shard_of("ntest000000")
            with gzip.open(os.path.join(tmp, "out", "context", f"{k}.json.gz")) as f:
                side = json.load(f)["ntest000000"]
            self.assertEqual(side["event_id"], "bf-ntest000000")
            self.assertTrue(all(isinstance(p, str) for p in side["paragraphs"]))  # V2 renderer needs strings
            self.assertEqual(len(side["enrichment"]["layers"]), len(side["paragraphs"]))
            self.assertIsNone(side["enrichment"]["reviewed"])
            st.db.close()


if __name__ == "__main__":
    unittest.main()

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import historical_v3_bis_more as bis
import historical_v3_ember as ember
import historical_v3_faostat as faostat
import historical_v3_queue as queue
import historical_v3_wdi_more as wdi
from historical_v3_common import countries, write_jsonl
from historical_v3_plan import estimate, write_packet

PROVENANCE = ("0" * 64, "2026-12-03", "https://example.test/data")


class ExpansionTests(unittest.TestCase):
    def setUp(self):
        self.info = countries()["GB"]

    def test_wdi_families_require_observed_prior_years_and_deduplicate(self):
        for spec in wdi.INDICATORS:
            with self.subTest(family=spec.family):
                level = spec.milestones[0] if spec.milestones else 1e9 if spec.unit == "usd" else spec.floor
                points = {2000: level / 2, 2001: level / 2, 2002: level * 2}
                rows = list(wdi.build(spec, self.info, points, 2002, 2002, PROVENANCE, set()))
                self.assertEqual(len(rows), 1)
                self.assertEqual(len(rows[0]["facts"]), 3)
                for family in (spec.family, *spec.covered):
                    self.assertFalse(list(wdi.build(spec, self.info, points, 2002, 2002, PROVENANCE,
                                                    {f"wdi-{family}-GB-2002"})))
                del points[2001]
                self.assertFalse(list(wdi.build(spec, self.info, points, 2002, 2002, PROVENANCE, set())))

    def test_bis_families_preserve_frequency_and_do_not_bridge_gaps(self):
        for dataset in bis.DATASETS:
            with self.subTest(family=dataset.family):
                index = 2000 * 12 + dataset.frequency - 1
                points = {index - 2 * dataset.frequency: 99, index - dataset.frequency: 100, index: 110}
                rows = list(bis.build(dataset, self.info, "", points, PROVENANCE, set()))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["date"], "2000-03-31" if dataset.frequency == 3 else "2000-01-31")
                self.assertEqual(len(rows[0]["facts"]), 3)
                del points[index - dataset.frequency]
                self.assertFalse(list(bis.build(dataset, self.info, "", points, PROVENANCE, set())))

    def test_credit_compares_with_same_quarter_and_rejects_gaps(self):
        for dataset in bis.CREDIT_DATASETS:
            with self.subTest(family=dataset.family):
                index = 2000 * 12 + 2
                points = {index - offset: 100 for offset in range(3, 16, 3)}
                points[index] = 110
                row, = bis.build(dataset, self.info, "", points, PROVENANCE, set())
                self.assertIn("Q1 1999", row["facts"][1]["text"])
                del points[index - 6]
                self.assertFalse(list(bis.build(dataset, self.info, "", points, PROVENANCE, set())))

    def test_ember_mixes_use_reported_totals_and_filter_existing_annual_fuel_events(self):
        series = {"Total generation": {"2000": 3, "2001": 4}, "Nuclear": {"2000": 0.3, "2001": 1}}
        provenance = ("https://example.test/data", "0" * 64, "2026-12-04")
        row, = ember.build(self.info, series, "yearly", provenance)
        self.assertIn("25.0%", row["facts"][0]["text"])
        self.assertFalse(list(ember.build(self.info, series, "yearly", provenance, {"eia-nuclear-generation-GB-2001"})))

    def test_queue_matches_cross_workstream_exchange_rate_keys(self):
        external = queue.ExternalIndex([{"draft_id": "fx-gb-gbp-2023-01", "date": "2023-01-31"}])
        row = {"id": "test", "event_id": "bis-bilateral-fx-GB-2023-01", "date": "2023-01-31",
               "headline_seed": "A different headline", "dedup_keys": ["bis-more|bilateral-fx|GB|2023-01"]}
        self.assertTrue(external.match(row))
        row["dedup_keys"] = ["bis-more|effective-fx|GB|2023-01"]
        self.assertFalse(external.match(row))

    def test_faostat_uses_material_production_and_skips_shared_cereal_events(self):
        wheat = {2000: 1_000_000, 2001: 1_100_000, 2002: 1_500_000}
        row, = faostat.build(self.info, "15", wheat, "0" * 64, "2026-12-04", set())
        self.assertIn("1,500,000.0 metric tonnes", row["facts"][0]["text"])
        self.assertFalse(list(faostat.build(self.info, "15", wheat, "0" * 64, "2026-12-04",
                                             {"wdi-cereal-output-GB-2002"})))
        wood, = faostat.build(self.info, "1872", wheat, "0" * 64, "2026-12-04", set(),
                              mode="forestry", element="Export quantity")
        self.assertIn("1,500,000.0 cubic metres", wood["facts"][0]["text"])

    def test_limit_prioritizes_coverage_gaps(self):
        wheat = {2000: 1_000_000, 2001: 1_100_000, 2002: 1_500_000}
        gb, = faostat.build(self.info, "15", wheat, "0" * 64, "2026-12-04", set())
        tn, = faostat.build(countries()["TN"], "15", wheat, "0" * 64, "2026-12-04", set())
        self.assertEqual(queue.prioritize_coverage([gb, tn], [gb], 1), [tn])

    def test_queue_deduplication_cost_and_repeatable_packets(self):
        spec = wdi.INDICATORS[0]
        row, = wdi.build(spec, self.info, {2000: 200, 2001: 300, 2002: 800}, 2002, 2002, PROVENANCE, set())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            write_jsonl(path / "pool.jsonl.gz", [])
            write_jsonl(path / "new.jsonl.gz", [row, row])
            rows, rejected = queue.select([path / "new.jsonl.gz"], path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rejected, {"duplicate": 1})
            for batch in queue.batches(rows * 211):
                self.assertLessEqual(len(batch), queue.MAX_CALLS)
                self.assertLessEqual(estimate(batch)[queue.MODEL]["ceiling_microusd"], queue.MAX_MICROUSD)
            left, right = path / "left", path / "right"
            left.mkdir()
            right.mkdir()
            a, am = write_packet("v3-batch-0128", rows, "test", directory=left)
            b, bm = write_packet("v3-batch-0128", rows, "test", directory=right)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            self.assertEqual(am.read_bytes(), bm.read_bytes())
            self.assertEqual(json.loads(am.read_text())["packet_sha256"], hashlib.sha256(a.read_bytes()).hexdigest())
            write_jsonl(path / "pool.jsonl.gz", [row])
            self.assertFalse(queue.select([path / "new.jsonl.gz"], path)[0])

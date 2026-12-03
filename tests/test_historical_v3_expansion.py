import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import historical_v3_bis_more as bis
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

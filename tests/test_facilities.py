import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "facilities"))
import verify_status  # noqa: E402


class Status(unittest.TestCase):
    def run_case(self, cache_rows, layer=None):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "assets/globe").mkdir(parents=True)
            json.dump({"projects": layer or []}, open(t / "assets/globe/projects.json", "w"))
            (t / "cache").mkdir()
            json.dump({"results": {"x": cache_rows}}, open(t / "cache/scale-hydro.json", "w"))
            json.dump({"aliases": {"q:Q9": "lei:ABC"}, "entities": {}}, open(t / "cw.json", "w"))
            json.dump({"facilities": [{"id": "gppd:1", "fuel": "Hydro", "la": 10.0, "lo": 20.0, "last_verified_year": 2017}]},
                      open(t / "p.json", "w"))
            verify_status.verify(t / "p.json", t, t / "cache", t / "cw.json")
            return json.load(open(t / "p.json"))["facilities"][0]

    def row(self, **kw):
        r = {"item": {"value": "http://www.wikidata.org/entity/Q1"}, "coord": {"value": "Point(20.01 10.0)"}, "__checked_at": "2026-12-01"}
        r.update(kw)
        return r

    def test_unmatched_is_not_confirmed(self):
        f = self.run_case([])
        self.assertEqual(f["status"], "reported_operating")
        self.assertIn("not verified", f["status_display"])

    def test_retired_is_historical(self):
        f = self.run_case([self.row(retirement={"value": "2019-01-01"})])
        self.assertEqual(f["status"], "historical")

    def test_owner_by_id_only(self):
        f = self.run_case([self.row(owner={"value": "http://www.wikidata.org/entity/Q9"})])
        self.assertEqual(f["owners_verified"][0]["id"], "lei:ABC")
        self.assertEqual(f["status"], "reported_operating")


if __name__ == "__main__":
    unittest.main()

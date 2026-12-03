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


class Denue(unittest.TestCase):
    def test_bands_and_kinds(self):
        import csv as _csv
        import denue_mx
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            cols = ["CLEE", "NOM_ESTAB", "RAZ_SOCIAL", "CODIGO_ACT", "NOMBRE_ACT", "PER_OCU", "ENTIDAD", "MUNICIPIO", "LATITUD", "LONGITUD",
                    "FECHA_ALTA", "TELEFONO", "CORREOELEC"]
            rows = [["1", "PLANTA A", "ACME SA", "336110", "autos", "251 y más personas", "Puebla", "Puebla", "19.0", "-98.2", "2010-07", "555", "a@b"],
                    ["2", "TALLER", "X", "336110", "autos", "51 a 100 personas", "Puebla", "Puebla", "19.0", "-98.2", "", "", ""],
                    ["3", "AEROPUERTO", "ASA", "488112", "aeropuertos", "31 a 50 personas", "Oaxaca", "Oaxaca", "17.0", "-96.7", "", "", ""]]
            with open(t / "d.csv", "w", encoding="latin-1", newline="") as f:
                w = _csv.writer(f); w.writerow(cols); w.writerows(rows)
            denue_mx.run([t / "d.csv"], t / "o.json")
            o = json.load(open(t / "o.json"))
            self.assertEqual(sorted(x["kind"] for x in o["facilities"]), ["airport", "factory"])
            self.assertNotIn("TELEFONO", json.dumps(o))
            self.assertTrue(all(x["status"] == "active" and x["last_verified"] for x in o["facilities"]))


class OpenSites(unittest.TestCase):
    def test_mrds_never_current(self):
        import json
        from pathlib import Path
        d = json.load(open(Path(__file__).resolve().parents[1] / "data/facilities/sites-mines-mrds.json"))
        self.assertTrue(all("not verified" in f["status"] or f["status"].startswith("Past producer") for f in d["facilities"]))

    def test_airports_listing_wording(self):
        import json
        from pathlib import Path
        d = json.load(open(Path(__file__).resolve().parents[1] / "data/facilities/sites-airports.json"))
        self.assertTrue(all(f["status"].startswith("Listed with scheduled service") for f in d["facilities"]))


class GemPower(unittest.TestCase):
    def test_status_and_owner_links(self):
        import json
        from pathlib import Path
        p = Path(__file__).resolve().parents[1] / "data/facilities/gem-power.json"
        if not p.exists():
            self.skipTest("gem-power.json not built")
        d = json.load(open(p))
        self.assertIn("CC BY-NC 4.0) excluded", d["licence"])
        F = d["facilities"]
        self.assertTrue(all(f["status_code"] in ("operational", "under_construction", "announced", "closed") for f in F))
        self.assertTrue(all(o["id"].startswith(("lei:", "q:")) and "->" in o["via"] for f in F for o in f["owners_verified"]))


class Release2c(unittest.TestCase):
    def test_manifest_counts_add_up(self):
        import json
        from pathlib import Path
        m = json.load(open(Path(__file__).resolve().parents[1] / "data/company-intel/package/manifest.json"))
        r = m.get("release_2c")
        if not r:
            self.skipTest("GEM layer not built")
        self.assertEqual(r["physical_sites_total"], r["power_gem"] + r["power_wri_not_in_gem"] + r["sites"])

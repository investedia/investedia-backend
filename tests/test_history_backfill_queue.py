"""Unit tests for the History backfill queue tools (offline, no network, no model)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/history_backfill"))

import build_queue as Q  # noqa: E402
import hb_common as H  # noqa: E402


SI = {
    "year_target": 1000.0,
    "year_counts": {"2002": 500, "2020": 2000, "2026": 10},
    "country_decade": {"NG": {"2000s": {"articles": 10, "expected": 40.0}},
                       "US": {"2020s": {"articles": 900, "expected": 600.0}}},
    "gdp_musd": {"NG": {"2002": 1000.0}},
    "stress_set": {"NG-2002"},
    "curated": [],
}


def item(**kw):
    base = {"candidate_id": "x", "stable_id": None, "source_key": "sec", "source_ids": [], "date": "2002-05-01",
            "country": "NG", "family": "default-bankruptcy", "event_subtype": "bankruptcy", "entity": "A Corp",
            "entity_id": None, "headline_seed": "A Corp files for bankruptcy", "facts": [],
            "source_url": "https://www.sec.gov/x", "confidence": "high", "date_precision": "day",
            "date_basis": "SEC filing date"}
    base.update(kw)
    return base


class NormUrl(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(H.norm_url("https://projects.worldbank.org/en/projects-operations/project-detail/P121836"),
                         "wb:P121836")
        self.assertEqual(H.norm_url("http://projects.worldbank.org/P075124?lang=en"), "wb:P075124")
        self.assertEqual(H.norm_url("https://d-portal.org/ctrack.html#view=act&aid=XM-DAC-46002-P-BJ-1"),
                         "iati:XM-DAC-46002-P-BJ-1")
        self.assertEqual(H.norm_url("https://www.federalregister.gov/documents/2015/01/08/2015-00096/x"),
                         "fr:2015-00096")
        self.assertEqual(H.norm_url("https://www.sec.gov/Archives/edgar/data/884219/000095017025002962/a.htm"),
                         "sec:884219:000095017025002962")

    def test_dataset_pages_are_not_keys(self):
        self.assertEqual(H.norm_url("https://data.sec.gov/api/xbrl/companyfacts/CIK0001822479.json"), "")
        self.assertEqual(H.norm_url("https://data.worldbank.org/indicator/NY.GDP.MKTP.KD.ZG?locations=SL"), "")


class Families(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(H.family("bankruptcy"), "default-bankruptcy")
        self.assertEqual(H.family("ipo"), "ipo-listing")
        self.assertEqual(H.family("acquisition"), "m-and-a")
        self.assertEqual(H.family("sanctions-executive-action"), "trade-sanctions-policy")
        self.assertEqual(H.family("central-bank-meeting"), "monetary-policy")
        self.assertEqual(H.family("wb-approval-energy"), "project-finance")
        self.assertEqual(H.family("iati-commitment"), "project-finance")
        self.assertEqual(H.family("macro-stress-recession"), "crisis")


class Score(unittest.TestCase):
    def test_formula(self):
        p, parts, reasons = Q.score(item(), SI)
        # gap_year 0.5, gap_country 0.75, significance 1.0 (+0.15 stress, capped)
        self.assertEqual(parts["gap_year"], 0.5)
        self.assertEqual(parts["gap_country"], 0.75)
        self.assertEqual(parts["significance"], 1.0)
        self.assertEqual(p, round(100 * (0.35 * 0.5 + 0.35 * 0.75 + 0.30 * 1.0), 1))
        self.assertTrue(any("WDI stress" in r for r in reasons))

    def test_no_gap_when_over_represented_and_current_year(self):
        p, parts, _ = Q.score(item(date="2026-03-01", country="US"), SI)
        self.assertEqual(parts["gap_year"], 0.0)
        self.assertEqual(parts["gap_country"], 0.0)

    def test_project_size_against_gdp(self):
        it = item(event_subtype="iati-commitment", family="project-finance", amount_usd=10e6)
        _, parts, _ = Q.score(it, SI)       # 10m of a 1bn GDP = 1% -> full significance
        self.assertEqual(parts["significance"], 1.0)
        it = item(event_subtype="iati-commitment", family="project-finance", amount_usd=1e6, country="GH")
        _, parts, _ = Q.score(it, SI)       # no GDP -> amount / 2bn
        self.assertLess(parts["significance"], 0.4)


class Cleaning(unittest.TestCase):
    def test_fedreg_noise_dropped(self):
        rec = {"event_type": "trade-presidential-action", "headline_seed": "x",
               "fedreg": {"title": "The Bicentennial of the United States Patent and Trademark Office, 2002"}}
        self.assertIsNotNone(Q.clean_reason(rec, "fedreg"))
        rec["fedreg"]["title"] = "To Facilitate Positive Adjustment to Competition From Imports of Certain Steel"
        self.assertIsNone(Q.clean_reason(rec, "fedreg"))


class Checks(unittest.TestCase):
    def test_basic_checks(self):
        table = {"NG": {"name": "Nigeria"}}
        self.assertEqual(Q.checks(item(), table), [])
        bad = item(source_url="", entity=None, date="2002", country="ZZ")
        problems = Q.checks(bad, table)
        for p in ("no source URL", "no entity", "no exact date", "country not on the Globe list"):
            self.assertIn(p, problems)


class Dedupe(unittest.TestCase):
    def test_exact_and_near(self):
        idx = Q.Index("published")
        idx.add(aid="h1", draft_id="sec-bankruptcy-1-2002-05-01", urls=["https://www.sec.gov/Archives/edgar/data/1/"
                                                                         "000000000000000001/x.htm"],
                country="NG", fam="default-bankruptcy", subtype="bankruptcy", day="2002-05-02",
                title="A Corp files for bankruptcy protection", entity_keys=["cik:1"])
        exact = item(candidate_id="sec-bankruptcy-1-2002-05-01")
        self.assertEqual(idx.exact(exact)[0], "h1")
        by_url = item(candidate_id="other", source_ids=["sec:1:000000000000000001"])
        self.assertEqual(idx.exact(by_url)[0], "h1")
        near = item(candidate_id="other2", entity_id="cik:1")
        self.assertEqual(idx.near(near)[0], "h1")
        title_only = item(candidate_id="other3", headline_seed="A Corp files for bankruptcy")
        self.assertEqual(idx.near(title_only)[0], "h1")
        far = item(candidate_id="other4", date="2003-05-01", headline_seed="B Corp files for bankruptcy")
        self.assertIsNone(idx.near(far)[0])


class Petition(unittest.TestCase):
    def test_patterns(self):
        a = "On March 1, 2009, Spansion Inc. and certain subsidiaries filed voluntary petitions for relief under chapter 11"
        b = "As previously disclosed, Ampal (the Company) filed a voluntary petition for relief on August 29, 2012 under"
        self.assertEqual(Q.PETITION[0].search(a).group(1), "March 1, 2009")
        self.assertEqual(Q.PETITION[1].search(b).group(4), "August 29, 2012")


class Pilot(unittest.TestCase):
    def test_diverse(self):
        rows = []
        for i, (src, reg, fam, d) in enumerate([("fedreg", "asia", "trade-sanctions-policy", "2003-01-01"),
                                                ("fedreg", "asia", "trade-sanctions-policy", "2003-02-01"),
                                                ("sec", "na", "default-bankruptcy", "2009-01-01"),
                                                ("wb-projects", "af", "project-finance", "2001-01-01"),
                                                ("iati", "latam", "project-finance", "2005-01-01"),
                                                ("iati", "eu", "m-and-a", "2012-01-01")]):
            rows.append({"id": str(i), "status": "ready", "source_key": src, "region": reg, "family": fam, "date": d,
                         "country": reg, "event_subtype": fam})
        picked = Q.pick_pilot(rows)
        self.assertEqual(len(picked), 4)
        self.assertEqual(len({r["source_key"] for r in picked}), 4)
        self.assertEqual(len({r["region"] for r in picked}), 4)


if __name__ == "__main__":
    unittest.main()

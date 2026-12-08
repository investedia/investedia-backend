"""Tests for the Global Company Intelligence pipeline (tools/companies/intel). Offline and deterministic."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "companies" / "intel"))

from common import norm_domain, norm_name  # noqa: E402
from enrich import (SOURCE_POLICY, WikidataNameIndex, allowed, display_name, exchange_policy_key,  # noqa: E402
                    hq_verification, km, sector_of)
import pipeline  # noqa: E402
import validate  # noqa: E402


def entity(**kw):
    e = {"category": "GENERAL", "name": "Acme Industrial SA", "other_names": [], "jurisdiction": "BR",
         "headquarters": {"country": "BR", "city": "Sao Paulo"}, "registered_office": {"country": "BR", "city": "Sao Paulo"}}
    e.update(kw)
    return e


class Names(unittest.TestCase):
    def test_norm_name_strips_legal_forms_and_accents(self):
        self.assertEqual(norm_name("Banco Bradesco S.A."), "banco bradesco")
        self.assertEqual(norm_name("ACISELSAN ACIPAYAM SELÜLOZ SANAYİ VE TİCARET A.Ş."), "aciselsan acipayam seluloz")
        self.assertEqual(norm_name("Žemaitijos Pienas, AB"), "zemaitijos pienas")

    def test_norm_name_keeps_non_latin_scripts(self):
        self.assertEqual(norm_name("ネクセラファーマ株式会社"), "ネクセラファーマ")
        self.assertEqual(norm_name("日本グッドイヤー株式会社"), "日本グッドイヤー")
        self.assertNotEqual(norm_name("ネクセラファーマ株式会社"), norm_name("日本グッドイヤー株式会社"))
        self.assertEqual(norm_name("בנק הפועלים בע\"מ"), "בנק הפועלים")
        self.assertTrue(norm_name("شركة أرامكو السعودية"))

    def test_norm_domain(self):
        self.assertEqual(norm_domain("https://www.example.com.br/en/about"), "example.com.br")
        self.assertIsNone(norm_domain(None))

    def test_display_name_all_caps(self):
        self.assertEqual(display_name("NESTLE NIGERIA PLC"), "Nestle Nigeria PLC")
        self.assertEqual(display_name("PLDT INC"), "PLDT Inc")
        self.assertEqual(display_name("IRB- BRASIL RESSEGUROSS/A."), "IRB- Brasil Resseguros S/A.")
        self.assertEqual(display_name("Already Mixed Case Ltd"), "Already Mixed Case Ltd")

    def test_display_name_keeps_small_words_lower(self):
        self.assertEqual(display_name("BANCO DO BRASIL SA"), "Banco do Brasil SA")


class Classification(unittest.TestCase):
    def cls(self, **kw):
        return pipeline.classify(entity(**kw), None, {}, False)[0]

    def test_gleif_categories_excluded(self):
        self.assertEqual(self.cls(category="FUND"), "fund")
        self.assertEqual(self.cls(category="RESIDENT_GOVERNMENT_ENTITY"), "government")
        self.assertEqual(self.cls(category="BRANCH"), "branch")

    def test_name_patterns(self):
        self.assertEqual(self.cls(name="XP Fundo de Investimento Imobiliario"), "fund")
        self.assertEqual(self.cls(name="Universidade Federal de Minas"), "education")
        self.assertEqual(self.cls(name="Monterrey Institute of Technology and Higher Education"), "education")
        self.assertEqual(self.cls(name="Prefeitura Municipal de Campinas"), "government")
        self.assertEqual(self.cls(name="Banco Central do Brasil"), "central-bank")
        self.assertEqual(self.cls(name="Acme Securitizadora SA"), "financing-vehicle")
        self.assertEqual(self.cls(name="Nemocnice Nový Jičín a.s."), "public-institution")
        self.assertEqual(self.cls(name="VGI Partners Global Investments Limited"), "investment-company")
        self.assertEqual(self.cls(name="IS Menkul Kiymet Yatirim Ortakligi A.S."), "fund")
        self.assertEqual(self.cls(name="SUMMIT ISSUER (RF) LTD"), "financing-vehicle")
        self.assertEqual(self.cls(name="Centrafin Asset Rentals (RF) Limited"), "financing-vehicle")
        self.assertEqual(self.cls(name="REALFIN COLLECTIVE INVESTMENT SCHEMES (RF)"), "financing-vehicle")
        self.assertEqual(self.cls(name="EURO TREND YATIRIM ORTAKLIĞI ANONİM ŞİRKETİ"), "financing-vehicle")
        self.assertEqual(self.cls(name="Türk Hava Yolları Anonim Ortaklığı"), "commercial")
        self.assertEqual(self.cls(name="D Varlik Kiralama Anonim Şirketi"), "financing-vehicle")
        self.assertEqual(self.cls(name="RENEW GREEN (UP ONE) PRIVATE LIMITED"), "project-or-holding-vehicle")
        self.assertEqual(self.cls(name="Technology ONE Limited"), "commercial")
        self.assertEqual(self.cls(name="One NZ"), "commercial")
        self.assertEqual(self.cls(name="Equity Trustees Limited"), "commercial")
        self.assertEqual(self.cls(name="THE Trustee for Charter Hall Retail Reit"), "project-or-holding-vehicle")
        self.assertEqual(self.cls(name="Tele – Polska Holding Spółka Akcyjna"), "commercial")
        self.assertEqual(self.cls(name="DB (Malaysia) Nominee (Asing) Sdn. Bhd."), "project-or-holding-vehicle")
        self.assertEqual(self.cls(name="3M INDIA LIMITED"), "commercial")
        self.assertEqual(self.cls(name="Navig8 Topco Holdings Inc"), "project-or-holding-vehicle")

    def test_commercial(self):
        self.assertEqual(self.cls(), "commercial")
        self.assertEqual(self.cls(name="Vale S.A."), "commercial")

    def test_offshore_vehicle_without_evidence(self):
        e = entity(jurisdiction="KY", headquarters={"country": "KY", "city": "George Town"}, registered_office={"country": "KY", "city": "George Town"})
        self.assertEqual(pipeline.classify(e, None, {}, False)[0], "offshore-vehicle")
        self.assertEqual(pipeline.classify(e, {"types": []}, {}, False)[0], "commercial")

    def test_wikidata_bad_types(self):
        wd = {"types": ["Q1"]}
        self.assertEqual(pipeline.classify(entity(), wd, {"Q1": "municipality of the Czech Republic"}, False)[0], "non-commercial")
        self.assertEqual(pipeline.classify(entity(), {"types": ["Q1", "Q2"]}, {"Q1": "municipality", "Q2": "business"}, False)[0], "commercial")


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.d = pipeline.DupIndex({("bradesco", "BR"), ("vale", "BR"), ("marfrig", "BR"), ("banco do brasil", "BR")})

    def test_exact_and_contained(self):
        self.assertIn("same normalised name", self.d.check(["Vale S.A."], "BR"))
        self.assertIn("possible duplicate", self.d.check(["Banco Bradesco S.A."], "BR"))
        self.assertIn("possible duplicate", self.d.check(["Marfrig Global Foods"], "BR"))

    def test_country_name_counts_as_generic(self):
        d = pipeline.DupIndex({("nestle", "NG")})
        self.assertIn("possible duplicate", d.check(["Nestle Nigeria Plc"], "NG", "Nigeria"))

    def test_distinct_extra_words_are_not_duplicates(self):
        d = pipeline.DupIndex({("vale", "BR"), ("toyota", "JP")})
        self.assertIsNone(d.check(["Vale Fertilizantes"], "BR"))
        self.assertIsNone(d.check(["Toyota Tsusho Corporation"], "JP"))

    def test_other_country_or_name_is_new(self):
        self.assertIsNone(self.d.check(["Vale S.A."], "CA"))
        self.assertIsNone(self.d.check(["Raizen S.A."], "BR"))


class Rights(unittest.TestCase):
    def test_policy(self):
        self.assertTrue(allowed("GLEIF"))
        self.assertTrue(allowed("Wikidata"))
        for k in ("CVM", "ASX", "NGX", "Borsa Istanbul / KAP", "NSE Kenya", "GSE Ghana", "BRVM"):
            self.assertFalse(allowed(k), k)
        self.assertFalse(allowed("unknown-exchange"))

    def test_exchange_keys(self):
        self.assertEqual(exchange_policy_key("Nigerian Exchange (NGX)"), "NGX")
        self.assertEqual(exchange_policy_key("Borsa Istanbul (KAP disclosure platform)"), "Borsa Istanbul / KAP")
        self.assertEqual(exchange_policy_key("CVM Categoria A"), "CVM")

    def test_cvm_note_mentions_share_alike(self):
        self.assertIn("4.4", SOURCE_POLICY["CVM"]["note"])


class Status(unittest.TestCase):
    hq = {"lat": 1.0, "lon": 2.0}
    ok = {"state": "single-source"}

    def test_ladder(self):
        s = pipeline.decide_status
        self.assertEqual(s("fund", 9, "FULLY_CORROBORATED", True, True, self.hq, self.ok, None, False), "discovered")
        self.assertEqual(s("commercial", 3, "FULLY_CORROBORATED", True, True, self.hq, self.ok, None, False), "discovered")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", False, True, self.hq, self.ok, None, False), "candidate")
        self.assertEqual(s("commercial", 5, "PARTIALLY_CORROBORATED", True, True, self.hq, self.ok, None, False), "candidate")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", True, True, None, self.ok, None, False), "verified")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", True, True, self.hq, self.ok, "dup", False), "verified")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", True, True, self.hq, self.ok, None, True), "verified")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", True, True, self.hq, {"state": "conflict"}, None, False), "verified")
        self.assertEqual(s("commercial", 5, "FULLY_CORROBORATED", True, True, self.hq, self.ok, None, False), "publication_ready")


class Geography(unittest.TestCase):
    def test_km(self):
        self.assertAlmostEqual(km({"lat": 0, "lon": 0}, {"lat": 0, "lon": 1}), 111.2, delta=0.5)
        self.assertIsNone(km(None, {"lat": 0, "lon": 0}))

    def test_hq_verification(self):
        sp = {"lat": -23.55, "lon": -46.63}
        self.assertEqual(hq_verification(sp, {"lat": -23.6, "lon": -46.7}, None)["state"], "two-sources-agree")
        self.assertEqual(hq_verification(sp, {"lat": -22.9, "lon": -43.2}, None)["state"], "conflict")
        self.assertEqual(hq_verification(sp, None, None)["state"], "single-source")
        self.assertTrue(hq_verification(sp, None, {"lat": -22.9, "lon": -43.2})["registered_office_differs"])


class Sectors(unittest.TestCase):
    def test_sector_mapping(self):
        self.assertEqual(sector_of(["economics of banking"])[0], "Banking & fintech")
        self.assertEqual(sector_of(["brewing industry"])[0], "Agriculture & food")
        self.assertEqual(sector_of(["Extração Mineral"])[0], "Mining & metals")
        self.assertEqual(sector_of([], "Turkcell Iletisim Hizmetleri")[0], "Telecoms")
        self.assertEqual(sector_of([], "Acme")[0], None)


class NameIndex(unittest.TestCase):
    def test_unique_only(self):
        d = {"Q1": {"label": "Ayala Corporation"}, "Q2": {"label": "Twin Co"}, "Q3": {"label": "Twin Co."}}
        ix = WikidataNameIndex([("Q1", "PH"), ("Q2", "PH"), ("Q3", "PH")], d)
        self.assertEqual(ix.get(["AYALA CORPORATION"], "PH"), "Q1")
        self.assertIsNone(ix.get(["Twin Co"], "PH"))
        self.assertIsNone(ix.get(["Ayala Corporation"], "SG"))


class Validation(unittest.TestCase):
    def good(self, **kw):
        r = {"id": "lei:X", "name": "Acme", "legal_name": "ACME SA", "iso2": "PH", "status": "publication_ready", "class": "commercial",
             "duplicate": None, "hq": {"lat": 14.5, "lon": 121.0, "source": "Wikidata P159/P625 (CC0)", "verification": {"state": "single-source"}},
             "evidence": [{"source": "GLEIF Golden Copy L1", "policy": "GLEIF", "counts": True}, {"source": "Wikidata", "policy": "Wikidata", "counts": True}],
             "ids": {"lei": "X"}, "rights": {"identity": "CC0"}, "needs": []}
        r.update(kw)
        return r

    def test_passes(self):
        self.assertEqual(validate.problems(self.good()), [])

    def test_catches_problems(self):
        self.assertTrue(validate.problems(self.good(hq={"lat": 999, "lon": 0, "verification": {"state": "single-source"}})))
        self.assertTrue(validate.problems(self.good(evidence=[{"source": "CVM", "policy": "CVM", "counts": True}])))
        self.assertTrue(validate.problems(self.good(duplicate="x")))
        self.assertTrue(validate.problems(self.good(**{"class": "fund"})))
        self.assertTrue(validate.problems(self.good(name="")))
        self.assertTrue(validate.problems(self.good(needs=["review: HQ sources conflict"])))


class Batches(unittest.TestCase):
    def test_balanced_selection_is_deterministic_and_capped(self):
        import batches
        rows = []
        for cc, n, g in (("BR", 50, "Latin America"), ("NG", 3, "Africa"), ("PH", 10, "Southeast Asia")):
            rows += [{"id": f"{cc}{i}", "iso2": cc, "group": g, "relevance": 5, "name": f"{cc}{i}", "status": "publication_ready"} for i in range(n)]
        a = batches.select(rows, target=30, cap=lambda cc, g: 12)
        b = batches.select(list(reversed(rows)), target=30, cap=lambda cc, g: 12)
        self.assertEqual([r["id"] for r in a], [r["id"] for r in b])
        cnt = {cc: sum(r["iso2"] == cc for r in a) for cc in ("BR", "NG", "PH")}
        self.assertEqual(cnt, {"BR": 12, "NG": 3, "PH": 10})


if __name__ == "__main__":
    unittest.main()

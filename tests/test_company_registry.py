"""Tests for release verification, release batches, the hierarchical registry and ID-based links (tools/companies/intel).
Offline and deterministic."""
import re
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "companies" / "intel"))

import hierarchy  # noqa: E402
import links_ids  # noqa: E402
import logos  # noqa: E402
import release  # noqa: E402
import release_batches  # noqa: E402


def gleif(lei="L1", cc="CZ", status="ISSUED", validation="FULLY_CORROBORATED", other=None):
    return {"lei": lei, "name": "X", "other_names": other or [], "lei_status": status, "validation": validation,
            "headquarters": {"country": cc}, "registered_office": {"country": cc}, "lei_updated": "2026-11-01"}


def rec(id_="lei:L1", name="Acme Works", tier="A: registry + Wikidata", iso2="CZ", parent=None, rel=None, **kw):
    r = {"id": id_, "name": name, "legal_name": name, "iso2": iso2, "country": iso2, "group": "Eastern Europe", "tier": tier,
         "ids": {"lei": id_.split(":", 1)[1], "wikidata": kw.pop("qid", None)}, "status": "publication_ready", "relevance": 5,
         "parent": parent, "relationships": rel or {"gleif_children": {"direct": 0, "ultimate": 0}},
         "hq": {"city": "Prague", "lat": 50.08, "lon": 14.43, "verification": {"state": "two-sources-agree"}},
         "sector": "Industrials", "sector_source": "industry", "links": {"projects": []}, "class": "commercial"}
    r.update(kw)
    return r


class Lanes(unittest.TestCase):
    def test_ready_tiers(self):
        for t in ("A: x", "B: x", "C: x"):
            self.assertEqual(release.lane(rec(tier=t), gleif())[0], "ready")

    def test_registry_holds(self):
        self.assertEqual(release.lane(rec(), None)[0], "hold-registry")
        self.assertEqual(release.lane(rec(), gleif(status="LAPSED"))[0], "hold-registry")
        self.assertEqual(release.lane(rec(), gleif(validation="PARTIALLY_CORROBORATED"))[0], "hold-registry")
        self.assertEqual(release.lane(rec(), gleif(cc="SK"))[0], "hold-registry")

    def test_subsidiary_with_resolved_parent_is_ready(self):
        r = rec(tier="D: registry + subsidiary", parent={"lei": "P1", "name": "Parent AG"},
                rel={"gleif_ultimate_parent": "P1", "gleif_children": {"direct": 0}})
        self.assertEqual(release.lane(r, gleif(), {"P1": {"name": "Parent AG"}})[0], "ready")

    def test_subsidiary_without_parent_is_held(self):
        r = rec(tier="D: registry + subsidiary", parent=None, rel={"gleif_children": {"direct": 0}})
        self.assertEqual(release.lane(r, gleif(), {})[0], "hold-parent")

    def test_vehicle_names_held(self):
        for n in ("BSREP III Knight Holdings (DIFC) Limited", "Citicorp Capital Markets S A", "Asambe Taxi Finance 1 (Pty) Ltd", "Msrei JSF GP I-a PTE. Limited"):
            r = rec(name=n, tier="D: x", parent={"lei": "P1", "name": "P"}, rel={"gleif_ultimate_parent": "P1"})
            self.assertEqual(release.lane(r, gleif(), {"P1": {}})[0], "hold-vehicle", n)

    def test_non_latin_vehicle_caught_via_script_or_other_names(self):
        r = rec(name="رويال هولدنجز (دي اي اف سي) ليميتد", tier="D: x", parent={"lei": "P1", "name": "P"}, rel={"gleif_ultimate_parent": "P1"})
        self.assertEqual(release.lane(r, gleif(), {"P1": {}})[0], "hold-vehicle")
        r2 = rec(name="Компания", tier="D: x", parent={"lei": "P1", "name": "P"}, rel={"gleif_ultimate_parent": "P1"})
        self.assertEqual(release.lane(r2, gleif(other=["Royal Holdings Limited"]), {"P1": {}})[0], "hold-vehicle")

    def test_tier_b_bond_issuer_held_but_banks_kept(self):
        self.assertEqual(release.lane(rec(name="Fortescue Treasury Pty Ltd", tier="B: x"), gleif())[0], "hold-vehicle")
        self.assertEqual(release.lane(rec(name="Economy Bank for Investment and Finance", tier="B: x"), gleif())[0], "ready")

    def test_issuer_only_tier_b_held(self):
        self.assertEqual(release.lane(rec(name="Jet 3 Sigma, a.s.", tier="B: x", relevance=4), gleif())[0], "hold-issuer-only")
        self.assertEqual(release.lane(rec(name="Agel CZ A.s.", tier="B: x", relevance=7), gleif())[0], "ready")

    def test_manual_holds(self):
        release.MANUAL_HOLDS[("example bank inc.", None)] = "shared registry id"
        self.assertEqual(release.lane(rec(name="Example Bank Inc."), gleif())[0], "hold-review")

    def test_flags(self):
        f = release.flags(rec(name="بنك", sector=None, logo={"file": "x.png"}), gleif())
        self.assertIn("needs-latin-name", f)
        self.assertIn("sector-missing", f)
        self.assertIn("logo-licence-pending", f)

    def test_rights_hold_and_not_reproduced(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            l1 = d / "l1.json"; json.dump({"entities": {"A": gleif("A"), "B": gleif("B")}}, open(l1, "w"))
            m = d / "m.json"
            json.dump({"companies": [rec("lei:A", internal_evidence=[{"source": "Borsa Istanbul (KAP disclosure)"}]),
                                     rec("lei:B")]}, open(m, "w"))
            fresh = d / "fresh.json"; json.dump({"companies": []}, open(fresh, "w"))
            release.main(l1, d / "out", [m], fresh)
            rows = {r["id"]: r for r in json.load(open(d / "out/release-lanes.json"))}
            self.assertEqual(rows["lei:A"]["lane"], "hold-rights")
            self.assertEqual(rows["lei:B"]["lane"], "ready")
            self.assertIn("not-reproduced-3dec", rows["lei:B"]["flags"])


class Batches(unittest.TestCase):
    def _run(self, cap):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ents = {f"N{i}": gleif(f"N{i}") for i in range(5)}
            ents["AF"] = gleif("AF", cc="KE")
            json.dump({"entities": ents}, open(d / "l1.json", "w"))
            json.dump({"companies": []}, open(d / "m.json", "w"))
            new = [rec(f"lei:N{i}", name=f"Company {i}") for i in range(5)] + [rec("lei:AF", name="Kenya Co", iso2="KE", group="Africa", relevance=4)]
            json.dump({"companies": new}, open(d / "fresh.json", "w"))
            (d / "out").mkdir()
            json.dump([], open(d / "out/release-lanes.json", "w"))
            release_batches.main(d / "l1.json", d / "fresh.json", d / "out", cap, [d / "m.json"])
            return json.load(open(d / "out/release-batch-2.json")), json.load(open(d / "out/release-batches-report.json"))

    def test_no_cap_keeps_every_verified_company(self):
        b2, rep = self._run(None)
        self.assertEqual(b2["count"], 6)
        self.assertEqual(rep["over_cap"], {})

    def test_priority_region_first(self):
        b2, _ = self._run(None)
        self.assertEqual(b2["companies"][0]["iso2"], "KE")

    def test_cap_only_for_previews(self):
        b2, rep = self._run(2)
        self.assertEqual(rep["over_cap"], {"CZ": 3})


class Hierarchy(unittest.TestCase):
    def test_roles(self):
        sub = {"gleif_direct_parent": "P", "gleif_ultimate_parent": "P", "gleif_children": {"direct": 0}}
        self.assertEqual(hierarchy.role_of(rec(rel={"gleif_children": {"direct": 0}}), 0)[0], "independent")
        self.assertEqual(hierarchy.role_of(rec(rel={"gleif_children": {"direct": 3}}), 0)[0], "parent")
        self.assertEqual(hierarchy.role_of(rec(rel=sub), 0)[0], "local_entity")
        self.assertEqual(hierarchy.role_of(rec(rel=dict(sub, gleif_children={"direct": 2})), 0)[0], "operating_subsidiary")
        self.assertEqual(hierarchy.role_of(rec(name="John Deere Asia (Singapore) Pte Ltd", rel=dict(sub, gleif_children={"direct": 1})), 0)[0],
                         "regional_hq")
        self.assertEqual(hierarchy.role_of(rec(name="AMS Middle East FZE", rel=sub), 0)[0], "regional_hq")
        self.assertEqual(hierarchy.role_of(rec(rel=sub, **{"class": "branch"}), 0)[0], "branch")

    def test_build_groups_ids_relationships_and_dense_collapse(self):
        with tempfile.TemporaryDirectory() as d:
            ci = Path(d); (ci / "work").mkdir(); (ci / "raw").mkdir()
            json.dump({"P": {"name": "PARENT GROUP PLC", "country": "GB"}}, open(ci / "work/gleif-parents.json", "w"))
            (ci / "work/wd-lei.tsv").write_text("?item\t?lei\n<http://www.wikidata.org/entity/Q9>\t\"P\"\n")
            json.dump({"companies": [{"q": "Q9", "n": "Parent Group", "la": 51.5, "lo": -0.1, "city": "London", "s": "Industrials"}]},
                      open(ci / "raw/companies-wd.json", "w"))
            sub = {"gleif_direct_parent": "P", "gleif_ultimate_parent": "P", "gleif_children": {"direct": 0}}
            rows = [rec(f"lei:S{i}", name=f"Site {i} Private Limited", iso2="IN", rel=sub) for i in range(hierarchy.DENSE + 2)]
            rows.append(rec("lei:OP", name="Parent Operations Poland,", iso2="PL", sector=None, rel=dict(sub, gleif_children={"direct": 4})))
            rows.append(rec("lei:SOLO", name="Solo Industries", rel={"gleif_children": {"direct": 0}}))
            json.dump({"companies": rows}, open(ci / "b.json", "w"))
            s = hierarchy.build(ci, [ci / "b.json"], ci / "reg")
            ents = {e["id"]: e for e in json.load(open(ci / "reg/entities.json"))["entities"]}
            self.assertEqual(len(ents), len(rows))
            self.assertEqual(ents["lei:OP"]["relationship"]["ultimate_parent_id"], "lei:P")
            self.assertEqual(ents["lei:OP"]["role"], "operating_subsidiary")
            self.assertEqual(ents["lei:OP"]["sector"], "Industrials")
            self.assertTrue(ents["lei:OP"]["sector_source"].startswith("inherited from parent group"))
            self.assertTrue(ents["lei:OP"]["description"]["text"].startswith("Parent Operations Poland is"))
            self.assertIsNone(ents["lei:SOLO"]["relationship"])
            self.assertEqual(ents["lei:S0"]["globe"], "collapsed")
            self.assertEqual(ents["lei:OP"]["globe"], "point")
            g = json.load(open(ci / "reg/groups.json"))["groups"][0]
            self.assertEqual(g["parent"]["name"], "Parent Group")
            self.assertEqual(g["parent"]["investedia_id"], "q:Q9")
            self.assertEqual(g["presence"], {"countries": 2, "entities": hierarchy.DENSE + 3})
            gl = json.load(open(ci / "reg/globe-groups.json"))["groups"][0]
            self.assertEqual(gl["c"], [["IN", hierarchy.DENSE + 2]])
            self.assertEqual(s["collapsed_into_country_nodes"], hierarchy.DENSE + 2)
            # enrichment: sector inherited from the parent group and labelled; description built from registry facts only
            self.assertEqual(ents["lei:SOLO"]["description"]["source"], "composed from registry facts (GLEIF Level 1/2, CC0)")
            op = dict(ents["lei:OP"])
            self.assertIn("operating subsidiary of Parent Group", op["description"]["text"])


class Logos(unittest.TestCase):
    def test_licence_allow_list(self):
        ok = lambda lic: logos.classify({"LicenseShortName": {"value": lic}})[0]  # noqa: E731
        for lic in ("Public domain", "PD-textlogo", "CC0", "CC BY-SA 4.0", "CC BY 3.0"):
            self.assertEqual(ok(lic), "ok", lic)
        for lic in ("Fair use", "Copyrighted", ""):
            self.assertEqual(ok(lic), "hold", lic)
        self.assertEqual(logos.classify(None)[0], "hold")
        self.assertEqual(logos.classify({"LicenseShortName": {"value": "CC0"}, "NonFree": {"value": "true"}})[0], "hold")


class IdLinks(unittest.TestCase):
    def test_listing_normalisation(self):
        self.assertEqual(links_ids.news_listing({"asset": {"id": "EQ:XHKG:9992"}}), ("HK", "9992"))
        self.assertEqual(links_ids.news_listing({"ticker": "0005.HK"}), ("HK", "5"))
        self.assertIsNone(links_ids.news_listing({"ticker": None, "unresolved": "no-ticker"}))
        self.assertEqual(links_ids.exchange_cc("Tokyo Stock Exchange"), "JP")

    def test_links_only_on_exact_listing(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); reg = d / "reg"; reg.mkdir(); fe = d / "fe"; (fe / "assets/globe").mkdir(parents=True)
            json.dump({"entities": [{"id": "lei:A", "ids": {"wikidata": "Q1"}}, {"id": "lei:B", "ids": {"wikidata": "Q2"}}]},
                      open(reg / "entities.json", "w"))
            json.dump({"groups": []}, open(reg / "groups.json", "w"))
            json.dump({"Q1": {"listings": [["Tokyo Stock Exchange", "9984"]]}, "Q2": {"listings": [["Hong Kong Stock Exchange", "9984"]]}},
                      open(d / "wd.json", "w"))
            json.dump({"articles": [{"id": "n1", "published_at": "2026-12-01", "entities": [
                {"kind": "company", "name": "SoftBank", "ticker": "9984.T"},
                {"kind": "company", "name": "Unknown", "ticker": None, "unresolved": "no-ticker"}]}]},
                      open(fe / "assets/globe/news-archive.json", "w"))
            json.dump([{"event_id": "e1", "companies": ["lei:B", "free text"]}], open(d / "ev.json", "w"))
            r = links_ids.link(reg, d / "wd.json", fe, d / "ev.json")
            news = json.load(open(reg / "links-news.json"))["by_entity"]
            self.assertEqual(list(news), ["lei:A"])
            self.assertEqual(r["event_links"], 1)


if __name__ == "__main__":
    unittest.main()


class Offices(unittest.TestCase):
    def test_registered_office_kept_apart(self):
        gl = {"registered_office": {"city": "NEW DELHI", "country": "IN", "postal": "110001"},
              "headquarters": {"city": "Gurgaon", "country": "IN", "postal": "122002"}}
        o = hierarchy.office_of("operating_subsidiary", gl)
        self.assertEqual(o["type"], "subsidiary_headquarters")
        self.assertFalse(o["registered_office_same_as_hq"])
        self.assertEqual(o["registered_office_only"]["city"], "NEW DELHI")

    def test_spelling_variants_are_same_city(self):
        gl = {"registered_office": {"city": "TALLINN", "country": "EE"}, "headquarters": {"city": "Tallin", "country": "EE"}}
        self.assertTrue(hierarchy.office_of("parent", gl)["registered_office_same_as_hq"])
        gl = {"registered_office": {"city": "東京都", "country": "JP"}, "headquarters": {"city": "東京都", "country": "JP"}}
        self.assertTrue(hierarchy.office_of("parent", gl)["registered_office_same_as_hq"])

    def test_types(self):
        self.assertEqual(hierarchy.office_of("parent", None)["type"], "global_headquarters")
        self.assertEqual(hierarchy.office_of("regional_hq", None)["type"], "regional_headquarters")
        self.assertEqual(hierarchy.office_of("branch", None)["type"], "branch")


class SectorAudit(unittest.TestCase):
    def test_strong_and_excluded(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "companies" / "intel"))
        import sector_audit
        rows = sector_audit.audit([
            {"q": "Q1", "n": "Allianz SE", "s": "Banking & fintech", "i": "insurance", "d": "multinational insurance company"},
            {"q": "Q2", "n": "HIVE", "s": "AI & software", "i": "cryptocurrency mining", "d": "cryptocurrency mining company"},
            {"q": "Q3", "n": "Some Bank", "s": "Banking & fintech", "i": "bank", "d": "bank offering insurance"}])
        self.assertEqual([(r["q"], r["proposed"], r["strength"]) for r in rows], [("Q1", "Insurance", "strong")])


class EventIds(unittest.TestCase):
    def test_bare_ticker_ignored_qualified_linked(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            json.dump({"entities": [{"id": "lei:X", "ids": {"wikidata": "Q1"}}]}, open(t / "entities.json", "w"))
            json.dump({"groups": []}, open(t / "groups.json", "w"))
            json.dump({"Q1": {"listings": [["Johannesburg Stock Exchange", "NPN"]]}}, open(t / "wd.json", "w"))
            json.dump({"events": [{"id": "e1", "date": "2024-01-01", "companies": ["NPN"]},
                                  {"id": "e2", "date": "2024-02-01", "companies": ["EQ:XJSE:NPN"]}]}, open(t / "ev.json", "w"))
            links_ids.link(t, t / "wd.json", t, t / "ev.json")
            ix = json.load(open(t / "links-events.json"))["by_entity"]
            self.assertEqual([x["event_id"] for x in ix["lei:X"]], ["e2"])


class Package(unittest.TestCase):
    def test_bucket_stable(self):
        import package
        self.assertEqual(package.bucket("lei:ABC"), package.bucket("lei:ABC"))
        self.assertEqual(len(package.bucket("q:Q1")), 2)


class PrivateStaysPrivate(unittest.TestCase):
    def test_package_never_reads_private(self):
        src = (Path(__file__).resolve().parents[1] / "tools/companies/intel/package.py").read_text()
        self.assertNotIn("private", src.replace("private preview", ""))


class ProvisionalAndSec(unittest.TestCase):
    def test_provisional_tier_is_labelled(self):
        import json
        from pathlib import Path
        E = json.load(open(Path(__file__).resolve().parents[1] / "data/company-intel/registry/entities.json"))["entities"]
        prov = [e for e in E if e["verification"]["level"] == "provisional"]
        self.assertTrue(prov)
        self.assertTrue(all(e["verification"]["note"] for e in prov))

    def test_event_links_use_identifiers_only(self):
        import json
        from pathlib import Path
        L = json.load(open(Path(__file__).resolve().parents[1] / "data/company-intel/ids/links-corporate-events.json"))["links"]
        self.assertTrue(all(v["via"] in ("registry_id", "lei", "wikidata", "cik") for v in L.values()))


ROOT = Path(__file__).resolve().parents[1]


class Batch4OverwriteGuard(unittest.TestCase):
    """Regression (8 Dec 2026): a rerun against an updated registry once overwrote batch 4 with 6 of 288 companies."""

    def test_guard_refuses_to_drop_companies(self):
        import tempfile, sys as _s
        _s.path.insert(0, str(ROOT / "tools/companies/intel"))
        from facility_owner_release import guard_overwrite
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "b.json"
            out.write_text(json.dumps({"companies": [{"id": "lei:A"}, {"id": "lei:B"}]}))
            with self.assertRaises(SystemExit):
                guard_overwrite(out, [{"id": "lei:A"}])
            guard_overwrite(out, [{"id": "lei:A"}, {"id": "lei:B"}, {"id": "lei:C"}])  # growing is fine
            guard_overwrite(out, [{"id": "lei:A"}], allow_shrink=True)

    def test_batch4_in_registry_matches_batch_file(self):
        b = json.load(open(ROOT / "data/company-intel/release/release-batch-4-facility-owners.json"))["companies"]
        reg = json.load(open(ROOT / "data/company-intel/registry/entities.json"))["entities"]
        self.assertEqual({c["id"] for c in b}, {e["id"] for e in reg if e.get("batch") == "release-batch-4-facility-owners"})
        self.assertGreaterEqual(len(b), 288)


class Batch4ReviewRules(unittest.TestCase):
    """8 Dec 2026: lapsed LEIs accepted only with a flag; asset managers keep managed-asset facility links."""
    def setUp(self):
        self.rows = json.load(open(ROOT / "data/company-intel/release/release-batch-4-facility-owners.json"))["companies"]

    def test_lapsed_lei_is_flagged(self):
        lapsed = [r for r in self.rows if any(f.startswith("lei_lapsed") for f in r["release"]["flags"])]
        self.assertTrue(lapsed)
        for r in lapsed:
            self.assertTrue(r["ids"]["lei"])

    def test_asset_managers_label_managed_assets(self):
        for r in self.rows:
            self.assertIn(r["ownership_model"], ("asset_manager", "direct_owner"))
            want = {"asset_manager": "managed_assets", "direct_owner": "direct_ownership"}.get(r["ownership_role"], "indirect_interest")
            self.assertEqual(r["facility_link_type"].split(":")[0], want)  # since 8 Dec 2026 the role decides (parents are indirect)


class Batch6GemOwners(unittest.TestCase):
    """8 Dec 2026: only direct owners of record are ready; indirect holders and sovereign states never are."""
    def test_ready_rows_are_direct_owners(self):
        rows = json.load(open(ROOT / "data/company-intel/release/release-batch-6-gem-owners.json"))["companies"]
        self.assertGreater(len(rows), 500)
        for r in rows:  # indirect holders are published since 8 Dec 2026, but never with direct asset links
            if r["gem_role"] == "direct":
                self.assertTrue(r["links"]["gem_assets"])
            else:
                self.assertEqual(r["links"]["gem_assets"], {})
                self.assertNotEqual(r["ownership_role"], "direct_owner")
                self.assertTrue(r["gem_holdings"]["indirect"])
                self.assertTrue(r["facility_link_type"].startswith(("indirect_interest", "managed_assets")))
            self.assertNotRegex(r["name"], r"(?i)^(the )?(kingdom|republic|state|government) of\b")

    def test_lapsed_lei_never_marks_company_inactive(self):
        rows = json.load(open(ROOT / "data/company-intel/release/release-batch-6-gem-owners.json"))["companies"]
        for r in rows:
            if any(f.startswith("lei_lapsed") for f in r["release"]["flags"]):
                self.assertEqual(r["lifecycle"]["code"], "active_legal_entity")

    def test_no_id_shared_with_batch4(self):
        b4 = {r["id"] for r in json.load(open(ROOT / "data/company-intel/release/release-batch-4-facility-owners.json"))["companies"]}
        b6 = {r["id"] for r in json.load(open(ROOT / "data/company-intel/release/release-batch-6-gem-owners.json"))["companies"]}
        self.assertFalse(b4 & b6)


class OwnershipRolesEverywhere(unittest.TestCase):
    """8 Dec 2026: direct ownership, parents and asset managers kept apart across batch 4 (power) and batch 6 (other assets)."""
    def rows(self, f):
        return json.load(open(ROOT / f"data/company-intel/release/{f}.json"))["companies"]

    def test_batch4_parent_plants_are_not_direct_links(self):
        L = json.load(open(ROOT / "data/company-intel/ids/links-facilities.json"))["links"]
        for r in self.rows("release-batch-4-facility-owners"):
            parent = {f["id"] for f in L[r["id"]]["facilities"] if f["role"] == "parent"}
            self.assertFalse(parent & set(r["links"]["facilities"]), r["id"])
            self.assertEqual(set(r["links"]["facilities_indirect"]), parent)
            if not r["links"]["facilities"]:
                self.assertNotEqual(r["ownership_role"], "direct_owner")

    def test_via_companies_exist(self):
        reg = {e["id"] for e in json.load(open(ROOT / "data/company-intel/registry/entities.json"))["entities"]}
        for f in ("release-batch-4-facility-owners", "release-batch-6-gem-owners"):
            for r in self.rows(f):
                for a in r["gem_holdings"]["indirect"]:
                    for v in a.get("via_in_investedia") or []:
                        self.assertIn(v, reg)
                        self.assertNotEqual(v, r["id"])


class Batch6ReviewRound2(unittest.TestCase):
    """8 Dec 2026: GEM local-script names corroborate lapsed LEIs; CJK names match exactly; state pension bodies excluded."""
    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, str(ROOT / "tools/companies/intel"))
        import facility_owner_release as F
        cls.F = F
        cls.rows = json.load(open(ROOT / "data/company-intel/release/release-batch-6-gem-owners.json"))["companies"]

    def test_cjk_group_and_listed_company_do_not_collide(self):
        self.assertFalse(self.F._same_entity("x", ["新余钢铁股份有限公司"], "新余钢铁集团有限公司"))
        self.assertTrue(self.F._same_entity("x", ["中国华电集团有限公司"], "中国华电集团有限公司"))

    def test_no_social_security_bodies(self):
        bad = [r["id"] for r in self.rows if re.search(r"social security|^anses$|ประกันสังคม", r["name"], re.I)]
        self.assertEqual(bad, [])

    def test_lapsed_rows_keep_active_entity_and_flag(self):
        for r in self.rows:
            if any(f.startswith("lei_lapsed") for f in r["release"]["flags"]):
                self.assertEqual(r["lifecycle"]["code"], "active_legal_entity", r["id"])

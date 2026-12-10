from collections import Counter
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from test_historical_context import REF, article, observation, prepare_package
from historical_context import maximum_microusd, proposal
from historical_context_cost_audit import audit_plan
from historical_context_editorial import EditorialArchive, ERAS, FAMILIES, exact_thread_keys, select_pilot
from historical_context_sources import fact, released_commodity_receipts, released_growth


def row(article_id, **kwargs):
    return article(id=article_id, draft_id=article_id,
                   canonical=f"https://www.investedia.com/history?id={article_id}", body=[], **kwargs)


class HistoricalContextEditorialTest(unittest.TestCase):
    def test_only_dates_matching_the_article_are_removed_and_repeat_is_held(self):
        title = "The company closed its secondary offering (June 2021)"
        first = row("first", headline=title)
        package = prepare_package(first, [])
        data = proposal(package, [], "deterministic_preview")
        edited = EditorialArchive([first]).preview(first, package, data)
        self.assertEqual(edited["after"]["headline"], "The company closed its secondary offering")
        self.assertIn("H2", edited["after"]["headline_rules"])

        repeated = row("same", headline=title)
        self.assertEqual(EditorialArchive([first, repeated]).preview(first, package, data)["after"]["headline"], title)
        wrong_date = row("wrong", headline=title.replace("June", "May"))
        different_package = prepare_package(wrong_date, [])
        self.assertEqual(EditorialArchive([wrong_date]).preview(
            wrong_date, different_package, proposal(different_package, [], "deterministic_preview")
        )["after"]["headline"], wrong_date["headline"])

    def test_background_threshold_preserves_specific_background_and_original_body(self):
        background = {"text": "Generic financing background."}
        released = [row(str(key), background=background) for key in range(51)]
        package = prepare_package(released[0], [])
        data = proposal(package, [], "deterministic_preview")
        self.assertEqual(EditorialArchive(released[:50]).preview(released[0], package, data)
                         ["after"]["background"], background["text"])
        result = EditorialArchive(released).preview(released[0], package, data)
        self.assertEqual(result["after"]["background"], "")
        self.assertEqual(result["after"]["body"], result["before"]["body"])
        self.assertEqual(result["background_archive_occurrences"], 51)
        mixed = row("mixed", background={"text": background["text"] + " The lender signed a new agreement."})
        mixed_package = prepare_package(mixed, [])
        mixed_preview = EditorialArchive([*released, mixed]).preview(
            mixed, mixed_package, proposal(mixed_package, [], "deterministic_preview"))
        self.assertEqual(mixed_preview["after"]["background"], "The lender signed a new agreement.")

    def test_related_links_require_exact_identifiers_and_keep_partial_date_precision(self):
        base = row("base", companies=["cik123"], assets=[], headline="The issuer files its annual report")
        linked = row("linked", companies=["cik123"], headline="The issuer reports its prior revenue",
                     date="2021-05-01", date_precision="month")
        country_only = row("country-only", companies=["cik999"], assets=[], headline="Another issuer files")
        flagged = row("flagged", companies=["cik123"], review_flags=["hold"], headline="Held record")
        duplicate = row("duplicate", companies=["cik123"], headline=base["headline"])
        distant = row("distant", companies=["cik123"], headline="The issuer reports in another decade",
                      date="2000-01-03")
        related, = EditorialArchive([base, linked, country_only, flagged, duplicate, distant]).related(base)
        self.assertEqual(related["id"], "linked")
        self.assertEqual(related["time_relation"], "earlier")
        self.assertIsNone(related["days_from_article"])
        self.assertEqual(related["shared_ids"], ["company:cik123"])
        self.assertEqual(related["url"], linked["canonical"])

    def test_shared_edges_replace_the_local_selector_and_require_snapshot_provenance(self):
        cited = [{"name": "WTO", "url": "https://docs.wto.org/evidence"}]
        base = row("base", companies=["cik123"], sources=cited, batch="historical/test", headline="Original event")
        peer = row("peer", companies=[], sources=cited, batch="historical/test", headline="A related event", date="2021-08-01")
        weak = row("weak", companies=["cik123"], sources=cited, batch="historical/test", headline="Locally inferred")
        proposed = {"id": "peer", "date": peer["date"], "batch": peer["batch"], "shared_id": "wto:DS123",
                    "source": cited[0]["url"], "related_source": cited[0]["url"]}
        entry = {"date": base["date"], "batch": base["batch"], "rows": [proposed]}
        actual, = EditorialArchive([base, peer, weak], relationships={"base": entry}).related(base)
        self.assertEqual(actual["id"], "peer")
        self.assertEqual(actual["shared_ids"], ["wto:DS123"])
        self.assertEqual(actual["relationship_sources"], [cited[0]["url"]] * 2)
        proposed["batch"] = "historical/stale"
        self.assertEqual(EditorialArchive([base, peer, weak], relationships={"base": entry}).related(base), [])

    def test_ownership_interest_requires_review_before_headline_or_link_reuse(self):
        wording = "A fund became the owner of the issuer (June 2021)"
        change = row("stake", event_type="ownership-change", headline=wording)
        peer = row("peer", headline="The issuer reports annual results", date="2021-08-01")
        archive = EditorialArchive([change, peer])
        package = prepare_package(change, [])
        comparison = archive.preview(change, package, proposal(package, [], "deterministic_preview"))
        self.assertIn("ownership_wording_review", comparison["after"]["headline_rules"])
        self.assertEqual(comparison["after"]["headline"], wording)
        self.assertEqual(archive.related(peer), [])

    def test_mapped_futures_and_broad_country_are_not_thread_keys(self):
        asset = {"id": "CM:OJ", "method": "mapping only"}
        candidate = row("commodity", assets=[asset], companies=[], chart={
            "kind": "commodity-monthly", "title": "Orange, monthly average ($/kg)"})
        self.assertEqual(exact_thread_keys(candidate), {"benchmark:orange monthly average kg"})

    def test_same_issuer_context_outweighs_country_statistic(self):
        base = row("listing", category="companies", event_type="listing", companies=["cik123"])
        datum = observation()
        filing = fact("company", {"company:cik123"}, "filing", "2020-04-04", REF, label="same issuer",
                      text="The issuer filed a prior annual report.")
        package = prepare_package(base, [datum, filing])
        difference = EditorialArchive([base]).preview(base, package, proposal(package, [], "deterministic_preview"))
        self.assertEqual(difference["after"]["candidate_context"][0]["evidence_ids"], [filing["id"]])
        only_country = prepare_package(base, [datum])
        self.assertEqual(EditorialArchive([base]).preview(
            base, only_country, proposal(only_country, [], "deterministic_preview")
        )["after"]["candidate_context"], [])

    def test_nonmacro_articles_do_not_get_generic_country_statistics(self):
        base = row("transport", event_type="transport-asset", companies=[], assets=[])
        package = prepare_package(base, [observation()])
        difference = EditorialArchive([base]).preview(base, package, proposal(package, [], "deterministic_preview"))
        self.assertEqual(difference["after"]["candidate_context"], [])

    def test_pilot_reallocates_missing_abstentions_and_keeps_four_per_cell(self):
        targets = [
            {"category": "companies"}, {"event_type": "central-bank-meeting"}, {"category": "markets"},
            {"category": "economy", "event_type": "trade-up"}, {"event_type": "project-finance"},
        ]
        rows, baseline = [], {}
        for era in ERAS:
            for index, dimensions in enumerate(targets):
                for i in range(7):
                    key = f"{era}-{index}-{i}"
                    entries = {"event_type": "earnings", "date": f"{era}-01-01", **dimensions}
                    rows.append(row(key, **entries))
                    baseline[key] = i >= 3 or (era, index) == (2015, 1)
        result = select_pilot(rows, baseline)
        self.assertEqual(len(result), 100)
        self.assertEqual(len({entry["id"] for entry, _, _ in result}), 100)
        self.assertEqual(sum(not ready for _, _, ready in result), 25)
        self.assertEqual(result, select_pilot(rows, baseline))
        from historical_context_editorial import family
        self.assertEqual(Counter((era, family(entry)) for entry, era, _ in result),
                         Counter({(era, group): 4 for era in ERAS for group in FAMILIES}))


class HistoricalContextEvidenceReplayTest(unittest.TestCase):
    def test_growth_fills_only_missing_scope_year_from_matching_chart(self):
        metric = "NY.GDP.MKTP.KD.ZG"
        chart = {"indicator": metric, "unit": "%", "url": f"https://data.worldbank.org/indicator/{metric}?locations=GB",
                 "credit": "Source: World Bank WDI (CC BY 4.0)", "source": "World Bank WDI",
                 "points": [["2001", 1.24], ["2020", 8.0]]}
        existing = fact("economic", {"country:GB"}, metric, "2020", REF, label="Growth", value=2, unit="%")
        published = row("source", macro_charts=[chart])
        mismatched = row("unrelated", countries=["CA"], macro_charts=[chart])
        datum, = released_growth([published, mismatched], [existing])
        self.assertEqual((datum["period"], datum["value"]), ("2001", "1.24"))
        self.assertEqual(datum["source"]["archive_url"], published["canonical"])
        self.assertTrue(datum["retrospective"])

    def test_pink_sheet_requires_a_released_record_exact_benchmark_and_source_receipt(self):
        name = "World Bank Commodity Price Data (The Pink Sheet), monthly prices"
        url = "https://www.worldbank.org/en/research/commodity-markets"
        released = row("pink-brent-2000-02", date="2000-02-01", event_type="commodity-price-episode",
                       assets=["commodity:brent"], sources=[{"name": name, "url": url}])
        packet = {"schema": "investedia.historical-evidence/v3", "event_id": released["draft_id"],
                  "date": released["date"], "date_precision": "month", "confidence": "high",
                  "links": {"assets": ["commodity:brent"]},
                  "sources": [{"id": "S1", "name": name, "url": url, "sha256": "a" * 64,
                               "retrieved_at": "2026-12-03", "rights": {"licence": "CC BY 4.0",
                               "commercial_reuse": True, "attribution": name}}],
                  "facts": [{"id": "F1", "source": "S1", "kind": "event",
                             "text": "The World Bank's monthly commodity price data put the average price of Brent crude oil"
                                     " at $27.70 a barrel in February 2000, compared with $25.38 in January 2000."}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "commodities.jsonl.gz"
            with gzip.open(path, "wt", encoding="utf-8") as file:
                file.write(json.dumps(packet) + "\n")
            self.assertEqual(list(released_commodity_receipts([], [path])), [])
            self.assertEqual(list(released_commodity_receipts(
                [{**released, "assets": ["commodity:wti"]}], [path])), [])
            observation, = released_commodity_receipts([released], [path])
        self.assertEqual((observation["period"], observation["value"], observation["unit"]),
                         ("2000-02", "27.7", "USD per barrel"))
        self.assertEqual(observation["source"]["snapshot_sha256"], "a" * 64)


class HistoricalContextCostAuditTest(unittest.TestCase):
    def test_audit_reconciles_every_cent_of_headroom_to_existing_bound(self):
        package = prepare_package(article(), [observation()])
        packages = [package] * 51
        audit = audit_plan(packages)
        self.assertEqual([batch["articles"] for batch in audit["batches"]], [50, 1])
        self.assertEqual(audit["current_reservation_microusd"],
                         maximum_microusd(packages[:50]) + maximum_microusd(packages[50:]))
        self.assertAlmostEqual(audit["planning_estimate_microusd"] + audit["input_bound_premium_microusd"]
                               + audit["output_bound_premium_microusd"] + audit["rounding_microusd"],
                               audit["current_reservation_microusd"])
        self.assertLessEqual(audit["offline_reachable_selection_bound_microusd"],
                             audit["current_reservation_microusd"])


if __name__ == "__main__":
    unittest.main()

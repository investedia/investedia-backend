"""Build offline article sidecars and coverage from an existing archive snapshot."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def load(path):
    return json.loads(path.read_bytes())


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                         encoding="utf-8")
    temporary.replace(path)


def tokens(text):
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def index_names(registry):
    names = defaultdict(set)
    for section in ("assets", "companies"):
        for key, record in registry[section].items():
            for value in (record.get("name"), record.get("official"), *record.get("names", [])):
                if not value:
                    continue
                words = tokens(value)
                if 2 <= len(words) <= 8:
                    names[words].add(key)
    return {key: next(iter(values)) for key, values in names.items() if len(values) == 1}


def matches(words, names):
    return sorted({names[words[start:end]]
                   for start in range(len(words))
                   for end in range(start + 2, min(len(words), start + 8) + 1)
                   if words[start:end] in names})


def event_links(event_dir):
    links = defaultdict(list)
    for file in sorted(event_dir.glob("*.json")):
        for row in load(file)["events"]:
            links[row["id"]].append(row)
    return links


def existing_entities(observed, registry):
    assets, companies, industries = set(), set(), set()
    for event in observed:
        for record in event.get("assets", []):
            value = record.get("id") if isinstance(record, dict) else record
            if value in registry["assets"]:
                assets.add(value)
            if isinstance(record, dict) and record.get("k") == "sector" and record.get("n"):
                industries.add(record["n"])
        for value in event.get("cos", []):
            if value in registry["assets"]:
                assets.add(value)
            if value in registry["companies"]:
                companies.add(value)
    companies.update(registry["assets"][key]["company"] for key in assets
                     if registry["assets"][key].get("company") in registry["companies"])
    return assets, companies, industries


def archived_assets(directory, registry):
    if directory is None:
        return {}
    result = {}
    for path in directory.glob("n*.json"):
        article = load(path)
        keys = set()
        for row in article.get("entities", []) + article.get("impacts", []):
            asset = row.get("asset")
            if isinstance(asset, dict) and asset.get("id") in registry["assets"]:
                keys.add(asset["id"])
        if keys:
            result[article["id"]] = keys
    return result


def glossary_index(path):
    if path is None:
        return {}
    terms = defaultdict(set)
    for term in load(path):
        for label in [term["label"], *term.get("aliases", [])]:
            phrase = tokens(label)
            if phrase:
                terms[phrase].add(term["id"])
    return {key: next(iter(values)) for key, values in terms.items() if len(values) == 1}


TAXONOMY_PATH = Path(__file__).resolve().parents[1] / "data/historical/taxonomy-v2.json"
ASSET_CLASSES = {"equity": "equities", "fx": "currencies", "commodity": "commodities", "crypto": "crypto"}
THEME_ALIASES = {"ai": ("ai", "artificial intelligence"), "tariffs-trade": ("tariffs", "tariff", "trade restrictions"),
                 "m-and-a": ("merger", "mergers", "acquisitions"), "ipos": ("ipo", "initial public offering"),
                 "labour-markets": ("labour market", "labor market")}


def taxonomy_facets(row, classes, industries, observations, terms, taxonomy):
    limits = taxonomy["per_article_limits"]
    headline = " " + " ".join(tokens(row["h"])) + " "
    themes = [key for key in taxonomy["themes"]
              if any(f" {' '.join(tokens(label))} " in headline
                     for label in THEME_ALIASES.get(key, (key,)))]
    sectors = {sector for sector, subsectors in taxonomy["sectors"].items()
               if any("-".join(tokens(value)) in {sector, *subsectors} for value in industries)}
    types = {x for x in observations if x in taxonomy["event_types"]}
    families = {x for x in observations if x in taxonomy["event_families"]}
    return {
        "section": row.get("c") if row.get("c") in taxonomy["sections"] else None,
        "asset_classes": sorted({ASSET_CLASSES[value] for value in classes
                                 if value in ASSET_CLASSES})[:limits["asset_classes"]],
        "sectors": sorted(sectors)[:limits["sectors"]],
        "theme_candidates": themes[:limits["themes"]],
        "legacy_event_type": next(iter(types)) if len(types) == 1 else None,
        "legacy_event_family": next(iter(families)) if len(families) == 1 else None,
        "glossary_candidates": terms[:limits["glossary_terms"]],
    }


def source_host(value):
    try:
        url = urlsplit(value)
        return url.hostname if url.scheme in {"http", "https"} else None
    except ValueError:
        return None


def reviewed_catalog(directory, known_articles, taxonomy):
    """Read the editorial event contract separately from legacy archive clusters."""
    events = {}
    article_links = defaultdict(list)
    reactions = defaultdict(list)
    comparisons = defaultdict(list)
    for event in load(directory / "events.json"):
        key = event["event_id"]
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key) or key in events:
            raise ValueError(f"{key}: invalid or duplicate event ID")
        if not event.get("verified_by") or not event.get("verified_at") or not any(
                source.get("primary") is True and source_host(source.get("url", "")) and source.get("name")
                for source in event["sources"]):
            raise ValueError(f"{key}: reviewer and primary source required")
        if event["type"] not in taxonomy["event_types"] or (
                event.get("family") is not None and event["family"] not in taxonomy["event_families"]):
            raise ValueError(f"{key}: event type or family is outside the approved taxonomy")
        datetime.strptime(event["date"], "%Y-%m-%d")
        announced = event.get("announced_at")
        if announced and datetime.fromisoformat(announced).utcoffset() is None:
            raise ValueError(f"{key}: announcement timestamp requires an offset")
        events[key] = event
    seen_links = set()
    for row in load(directory / "article_event.json"):
        article, event = row["article_id"], row["event_id"]
        if article not in known_articles or event not in events or (article, event) in seen_links:
            raise ValueError("unknown or duplicate article-event link")
        confidence = row["confidence"]
        if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
            raise ValueError("article-event confidence must be between zero and one")
        seen_links.add((article, event))
        article_links[article].append({"event_id": event, "confidence": confidence})
    reaction_file = directory / "event_reaction.json"
    if reaction_file.is_file():
        for row in load(reaction_file):
            event = events[row["event_id"]]
            if (not event.get("announced_at") or not row.get("source") or not row.get("rights_reference")
                    or not row.get("methodology_version") or not row.get("verified_by")):
                raise ValueError("market reactions require precise timings, verification and distribution rights")
            reactions[row["event_id"]].append(row)
    comparable_file = directory / "comparables.json"
    if comparable_file.is_file():
        for row in load(comparable_file):
            event, comparable = row["event_id"], row["comparable_id"]
            if event == comparable or event not in events or comparable not in events or not row.get("reason"):
                raise ValueError("comparison requires distinct verified events and a reason")
            comparisons[event].append(row)
    return events, article_links, reactions, comparisons


def build(index, registry_path, events, output, glossary=None, reviewed=None, library=None):
    if output.exists():
        raise ValueError("use a new output directory for each snapshot")
    taxonomy = load(TAXONOMY_PATH)
    registry = load(registry_path)
    names = index_names(registry)
    terms = glossary_index(glossary)
    linked = event_links(events)
    stored_assets = archived_assets(library, registry)
    seen = set()
    groups = defaultdict(list)
    months = defaultdict(list)
    source_counts = defaultdict(Counter)
    repeated_ids = 0

    catalog = load(index / "meta.json")
    for page in range(1, catalog["pages"] + 1):
        for row in load(index / f"page-{page}.json"):
            article = row["id"]
            if article in seen:
                repeated_ids += 1
                continue
            seen.add(article)
            published = datetime.fromisoformat(row["t"])
            if published.utcoffset() is None:
                raise ValueError(f"{article}: expected timezone-aware publication timestamp")
            month = published.strftime("%Y-%m")
            headline = tokens(row["h"])
            observed = linked.get(article, [])
            asset_ids, company_ids, industries = existing_entities(observed, registry)
            archive_asset_ids = stored_assets.get(article, set())
            all_asset_ids = asset_ids | archive_asset_ids
            company_ids.update(registry["assets"][key]["company"] for key in archive_asset_ids
                               if registry["assets"][key].get("company") in registry["companies"])
            suggestions = set(matches(headline, names)) - all_asset_ids - company_ids
            # Existing event clusters are provenance, pending canonical event verification.
            clusters = sorted({event["cluster"] for event in observed if event.get("cluster")})
            families = sorted({event["fam"] for event in observed if event.get("fam")})
            urls = sorted({event["url"] for event in observed if source_host(event.get("url", ""))})
            classes = sorted({registry["assets"][key]["class"] for key in all_asset_ids
                              if registry["assets"][key].get("class")})
            industries.update(item["sector"] for key in company_ids | all_asset_ids
                              if (item := registry["companies"].get(key, registry["assets"].get(key, {}))).get("sector"))
            concepts = sorted({terms[headline[start:end]]
                               for start in range(len(headline))
                               for end in range(start + 1, min(len(headline), start + 8) + 1)
                               if headline[start:end] in terms})[:taxonomy["per_article_limits"]["glossary_terms"]]
            result = {"article_id": article, "published_at": row["t"],
                      "source": {"name": row.get("s") or None, "urls": urls},
                      "country_label": row.get("n") or None, "region": row.get("g") or None,
                      "category": row.get("c") or None, "event_families": families, "asset_classes": classes,
                      "industries": sorted(industries), "assets": sorted(all_asset_ids), "companies": sorted(company_ids),
                      "archive_asset_ids": sorted(archive_asset_ids),
                      "entity_candidates": sorted(suggestions), "legacy_event_clusters": clusters,
                      "term_candidates": concepts,
                      "taxonomy": taxonomy_facets(row, classes, industries, families, concepts, taxonomy),
                      "significance": {"method": "archive_importance_unverified", "value": row.get("k")},
                      "quality": {"source_url_present": bool(urls), "has_legacy_event": bool(clusters)}}
            months[month].append(result)
            source_counts[month][row.get("s") or "unknown"] += 1
            if len(headline) >= 5:
                groups[headline].append(result)

    if len(seen) != catalog["total"] or repeated_ids:
        raise ValueError("archive page IDs do not agree with the catalog")
    if reviewed is not None:
        accepted_events, accepted_links, reactions, comparables = reviewed_catalog(reviewed, seen, taxonomy)
    else:
        accepted_events, accepted_links, reactions, comparables = {}, {}, {}, {}
    event_index = []
    for key, event in sorted(accepted_events.items(), key=lambda item: (item[1]["date"], item[0])):
        event_path = f"events/{key}.json"
        save(output / event_path, event)
        entry = {field: event[field] for field in ("event_id", "title", "date", "type")}
        entry["record"] = event_path
        if key in reactions:
            entry["reactions"] = f"event-reaction/{key}.json"
            save(output / entry["reactions"], reactions[key])
        if key in comparables:
            entry["comparables"] = f"comparables/{key}.json"
            save(output / entry["comparables"], comparables[key])
        event_index.append(entry)
    if event_index:
        save(output / "events.json", event_index)
    cluster_members = defaultdict(list)
    for month_rows in months.values():
        for result in month_rows:
            for cluster in result["legacy_event_clusters"]:
                cluster_members[cluster].append(result["article_id"])
    for month_rows in months.values():
        for result in month_rows:
            if result["article_id"] in accepted_links:
                result["events"] = accepted_links[result["article_id"]]
            related = {article for cluster in result["legacy_event_clusters"] for article in cluster_members[cluster]}
            related.discard(result["article_id"])
            if related:
                result["related_article_candidates"] = sorted(related)[:12]

    candidate_groups = 0
    candidate_articles = 0
    for headline, group in groups.items():
        if len(group) < 2:
            continue
        candidate_groups += 1
        candidate_articles += len(group)
        signature = hashlib.sha256(" ".join(headline).encode()).hexdigest()[:20]
        for result in group:
            result["duplicate_headline_candidate"] = signature

    years = defaultdict(Counter)
    term_counts = defaultdict(Counter)
    entries = []
    for month, rows in sorted(months.items()):
        counts = defaultdict(Counter)
        sparse = Counter()
        for row in rows:
            for term in row["term_candidates"]:
                term_counts[term][month] += 1
            dimensions = (row["country_label"], row["region"], row["category"],
                          row["event_families"], row["industries"], row["asset_classes"])
            counts["country"].update([dimensions[0] or "unknown"])
            counts["region"].update([dimensions[1] or "unknown"])
            counts["category"].update([dimensions[2] or "unknown"])
            for name, values in zip(("event_family", "industry", "asset_class"), dimensions[3:]):
                counts[name].update(values or ["unknown"])
            sparse[(dimensions[0] or "unknown", dimensions[1] or "unknown",
                    dimensions[2] or "unknown", tuple(dimensions[3]), tuple(dimensions[4]),
                    tuple(dimensions[5]), row["source"]["name"] or "unknown")] += 1
        years[month[:4]].update({"articles": len(rows)})
        path = f"article-metadata/{month[:4]}/{month}.json"
        pages = []
        for offset in range(0, len(rows), 256):
            page = f"article-metadata/{month[:4]}/{month}/page-{offset // 256 + 1}.json"
            save(output / page, rows[offset:offset + 256])
            pages.append(page)
        save(output / path, {"pages": pages})
        coverage_path = f"coverage/{month[:4]}/{month}.json"
        save(output / coverage_path, {"marginals": counts, "sources": source_counts[month],
                                      "cells": [[*key, count] for key, count in sorted(sparse.items())]})
        entries.append({"month": month, "articles": len(rows), "sparse": len(rows) < 300,
                        "source_names": sum(name != "unknown" for name in source_counts[month]),
                        "metadata": path, "coverage": coverage_path})

    term_index = {}
    for term, counts in sorted(term_counts.items()):
        term_path = f"term-coverage/{hashlib.sha256(term.encode()).hexdigest()[:20]}.json"
        save(output / term_path, {"term_id": term, "match_method": "headline_candidate", "months": [
            [entry["month"], counts[entry["month"]], entry["articles"]] for entry in entries]})
        term_index[term] = term_path
    if term_index:
        save(output / "term-coverage/index.json", term_index)
    manifest = {"schema": "investedia.historical-article-metadata.v1", "articles": len(seen),
                "taxonomy_version": taxonomy["version"],
                "catalog_sha256": catalog.get("catalog_sha256"), "months": entries,
                "term_coverage": "term-coverage/index.json" if term_index else None,
                "verified_events": "events.json" if event_index else None,
                "years": years, "candidate_headline_groups": candidate_groups,
                "candidate_headline_articles": candidate_articles,
                "legacy_event_linked_articles": sum(bool(r["legacy_event_clusters"]) for rows in months.values() for r in rows),
                "registry_asset_linked_articles": sum(bool(r["assets"]) for rows in months.values() for r in rows),
                "entity_candidate_articles": sum(bool(r["entity_candidates"]) for rows in months.values() for r in rows)}
    save(output / "index.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("index", "registry", "events", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--glossary", type=Path, help="Reviewed JSON term IDs with label and optional aliases")
    parser.add_argument("--reviewed", type=Path, help="Reviewed event contract directory")
    parser.add_argument("--library", type=Path, help="Local archive article records with existing registry IDs")
    args = parser.parse_args()
    result = build(args.index, args.registry, args.events, args.output, args.glossary, args.reviewed, args.library)
    print(f"{result['articles']} articles across {len(result['months'])} months")


if __name__ == "__main__":
    main()

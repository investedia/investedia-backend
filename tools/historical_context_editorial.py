"""Build a stratified, offline before-and-after review of archive enrichment."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from csv import DictWriter
from datetime import date
from hashlib import sha256
from pathlib import Path
import json
import re
from urllib.parse import urlsplit

from historical_context import atomic_lines, checked_claims, digest, guarded_file, normalized, preexisting
from historical_context_timing import TIME_LABELS, policy_review_holds, time_review_candidates
from historical_context_sources import (
    archive_rows, article_period, asset_ids, company_ids, eligible, links, MONTHS, period, read, reviewed_facts,
)


ERAS = (2000, 2005, 2010, 2015, 2020)
FAMILIES = ("company", "monetary policy", "markets", "trade and economy", "investment and projects")
PER_CELL = 4
BACKGROUND_LIMIT = 50
LINK_LIMIT = 3
NEARBY_DAYS = {"company": 4 * 366, "asset": 3 * 366, "benchmark": 3 * 366, "policy": 3 * 366}
MACRO_FAMILIES = ("export-", "import-", "trade-", "gdp-", "corporate-credit-", "private-debt-",
                  "public-debt-", "current-account-", "fiscal-", "macro-")
DATE_SUFFIX = re.compile(r"\s+\((?:(?P<month>" + "|".join(MONTHS) + r") )?(?P<year>\d{4})\)$")
HYPE = re.compile(r"\b(?:soars?|plunges?|skyrockets?|crashes?|slams?|rocks?|braces?|eyes?|mulls?|amid)\b", re.I)


def family(row):
    if row["event_type"] in {"project-finance", "private-investment"}:
        return "investment and projects"
    if row["event_type"] == "central-bank-meeting":
        return "monetary policy"
    if row["category"] == "companies":
        return "company"
    if row["category"] == "markets" or row["event_type"] == "commodity-price-episode":
        return "markets"
    return "trade and economy"


def background_text(row):
    background = row.get("background")
    return background.get("text", "") if isinstance(background, dict) else background or ""


def background_sentences(text):
    return [sentence for sentence in re.split(
        r"(?<!\b[A-Za-z]\.)(?<!\bInc\.)(?<!\bLtd\.)(?<=[.!?])\s+(?=[A-Z“])", text)
            if normalized(sentence)]


def exact_thread_keys(row):
    keys = company_ids(row) | links(row, "projects", "project")
    keys |= {key for key in asset_ids(row) if key.startswith(("asset:FX:", "asset:commodity:"))}
    # Mapped commodity futures can differ from the benchmark in an article.
    # Only the source-series or published benchmark identifier links those rows.
    chart = row.get("chart") or {}
    if chart.get("kind") == "commodity-monthly" and chart.get("title"):
        keys.add("benchmark:" + normalized(chart["title"]))
    for ref in row["sources"]:
        url = urlsplit(ref["url"])
        if row["event_type"] == "central-bank-meeting" and url.hostname == "data.bis.org":
            series = re.fullmatch(r"/topics/CBPOL/BIS,WS_CBPOL,[0-9.]+/[DM]\.([A-Z0-9]+)", url.path)
            if series:
                keys.add(f"policy:{series[1]}")
        if row["event_type"] == "trade-dispute" and url.hostname == "docs.wto.org":
            case = re.match(r"wto-ds([0-9]+)-", row["draft_id"])
            document = re.search(r"\bWT/DS([0-9]+)", ref["name"])
            if case and document and case[1] == document[1]:
                keys.add(f"wto:DS{case[1]}")
    return keys


RELATION = {
    "company": "Same issuer", "project": "Same project", "asset": "Same market series",
    "benchmark": "Same commodity benchmark", "policy": "Same central-bank policy-rate series",
    "wto": "Same WTO dispute",
}


def article_date(row):
    return date.fromisoformat(row["date"])


def headline_key(row):
    return (row["date"], normalized(DATE_SUFFIX.sub("", row["headline"])))


def template_key(row):
    return row["event_type"], re.sub(r"\b\d+\b", "#", headline_key(row)[1])


def headline_flags(headline, *, repeat=False, repeated_template=False):
    flags = []
    if DATE_SUFFIX.search(headline):
        flags.append("H1")
    if re.match(r"(the|on|in)\b", headline, re.I):
        flags.append("H2")
    if len(re.findall(r"(?<!\w)\d+(?:[.,]\d+)*", DATE_SUFFIX.sub("", headline))) > 2 or ";" in headline:
        flags.append("H3")
    if len(headline) < 40 or len(headline) > 110:
        flags.append("H4")
    unquoted = re.sub(r'“[^”]*”|"[^"]*"', "", headline)
    if re.search(r"[!?]", unquoted) or len(unquoted) > 12 and unquoted.isupper():
        flags.append("H5")
    if repeat:
        flags.append("H6")
    if repeated_template:
        flags.append("H7")
    if HYPE.search(unquoted):
        flags.append("H8")
    return flags


def quality_headline_flags(headline, row):
    # Inline dates can denote the measured period. Flag them for review and
    # keep the wording until the underlying period / fact is available.
    date_end = re.search(r"\bin (?:(?:Q[1-4]|" + "|".join(MONTHS) + r") )?(\d{4})$", headline)
    if date_end and date_end[1] == row["date"][:4]:
        yield "H1"
    if re.search(r"\b(?:falls?|rises?|averages?|climbs?|surges?|reaches|passes|drops)\b", headline):
        yield "H9"
    if re.search(r"\b(?:PE Optimization|TSP|Sao Paulo)\b", headline):
        yield "H10"
    if re.search(r"\b(?:rose|fell|strengthened|weakened|rises|falls) [0-9]{2,}\.[0-9]+%", headline):
        yield "C1"


def investor_context(row, package, related=()):
    """Choose one article-specific statement for the editorial comparison."""
    article_family = family(row)
    related_ids = {peer["id"] for peer in related}
    for item in package["evidence"]:
        if item["article_id"] in related_ids or item["source"].get("archive_article_id") in related_ids:
            continue
        kind = item["kind"]
        subjects = set(item["subjects"])
        if article_family == "company":
            relevant = (kind == "company" and bool(subjects & company_ids(row))
                        and not item["metric"].startswith("sec-filing:"))
        elif article_family == "markets":
            relevant = (kind == "market" and item["event_family"] != "currency-move"
                        and (bool(subjects & asset_ids(row)) or item["event_family"] == row["event_type"]))
        elif article_family == "monetary policy":
            relevant = (kind == "event" and item["event_family"] == row["event_type"]
                        or kind == "economic" and "WS_CBPOL" in item["metric"])
        elif article_family == "investment and projects":
            relevant = bool(subjects & links(row, "projects", "project"))
        else:
            exact = subjects & exact_thread_keys(row)
            macro = row["event_type"].startswith(MACRO_FAMILIES) or row.get("theme") == "economic-crisis"
            same_country = subjects & {f"country:{code}" for code in row["countries"]}
            relevant = kind in {"economic", "event"} and bool(exact or macro and same_country)
        if relevant:
            return [item["id"]]
    return []


def editor_context(row):
    saved = row.get("context")
    if row["event_type"] != "central-bank-meeting" or not isinstance(saved, dict):
        return saved
    cleaned = re.sub(r"(?:^|\s+)The rate then stayed at [0-9]+(?:\.[0-9]+)?% for the remaining 0 months shown\.$",
                     "", saved.get("text", "")).strip()
    if cleaned == saved.get("text", ""):
        return saved
    return {**saved, "text": cleaned} if cleaned else None


def ownership_wording_requires_review(row):
    # A reported ownership interest can be a partial holding. These headlines
    # require a reviewed source for control or full ownership.
    return (row["event_type"] == "ownership-change"
            and bool(re.search(r"\bbecame the owner of\b", row["headline"], re.I)))


class EditorialArchive:
    """Reuse the released catalog for prevalence and exact-identifier links."""

    def __init__(self, rows, *, policy_holds=None, timed_evidence=None):
        self.temporal_review = policy_holds is not None
        self.policy_holds = policy_holds or set()
        self.timed_evidence = timed_evidence or {}
        self.by_id = {row["id"]: row for row in rows}
        self.backgrounds = Counter(
            key for row in rows for key in {normalized(sentence) for sentence in background_sentences(background_text(row))})
        self.headlines = Counter(headline_key(row) for row in rows)
        self.templates = Counter(template_key(row) for row in rows)
        self.keys = {}
        buckets = defaultdict(list)
        for row in rows:
            if eligible(row):
                keys = exact_thread_keys(row)
                self.keys[row["id"]] = keys
                for key in keys:
                    buckets[key].append((article_date(row), row["id"]))
        self.threads = {key: sorted(items) for key, items in buckets.items()}

    def related(self, row):
        if row["id"] in self.policy_holds:
            return []
        when = article_date(row)
        candidates = defaultdict(set)
        for key in sorted(self.keys.get(row["id"], set())):
            members = self.threads[key]
            pivot = bisect_left(members, (when, row["id"]))
            max_days = NEARBY_DAYS.get(key.split(":", 1)[0])
            for peer_date, peer_id in members[max(0, pivot - 12):pivot + 13]:
                if peer_id != row["id"] and (max_days is None or abs((peer_date - when).days) <= max_days):
                    candidates[peer_id].add(key)
        ranked = sorted(candidates, key=lambda peer_id: (
            abs((article_date(self.by_id[peer_id]) - when).days),
            -len(candidates[peer_id]), peer_id))
        links_out = []
        seen = {headline_key(row)}
        for peer_id in ranked:
            other = self.by_id[peer_id]
            key = headline_key(other)
            if (key in seen or other["draft_id"] == row["draft_id"]
                    or peer_id in self.policy_holds or ownership_wording_requires_review(other)):
                continue
            if (self.temporal_review and other["event_type"] == "central-bank-meeting"
                    and all(urlsplit(ref["url"]).hostname == "data.bis.org" for ref in other["sources"])):
                continue
            seen.add(key)
            keys = sorted(candidates[peer_id])
            own_start, own_end = period(article_period(row))
            peer_period = article_period(other)
            peer_start, peer_end = period(peer_period)
            sequence = ("earlier" if peer_end < own_start else
                        "later" if peer_start > own_end else "overlapping period")
            exact_days = (article_date(other) - when).days if len(peer_period) == len(article_period(row)) == 10 else None
            links_out.append({"id": peer_id, "url": other["canonical"], "date": other["date"],
                              "period": peer_period, "time_relation": sequence,
                              "headline": other["headline"], "shared_ids": keys,
                              "reasons": sorted({RELATION[k.split(":", 1)[0]] for k in keys}),
                              "days_from_article": exact_days})
            if len(links_out) == LINK_LIMIT:
                break
        return sorted(links_out, key=lambda item: (item["date"], item["id"]))

    def preview(self, row, package, proposal):
        if package["article_sha256"] != digest(row):
            raise ValueError(f"{row['id']}: evidence package and article revision differ")
        existing = row["headline"]
        period = article_date(row)
        match = DATE_SUFFIX.search(existing)
        repeat = self.headlines[headline_key(row)] > 1
        series = row["event_type"] in {"central-bank-meeting", "commodity-price-episode", "currency-move"}
        repeated = series and self.templates[template_key(row)] >= 10
        before_flags = headline_flags(existing, repeat=repeat, repeated_template=repeated)
        ownership_hold = ownership_wording_requires_review(row)
        policy_hold = row["id"] in self.policy_holds
        if ownership_hold:
            before_flags.append("ownership_wording_review")
        headline = existing
        # The only automatic headline proposal removes an exact redundant label.
        if (match and int(match["year"]) == period.year and match["month"] in (None, MONTHS[period.month - 1])
                and not repeat and not ownership_hold and not policy_hold and "H5" not in before_flags):
            headline = existing[:match.start()].rstrip()
        after_flags = headline_flags(headline, repeat=repeat, repeated_template=repeated)
        if ownership_hold:
            after_flags.append("ownership_wording_review")
        if self.temporal_review:
            if row["event_type"] == "central-bank-meeting":
                after_flags.append("H13")
            after_flags.extend(quality_headline_flags(headline, row))
        background = background_text(row)
        sentences = background_sentences(background)
        prevalence = max((self.backgrounds[normalized(sentence)] for sentence in sentences), default=0)
        background_preview = " ".join(sentence for sentence in sentences
                                      if self.backgrounds[normalized(sentence)] <= BACKGROUND_LIMIT)
        links_before = row.get("related", [])
        keys = self.keys[row["id"]]
        weak_before = sum(not bool(keys & self.keys.get(link["id"], set())) for link in links_before)
        blocked_before = sum(ownership_wording_requires_review(self.by_id[link["id"]])
                             for link in links_before if link["id"] in self.by_id)
        ids = [claim["evidence_ids"][0] for claim in proposal["claims"]]
        context = checked_claims(package, {"claim_ids": ids})
        if context != proposal["claims"]:
            raise ValueError(f"{row['id']}: draft context differs from verified claim text")
        evidence = {item["id"]: item for item in package["evidence"]}
        related = self.related(row)
        saved_context = editor_context(row)
        holds = []
        if not self.temporal_review:
            ids = investor_context(row, package, related)
            context = checked_claims(package, {"claim_ids": ids})
            cited = [evidence[key] for key in ids]
        else:
            if row["event_type"] == "central-bank-meeting" and saved_context:
                holds.append("prior policy context needs an independently verified announcement")
                saved_context = None
            if policy_hold:
                holds.append("Final Review policy-rate hold")
            if ownership_hold:
                holds.append("ownership wording requires primary evidence")
            existing_text, displayed, numbers = preexisting(row)

            def already_in_article(item):
                statement = normalized(item["statement"])
                return (statement in existing_text or
                        item["value"] is not None and
                        ((item["period"], item["value"], item["unit"]) in displayed or
                         item["value"] in numbers and item["period"][:4] in numbers))

            context, cited = ([], []) if policy_hold or ownership_hold else time_review_candidates(
                row, package, related, self.timed_evidence.get(row["id"], ()), already_in_article)
        return {
            "id": row["id"], "url": row["canonical"], "date": row["date"], "countries": row["countries"],
            "companies": sorted(company_ids(row)), "event_type": row["event_type"], "family": family(row),
            "sources": row["sources"], "attribution": row["attribution"],
            "before": {"headline": existing, "body": row["body"], "context": row.get("context"),
                       "background": background, "related": links_before, "headline_rules": before_flags,
                       "weak_related_count": weak_before, "ownership_link_holds": blocked_before},
            "after": {"headline": headline, "body": row["body"], "context": saved_context,
                      "candidate_context": context, "background": background_preview if prevalence > BACKGROUND_LIMIT else background,
                      "related": related, "headline_rules": after_flags},
            "cited_evidence": cited, "background_archive_occurrences": prevalence,
            "editorial_status": "held_for_final_review" if policy_hold or ownership_hold else "awaiting_final_review",
            **({"review_holds": holds} if self.temporal_review else {}),
        }


def read_packages(path):
    with path.open(encoding="utf-8") as file:
        for line in file:
            item = json.loads(line)
            yield item["package"]["article"]["id"], item


def time_band(day):
    year = article_date(day).year
    return next((start for start in reversed(ERAS) if start <= year <= 2025), None)


def select_pilot(rows, baseline):
    bins = defaultdict(list)
    for row in rows:
        band = time_band(row)
        if band is not None and row["id"] in baseline:
            bins[band, family(row), baseline[row["id"]]].append(row)
    cells = [(era, article_family) for era in ERAS for article_family in FAMILIES]
    quotas = {cell: min(1, len(bins[cell + (False,)])) for cell in cells}
    for empty in [cell for cell in cells if not quotas[cell]]:
        alternatives = [cell for cell in cells
                        if quotas[cell] < min(PER_CELL - 1, len(bins[cell + (False,)]))]
        if not alternatives:
            raise ValueError("Too few original abstentions for the review strata")
        closest = min(alternatives, key=lambda cell: (
            cell[1] != empty[1], quotas[cell], abs(cell[0] - empty[0]), cell))
        quotas[closest] += 1
    result, countries, years, issuers = [], Counter(), Counter(), Counter()
    for era, article_family in cells:
        abstentions = quotas[era, article_family]
        for was_ready in [False] * abstentions + [True] * (PER_CELL - abstentions):
            candidates = bins[era, article_family, was_ready]
            if not candidates:
                raise ValueError(f"Pilot cell is underfilled: {era}, {article_family}, ready={was_ready}")

            def order(row):
                places = row["countries"]
                entity_ids = company_ids(row)
                return (max((countries[code] for code in places), default=0),
                        max((issuers[key] for key in entity_ids), default=0),
                        years[row["date"][:4]], sha256(row["id"].encode()).hexdigest())

            row = min(candidates, key=order)
            candidates.remove(row)
            result.append((row, era, was_ready))
            countries.update(row["countries"])
            years.update([row["date"][:4]])
            issuers.update(company_ids(row))
    return result


def gap_reason(row):
    return {
        "company": "dated issuer disclosure or exchange notice",
        "monetary policy": "dated prior same-bank decision or approved matching economic series",
        "markets": "verified exact benchmark or currency-pair history",
        "trade and economy": "matched official country series or trade-case record",
        "investment and projects": "verified project milestone, financing term or prior country baseline",
    }[family(row)]


def scorecard(path, comparisons):
    fields = ("headline", "context", "background", "related")
    columns = ["article_id", "country", "year", "family"]
    columns.extend(f"{variant}_{field}" for variant in "AB" for field in fields)
    scoring = ("investor_relevance_0_2", "article_specificity_0_2", "historical_context_0_2",
               "headline_naturalness_0_2", "related_relevance_0_2", "factual_integrity_pass_fail",
               "duplicate_or_filler_pass_fail")
    columns.extend(f"{variant}_{field}" for variant in "AB" for field in scoring)
    columns.extend(["preferred_version", "disposition", "review_notes"])

    def text_fields(version):
        previous = version.get("context") or {}
        context = previous.get("text", "") if isinstance(previous, dict) else previous
        candidate = " ".join(
            f"[{TIME_LABELS[item['timing']]}] {item['text']}" if "timing" in item else item["text"]
            for item in version.get("candidate_context", []))
        return {"headline": version["headline"], "context": " ".join(filter(None, [context, candidate])),
                "background": version["background"],
                "related": " | ".join(item["headline"] for item in version["related"])}

    with path.open("w", encoding="utf-8", newline="") as file:
        writer = DictWriter(file, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in comparisons:
            values = {"article_id": row["id"], "country": " ".join(row["countries"]),
                      "year": row["date"][:4], "family": row["family"]}
            proposed = row["proposal_variant"]
            for variant in "AB":
                version = row["after"] if variant == proposed else row["before"]
                values.update({f"{variant}_{key}": value for key, value in text_fields(version).items()})
            writer.writerow({key: "'" + value if value.startswith(("=", "+", "-", "@")) else value
                             for key, value in values.items()})


def priority_queue(archive, reviews, former):
    """Rank distinct context by how directly its evidence bears on the article."""
    ranked = []
    for key, review in reviews:
        package = review["package"]
        if not package["evidence"]:
            continue
        row = archive.by_id[key]
        if ownership_wording_requires_review(row):
            continue
        selected = investor_context(row, package, archive.related(row))
        if not selected:
            continue
        checked_claims(package, {"claim_ids": selected})
        evidence = next(item for item in package["evidence"] if item["id"] == selected[0])
        direct = evidence["kind"] in {"company", "market", "event"}
        if family(row) == "investment and projects":
            direct = True  # Context must already share an exact project ID.
        existing = editor_context(row)
        no_existing_context = not (existing.get("text") if isinstance(existing, dict) else existing)
        recovered = key in former and not former[key]
        score = (direct, no_existing_context, recovered)
        ranked.append((score, key, {
            "article_id": key, "url": row["canonical"], "date": row["date"], "family": family(row),
            "countries": row["countries"], "evidence_id": evidence["id"],
            "package_sha256": package["package_sha256"], "direct_connection": direct,
            "adds_context_to_empty_slot": no_existing_context, "former_abstention": recovered,
            "status": "needs_editorial_review",
        }))
    return [row for _, _, row in sorted(ranked, key=lambda x: (tuple(not bit for bit in x[0]), x[1]))]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frontend", "baseline", "current", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--prioritize-only", action="store_true", help="Rank newly useful review work without choosing a pilot")
    parser.add_argument("--policy-decisions", metavar="PATH@SHA256",
                        help="Use the strict dated-evidence review with pinned Final Review holds")
    parser.add_argument("--timed-evidence", nargs=2, action="append", default=[],
                        metavar=("ARTICLE_ID", "PATH@SHA256"),
                        help="Attach an approved, dated evidence packet to one exact review article")
    args = parser.parse_args()
    if args.timed_evidence and not args.policy_decisions:
        parser.error("--timed-evidence requires --policy-decisions")
    if args.policy_decisions and args.prioritize_only:
        parser.error("Dated evidence is a fixed-pilot review mode")
    args.output.mkdir(parents=True, exist_ok=True)
    rows = list(archive_rows(args.frontend))
    targets = defaultdict(list)
    for article_id, spec in args.timed_evidence:
        targets[article_id].extend(reviewed_facts(*guarded_file(spec)))
    holds = policy_review_holds(read(*guarded_file(args.policy_decisions))) if args.policy_decisions else None
    archive = EditorialArchive(rows, policy_holds=holds, timed_evidence=targets)
    baseline = {key: bool(item["package"]["evidence"]) for key, item in read_packages(args.baseline)}
    if args.prioritize_only:
        queue = priority_queue(archive, read_packages(args.current), baseline)
        atomic_lines(args.output / "priority-review.jsonl", queue)
        summary = {"prioritized": len(queue), "by_family": dict(Counter(row["family"] for row in queue)),
                   "direct_connections": sum(row["direct_connection"] for row in queue),
                   "former_abstentions": sum(row["former_abstention"] for row in queue)}
        atomic_lines(args.output / "priority-summary.json", [summary])
        print(json.dumps(summary, indent=2))
        return
    roster = select_pilot(rows, baseline)
    selected = {row["id"] for row, _, _ in roster}
    if set(targets) - selected:
        parser.error("Timed evidence must target an ID in the fixed pilot roster")
    pilot, ready, gaps = {}, set(), []
    for key, item in read_packages(args.current):
        row = archive.by_id[key]
        if item["package"]["evidence"]:
            ready.add(key)
        else:
            gaps.append({"id": key, "url": row["canonical"], "countries": row["countries"], "date": row["date"],
                         "family": family(row), "event_type": row["event_type"], "evidence_needed": gap_reason(row),
                         "companies": sorted(company_ids(row)), "market_ids": sorted(asset_ids(row)),
                         "project_ids": sorted(links(row, "projects", "project")), "sources": row["sources"],
                         "initial_abstention": key in baseline and not baseline[key]})
        if key in selected:
            pilot[key] = item
    comparisons = []
    for row, start, was_ready in roster:
        item = pilot[row["id"]]
        preview = archive.preview(row, item["package"], item["proposal"])
        mask = "dated-pilot-variant" if holds is not None else "pilot-variant"
        variant = "A" if int(digest([row["id"], mask])[-1], 16) % 2 == 0 else "B"
        comparisons.append({**preview, "time_band_start": start, "initial_abstention": not was_ready,
                            "proposal_variant": variant})
    scorecard(args.output / "scorecard.csv", comparisons)
    atomic_lines(args.output / "comparisons.jsonl", comparisons)
    if holds is None:
        atomic_lines(args.output / "evidence-gaps.jsonl", gaps)
        grouped_gaps = Counter((code, row["family"], row["evidence_needed"]) for row in gaps
                               for code in row["countries"] or ["global benchmark"])
        atomic_lines(args.output / "research-priorities.jsonl", (
            {"country_or_scope": code, "family": group, "evidence_needed": need, "articles": count}
            for (code, group, need), count in grouped_gaps.most_common(25)))
        atomic_lines(args.output / "pilot-packages.jsonl", (pilot[row["id"]] for row, _, _ in roster))
    initial_gaps = {key for key, was_ready in baseline.items() if not was_ready}
    result = {
        "pilot_size": len(comparisons),
        "countries": len({code for row in comparisons for code in row["countries"]}),
        "years": len({row["date"][:4] for row in comparisons}),
        "company_articles": sum(row["family"] == "company" for row in comparisons),
        "initial_abstentions_in_pilot": sum(row["initial_abstention"] for row in comparisons),
        "packages_with_evidence_in_pilot": sum(bool(item["package"]["evidence"]) for item in pilot.values()),
        "context_candidates_in_pilot": sum(bool(row["after"]["candidate_context"]) for row in comparisons),
        "headline_date_labels_removed": sum(row["before"]["headline"] != row["after"]["headline"] for row in comparisons),
        "headline_rule_flags_before": dict(Counter(flag for row in comparisons for flag in row["before"]["headline_rules"])),
        "headline_rule_flags_after": dict(Counter(flag for row in comparisons for flag in row["after"]["headline_rules"])),
        "generic_backgrounds_suppressed": sum(row["before"]["background"] != row["after"]["background"]
                                              for row in comparisons),
        "weak_links_before": sum(row["before"]["weak_related_count"] for row in comparisons),
        "ownership_wording_holds": sum("ownership_wording_review" in row["after"]["headline_rules"]
                                       for row in comparisons),
        "proposed_exact_links": sum(len(row["after"]["related"]) for row in comparisons),
        "articles_with_proposed_links": sum(bool(row["after"]["related"]) for row in comparisons),
        "initial_abstentions_with_evidence_now": len(initial_gaps & ready),
        "remaining_initial_abstentions": len(initial_gaps - ready),
        "previously_ready_now_held": sum(was_ready and key not in ready for key, was_ready in baseline.items()),
        "recovered_by_family": dict(Counter(family(archive.by_id[key]) for key in initial_gaps & ready)),
        "remaining_gaps_by_family": dict(Counter(row["family"] for row in gaps)),
    }
    if holds is not None:
        result.update(
            archive_policy_holds=len(holds),
            held_pilot_articles=sum(row["editorial_status"] == "held_for_final_review" for row in comparisons),
            withheld_legacy_policy_contexts=sum(
                row["event_type"] == "central-bank-meeting" and bool(row["before"]["context"])
                and not row["after"]["context"] for row in comparisons),
            timed_proposals=dict(Counter(claim["timing"] for row in comparisons
                                         for claim in row["after"]["candidate_context"])),
        )
    atomic_lines(args.output / "results.json", [result])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

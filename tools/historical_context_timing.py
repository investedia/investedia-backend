"""Time and source safeguards for the offline editorial review."""

from datetime import date
import re
from urllib.parse import urlsplit

from historical_context_sources import (
    CAUSAL, article_period, asset_ids, company_ids, country_ids, digest, links, period,
)


TIME_LABELS = {
    "known_at_time": "Known at the time",
    "later_development": "Later development",
    "later_disclosure": "Reported later about an earlier period",
}


def policy_review_holds(decisions):
    """Treat pending Final Review dispositions as editorial holds only."""
    holds = set()
    for entry in decisions["rows"]:
        decision = entry["decision"]
        if decision != "keep":
            holds.add(entry["id"])
    holds.update(entry["id"] for entry in decisions["also_withdraw_outside_list"])
    holds.update(decisions.get("review_not_withdraw", []))
    holds.update(entry["id"] for entry in decisions.get("redate_proposed", []))
    holds.update(entry["id"] for entry in decisions.get("factual_previous_change_errors", {}).get("rows", []))
    holds.update(decisions.get("denmark_instrument_name", {}).get("ids", []))
    holds.update(re.findall(r"\bh[0-9a-f]{10}\b", decisions.get("indonesia", "")))
    if not all(re.fullmatch(r"h[0-9a-f]{10}", key) for key in holds):
        raise ValueError("Invalid stable ID in Final Review decisions")
    return holds


def classify_timing(anchor, item):
    """Use the end of the observation and the actual date of public availability."""
    available = item["available_on"]
    if available is None:
        return None
    earliest, latest = period(anchor)
    start, end = period(item["period"])
    public = date.fromisoformat(available)
    if end > public:
        raise ValueError("Evidence was released before the observation ended")
    if end < earliest and public < earliest:
        return "known_at_time"
    if public <= latest:
        # Same-day and overlapping evidence lacks a provable sequence.
        return None
    if start > latest:
        return "later_development"
    if end < earliest:
        return "later_disclosure"
    return None


def source_review_complete(item):
    ref = item["source"]
    host = urlsplit(ref.get("url", "")).hostname
    if not host or any(host == domain or host.endswith(f".{domain}")
                       for domain in ("wikidata.org", "investedia.com")):
        return False
    return (all(ref.get(key) for key in ("retrieved_at", "locator", "verified_by", "review_reference"))
            and allowed_rights(ref.get("rights")))


def allowed_rights(rights):
    if isinstance(rights, dict):
        return rights.get("commercial_reuse") is True
    return (isinstance(rights, str) and bool(rights.strip())
            and not re.search(r"\b(?:hold|pending|unknown|restricted|unverified|prohibited|"
                              r"not cleared|not allowed|noncommercial)\b", rights, re.I))


def matches_subject(row, item, *, targeted):
    subjects = set(item["subjects"])
    kind = item["kind"]
    if row["event_type"] == "central-bank-meeting":
        bank_source = urlsplit(item["source"]["url"]).hostname
        return (targeted and kind == "event" and subjects == country_ids(row)
                and item["event_family"] == row["event_type"]
                and item["metric"].startswith("central-bank-announcement:")
                and not (bank_source == "bis.org" or bank_source.endswith(".bis.org")))
    if row.get("companies") and kind == "company":
        return bool(subjects & company_ids(row)) and not item["metric"].startswith("sec-filing:")
    if row.get("projects") and kind in {"event", "economic"}:
        return bool(subjects & links(row, "projects", "project"))
    if kind == "market":
        return (targeted and bool(subjects & asset_ids(row))
                and item["metric"].startswith(("market-comparison:", "market-outcome:")))
    # A same-country macro comparison still needs an article-specific research
    # decision. Exact country scope avoids swapping a regional aggregate in.
    return (targeted and kind in {"event", "economic"} and len(row["countries"]) == 1
            and subjects == {f"country:{row['countries'][0]}"})


def time_review_candidates(row, package, related, targeted, existing):
    """Make at most one sourced review proposal for each useful time category."""
    selected = {}
    link_ids = {peer["id"] for peer in related}
    known_target = {item["id"] for item in targeted}
    for item in [*targeted, *package["evidence"]]:
        if not source_review_complete(item):
            continue
        if not matches_subject(row, item, targeted=item["id"] in known_target):
            continue
        if item["article_id"] in link_ids or item["source"].get("archive_article_id") in link_ids:
            continue
        timing = classify_timing(article_period(row), item)
        if not timing or timing in selected:
            continue
        if timing != "known_at_time" and item["id"] not in known_target:
            continue
        if not item["statement"] or CAUSAL.search(item["statement"]) or existing(item):
            continue
        if digest({key: value for key, value in item.items() if key != "id"})[:24] != item["id"]:
            raise ValueError("Temporal evidence digest mismatch")
        if any(other["statement"] == item["statement"] for other in selected.values()):
            continue
        selected[timing] = item
    claims = [{
        "text": item["statement"], "evidence_ids": [item["id"]], "timing": timing,
        "public_on": item["available_on"], "observed_period": item["period"],
    } for timing, item in selected.items()]
    return claims, list(selected.values())

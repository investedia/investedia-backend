"""Build source-bound financial prose and validate a model's editorial arrangement.

Figures and comparisons come from the packet renderer. Connective prose is
screened conservatively and still requires editorial review for implied claims.
"""
from collections import Counter
from datetime import date
from decimal import Decimal
import json
import re
from urllib.parse import urlsplit


UNSUPPORTED_PROSE = re.compile(
    r"\d|%|\b(?:first|initial|last|final|record|largest|smallest|"
    r"cut[s]?|raise[sd]?|rose|fell|fall(?:s|ing)?|rising|rise[s]?|"
    r"increas\w*|decreas\w*|declin\w*|slowing|accelerat\w*|"
    r"moderate[sd]?|lower\w*|higher|more than|less than|"
    r"caus\w*|due to|because|therefore|result(?:s|ed|ing)? in|"
    r"led to|driv\w*|in response|aim\w*|intend\w*|"
    r"prompt\w*|reflect\w*|fuel\w*|support\w*|"
    r"trigger\w*|mitigat\w*|as a result|to combat|"
    r"announcement|announced|decided|market reaction|in order to)\b",
    re.IGNORECASE,
)
SOURCE_LABELS = {
    "FP.CPI.TOTL.ZG": "Annual consumer-price inflation",
    "NY.GDP.MKTP.KD.ZG": "Annual GDP growth",
}
MODEL_CONFIG = {
    "gpt-4.1-nano": ("gpt-4.1-nano-2025-04-14", Decimal("0.10"), Decimal("0.40")),
    "gpt-4.1-mini": ("gpt-4.1-mini-2025-04-14", Decimal("0.40"), Decimal("1.60")),
}


CATEGORIES = frozenset({
    "inflation", "gdp", "currency", "commodity", "earnings",
    "monetary-policy", "economic-event", "geopolitical-event",
})
UNIT_FORMATS = {
    "percent": ("%", "percentage points"),
    "usd-per-barrel": (" USD per barrel", "USD per barrel"),
    "usd-per-ounce": (" USD per ounce", "USD per ounce"),
    "million-usd": (" million USD", "million USD"),
    "usd-per-share": (" USD per share", "USD per share"),
    "currency-per-currency": ("", ""),
    "basis-points": (" basis points", "basis points"),
}



def load_packet(path):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate evidence key: {key}")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)

def source_ref(source):
    address = urlsplit(source["url"])
    if address.scheme != "https" or not address.hostname or address.username or address.password:
        raise ValueError("Evidence requires a public HTTPS source")
    if not isinstance(source["source"], str) or not source["source"].strip() or not source["rights"]:
        raise ValueError("Evidence needs source attribution and a reuse decision")
    return {key: source[key] for key in ("source", "url", "rights")}


def amount(value):
    decimal = Decimal(str(value))
    if not decimal.is_finite():
        raise ValueError("Non-finite source value")
    return decimal


def observation_date(value, precision):
    if precision == "year":
        if not re.fullmatch(r"[0-9]{4}", value):
            raise ValueError("Expected an annual observation")
        return date(int(value), 1, 1)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected an ISO effective date")
    return date.fromisoformat(value)


def scope(source, values, subject, precision, unit="percent", quote=None):
    ref = source_ref(source)
    if precision not in {"year", "effective-day", "observation-day", "period-end"}:
        raise ValueError("Unsupported date precision")
    if unit == "currency-per-currency":
        if not isinstance(quote, str) or not re.fullmatch(r"[A-Z]{3} per [A-Z]{3}", quote) or quote[:3] == quote[-3:]:
            raise ValueError("FX evidence requires distinct currencies and explicit quote orientation")
        suffix, change_unit = " " + quote, quote
    else:
        if unit not in UNIT_FORMATS:
            raise ValueError("Unsupported measurement unit")
        suffix, change_unit = UNIT_FORMATS[unit]
    rows = sorted(
        ((observation_date(stamp, precision), stamp, amount(value)) for stamp, value in values.items())
    )
    if not rows or len({row[0] for row in rows}) != len(rows):
        raise ValueError("Missing or repeated source observations")
    return {**ref, "subject": subject, "precision": precision, "unit": unit,
            "suffix": suffix, "change_unit": change_unit, "rows": rows}


def compare(old, new):
    change = new - old
    direction = "up" if change > 0 else "down" if change < 0 else "unchanged"
    return direction, abs(change)


def date_label(row, precision):
    return row[1] if precision == "year" else row[0].strftime("%d %B %Y").lstrip("0")


def format_value(value):
    return format(value.normalize(), "f")


def facts_for(series, prefix):
    rows = series["rows"]
    subject = series["subject"]
    precision = series["precision"]
    suffix = series["suffix"]
    change_unit = series["change_unit"]
    facts = {}
    for i, row in enumerate(rows):
        label = {"year": "In ", "effective-day": "Effective ",
                 "observation-day": "On ", "period-end": "For the period ending "}[precision]
        facts[f"{prefix}-{i + 1}"] = f"{label}{date_label(row, precision)}, {subject} was {format_value(row[2])}{suffix}."
    for start, end in zip(range(len(rows) - 1), range(1, len(rows))):
        earlier, later = rows[start], rows[end]
        direction, change = compare(earlier[2], later[2])
        first, last = date_label(earlier, precision), date_label(later, precision)
        wording = {
            "up": f"rose {format_value(change)} {change_unit}",
            "down": f"fell {format_value(change)} {change_unit}",
            "unchanged": "was unchanged",
        }[direction]
        detail = (f"from {format_value(earlier[2])}{suffix} to {format_value(later[2])}{suffix}"
                  if direction != "unchanged" else f"at {format_value(later[2])}{suffix}")
        facts[f"{prefix}-move-{start + 1}-{end + 1}"] = (
            f"From {first} to {last}, {subject} {wording}, {detail}."
        )
    return facts



def generic_evidence(entry):
    """Normalise an independently reviewed multi-category packet."""
    if entry["category"] not in CATEGORIES or entry.get("archive_reviewed") is not True:
        raise ValueError("Supported event category and archive review are required")
    series = []
    seen_observations = set()
    for item in entry.get("series", []):
        if item.get("status") != "verified-data":
            raise ValueError("Unverified data cannot enter generation")
        measure = item["measure"]
        if not isinstance(measure, str) or not normalized(measure):
            raise ValueError("Series needs a measure label")
        row = scope(item, item["values"], measure, item["precision"],
                    unit=item["unit"], quote=item.get("quote"))
        keys = {(normalized(measure), row["precision"], row["suffix"], observed) for observed, _, _ in row["rows"]}
        if keys & seen_observations:
            raise ValueError("Repeated or conflicting observations for the same measure and date")
        seen_observations.update(keys)
        series.append(row)
    fact_rows = []
    seen_facts = set()
    for item in entry.get("verified_claims", []):
        if item.get("status") != "verified-primary" or item.get("kind") != "event-fact":
            raise ValueError("Only verified primary event facts can enter generation")
        when = observation_date(item["date"], "observation-day")
        text = item["statement"].strip()
        if not text or not item.get("verified_by"):
            raise ValueError("Event fact needs a statement and reviewer")
        key = (when, normalized(text))
        if key in seen_facts:
            raise ValueError("Duplicate verified fact")
        seen_facts.add(key)
        fact_rows.append((when, text, source_ref(item)))
    if not series and not fact_rows:
        raise ValueError("No verified evidence")
    groups = []
    if fact_rows:
        ordered = sorted(fact_rows, key=lambda row: row[0])
        groups.append({f"event-{i}": f"On {when.strftime('%d %B %Y').lstrip('0')}, {text[0].lower() + text[1:] if text.startswith('The ') else text}"
                       for i, (when, text, _) in enumerate(ordered, 1)})
    groups.extend(facts_for(row, f"series-{i}") for i, row in enumerate(series, 1))
    refs = [{key: row[key] for key in ("source", "url", "rights")} for row in series]
    refs.extend(row[2] for row in fact_rows)
    return series, groups, refs, {}, tuple(sorted(seen_facts))

def prepare_evidence(packet):
    """Provide one ordered claim sequence per source series for each distinct event."""
    prepared = {}
    fact_sequences = set()
    for entry in packet["articles"]:
        event_id = entry["event_id"]
        if event_id in prepared:
            raise ValueError("Duplicate event ID in packet")
        if "category" in entry:
            series, groups, refs, context_ids, additional = generic_evidence(entry)
        else:
            target = entry["selic_target_percent"]
            annual = entry["annual_context"]
            policy = scope(target, target["effective_date_observations"], "the Selic target", "effective-day")
            context = scope(annual, annual["values"], SOURCE_LABELS[annual["series_id"]].lower(), "year")
            series = [policy, context]
            groups = [facts_for(policy, "target"), facts_for(context, "context")]
            refs = [{key: row[key] for key in ("source", "url", "rights")} for row in series]
            additional = ()
            context_ids = {
                "policy-target": "The Selic target is Brazil’s benchmark monetary policy rate.",
                "effective-date": "The effective date records when the target applies.",
                "annual-context": "The annual figures describe developments across the year.",
            }
        sequence = (tuple((row["subject"], row["suffix"], tuple(row["rows"])) for row in series), additional)
        if sequence in fact_sequences:
            raise ValueError("Duplicate observation sequence across events")
        fact_sequences.add(sequence)
        required = []
        for facts in groups:
            moves = tuple(key for key in facts if "-move-" in key)
            required.extend(moves or tuple(facts))
        prepared[event_id] = {
            "claims": {key: value for group in groups for key, value in group.items()},
            "required_order": required,
            "context": context_ids,
            "sources": refs,
        }
    return prepared



def draft_response_format(prepared):
    """Ask Azure for a strict schema. The local validator remains authoritative."""
    paragraph = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "claim_ids": {"type": "array", "items": {"type": "string"}},
            "context_id": {"type": ["string", "null"]},
        },
        "required": ["claim_ids", "context_id"],
    }
    draft = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "event_id": {"type": "string", "enum": list(prepared)},
            "headline": {"type": "string"},
            "paragraphs": {"type": "array", "items": paragraph},
        },
        "required": ["event_id", "headline", "paragraphs"],
    }
    return {"type": "json_schema", "json_schema": {
        "name": "historical_evidence_drafts", "strict": True,
        "schema": {"type": "object", "additionalProperties": False,
                   "properties": {"drafts": {"type": "array", "items": draft}}, "required": ["drafts"]},
    }}

def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def validate_drafts(candidates, prepared, archive_headlines=()):
    accepted = []
    errors = []
    seen_events = set()
    seen_headlines = {normalized(title) for title in archive_headlines}
    seen_bodies = set()
    if not isinstance(candidates, list):
        return accepted, ["Return an object with a drafts array."]
    event_counts = Counter(item["event_id"] for item in candidates if isinstance(item, dict)
                           and isinstance(item.get("event_id"), str))
    for item in candidates:
        if not isinstance(item, dict):
            errors.append("Each draft must be an object.")
            continue
        event_id = item.get("event_id")
        if not isinstance(event_id, str) or event_id not in prepared:
            errors.append("Unknown event_id. Use an ID in the packet.")
            continue
        if event_counts[event_id] > 1:
            if event_id not in seen_events:
                errors.append(f"{event_id}: duplicate event draft.")
            seen_events.add(event_id)
            continue
        seen_events.add(event_id)
        evidence = prepared[event_id]
        headline, paragraphs = item.get("headline"), item.get("paragraphs")
        if not isinstance(headline, str) or not normalized(headline) or len(headline) > 120:
            errors.append(f"{event_id}: supply a descriptive headline under 121 characters.")
            continue
        if normalized(headline) in seen_headlines:
            errors.append(f"{event_id}: headline duplicates another draft or archive article.")
            continue
        if not isinstance(paragraphs, list) or not 1 <= len(paragraphs) <= 8:
            errors.append(f"{event_id}: supply one to eight paragraphs of claim references and optional connective prose.")
            continue
        claim_ids = []
        connectors = []
        seen_context = set()
        for paragraph in paragraphs:
            if not isinstance(paragraph, dict) or set(paragraph) - {"claim_ids", "context_id"}:
                break
            claims, context_id = paragraph.get("claim_ids"), paragraph.get("context_id")
            if (not isinstance(claims, list) or not claims
                    or not all(isinstance(claim, str) for claim in claims)
                    or (context_id is not None and (not isinstance(context_id, str)
                        or context_id not in evidence["context"] or context_id in seen_context))):
                break
            claim_ids.extend(claims)
            connectors.append(evidence["context"].get(context_id, ""))
            seen_context.add(context_id)
        else:
            if claim_ids != evidence["required_order"]:
                errors.append(f"{event_id}: use each required claim once in this order: "
                              + ", ".join(evidence["required_order"]) + ".")
                continue
            if UNSUPPORTED_PROSE.search(headline):
                errors.append(f"{event_id}: keep dates, numbers, direction and policy motives inside approved claims.")
                continue
            rendered = [" ".join(filter(None, [intro, *(evidence["claims"][ref] for ref in paragraph["claim_ids"])]))
                        for paragraph, intro in zip(paragraphs, connectors, strict=True)]
            fingerprint = normalized(" ".join(rendered))
            if fingerprint in seen_bodies:
                errors.append(f"{event_id}: body duplicates another draft.")
                continue
            seen_bodies.add(fingerprint)
            seen_headlines.add(normalized(headline))
            accepted.append({"event_id": event_id, "headline": headline.strip(),
                             "paragraphs": rendered, "source_refs": evidence["sources"],
                             "editorial_status": "awaiting_review"})
            continue
        errors.append(f"{event_id}: each paragraph needs valid claim_ids and an optional approved context_id used at most once.")
    for event_id in prepared:
        if event_id not in seen_events:
            errors.append(f"{event_id}: missing draft.")
    return accepted, errors


def draft_packet(editor, prepared, archive_headlines=(), revisions=1, checkpoint=None):
    """Use the same bounded call path for initial and revised drafts."""
    if type(revisions) is not int or revisions not in (0, 1):
        raise ValueError("At most one revision per model is supported")
    prompt = (
        "Return an object with a drafts array, one draft per requested event. Each has event_id, a concise headline, "
        "and paragraphs with claim_ids (a list of strings) and context_id (null when unused). "
        "Use null for context_id if the event has no context entries. Do not copy claim text into the response. "
        "Return no fields beyond the schema. Use required_order exactly, "
        "group related facts into natural paragraphs, and use each optional approved context ID at most once. "
        "Keep all figures, dates, comparisons and policy claims in the supplied claims. Avoid unsupported "
        "causes, generic headings and boilerplate. Evidence: " + json.dumps(prepared, ensure_ascii=False)
    )
    archive_headlines = tuple(archive_headlines)
    history = []
    valid = {}
    for turn in range(revisions + 1):
        pending = {key: evidence for key, evidence in prepared.items() if key not in valid}
        if turn:
            prompt += "\nRevise only these event IDs: " + ", ".join(pending) + ".\nValidation errors:\n" + "\n".join(history[-1])
        response = editor(prompt)
        payload = response.get("drafts") if isinstance(response, dict) and set(response) == {"drafts"} else response
        drafts, errors = validate_drafts(payload, pending, [*archive_headlines, *(d["headline"] for d in valid.values())])
        valid.update((draft["event_id"], draft) for draft in drafts)
        history.append(errors)
        if checkpoint:
            checkpoint(list(valid.values()), list(history))
        if not errors or len(valid) == len(prepared):
            break
    return list(valid.values()), history

def compare_models(editors, prepared, archive_headlines=()):
    """Evaluate equal evidence. Callers must supply separately authorized editors."""
    if set(editors) != set(MODEL_CONFIG):
        raise ValueError("Comparison requires the pinned Nano and Mini configurations")
    archive_headlines = tuple(archive_headlines)
    results = {}
    for model in MODEL_CONFIG:
        drafts, errors = draft_packet(editors[model], prepared, archive_headlines)
        results[model] = {"drafts": drafts, "validation_errors": errors,
                          "passed_validation": len(drafts), "accepted_articles": 0}
    return results


def main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Prepare reviewed historical evidence without cloud calls.")
    parser.add_argument("packet", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    evidence = prepare_evidence(load_packet(args.packet))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(evidence, file, ensure_ascii=False, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()

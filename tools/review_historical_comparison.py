"""Build blind review sheets and score reconciled historical comparison runs."""
import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import random

from historical_draft_validation import MODEL_CONFIG, load_packet, normalized, prepare_evidence

DIMENSIONS = ("accuracy", "readability", "depth")


def evidence_hash(prepared):
    canonical = json.dumps(prepared, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def blind_review(prepared, outputs):
    if set(outputs) != set(MODEL_CONFIG):
        raise ValueError("Both pinned models are required")
    digest = evidence_hash(prepared)
    rows = []
    runs = set()
    for model, result in outputs.items():
        run = result.get("run")
        if (result.get("model") != MODEL_CONFIG[model][0] or result.get("evidence_sha256") != digest
                or result.get("usage_confirmed") is not True or not isinstance(run, str)
                or not run or run in runs):
            raise ValueError("Comparison runs require pinned models, the same evidence and confirmed usage")
        runs.add(run)
        events = set()
        for draft in result["drafts"]:
            event = draft.get("event_id")
            if event not in prepared or event in events or draft.get("editorial_status") != "awaiting_review":
                raise ValueError("Comparison draft did not pass event or editorial intake")
            events.add(event)
            rows.append((model, draft))
    random.SystemRandom().shuffle(rows)
    mapping = {}
    reviews = []
    for index, (model, draft) in enumerate(rows, 1):
        sample = f"sample-{index:03d}"
        visible_draft = {key: value for key, value in draft.items() if key != "headline_source"}
        mapping[sample] = {"model": model, "event_id": draft["event_id"], "run": outputs[model]["run"],
                           "draft_sha256": evidence_hash(visible_draft),
                           "headline_source": draft.get("headline_source")}
        reviews.append({"sample": sample, "draft": visible_draft,
                        "assessment": {"accepted": None, **dict.fromkeys(DIMENSIONS), "reason": ""}})
    return {"evidence_sha256": digest, "reviews": reviews}, {
        "evidence_sha256": digest, "mapping": mapping, "runs": {m: r["run"] for m, r in outputs.items()}
    }


def score_review(sheet, key, reconciled_debits):
    if sheet["evidence_sha256"] != key["evidence_sha256"]:
        raise ValueError("Review sheet does not match the key")
    mapping = key["mapping"]
    items = sheet["reviews"]
    sample_ids = [item["sample"] for item in items]
    if len(sample_ids) != len(set(sample_ids)) or set(sample_ids) != set(mapping):
        raise ValueError("Every sample must be reviewed exactly once")
    results = {}
    for model, run in key["runs"].items():
        receipt = reconciled_debits[run]
        debit = receipt.get("billed_microusd")
        if type(debit) is not int or debit < 0 or receipt.get("settled") is not True or not receipt.get("evidence"):
            raise ValueError("An actual settled USD debit with billing evidence is required")
        accepted = set()
        accepted_headlines = set()
        accepted_model_headlines = 0
        ratings = []
        rejected = []
        for item in items:
            sample = item["sample"]
            if mapping[sample]["model"] != model:
                continue
            assessment = item["assessment"]
            event_id = mapping[sample]["event_id"]
            if item["draft"]["event_id"] != event_id or evidence_hash(item["draft"]) != mapping[sample]["draft_sha256"]:
                raise ValueError("Review sample event identity changed")
            if type(assessment["accepted"]) is not bool or any(
                type(assessment[dimension]) is not int or not 1 <= assessment[dimension] <= 5
                for dimension in DIMENSIONS
            ):
                raise ValueError("Complete the acceptance decision and all three ratings")
            ratings.append([assessment[d] for d in DIMENSIONS])
            headline = normalized(item["draft"]["headline"])
            if assessment["accepted"]:
                if (assessment["accuracy"] != 5 or assessment["readability"] < 4 or assessment["depth"] < 4
                        or event_id in accepted or headline in accepted_headlines):
                    raise ValueError("Accepted samples must clear the quality bars and be unique per model")
                accepted.add(event_id)
                accepted_model_headlines += mapping[sample].get("headline_source") == "model"
                accepted_headlines.add(headline)
            else:
                if not assessment["reason"].strip():
                    raise ValueError("Rejections require a reason")
                rejected.append({"sample": sample, "reason": assessment["reason"]})
        results[model] = {
            "accepted": len(accepted), "accepted_model_headlines": accepted_model_headlines, "accepted_event_ids": sorted(accepted), "reviewed": len(ratings),
            "rejected": rejected, "billed_microusd": debit,
            "usd_per_accepted": str(Decimal(debit) / 1_000_000 / len(accepted)) if accepted else None,
            "mean_ratings": {d: sum(row[i] for row in ratings) / len(ratings)
                             for i, d in enumerate(DIMENSIONS)} if ratings else None,
        }
    return results


def write_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.write("\n")


def review_artifact(directory):
    report = load_packet(directory / "report.json")
    return {**report, "drafts": load_packet(directory / "drafts.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    blind = commands.add_parser("blind")
    for option in ("packet", "nano", "mini", "sheet", "key"):
        blind.add_argument(f"--{option}", type=Path, required=True)
    score = commands.add_parser("score")
    for option in ("sheet", "key", "debits", "output"):
        score.add_argument(f"--{option}", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "blind":
        sheet, key = blind_review(prepare_evidence(load_packet(args.packet)), {
            "gpt-4.1-nano": review_artifact(args.nano), "gpt-4.1-mini": review_artifact(args.mini),
        })
        if args.sheet == args.key:
            parser.error("Use separate paths for review sheet and private key")
        write_json(args.key, key)
        write_json(args.sheet, sheet)
    else:
        write_json(args.output, score_review(load_packet(args.sheet), load_packet(args.key), load_packet(args.debits)))


if __name__ == "__main__":
    main()

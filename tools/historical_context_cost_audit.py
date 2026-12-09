"""Explain historical context forecasts and the existing reservation bound offline."""

import argparse
from decimal import Decimal
from hashlib import sha256
from itertools import chain, combinations
import json
from pathlib import Path

from historical_context import (
    MAX_CLAIMS, MAX_OUTPUT, MODEL, RESPONSE_SCHEMA, atomic_lines, input_bound,
    maximum_microusd, selection_prompt,
)
from historical_context_azure import MAX_ARTICLES
from historical_draft_validation import MODEL_CONFIG


def prompt_audit(package):
    framing = len(json.dumps(RESPONSE_SCHEMA).encode()) + 64
    writer = len(selection_prompt(package).encode()) + framing
    ids = [item["id"] for item in package["evidence"]]
    all_evidence_checker = len(selection_prompt(package, ids).encode()) + framing
    valid_selections = chain.from_iterable(combinations(ids, n) for n in range(1, MAX_CLAIMS + 1))
    reachable_checker = max(len(selection_prompt(package, selected).encode()) + framing
                            for selected in valid_selections)
    return {
        "writer_bound": writer,
        "forecast_input_bytes": writer + all_evidence_checker,
        "current_input_bound": 2 * input_bound(package),
        "reachable_checker_bound": reachable_checker,
    }


def audit_plan(packages):
    packages = [item for item in packages if item["evidence"]]
    model, input_price, output_price = MODEL_CONFIG[MODEL]
    report = {"model": model, "evidence_ready": len(packages), "batch_size_ceiling": MAX_ARTICLES,
              "bytes_per_estimated_input_token": 4, "estimated_output_tokens_per_article": 64,
              "output_token_ceiling_per_call": MAX_OUTPUT, "batches": []}
    batch_list = report["batches"]
    for start in range(0, len(packages), MAX_ARTICLES):
        batch = packages[start:start + MAX_ARTICLES]
        audit = [prompt_audit(package) for package in batch]
        estimate_tokens = Decimal(sum(item["forecast_input_bytes"] for item in audit)) / 4
        planning_output = 64 * len(batch)
        bounded_output = 2 * MAX_OUTPUT * len(batch)
        current_input = sum(item["current_input_bound"] for item in audit)
        tighter_input = sum(item["writer_bound"] + item["reachable_checker_bound"] for item in audit)
        estimate = estimate_tokens * input_price + planning_output * output_price
        held = maximum_microusd(batch)
        tighter = (tighter_input * input_price + bounded_output * output_price).__ceil__()
        batch_list.append({
            "articles": len(batch),
            "planning_estimate_microusd": float(estimate),
            "current_reservation_microusd": held,
            "input_bound_premium_microusd": float((current_input - estimate_tokens) * input_price),
            "output_bound_premium_microusd": float((bounded_output - planning_output) * output_price),
            "rounding_microusd": float(held - current_input * input_price - bounded_output * output_price),
            "offline_reachable_selection_bound_microusd": tighter,
            "offline_potential_savings_microusd": held - tighter,
        })
    for name in ("planning_estimate_microusd", "current_reservation_microusd",
                 "input_bound_premium_microusd", "output_bound_premium_microusd", "rounding_microusd",
                 "offline_reachable_selection_bound_microusd", "offline_potential_savings_microusd"):
        report[name] = sum(batch[name] for batch in batch_list)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    content = args.plan.read_bytes()
    packages = [json.loads(line)["package"] for line in content.splitlines()]
    result = {"plan_sha256": sha256(content).hexdigest(), **audit_plan(packages), "azure_requests": 0}
    atomic_lines(args.output, [result])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

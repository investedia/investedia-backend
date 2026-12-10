"""Explain historical context forecasts and the existing reservation bound offline."""

import argparse
from decimal import Decimal
from hashlib import sha1, sha256
from itertools import chain, combinations
import json
import os
from pathlib import Path

from historical_context import (
    MAX_CLAIMS, MAX_OUTPUT, MODEL, RESPONSE_SCHEMA, atomic_lines, canonical, input_bound,
    maximum_microusd, selection_prompt,
)
from historical_context_azure import MAX_ARTICLES
from historical_draft_validation import MODEL_CONFIG


ENCODING_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
ENCODING_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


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


def compact_prompt(prompt):
    """Audit-only serialization that preserves all source and temporal fields."""
    instructions, raw = prompt.split("Data: ", 1)
    data = json.loads(raw)
    fields = ("id", "text", "period", "source", "retrospective")
    compact = {"headline": data["headline"], "date": data["date"], "fields": fields,
               "evidence": [[item[field] for field in fields] for item in data["evidence"]]}
    candidate = instructions + "Data: " + canonical(compact)
    return candidate if len(candidate.encode()) < len(prompt.encode()) else prompt


def tokenized_projection(packages, token_count, *, eligible_count, sample_size=512):
    """Use local tokenizer counts. Provider envelope, output and checker rate remain estimates."""
    ready = sum(bool(item["evidence"]) for item in packages)
    sample = sorted((item for item in packages if item["evidence"]),
                    key=lambda item: sha256(item["article"]["id"].encode()).hexdigest())[:sample_size]
    if not sample:
        raise ValueError("Token projections need an evidence-ready sample")
    _, input_price, output_price = MODEL_CONFIG[MODEL]
    framing = token_count(json.dumps(RESPONSE_SCHEMA)) + 64
    empty_output = token_count(canonical({"claim_ids": []})) + 8
    nominal_writer = nominal_checker = screen = compact_writer = compact_checker = Decimal(0)
    for package in sample:
        ids = [item["id"] for item in package["evidence"]]
        writer = selection_prompt(package)
        answers = list(chain.from_iterable(combinations(ids, n) for n in range(1, MAX_CLAIMS + 1)))
        checker = [selection_prompt(package, answer) for answer in answers]
        output = max(token_count(canonical({"claim_ids": answer})) for answer in answers) + 8
        cost = lambda prompt: (token_count(prompt) + framing) * input_price + output * output_price
        nominal_writer += cost(writer)
        nominal_checker += max(map(cost, checker))
        compact_writer += cost(compact_prompt(writer))
        compact_checker += max(cost(compact_prompt(prompt)) for prompt in checker)
        screen += (token_count(writer) + framing) * input_price + empty_output * output_price
    average_bound = sum(maximum_microusd([package]) for package in sample) / len(sample)
    stages = {"writer_abstains": screen, "half_get_second_pass": (nominal_writer + nominal_checker / 2),
              "all_get_second_pass": nominal_writer + nominal_checker,
              "compact_all_get_second_pass": compact_writer + compact_checker}
    scenarios = []
    for total in (1000, 10000, eligible_count, ready):
        scenarios.append({"articles": total,
                          **{stage + "_usd": round(float(value / len(sample)) * total / 1e6, 4)
                             for stage, value in stages.items()},
                          "current_reservation_projection_usd": round(average_bound * total / 1e6, 4)})
    return {"sample": len(sample), "evidence_ready": ready, "eligible": eligible_count, "scenarios": scenarios,
            "tokenizer_envelope_allowance_per_call": 64, "output_format_allowance_per_call": 8,
            "live_meter_verified": False, "runtime_reservation_changed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokenized-projection", action="store_true",
                        help="Measure the complete snapshot with a locally cached tiktoken tokenizer")
    args = parser.parse_args()
    content = args.plan.read_bytes()
    packages = [json.loads(line)["package"] for line in content.splitlines()]
    if args.tokenized_projection:
        cache_dir = os.environ.get("TIKTOKEN_CACHE_DIR")
        cache_key = sha1(ENCODING_URL.encode()).hexdigest()
        cached = Path(cache_dir) / cache_key if cache_dir else None
        if not cached or not cached.is_file() or sha256(cached.read_bytes()).hexdigest() != ENCODING_SHA256:
            parser.error("Tokenized audit needs the verified o200k_base file in TIKTOKEN_CACHE_DIR")
        import tiktoken
        if tiktoken.__version__ != "0.12.0":
            parser.error("Tokenized audit expects tiktoken 0.12.0")
        encoder = tiktoken.encoding_for_model(MODEL)
        token_count = lambda value: len(encoder.encode_ordinary(value))
        result = {"plan_sha256": sha256(content).hexdigest(), "azure_requests": 0,
                  "encoding": encoder.name, "encoding_sha256": ENCODING_SHA256,
                  "tokenizer_version": tiktoken.__version__,
                  **tokenized_projection(packages, token_count, eligible_count=len(packages))}
    else:
        result = {"plan_sha256": sha256(content).hexdigest(), **audit_plan(packages), "azure_requests": 0}
    atomic_lines(args.output, [result])
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

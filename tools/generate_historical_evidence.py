"""Generate a review-only evidence packet after its dedicated ledger reservation."""
import importlib.util
import json
import os
from pathlib import Path

from historical_draft_validation import MODEL_CONFIG, draft_packet, draft_response_format, load_packet, prepare_evidence
from review_historical_comparison import evidence_hash

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://investedia-openai-resource.openai.azure.com"
ALLOCATIONS = {
    "historical-evidence-v1": ("gpt-4.1-nano", 10_000, "historical-evidence-v1.json"),
    "historical-comparison-nano-v1": ("gpt-4.1-nano", 20_000, "historical-comparison-v1.json"),
    "historical-comparison-mini-v1": ("gpt-4.1-mini", 70_000, "historical-comparison-v1.json"),
}


def main():
    allocation = os.environ.get("EVIDENCE_ALLOCATION", "historical-evidence-v1")
    model, ceiling, packet_name = ALLOCATIONS[allocation]
    run = "/".join(os.environ[key] for key in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    reservation = json.loads(Path(os.environ["EVIDENCE_RESERVATION"]).read_text())
    if (os.environ["AZURE_OPENAI_ENDPOINT"].strip().rstrip("/") != ENDPOINT
            or reservation.get("run") != run or reservation.get("reserved_microusd") != ceiling
            or type(reservation.get("reserved_microeur")) is not int
            or reservation["reserved_microeur"] < ceiling):
        raise SystemExit("Verified original account and USD/EUR reservation required")
    spec = importlib.util.spec_from_file_location("gdelt_backfill", ROOT / "tools/gdelt-backfill.py")
    gdelt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gdelt)

    source = load_packet(ROOT / "data/coverage" / packet_name)
    evidence = prepare_evidence(source)
    os.environ["AZURE_PILOT_EXPECTED_RESPONSE_MODEL"] = MODEL_CONFIG[model][0]
    budget = gdelt.Budget(None, 2)
    editor = gdelt.AzureEditor(ENDPOINT, os.environ["AZURE_OPENAI_API_KEY"],
                               model, budget, ceiling / 1_000_000, model=model,
                               response_format=draft_response_format(evidence))
    output = Path(os.environ["EVIDENCE_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    archive_headlines = [row["title"] for row in gdelt.local_events(ROOT / "assets/globe/events")
                         if isinstance(row.get("title"), str)]
    drafts = []
    validation_errors = []

    def save_checkpoint(valid, history):
        nonlocal drafts, validation_errors
        drafts, validation_errors = valid, history
        (output / "drafts.json").write_text(json.dumps(drafts, indent=2, ensure_ascii=False) + "\n")

    try:
        draft_packet(editor, evidence, archive_headlines, checkpoint=save_checkpoint)
    finally:
        report = {"allocation": allocation, "run": run, "generated_reviewable_drafts": len(drafts),
                  "model": MODEL_CONFIG[model][0], "evidence_sha256": evidence_hash(evidence),
                  "usage_confirmed": budget.calls > 0 and budget.calls == budget.usage_known_calls
                      and not any(call.get("usage_unconfirmed") for call in budget.call_log),
                  "accepted_articles": 0, "validation_errors": validation_errors, "calls": budget.calls, "usage": dict(budget.usage),
                  "uncached_upper_estimate_usd": round(editor.spent, 8),
                  "stop_reason": budget.stop_reason, "calls_detail": budget.call_log}
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()

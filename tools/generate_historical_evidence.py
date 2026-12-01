"""Generate one review-only Nano draft packet after the dedicated ledger reservation."""
import importlib.util
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "https://investedia-openai-resource.openai.azure.com"
ALLOCATION = "historical-evidence-v1"


def main():
    run = "/".join(os.environ[key] for key in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    reservation = json.loads(Path(os.environ["EVIDENCE_RESERVATION"]).read_text())
    if (os.environ["AZURE_OPENAI_ENDPOINT"].strip().rstrip("/") != ENDPOINT
            or reservation.get("run") != run or reservation.get("reserved_microusd") != 10_000
            or type(reservation.get("reserved_microeur")) is not int
            or reservation["reserved_microeur"] < 10_000):
        raise SystemExit("Verified original account and USD/EUR reservation required")
    os.environ["AZURE_PILOT_EXPECTED_RESPONSE_MODEL"] = "gpt-4.1-nano-2025-04-14"
    spec = importlib.util.spec_from_file_location("gdelt_backfill", ROOT / "tools/gdelt-backfill.py")
    gdelt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gdelt)

    source = json.loads((ROOT / "data/coverage/historical-evidence-v1.json").read_text())
    prompt = (
        "Write exactly two independent drafts in natural financial journalism, about 200–350 words each "
        "where the evidence supports it. Use only facts in the provided packet. Use original prose, "
        "explain monetary policy concepts carefully, distinguish annual context from effective-dated target "
        "observations, avoid causal or market reaction claims and omit announcement dates. Use selective "
        "bolding and no generic headings. Return a JSON list of objects with event_id, headline, "
        "paragraphs (array of strings), and source_urls (array of cited URLs from the packet). "
        "No editorial instructions or copied text in the drafts. Evidence: "
        + json.dumps(source, ensure_ascii=False)
    )
    budget = gdelt.Budget(None, 1)
    editor = gdelt.AzureEditor(ENDPOINT, os.environ["AZURE_OPENAI_API_KEY"],
                               "gpt-4.1-nano", budget, 0.01, model="gpt-4.1-nano")
    output = Path(os.environ["EVIDENCE_OUTPUT"])
    output.mkdir(parents=True, exist_ok=True)
    drafts = []
    try:
        candidates = editor(prompt)
        if isinstance(candidates, list):
            evidence = {article["event_id"]: article for article in source["articles"]}
            seen = set()
            for item in candidates:
                if not isinstance(item, dict):
                    continue
                event_id = item.get("event_id")
                if not isinstance(event_id, str) or event_id not in evidence or event_id in seen:
                    continue
                if not isinstance(item.get("headline"), str) or not item["headline"].strip():
                    continue
                paragraphs = item.get("paragraphs")
                urls = item.get("source_urls")
                entry = evidence[event_id]
                expected_urls = {entry["selic_target_percent"]["url"], entry["annual_context"]["url"]}
                if (not isinstance(paragraphs, list) or not paragraphs
                        or not all(isinstance(p, str) and p.strip() for p in paragraphs)
                        or not isinstance(urls, list) or not all(isinstance(u, str) for u in urls)
                        or set(urls) != expected_urls):
                    continue
                seen.add(event_id)
                drafts.append(item)
        (output / "drafts.json").write_text(json.dumps(drafts, indent=2, ensure_ascii=False) + "\n")
    finally:
        report = {"allocation": ALLOCATION, "run": run, "generated_reviewable_drafts": len(drafts),
                  "accepted_articles": 0, "calls": budget.calls, "usage": dict(budget.usage),
                  "uncached_upper_estimate_usd": round(editor.spent, 8),
                  "stop_reason": budget.stop_reason, "calls_detail": budget.call_log}
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()

"""Repair the recovered 862-row glossary as an offline publication candidate."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import unicodedata

from reconcile_glossary import audit

COLLISIONS = {
    "risk-reward-ratio": {
        "term": "Risk–reward ratio",
        "short": "A comparison between the potential loss and potential gain on a trade.",
        "plain": "The ratio compares two estimated outcomes under a stated convention. A risk-to-reward ratio uses potential loss first, while a reward-to-risk ratio reverses the order. The ratio alone says nothing about either outcome’s probability.",
        "example": "Risking €20 for a possible €60 gain gives a risk-to-reward ratio of 1:3. The reward-to-risk ratio is 3:1.",
        "mistakes": ["Reversing the two quantities without saying so.", "Treating estimated losses or gains as guaranteed outcomes."]
    },
    "stop-loss-order": {
        "term": "Stop-loss order",
        "short": "An order designed to limit loss by triggering an exit when a specified price is reached.",
        "plain": "A stop-market order becomes a market order when triggered. Its execution may differ from the stop price, particularly when prices gap. A stop-limit order instead sets a price limit and may not execute.",
        "example": "A sell stop-market order with a €45 trigger may execute below €45 if the market opens beneath that level.",
        "mistakes": ["Treating the trigger as a guaranteed execution price.", "Assuming a stop-limit order always fills."]
    },
}

REVIEWED = {
    "asset-class": {},
    "automatic-transfer": {},
    "beneficiary": {
        "plain": "A beneficiary is a person or entity named to receive money or property under an account, policy, trust or will. The designation and local law determine when and how the assets pass. Naming someone does not guarantee immediate payment or prevent disputes."
    },
    "budgeting": {},
    "checking-account": {},
    "compound-growth": {
        "plain": "Compounding occurs when returns are applied to a balance that already includes earlier returns. Positive returns can accelerate growth when reinvested. Losses, fees and withdrawals also affect the balance on which future returns are calculated."
    },
    "credit-limit": {
        "plain": "A credit limit is the maximum credit the issuer makes available on an account. Purchases, existing balances and some pending authorizations can reduce available credit. The limit is set by the lender and is separate from the amount a borrower can afford to repay.",
        "mistakes": ["Treating the limit as a spending target.", "Assuming a lender will authorize spending above the limit or handle every excess the same way."]
    },
    "debit-card": {
        "mistakes": ["Assuming every transaction will be declined before an overdraft occurs.", "Confusing a debit card with a credit card, which uses borrowed funds."]
    }
}


def key(label):
    normalized = unicodedata.normalize("NFKC", label).casefold()
    return "".join(re.findall(r"[^\W_]+", normalized))


def repair(data):
    before, _ = audit(data)
    if before["entries"] != 862 or set(before["duplicate_slugs"]) != set(COLLISIONS):
        raise ValueError("unexpected glossary snapshot; inspect before applying corrections")
    if set(before["unchecked"]) != set(REVIEWED):
        raise ValueError("unchecked terms differ from the manually reviewed set")

    grouped = defaultdict(list)
    for row in data["entries"]:
        grouped[row["slug"]].append(row)

    entries = []
    aliases = defaultdict(set)
    for slug, group in grouped.items():
        result = dict(group[0])
        if slug in COLLISIONS:
            result.update(COLLISIONS[slug])
            result["related"] = [label for row in group for label in row.get("related", [])]
        if slug in REVIEWED:
            result.update(REVIEWED[slug])
        if slug in COLLISIONS or slug in REVIEWED:
            result["checked"] = True
            result["review_method"] = "manual_draft_review"
        for label in [result["term"], *(row["term"] for row in group)]:
            aliases[key(label)].add(slug)
        entries.append(result)

    terms = {row["slug"]: row["term"] for row in entries}
    removed = 0
    for row in entries:
        resolved = []
        for label in row.get("related", []):
            targets = aliases[key(label)]
            if len(targets) != 1:
                removed += 1
                continue
            target = next(iter(targets))
            if target != row["slug"] and terms[target] not in resolved:
                resolved.append(terms[target])
        row["related"] = resolved

    draft = {**data, "count": len(entries), "entries": entries, "publication_status": "draft",
             "notice": "Educational only. Not investment advice. Recovered draft pending publication approval."}
    report, _ = audit(draft)
    if report["duplicate_slugs"] or report["unchecked"] or report["unresolved_related_labels"]:
        raise ValueError("glossary repair did not converge")
    report.update(merged_duplicate_rows=before["entries"] - report["entries"],
                  removed_unresolved_related_references=removed, manually_reviewed_rows=len(REVIEWED))
    return draft, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    repaired, report = repair(json.loads(args.source.read_bytes()))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(repaired, file, ensure_ascii=False, indent=2)
        file.write("\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

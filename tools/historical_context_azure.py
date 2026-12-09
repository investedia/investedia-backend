"""Generate review proposals for an approved enrichment plan through the shared Azure ledger."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from historical_context import (
    MAX_OUTPUT, MODEL, RESPONSE_SCHEMA, atomic_lines, canonical, checked_claims, digest,
    input_bound, maximum_microusd, open_state, proposal, selection_prompt,
)
from historical_context_sources import public_url
from historical_draft_validation import MODEL_CONFIG
from historical_v3_generate import _gdelt


MODEL_REVISION = MODEL_CONFIG[MODEL][0]
MAX_ARTICLES = 50  # Shared ledger accepts at most 100 known calls per batch.
RESERVATION_DENIALS = {
    "another_run_is_unreconciled", "budget_exhausted", "cumulative_budget_exhausted",
    "current_credit_required", "eur_reserve_would_be_breached", "invalid_reservation",
    "previous_billing_exceeded_reservation", "settled_pilot_required",
}


class ReservationDenied(ValueError):
    """The authoritative ledger explicitly rejected the new reservation."""


def ledger_client(url, token, redirect_handler):
    if not public_url(url) or not token or len(token) < 32 or "?" in url or "#" in url:
        raise ValueError("Invalid shared Azure ledger configuration")
    opener = build_opener(redirect_handler())

    def send(route, data):
        request = Request(url.rstrip("/") + route, data=canonical(data).encode(), method="POST",
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=30) as reply:
                return json.load(reply)
        except HTTPError as error:
            with error:
                if route == "/reserve" and error.code in {400, 409}:
                    try:
                        reason = json.loads(error.read(2048)).get("error")
                    except (ValueError, AttributeError):
                        reason = None
                    if isinstance(reason, str) and reason in RESERVATION_DENIALS:
                        raise ReservationDenied(reason) from None
                raise

    return send


def paid_state(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS context_runs (
            run TEXT PRIMARY KEY, allocation TEXT NOT NULL, plan TEXT NOT NULL,
            cap INTEGER NOT NULL, state TEXT NOT NULL, completion TEXT
        );
        CREATE TABLE IF NOT EXISTS context_calls (
            run TEXT NOT NULL, package TEXT NOT NULL, stage TEXT NOT NULL,
            receipt TEXT, PRIMARY KEY(run, package, stage)
        );
        CREATE TABLE IF NOT EXISTS context_work (
            package TEXT NOT NULL, model TEXT NOT NULL, run TEXT NOT NULL,
            PRIMARY KEY(package, model)
        );
        CREATE TABLE IF NOT EXISTS context_proposals (
            package TEXT NOT NULL, model TEXT NOT NULL, proposal TEXT NOT NULL,
            PRIMARY KEY(package, model)
        );
    """)


def load_plan(db, data, expected):
    if sha256(data).hexdigest() != expected:
        raise ValueError("Approved plan digest mismatch")
    packages = []
    seen = set()
    for line in data.splitlines():
        package = json.loads(line)["package"]
        key = package["package_sha256"]
        saved = db.execute("SELECT package FROM packages WHERE digest=?", (key,)).fetchone()
        if not saved or saved[0] != canonical(package) or key != digest({
                name: value for name, value in package.items() if name != "package_sha256"}):
            raise ValueError("Plan package does not match local evidence checkpoint")
        if package["article"]["id"] in seen:
            raise ValueError("Plan repeats an article")
        seen.add(package["article"]["id"])
        if package["evidence"]:
            packages.append(package)
    if len(packages) > MAX_ARTICLES:
        raise ValueError("An approved batch may contain at most 50 evidence-ready articles")
    return packages


def request_claims(db, run, package, stage, editor, proposed=None):
    key = package["package_sha256"]
    with db:
        db.execute("INSERT INTO context_calls (run, package, stage) VALUES (?, ?, ?)", (run, key, stage))
    prior_call_count = len(editor.budget.call_log)
    try:
        return editor(selection_prompt(package, proposed))
    finally:
        if len(editor.budget.call_log) > prior_call_count:
            with db:
                db.execute("UPDATE context_calls SET receipt=? WHERE run=? AND package=? AND stage=?",
                           (canonical(editor.budget.call_log[-1]), run, key, stage))


def generate(db, packages, *, run, allocation, plan_digest, max_microusd, ledger, editor_factory):
    """Resume cached proposals or replay completion. Ambiguous submits stay held."""
    paid_state(db)
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,160}", run):
        raise ValueError("Invalid shared ledger run ID")
    if not re.fullmatch(r"historical-context-[a-z0-9-]{1,22}", allocation):
        raise ValueError("Use an owner-authorized historical-context allocation")
    prior = db.execute("SELECT allocation,plan,cap,state,completion FROM context_runs WHERE run=?",
                       (run,)).fetchone()
    if prior and prior[:3] != (allocation, plan_digest, max_microusd):
        raise ValueError("Run ID already binds different approved inputs")
    results, remaining = {}, []
    for package in packages:
        key = package["package_sha256"]
        saved = db.execute("SELECT proposal FROM context_proposals WHERE package=? AND model=?",
                           (key, MODEL_REVISION)).fetchone()
        if saved:
            results[key] = json.loads(saved[0])
        else:
            remaining.append(package)

    if prior:
        if prior[3] == "denied":
            raise ValueError("Ledger denied this run. A new approved run can reuse its packages.")
        if prior[3] not in {"usage_ready", "completed"}:
            raise ValueError("Run has uncertain state. Reconcile through the existing ledger operator.")
        if remaining:
            raise ValueError("Recorded completion lacks one or more local proposals")
        if prior[3] == "usage_ready":
            complete(db, ledger, json.loads(prior[4]))
        return [results[p["package_sha256"]] for p in packages]
    if not remaining:
        return [results[p["package_sha256"]] for p in packages]

    ceiling = maximum_microusd(remaining)
    if not 0 < ceiling <= max_microusd:
        raise ValueError(f"Approved cap is below the request bound of {ceiling} micro-USD")
    if sum(2 * input_bound(p) for p in remaining) > 1_000_000:
        raise ValueError("Approved batch exceeds the existing ledger usage receipt limit")
    editor = editor_factory(ceiling, 2 * len(remaining))
    with db:
        # A concurrent replay can never issue a second reservation for this run.
        db.execute("INSERT INTO context_runs VALUES (?, ?, ?, ?, 'reserving', NULL)",
                   (run, allocation, plan_digest, max_microusd))
        for package in remaining:
            key = package["package_sha256"]
            inserted = db.execute("INSERT OR IGNORE INTO context_work VALUES (?, ?, ?)",
                                  (key, MODEL_REVISION, run)).rowcount
            if not inserted:
                raise ValueError("An existing run already claimed this package. Check its local receipt.")
    try:
        reservation = ledger("/reserve", {"run": run, "allocation": allocation, "microusd": ceiling})
    except ReservationDenied:
        with db:
            db.execute("DELETE FROM context_work WHERE run=?", (run,))
            db.execute("UPDATE context_runs SET state='denied' WHERE run=?", (run,))
        raise
    if (reservation.get("run") != run or reservation.get("reserved_microusd") != ceiling
            or type(reservation.get("reserved_microeur")) is not int or reservation["reserved_microeur"] <= 0):
        raise ValueError("Shared ledger did not confirm the requested reservation")
    with db:
        db.execute("UPDATE context_runs SET state='reserved' WHERE run=?", (run,))

    for package in remaining:
        key = package["package_sha256"]
        selection = request_claims(db, run, package, "proposal", editor)
        claims = []
        rejected = False
        try:
            checked_claims(package, selection)
        except ValueError:
            rejected = True
        if not rejected and selection["claim_ids"]:
            approved = set(selection["claim_ids"])
            check = request_claims(db, run, package, "checker", editor, approved)
            try:
                claims = checked_claims(package, check, approved)
            except ValueError:
                rejected = True
        result = proposal(package, claims, "azure_selection")
        if rejected:
            result["status"] = "rejected_by_validation"
        with db:
            db.execute("INSERT INTO context_proposals VALUES (?, ?, ?)",
                       (key, MODEL_REVISION, canonical(result)))
        results[key] = result

    receipts = editor.budget.call_log
    if not receipts or any(receipt.get("usage_unconfirmed") or receipt.get("model_mismatch")
                           or type(receipt.get("input_tokens")) is not int
                           or type(receipt.get("output_tokens")) is not int for receipt in receipts):
        raise ValueError("Azure usage is unconfirmed. Keep the reservation held.")
    usage = {"run": run, "model": MODEL_REVISION, "known_calls": len(receipts),
             "input_tokens": sum(receipt["input_tokens"] for receipt in receipts),
             "output_tokens": sum(receipt["output_tokens"] for receipt in receipts)}
    with db:
        db.execute("UPDATE context_runs SET state='usage_ready', completion=? WHERE run=?",
                   (canonical(usage), run))
    complete(db, ledger, usage)
    return [results[p["package_sha256"]] for p in packages]


def complete(db, ledger, usage):
    receipt = ledger("/complete", usage)
    if receipt.get("completed") is not True:
        raise ValueError("Ledger completion is unconfirmed")
    with db:
        db.execute("UPDATE context_runs SET state='completed' WHERE run=?", (usage["run"],))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved-plan", required=True, type=Path)
    parser.add_argument("--approved-plan-sha256", required=True)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--allocation", required=True)
    parser.add_argument("--max-microusd", required=True, type=int)
    args = parser.parse_args()
    if args.max_microusd < 1:
        parser.error("--max-microusd must be positive")
    gdelt = _gdelt()

    def ledger(route, data):
        send = ledger_client(os.environ["AZURE_BUDGET_LEDGER_URL"], os.environ["AZURE_LEDGER_PILOT"],
                             gdelt.RejectAzureRedirect)
        return send(route, data)

    def editor_factory(ceiling, calls):
        editor = gdelt.AzureEditor(os.environ["AZURE_OPENAI_ENDPOINT"], os.environ["AZURE_OPENAI_API_KEY"],
                                  os.environ["AZURE_OPENAI_DEPLOYMENT"], gdelt.Budget(None, calls),
                                  ceiling / 1_000_000, model=MODEL, response_format=RESPONSE_SCHEMA,
                                  max_output_tokens=MAX_OUTPUT)
        editor.expected_model = MODEL_REVISION
        return editor

    try:
        with closing(open_state(args.state)) as db:
            packages = load_plan(db, args.approved_plan.read_bytes(), args.approved_plan_sha256)
            results = generate(db, packages, run=args.run_id, allocation=args.allocation,
                               plan_digest=args.approved_plan_sha256, max_microusd=args.max_microusd,
                               ledger=ledger, editor_factory=editor_factory)
            atomic_lines(args.output, ({"package": package, "proposal": result}
                                       for package, result in zip(packages, results)))
    except (ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

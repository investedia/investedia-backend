"""One authoritative SQLite budget ledger. All participating runners use one server."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3

# USD limits and EUR credit use integer millionths of their respective currencies.
EUR_RESERVE = 5_000_000
SCALE = 1_000_000
LIMITS = {"pilot": 1_000_000, "backfill": 25_000_000, "investedia-library": 5_000_000,
          "education": 8_000_000, "guidify-library": 9_000_000}
CREDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS credit_snapshot (
    id INTEGER PRIMARY KEY CHECK(id=1), balance_microeur INTEGER NOT NULL,
    max_eur_per_usd_micros INTEGER NOT NULL, billed_at_snapshot INTEGER NOT NULL,
    expires_at TEXT NOT NULL, evidence TEXT NOT NULL
);
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY CHECK(id=1), ceiling INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reservation (
    run TEXT PRIMARY KEY, stream TEXT NOT NULL, ceiling INTEGER NOT NULL,
    billed INTEGER CHECK(billed >= 0), evidence TEXT,
    reserved_microeur INTEGER, billed_microeur INTEGER,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class BudgetDenied(ValueError):
    pass


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def initialize(path, ceiling):
    if type(ceiling) is not int or not 0 < ceiling <= sum(LIMITS.values()):
        raise BudgetDenied("invalid_aggregate_ceiling")
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA + CREDIT_SCHEMA)
        db.execute("INSERT INTO budget VALUES (1, ?)", (ceiling,))


def ensure_eur_columns(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(reservation)")}
    for column in ("reserved_microeur", "billed_microeur"):
        if column not in columns:
            db.execute(f"ALTER TABLE reservation ADD COLUMN {column} INTEGER")


def configure_credit(path, balance, upper_rate, expires_at, evidence):
    """Replace the EUR snapshot after accounting for all charges already reflected in it."""
    if type(balance) is not int or not EUR_RESERVE <= balance <= 1_000_000_000:
        raise BudgetDenied("invalid_eur_credit")
    if type(upper_rate) is not int or not 0 < upper_rate <= 10 * SCALE:
        raise BudgetDenied("invalid_eur_per_usd_bound")
    expiry = datetime.fromisoformat(expires_at)
    if expiry.utcoffset() is None or expiry <= datetime.now(timezone.utc) or not evidence.strip():
        raise BudgetDenied("current_credit_and_rate_evidence_required")
    with transaction(path) as db:
        db.execute(CREDIT_SCHEMA)
        ensure_eur_columns(db)
        if db.execute("SELECT 1 FROM reservation WHERE billed IS NULL").fetchone():
            raise BudgetDenied("another_run_is_unreconciled")
        total = db.execute("SELECT COALESCE(SUM(billed_microeur),0) FROM reservation").fetchone()[0]
        db.execute("INSERT OR REPLACE INTO credit_snapshot VALUES (1, ?, ?, ?, ?, ?)",
                   (balance, upper_rate, total, expiry.isoformat(), evidence))


def reserve_credit(db, amount):
    snapshot = db.execute("SELECT balance_microeur,max_eur_per_usd_micros,billed_at_snapshot,expires_at "
                          "FROM credit_snapshot WHERE id=1").fetchone()
    if not snapshot:
        raise BudgetDenied("eur_credit_required")
    balance, rate, baseline, expiry = snapshot
    if datetime.fromisoformat(expiry) <= datetime.now(timezone.utc):
        raise BudgetDenied("eur_credit_snapshot_expired")
    billed = db.execute("SELECT COALESCE(SUM(billed_microeur),0) FROM reservation").fetchone()[0]
    reserved = (amount * rate + SCALE - 1) // SCALE
    if billed - baseline + reserved > balance - EUR_RESERVE:
        raise BudgetDenied("eur_reserve_would_be_breached")
    return reserved


def reserve(path, run, stream, amount):
    if not isinstance(run, str) or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,160}", run):
        raise BudgetDenied("invalid_run_id")
    if not isinstance(stream, str) or stream not in LIMITS or type(amount) is not int or amount <= 0:
        raise BudgetDenied("invalid_reservation")
    with transaction(path) as db:
        ceiling = db.execute("SELECT ceiling FROM budget WHERE id=1").fetchone()[0]
        if db.execute("SELECT 1 FROM reservation WHERE run=?", (run,)).fetchone():
            raise BudgetDenied("run_already_reserved")
        if db.execute("SELECT 1 FROM reservation WHERE billed IS NULL").fetchone():
            raise BudgetDenied("another_run_is_unreconciled")
        total = db.execute("SELECT COALESCE(SUM(billed),0) FROM reservation").fetchone()[0]
        spent = db.execute("SELECT COALESCE(SUM(billed),0) FROM reservation WHERE stream=?", (stream,)).fetchone()[0]
        if total + amount > ceiling or spent + amount > LIMITS[stream]:
            raise BudgetDenied("budget_exhausted")
        reserved_eur = reserve_credit(db, amount)
        db.execute("INSERT INTO reservation(run,stream,ceiling,reserved_microeur) VALUES (?,?,?,?)",
                   (run, stream, amount, reserved_eur))
    return {"run": run, "reserved_microusd": amount, "reserved_microeur": reserved_eur}


def settle(path, run, billed, evidence, billed_eur):
    """Privileged reconciliation after checking actual Azure billing. Record overruns in full."""
    if (type(billed) is not int or billed < 0 or type(billed_eur) is not int
            or billed_eur < 0 or not evidence.strip()):
        raise BudgetDenied("billing_evidence_required")
    with transaction(path) as db:
        ensure_eur_columns(db)
        prior = db.execute("SELECT billed, billed_microeur, evidence FROM reservation WHERE run=?",
                           (run,)).fetchone()
        if prior is None:
            raise BudgetDenied("no_open_reservation")
        if prior[0] is not None:
            if prior != (billed, billed_eur, evidence):
                raise BudgetDenied("settlement_conflicts_with_recorded_receipt")
            return
        db.execute("UPDATE reservation SET billed=?, billed_microeur=?, evidence=? WHERE run=?",
                   (billed, billed_eur, evidence, run))


def status(path):
    with transaction(path) as db:
        snapshot = db.execute("SELECT balance_microeur,billed_at_snapshot,expires_at "
                              "FROM credit_snapshot WHERE id=1").fetchone()
        open_run = db.execute("SELECT run,ceiling,reserved_microeur FROM reservation "
                              "WHERE billed IS NULL").fetchone()
        if not snapshot:
            return {"credit_ready": False, "open_run": open_run}
        balance, baseline, expiry = snapshot
        billed = db.execute("SELECT COALESCE(SUM(billed_microeur),0) FROM reservation").fetchone()[0]
        return {"credit_ready": datetime.fromisoformat(expiry) > datetime.now(timezone.utc),
                "credit_expires_at": expiry,
                "available_above_reserve_microeur": max(0, balance - EUR_RESERVE - (billed - baseline)),
                "open_run": open_run}


def backup(path, destination):
    # SQLite's backup API includes committed transactions even if the source uses WAL.
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        source_uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source_uri, uri=True)) as source, closing(sqlite3.connect(destination)) as target:
            source.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("backup failed SQLite integrity check")
    except Exception:
        os.unlink(destination)
        raise


def serve(path, port, tokens):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/health":
                return self.send_error(404)
            try:
                ready = status(path)["credit_ready"]
            except sqlite3.Error:
                ready = False
            self.send_response(204 if ready else 503)
            self.end_headers()

        def do_POST(self):
            if self.path != "/reserve":
                return self.send_error(404)
            presented = self.headers.get("Authorization", "").encode()
            stream = next((name for name, token in tokens.items()
                           if hmac.compare_digest(presented, b"Bearer " + token.encode())), None)
            if stream is None:
                return self.send_error(403)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2048:
                    return self.send_error(400)
                body = json.loads(self.rfile.read(length))
                result = reserve(path, body["run"], stream, body["microusd"])
            except BudgetDenied as error:
                return self.send_error(409, str(error))
            except (ValueError, KeyError, TypeError):
                return self.send_error(400)
            except sqlite3.Error:
                return self.send_error(503)
            encoded = json.dumps(result).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("initialize")
    init.add_argument("ceiling_microusd", type=int)
    credits = commands.add_parser("credit")
    credits.add_argument("balance_microeur", type=int)
    credits.add_argument("max_eur_per_usd_micros", type=int)
    credits.add_argument("expires_at", help="Timezone-aware ISO timestamp")
    credits.add_argument("evidence")
    commands.add_parser("status")
    backup_command = commands.add_parser("backup")
    backup_command.add_argument("destination")
    server = commands.add_parser("serve")
    server.add_argument("--port", type=int, default=8791)
    reconcile = commands.add_parser("settle")
    reconcile.add_argument("run")
    reconcile.add_argument("billed_microusd", type=int)
    reconcile.add_argument("evidence")
    reconcile.add_argument("--billed-microeur", type=int, required=True)
    args = parser.parse_args()
    if args.command == "initialize":
        initialize(args.db, args.ceiling_microusd)
    elif args.command == "credit":
        configure_credit(args.db, args.balance_microeur, args.max_eur_per_usd_micros,
                         args.expires_at, args.evidence)
    elif args.command == "status":
        print(json.dumps(status(args.db), indent=2))
    elif args.command == "backup":
        backup(args.db, args.destination)
    elif args.command == "settle":
        settle(args.db, args.run, args.billed_microusd, args.evidence, args.billed_microeur)
    else:
        tokens = {name: os.environ.get("AZURE_LEDGER_" + name.upper().replace("-", "_")) for name in LIMITS}
        configured = {name: token for name, token in tokens.items() if token}
        if not configured or len(set(configured.values())) != len(configured):
            parser.error("Configure a distinct secret for each authorized workstream")
        with transaction(args.db) as db:
            if not db.execute("SELECT 1 FROM budget WHERE id=1").fetchone():
                parser.error("Initialize and verify the budget first")
        serve(args.db, args.port, configured)


if __name__ == "__main__":
    main()

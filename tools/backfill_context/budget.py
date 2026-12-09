"""Spending guards. Two layers, both must agree before a paid request is sent:

1. Budget (local, per process): reserves the worst-case cost of each request before sending it (estimated input
   tokens + the full max_tokens output), settles to the provider's reported usage afterwards, and refuses anything that
   would cross the cap. A reply without usage keeps its full reservation and halts new spending (backend #148 rule).
2. Shared Azure ledger (Codex's Worker, the single source of truth for Azure spend): the runner reserves a ceiling for
   each batch (<= LEDGER_MAX_CALLS calls, one model), runs it, then completes it with exact token totals. A refused
   reservation stops the run cleanly; an unconfirmed batch is left open for the ledger operator to reconcile.
"""
import json
import re
import urllib.error
import urllib.request

from .model import LEDGER_MODEL, PRICES

LEDGER_HOST = "https://investedia-azure-budget-ledger.adonaykabeya10.workers.dev"
LEDGER_MAX_CALLS = 100
ALLOCATION = re.compile(r"historical-context-[a-z0-9-]{1,22}")


class BudgetExceeded(Exception):
    pass


class Halt(Exception):
    """Stop issuing paid requests (unconfirmed usage, ledger refusal)."""


class Budget:
    def __init__(self, max_usd):
        self.cap = float(max_usd)
        self.spent = 0.0       # settled from provider usage
        self.held = 0.0        # reservations without confirmed usage (never released)
        self.reserved = 0.0    # in-flight reservations
        self.halted = None

    def worst_case(self, model, est_in, max_out):
        i, _, o = PRICES[model]
        return (est_in * 1.25 * i + max_out * o) / 1e6

    def reserve(self, amount):
        if self.halted:
            raise Halt(self.halted)
        if self.spent + self.held + self.reserved + amount > self.cap + 1e-12:
            raise BudgetExceeded(f"cap ${self.cap:.4f} reached (spent {self.spent:.4f}, held {self.held:.4f})")
        self.reserved += amount
        return amount

    def settle(self, amount_reserved, actual, confirmed=True):
        self.reserved -= amount_reserved
        if confirmed:
            self.spent += actual
        else:
            self.held += amount_reserved
            self.halted = "usage_unconfirmed"

    def release(self, amount_reserved):
        """Request was never sent (local error before the HTTP call)."""
        self.reserved -= amount_reserved

    def report(self):
        return {"cap_usd": self.cap, "spent_usd": round(self.spent, 6), "held_usd": round(self.held, 6),
                "halted": self.halted}


class NullLedger:
    """Dry runs: records what would be reserved, calls nothing."""
    paid = False

    def __init__(self):
        self.batches = []

    def reserve(self, run, microusd):
        self.batches.append({"run": run, "microusd": microusd})

    def complete(self, run, model, known_calls, tin, tout):
        self.batches[-1].update(model=model, known_calls=known_calls, input_tokens=tin, output_tokens=tout)


class SharedLedger:
    paid = True

    def __init__(self, url, token, allocation, timeout=30):
        if url.rstrip("/") != LEDGER_HOST or not token or len(token) < 32:
            raise ValueError("shared ledger settings invalid")
        if not ALLOCATION.fullmatch(allocation or ""):
            raise ValueError("allocation must be an owner-authorized historical-context-* allocation")
        self.url, self.token, self.allocation, self.timeout = url.rstrip("/"), token, allocation, timeout

    def _post(self, route, payload):
        req = urllib.request.Request(self.url + route, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                                              "User-Agent": "Investedia-Backfill-Context/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read(2048))
            except ValueError:
                body = {}
            return e.code, body

    def reserve(self, run, microusd):
        status, body = self._post("/reserve", {"run": run, "microusd": int(microusd), "allocation": self.allocation})
        if status != 201:
            raise Halt(f"ledger_refused_{status}:{body.get('error')}")

    def complete(self, run, model, known_calls, tin, tout):
        status, body = self._post("/complete", {"run": run, "model": LEDGER_MODEL[model], "known_calls": known_calls,
                                                "input_tokens": tin, "output_tokens": tout})
        if status not in (200, 201):
            raise Halt(f"ledger_complete_failed_{status}:{body.get('error')}")

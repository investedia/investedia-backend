"""Async, concurrent enrichment runner with checkpoints, budget guards and a review queue.

Flow per article: writer call -> parse -> deterministic check (free) -> one rewrite with the rule hits if it failed ->
optional verifier call (paid, only for tiers that need it) -> commit. Failures go to status 'review' and never stop the
batch. Paid work is grouped into shared-ledger batches of at most LEDGER_MAX_CALLS calls; each batch is reserved
before its first request and completed with exact usage after its last.
"""
import asyncio
import collections
import json
import time

from .budget import LEDGER_MAX_CALLS, BudgetExceeded, Halt
from .check import blocking, check
from .common import PROMPT_VERSION, RULES_VERSION
from .model import MAX_OUT, VERIFY_MAX_OUT, RateLimited, cost, est_tokens, parse_writer, verify_messages, writer_messages


class Limiter:
    """Requests-per-minute and tokens-per-minute token buckets (Azure deployment quotas)."""

    def __init__(self, rpm, tpm):
        self.rpm, self.tpm = rpm, tpm
        self.r, self.t, self.ts = float(rpm), float(tpm), time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self, tokens):
        tokens = min(tokens, self.tpm)
        while True:
            async with self.lock:
                now = time.monotonic()
                el = now - self.ts
                self.ts = now
                self.r = min(self.rpm, self.r + el * self.rpm / 60)
                self.t = min(self.tpm, self.t + el * self.tpm / 60)
                if self.r >= 1 and self.t >= tokens:
                    self.r -= 1
                    self.t -= tokens
                    return
                wait = max((1 - self.r) * 60 / self.rpm, (tokens - self.t) * 60 / self.tpm, 0.05)
            await asyncio.sleep(wait)


def result_key(transport, model):
    """Model name results are stored under: free dry drafts get their own key."""
    label = getattr(transport, "label", None)
    return f"{label}:{model}" if label else model


class Runner:
    def __init__(self, state, transport, budget, ledger, *, model, run_id, concurrency=16, rpm=600, tpm=400_000,
                 retries=1, verify_tiers=("T3-full",), verify=True, log=print):
        self.st, self.tr, self.budget, self.ledger = state, transport, budget, ledger
        self.model, self.run_id, self.conc, self.retries = model, run_id, concurrency, retries
        self.verify = verify and bool(verify_tiers)
        self.verify_tiers = set(verify_tiers or ())
        self.limiter = Limiter(rpm, tpm)
        self.log = log
        self.stats = collections.Counter()
        self.usage = collections.Counter()
        self.prompt = f"{PROMPT_VERSION}+{RULES_VERSION}"
        self.key = result_key(transport, model)

    # ---- one model call with reservation, rate limiting and 429 back-off ----
    async def call(self, messages, max_out, pack, kind, batch):
        est = est_tokens(messages)
        res = self.budget.reserve(self.budget.worst_case(self.model, est, max_out)) if self.tr.paid else 0.0
        try:
            for attempt in range(6):
                await self.limiter.acquire(est + max_out)
                try:
                    reply = await self.tr.chat(self.model, messages, max_out, pack=pack, kind=kind)
                    break
                except RateLimited as e:
                    self.stats["rate_limited"] += 1
                    await asyncio.sleep(min(60, e.wait * (1 + attempt)))
            else:
                raise RuntimeError("rate_limited_repeatedly")
        except BaseException as e:
            if self.tr.paid:
                if str(e).startswith("http_4") or isinstance(e, ValueError):
                    self.budget.release(res)  # rejected before generation (4xx) or never sent: nothing billed
                else:
                    # timeout / 5xx / connection loss: the request may have been billed. Keep the full reservation
                    # as held and stop new spending until the ledger operator reconciles it.
                    self.budget.settle(res, 0, confirmed=False)
                    batch["unconfirmed"] = True
            raise
        c = cost(self.model, reply.tin, reply.tout, reply.cached)
        if self.tr.paid:
            self.budget.settle(res, c, reply.usage_confirmed)
            if not reply.usage_confirmed:
                batch["unconfirmed"] = True
        batch["calls"] += 1
        batch["tin"] += reply.tin
        batch["tout"] += reply.tout
        self.usage["tin"] += reply.tin; self.usage["tout"] += reply.tout; self.usage["cached"] += reply.cached
        return reply, c

    async def one(self, aid, digest, batch):
        _, pack = self.st.pack(aid)
        t0 = time.time()
        issues, art, spent, tin, tout, cached, attempts = [], None, 0.0, 0, 0, 0, 0
        status = "review"
        try:
            for attempt in range(1 + self.retries):
                attempts += 1
                msgs = writer_messages(pack, issues=blocking(issues) if attempt else None)
                reply, c = await self.call(msgs, MAX_OUT[pack["tier"]], pack, "write", batch)
                spent += c; tin += reply.tin; tout += reply.tout; cached += reply.cached
                try:
                    art = parse_writer(pack, reply.text)
                    art["links"] = [f"{l['kind']}:{l['id']}" for l in pack["links"] if l["kind"] in ("country", "company", "indicator")]
                    words, issues = check(pack, art)
                except (ValueError, KeyError, TypeError) as e:
                    words, issues = 0, [("X0", -1, f"unparseable model output: {e}")]
                if not blocking(issues):
                    break
            if art and not blocking(issues):
                status = "pass"
                if self.verify and pack["tier"] in self.verify_tiers:
                    reply, c = await self.call(verify_messages(pack, art), VERIFY_MAX_OUT, pack, "verify", batch)
                    spent += c; tin += reply.tin; tout += reply.tout
                    try:
                        bad = json.loads(reply.text).get("unsupported") or []
                    except ValueError:
                        bad = ["unparseable"]
                    if bad:
                        status = "review"
                        issues.append(("V1", -1, f"verifier flagged sentences {bad[:8]}"))
        except (Halt, BudgetExceeded):
            raise
        except Exception as e:  # transport or unexpected error: route to the queue, keep the batch going
            status = "error"
            issues = issues + [("E1", -1, f"{type(e).__name__}: {str(e)[:120]}")]
            if batch.get("unconfirmed"):
                status = "held"
        words = sum(len(p["t"].split()) for p in (art or {}).get("paragraphs", []))
        self.st.put_result({"id": aid, "digest": digest, "prompt": self.prompt, "model": self.key, "status": status,
                            "attempts": attempts, "words": words, "issues": issues, "article": art, "tin": tin,
                            "tout": tout, "cached": cached, "cost": spent, "latency": time.time() - t0, "run": self.run_id})
        self.stats[status] += 1

    async def run_batch(self, items, n):
        run = f"{self.run_id}/{n}"
        calls_per_item = 1 + self.retries + (1 if self.verify else 0)
        ceiling = 0
        for aid, _, tier in items:
            ceiling += calls_per_item * self.budget.worst_case(self.model, 3000, MAX_OUT[tier])
        micro = int(ceiling * 1e6) + 1
        self.ledger.reserve(run, micro)
        self.st.ledger_open(run, self.model, micro, paid=self.ledger.paid)
        batch = collections.Counter(calls=0, tin=0, tout=0)
        sem = asyncio.Semaphore(self.conc)
        last_commit = [time.time()]

        async def guarded(aid, dg):
            async with sem:
                await self.one(aid, dg, batch)
                if time.time() - last_commit[0] > 2:
                    self.st.commit(); last_commit[0] = time.time()

        errs = await asyncio.gather(*(guarded(a, d) for a, d, _ in items), return_exceptions=True)
        self.st.commit()
        stop = next((e for e in errs if isinstance(e, (Halt, BudgetExceeded))), None)
        other = [e for e in errs if isinstance(e, BaseException) and not isinstance(e, (Halt, BudgetExceeded))]
        if other:
            self.log(f"batch {n}: {len(other)} unexpected errors, first: {other[0]!r}")
        if batch.get("unconfirmed"):
            self.st.ledger_close(run, batch["calls"], batch["tin"], batch["tout"], "unconfirmed")
            raise Halt("usage_unconfirmed: batch left open for ledger reconciliation")
        self.ledger.complete(run, self.model, batch["calls"], batch["tin"], batch["tout"])
        self.st.ledger_close(run, batch["calls"], batch["tin"], batch["tout"], "completed" if self.ledger.paid else "dry")
        if stop:
            raise stop

    async def run(self, work, batch_articles=None):
        calls_per_item = 1 + self.retries + (1 if self.verify else 0)
        size = batch_articles or (max(1, LEDGER_MAX_CALLS // calls_per_item) if self.ledger.paid else 500)
        t0 = time.time()
        done = 0
        try:
            for n in range(0, len(work), size):
                chunk = work[n:n + size]
                await self.run_batch(chunk, n // size + 1)
                done += len(chunk)
                el = time.time() - t0
                self.log(f"{done}/{len(work)} · {done / el:.1f}/s · pass {self.stats['pass']} review {self.stats['review']} "
                         f"error {self.stats['error']} · ${self.budget.spent + self.budget.held:.4f}" if self.tr.paid else
                         f"{done}/{len(work)} · {done / el:.1f}/s · pass {self.stats['pass']} review {self.stats['review']} error {self.stats['error']}")
        except BudgetExceeded as e:
            self.log(f"stopped: {e}")
            self.stats["stopped_budget"] = 1
        except Halt as e:
            self.log(f"halted: {e}")
            self.stats["halted"] = 1
        return {"processed": done, "seconds": round(time.time() - t0, 1), **dict(self.stats), "usage": dict(self.usage),
                "budget": self.budget.report()}

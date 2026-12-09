"""Command line for backfill context enrichment.

  prepare  --frontend FE --state S [--cache DIR] [--workers N]          index + packs (free, cached, parallel)
  run      --state S --mode dry|azure --model M [--max-usd X] [...]      writer + checks (+ verifier) with checkpoints
  bench    --state S --mode dry|azure --models gpt-4.1-nano,gpt-4.1-mini --sample N --max-usd X
  export   --state S --out DIR [--models m1,m2] [--gzip]                 sharded sidecars + review queue
  status   --state S

Paid mode (--mode azure) needs AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY and the shared ledger
(LEDGER_URL, LEDGER_TOKEN, --allocation historical-context-…). There is no paid path without the ledger.
"""
import argparse
import json
import os
import sys
import time

from .budget import NullLedger, SharedLedger
from .model import PRICES, DryTransport, ReplayTransport, azure_from_env
from .common import PROMPT_VERSION, RULES_VERSION
from .pipeline import export, prepare, run, stratified, summarize, work_list
from .runner import result_key
from .state import State


def transport_and_ledger(a):
    if a.mode == "dry":
        return DryTransport(latency=a.dry_latency), NullLedger()
    if a.mode == "replay":
        return ReplayTransport(a.replay), NullLedger()
    tr = azure_from_env()
    led = SharedLedger(os.environ.get("LEDGER_URL", ""), os.environ.get("LEDGER_TOKEN", ""), a.allocation)
    return tr, led


def main(argv=None):
    p = argparse.ArgumentParser(prog="backfill-context")
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--frontend", required=True)
    pp.add_argument("--state", required=True)
    pp.add_argument("--cache", default=None)
    pp.add_argument("--workers", type=int, default=None)
    for name in ("run", "bench"):
        r = sub.add_parser(name)
        r.add_argument("--state", required=True)
        r.add_argument("--mode", choices=["dry", "replay", "azure"], default="dry")
        r.add_argument("--replay")
        r.add_argument("--max-usd", type=float, default=0.0)
        r.add_argument("--allocation", default="")
        r.add_argument("--concurrency", type=int, default=16)
        r.add_argument("--rpm", type=int, default=600)
        r.add_argument("--tpm", type=int, default=400_000)
        r.add_argument("--retries", type=int, default=1)
        r.add_argument("--no-verify", action="store_true")
        r.add_argument("--dry-latency", type=float, default=0.0)
        r.add_argument("--run-id", default=None)
        if name == "run":
            r.add_argument("--model", choices=sorted(PRICES), default="gpt-4.1-mini")
            r.add_argument("--tiers", default="")
            r.add_argument("--years", default="")
            r.add_argument("--ids", default="")
            r.add_argument("--limit", type=int, default=None)
        else:
            r.add_argument("--models", default="gpt-4.1-nano,gpt-4.1-mini")
            r.add_argument("--sample", type=int, default=30)
            r.add_argument("--seed", type=int, default=7)
    e = sub.add_parser("export")
    e.add_argument("--state", required=True)
    e.add_argument("--out", required=True)
    e.add_argument("--models", default="gpt-4.1-mini,gpt-4.1-nano")
    e.add_argument("--gzip", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--state", required=True)
    pr = sub.add_parser("prune", help="drop superseded results from free (dry/replay) runs; paid results are always kept")
    pr.add_argument("--state", required=True)
    a = p.parse_args(argv)

    if a.cmd == "prepare":
        prepare(a.frontend, a.state, a.cache or os.path.join(os.path.dirname(os.path.abspath(a.state)), "cache"), a.workers)
        return 0
    st = State(a.state)
    if a.cmd == "status":
        prompt = f"{PROMPT_VERSION}+{RULES_VERSION}"
        rows = st.db.execute("SELECT model, status, COUNT(*), ROUND(SUM(cost),4) FROM results WHERE prompt=? GROUP BY 1,2",
                             (prompt,)).fetchall()
        print(json.dumps({"prompt": prompt, "packs": st.db.execute("SELECT tier, COUNT(*) FROM packs GROUP BY 1").fetchall(),
                          "results": rows, "open_ledger_batches": st.open_ledger_runs()}, indent=1))
        return 0
    if a.cmd == "prune":
        print(json.dumps({"pruned": st.prune(f"{PROMPT_VERSION}+{RULES_VERSION}")}))
        return 0
    if a.cmd == "export":
        export(st, a.out, a.models.split(","), gz=a.gzip)
        return 0
    if a.mode == "azure" and a.max_usd <= 0:
        p.error("--max-usd is required for paid runs")
    if st.open_ledger_runs() and a.mode == "azure":
        p.error(f"unreconciled ledger batches in state: {st.open_ledger_runs()[:3]}")
    tr, led = transport_and_ledger(a)
    if not tr.paid and not a.dry_latency:
        a.rpm, a.tpm = 10 ** 9, 10 ** 12  # free modes: no quota to respect
    run_id = a.run_id or f"backfill-context/{a.cmd}/{time.strftime('%Y%m%dT%H%M%S')}"
    if a.cmd == "run":
        work = work_list(st, result_key(tr, a.model), [t for t in a.tiers.split(",") if t] or None, [y for y in a.years.split(",") if y] or None,
                         [i for i in a.ids.split(",") if i] or None, a.limit)
        print(f"run {run_id}: {len(work)} articles to process with {a.model} ({a.mode})")
        rep = run(st, tr, led, model=a.model, max_usd=a.max_usd, run_id=run_id, work=work, concurrency=a.concurrency,
                  rpm=a.rpm, tpm=a.tpm, retries=a.retries, verify=not a.no_verify)
        print(json.dumps(rep, indent=1))
        return 0 if not rep.get("halted") else 2
    # bench: same stratified sample through each model, budget split evenly
    sample = stratified(st, a.sample, a.seed)
    models = a.models.split(",")
    for m in models:
        rid = f"{run_id}/{m}"
        rep = run(st, tr, led, model=m, max_usd=a.max_usd / len(models), run_id=rid, work=sample,
                  concurrency=a.concurrency, rpm=a.rpm, tpm=a.tpm, retries=a.retries, verify=not a.no_verify)
        print(m, json.dumps(rep))
    print(json.dumps(summarize(st, run_id), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

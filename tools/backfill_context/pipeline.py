"""Batch stages: prepare (index + packs, parallel, cached), run (async writer), bench (nano vs mini), export (sharded)."""
import asyncio
import collections
import gzip
import json
import multiprocessing as mp
import os
import random
import time

from .budget import Budget, NullLedger
from .check import blocking
from .common import PACK_VERSION, PROMPT_VERSION, RULES_VERSION, SCHEMA, sha, shard_of
from .index import load_or_build
from .packs import Pack
from .runner import Runner
from .state import State, unz, z

_IX = None


def _init(ix):
    global _IX
    _IX = ix


def _build(ids_dg):
    ids, dg = ids_dg
    out = []
    for aid in ids:
        p = Pack(_IX, aid).build().json()
        out.append((aid, sha(p), dg, p["tier"], p["date"][:4], p["cc"], len(p["evidence"]), z(p)))
    return out


def prepare(fe, state_path, cache_dir, workers=None, ids=None, log=print):
    """Build/reuse the index, then (re)build packs only for articles whose index snapshot changed."""
    t0 = time.time()
    ix, dg = load_or_build(fe, cache_dir, log)
    dg = f"{dg}+{PACK_VERSION}"  # pack code changes rebuild packs; unchanged packs keep their results
    st = State(state_path)
    have = st.pack_digests()
    pool_ids = ids or sorted(a for a, v in ix["news"].items() if v["backfilled"])
    todo = [a for a in pool_ids if have.get(a) != dg]
    log(f"packs: {len(pool_ids) - len(todo)} reused, {len(todo)} to build")
    if todo:
        workers = workers or max(1, (os.cpu_count() or 2))
        chunks = [(todo[i:i + 500], dg) for i in range(0, len(todo), 500)]
        done = 0
        if workers > 1 and "fork" in mp.get_all_start_methods():
            ctx = mp.get_context("fork")
            _init(ix)  # inherited by forked workers (copy-on-write)
            with ctx.Pool(workers) as pool:
                for rows in pool.imap_unordered(_build, chunks):
                    st.put_packs(rows); done += len(rows)
                    if done % 10000 < 500:
                        log(f"packs: {done}/{len(todo)} · {done / (time.time() - t0):.0f}/s")
        else:
            _init(ix)
            for c in chunks:
                rows = _build(c); st.put_packs(rows); done += len(rows)
    st.set_meta("index_digest", dg)
    tiers = collections.Counter(t for t, in st.db.execute("SELECT tier FROM packs"))
    log(f"prepare: {sum(tiers.values())} packs {dict(tiers)} in {time.time() - t0:.0f}s")
    return dict(tiers)


def work_list(st, model, tiers=None, years=None, ids=None, limit=None, prompt=None):
    prompt = prompt or f"{PROMPT_VERSION}+{RULES_VERSION}"
    done = st.done_keys(prompt, model)
    rows = [r for r in st.select(tiers, years, ids) if (r[0], r[1]) not in done and r[2] != "T0-keep"]
    return rows[:limit] if limit else rows


def stratified(st, n, seed=7, tiers=("T3-full", "T2-context", "T1-brief+")):
    rows = st.db.execute("SELECT id, digest, tier, year, cc FROM packs WHERE tier IN (%s)" % ",".join("?" * len(tiers)), tiers).fetchall()
    rnd = random.Random(seed)
    rnd.shuffle(rows)
    per = collections.Counter()
    out, cap = [], max(1, n // max(1, len(tiers)))
    seen_cc = collections.Counter()
    for r in rows:
        if per[r[2]] >= cap or seen_cc[r[4]] >= 2:
            continue
        per[r[2]] += 1; seen_cc[r[4]] += 1
        out.append((r[0], r[1], r[2]))
        if len(out) >= n:
            break
    return out


def run(st, transport, ledger, *, model, max_usd, run_id, work, concurrency, rpm, tpm, retries=1, verify=True,
        verify_tiers=("T3-full",), log=print):
    budget = Budget(max_usd)
    r = Runner(st, transport, budget, ledger, model=model, run_id=run_id, concurrency=concurrency, rpm=rpm, tpm=tpm,
               retries=retries, verify=verify, verify_tiers=verify_tiers, log=log)
    return asyncio.run(r.run(work))


def summarize(st, run_prefix):
    rows = st.db.execute("SELECT model, status, attempts, words, tin, tout, cost, latency FROM results WHERE run LIKE ?",
                         (run_prefix + "%",)).fetchall()
    out = {}
    for m in sorted({r[0] for r in rows}):
        rs = [r for r in rows if r[0] == m]
        n = len(rs)
        c = collections.Counter(r[1] for r in rs)
        out[m] = {"articles": n, "pass_rate": round(c["pass"] / n, 3), "review": c["review"], "error": c["error"],
                  "held": c["held"], "mean_attempts": round(sum(r[2] or 0 for r in rs) / n, 2),
                  "mean_words": round(sum(r[3] or 0 for r in rs) / n), "tokens_in": round(sum(r[4] for r in rs) / n),
                  "tokens_out": round(sum(r[5] for r in rs) / n), "usd_per_article": round(sum(r[6] for r in rs) / n, 6),
                  "usd_per_pass": round(sum(r[6] for r in rs) / max(1, c["pass"]), 6),
                  "mean_latency_s": round(sum(r[7] for r in rs) / n, 2)}
    return out


def export(st, out_dir, models, prompt=None, gz=False, log=print):
    """Deploy-ready sidecars in 256 shard files (well under Cloudflare's 20k-file limit), plus a review queue."""
    prompt = prompt or f"{PROMPT_VERSION}+{RULES_VERSION}"
    cur = {i: d for i, d in st.db.execute("SELECT id, digest FROM packs")}
    best, queue = {}, collections.defaultdict(list)
    rank = {m: k for k, m in enumerate(models)}
    for aid, dg, model, status, issues, art, words, run in st.db.execute(
            "SELECT id, digest, model, status, issues, article, words, run FROM results WHERE prompt=?", (prompt,)):
        if cur.get(aid) != dg or model not in rank:
            continue  # stale (pack changed since) or not an exported model
        if status == "pass":
            if aid not in best or rank[model] < rank[best[aid][0]]:
                best[aid] = (model, dg, unz(art), words)
        else:
            queue[shard_of(aid)].append({"id": aid, "model": model, "status": status, "issues": json.loads(issues),
                                         "run": run})
    shards = collections.defaultdict(dict)
    for aid, (model, dg, art, words) in best.items():
        _, pack = st.pack(aid)
        shards[shard_of(aid)][aid] = sidecar(pack, art, model, dg)
    os.makedirs(os.path.join(out_dir, "context"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "review"), exist_ok=True)
    manifest = {"schema": SCHEMA, "prompt": prompt, "articles": len(best), "shards": {}}
    for k, d in sorted(shards.items()):
        data = json.dumps(d, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
        path = os.path.join(out_dir, "context", f"{k}.json" + (".gz" if gz else ""))
        with (gzip.open(path, "wb", 9) if gz else open(path, "wb")) as f:
            f.write(data)
        manifest["shards"][k] = {"articles": len(d), "sha256": sha(data)}
    for k, items in sorted(queue.items()):
        with gzip.open(os.path.join(out_dir, "review", f"{k}.jsonl.gz"), "wt") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
    manifest["review_queue"] = sum(len(v) for v in queue.values())
    with open(os.path.join(out_dir, "context", "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    log(f"export: {len(best)} sidecars in {len(shards)} shards, review queue {manifest['review_queue']}")
    return manifest


def sidecar(pack, art, model, digest):
    by = {}
    for r in pack["evidence"]:
        by.setdefault(r["record"], r)
    src = []
    for rec in dict.fromkeys(c for p in art["paragraphs"] for c in p["c"]):
        r = by.get(rec)
        if r:
            s = r.get("source") or {}
            src.append({"record": rec, "name": s.get("name"), "url": s.get("url")})
    summ = next((r["text"] for r in pack["evidence"] if r["record"] == pack["id"] and r.get("field") == "summary"), "")
    why = next((r["text"] for r in pack["evidence"] if r["record"] == pack["id"] and r.get("field") == "why_moved"), "")
    return {"id": pack["id"], "published_at": pack["date"], "source": pack.get("source") or {},
            "event_id": f"bf-{pack['id']}", "paragraphs": [p["t"] for p in art["paragraphs"]],
            "original": {"summary": summ, "context": why},
            "enrichment": {"schema": SCHEMA, "tier": pack["tier"], "pack_digest": digest, "writer": model,
                           "layers": [p["l"] for p in art["paragraphs"]], "citations": [p["c"] for p in art["paragraphs"]],
                           "computed": art.get("computed") or [], "links": art.get("links") or [], "sources": src,
                           "checked": "pass", "reviewed": None}}


def dry_ledger():
    return NullLedger()


__all__ = ["prepare", "work_list", "stratified", "run", "summarize", "export", "sidecar", "dry_ledger", "blocking"]

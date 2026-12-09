# Backfill context enrichment

Adds historical context to the ~90,000 backfilled ("n") articles: what happened, what led to it, the economic
background at the time, and what happened afterwards. Every sentence is tied to a record in Investedia's own archive
(the article, BIS policy rates, World Bank indicators, commodity and currency series, related articles). Nothing is
published by this tool: it produces files for review.

Code: `tools/backfill_context/` (run it with `python3 tools/backfill-context.py ...`). Tests:
`tests/test_backfill_context.py`. Workflow: `.github/workflows/backfill-context.yml` (manual dispatch only).

Scope split with the history archive work: `tools/historical_context*.py` (backend PR #169) handles the "h" archive
articles and owns Azure dispatch and the shared budget ledger. This tool handles the "n" backfilled articles and uses
the same shared ledger instead of its own.

## How it runs

1. **prepare**: builds one evidence index from the frontend data (cached by a hash of the input files, so it is built
   once and reused) and one evidence pack per article. Packs are stored compressed in a SQLite checkpoint file. Only
   packs whose inputs or pack code changed are rebuilt.
2. **run**: sends articles through the writer in parallel (async, rate limited, budget checked). For each article:
   free deterministic draft -> model rewrite -> deterministic checks -> one retry with the problems listed ->
   a verifier pass for the longest tier. Articles that still fail go to the review queue; the batch keeps going.
   Results are committed every 2 seconds, so an interrupted run resumes where it stopped. Articles whose pack and
   prompt are unchanged are skipped.
3. **export**: writes the passing articles as 256 compressed shard files (`context/<xx>.json.gz`, keyed by the first two
   hex characters of `sha1(id)`) plus a manifest with checksums, and the review queue as `review/<xx>.jsonl.gz`.
   The sidecar keeps `paragraphs` as plain strings so the existing article renderer works unchanged.
4. **bench**: runs the same stratified sample through gpt-4.1-nano and gpt-4.1-mini and reports pass rate, retries,
   words, tokens, cost per passing article and latency.
5. **status** and **prune**: progress by model and status; prune removes superseded free-run results (paid results
   are always kept as the audit trail).

Modes: `dry` (free: the deterministic draft stands in for the model, token counts are estimated from the real
request), `replay` (recorded answers, for tests), `azure` (paid).

## Checks (cheap, before any paid verification)

| Rule | Blocks? | What it catches |
|---|---|---|
| N1 | yes | a number that is not in the cited records (or the computed list) |
| T1 | yes | later facts in a "before"/"at the time" paragraph, or order of layers wrong |
| C1 | yes | causal claims ("because", "led to", "drove") not stated by a cited source |
| S1 | yes | stock AI phrasing ("pivotal", "paves the way", "plays a key role", ...) |
| R1 | yes | a paragraph with no citation, or citing a record that is not in the pack |
| X0/X1 | yes | empty paragraph, unknown layer, unparseable output |
| W1 | no | outside the word target for the tier (T3 250-500, T2 180-320, T1 90-200) |
| V1 | review | the verifier flagged a sentence as unsupported |

## Spending safeguards

- `--max-usd` is required for paid runs; each request reserves its worst case (input estimate x 1.25 plus the full
  output limit) before it is sent, and settles to the usage Azure reports.
- A reply without usage, a timeout or a 5xx keeps the full reservation as "held", stops new paid requests and leaves
  the ledger batch open for reconciliation. A paid run refuses to start while any batch is unreconciled.
- Every batch (at most 100 calls, one model) is reserved in the shared Azure ledger first; a refusal stops the run
  cleanly before any request is sent.
- The workflow refuses `max_usd` above 2.00, an unexpected ledger URL or an unexpected Azure endpoint.

## Free dry run, 9 December 2026 (local, 4 CPUs)

| Step | Result |
|---|---|
| Index build / reuse | 17 s / 2 s |
| Packs (90,366 articles, 4 processes) | 62-75 s; T3 44,898 · T2 19,998 · T1 25,007 · T0 (kept as is) 463 |
| Dry run (89,903 articles) | 171 s, about 520 articles/s; 89,885 pass, 18 review |
| Export | 256 shards, 68 MB compressed, largest shard 320 KB |
| Estimated tokens | 325M in / 33M out (with retries and T3 verification) |
| List-price projection | gpt-4.1-mini about $183, gpt-4.1-nano about $46 (before any batch discount) |

Problems the dry run found and fixed: values like "1,948.00" read as years; stock phrasing copied from source
summaries; euro-area articles filed under one member state picking up that country's national figures (now left out
unless the article names the country; indicator sentences always name the country); an archive sentence "for the
remaining 0 months shown" (filtered here, reported to the archive owner); free drafts stored under the model's name
(now `dry:<model>`, so a paid run never skips an article because a free draft exists).

## Commands

```bash
python3 tools/backfill-context.py prepare --frontend ../investedia-frontend --state .bc/state.sqlite
python3 tools/backfill-context.py run --state .bc/state.sqlite --mode dry --model gpt-4.1-mini --concurrency 64
python3 tools/backfill-context.py bench --state .bc/state.sqlite --mode dry --sample 60
python3 tools/backfill-context.py export --state .bc/state.sqlite --out out --models gpt-4.1-mini --gzip
python3 tools/backfill-context.py status --state .bc/state.sqlite
```

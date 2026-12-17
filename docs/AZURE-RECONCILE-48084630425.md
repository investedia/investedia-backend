# Reconciling Azure run 48084630425, attempt 1 (8 Dec 2026)

Prepared 17 Dec 2026 from free, read-only GitHub data. No Azure call, no ledger call and no spend was made.

## What the run was

| | |
|---|---|
| Workflow | `.github/workflows/gdelt-backfill.yml`, job `historical-v3`, mode `V3_AUTO` (automatic ledger route) |
| Branch / commit | `claude/intelligent-maxwell-olydby` @ `c1fd2af5381a8744439cd51a8942269d0485682e` |
| Time (UTC) | 8 Dec 2026, run 14:42:35–14:43:01; generation step 14:42:43–14:42:57 |
| Model / deployment | `gpt-4.1-nano` (ledger model `gpt-4.1-nano-2025-04-14`), `max_tokens` 900 per call |
| Packet | `v3-batch-0726` (70 records), ledger reservation = packet ceiling **48,430 micro-USD** |
| Result | 10 calls answered with usage, call 11 (`wdi-investment-share-GM-2001`) got **HTTP 500**; run stopped with `azure_usage_unconfirmed`, so no `/automatic/complete` was posted |

## Evidence (all reproducible from public GitHub data)

1. **Job log** (`gh api repos/investedia/investedia-backend/actions/jobs/147541687383/logs`): the traceback shows `HTTP Error 500` then `BudgetExceeded: azure_usage_unconfirmed`, and the summary line `{"model":"gpt-4.1-nano","records":10,"accepted_by_checks":10,"cost_usd_upper":0.0012403,...}`.
2. **report.json** from the job's own annotations (`gh api repos/investedia/investedia-backend/check-runs/147541687383/annotations`, title `v3:report.json:1/1`), SHA-256 `7e2aa75ef76637175bf70914d559b94beff472d669400b9a14da64b61d2f3ae6`, which matches the digest printed in the log line `V3LOG report.json 1/1`:
   `calls: 11`, `usage: {input_tokens: 7755, output_tokens: 1162}`, `usage_confirmed: false`, `records: 10`, `accepted_by_checks: 10`, `seconds: 12.8`.
3. **Artifact** `historical-v3-v3-batch-0726-gpt-4.1-nano` (id 16178631179, 4,474 bytes, zip digest `sha256:ea2d8652…9555a`, expires 7 Jan 2027). This session cannot reach the artifact store, so `.github/workflows/azure-reconcile-48084630425.yml` downloaded it with `GITHUB_TOKEN` (Actions run 50181449429) and printed aggregates only:

   | file | bytes | sha256 | rows |
   |---|---|---|---|
   | articles.jsonl.gz | 2,483 | d2c3ea1f…de01f3 | 10 |
   | report.json | 468 | 7e2aa75e…2f3ae6 | |
   | results.jsonl.gz | 1,321 | c2b352ab…23926a | 10 |

   The artifact's report.json is byte-identical to the annotation copy. results.jsonl.gz: 10 completed calls, 10 accepted by checks, 12.25 s of model time.
4. **Size of call 11.** Rebuilding the request for record 11 from the packet at the same commit (no network) gives 3,243 prompt+schema bytes, so the runner's own worst case for that call was (3,243 + 64) input tokens and 900 output tokens.

## Cost

Prices from the public Azure Retail Prices API for the resource's region (Germany West Central, from the probe in `.github/workflows/azure-capacity-probe.yml`, run 50181449325): `gpt-4.1-nano` **Global** $0.10 / $0.40 per 1M input/output tokens, **Data Zone** $0.11 / $0.44. The data-plane API reports the deployment only as `standard`, so which of the two applies is not verifiable here; the upper bound uses Data Zone.

| part | tokens | Global price | Data Zone price |
|---|---|---|---|
| 10 answered calls (API `usage`) | 7,755 in, 1,162 out | 1,240.3 micro-USD | 1,364.33 micro-USD |
| call 11, HTTP 500, worst case | ≤ 3,307 in, ≤ 900 out | ≤ 690.7 micro-USD | ≤ 759.77 micro-USD |
| **total upper bound** | | **1,931 micro-USD** | **2,125 micro-USD** (rounded up) |

## Proposed settlement

Settle at the upper bound unless the owner's portal export shows less:

```json
{"run": "investedia/investedia-backend/48084630425/1", "billed_microusd": 2125, "billed_microeur": 2125,
 "evidence": "Upper bound: 7755/1162 tokens + worst case of HTTP-500 call 11, Data Zone nano price, EUR at 1.0/USD (docs/AZURE-RECONCILE-48084630425.md)"}
```

`billed_microeur` uses the ledger's own conservative bound of €1.00 per $1 (the ECB rate was about €0.93). After the owner approves, Integration sends it with Actions → *Azure ledger admin*: `action=settle`, `target=48084630425/1`, `amount_usd=0.002125`, `amount_eur=0.002125`, `evidence=…`, `confirm=SETTLE`, first with `dry_run` ticked, then unticked (equivalent terminal command: `python3 tools/azure_ledger_seed.py settle … --confirm SETTLE`).
Settling releases this run's 48,430 micro-USD hold.

### What owner evidence would change it

- **Azure Cost Management, Cost analysis → Download → usage details CSV** for the Azure OpenAI resource, 8 Dec 2026 (UTC), meters `gpt 4.1 nano Inp …` and `gpt 4.1 nano Outp …`. On that day the same deployment also served **133 other historical-v3 runs** with confirmed usage (see below): **5,936,874 input and 1,030,262 output tokens** in total. Subtracting those from the day's meter quantities leaves this run's billed tokens. If the remainder is 7,755 / 1,162 (call 11 not billed), settle at **1,241 micro-USD** (Global) or **1,365 micro-USD** (Data Zone), with EUR from the CSV's billing-currency cost.
- **The deployment type** (portal → Azure AI Foundry → Deployments → `gpt-4.1-nano` → Deployment type): Global Standard means the Global column applies.
- **Diagnostic logs** for 8 Dec 14:42–14:43 UTC, only if a Log Analytics workspace already existed then, showing whether the HTTP 500 request recorded tokens.
- The euro amount actually debited from the credit, which replaces the €1/$1 bound.

## Wider finding: the whole 8 Dec batch needs billing reconciliation

The same workflow ran 140 historical-v3 jobs on 8 Dec (10:00–23:30 UTC). From their public report annotations:

| | runs | calls | input tokens | output tokens | Global cost | Data Zone cost |
|---|---|---|---|---|---|---|
| usage confirmed (posted to `/automatic/complete`) | 133 | 7,611 | 5,936,874 | 1,030,262 | $1.0058 | $1.1064 |
| this run (unconfirmed) | 1 | 11 | 7,755 + call 11 | 1,162 + call 11 | ≤ $0.0019 | ≤ $0.0021 |
| refused by the ledger before any Azure call | 6 | 0 | 0 | 0 | 0 | 0 |

The six refusals were `current_credit_required` (twice), `budget_exhausted` (once), `another_run_is_unreconciled` (16:09 and 16:40, after this run failed) and **`cumulative_budget_exhausted` at 23:30**. From 22:42 the ledger accepted 27 more runs, so this run had stopped being the ledger's "open run" by then (most likely put on hold through `/automatic/hold`; only `/admin/status` can confirm). Two consequences:

- Unless they have been reconciled since (only `/admin/status` → `pending_billing` shows this), each confirmed run still holds its full packet ceiling (about 48,000 micro-USD), so the **$5.50 cumulative cap is used up by holds**, although the measured cost of the day is only about $1.01–1.11. No new reservation, including the four-call pilot, can succeed until these runs are reconciled with `/admin/reconcile` (20 runs per request, 7 requests) and this run is settled.
- A ready proposal is in [`azure-reconcile-2026-12-08.json`](azure-reconcile-2026-12-08.json): 133 runs, 7,611 calls, per-run amount = measured tokens × Data Zone price, rounded up; **1,106,434 micro-USD in total**. Check the 8 Dec usage CSV first: the nano meters should show about **5,944,629 input and 1,031,424 output tokens** for all 134 runs together, plus at most 3,307 input and 900 output if call 11 was billed. If the CSV shows more, another job shared the deployment and the difference must be explained before sending. After the owner approves, Integration sends it with *Azure ledger admin*: `action=reconcile`, `target=docs/azure-reconcile-2026-12-08.json`, `evidence=<CSV name and row range>`, `confirm=RECONCILE`, dry run first.
- The ledger refuses a credit refresh while any reservation is unbilled, so reconciliation must come before seeding a new balance.

The per-run token figures in the proposal (its `audit` list) were rebuilt from each run's annotations with the same method as above.

# Deploy the dedicated Azure pilot ledger

This Worker has its own SQLite Durable Object and workers.dev address. It uses no existing Worker, KV namespace, container, cron or public application route. The runner contract is GET /health and authenticated POST /reserve. The admin token is separate and stays with the operator. A single reservation can ever be created by this pilot instance, even after settlement. Keep it as the sole ledger for this pilot.

## 1. Deploy from the draft

Use an operator terminal with Node.js 22 or later, GitHub CLI, OpenSSL and an authenticated Cloudflare account. Use the existing paid Cloudflare account. The commands below target only the dedicated Worker.

```bash
git fetch origin codex/historical-intelligence-pilot
git switch --detach FETCH_HEAD
cd workers/azure-budget-ledger
npx --yes wrangler@4.170.0 login
npx --yes wrangler@4.170.0 whoami
npx --yes wrangler@4.170.0 deploy
```

Check the account shown by `whoami` before deployment. If more than one account is listed, set `CLOUDFLARE_ACCOUNT_ID` to the intended account ID from the Cloudflare dashboard before deploying. Save the exact HTTPS URL printed by Wrangler. Until both secrets and a credit snapshot are configured, health fails closed. Keep the Worker on workers.dev. It needs no production route or domain change.

## 2. Install secrets and seed credit

Run these in the same terminal, with shell tracing off. Save the admin token in your existing approved secret store before closing the terminal. The pilot token is shared only with GitHub Actions.

```bash
set +x
pilot_token=$(openssl rand -hex 32)
admin_token=$(openssl rand -hex 32)
printf '%s' "$pilot_token" | npx --yes wrangler@4.170.0 secret put AZURE_LEDGER_PILOT
printf '%s' "$admin_token" | npx --yes wrangler@4.170.0 secret put AZURE_LEDGER_ADMIN
printf 'Paste the exact HTTPS Worker base URL (omit the trailing slash), then press Return: '
IFS= read -r ledger_url
```

Use €59.22 only while the 1 December balance evidence is current. The snapshot below expires on 2 December at 23:59 UTC (3 December at 00:59 Brussels time). If this date has passed, use a refreshed, reconciled balance and an expiry less than 48 hours after initialization. Values are in currency millionths. €1.00 per USD is a conservative bound on the verified €0.91153548 rate. The €5 reserve and $0.10 ceiling are enforced by the Worker.

```bash
curl --fail --silent --show-error --proto '=https' \
  -X POST "$ledger_url/admin/credit" \
  -H "Authorization: Bearer $admin_token" \
  -H 'Content-Type: application/json' \
  --data '{"balance_microeur":59220000,"max_eur_per_usd_micros":1000000,"expires_at":"2026-12-02T23:59:00Z","evidence":"owner-attestation-2026-12-01"}'
curl --fail --silent --show-error --proto '=https' -o /dev/null -w '%{http_code}\n' "$ledger_url/health"
curl --fail --silent --show-error --proto '=https' \
  -H "Authorization: Bearer $admin_token" "$ledger_url/admin/status"
```

Expected results are HTTP 204, `available_above_reserve_microeur: 54220000`, `open_run: null`, and `pilot_claimed: false`. Use the admin status for the readiness check. Posting a real reservation as a smoke test permanently consumes the only pilot claim.

## 3. Bind GitHub and run no-spend preflight

Use a repository admin session. The exact variable value is the Worker base URL printed by Wrangler, with no trailing `/health` or `/reserve`. Reuse the Azure bindings already checked by the runner.

```bash
gh variable set AZURE_BUDGET_LEDGER_URL -R investedia/investedia-backend --body "$ledger_url"
printf '%s' "$pilot_token" | gh secret set AZURE_LEDGER_PILOT -R investedia/investedia-backend
gh workflow run gdelt-backfill.yml -R investedia/investedia-backend \
  --ref codex/historical-intelligence-pilot -f confirm=PREFLIGHT -F dry_run=true
```

Wait for the preflight job to succeed. Its authenticated health check verifies the shared pilot token. Its generation and ingestion jobs must be skipped. If the CLI account cannot write repository settings, use [Actions variables](https://github.com/investedia/investedia-backend/settings/variables/actions) and [Actions secrets](https://github.com/investedia/investedia-backend/settings/secrets/actions) with the same names.

## 4. Run the authorized pilot once

```bash
gh workflow run gdelt-backfill.yml -R investedia/investedia-backend \
  --ref codex/historical-intelligence-pilot \
  -f confirm=BACKFILL -F dry_run=true -f writer=azure-openai \
  -f azure_model=gpt-4.1-nano -f azure_deployment=gpt-4.1-nano -f max_usd=0.10 \
  -f start_date=2018-08-01 -f end_date=2018-08-14 \
  -f regions=middle_east,oceania,caribbean -f gemini_calls=4 -f batch_size=10 \
  -f gdelt_files=48 -f country_cap=5 -f sources=english
```

Download the review artifact. Reconcile the actual billed USD and EUR debit before POSTing `run` (repository/run ID/attempt), `billed_microusd`, `billed_microeur`, and `evidence` as JSON to `$ledger_url/admin/settle` using the admin token. Convert actual charges to integer millionths, rounding upward if necessary. Keep an ambiguous charge open. Settlement records a debit in full and does not permit another pilot. Review accepted article depth, factual accuracy, source quality, duplicate rate and cost per accepted article before requesting any expanded budget.

## Local validation

Use `npx --yes wrangler@4.170.0 dev --local --persist-to <temporary-test-directory>` with distinct local-only tokens (for example via separate `--var AZURE_LEDGER_ADMIN:...` and `--var AZURE_LEDGER_PILOT:...` arguments). Use a synthetic snapshot valid for an hour. Run the same HTTP requests against the loopback address, including concurrent reservations and restart persistence. The local state and tokens must stay separate from the live Worker.

## Stage 1 upgrade for the settled pilot

This update adds the separately authorized `historical-evidence-v1` allocation with a one-time **$0.01** ceiling. It requires the original pilot to be settled. The original reservation remains in the same Durable Object and is migrated to the `pilot` allocation automatically. The cumulative check remains $5.50, and only the pilot and Stage 1 are configured here.

From the existing `azure-budget-ledger` directory in the same authenticated terminal:

```bash
git fetch origin codex/historical-intelligence-pilot
git switch --detach FETCH_HEAD
npx --yes wrangler@4.170.0 deploy
```

Deploy to the same named Worker and account. Use the existing secrets, Durable Object, GitHub URL and credit snapshot while it is current. Confirm authenticated admin status shows `pilot_claimed: true`, `evidence_test_claimed: false`, and `open_run: null`. A credit refresh uses the normal operator procedure if needed. Leave dispatch to the coordinating agent after deployment so the allocation is used once.

## Operational completion and periodic billing reconciliation

Deploy this revision to the same Worker and SQLite Durable Object. Existing `/health`, `/reserve`, and `/admin/settle` callers retain their contract. Unsettled reservations from the prior version initially count as unknown exposure.

- The authenticated runner posts confirmed usage to `POST /complete` using the run ID, pinned response model, known call count and input/output tokens. The Worker calculates an uncached upper estimate. It keeps both full reservation holds until final billing. Unknown usage, a conflicting completion, or an overrun still blocks progression until reconciled or investigated.
- For existing Stage 1 run 46729185573/1, the `RECORD_USAGE` dispatch on the pilot branch reads the original private artifact and records the confirmed usage. It has no generation, ingestion or reservation job. The expected provisional amount is **438 micro-USD** under the ceiling-rounding convention. It retains the full 10,000 micro-USD and 10,000 micro-EUR holds.
- `GET /admin/status` separates the active unknown run from `pending_billing`, shows remaining budget after holds, and flags an overrun. A current balance snapshot is still required for new spending. Refresh it after reconciling pending rows against the export to avoid double deductions.
- For each distinct follow-on job, `POST /admin/authorize` takes `allocation` (a unique `historical-…` name), exact pinned `model` (Nano or Mini version 2025-04-14), `microusd`, and the authorization `evidence`. The unique allocation can be reserved only once. Granting it does not reserve funds. The existing $5.50 aggregate cap and €5 reserve apply when the reservation is made.
- On the billing cycle, map each verified Azure billing debit to its run ID. Send a reviewed JSON file with `evidence` and `runs`, an array of up to 20 objects with `run`, `billed_microusd`, and `billed_microeur`. POST the file to `/admin/reconcile` using the admin token. It applies the whole batch atomically. Use only actual attributed debits, in integer millionths rounded up. Leave ambiguous entries pending. The endpoint does not read or infer allocations from arbitrary Azure CSV rows.

Example operator request after preparing the billing reconciliation file:

```bash
curl -fsS "$ledger_url/admin/reconcile" \
  -H "Authorization: Bearer $admin_token" \
  -H 'Content-Type: application/json' \
  --data-binary @reconciled-runs.json
```

## Scoped automatic allocations

Automatic allocations are disabled until an operator installs a policy after a successful, reconciled, blinded comparison. The first Kenya/Mexico comparison produced no eligible drafts, so keep the policy disabled. The existing active ledger is unaffected until this Worker revision is deployed.

Set a new, distinct Worker secret `AZURE_LEDGER_AUTOMATION` and give that token only to the reviewed historical generation runner. Keep the administrator token in the operator terminal. The automatic token can call only `POST /automatic/reserve` and `POST /automatic/complete`. It cannot grant allocations, change the EUR snapshot, record billed usage or access manual reservations.

One-time operator policy `POST /admin/automation` requires `enabled: true`, the selected pinned `model`, a per-batch `microusd` ceiling of at most 250,000, the `nano_run` and `mini_run` IDs of a settled comparison, nonzero `accepted_articles`, and the digest `comparison_review_sha256` of the reviewed result. The operator verifies the review. The Worker verifies the two settled, confirmed run identities and matching model grants. Disable any time with `{"enabled":false}`; disabling never clears existing holds.

Reserve with a unique run ID, `microusd`, the policy `model`, `evidence_sha256`, and `packet_review_sha256`. Supply only reviewed, archive-screened evidence. The evidence digest is a one-time reservation key across automatic runs. The runner must verify the packet review before dispatch. The ledger records the digest and prevents replay. It also checks the $5.50 cumulative cap, EUR reserve, current snapshot, outstanding holds, and unknown or conflicting usage. Confirm usage with the same model and token counts on `/automatic/complete`. Periodic admin billing still applies.

## Automatic recovery and daily billing reconciliation (8 Dec 2026)

**Why:** an Azure HTTP 500 on one call (run 48084630425, batch 0726) made the runner report "usage unknown". The ledger then refused every new run (`another_run_is_unreconciled`) until an operator settled it by hand. Full-ceiling holds also used up the $5.50 cap unless billing was reconciled by hand. This revision removes both manual steps. No limit is raised and no safeguard is removed.

**What changes:**
- **Runner** (`tools/gdelt-backfill.py`):
  - HTTP 429 and 5xx errors are retried up to 3 attempts, with backoff.
  - Timeouts and lost connections are never retried.
  - Every failed attempt is charged at its pre-call worst case, which is an upper bound, never less.
  - After 5 such calls the run stops.
  - The report carries `unknown_calls` and `unknown_reserved_microusd`.
- **Ledger, `/automatic/complete`:**
  - Accepts that bounded usage: provisional = confirmed-token estimate + the worst case of each unknown call, never above the reservation.
  - Identical replays are accepted; different figures flag a conflict, as before.
  - `bound_at_reservation: true` completes a stuck run at its **whole** reservation. The `V3_RECOVER` workflow mode uses it.
- **Ledger, `POST /reconciler/day`** (new token `AZURE_LEDGER_RECONCILER`, which can call only this route):
  - Takes the actual Azure debit for one UTC day and settles that day's completed automatic runs, pro rata to their estimates and never above them.
  - Any excess is recorded as `unattributed:<day>`, so totals stay exact. More than $0.25 unattributed in one day pauses automatic reservations until `POST /admin/resume`.
  - A day is settled once: a replay is accepted, but different figures for that day are refused, so nothing is charged twice. Days younger than 3 full days, and days with an open run, are refused.
- **Reconciler** (`tools/azure_billing_reconcile.py`, daily workflow `azure-billing-reconcile.yml`):
  - Reads Azure Cost Management (ActualCost, daily, the dedicated OpenAI resource only) read-only, through GitHub OIDC. No Azure secret is stored.
  - Fails closed on any currency other than EUR, on negative rows and on unexpected shapes.
  - Never records a day without cost rows as zero.
- **Unchanged:** the $0.06 per-batch ceiling (runner input), the $5.50 cumulative cap, the €5 reserve, the credit-snapshot rules and the automation policy.

**Operator steps (once):**
1. **Deploy this revision** to the same Worker (`npx --yes wrangler@4.170.0 deploy`). The schema migrates in place.
2. **Create the reconciler token:**
   ```bash
   set +x
   reconciler_token=$(openssl rand -hex 32)
   printf '%s' "$reconciler_token" | npx --yes wrangler@4.170.0 secret put AZURE_LEDGER_RECONCILER
   printf '%s' "$reconciler_token" | gh secret set AZURE_LEDGER_RECONCILER -R investedia/investedia-backend
   ```
   It must differ from the admin, pilot and automation tokens; the Worker refuses otherwise.
3. **Set up read-only cost access:**
   1. Create an Entra app registration.
   2. Add federated credentials (issuer `https://token.actions.githubusercontent.com`, audience `api://AzureADTokenExchange`) with subject `repo:investedia/investedia-backend:ref:refs/heads/main` (scheduled runs use the default branch) and, while testing, `repo:investedia/investedia-backend:ref:refs/heads/claude/intelligent-maxwell-olydby`.
   3. Give it **Cost Management Reader** on the Azure subscription (read-only; it can see costs, change nothing). The subscription scope is needed so the credit renewal below can check that nothing else spends the credit.
   4. Set the repository variables `AZURE_COST_TENANT_ID`, `AZURE_COST_CLIENT_ID` and `AZURE_OPENAI_RESOURCE_ID` (the full resource ID). These are not secrets.
4. **Check the cost read:** run `azure-billing-reconcile.yml` with `dry_run=true`. It only reads costs and prints them.
5. **Release run 0726:** run `gdelt-backfill.yml` with `confirm=V3_RECOVER`, `dry_run=true`, `azure_model=gpt-4.1-nano` and `record_run=48084630425/1`. This completes the stuck run at its whole reservation. The reconciler later records its actual cost.

**Automatic credit-snapshot renewal (`POST /reconciler/roll`):** after the day settlements, the reconciler reads the whole subscription's actual cost from the day the owner last attested the balance, and the ledger extends the snapshot expiry by up to 48 hours only if all of that spend is explained by the ledger (tolerance €0.50). It never raises the balance, never extends beyond 14 days after the owner's attestation, and never revives an expired snapshot. Unexplained spend, a missing cost read or day 14 leaves the snapshot to expire, so the owner re-attests (the one remaining manual step, at most every two weeks). Azure exposes no credit-balance API for this account type, so the balance itself cannot be refreshed automatically. Renewal does not need an empty ledger, unlike `/admin/credit`.

The credit snapshot still needs a current balance from the owner, as before. Note that `/admin/credit` refuses a refresh while unbilled rows exist: with daily reconciliation, refresh it right after a reconciliation run.

## Without a billing feed: upper-bound settlement (8 Dec 2026)

The Azure for Students directory does not let the owner register the read-only cost app, so `/reconciler/day` has no input. The ledger therefore settles each completed automatic run itself, one hour after completion, at its verified upper bound: the confirmed tokens at the uncached list tariff plus the pre-call worst case of every call with unknown usage, and EUR at the snapshot's conservative €1.00 per USD. This is the same amount the owner used for the manual reconciliation of 3 Dec. It never counts less than the run could have cost. Runs with conflicting usage reports are never settled this way. If a billing feed is added later, `/reconciler/day` replaces these settlements with the actual debit, without double counting.

`/admin/credit` now accepts a refresh while completed runs await billing, because they stay fully reserved and are counted against the new balance. Only a run in flight blocks it. Use `owner-credit-refresh.ps1` every 48 hours.

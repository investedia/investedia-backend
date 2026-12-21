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

Use only the balance the owner read in the Azure portal, with the date it was read; the original seed used the owner attestation of 1 December. The expiry must be less than 48 hours after the balance was read, and the balance must be refreshed and reconciled after that. `tools/azure_ledger_seed.py credit` (or the *Azure ledger admin* workflow) builds this request and keeps the balance out of public logs. Values are in currency millionths. €1.00 per USD is a conservative bound on the verified €0.91153548 rate. The €5 reserve and $0.10 ceiling are enforced by the Worker.

```bash
curl --fail --silent --show-error --proto '=https' \
  -X POST "$ledger_url/admin/credit" \
  -H "Authorization: Bearer $admin_token" \
  -H 'Content-Type: application/json' \
  --data '{"balance_microeur":<verified balance in micro-EUR>,"max_eur_per_usd_micros":1000000,"expires_at":"<at most 48 h after reading>","evidence":"<date and source of the balance>"}'
curl --fail --silent --show-error --proto '=https' -o /dev/null -w '%{http_code}\n' "$ledger_url/health"
curl --fail --silent --show-error --proto '=https' \
  -H "Authorization: Bearer $admin_token" "$ledger_url/admin/status"
```

Expected results are HTTP 204, `available_above_reserve_microeur` equal to the balance minus the €5 reserve (5,000,000), `open_run: null`, and `pilot_claimed: false`. Use the admin status for the readiness check. Posting a real reservation as a smoke test permanently consumes the only pilot claim.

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

Automatic allocations require an operator policy after a successful, reconciled, blinded comparison. Check the current authenticated policy status during integration. This draft requires the normal approval and release gate before activation.

The reviewed historical generation runner uses the distinct `AZURE_LEDGER_AUTOMATION` token. Keep the administrator token with the operator. The automatic token is scoped to `POST /automatic/reserve`, `POST /automatic/complete` and `POST /automatic/hold`. Policy, credit snapshots and billed charges remain admin operations.

One-time operator policy `POST /admin/automation` requires `enabled: true`, the selected pinned `model`, a per-batch `microusd` ceiling of at most 250,000, the `nano_run` and `mini_run` IDs of a settled comparison, nonzero `accepted_articles`, and the digest `comparison_review_sha256` of the reviewed result. The operator verifies the review. The Worker verifies the two settled, confirmed run identities and matching model grants. Disable any time with `{"enabled":false}`; disabling never clears existing holds.

Reserve with a unique run ID, `microusd`, the policy `model`, `evidence_sha256`, and `packet_review_sha256`. Supply only reviewed, archive-screened evidence. The evidence digest is a one-time reservation key across automatic runs. The runner must verify the packet review before dispatch. The ledger records the digest and prevents replay. It also checks the $5.50 cumulative cap, EUR reserve, current snapshot, outstanding holds, and unknown or conflicting usage. Confirm usage with the same model and token counts on `/automatic/complete`. Periodic admin billing still applies.

## Recovery of transient unknown usage

The runner persists completion receipts before posting them and retries only receipt delivery. Exact completion and settlement replays are idempotent. Conflicting receipts fail closed. Provider request identifiers and safe status metadata are retained for billing attribution.

For an unknown request with HTTP 408, 429, 500, 502, 503 or 504, the automatic runner may post `run`, `http_status` and the SHA-256 of its saved report as `evidence_sha256` to `/automatic/hold`. The report must have no model mismatch. The same receipt can be replayed. A different digest requires investigation. The original run and packet remain claimed.

The full USD and EUR ceilings remain in pending exposure. A later distinct reviewed packet can reserve the remaining permitted balance, subject to the existing policy, expiry, settled pilot, overrun and aggregate checks. The chain stops on the original failure. Holds remain in `held_unknown_usage` until attributable billing permits admin settlement. Credit snapshot refresh continues to require reconciliation. A model mismatch, usage conflict or unsupported error stays blocking.

Run `node --test tests/azure-ledger-recovery.test.mjs` on Node 22 or later. CI includes this regression. Integration must verify the migrated Durable Object state and exact candidate before owner-approved activation.

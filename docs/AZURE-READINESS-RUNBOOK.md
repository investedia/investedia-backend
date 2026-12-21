# Azure readiness: the remaining owner actions, in order

Prepared 17 Dec 2026 on branch `claude/azure-readiness`. Everything technical is ready. Each owner step is only one of three kinds:
**save a secret**, **read something in a portal**, or **approve** (then Integration dispatches). Nothing here has been deployed, seeded, authorised or spent.

| # | Kind | Owner step | What Integration then does | Why a session cannot do the owner part |
|---|---|---|---|---|
| 1 | Approve | Approve the `claude/azure-readiness` changes. | Opens/updates the draft PR, merges to main after the approval. The dispatch workflows only run from main. | Owner rule: nothing goes live without the owner's approval. |
| 2 | Save secret | In investedia-backend → Settings → Secrets and variables → Actions, save **`AZURE_LEDGER_ADMIN`** (the ledger's current admin token from your secret store) and **`AZURE_LEDGER_AUTOMATION`** (its current automation token, or a new `openssl rand -hex 32`, which rotates it). Check that **`AZURE_LEDGER_PILOT`** holds the current runner token. All three must differ. | Nothing until step 3. | Sessions cannot read or set secrets; the admin token exists only in your store. |
| 3 | Approve | Approve deploying the ledger code from main to the same Worker (records are kept). | Dispatches *Deploy Azure budget ledger*, confirm `DEPLOY-AZURE-LEDGER`. Then *Azure ledger admin* `action=status`, confirm `STATUS` (read-only). | Deployments need your approval; the session has no Cloudflare access. |
| 4 | Read in portal | Azure portal → Cost Management → Cost analysis → the OpenAI resource, 8–9 Dec 2026, **download the usage details CSV**, and under Azure AI Foundry → Deployments note whether `gpt-4.1-nano` is **Global** or **Data Zone**. Send the nano meter quantities and euro costs, or the file, to Integration privately. | Compares them with the totals in [AZURE-RECONCILE-48084630425.md](AZURE-RECONCILE-48084630425.md) and proposes the final settle and reconcile figures. | Portal sign-in and billing data are yours only. |
| 5 | Approve (A1) | Approve settling run 48084630425/1 at **2,125 micro-USD / 2,125 micro-EUR** (upper bound), or at the lower CSV figure. | *Azure ledger admin* `action=settle`, `target=48084630425/1`, amounts, `confirm=SETTLE`; dry run, then for real. | Financial record. |
| 6 | Approve | Approve reconciling the 133 other 8 Dec runs (about $1.11 recorded; their much larger holds released). | *Azure ledger admin* `action=reconcile`, `target=docs/azure-reconcile-2026-12-08.json`, `confirm=RECONCILE`; dry run, then for real. | Financial record. Until 5 and 6 are done, the ledger refuses every new reservation and any balance refresh. |
| 7 | Read in portal | Azure portal → Cost Management → **Credits**: the remaining credit in EUR and the date you read it. | Uses it within 47 hours in step 8. | Only you can see the balance. |
| 8 | Approve (A2) | Approve seeding that balance (the €5 reserve is kept automatically). | *Azure ledger admin* `action=credit`, `amount_eur=<balance>`, `evidence_date=<date>`, `confirm=SEED-LEDGER`; dry run, then for real. | Financial approval. |
| 9 | Approve (A3) | Approve allocation **`historical-pilot-4`**, model `gpt-4.1-mini-2025-04-14`, ceiling **$0.015**. The pilot reserves exactly its worst case, 10,706 micro-USD (≈ $0.011). | *Azure ledger admin* `action=authorize`, `target=historical-pilot-4`, `amount_usd=0.015`, `confirm=AUTHORIZE`. | Financial approval. |
| 10 | Approve | Approve running the four-call pilot. | Dispatches *Azure history pilot (4 calls, capped)*, confirm `RUN-AZURE-PILOT`, model `gpt-4.1-mini`. It makes no Azure call unless the ledger answers 201. The Editorial session scores the drafts with [AZURE-PILOT-RUBRIC.md](AZURE-PILOT-RUBRIC.md). | A spend. |
| 11 | Read in portal | After the next usage export: the pilot's billed amount (as in step 4). Then approve settling it (as in step 5). | *Azure ledger admin* `action=settle` with the pilot's run id. | Billing data are yours only. |
| 12 | Read in portal | Google AI Studio → Usage and limits for the Gemini key: requests per day and tier. | Runs `tools/backfill_capacity.py --gemini-requests-per-day <limit>` with the verified balance and ledger figure, and updates [AZURE-VS-GEMINI-CAPACITY.md](AZURE-VS-GEMINI-CAPACITY.md). | Rate limits are not exposed through the key. |

## What the public log of *Azure ledger admin* shows, and why

The repository is public, so every Actions log and every artifact can be read by anyone signed in to GitHub. Artifacts are therefore **not private**, and the workflow uploads none.

- **Never shown:** the admin token (environment only), the ledger URL (masked), the **credit balance** and the ledger's euro availability (derived from it). The balance entered for `credit` is read from the event file, not from step settings that Actions prints, and it is masked before anything runs.
- **Shown:** HTTP codes, the ledger's refusal codes (for example `another_run_is_unreconciled`), counts of pending and held runs, readiness flags, the credit expiry time, and for `settle`, `reconcile` and `authorize` the run ids, billed micro-USD/EUR and allocation ceilings.
- **Why those amounts are acceptable in a public log:** they are the cost of individual runs whose token counts are already public in the same repository's run logs, or a ceiling you approved. They reveal nothing about the account balance. The credit balance is the one figure about your account, so it stays out.

## Decisions for the owner (no action needed to keep things safe)

- Saving the admin token in GitHub lets the deploy and admin workflows use it; anyone who can change workflows on main could also use it. The alternative is to keep it only in your store and run `tools/azure_ledger_seed.py` from your own terminal, which turns each "approve" step above into a terminal command for you.
- The regional and GDELT backfill dispatches (about twice a day) are set to an Anthropic writer and stop on HTTP 401 without spending. Pointing them at Gemini is a separate change; buying Anthropic credits is not proposed.
- More Azure capacity than the remaining part of the $5.50 cap (about $4.3 after reconciliation, estimate) needs raising the cap in `workers/azure-budget-ledger/index.mjs`. Whether the credit or the cap is the limit depends on the balance read in step 7.

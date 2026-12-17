# Historical evidence generation and comparison

Stage 1 run 46729185573 remains closed to replay. Its Selic packets and two failed editorial patterns are offline regression fixtures. Use a new, archive-screened, verified evidence packet for a paid comparison.

## Deterministic gate

- Keep effective dates separate from announcement dates, annual observations separate from policy decisions, and each series tied to an HTTPS source and reuse decision. This adapter currently handles the verified Selic target and two annual context indicators.
- Build ordered, unit-aware claims from the packet. Decimal arithmetic determines direction and percentage-point change. The model arranges claim IDs into paragraphs and may select approved context. The renderer supplies the factual body and references. The only free-text field is the headline, which is screened conservatively and still needs editorial review.
- Require the complete ordered claim sequence for each article. Duplicate event IDs or observation sequences fail at intake. Duplicate draft IDs, normalized headlines, repeated or out-of-order claims, and unsupported context fail draft validation. The runner also screens headlines against local event records. Editorial reviewers must still check semantic event overlap, unsupported headline implications, source accuracy, depth and prose.
- Pass specific errors back once, only for pending event IDs. Preserve already-valid drafts in the review artifact. The existing Azure model guard enforces the request and dollar ceilings. Unknown usage stops generation and holds the reservation.

## Nano and Mini comparison

Use the identical verified holdout packet and first prompt through `compare_models`. Pin Nano to `gpt-4.1-nano-2025-04-14` and Mini to `gpt-4.1-mini-2025-04-14`. The configuration records the verified uncached input and output tariffs. Each supplied editor must independently enforce the original endpoint, exact response model, token budget and its own shared-ledger reservation. Compare blinded editorial acceptance and cost per accepted unique article, including revisions. Report counts for deterministic validation, manual acceptance, source errors, and editorial holds separately.

The existing live ledger recognises the consumed pilot and Stage 1 allocations. Reconcile Stage 1 and configure a separate comparison allocation before any live side-by-side run. Include both editors in the cumulative $5.50 ceiling and preserve the €5 reserve. The comparison helper has no network or publication path of its own. Controlled rendering still needs a natural-language editorial check on any future raw output. Promote a generation configuration only after the holdout passes factual and editorial checks and measured cost is within projection.

## Multi-category intake

Use `python3.12 tools/historical_draft_validation.py reviewed-packet.json --output prepared-claims.json` before configuring any paid run. The new form uses an `articles` array with `event_id`, `category`, and `archive_reviewed: true` only after event-level overlap review. Supported categories are `inflation`, `gdp`, `currency`, `commodity`, `earnings`, `monetary-policy`, `economic-event`, and `geopolitical-event`.

Each `series` entry supplies `status: verified-data`, a precise `measure`, `unit`, `precision`, `values` keyed by dates, and `source`, `url`, and `rights`. Use a consistent metric and scale per series, including commodity benchmark or earnings accounting basis in the measure. An FX unit of `currency-per-currency` requires a `quote` such as `NGN per USD`. Quote movement is rendered in those units. Percent changes in a percent-valued series are rendered in percentage points. Period-end observations and effective dates are labelled separately. Duplicate JSON keys and repeated measure/date/unit observations fail intake.

A `verified_claims` entry supplies `status: verified-primary`, `kind: event-fact`, exact ISO `date`, a source-reviewed original `statement`, `verified_by`, `source`, `url`, and `rights`. The prose renderer only inserts these approved statements and computed claims. Reviewers must check substantive contradictions between independently worded statements, the actual comparability of series and unsupported headline implications.

## Settle the completed Stage 1 run

The artifact's token estimate was $0.0004377. Use the actual Stage 1 USD and EUR debit from the Azure billing export, in integer millionths rounded upward. For example, $0.0004377 would round to 438 micro-USD if the billing record confirms the amount. Use the actual EUR debit for the EUR field. In the authenticated operator terminal, enter the two integer values and settle the exact run.

```bash
read -r billed_usd_micros billed_eur_micros
curl -fsS "$ledger_url/admin/settle" \
  -H "Authorization: Bearer $admin_token" \
  -H 'Content-Type: application/json' \
  --data "$(printf '{"run":"investedia/investedia-backend/46729185573/1","billed_microusd":%s,"billed_microeur":%s,"evidence":"Azure billing export reconciled for Stage 1"}' "$billed_usd_micros" "$billed_eur_micros")"
```

The expected response is `{"settled":true}`. Share only that status. The reservation stays open if billing cannot yet be attributed.

## Blind review and cost scoring

For two fresh authorized comparison runs, keep their `report.json` and `drafts.json` together in separate Nano and Mini folders. Reports carry the pinned response model, run ID, confirmed usage flag and a digest of the normalized evidence. The two artifacts must share the digest of the reviewed holdout. The private key binds sample content and run identity.

```bash
python3.12 tools/review_historical_comparison.py blind \
  --packet reviewed-packet.json --nano nano-review --mini mini-review \
  --sheet blind-review.json --key private-review-key.json
```

Give reviewers only the sheet and source packet. Rate accuracy, readability and depth from 1 to 5. Acceptance requires source-accurate content (5), readable prose (at least 4), and sufficient depth (at least 4). Complete every row and record a reason for rejection. Distinct models can each receive credit for the same event in the comparison. Count it once toward overall coverage.

After periodic Azure billing reconciliation, prepare a JSON object keyed by run ID with `settled: true`, `billed_microusd`, and the billing export `evidence` reference. Then score the reviewed sheet.

```bash
python3.12 tools/review_historical_comparison.py score \
  --sheet blind-review.json --key private-review-key.json \
  --debits reconciled-debits.json --output comparison-results.json
```

Provisional estimated usage can inform protection and reporting. Use only reconciled costs per accepted article for model selection. Review factual accuracy, readability and depth alongside cost and count only unique accepted events toward the first 100.

## Comparison packet v1

The reviewed holdout is `data/coverage/historical-comparison-v1.json`. Both models receive the same Kenya lending and private-credit observations and Mexico GDP and official exchange-rate observations from the unused WDI series of Claude PR #70. The archive scan found no Kenya headline hits within the study window and five related Mexico headlines. These are annual series explainers. Pending primary event claims and release-day market moves stay out of the packet.

The live Worker now supports distinct grants. Grant only the comparison allocations below in the same authenticated operator shell. The combined reservation ceiling is $0.09. Each model gets at most two bounded calls, including a revision. The generation job records confirmed usage directly with the ledger and retains its full reservation for periodic billing.

```bash
curl -fsS "$ledger_url/admin/authorize" \
  -H "Authorization: Bearer $admin_token" -H 'Content-Type: application/json' \
  --data '{"allocation":"historical-comparison-nano-v1","model":"gpt-4.1-nano-2025-04-14","microusd":20000,"evidence":"Owner $5.50 cumulative historical generation authorization; verified WDI holdout v1"}'
curl -fsS "$ledger_url/admin/authorize" \
  -H "Authorization: Bearer $admin_token" -H 'Content-Type: application/json' \
  --data '{"allocation":"historical-comparison-mini-v1","model":"gpt-4.1-mini-2025-04-14","microusd":70000,"evidence":"Owner $5.50 cumulative historical generation authorization; verified WDI holdout v1"}'
```

The expected result is `{"authorized":true}` for each grant. Dispatch the two models sequentially through the existing workflow with `confirm=COMPARE` and `dry_run=true`. Set `writer=azure-openai` and use the exact model name for both `azure_model` and `azure_deployment`. Use `max_usd=0.02` for Nano and `max_usd=0.07` for Mini. If either usage becomes uncertain, stop. The runner submits confirmed usage before returning. No production ingest route is enabled for `COMPARE`.

## Headline-only contract and comparison v2

The v1 runs exposed aggregate paragraph-validation errors. The runner retained accepted drafts and validation notes only, so the exact rejected payload and field are unavailable. The live v1 holds and usage are preserved.

The only model response for v2 is a JSON object with each event ID as a key and a headline string as its value. Code renders the factual body and source references. An invalid, unsupported, or missing headline falls back to the reviewed packet headline. Archive overlap still suppresses the article. The artifacts distinguish model headlines and fallbacks. Blind reviewers see the complete text after that label is removed. With the body held constant, the live comparison measures headline usefulness and fallback rate. It does not measure model-generated article bodies.

Both model runs use one call and a 512-token output ceiling. The old comparison allocations cannot be reused. In the authenticated ledger terminal, grant the two v2 allocations once.

```bash
curl -fsS "$ledger_url/admin/authorize" \
  -H "Authorization: Bearer $admin_token" -H 'Content-Type: application/json' \
  --data '{"allocation":"historical-comparison-nano-v2","model":"gpt-4.1-nano-2025-04-14","microusd":5000,"evidence":"Approved $5.50 cumulative historical generation; headline-only comparison v2"}'
curl -fsS "$ledger_url/admin/authorize" \
  -H "Authorization: Bearer $admin_token" -H 'Content-Type: application/json' \
  --data '{"allocation":"historical-comparison-mini-v2","model":"gpt-4.1-mini-2025-04-14","microusd":10000,"evidence":"Approved $5.50 cumulative historical generation; headline-only comparison v2"}'
```

Dispatch `COMPARE` in review-only mode with `max_usd=0.005` for Nano and `max_usd=0.01` for Mini. If the deterministic baseline clears editorial review without model headlines, prefer that path for comparable evidence and keep scarce model spend for editorial tasks that add measurable value.

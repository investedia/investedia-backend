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

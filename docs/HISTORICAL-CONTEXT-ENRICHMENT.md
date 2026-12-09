# Historical Context Enrichment

The backend prepares review sidecars for existing published historical articles. Each sidecar carries the original article ID, canonical reader URL, date, sources and attribution. Final Review owns editorial quality and article structure. Historical Evidence & Research supplies approved evidence. December Integration owns the release gate.

## Run locally

Use Python 3.12 and a pinned Investedia frontend checkout containing `assets/history` and `assets/globe/economy-history`.

```bash
python tools/historical_context.py \
  --frontend ../investedia-frontend \
  --state ../historical-context/state.sqlite \
  --output ../historical-context/pilot \
  --limit 40 --dry-run
```

Omit `--limit` for the whole eligible snapshot or pass one or more `--article-id` values for a review set. Repeat the command with the same state file to reuse completed packages. The job reads the frontend and writes only the local state and output paths. Dry runs use the deterministic preview and make zero network requests.

`review.jsonl` contains one evidence package and one preview per eligible article. `summary.json` reports screened articles, holds inferred from the eligible count, evidence coverage, conflicting subject and observation slots, cache activity and cost scenarios. Use the private output as the Final Review handoff. An abstention has an empty claim list.

## Evidence contract

- Target eligibility requires a published historical row with sourced attribution and an A or B rights tier. Existing review flags keep the article out of the input set. The SEO canonical is retained when present. Newer rows use the website's existing `/history?id=` route.
- The released archive supplies BIS policy-rate events and observations, BIS exchange rates, World Bank commodity prices and dated SEC filing references. The economic snapshot supplies selected WDI series. A market benchmark keeps its source, units and quote direction. The asset ID helps retrieve the series.
- Pass `--research-packet PATH@SHA256` for the existing Research handoff of 2016–2020 data. The adapter uses only verified, credit-cleared World Bank observations from supported series. Candidate event descriptions, unresolved rights and the held WDI inflation series stay outside packages.
- Pass `--approved-evidence PATH@SHA256` for independently reviewed facts in an object with schema `investedia.historical-context-reviewed/v1` and a `facts` array. Each accepted item has `status: verified`, `reuse: allowed-with-credit`, `verified_by`, `review_reference`, `kind` (event, economic, company, market), `subjects` (prefixed stable IDs), `metric`, `period`, `label` and `source` (`name`, HTTPS `url`, `credit` and `rights`). Supply a `value` with its exact `unit` for measurements, or a reviewed `statement` for event facts. `event_family` records the archive event type for country-level event matching. `available_on` is the documented information release date when known. The operator pins the file supplied by Research, and the adapter retains the hash and approval reference.
- Periods and known availability dates must precede the earliest possible date of the article's event. Annual and monthly periods keep their full observation intervals. Vintage-unknown data is marked retrospective. Keep that qualification in editorial use. No market reaction, temporal availability or causation is inferred from proximity.
- Matching uses stable entity IDs, bounded date windows and event families. The pipeline suppresses matching existing text and chart observations, rejects conflicting values for the same subject and period, and deduplicates selected claims. Screening is conservative and approximate for paraphrases, so Final Review still checks redundancy and relevance.
- SQLite stores content-addressed packages and completed selections. Article content and relevant evidence revisions invalidate inputs independently. Atomic output replacement and per-article transactions allow a stopped dry run to resume. Bump the sidecar schema version when changing semantics that affect cached packages.

## Azure integration

The optional runner uses the existing Azure client and the authoritative shared Azure ledger. The model proposes evidence IDs, and a second pass independently checks the selected IDs. Application code validates each ID and renders the already verified claim. The output contract excludes free-form model prose. The ledger contract requires a current credit snapshot, an owner-authorized named allocation and exact usage receipts. It keeps billing records and reconciliation authoritative.

After Final Review and the budget owner have approved an exact local plan of up to 50 evidence-ready articles, the operator can use:

```bash
python tools/historical_context_azure.py \
  --approved-plan ../historical-context/pilot/review.jsonl \
  --approved-plan-sha256 "$APPROVED_PLAN_SHA256" \
  --state ../historical-context/state.sqlite \
  --output ../historical-context/azure-review.jsonl \
  --run-id "$ENRICHMENT_RUN_ID" \
  --allocation "$ENRICHMENT_ALLOCATION" \
  --max-microusd "$ENRICHMENT_APPROVED_CAP"
```

Use the shared ledger's existing secret bindings. The allocation name starts with `historical-context-` and binds the approved GPT-4.1 mini revision. Each request must fit the conservative input and completion bounds before reservation. The forecast assumes the pinned Mini tariff of $0.40 per million input tokens and $1.60 per million output tokens. It estimates input tokens from UTF-8 bytes and uses 64 total output tokens across two passes. The reported sample mean reservation uses full request bytes with framing and a 128-token completion cap per pass. The actual batch reservation is calculated from that batch. Confirm the deployment tariff and approved allocation before using it.

An interrupted or uncertain reservation or provider request remains held. Local state keeps completed proposals and available provider receipts. A lost completion acknowledgment can replay the same usage receipt without reissuing Azure calls. The existing operator reconciles actual billing. The pipeline never auto-dispatches processing, changes the archive, or uses the active backfill allocation. The development pilot exercised the paid contract with simulated ledger and model responses.

## Regression tests

```bash
python -m unittest discover -s tests -p test_historical_context.py
python -m unittest discover -s tests -p test_azure_budget_ledger.py
node --test tests/azure-ledger-recovery.test.mjs
```

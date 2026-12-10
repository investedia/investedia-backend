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

## Run the 100-article editorial pilot

Keep the original dry-run JSONL as a baseline for comparing which articles gained evidence. Generate the current JSONL from the same frontend revision.

```bash
python tools/historical_context_editorial.py \
  --frontend ../investedia-frontend \
  --baseline ../historical-context/baseline/review.jsonl \
  --current ../historical-context/current/review.jsonl \
  --output ../historical-context/editorial

python tools/historical_context_cost_audit.py \
  --plan ../historical-context/editorial/pilot-packages.jsonl \
  --output ../historical-context/editorial/cost-audit.json
```

The proposed Final Review roster has four articles in each of 25 cells. The time bands begin in 2000, 2005, 2010, 2015 and 2020 and end in 2025. The families are companies, monetary policy, markets, trade and economy, and investment and projects. It includes 25 original abstentions. If a cell has none, the nearest suitable cell of the same family supplies an extra abstention. Selection favors country, year and issuer diversity. This is a coverage pilot with intentional stratification.

- `scorecard.csv` presents the two versions in deterministic, mixed A/B order. Review each pair before consulting the version key.
- `comparisons.jsonl` contains the key, original and proposed fields, the article link, provenance and any proposed context. Reviewers retain control of the final wording and placement.
- `evidence-gaps.jsonl` identifies the individual cases still missing corroborated context. `research-priorities.jsonl` groups the largest remaining needs for Historical Evidence & Research.
- `cost-audit.json` separates the estimated tokens, the current reservation and a counterfactual bound for the checker that sees only up to two validated IDs. Its monetary figures use millionths of a US dollar. The audit makes no Azure or ledger requests.

The editorial preview removes only a matching redundant date suffix from a headline. Other headline signals go to review. It suppresses background sentences appearing in over 50 archive rows, while retaining article-specific sentences. Related links require a shared issuer, project, market series, benchmark, central-bank rate series or WTO dispute. Exact day intervals appear only for day-precision articles. An article receives up to one additional context proposal. Company and project records require entity-specific evidence, and market and policy records look for the matching market or rate series. The candidates are derived from pre-generation evidence.

The coverage pass reuses dated WDI growth readings from published charts only for missing series periods. A chart must match the country, indicator, units and credit. It also recovers the first monthly commodity observation from retained Pink Sheet evidence packets corresponding to released articles. Each recovery requires an exact article and benchmark match and retains the producer's source hash and fact ID. Candidate-only events and held series stay outside these additions.

### Proposed acceptance criteria for Final Review

Score each version 0, 1 or 2 for investor relevance, article specificity, historical context, headline naturalness and related-link relevance. Score 2 when the field is clear and changes the reader's understanding of this article, 1 when partly useful or in need of an edit, and 0 when absent, misleading or generic. Record which version is preferable, ties included, and use an explicit abstention when suitable evidence is unavailable.

| Check | Proposed threshold |
|---|---|
| Factual integrity | Zero incorrect figures, units, dates or citations, unsupported causal statements, or altered article IDs, URLs or attribution across all 100 comparisons. Each added factual statement has source evidence. |
| Investor relevance and historical context | At least 80% of proposed additions score 2 for both investor relevance and article specificity, and at least 1 for historical context. Report the denominator and count by family. |
| Headline and background | At least 90% of altered headlines score 2 for naturalness. Zero repeated background sentences from the >50 occurrence list in the edited field, or filler added to compensate. |
| Related articles | Every proposed link shares a retained stable identifier. At least 90% of proposed links explain a useful connection in reviewer judgment. No self-links, duplicates or category-only links. |
| Overall preference | At least 75% of materially changed pairs favor the proposal among non-tied scored pairs. Report unchanged, tied, revised and abstained cases separately. |

Any factual-integrity failure holds the affected article. Final Review records acceptance in the shared V3 tracker. Paid generation requires the existing owner's approval and confirmed Azure recovery. Edition and publication remain with the release gate.

## Incremental editorial preparation

Pass `--baseline-review` on a full dry run to emit `changes.jsonl`. Article revisions, dated evidence and selected claims determine the semantic comparison. Wrapper revisions do not produce edits by themselves. A removed row produces a tombstone for the local review sidecar. Retain the prior review export and SQLite state for checkpoint reuse.

Run the editorial tool with `--prioritize-only` for a source-bound work queue across the complete archive. Exact issuer, project, market and event matches rank ahead of general economic context. Rows without existing context rank higher within those groups. Filing date alone, isolated foreign-exchange observations and context already supplied by an included related article are withheld from the editorial preview. BIS quarter-end source dates use the start of the actual quarter as the enrichment cutoff. The presentation, imagery and source attribution remain at the released article.

Only after Final Review accepts the 100-article pilot should the next 1,000-row cohort be prepared. Use the same time and topic strata, track case-level changes against the validated baseline, and include original abstentions and underserved markets. Record factual holds, useful new context, headline and link quality, duplication and cost separately.

## Research and tariff checks

`historical_context_project_research.py` accepts a pinned roster, source receipts and their local response files. It checks exact World Bank IDs, rejects conflicting IDs embedded in same-source filenames, hashes responses and retains both document and disclosure dates. Later and uncertain disclosure stays earmarked for Research. The queue is a discovery artifact. Approved facts still enter through the existing Research approval contract.

For the optional `--tokenized-projection` audit, use `tiktoken==0.12.0` and a locally cached, SHA-256 verified `o200k_base` dictionary. Pass the full review JSONL through `--plan`. The output shows writer-only abstention, 50% checker use and every article using the checker. It conservatively includes framing and output-format allowances. The compact rendering is an offline serialization comparison with the same evidence fields. Its model behavior and live billing remain unmeasured, and it does not change the runner or ledger.

## Dated evidence in the fixed editorial pilot

Use `--policy-decisions PATH@SHA256` with the pinned Final Review policy-rate decisions to prepare an offline comparison of the original 100 articles. The comparison keeps source articles intact and marks candidate changes for review. It excludes held policy articles from enrichment and holds legacy BIS-only decision prose for a central-bank announcement. The optional selector consumes the existing local reviewed evidence format with `--timed-evidence ARTICLE_ID PATH@SHA256`. Supply a precise source locator, actual retrieval date, rights decision and public availability date. It binds follow-up material to one article in the fixed cohort.

- **Known at the time** requires the observation and its public release to precede the earliest possible date of the anchor.
- **Later development** requires the observed period to begin after the anchor period. The source disclosure date is retained.
- **Reported later about an earlier period** applies where the observation ends within or before the anchor period and the information only becomes public afterward.
- Timing with an unknown release date, same-day ambiguity or an observation spanning the anchor's end stays outside the proposed prose.

Company and project candidates must match a stable issuer or project ID. The market review requires an explicit comparison or documented outcome tied to an exact benchmark. A later market move does not on its own establish a causal consequence. The pilot comparison cannot be used as an Azure plan. Final Review owns independent assessment of the exact 100-row set and the subsequent scale decision. The established shared-source interface decisions stay in the tracker.

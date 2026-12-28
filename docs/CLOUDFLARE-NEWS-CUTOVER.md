# Cloudflare news cutover

28 December 2026. Local review only. CUTOVER BLOCKED pending the gates below.
No deployment, provider request, workflow dispatch, live ingest, settings change or push was performed.

## Baseline and local results

Initial runner preflight failed because the fresh clone lacked staged library-index inputs.
Initial test_news_trial.py: 15 passed. Initial news-trial Node suite: 82 passed, zero failures.
After local staging and fixes: runner preflight passed.
Final Python suites: test_news_trial*.py 22 passed; test_cloudflare_library_index.py 6 passed;
test_data_trials.py 5 passed. Final news-trial Node suite: 84 passed, zero failures or skips.
Docker engine access was denied. An initial docker version attempt also reported denial loading
the client's configuration; no configuration contents were read. No Docker build/runtime proof is claimed.

## Defects fixed locally

1. Azure credentials implicitly activated metered fallback for automatic Container runs, unlike
   current GitHub automatic runs. AZURE_BACKUP_ENABLED must now explicitly equal true at all
   three boundaries: producer header, host interception and credential-injecting egress.
   Default is false. Existing explicit-enabled coverage remains; new tests require absent/false
   flags to send X-Azure-Enabled=0 even when placeholder test credentials are configured.
2. Immutable live-export GET attempts had no deadline. Each attempt now carries a 30-second
   AbortSignal. Existing two-attempt transport/5xx retry and size/4xx rejection remain.
   A regression verifies deadline presence and retry exhaustion. Real Container support for
   request abort must still be verified; this test does not simulate a hung native runtime.
3. connections.py conditionally imports tools.projects.news_links, absent from both Docker
   and disposable producer sources. Added the existing module to SOURCES, COPY and the
   Docker ignore allowlist. Regression imports the real module offline and verifies inclusion.
   Project review evidence inputs still require the parity review below.

## Blocking findings

- The committed frontend catalog staged from 6a27f6e8c3f76441b66c622293a103ee9f5fd8c8
  contains 108,990 rows and 28,281,609 bytes. index_job.py caps rows at 100,000.
  The JS publisher caps pages at 4,167 (24 rows per page); increasing Python alone is unsafe.
  The 32 MiB file and transport bounds are also near enough to require measured headroom.
  Implement coordinated chunking/capacity changes in producer, publisher and frontend readers,
  with the real saved catalog and growth cases, before enabling publication.
- Current seed selection trusts the saved trial state before any replacement seed. Freshness
  and provenance of deployed state have not been established. Export final successful GitHub
  producer state after writers are drained. Preserve its timestamps; do not make stale dates current.
- GitHub and the Cloudflare Durable Object do not share a writer lock. Their overlap cannot
  be made safe by the Cloudflare busy flag alone. Pause and drain GitHub before Cloudflare
  becomes the authoritative publisher, including manual and backfill publishing.
- Publication precedes ingestion. A rejected/partial ingest can leave published objects/index
  visible while producer state remains old. Existing immutable writes support reuse, but a crash
  after paid generation can lead to paid generation being repeated on a future run.
  Durable run checkpoints/recovery across generation, publication and ingest remain unimplemented.
- The in-memory busy flag serializes requests only within the running DO instance, not across
  instance restart or external publishers. Runtime restart/interleaving proof remains outstanding.
- The staged baseline must equal the deployed frontend catalog fingerprint. GitHub publishing
  during staging/deployment changes that baseline and causes the reader to retain its static fallback.
- Gemini 429/503 remain operational failures. The tests cannot prove provider availability or
  article quality. Automatic Azure remains off unless separately financially authorized.
- This is a focused audit, not a complete transitive file/read coverage proof. Docker still needs
  a network-disabled image build/preflight and saved-fixture integration checks.

## GitHub and Container behaviour comparison

| Area | GitHub path | Container path and remaining differences |
| --- | --- | --- |
| Producer and sources | tools/news-pipeline.py invokes current Python producer then connections | Same producer and connection scripts in disposable storage; exact-host interception can block publisher redirects and new sources. Review every source failure. |
| Tier and feed limits | Priority/broad share producer; push adapters use 40/80 article bounds | Same tier and push adapters. No additional producer/model retry added. |
| State | Shared Actions cache includes event files, seen/live/48h/archive/status, threads, gap-history cache and regional-backfill state | R2 opaque bundle, current STATE_NAMES omits gap-history cache and regional-backfill state. Their effect on current producer must be reviewed before claiming full parity. |
| Photos | PIXABAY_KEY empty; reuse saved pool | Same policy, includes photo index/blocked state; image files are not published by the Container. Verify referenced website paths exist. |
| Connections | Current connection generator and authenticated push | Same scripts, bounded export and service-bound ingest. Project evidence/source staging requires explicit parity review. |
| Full articles | Separate successful-run publisher writes first-copy files into frontend Git | Trial then immutable published R2 objects. Partial successful object writes can remain after a failed run. |
| Listings | GitHub rebuilds frontend catalog, totals and Globe archive and deploys site | Versioned R2 index pointer written last. Catalog row/page capacity and static baseline mismatch are blockers. Current Container path does not replace all Globe archive build behaviour. |
| Historical/backfill articles | publish-library.yml accepts successful backfill/outage artifacts | Separate transfer is required; switching news must not silently retire this publication path. |
| Azure | Automatic runs off; manually requested fallback may be on | New explicit default-off gate. Do not enable for automatic runs merely because secrets exist. |
| Alerts | Failed Actions runs and news-health report; live Worker remains separate | Cron failures and safe stage diagnostics. GitHub health monitor expects GitHub run history and needs a Cloudflare-aware replacement before retiring those runs. |
| Concurrency | news-production Actions group; separate publish-library group | Shared news DO for tiers/library/index; independent data DOs. No cross-system lock. |
| Failure | Actions failure and cache save ordering | Result/state saved only after required publication/ingest; latest then state are separate puts. Read retries do not replay producer, but later scheduled runs may regenerate after failure. |
| Bounds | GitHub checkout and file publication constraints | 32 MiB compressed, 128 MiB expanded bundle; 32 MiB index files, 512 KiB pages; 400,000-byte news and 2 MiB connections live exports. Measure before cutover. |

## Ordered runbook

All commands below are instructions for a later owner-approved session. None of the hosted commands
were executed in this task. Run local commands from backend. Never place tokens in commands or files.

### Local preparation

1. Record backend and frontend commits with git rev-parse HEAD. Review this branch and the paired
   frontend reader contract. Resolve the catalog capacity blocker first.
2. Stage only committed frontend blobs:

    python tools/cloudflare/stage_frontend.py ../frontend
    python tools/cloudflare/stage_library_index.py ../frontend --commit <reviewed-40-character-frontend-commit>
    python workers/news-trial/runner.py --preflight
    python -m unittest discover -s tests -p "test_news_trial*.py"
    python -m unittest discover -s tests -p test_cloudflare_library_index.py
    python -m unittest discover -s tests -p test_data_trials.py
    node --test workers/news-trial/*.test.mjs

3. On an available local Docker engine, build and run with networking disabled:

    docker build -f workers/news-trial/Dockerfile -t investedia-news-trial-check .
    docker run --rm --network none --read-only investedia-news-trial-check python workers/news-trial/runner.py --preflight

   Image build requires registry access unless its base image is cached. Do not run generation.
   Verify Docker COPY and ignore rules match runner SOURCES, CALENDAR_SOURCES, LIBRARY_SOURCES
   and index dependencies. Test the complete staged image, not just repository Python imports.

### Owner gates before hosted work

4. Obtain explicit owner approval for deploy, paid test calls, publication and scheduler handoffs
   separately. Record the current deployed code version, image, non-secret flags, Cron Triggers,
   bucket/bindings, status and last-success timestamps for all four data jobs. Arrange secure auth
   without printing or copying secrets. Do not run a generic settings patch that drops image metadata.
5. Establish a maintenance window. Pause priority/broad GitHub execution and the Cloudflare
   scheduler that dispatches GitHub; drain all queued/running jobs. Pause LIBRARY_PUBLISH_ENABLED
   and drain its publisher plus backfill/outage/manual writers. Capture the latest successful producer
   cache and final frontend deployment/catalog hash. Preserve an exact rollback record of prior flags.
   These settings steps touch production and need approval.
6. Securely upload the validated fresh bundle using the existing seed export/runbook procedure.
   Replacing a seed alone does not supersede existing trial/state.json.gz. Back up existing private
   state using approved private storage before an explicitly reviewed state replacement.
   Do not delete state casually or use old repository snapshots as a current seed.

### Deploy while preserving the working data timers

7. This step changes production and can incur Container/image costs. Only after owner approval,
   run this full override command from backend. Plain deploy and --keep-vars alone are insufficient
   because explicit false values in the committed configuration can overwrite deployed values:

    npx wrangler@4.159.0 deploy --config workers/news-trial/wrangler.toml --keep-vars --var TRIAL_ENABLED:true --var LIVE_INGEST_ENABLED:true --var DATA_PUBLICATION_ENABLED:true --var PUBLISH_LIBRARY_ENABLED:false --var AZURE_BACKUP_ENABLED:false --var SCHEDULED_JOBS:calendar,markets,fx,economy-history

   Check the installed Wrangler version locally first in the approved session. Never issue an
   account command during the offline audit. Keep the existing bucket, bindings and Container image
   configuration. Verify authenticated health and actual data timer successes. Do not infer runtime
   configuration from wrangler.toml.
8. Publication and one priority/broad trial are separate owner-approved paid/production operations.
   First resolve row/page/byte limits and baseline matching. Enable article publication with the same
   full override command, changing only PUBLISH_LIBRARY_ENABLED:true. Keep SCHEDULED_JOBS
   restricted to calendar,markets,fx,economy-history during manual validation.
   Through an approved authenticated client with credentials supplied privately, send POST /run
   then POST /run?tier=broad, once each, with a long response timeout. Do not blindly retry failures.
   On 429/503 stop, preserve evidence and inspect fixed diagnostics; do not activate Azure fallback.
   No exact public credential-bearing curl command is provided because it would expose secrets.

### Verify and enable news timers

9. Verify both manual runs return successful required article/index publication and news/connections
   acknowledgements. Compare original IDs, dates, source counts, photo paths and countries.
   Read new article URLs, listing/search, News and Globe; verify the active index baseline hash,
   immutable pointer version and state checkpoint. Check all four data-job last successes.
   Observe a representative period before claiming parity. A 200 response alone is insufficient.
10. After separate owner approval, deploy the same full overrides with publication true and:

    --var SCHEDULED_JOBS:calendar,markets,fx,economy-history,priority,broad

    This is paid automatic generation/publication. Observe actual timer successes and public outputs.
    Set GitHub CLOUDFLARE_PRIORITY_NEWS_ENABLED and CLOUDFLARE_BROAD_NEWS_ENABLED true only
    after the respective proof. Keep the GitHub-dispatching scheduler paused to prevent manual
    workflow_dispatch starts bypassing scheduled-only GitHub gates.
    Retire the GitHub publisher only after news and backfill publication are both accounted for.
    Update health monitoring to inspect Cloudflare execution, not solely Actions history.

## Rollback

Owner-approved production operation. Pause Cloudflare news first using the full deploy command in
step 7: publication false, Azure false, but TRIAL/LIVE_INGEST/DATA_PUBLICATION true and
SCHEDULED_JOBS exactly calendar,markets,fx,economy-history. Verify no news run is still in flight
before resuming GitHub writers; otherwise there is a cross-system race.
Restore the recorded GitHub producer enable values and reset only the two news handoff flags false.
Restore the prior GitHub-dispatching scheduler and library publisher settings. Verify a successful
GitHub run, publication and website deployment. Never restore all flags off: that stops the four data jobs.
If new code affects data jobs, deploy the recorded previous image/config with the same preserved
four-job flags; do not use an unreviewed generic patch.
Keep published immutable objects for diagnosis. Avoid deleting prefixes or reverting a pointer while
another writer runs. An old static fingerprint will cause fallback; preserve the last working frontend
release. Never rewrite timestamps or alter the frozen historical/prediction records.

## Unproven items requiring owner follow-up

Native Docker execution, real Container abort behaviour and restart recovery, provider reliability,
secret/binding presence, current deployed seed freshness, baseline equality, source redirect parity,
multi-writer exclusion, alert replacement and the deployed data timers were not tested here.
The verified facts supplied by the owner are the runtime baseline, not observations made by this audit.
Do not describe the migration as production-ready on the strength of these offline tests.

## Round two capacity evidence and unfinished work

The local catalog_capacity_evidence.py tool reads only the committed frontend catalog.
It preserves saved row values and dates. The double-size rehearsal repeats saved rows
with synthetic-capacity-test IDs and never writes an article, site file or published object.

Baseline: 108,990 rows, 28,281,609 serialized bytes, 4,542 pages.
Double size: 217,980 rows, 59,396,957 serialized bytes, 9,083 pages.
Both fail the existing row/page contract. The double case also exceeds 32 MiB.

Additional chain limits found:
- stage_library_index.py limits a staged file to 32 MiB and total staging to 64 MiB.
- index_job.py limits catalog/published IDs to 100,000, each object to 32 MiB,
  expanded private state to 128 MiB, pages to 512 KiB, manifest to 256 KiB.
- index-publication.mjs limits IDs to 100,000, manifest pages to 4,167,
  manifest bytes to 256 KiB and each complete object to 32 MiB.
- The Worker currently accumulates chunks and copies each complete exported object before hashing.
  Simply doubling the file limit risks Worker memory exhaustion even if the Container fits.
- The Pages Function uses the same 4,167-page and 32 MiB bounds and streams full objects
  but buffers individual page ranges. Its page URL pattern allows four decimal digits.
- Runner news state transfer remains 32 MiB compressed / 128 MiB expanded.
  Library-index exports have their own object transport and must be designed independently.

No capacity implementation or deployment order is approved by this evidence.
A bounded multipart catalog plus coordinated manifest/readers is the proposed next design;
it still needs compatibility, real-catalog, growth, integrity and partial-publication tests.
Browser search consumption and total retained data must also be assessed before selection.

Reviewer evidence commands from backend, with frontend available at ../frontend:
    python tools/cloudflare/catalog_capacity_evidence.py ../frontend --copies 1
    python tools/cloudflare/catalog_capacity_evidence.py ../frontend --copies 2

For container memory evidence after implementing the redesign, stage the reviewed catalog
and run the actual index_job.build_index under /usr/bin/time -v in the network-disabled
1 GiB image. The evidence script measures serialized capacity, not indexing peak memory.
No memory measurement or Docker check was performed in round two.

Round two tests: 22 news-trial Python, 6 index Python, 5 data Python and 84 Node passed.
Only the evidence tool and this note were added. Capacity implementation, durable checkpoints,
state parity, seed freshness and BOM removal remain unfinished. The BOM is still present.

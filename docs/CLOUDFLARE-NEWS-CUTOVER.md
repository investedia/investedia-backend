# Cloudflare news cutover

28 December 2026. Local review only. CUTOVER BLOCKED pending the gates below.
No deployment, provider request, workflow dispatch, live ingest, settings change or push was performed.

## Baseline and local results

Initial runner preflight failed because the fresh clone lacked staged library-index inputs.
Initial test_news_trial.py: 15 passed. Initial news-trial Node suite: 82 passed, zero failures.
After local staging and fixes: runner preflight passed.
Round one Python suites: test_news_trial*.py 22 passed; test_cloudflare_library_index.py 6 passed;
test_data_trials.py 5 passed. Round one news-trial Node suite: 84 passed, zero failures or skips.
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
4. The old row and page limits already rejected the committed catalog. The new bounded
   producer, streaming publisher and Pages readers pass the paired offline test below.
   Native stream behaviour and memory still require verification.

## Blocking findings

- Saved state takes precedence over any replacement seed. Freshness
  and provenance of deployed state have not been established. Export final successful GitHub
  producer state after writers are drained. Preserve its timestamps; do not make stale dates current.
- GitHub and the Cloudflare Durable Object do not share a writer lock. Their overlap cannot
  be made safe by the Cloudflare busy flag alone. Pause and drain GitHub before Cloudflare
  becomes the authoritative publisher, including manual and backfill publishing.
- Publication precedes ingestion. A rejected ingest can leave published objects visible
  while producer state remains old. The private checkpoint supports a bounded replay.
  A crash before the first durable record can still lose paid work. Native restart,
  R2 failure and external writer behaviour need verification.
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
| State | Shared Actions cache includes event files, seen/live/48h/archive/status, threads, gap-history cache and regional-backfill state | The R2 bundle omits two backfill-only files. See the source check below. |
| Photos | PIXABAY_KEY empty; reuse saved pool | Same policy, includes photo index/blocked state; image files are not published by the Container. Verify referenced website paths exist. |
| Connections | Current connection generator and authenticated push | Same scripts, bounded export and service-bound ingest. Project evidence/source staging requires explicit parity review. |
| Full articles | Separate successful-run publisher writes first-copy files into frontend Git | Trial then immutable published R2 objects. Partial successful object writes can remain after a failed run. |
| Listings | GitHub rebuilds frontend catalog, totals and Globe archive and deploys site | Versioned R2 index pointer written last. An exact static baseline match remains mandatory. Current Container path does not replace all Globe archive build behaviour. |
| Historical/backfill articles | publish-library.yml accepts successful backfill/outage artifacts | Separate transfer is required; switching news must not silently retire this publication path. |
| Azure | Automatic runs off; manually requested fallback may be on | New explicit default-off gate. Do not enable for automatic runs merely because secrets exist. |
| Alerts | Failed Actions runs and news-health report; live Worker remains separate | Cron failures and safe stage diagnostics. GitHub health monitor expects GitHub run history and needs a Cloudflare-aware replacement before retiring those runs. |
| Concurrency | news-production Actions group; separate publish-library group | Shared news DO for tiers/library/index; independent data DOs. No cross-system lock. |
| Failure | Actions failure and cache save ordering | Result/state saved only after required publication/ingest; latest then state are separate puts. The next news run first checks for a resumable paid result. See recovery below. |
| Bounds | GitHub checkout and file publication constraints | 32 MiB compressed, 128 MiB expanded bundle; 80 MiB all.json, 32 MiB other index files, 512 KiB pages and manifest; 400,000-byte news and 2 MiB connections live exports. Measure before cutover. |

## Ordered runbook

All commands below are instructions for a later owner-approved session. None of the hosted commands
were executed in this task. Run local commands from backend. Never place tokens in commands or files.

### Local preparation

1. Record backend and frontend commits with git rev-parse HEAD. Review this branch and the paired
   frontend reader contract. Run the pinned capacity rehearsal below before staging the final baseline.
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

   **Deploy the frontend first** with owner approval. Verify the Pages release includes the new
   library-index and site-stats Functions, the existing static fallback and the expected catalog
   fingerprint in static meta.json. The new reader accepts the old manifest. The old reader falls
   back even for today's 4,542 pages and cannot route page 10,000. Publishing first can leave
   fresh R2 articles absent from listings and counts. Keep writers drained, repeat step 2 against
   that exact frontend commit and rebuild the image. Compare the staged catalog_sha256 to the
   deployed static value before proceeding. Deploy the new Worker and its matching Container
   together in step 7. The Worker requires the Container's state size and checksum.

6. Securely upload the validated fresh bundle using the existing seed export/runbook procedure.
   Replacing a seed alone does not supersede existing trial/state.json.gz. Back up existing private
   state using approved private storage before an explicitly reviewed state replacement.
   Do not delete state casually or use old repository snapshots as a current seed.

### Deploy while preserving the working data timers

7. This step changes production and can incur Container/image costs. Only after owner approval,
   run this full override command from backend. Plain deploy and --keep-vars alone are insufficient
   because explicit false values in the committed configuration can overwrite deployed values:

    npx wrangler@4.159.0 deploy --config workers/news-trial/wrangler.toml --keep-vars --durable-objects-code-update-mode immediate --var TRIAL_ENABLED:true --var LIVE_INGEST_ENABLED:true --var DATA_PUBLICATION_ENABLED:true --var PUBLISH_LIBRARY_ENABLED:false --var AZURE_BACKUP_ENABLED:false --var ALLOW_STALE_NEWS_STATE:false --var SCHEDULED_JOBS:calendar,markets,fx,economy-history

   New settings do not reach the Durable Object at the same moment as the Worker. Propagation can lag,
   and by default a running object keeps its previous version for up to five minutes, then resets.
   /health answers from the Worker, so it can show new settings while the object still uses old ones.
   On 29 December 2026 a private run sent 14 seconds after a deploy got 409 "Live ingestion prerequisites
   missing" although /health showed live ingest off. That refusal comes before any Container or provider
   call. The object using older settings is the likely cause, not a proven one. The immediate mode above
   stops a running object from deferring, but still wait a few minutes before a manual run.
   Either mode can interrupt a news run in progress. Deploy only when no run is active, including rollback.

   Check the installed Wrangler version locally first in the approved session. Never issue an
   account command during the offline audit. Keep the existing bucket, bindings and Container image
   configuration. Verify authenticated health and actual data timer successes. Do not infer runtime
   configuration from wrangler.toml.
8. Publication and one priority/broad trial are separate owner-approved paid/production operations.
   Verify catalog capacity, matching baseline and the recovery checks below. Enable article publication with the same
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

## Stale news state

Before starting either news producer, the Container checks the later of
tiers.priority.last_success and tiers.broad.last_success in news-status.json.
Exactly 12 hours is accepted. Older state, future successes, missing success times
and malformed or timezone-free timestamps stop generation with stale_state.
The Worker returns HTTP 502 and the timer records a failed attempt at stage
stale_state. No producer or provider runs. Starting the Container can still cost
money. Upload time, last_run, ran_at and article dates cannot refresh the state.
Pending replay has its own two-hour limit and runs first. The four data jobs and
saved-library transfer do not use this guard.

Prefer a fresh successful cache export. Check pending work, drain writers, keep
a private backup and verify the actual state selected in this order under trial/
before a new run: state.json.gz, state.json, seed.json.gz, seed.json. Do not edit
timestamps or put a new seed behind a stale state and assume it will take effect.

Only with explicit owner approval for recovery, payment and publication, and
only for authentic older state with a valid success time, use this exception.

1. Complete steps 4 to 7, confirm no pending record and keep GitHub writers
   drained. Keep only the four data timers selected. Block other manual callers.
2. Use the full step 7 deploy command with PUBLISH_LIBRARY_ENABLED:true and
   ALLOW_STALE_NEWS_STATE:true. This changes production. Only authenticated
   manual news runs can use the variable. Timers cannot opt in and the public
   route ignores client-supplied override headers.
3. Issue a single authenticated POST /run?tier=priority as in step 8. This
   can spend money and publish. Verify the step 9 acknowledgements, original
   dates and a new successful state. The override does not bypass the producer's
   own success check or permit missing, malformed or future success times.
4. Even on failure, immediately repeat the same full deploy with
   ALLOW_STALE_NEWS_STATE:false. Verify the deployed variable is false, all four
   data timers are present and any pending record is accounted for. The flag
   does not reset itself. Do not enable news timers until freshness and the
   normal handoff gates pass. Use the rollback below if abandoning the switch.

## News recovery

Manual news, library, index and both timers must all target the same priority-trial
Durable Object. A concurrent request receives 409. Drain the former news-trial timer
instance before switching versions. This lock does not cover GitHub writers.

1. After validation, the Worker saves a gzip bundle under trial/pending/<run-id>/bundle
   and commits trial/pending/current.json last. The small private record holds the
   original tier, summary, finished_at, mode, attempts and size/SHA-256 of each part.
   A failed first write has one immediate storage-only retry. No record means no replay,
   even if orphan parts exist. A hard crash before that commit or sustained storage
   failure can still cost another generation. Never upload, publish or log these files.
2. Live export runs after this first commit. A second commit adds exact news,
   connections and optional compact library bytes. Interrupted exports rebuild from
   the original files, connections and project count using the same adapters. Keep the
   image pinned while work is pending. The resume Container denies all outbound access.
3. Before any new generation, either tier can resume the saved tier. Each replay
   increments attempts before loading the parts. Verify the original article IDs and
   dates, then the index pointer, then news and connections acknowledgements, then
   trial/latest.json.gz and trial/state.json.gz. Compact day sync stays best effort.
   Repeated immutable writes reuse completed articles and versions. Ingest can be
   repeated after a lost response. The live receiver handles duplicates and older feeds.
4. State stores a completion receipt and run ID as metadata with the same write.
   If clearing the record failed, the next request returns those acknowledgements and
   cleans up without another ingest. Successful cleanup removes the record first, then
   the parts. A cleanup interruption can leave ignored parts. Check storage retention.
5. A pending result must be less than two hours old and have fewer than three prior
   resume attempts. Expired, future, exhausted, damaged and mode-mismatched records
   move to trial/pending/aside/ with a fixed news_pending_* diagnostic. Keep their
   original run directories for diagnosis. The next eligible generation uses last
   good state. A resumed news 409 with the exact older-feed refusal is superseded.
   It is set aside immediately, with no state advancement or fresh generation in
   that invocation. A different 409 remains a failure. Never force an older feed.
6. Review operations/schedules/<timer>/last-attempt.json and last-success.json.
   For news, job identifies the timer, tier the actual work and resumed a replay.
   A successful replay requires all normal acknowledgements. It does not prove a
   fresh generation of the requested tier. Check for pending work before changing
   flags or replacing state. A private trial must never be promoted on a mode change.

Offline from backend, run the full commands in step 2. The pending tests use a fresh
object per restart, fake R2, saved data and local receiver functions. They inject
storage, export, article page, index, ingest and cleanup failures. They do not measure
real Container costs, external alert delivery or Cloudflare consistency.

## Rollback

Owner-approved production operation. Pause Cloudflare news first using the full deploy command in
step 7 with publication, Azure backup and stale override false, TRIAL/LIVE_INGEST/DATA_PUBLICATION true and
SCHEDULED_JOBS exactly calendar,markets,fx,economy-history. Verify no news run is still in flight
before resuming GitHub writers; otherwise there is a cross-system race.
Keep the newer reader during backend rollback. Only restore an older Pages release after
verifying a compatible pointer or a complete static fallback with the correct catalog.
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

## Catalog checks before deployment

| Bound | Previous | Current |
|---|---:|---:|
| Rows and published IDs, each | 100,000 | 250,000 |
| Pages at 24 rows per page | 4,167 | 10,417 |
| Page URL pattern | 4 digits | 5 digits, capped at 10,417 |
| all.json | 32 MiB | 80 MiB |
| Other index files including gzip state | 32 MiB | 32 MiB |
| Manifest | 256 KiB | 512 KiB |
| Individual page range | 512 KiB | 512 KiB |
| Expanded private index state | 128 MiB | 128 MiB |
| Staged baseline including projection and shards | 64 MiB | 112 MiB |

The runner's 32 MiB request limit covers even 250,000 quoted 80-character ASCII IDs
(20,750,009 bytes in compact JSON). News bundles retain their separate 32/128 MiB bounds.
The 10,000-article limit on one generation's full-article export is separate from listing
the entire published archive. R2 listings use up to 1,000 objects per request. A cold
rebuild also requests each missing canonical article. Verify runtime request budgets
and latency with the actual outstanding additions before handoff.

The Container encodes one page at a time and sends 64 KiB views. The Worker buffers the
bounded manifest and streams each version file and private gzip state through a
FixedLengthStream with the expected SHA-256 supplied to R2. The last byte waits for EOF.
A failed stream leaves the pointer in place. Completed files can be reused after a
size and checksum metadata check. The pointer changes last. The Pages Function passes
the full R2 body through and buffers only a requested page range. The stats adapter
retains a separate 64 KiB JSON parsing guard on meta.json. Browser source and both
generated copies have no four-digit page or catalog byte cap. Static fallback still
uses split all-N.json files. Filtered R2 search parses the whole catalog in the browser.

Run from backend with both local checkouts and the pinned frontend commit available.
The test uses the committed pre-change Pages reader from Git and the new local reader.
It builds both sizes with the original projection and saved ticker shards, passes all
29 files through a fake R2 checksum sink, repeats the publication and verifies every
page against saved rows. The larger case repeats those rows in private state, changing
only IDs to synthetic-capacity-test-1-* in the test. Never upload test outputs.

~~~text
python tools/cloudflare/stage_library_index.py ../frontend --commit 6a27f6e8c3f76441b66c622293a103ee9f5fd8c8
node --test tests/catalog-capacity.test.mjs
~~~

| Offline case | Rows | Pages | all.json bytes | Manifest bytes |
|---|---:|---:|---:|---:|
| Saved | 108,990 | 4,542 | 28,281,609 | 74,246 |
| Double | 217,980 | 9,083 | 59,396,957 | 146,919 |

The double case leaves 32,020 rows and 24,489,123 catalog bytes. At this density the
row cap comes first. Larger rows, ticker shards, state or memory can bind earlier.
Rehearse again if the catalog changes. Native Workers backpressure, R2 rejection,
browser memory and Container peak memory are unproven by the fake store.

### Reviewer Docker checks

From backend, stage both sets of files as above and in step 2. Use a cached base image.
These PowerShell commands run only the offline fixture and preflight, without credentials.
The image contains the staged real catalog. The test script is supplied on stdin.

~~~powershell
docker build --network none --pull=false -f workers/news-trial/Dockerfile -t investedia-news-trial-check .
docker run --rm --network none --read-only --memory 1g --memory-swap 1g investedia-news-trial-check python workers/news-trial/runner.py --preflight
Get-Content -Raw tests/catalog_fixture.py | docker run --rm -i --network none --read-only --memory 1g --memory-swap 1g investedia-news-trial-check python - 1
Get-Content -Raw tests/catalog_fixture.py | docker run --rm -i --network none --read-only --memory 1g --memory-swap 1g investedia-news-trial-check python - 2
~~~

Require zero exits and matching rows, pages and catalog bytes. Record peak_rss_KiB
for each process, including fixture preparation, against 1,048,576 KiB. Stop on OOM,
insufficient margin or a mismatch. Restage the final reviewed commit before release.

### Backfill state check

A search for both filenames in workflow and application code found only workflow
cache paths and backfill tools. tools/regional-backfill.py reads and writes
news-gap-history-cache.json and regional-backfill-state.json. tools/gdelt-backfill.py
also reads the gap history. Neither update_globe_news.py nor news_core.py references
either file. Priority and broad generation therefore leave both out of STATE_NAMES.
Retain the GitHub backfill cache for its separate jobs.

~~~text
rg -n "news-gap-history-cache|regional-backfill-state" .github/workflows tools update_globe_news.py news_core.py -g "*.yml" -g "*.py"
~~~

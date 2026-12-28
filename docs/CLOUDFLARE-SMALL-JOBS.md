# Small scheduled jobs

Local decisions only. All times are UTC. Each row cites its repository's
.github/workflows file and the code it invokes. F means frontend and B means backend.
No live switches, account limits, costs or run histories were queried. The minute
figures are **guesses** for private Linux runners over 30 days, assuming one billed
minute per short invocation unless shown otherwise. They exclude manual starts,
downstream workflows, cancellations, included minutes and any monetary conversion.

| Workflow and UTC schedule | Task, writes and readers | Credentials and cost | Decision and reason |
|---|---|---|---|
| F hist-data.yml, 22:07 weekdays | scripts/update_hist.py refreshes existing daily and weekly charts from Yahoo. Commits assets/hist and docs mirror. assets/js/price-chart.js and mock.js request those files. | GitHub contents write via checkout. No AI or source key. Container, R2 and Pages usage after handoff. | **MOVE**. Bounded chart set with static fallback and a version pointer. |
| B news-prices.yml, :17 every even hour | update_news_prices.py uses site news, market universe, pending ledger symbols and previous quotes. Pushes assets/globe/news-prices.json and docs mirror for F assets/js/markets-heat.js and price-rail.js. | FRONTEND_PUSH_TOKEN and LIBRARY_PUBLISH_ENABLED switch. Yahoo and public FRED CSV, no AI. Container, service and storage usage after handoff. | **MOVE**. Single snapshot with live news and published market inputs. Require verified source coverage before handoff. |
| B thin-recent.yml, 01:20, 07:20, 13:20, 19:20 | tools/news_lock.py and gh dispatch regional-backfill.yml and gdelt-backfill.yml for two days. Child jobs write artifacts, caches, library and gap history. workers/live/v1/news.js merges history for API readers. | Built-in Actions write token. Children use GEMINI_API_KEY, WORKER_URL and NEWS_INGEST_TOKEN. Requested caps of 10 plus 15 model calls per start. | **KEEP**. Separate thin-region discovery and shared GitHub queue coordination remain. About 120 to 720 min/month for dispatch alone assuming 1 to 6 min including the five-minute wait. |
| B gdelt-save-sweeper.yml, :07, :27, :47 hourly on main | Looks back six days for successful generation with cancelled ingest. Requests one failed-job rerun. gdelt-backfill.yml downloads artifacts and saves ingestion results for backfill readers. | Built-in Actions write token. No model in sweeper. Reruns consume separate minutes and use child credentials. | **KEEP**. Depends on GitHub job conclusions and artifacts. News checkpoints do not recover GDELT saves. About 2,160 min/month. Revisit this cadence first. |
| B country-basics.yml, Monday 04:43 on main if COUNTRY_BASICS_ENABLED | Tests then tools/coverage/country_basics.py --fetch. Uploads data/country-basics.json as a 14-day review artifact for operators. tools/coverage/audit.py reads the repository copy. No automatic publication. | Checkout read token, World Bank reads and artifact storage. No AI. | **KEEP**. runner.py already supports private review runs, but a public snapshot would bypass review and R2 does not deliver the GitHub review artifact. About 4 to 5 min/month when enabled, zero scheduled runner minutes when skipped. |
| B news-health-report.yml, 06:23 daily | tools/news_health_report.py checks workflow history, API, site, archive and search, writes the Actions summary and fails for operator notification. | Built-in GITHUB_TOKEN, read requests and runner only. No AI. | **KEEP**. Independent end-to-end checks extend beyond Worker success. About 30 min/month. Adapt ROBOTS and gather to Worker monitoring before retiring producer workflows. Verify private frontend run visibility. |
| F news-fallback.yml, :17 every six hours | scripts/update_news_fallback.py reads /v1/news and recent connections. Commits news-live, news-48h and connections JSON plus docs copies on main. assets/js/home-news.js, news-board.js and connections-source.js use static copies. | Checkout contents write token. Public reads, no AI. | **KEEP**. The cutover writes live API and library objects, not these outage files. Replacing the independent copy requires a separate fallback and deployment design. About 120 min/month. |

No listed job becomes redundant solely because priority and broad switch. In
particular, coordinate backfill cache writers and publication separately under
CLOUDFLARE-NEWS-CUTOVER.md. KEEP does not authorize concurrent writers.

## Schedule and handoff

The news-trial Worker starts with six registered cron expressions for four data
jobs and two news tiers. The proposed two additions bring it to eight. Count
expressions, not firings. Check the actual account quota and available trigger
slots before deployment. No new Worker or extra polling trigger is needed.
The repository defaults SCHEDULED_JOBS to off. Never deploy the default flags
over the active Worker. Preserve the exact existing allowlist and flags, including
calendar,markets,fx,economy-history. Keep both new selections absent until approved.

For each move, first deploy the Pages reader with ARTICLE_STORE and verify the
original static response without an object. Stage reviewed inputs, verify image
preflight, provision the isolated gzip seed and verify a manual run and website
readback before adding the job to SCHEDULED_JOBS. Require TRIAL_ENABLED and
DATA_PUBLICATION_ENABLED for scheduled publication. Verify the actual timer,
operations/schedules/<job>/last-success.json, dated output and static fallback.
Only then set the matching GitHub variable to true. Missing or false leaves
the legacy schedule in place. Manual dispatch retains existing guards.
For rollback restore GitHub scheduling, remove just the affected selection,
and restore the previous Pages reader if necessary. Disabling a timer alone
does not remove an R2 object. Verify the next GitHub refresh and deployment.
All hosted steps require separate approval and can incur costs. Verify source
permissions and licence profile before serving any new data.

## hist-data

Run from backend, with a reviewed frontend HEAD. Commands prepare only local
inputs. The pinned revision 6a27f6e8 supplies the chart script and symbol map.
Its update_markets, economy_history, fx_ecb and registry Git blobs match the
previous 24021197 pin. Rebuild the image with the expanded allowlist.

~~~text
python tools/cloudflare/stage_frontend.py ../frontend
python tools/cloudflare/small_job_seed.py ../frontend hist-data
python workers/news-trial/runner.py --preflight
~~~

After approval upload .local/hist-data-seed.json.gz privately to
trial/hist-data/seed.json.gz. Existing state takes precedence. Manual selector
POST /run?job=hist-data uses hist-data-trial. Select hist-data for 07 minutes
past 22 UTC Monday to Friday. Set CLOUDFLARE_HIST_DATA_ENABLED in frontend
only after verification. The timer and manual refresh use the same generator.

At the reviewed revision 258 files include 15 FRED histories and one Yahoo
chart (TASI) with only one bar per series. These 16 stay static. The pinned
242-symbol Yahoo set must be complete. Re-review its digest in runner.py
and snapshot-publication.mjs before changing the set. update_hist.py counts
already-current assets toward its half-universe minimum. Failed symbols keep
their previous bars. Require at least one advance, no daily/weekly regressions,
and changed series within four daily and ten weekly days. An unchanged holiday
run fails closed. Check failure rates and the 900-second timeout in isolation.

The Worker writes a bounded 12 MiB pack (64 KiB per chart) under
published/data/hist-data/<sha256>, then current.json last. The Pages Function
reads only the requested range at /assets/hist/<symbol>.json. Verify timestamp,
SHA-256, HEAD and rollback to static, including held files from
tools/licensing/apply_profile.py. Budget for retained packs and review cleanup
without deleting the active version. A partial write cannot switch the pointer.

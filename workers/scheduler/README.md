# Investedia news scheduler (Cloudflare)

Asks GitHub to start the two news robots on time, never twice, and checks that the articles reach **News, Library and Globe**.
It is a separate Worker (`investedia-scheduler`) so it can never affect the live price Worker. It adds no subscription:
it uses the Workers plan, one Durable Object and the Brevo account already in use.

**Status: prepared, not deployed.** It ships switched off and in observe-only mode. Nothing here changes GitHub's own timers.

## Why it exists

GitHub starts timed workflows late and drops many of them (priority news: about 40% of requested starts in November, 13–19% since 1 December,
with starts 15–140 minutes late; the same at every minute offset tried). The robots themselves run fine. The scheduler asks GitHub to start a robot
the moment it is overdue, through the same "Run workflow" request that works instantly by hand.

## How it behaves

Every 5 minutes, for **priority** (target every 30 min) and **broad** (every 2 h):

1. Read GitHub's run history for that robot. This is the single record shared by GitHub's timer, the scheduler and manual runs.
2. If a run is queued or running: wait. If the newest finished run is younger than the interval (minus 2 min): wait.
3. Otherwise start **one** run (`workflow_dispatch` on `main`). If it was missed for hours, that is **one** catch-up, not a replay of every missed slot.
4. At most one start per pass, so two waiting runs can never cancel each other in GitHub's `news-production` group.

| Safeguard | How |
| --- | --- |
| No duplicates across GitHub and Cloudflare | (a) the scheduler only starts when GitHub's history shows nothing recent; (b) the dispatched attempt is written to the Durable Object *before* the call; (c) both news workflows now begin with a guard job (`tools/news_run_guard.py`): a run that finds an earlier run already covering its slot cancels itself. The earliest run always proceeds. Fails open on any error |
| Bounded retries | max 2 start attempts per need (4+ min apart; an accepted start with no run after 10 min counts as failed); a refused request (401/403/404/422) is not retried; a new round only after a full interval; hard cap 60/day priority, 14/day broad; failed robot runs are **not** retried faster than normal |
| Recovery from missed runs | the "overdue" rule above; also survives the scheduler itself being down (GitHub's own timers stay on as backup) |
| Alerts | email (Brevo) after 2 consecutive passes; max 1 mail per condition per 6 h, 8 per day, one "resolved" mail. Conditions: robot stale (priority >90 min, broad >4 h), 3 failed runs in a row, cannot start robot, queue stuck >1 h, daily cap, robot switched off, token rejected / expiring in 14 days, News feed stale, GitHub unreadable, articles missing in Globe/Library, history archive >6 h behind |
| No Azure | the scheduler holds no Azure credentials and sends `azure_fallback: off` on every start. The workflows now turn the Azure backup writer **off** for every automatic run (GitHub's timer and Cloudflare) unless someone selects `on` on a manual run. **GitHub's own timer runs also have it off** (owner, 10 Dec). Only a person choosing `azure_fallback = on` on a manual run turns it on. Azure historical article generation is a separate workstream and is not affected |
| Least privilege | one fine-grained token, **one repository** (investedia-backend), permission **Actions: read and write** only. It cannot read code or secrets and cannot change files |
| Verification | when new articles appear in the live feed (`api.investedia.com/v1/news`), each is checked in the live Globe feed (`/v1/globe`, within 15 min) and the Library (`/assets/globe/library/<id>.json`, within 60 min). A pattern of misses alerts (one miss in a large batch is tolerated). The history archive end time is compared with the newest article (alert at 6 h) |

## Turn-on order

### Path A: GitHub only (preferred; the owner's only task is the token)

1. **Owner: create the GitHub token** (about 3 minutes, on github.com while signed in as the repository owner). Settings → Developer settings → Personal access tokens → *Fine-grained tokens* → Generate new token.
   * Token name: `investedia-cloudflare-scheduler`
   * Resource owner: the account that owns `investedia-backend`
   * Expiration: **90 days** (approved). The Worker emails you 14 days before (once Brevo is set); also put the date in your calendar.
   * Repository access: **Only select repositories** → `investedia-backend`. Nothing else.
   * Repository permissions: **Actions → Read and write**. Leave every other permission at *No access* (Metadata: Read-only is added automatically).
   * Click *Generate token*. GitHub shows it **once**. Do not paste it into chat, email, a document, a screenshot or a commit.
2. **Owner: save it as one GitHub secret** (about 1 minute): github.com/investedia/investedia-backend → Settings → Secrets and variables → Actions → *New repository secret*. Name `SCHEDULER_DISPATCH_TOKEN`, value: the token. Save, then close the token page.
3. **After owner approval, anyone with write access deploys observe-only**: Actions → *Deploy news scheduler* → Run workflow on `main`, mode `observe`, confirm `DEPLOY-SCHEDULER`.
   The workflow (`.github/workflows/scheduler-deploy.yml`) runs the scheduler tests, deploys switched off (this first deploy creates the Worker and its
   Durable Object, migration `v1`), stores the Worker secrets from GitHub secrets through stdin (never printed), then redeploys with
   `SCHEDULER_ENABLED=true`, `DISPATCH_ENABLED=false`. The committed `wrangler.toml` stays switched off; the mode is passed with `--var`.
   It never changes the repository variables `CLOUDFLARE_PRIORITY_NEWS_ENABLED` / `CLOUDFLARE_BROAD_NEWS_ENABLED`, so GitHub's timers stay on as backup.
   Observe for about 24 h: Cloudflare → Workers → investedia-scheduler → Logs shows `would-dispatch`; it starts nothing.
4. **Go live (separate owner approval)**: same workflow, mode `live`, confirm `GO-LIVE-SCHEDULER` (the plain `DEPLOY-SCHEDULER` is refused for live).
   Expected within 10 minutes: both robots start (they are overdue), then priority about every 30 min and broad about every 2 h. Run titles in
   GitHub Actions: *"Priority news (Cloudflare scheduler, slot …)"*.
5. **Confirm**: the first run that adds articles shows them in News, Globe and Library; `/status` → `news.lastVerified`.

Optional GitHub secrets the same workflow copies into the Worker when they exist (each is left unchanged when absent; all are secrets because
this repository is public):

| GitHub secret | Worker secret | Purpose |
| --- | --- | --- |
| `SCHEDULER_STATUS_TOKEN` | `STATUS_TOKEN` | a long random string; enables `GET /status`, which the workflow then reads back (non-secret fields only) |
| `SCHEDULER_BREVO_API_KEY` | `BREVO_API_KEY` | the Brevo key the live Worker already uses (there is no Brevo secret in GitHub today) |
| `SCHEDULER_BREVO_SENDER` | `BREVO_SENDER_EMAIL` | a sender already verified in Brevo |
| `SCHEDULER_ALERT_EMAIL` | `ALERT_EMAIL_TO` | where alerts go; without it alerts are only written to the Worker log |

**Cloudflare permission the deploy needs.** The workflow reuses `CLOUDFLARE_API_TOKEN` / `CLOUDFLARE_ACCOUNT_ID` (as `deploy-worker.yml`). That token
needs **Account → Workers Scripts: Edit** on the account, which covers creating a new Worker, its Durable Object class and migration, its cron
trigger, the workers.dev route and its secrets. A token scoped to one existing Worker only (the per-Worker "API token for external CI/CD") cannot
create `investedia-scheduler`: the first deploy then fails with an authentication error (code 10000) and nothing is deployed. Fix either by giving
the token that permission in Cloudflare → My Profile → API Tokens, or use Path B once.

### Path B: Windows fallback (only if Path A fails on Cloudflare permission)

From the investedia-backend checkout on a Windows PC with Git and Node.js LTS:
`powershell -ExecutionPolicy Bypass -File workers\scheduler\install-windows.ps1`
It pulls `main`, runs `npx wrangler@4.159.0 login` in the browser, deploys switched off, asks for each secret at a hidden prompt (only
`GITHUB_DISPATCH_TOKEN` is required) and deploys observe-only. It never turns on live. `-Off` switches the scheduler off again.

### Manual commands (any OS, equivalent to Path B)

From `workers/scheduler` after `git pull` of `main`:
```
npx wrangler@4.159.0 deploy --var SCHEDULER_ENABLED:false --var DISPATCH_ENABLED:false   # creates Worker + Durable Object
npx wrangler@4.159.0 secret put GITHUB_DISPATCH_TOKEN   # paste at the prompt; also optional STATUS_TOKEN, BREVO_API_KEY, BREVO_SENDER_EMAIL, ALERT_EMAIL_TO
npx wrangler@4.159.0 deploy --var SCHEDULER_ENABLED:true --var DISPATCH_ENABLED:false    # observe-only
npx wrangler@4.159.0 deploy --var SCHEDULER_ENABLED:true --var DISPATCH_ENABLED:true     # live, owner-approved only
```
A plain `npx wrangler deploy` without `--var` returns to the committed defaults: switched off.

If you ever lose or expose the token: delete it under GitHub → Developer settings, create a new one, update the GitHub secret and re-run the workflow
in the current mode (or re-run `secret put GITHUB_DISPATCH_TOKEN`).

The backend change (guard job + inputs) must be merged **before** observe/live, so Cloudflare-started runs are deduplicated and Azure-free (it is).

## Rollback (any time, in this order of speed)

* **Instant pause**: run *Deploy news scheduler* with mode `observe` (or `off`), confirm `DEPLOY-SCHEDULER`; or set `DISPATCH_ENABLED = "false"` in the Cloudflare dashboard (Workers → investedia-scheduler → Settings → Variables). GitHub's own timers were never turned off.
* **Full stop**: run the workflow with mode `off` (needs no GitHub token), or `install-windows.ps1 -Off`, or delete the cron in Settings → Triggers, or `npx wrangler delete`.
* **Token compromise**: delete the token in GitHub (Settings → Developer settings). The scheduler then reports "token rejected" and does nothing else.
* **Code**: revert the backend PR; the workflows return to their previous form (the inputs and guard job disappear; GitHub timers unchanged).

## Things to know

* **Treat the GitHub token as a secret that can spend money.** Whoever holds it can start a robot with `azure_fallback=on` (metered Azure) or cancel runs. It cannot read code or secrets. Delete it in GitHub to revoke instantly.
* **Observe-only still emails alerts** if Brevo is configured. Leave `ALERT_EMAIL_TO` empty until you want mail.
* **Azure is off for every automatic run and defaults to off for manual runs** (choose `on` in the form to allow one).

## Not covered / limits

* If GitHub suspends the account or Actions again, no outside scheduler can run the robots. Check GitHub → Settings → Billing and any GitHub email about restrictions.
* If Cloudflare Cron itself stops, GitHub's backup timers still run (at their usual reduced rate); the independent freshness monitor in docs #94 (`reliability/activation`) is the watcher for that case.
* This does not replace the robots: generation still happens in GitHub Actions with the existing keys.

## Production monitoring (live since 21 Dec 2026)

Three layers, none of them paid:

1. **The Worker's own alerts** (email via Brevo, see the secrets table above): stale robot, three failures in a row, cannot start a robot, queue stuck,
   daily cap, robot switched off, token rejected or expiring, News feed stale, Globe/Library missing, history archive behind. Deduplicated (2 passes to
   confirm, 6 h cooldown, 8 mails a day, one "resolved" mail).
2. **A daily health report** (`.github/workflows/news-health-report.yml`, `tools/news_health_report.py`): read-only, no secrets. It also judges what the
   Worker does not: library-publish and site-deploy failures, article volume against the 28-day median, empty stretches, repeated headlines, and
   whether the newest 30 articles are in News, Globe, Library **and Search**. The run page shows OK / AMBER / RED; a RED run fails, and GitHub sends its
   normal "workflow failed" email. GitHub's own timer can run late or be dropped, so a quiet day is not proof; run it by hand any time
   (Actions > News health report > Run workflow) or `python3 tools/news_health_report.py` anywhere.
3. **`GET /status`** (needs `SCHEDULER_STATUS_TOKEN`): last pass, token expiry, last verified articles, active alerts. Printed in the deploy run summary.

**Brevo alert mail, one-time setup.** In Brevo: Senders, Domains & Dedicated IPs > Senders > add the "from" address and click the confirmation link
it sends; SMTP & API > API Keys > Generate a new API key. In GitHub (Settings > Secrets and variables > Actions) save `SCHEDULER_BREVO_API_KEY`,
`SCHEDULER_BREVO_SENDER`, `SCHEDULER_ALERT_EMAIL` (and `SCHEDULER_STATUS_TOKEN`, any long random string). Then run **Deploy news scheduler** again
with the mode that is live now (confirm `GO-LIVE-SCHEDULER` for `live`); it stores the secrets and changes nothing else. At most 8 mails a day, far
inside Brevo's free daily allowance (check the figure on Brevo's pricing page).

**Cost.** Cloudflare: 288 cron passes a day (about 8,700 a month) and a few Durable Object requests per pass: inside the Workers free allowance
(100,000 requests a day) and far inside the paid plan's 10 million a month. GitHub Actions: both repositories are public, so standard runners are free;
measured 6.7 runner-hours in the first 49 h (about 100 h a month) for backend runs plus about 1.8 h a day of site deploys. No new subscription.

**Cloudflare token note (21 Dec 2026).** A token with only Account > Workers Scripts: Edit was refused ("No access to the specified resource") when
creating the new Worker; the "Edit Cloudflare Workers" template (account plus zone resources) worked. Prefer narrowing it later, and keep Pages
deploys on the frontend repository's own separate token.

## Tests

`node --test workers/scheduler/*.test.mjs` (26 simulations: a full day with GitHub starting nothing; 3-hour outage → one catch-up; late GitHub run; queued runs; failed/refused/ghost dispatches; switched-off robot; daily cap; Azure never on; alerts; Globe/Library/archive verification; client calls) and `tests/test_news_run_guard.py`; the deploy workflow and Windows installer by `tests/test_scheduler_deploy_workflow.py`.

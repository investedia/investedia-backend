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
| No Azure | the scheduler holds no Azure credentials and sends `azure_fallback: off` on every start. The workflows now turn the Azure backup writer **off** for manual and Cloudflare-started runs unless someone selects `on`. GitHub's own timer runs keep it exactly as approved on 24 Nov (see the owner decision in the review notes) |
| Least privilege | one fine-grained token, **one repository** (investedia-backend), permission **Actions: read and write** only. It cannot read code or secrets and cannot change files |
| Verification | when new articles appear in the live feed (`api.investedia.com/v1/news`), each is checked in the live Globe feed (`/v1/globe`, within 15 min) and the Library (`/assets/globe/library/<id>.json`, within 60 min). A pattern of misses alerts (one miss in a large batch is tolerated). The history archive end time is compared with the newest article (alert at 6 h) |

## Turn-on order (each step needs the owner)

Run from `workers/scheduler` on your computer after `git pull` of the approved `main`.

1. **Create the GitHub token** (about 3 minutes). GitHub → profile photo → Settings → Developer settings → Personal access tokens → *Fine-grained tokens* → Generate new token.
   * Name: `investedia-cloudflare-scheduler`
   * Resource owner: the account that owns `investedia-backend`
   * Expiration: **90 days** (the Worker emails you 14 days before; set a calendar reminder too)
   * Repository access: **Only select repositories** → `investedia-backend` (nothing else)
   * Repository permissions: **Actions → Read and write**. Leave everything else at *No access* (Metadata: Read-only is added automatically)
   * Generate, copy it once. Never paste it into chat, a file or a commit.
2. **Deploy switched off**: `npx wrangler@4.159.0 deploy` (creates the Worker and its Durable Object; both flags are `"false"`).
3. **Save the secrets** (each command prompts; paste the value at the prompt):
   ```
   npx wrangler@4.159.0 secret put GITHUB_DISPATCH_TOKEN
   npx wrangler@4.159.0 secret put BREVO_API_KEY        # the same Brevo key the live Worker uses
   npx wrangler@4.159.0 secret put STATUS_TOKEN         # optional: any long random string, enables /status
   ```
   In `wrangler.toml` set `ALERT_EMAIL_TO` and `BREVO_SENDER_EMAIL` (a sender already verified in Brevo).
4. **Observe-only** (24 h): set `SCHEDULER_ENABLED = "true"`, keep `DISPATCH_ENABLED = "false"`, deploy. It reads GitHub and the site, sends alerts, and logs `would-dispatch`; it starts nothing. Check Cloudflare → Workers → investedia-scheduler → Logs, and `GET /status` with `Authorization: Bearer <STATUS_TOKEN>`.
5. **Go live**: set `DISPATCH_ENABLED = "true"`, deploy. Expected within 10 minutes: both robots start (they are overdue), then priority about every 30 min and broad about every 2 h. Check the run titles in GitHub Actions: *"Priority news (Cloudflare scheduler, slot …)"*.
6. **Confirm**: the first run that adds articles shows them in News, Globe and Library; `/status` → `news.lastVerified`.

The backend change (guard job + inputs) must be merged **before** step 4, so Cloudflare-started runs are deduplicated and Azure-free.

## Rollback (any time, in this order of speed)

* **Instant pause**: set `DISPATCH_ENABLED = "false"` and deploy (or in the Cloudflare dashboard: Workers → investedia-scheduler → Settings → Variables). GitHub's own timers were never turned off.
* **Full stop**: set `SCHEDULER_ENABLED = "false"`, or delete the cron in Settings → Triggers, or `npx wrangler delete`.
* **Token compromise**: delete the token in GitHub (Settings → Developer settings). The scheduler then reports "token rejected" and does nothing else.
* **Code**: revert the backend PR; the workflows return to their previous form (the inputs and guard job disappear; GitHub timers unchanged).

## Things to know

* **Treat the GitHub token as a secret that can spend money.** Whoever holds it can start a robot with `azure_fallback=on` (metered Azure) or cancel runs. It cannot read code or secrets. Delete it in GitHub to revoke instantly.
* **Observe-only still emails alerts** if Brevo is configured. Leave `ALERT_EMAIL_TO` empty until you want mail.
* **Manual runs from the Actions page now default to Azure off** (choose `on` in the form to allow it). GitHub's own timer runs are unchanged.

## Not covered / limits

* If GitHub suspends the account or Actions again, no outside scheduler can run the robots. Check GitHub → Settings → Billing and any GitHub email about restrictions.
* If Cloudflare Cron itself stops, GitHub's backup timers still run (at their usual reduced rate); the independent freshness monitor in docs #94 (`reliability/activation`) is the watcher for that case.
* This does not replace the robots: generation still happens in GitHub Actions with the existing keys.

## Tests

`node --test workers/scheduler/*.test.mjs` (26 simulations: a full day with GitHub starting nothing; 3-hour outage → one catch-up; late GitHub run; queued runs; failed/refused/ghost dispatches; switched-off robot; daily cap; Azure never on; alerts; Globe/Library/archive verification; client calls) and `tests/test_news_run_guard.py`.

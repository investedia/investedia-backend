// Pure decision logic for the news scheduler. No network, no clock, no storage: everything is passed in,
// so every rule below is covered by workers/scheduler/scheduler.test.mjs.
export const MIN = 60e3, HOUR = 60 * MIN;

// intervalMin: how often the robot should start. dueAfterMin: a little under that, because the Worker looks every 5 minutes.
// guardWindowMin: the GitHub-side duplicate guard (tools/news_run_guard.py) uses the same numbers; it must stay below dueAfterMin.
export const JOBS = {
  priority: { key: 'priority', label: 'Priority news', workflow: 'priority-news.yml', intervalMin: 30, dueAfterMin: 28, guardWindowMin: 25, runTimeoutMin: 10, staleAfterMin: 90, maxPerDay: 60 },
  broad: { key: 'broad', label: 'Broad news', workflow: 'broad-news.yml', intervalMin: 120, dueAfterMin: 118, guardWindowMin: 115, runTimeoutMin: 25, staleAfterMin: 240, maxPerDay: 14 }
};
export const LIMITS = {
  maxAttempts: 2,        // dispatch calls per outstanding need, then stop and alert
  ghostMin: 10,          // an accepted dispatch that shows no run after this long counts as a failed attempt
  retryGapMin: 4,        // minimum gap after a failed dispatch call
  queueStuckMin: 60,     // a run waiting this long is a GitHub-side problem, not something to pile onto
  pauseMin: 360,         // stand down this long when GitHub says the robot is switched off
  feedCheckMin: 10, archiveCheckMin: 30,
  globeDeadlineMin: 15, libraryDeadlineMin: 60, archiveLagHours: 6,
  maxPending: 60, libraryFetchesPerTick: 20, seenIds: 250,
  tokenWarnDays: 14, alertCooldownHours: 6, alertsPerDay: 8, confirmTicks: 2
};

const ts = value => Date.parse(value);
const QUEUED = new Set(['queued', 'waiting', 'pending', 'requested']);
// A run counts toward "the robot ran" only when it finished doing real work. Skipped (switched off) and cancelled
// (the duplicate guard, or a replaced pending run) never reset the clock.
export const finished = run => run.status === 'completed' && ['success', 'failure', 'timed_out'].includes(run.conclusion);

export function decide(job, { now, runs, otherRuns = [], jobState }) {
  const out = (action, reason, extra = {}) => ({ action, reason, ledger: extra.ledger === undefined ? jobState.ledger || null : extra.ledger, ...extra });
  if (jobState.pausedUntil && now < jobState.pausedUntil) return out('wait', 'paused');
  const queued = [...runs, ...otherRuns].filter(r => QUEUED.has(r.status));
  // Never dispatch behind a waiting run: GitHub cancels the older waiting run when a newer one joins the same group.
  if (queued.some(r => now - ts(r.created_at) > LIMITS.queueStuckMin * MIN)) return out('blocked', 'queue-stuck');
  if (queued.length) return out('wait', 'run-queued');
  const staleAfter = (job.runTimeoutMin + 10) * MIN;
  if (runs.some(r => r.status === 'in_progress' && now - ts(r.created_at) < staleAfter)) return out('wait', 'run-in-progress');

  const done = runs.filter(finished);
  const newestAt = done.length ? Math.max(...done.map(r => ts(r.created_at))) : -Infinity;
  let ledger = jobState.ledger || null;
  if (ledger && ledger.lastResult === 'accepted' && newestAt < ledger.lastAttemptAt - MIN
      && runs.some(r => r.status === 'completed' && r.conclusion === 'skipped' && r.event === 'workflow_dispatch' && ts(r.created_at) >= ledger.lastAttemptAt - MIN)) // only OUR kind of run: GitHub's own timer runs are skipped by design when a handoff variable is set
    return { action: 'pause', reason: 'gated-off', ledger: null, pausedUntil: now + LIMITS.pauseMin * MIN };
  if (ledger && newestAt >= ledger.lastAttemptAt - MIN) ledger = null; // the dispatch worked: a new run exists
  if (now - newestAt < job.dueAfterMin * MIN) return out('wait', 'fresh', { ledger });

  if (ledger) {
    const since = now - ledger.lastAttemptAt;
    if (ledger.attempts >= LIMITS.maxAttempts || ledger.lastResult === 'rejected') {
      if (since < job.intervalMin * MIN) return out('blocked', ledger.lastResult === 'rejected' ? 'dispatch-rejected' : 'attempts-exhausted', { ledger });
      ledger = null; // bounded: one new round per interval at most
    } else if (since < (ledger.lastResult === 'accepted' ? LIMITS.ghostMin : LIMITS.retryGapMin) * MIN) return out('wait', 'awaiting-run', { ledger });
  }
  if ((jobState.dispatchedToday || 0) >= job.maxPerDay) return out('blocked', 'daily-cap', { ledger });
  return { action: 'dispatch', reason: Number.isFinite(newestAt) ? 'overdue' : 'no-runs', attempt: (ledger?.attempts || 0) + 1, ledger };
}

// GitHub gives a dispatch call a plain HTTP status. Network trouble and 5xx/429 may pass; any other 4xx will not.
export const classifyDispatch = status => status === 204 ? 'accepted' : (status === 0 || status >= 500 || status === 429 ? 'transient' : 'rejected');

// The inputs sent with every dispatch. Azure is never switched on from here (owner rule: no unapproved metered fallback).
export function dispatchInputs(job, now) {
  const slot = new Date(Math.floor(now / (job.intervalMin * MIN)) * job.intervalMin * MIN).toISOString().slice(0, 16) + 'Z';
  return { source: 'cloudflare', slot, azure_fallback: 'off' };
}

// ---- alerts -------------------------------------------------------------------------------------------------------
// Each condition yields {key, level, subject, body}. policy.confirm = ticks it must persist before the first mail.
export function healthAlerts({ now, jobs, news, token, runsByJob }) {
  const list = [];
  const add = (key, subject, body, confirm = LIMITS.confirmTicks) => list.push({ key, subject, body, confirm });
  for (const job of Object.values(JOBS)) {
    const r = jobs[job.key] || {}, runs = runsByJob[job.key];
    if (!runs) { add(`github-unreadable:${job.key}`, `Scheduler cannot read ${job.label} runs`, 'GitHub did not answer the run-history request. If this keeps happening the token may be wrong or expired.'); continue; }
    const ok = runs.filter(x => x.status === 'completed' && x.conclusion === 'success');
    const last = ok.length ? Math.max(...ok.map(x => ts(x.created_at))) : null;
    if (last === null || now - last > job.staleAfterMin * MIN)
      add(`stale:${job.key}`, `${job.label} robot has not succeeded for over ${job.staleAfterMin >= 120 ? job.staleAfterMin / 60 + ' hours' : job.staleAfterMin + ' minutes'}`, `The last successful ${job.label} run was ${last === null ? 'not found in recent history' : new Date(last).toISOString()}. The scheduler ${r.lastAction === 'dispatch' ? 'has been asking GitHub to start it' : r.lastAction === 'would-dispatch' ? 'is in observe-only mode, so it is reporting but not starting it' : 'is not currently able to start it (see other alerts)'}.`);
    const recent = runs.filter(finished).sort((a, b) => ts(b.created_at) - ts(a.created_at)).slice(0, 3);
    if (recent.length === 3 && recent.every(x => x.conclusion !== 'success'))
      add(`failing:${job.key}`, `${job.label} robot failed its last 3 runs`, 'The runs start but fail (for example a model outage). Open the failed run in GitHub Actions for the step that failed. The scheduler does not retry failed runs faster than normal.');
    if (r.block === 'attempts-exhausted' || r.block === 'dispatch-rejected')
      add(`dispatch:${job.key}`, `Scheduler could not start the ${job.label} robot`, `GitHub refused or did not act on the request (${r.lastDispatchStatus ?? 'no answer'}). A 401/403/404/422 usually means the token is wrong, expired, or lacks "Actions: read and write" on the backend repository.`, r.block === 'dispatch-rejected' ? 1 : LIMITS.confirmTicks);
    if (r.block === 'queue-stuck') add(`queue:${job.key}`, `${job.label} run is stuck waiting in GitHub`, 'A run has been waiting over an hour, so the scheduler is not adding more. This is a GitHub-side queue problem.');
    if (r.block === 'daily-cap') add(`cap:${job.key}`, `${job.label} reached its daily start limit`, 'Safety limit hit; the scheduler stopped starting this robot for today. Something is repeating more than expected.', 1);
    if (r.paused) add(`paused:${job.key}`, `${job.label} robot looks switched off in GitHub`, 'GitHub skipped the scheduler\'s run (the robot\'s enable setting is off). The scheduler is standing down for 6 hours. Turn the robot back on in GitHub if this was not intended.', 1);
  }
  if (token.status === 401) add('token-invalid', 'GitHub rejected the scheduler token', 'The token was refused (revoked or expired). Create a new one and run: wrangler secret put GITHUB_DISPATCH_TOKEN', 1);
  if (token.expiresAt && ts(token.expiresAt) - now < LIMITS.tokenWarnDays * 24 * HOUR)
    add('token-expiring', 'Scheduler GitHub token expires soon', `The token expires ${token.expiresAt}. Create a replacement and run: wrangler secret put GITHUB_DISPATCH_TOKEN`, 1);
  if (news.feedAgeMin !== null && news.feedAgeMin > JOBS.priority.staleAfterMin)
    add('news-stale', 'Live News feed is out of date', `The newest accepted news is ${Math.round(news.feedAgeMin)} minutes old (limit ${JOBS.priority.staleAfterMin}).`);
  if (news.feedUnreadable) add('news-unreadable', 'Scheduler cannot read the live News feed', 'The News API did not answer; articles could not be verified.');
  if (news.globeMissing) add('globe-missing', 'New articles are missing from the Globe', `${news.globeMissing.count} of ${news.globeMissing.batch} new articles did not appear in the live Globe feed within ${LIMITS.globeDeadlineMin} minutes (e.g. ${news.globeMissing.sample.join(', ')}).`, 1);
  if (news.libraryMissing) add('library-missing', 'New articles are missing from the Library', `${news.libraryMissing.count} of ${news.libraryMissing.batch} new articles were not in the Library within ${LIMITS.libraryDeadlineMin} minutes (e.g. ${news.libraryMissing.sample.join(', ')}). Check the "Publish article library" run.`, 1);
  if (news.archiveLagHours !== null && news.archiveLagHours > LIMITS.archiveLagHours)
    add('archive-lagging', 'History archive is behind the News feed', `The Globe history archive ends ${news.archiveLagHours.toFixed(1)} hours before the newest article. Check the "Globe archive: refresh" step of the library publisher.`);
  return list;
}

// Turns today's conditions into mails to send, bounded by a per-key cooldown and a global daily cap.
export function applyAlerts(state, conditions, now) {
  const next = { keys: { ...(state.keys || {}) }, day: state.day, count: state.count || 0 };
  const today = new Date(now).toISOString().slice(0, 10);
  if (next.day !== today) { next.day = today; next.count = 0; }
  const mails = [], active = new Set(conditions.map(c => c.key));
  for (const c of conditions) {
    const k = next.keys[c.key] = { ...(next.keys[c.key] || { streak: 0, sentAt: null }) };
    k.streak += 1;
    const due = k.streak >= c.confirm && (k.sentAt === null || now - k.sentAt >= LIMITS.alertCooldownHours * HOUR);
    if (due && next.count < LIMITS.alertsPerDay) { mails.push({ kind: k.sentAt === null ? 'alert' : 'reminder', prev: k.sentAt, ...c }); k.sentAt = now; next.count += 1; }
  }
  for (const [key, k] of Object.entries(next.keys)) {
    if (active.has(key)) continue;
    if (k.sentAt !== null && next.count < LIMITS.alertsPerDay) { mails.push({ kind: 'resolved', key, subject: `Resolved: ${key.replace(':', ' ')}`, body: 'The condition has cleared.' }); next.count += 1; }
    delete next.keys[key];
  }
  return { state: next, mails };
}

// ---- article verification ------------------------------------------------------------------------------------------
// feedStories: [{id, publishedAt}] newest first. Returns the ids not seen before. The first run only records a baseline.
export function newIds(seen, feedStories) {
  if (!seen.length) return { fresh: [], seen: feedStories.slice(0, LIMITS.seenIds).map(s => s.id) };
  const known = new Set(seen);
  const fresh = feedStories.filter(s => !known.has(s.id));
  return { fresh, seen: [...fresh.map(s => s.id), ...seen].slice(0, LIMITS.seenIds) };
}
export function missingTolerated(count, batch) { return count < Math.max(1, Math.ceil(batch * 0.1)); }

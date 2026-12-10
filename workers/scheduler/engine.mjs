// One scheduler pass. All outside access goes through `deps`, so tests can run whole days against fakes.
import { MIN, HOUR, JOBS, LIMITS, decide, classifyDispatch, dispatchInputs, healthAlerts, applyAlerts, newIds, missingTolerated } from './core.mjs';

export const freshState = () => ({
  jobs: Object.fromEntries(Object.keys(JOBS).map(k => [k, { ledger: null, pausedUntil: 0, day: '', count: 0, lastAction: null, block: null, lastDispatchStatus: null }])),
  alerts: { keys: {}, day: '', count: 0 },
  token: { status: 0, expiresAt: null },
  news: { seen: [], items: {}, lastFeedCheck: 0, lastArchiveCheck: 0, feedAgeMin: null, feedUnreadable: false, archiveLagHours: null, newestPublished: null, lastVerified: null },
  lastTick: null
});

export async function tick({ now, state, deps, config }) {
  const log = [];
  state.lastTick = { at: new Date(now).toISOString() };
  if (!config.enabled) { state.lastTick.mode = 'disabled'; return { state, log }; }
  state.lastTick.mode = config.dispatch ? 'live' : 'observe-only';
  const today = new Date(now).toISOString().slice(0, 10);

  // 1. What has GitHub actually run? (GitHub's run history is the single source of truth for both triggers.)
  const runsByJob = {}; let tokenStatus = 0;
  for (const job of Object.values(JOBS)) {
    const r = await deps.github.listRuns(job.workflow);
    if (r.expiresAt) state.token.expiresAt = r.expiresAt;
    if (r.status === 401) tokenStatus = 401;
    runsByJob[job.key] = r.ok ? r.runs : null;
  }
  state.token.status = tokenStatus;

  // 2. Decide, at most one dispatch per pass (two waiting runs in one group would cancel each other).
  let dispatched = false;
  for (const job of Object.values(JOBS)) {
    const js = state.jobs[job.key];
    if (js.day !== today) { js.day = today; js.count = 0; }
    js.block = null; js.lastAction = null;
    const runs = runsByJob[job.key], other = runsByJob[job.key === 'priority' ? 'broad' : 'priority'] || [];
    if (!runs) { js.lastAction = 'unreadable'; continue; }
    let d = decide(job, { now, runs, otherRuns: other, jobState: { ledger: js.ledger, pausedUntil: js.pausedUntil, dispatchedToday: js.count } });
    if (d.action === 'dispatch' && dispatched) d = { action: 'wait', reason: 'one-per-pass', ledger: d.ledger };
    js.ledger = d.ledger;
    if (d.action === 'pause') js.pausedUntil = d.pausedUntil;
    if (d.action === 'blocked') js.block = d.reason;
    js.lastAction = d.action;
    if (d.action === 'dispatch') {
      if (!config.dispatch) { js.lastAction = 'would-dispatch'; log.push({ job: job.key, would: d.reason }); }
      else {
        js.ledger = { attempts: d.attempt, lastAttemptAt: now, lastResult: 'reserved' }; // written before the call: a crash cannot cause a silent repeat
        const res = await deps.github.dispatch(job.workflow, dispatchInputs(job, now));
        js.lastDispatchStatus = res.status;
        js.ledger.lastResult = classifyDispatch(res.status);
        if (js.ledger.lastResult === 'accepted') js.count += 1;
        dispatched = true; js.lastAction = 'dispatch';
        log.push({ job: job.key, dispatch: res.status, attempt: d.attempt, reason: d.reason });
      }
    }
    state.lastTick[job.key] = { action: js.lastAction, reason: d.reason };
    js.paused = js.pausedUntil > now;
  }

  // 3. Did the articles arrive in News, Globe and Library?
  const newsSummary = await checkNews({ now, state, deps, config, log });

  // 4. Alerts: bounded by confirmation, cooldown and a daily cap.
  const conds = healthAlerts({ now, jobs: state.jobs, news: newsSummary, token: state.token, runsByJob });
  const { state: alertState, mails } = applyAlerts(state.alerts, conds, now);
  state.alerts = alertState;
  for (const m of mails.slice(0, 4)) {
    const ok = await deps.mail.send({ subject: `[Investedia scheduler] ${m.subject}`, body: m.body, kind: m.kind });
    log.push({ alert: m.key, kind: m.kind, sent: ok });
    if (!ok && m.kind !== 'resolved' && state.alerts.keys[m.key]) { state.alerts.keys[m.key].sentAt = m.prev; state.alerts.count = Math.max(0, state.alerts.count - 1); }
  }
  state.lastTick.alerts = conds.map(c => c.key);
  return { state, log };
}

async function checkNews({ now, state, deps, config, log }) {
  const n = state.news, hasPending = Object.values(n.items).some(i => i.globe === null || i.library === null);
  if (now - n.lastFeedCheck >= LIMITS.feedCheckMin * MIN || hasPending) {
    const feed = await deps.http.getJson(config.newsUrl);
    if (!feed.ok || !Array.isArray(feed.json?.data?.stories)) n.feedUnreadable = true;
    else {
      n.feedUnreadable = false; n.lastFeedCheck = now;
      const stories = feed.json.data.stories.map(s => ({ id: s.id, publishedAt: s.published_at, hasLocation: Number.isFinite(s.location?.lat) && Number.isFinite(s.location?.lon) }))
        .sort((a, b) => Date.parse(b.publishedAt) - Date.parse(a.publishedAt));
      n.feedAgeMin = Number.isFinite(Date.parse(feed.json.meta?.fetched_at)) ? (now - Date.parse(feed.json.meta.fetched_at)) / MIN : null;
      n.newestPublished = stories.length ? Date.parse(stories[0].publishedAt) : null;
      const { fresh, seen } = newIds(n.seen, stories);
      n.seen = seen;
      for (const s of fresh.slice(0, LIMITS.maxPending)) n.items[s.id] = { at: now, publishedAt: s.publishedAt, globe: s.hasLocation ? null : true, library: null };
      if (fresh.length) log.push({ news: 'new-articles', count: fresh.length });
    }
  }
  const pending = Object.entries(n.items).filter(([, i]) => i.globe === null || i.library === null);
  if (pending.some(([, i]) => i.globe === null)) {
    const g = await deps.http.getJson(config.globeUrl);
    const ids = g.ok && Array.isArray(g.json?.data?.events) ? new Set(g.json.data.events.map(e => e.id)) : null;
    for (const [id, i] of pending) if (i.globe === null && ids?.has(id)) i.globe = true;
  }
  let fetches = 0;
  for (const [id, i] of pending) {
    if (i.library !== null || fetches >= LIMITS.libraryFetchesPerTick) continue;
    fetches += 1;
    if (await deps.http.status(`${config.siteUrl}/assets/globe/library/${encodeURIComponent(id)}.json`) === 200) i.library = true;
  }
  for (const i of Object.values(n.items)) {
    if (i.globe === null && now - i.at > LIMITS.globeDeadlineMin * MIN) i.globe = false;
    if (i.library === null && now - i.at > LIMITS.libraryDeadlineMin * MIN) i.library = false;
  }
  // Summaries over the last three hours of decided items; a lone miss in a big batch is tolerated, a pattern is not.
  const recent = Object.entries(n.items).filter(([, i]) => now - i.at < 3 * HOUR);
  const summary = { feedAgeMin: n.feedAgeMin, feedUnreadable: n.feedUnreadable, archiveLagHours: n.archiveLagHours, globeMissing: null, libraryMissing: null };
  for (const [field, out] of [['globe', 'globeMissing'], ['library', 'libraryMissing']]) {
    const decided = recent.filter(([, i]) => i[field] !== null), missing = decided.filter(([, i]) => i[field] === false);
    if (missing.length && !missingTolerated(missing.length, decided.length)) summary[out] = { count: missing.length, batch: decided.length, sample: missing.slice(0, 3).map(([id]) => id) };
  }
  const resolved = recent.filter(([, i]) => i.globe === true && i.library === true);
  if (resolved.length) n.lastVerified = { at: new Date(now).toISOString(), articles: resolved.length, news: true, globe: true, library: true };
  for (const [id, i] of Object.entries(n.items)) if (now - i.at > 6 * HOUR) delete n.items[id];

  if (now - n.lastArchiveCheck >= LIMITS.archiveCheckMin * MIN) {
    const a = await deps.http.getJson(`${config.siteUrl}/assets/globe/archive/meta.json`);
    if (a.ok && Number.isFinite(a.json?.last)) {
      n.lastArchiveCheck = now;
      n.archiveLagHours = n.newestPublished ? Math.max(0, (n.newestPublished - a.json.last * MIN) / HOUR) : null;
    }
  }
  summary.archiveLagHours = n.archiveLagHours;
  return summary;
}

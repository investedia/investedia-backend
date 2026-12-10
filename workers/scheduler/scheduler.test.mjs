import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { JOBS, LIMITS, MIN, HOUR, decide, classifyDispatch, dispatchInputs, applyAlerts, healthAlerts, newIds, missingTolerated } from './core.mjs';
import { tick, freshState } from './engine.mjs';
import { makeDeps } from './deps.mjs';

const T0 = Date.parse('2026-12-10T19:00:00Z');
const iso = ms => new Date(ms).toISOString();

// A fake GitHub + website. `runs` is GitHub's run history; a dispatched robot becomes a finished run 2 minutes later.
function world({ dispatchStatus = 204, githubSchedule = null, feedFetchedAgoMin = 5 } = {}) {
  const w = { now: T0, runs: { 'priority-news.yml': [], 'broad-news.yml': [] }, dispatches: [], mails: [], id: 1, token: { status: 200, expiresAt: null },
    feed: null, globe: new Set(), library: new Set(), archiveLast: null, ghDown: false, pendingDone: [] };
  w.addRun = (wf, at, status = 'completed', conclusion = 'success', event = 'schedule') => w.runs[wf].unshift({ id: w.id++, status, conclusion, event, created_at: iso(at) });
  w.settle = () => { for (const wf of Object.keys(w.runs)) for (const r of w.runs[wf]) if (r.status !== 'completed' && w.now - Date.parse(r.created_at) >= 2 * MIN && !r.hold) { r.status = 'completed'; r.conclusion = r.result || 'success'; } };
  w.deps = {
    github: {
      async listRuns(wf) { if (w.ghDown) return { ok: false, status: 0 }; if (w.token.status === 401) return { ok: false, status: 401 }; return { ok: true, status: 200, runs: w.runs[wf].map(r => ({ ...r })), expiresAt: w.token.expiresAt }; },
      async dispatch(wf, inputs) { w.dispatches.push({ wf, inputs, at: w.now }); const st = typeof dispatchStatus === 'function' ? dispatchStatus(w) : dispatchStatus; if (st === 204) w.addRun(wf, w.now, 'queued', null, 'workflow_dispatch'); return { status: st }; }
    },
    http: {
      async getJson(url) {
        if (url.includes('/v1/news')) return w.feed ? { ok: true, json: w.feed } : { ok: false, status: 503 };
        if (url.includes('/v1/globe')) return { ok: true, json: { data: { events: [...w.globe].map(id => ({ id })) } } };
        if (url.includes('archive/meta')) return w.archiveLast === null ? { ok: false } : { ok: true, json: { last: w.archiveLast } };
        return { ok: false };
      },
      async status(url) { const id = url.match(/library\/(.+)\.json/)?.[1]; return w.library.has(id) ? 200 : 404; }
    },
    mail: { async send(m) { w.mails.push(m); return true; } }
  };
  w.publish = (ids, { globe = true, library = true } = {}) => {
    const stories = ids.map((id, i) => ({ id, published_at: iso(w.now - i * 1000), location: { lat: 1, lon: 2 } }));
    w.feed = { data: { stories: [...stories, ...(w.feed?.data.stories || [])] }, meta: { fetched_at: iso(w.now - feedFetchedAgoMin * MIN) } };
    if (globe) ids.forEach(id => w.globe.add(id)); if (library) ids.forEach(id => w.library.add(id));
  };
  return w;
}
const cfg = (o = {}) => ({ enabled: true, dispatch: true, newsUrl: 'https://x/v1/news', globeUrl: 'https://x/v1/globe', siteUrl: 'https://site', ...o });
async function run(w, state, minutes, step = 5, cb) {
  const end = w.now + minutes * MIN;
  while (w.now < end) { w.settle(); const r = await tick({ now: w.now, state, deps: w.deps, config: cfg(w.config) }); if (cb) cb(r); w.now += step * MIN; }
}

test('GitHub starts nothing: the scheduler keeps priority near every 30 minutes and broad near every 2 hours', async () => {
  const w = world(), s = freshState();
  await run(w, s, 24 * 60);
  const p = w.dispatches.filter(d => d.wf === 'priority-news.yml').length, b = w.dispatches.filter(d => d.wf === 'broad-news.yml').length;
  assert.ok(p >= 40 && p <= 48, `priority starts ${p}`);
  assert.ok(b >= 11 && b <= 12, `broad starts ${b}`);
  const times = w.dispatches.filter(d => d.wf === 'priority-news.yml').map(d => d.at);
  for (let i = 1; i < times.length; i++) assert.ok(times[i] - times[i - 1] >= 28 * MIN, 'never faster than the interval');
});

test('missed passes: Cloudflare away for 3 hours causes exactly one catch-up per robot, not a replay', async () => {
  const w = world(), s = freshState();
  w.addRun('priority-news.yml', T0 - 40 * MIN); w.addRun('broad-news.yml', T0 - 130 * MIN);
  w.now = T0 + 3 * HOUR; // nothing ran in between
  await run(w, s, 5);
  assert.deepEqual(w.dispatches.map(d => d.wf).sort(), ['priority-news.yml']); // one per pass
  await run(w, s, 5);
  assert.deepEqual(w.dispatches.map(d => d.wf).sort(), ['broad-news.yml', 'priority-news.yml']);
  await run(w, s, 20);
  assert.equal(w.dispatches.length, 2);
});

test('a late GitHub scheduled run is respected: nothing is dispatched on top of it', async () => {
  const w = world(), s = freshState();
  w.addRun('priority-news.yml', T0 - 10 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
  await run(w, s, 15);
  assert.equal(w.dispatches.length, 0);
});

test('never dispatches behind a waiting run (it would cancel the older waiting run) or while one runs', async () => {
  const w = world(), s = freshState();
  w.addRun('broad-news.yml', T0 - 1 * MIN, 'in_progress', null); w.runs['broad-news.yml'][0].hold = true;
  w.addRun('priority-news.yml', T0 - 5 * MIN, 'queued', null); w.runs['priority-news.yml'][0].hold = true;
  w.addRun('priority-news.yml', T0 - 50 * MIN);
  await run(w, s, 15);
  assert.equal(w.dispatches.length, 0);
});

test('transient dispatch failure: one retry after 4+ minutes, then stop and alert; a new round only after a full interval', async () => {
  const w = world({ dispatchStatus: 502 }), s = freshState();
  w.addRun('priority-news.yml', T0 - 60 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
  await run(w, s, 29);
  assert.equal(w.dispatches.length, 2, 'two attempts, no storm');
  assert.ok(w.dispatches[1].at - w.dispatches[0].at >= 4 * MIN);
  assert.ok(w.mails.some(m => /could not start the Priority/.test(m.subject)));
  await run(w, s, 10);
  assert.equal(w.dispatches.length, 3, 'next bounded round only after one full interval');
});

test('rejected dispatch (401/403/404/422) is not retried within the interval and alerts immediately', async () => {
  for (const code of [401, 403, 404, 422]) {
    const w = world({ dispatchStatus: code }), s = freshState();
    w.addRun('priority-news.yml', T0 - 60 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
    await run(w, s, 25);
    assert.equal(w.dispatches.length, 1, `status ${code}`);
    assert.ok(w.mails.length >= 1);
  }
});

test('accepted but no run appears ("ghost" dispatch): second attempt after 10 minutes, then exhausted', async () => {
  const w = world({ dispatchStatus: w2 => { w2.ghost = (w2.ghost || 0) + 1; return 204; } }), s = freshState();
  w.deps.github.dispatch = async (wf, inputs) => { w.dispatches.push({ wf, inputs, at: w.now }); return { status: 204 }; }; // 204 but nothing is created
  w.addRun('priority-news.yml', T0 - 60 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
  await run(w, s, 28);
  assert.equal(w.dispatches.length, 2);
  assert.ok(w.dispatches[1].at - w.dispatches[0].at >= 10 * MIN);
});

test('robot switched off in GitHub: the dispatched run is skipped, so the scheduler stands down instead of repeating', async () => {
  const w = world(), s = freshState();
  w.addRun('priority-news.yml', T0 - 60 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
  const orig = w.deps.github.dispatch;
  w.deps.github.dispatch = async (wf, i) => { const r = await orig(wf, i); const run0 = w.runs[wf][0]; run0.hold = true; run0.status = 'completed'; run0.conclusion = 'skipped'; return r; };
  await run(w, s, 4 * 60);
  assert.equal(w.dispatches.filter(d => d.wf === 'priority-news.yml').length, 1);
  assert.ok(w.mails.some(m => /switched off/.test(m.subject)));
});

test('a skipped GitHub timer run right after our dispatch is NOT read as "robot switched off"', () => {
  const ledger = { attempts: 1, lastAttemptAt: T0 - 2 * MIN, lastResult: 'accepted' };
  const runs = [{ id: 2, status: 'completed', conclusion: 'skipped', event: 'schedule', created_at: iso(T0 - MIN) }, { id: 1, status: 'completed', conclusion: 'success', event: 'schedule', created_at: iso(T0 - 60 * MIN) }];
  assert.notEqual(decide(JOBS.priority, { now: T0, runs, jobState: { ledger } }).action, 'pause');
  runs[0].event = 'workflow_dispatch';
  assert.equal(decide(JOBS.priority, { now: T0, runs, jobState: { ledger } }).action, 'pause');
});

test('cancelled or skipped runs never reset the clock', () => {
  const runs = [{ id: 1, status: 'completed', conclusion: 'cancelled', created_at: iso(T0 - 2 * MIN) }, { id: 2, status: 'completed', conclusion: 'skipped', created_at: iso(T0 - 3 * MIN) }, { id: 3, status: 'completed', conclusion: 'success', created_at: iso(T0 - 45 * MIN) }];
  assert.equal(decide(JOBS.priority, { now: T0, runs, jobState: {} }).action, 'dispatch');
});

test('observe-only mode decides and reports but never calls the dispatch API', async () => {
  const w = world(), s = freshState(); w.config = { dispatch: false };
  await run(w, s, 60);
  assert.equal(w.dispatches.length, 0);
  assert.equal(s.lastTick.mode, 'observe-only');
  assert.equal(s.jobs.priority.lastAction, 'would-dispatch');
});

test('disabled scheduler does nothing at all', async () => {
  const w = world(), s = freshState(); w.config = { enabled: false };
  await run(w, s, 30);
  assert.equal(w.dispatches.length, 0);
});

test('daily safety cap stops a runaway', async () => {
  const w = world(), s = freshState();
  s.jobs.priority.day = '2026-12-10'; s.jobs.priority.count = JOBS.priority.maxPerDay;
  w.addRun('priority-news.yml', T0 - 60 * MIN); w.addRun('broad-news.yml', T0 - 10 * MIN);
  await run(w, s, 10);
  assert.equal(w.dispatches.length, 0);
  assert.ok(w.mails.some(m => /daily start limit/.test(m.subject)));
});

test('Azure is never switched on, and the dispatch carries only the three expected inputs', async () => {
  const w = world(), s = freshState();
  await run(w, s, 130);
  assert.ok(w.dispatches.length > 0);
  for (const d of w.dispatches) { assert.deepEqual(Object.keys(d.inputs).sort(), ['azure_fallback', 'slot', 'source']); assert.equal(d.inputs.azure_fallback, 'off'); assert.equal(d.inputs.source, 'cloudflare'); }
  const code = readFileSync(new URL('./core.mjs', import.meta.url), 'utf8') + readFileSync(new URL('./engine.mjs', import.meta.url), 'utf8');
  assert.ok(!/azure_fallback:\s*'on'/.test(code) && !/AZURE_OPENAI/.test(code));
});

test('classifyDispatch and slot label', () => {
  assert.equal(classifyDispatch(204), 'accepted'); assert.equal(classifyDispatch(0), 'transient'); assert.equal(classifyDispatch(503), 'transient');
  assert.equal(classifyDispatch(429), 'transient'); assert.equal(classifyDispatch(403), 'rejected'); assert.equal(classifyDispatch(422), 'rejected');
  assert.equal(dispatchInputs(JOBS.priority, T0 + 7 * MIN).slot, '2026-12-10T19:00Z');
});

// ---- alerts -------------------------------------------------------------------------------------------------------
test('alerts: confirmed over two passes, one mail per cooldown, daily cap, and one resolved mail', () => {
  const c = [{ key: 'stale:priority', subject: 's', body: 'b', confirm: 2 }];
  let a = applyAlerts({}, c, T0); assert.equal(a.mails.length, 0);
  a = applyAlerts(a.state, c, T0 + 5 * MIN); assert.equal(a.mails.length, 1);
  a = applyAlerts(a.state, c, T0 + 10 * MIN); assert.equal(a.mails.length, 0, 'no repeat inside the cooldown');
  a = applyAlerts(a.state, c, T0 + 7 * HOUR); assert.equal(a.mails[0].kind, 'reminder');
  a = applyAlerts(a.state, [], T0 + 7 * HOUR + 5 * MIN); assert.equal(a.mails[0].kind, 'resolved');
  a = applyAlerts(a.state, [], T0 + 8 * HOUR); assert.equal(a.mails.length, 0);
  const many = Array.from({ length: 20 }, (_, i) => ({ key: 'k' + i, subject: 's', body: 'b', confirm: 1 }));
  assert.equal(applyAlerts({}, many, T0).mails.length, LIMITS.alertsPerDay);
});

test('a failed mail is retried on the next pass instead of being marked as sent', async () => {
  const w = world(), s = freshState(); let fail = true;
  w.deps.mail.send = async m => { w.mails.push(m); return !fail; };
  w.token.status = 401;
  await run(w, s, 10); fail = false; const before = w.mails.length;
  await run(w, s, 5);
  assert.ok(w.mails.length > before, 'resent');
});

test('expired/revoked token and soon-to-expire token alert', async () => {
  const w = world(), s = freshState(); w.token.status = 401;
  await run(w, s, 5);
  assert.ok(w.mails.some(m => /rejected the scheduler token/.test(m.subject)));
  const w2 = world(), s2 = freshState(); w2.token.expiresAt = iso(T0 + 5 * 24 * HOUR);
  w2.addRun('priority-news.yml', T0 - 5 * MIN); w2.addRun('broad-news.yml', T0 - 5 * MIN);
  await run(w2, s2, 5);
  assert.ok(w2.mails.some(m => /expires soon/.test(m.subject)));
});

test('stale robot, three failures in a row and unreadable GitHub each raise their own alert', () => {
  const base = { now: T0, jobs: { priority: {}, broad: {} }, news: { feedAgeMin: 5, archiveLagHours: 0 }, token: {} };
  const ok = [{ status: 'completed', conclusion: 'success', created_at: iso(T0 - 5 * MIN) }];
  const keys = x => healthAlerts({ ...base, ...x }).map(a => a.key);
  assert.deepEqual(keys({ runsByJob: { priority: ok, broad: ok } }), []);
  assert.ok(keys({ runsByJob: { priority: [{ ...ok[0], created_at: iso(T0 - 3 * HOUR) }], broad: ok } }).includes('stale:priority'));
  const bad = [1, 2, 3].map(i => ({ status: 'completed', conclusion: 'failure', created_at: iso(T0 - i * 30 * MIN) }));
  assert.ok(keys({ runsByJob: { priority: bad, broad: ok } }).includes('failing:priority'));
  assert.ok(keys({ runsByJob: { priority: null, broad: ok } }).includes('github-unreadable:priority'));
});

// ---- verification -------------------------------------------------------------------------------------------------
test('new articles are verified in News, Globe and Library, and the pass is recorded', async () => {
  const w = world(), s = freshState();
  w.addRun('priority-news.yml', T0 - 5 * MIN); w.addRun('broad-news.yml', T0 - 5 * MIN);
  w.publish(['a1', 'a2']); await run(w, s, 5);          // baseline
  w.publish(['n1', 'n2', 'n3'], { library: false });    // new articles reach News and Globe, Library not yet
  await run(w, s, 10); assert.equal(s.news.lastVerified, null);
  ['n1', 'n2', 'n3'].forEach(id => w.library.add(id)); await run(w, s, 10);
  assert.equal(s.news.lastVerified.articles, 3);
  assert.equal(w.mails.length, 0);
});

test('articles that never reach the Library or the Globe raise alerts naming the surface', async () => {
  const w = world(), s = freshState();
  w.addRun('priority-news.yml', T0 - 5 * MIN); w.addRun('broad-news.yml', T0 - 5 * MIN);
  w.publish(['a1']); await run(w, s, 5);
  w.publish(['m1', 'm2', 'm3', 'm4'], { globe: false, library: false });
  await run(w, s, 85, 5, () => { w.addRun('priority-news.yml', w.now - 1 * MIN); w.addRun('broad-news.yml', w.now - 1 * MIN); });
  assert.ok(w.mails.some(m => /missing from the Globe/.test(m.subject)), w.mails.map(m => m.subject).join('|'));
  assert.ok(w.mails.some(m => /missing from the Library/.test(m.subject)));
});

test('a lone miss inside a large batch is tolerated, a pattern is not', () => {
  assert.equal(missingTolerated(1, 30), true); assert.equal(missingTolerated(3, 30), false); assert.equal(missingTolerated(1, 3), false);
});

test('first look only records a baseline; later ones return only unseen ids', () => {
  const st = [{ id: 'a' }, { id: 'b' }];
  const first = newIds([], st); assert.deepEqual(first.fresh, []);
  assert.deepEqual(newIds(first.seen, [{ id: 'c' }, ...st]).fresh.map(x => x.id), ['c']);
});

test('stale News feed and a lagging history archive alert', async () => {
  const w = world({ feedFetchedAgoMin: 200 }), s = freshState();
  w.addRun('priority-news.yml', T0 - 5 * MIN); w.addRun('broad-news.yml', T0 - 5 * MIN);
  w.publish(['a1']); w.archiveLast = (T0 - 12 * HOUR) / MIN;
  await run(w, s, 15);
  assert.ok(w.mails.some(m => /News feed is out of date/.test(m.subject)));
  assert.ok(w.mails.some(m => /archive is behind/.test(m.subject)));
});

test('an unreachable GitHub never produces a dispatch', async () => {
  const w = world(), s = freshState(); w.ghDown = true;
  await run(w, s, 20);
  assert.equal(w.dispatches.length, 0);
});

// ---- real client wiring ---------------------------------------------------------------------------------------------
test('GitHub client sends the least-privilege calls it needs and nothing else', async () => {
  const calls = [];
  const fakeFetch = async (url, init = {}) => { calls.push({ url, method: init.method || 'GET', body: init.body, auth: init.headers?.authorization }); return new Response(url.includes('/dispatches') ? null : JSON.stringify({ workflow_runs: [{ id: 9, status: 'completed', conclusion: 'success', event: 'schedule', created_at: '2026-12-10T19:00:00Z', secret_field: 'x' }] }), { status: url.includes('/dispatches') ? 204 : 200, headers: { 'github-authentication-token-expiration': '2027-03-01 12:00:00 UTC' } }); };
  const d = makeDeps({ TARGET_REPO: 'investedia/investedia-backend', GITHUB_DISPATCH_TOKEN: 'tok' }, fakeFetch);
  const r = await d.github.listRuns('priority-news.yml');
  assert.equal(r.expiresAt, '2027-03-01T12:00:00.000Z'); assert.deepEqual(Object.keys(r.runs[0]).sort(), ['conclusion', 'created_at', 'event', 'id', 'status']);
  assert.equal((await d.github.dispatch('priority-news.yml', dispatchInputs(JOBS.priority, T0))).status, 204);
  assert.deepEqual(calls.map(c => c.method + ' ' + c.url.replace('https://api.github.com/repos/investedia/investedia-backend/', '')),
    ['GET actions/workflows/priority-news.yml/runs?per_page=12&exclude_pull_requests=true', 'POST actions/workflows/priority-news.yml/dispatches']);
  assert.equal(JSON.parse(calls[1].body).ref, 'main'); assert.ok(calls.every(c => c.auth === 'Bearer tok'));
});

test('alert mail goes through Brevo only when fully configured, and never contains the key', async () => {
  const calls = [];
  const f = async (url, init) => { calls.push({ url, init }); return new Response('{}', { status: 201 }); };
  assert.equal(await makeDeps({}, f).mail.send({ subject: 's', body: 'b' }), true); assert.equal(calls.length, 0);
  const env = { BREVO_API_KEY: 'KEY123', ALERT_EMAIL_TO: 'a@b.c', BREVO_SENDER_EMAIL: 's@b.c' };
  assert.equal(await makeDeps(env, f).mail.send({ subject: 'S', body: 'B' }), true);
  assert.equal(calls[0].url, 'https://api.brevo.com/v3/smtp/email'); assert.ok(!calls[0].init.body.includes('KEY123'));
});

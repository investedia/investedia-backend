// Run: node --test --experimental-sqlite workers/azure-budget-ledger/test/
import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {AzureBudgetLedger} from '../index.mjs';

const DAY = 24 * 60 * 60 * 1000;
const env = {AZURE_LEDGER_PILOT: 'p'.repeat(32), AZURE_LEDGER_ADMIN: 'a'.repeat(32),
  AZURE_LEDGER_AUTOMATION: 'u'.repeat(32), AZURE_LEDGER_RECONCILER: 'r'.repeat(32)};
const NANO = 'gpt-4.1-nano-2025-04-14';
const H = c => c.repeat(64);

function ledger() {
  const db = new DatabaseSync(':memory:');
  const sql = {exec(query, ...values) {
    const statements = query.split(';').map(s => s.trim()).filter(Boolean);
    if (statements.length > 1 && !values.length) { db.exec(query); return {toArray: () => [], rowsWritten: 0}; }
    const st = db.prepare(query);
    if (/^\s*(SELECT|PRAGMA)/i.test(query)) { const rows = st.all(...values); return {toArray: () => rows}; }
    const r = st.run(...values); return {toArray: () => [], rowsWritten: r.changes};
  }};
  const l = new AzureBudgetLedger({storage: {sql, transactionSync: f => f()}}, env);
  const call = async (route, body, now) => {
    const res = l.apply(route, body, now);
    return {status: res.status, body: res.status === 204 ? null : await res.json()};
  };
  return {l, db, call};
}

async function ready(t0) {
  const x = ledger();
  const {call, db} = x;
  assert.equal((await call('POST /admin/credit', {balance_microeur: 20_000_000, max_eur_per_usd_micros: 1_000_000,
    expires_at: new Date(t0 + DAY).toISOString(), evidence: 'test'}, t0)).status, 200);
  // settled pilot + comparison grants + policy, as in production
  db.prepare(`INSERT INTO reservation (run, ceiling, reserved_microeur, billed, billed_microeur, evidence, allocation,
    completed_at) VALUES ('pilot-run', 100000, 100000, 500, 500, 'x', 'pilot', 1)`).run();
  db.prepare("INSERT INTO automation_policy VALUES (1, ?, 60000, ?)").run(NANO, H('c'));
  return x;
}
const reserve = (call, run, now, e = H(run.slice(-1))) => call('POST /automatic/reserve',
  {run, microusd: 50_000, model: NANO, evidence_sha256: e, packet_review_sha256: H('f')}, now);

test('failed call completes at an upper bound instead of blocking', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call} = await ready(t0);
  assert.equal((await reserve(call, 'run-1', t0)).status, 201);
  // next run refused while run-1 is open
  assert.equal((await reserve(call, 'run-2', t0)).body.error, 'another_run_is_unreconciled');
  const done = await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 10,
    input_tokens: 7755, output_tokens: 1162, unknown_calls: 1, unknown_reserved_microusd: 2000}, t0 + 1000);
  assert.equal(done.status, 200);
  assert.equal(done.body.provisional_microusd, Math.ceil((7755 + 4 * 1162) / 10) + 2000);
  // a replay with the same figures is accepted; different figures flag a conflict
  assert.equal((await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 10,
    input_tokens: 7755, output_tokens: 1162, unknown_calls: 1, unknown_reserved_microusd: 2000}, t0 + 2000)).status, 200);
  assert.equal((await reserve(call, 'run-2', t0 + 3000)).status, 201);
});

test('bounded usage can never exceed the reservation, and unknown usage needs a bound', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call} = await ready(t0);
  await reserve(call, 'run-1', t0);
  const over = await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 1, input_tokens: 10,
    output_tokens: 1, unknown_calls: 1, unknown_reserved_microusd: 50_001}, t0);
  assert.equal(over.body.error, 'verified_usage_required');
  const noBound = await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 1, input_tokens: 10,
    output_tokens: 1, unknown_calls: 1, unknown_reserved_microusd: 0}, t0);
  assert.equal(noBound.body.error, 'verified_usage_required');
  const allFailed = await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 0, input_tokens: 0,
    output_tokens: 0, unknown_calls: 1, unknown_reserved_microusd: 50_000}, t0);
  assert.equal(allFailed.status, 200);
  assert.equal(allFailed.body.provisional_microusd, 50_000);
});

test('daily reconciliation settles each run once, pro rata, and never twice', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call, db} = await ready(t0);
  for (const [run, tin] of [['run-1', 10000], ['run-2', 30000]]) {
    await reserve(call, run, t0);
    await call('POST /automatic/complete', {run, model: NANO, known_calls: 5, input_tokens: tin, output_tokens: 0}, t0 + 1);
  }
  const body = {day: '2026-12-01', billed_microusd: 2000, billed_microeur: 1800, evidence_sha256: H('b')};
  assert.equal((await call('POST /reconciler/day', body, t0 + DAY)).body.error, 'billing_day_not_final');
  const ok = await call('POST /reconciler/day', body, t0 + 4 * DAY);
  assert.equal(ok.body.settled, 2);
  const rows = db.prepare("SELECT run, billed, billed_microeur FROM reservation WHERE run LIKE 'run-%' ORDER BY run").all();
  assert.deepEqual(rows.map(r => r.billed), [500, 1500]);
  assert.equal(rows.reduce((a, r) => a + r.billed_microeur, 0), 1800);
  // replay is idempotent; a different amount for the same day is refused (no double charge)
  assert.equal((await call('POST /reconciler/day', body, t0 + 4 * DAY)).body.replay, true);
  assert.equal((await call('POST /reconciler/day', {...body, billed_microusd: 9}, t0 + 4 * DAY)).body.error,
    'day_already_reconciled');
});

test('cost above the estimates is kept as unattributed and large excess pauses automation', async () => {
  const t0 = Date.UTC(2026, 11, 2, 10);
  const {call, db} = await ready(t0);
  await reserve(call, 'run-1', t0);
  await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 5, input_tokens: 1000, output_tokens: 0}, t0 + 1);
  const r = await call('POST /reconciler/day', {day: '2026-12-02', billed_microusd: 400_100, billed_microeur: 400_100,
    evidence_sha256: H('d')}, t0 + 4 * DAY);
  assert.equal(r.body.unattributed_microusd, 400_000);
  assert.equal(db.prepare("SELECT billed FROM reservation WHERE run = 'run-1'").get().billed, 100);
  assert.equal(db.prepare("SELECT billed FROM reservation WHERE run = 'unattributed:2026-12-02'").get().billed, 400_000);
  const status = await call('GET /admin/status', undefined, t0 + 4 * DAY);
  assert.match(status.body.automation_paused, /unattributed/);
  assert.match((await reserve(call, 'run-2', t0 + 4 * DAY)).body.error, /automation_paused/);
  assert.equal((await call('POST /admin/resume', {evidence: 'checked'}, t0 + 4 * DAY)).status, 200);
});

test('reconciliation waits while a run is still open', async () => {
  const t0 = Date.UTC(2026, 11, 3, 10);
  const {call} = await ready(t0);
  await reserve(call, 'run-1', t0);
  const r = await call('POST /reconciler/day', {day: '2026-12-03', billed_microusd: 1, billed_microeur: 1,
    evidence_sha256: H('e')}, t0 + 4 * DAY);
  assert.equal(r.body.error, 'run_still_open');
});

test('a run stuck without a usage report is recovered at its full reservation', async () => {
  const t0 = Date.UTC(2026, 11, 4, 10);
  const {call} = await ready(t0);
  await reserve(call, 'stuck-run', t0, H('7'));
  const bad = await call('POST /automatic/complete', {run: 'stuck-run', model: NANO, known_calls: 3, input_tokens: 5,
    output_tokens: 1, unknown_calls: 1, bound_at_reservation: true}, t0);
  assert.equal(bad.body.error, 'verified_usage_required');
  const ok = await call('POST /automatic/complete', {run: 'stuck-run', model: NANO, known_calls: 0, input_tokens: 0,
    output_tokens: 0, unknown_calls: 1, bound_at_reservation: true}, t0);
  assert.equal(ok.body.provisional_microusd, 50_000);
  assert.equal((await reserve(call, 'next-run', t0 + 1, H('8'))).status, 201);
});

test('credit snapshot renews automatically only while spend is explained, and never past 14 days', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call, db} = await ready(t0);
  const body = (day, cost) => ({through_day: day, subscription_cost_microeur: cost, evidence_sha256: H('e')});
  // a final day is needed
  assert.equal((await call('POST /reconciler/roll', body('2026-12-03', 0), t0 + 2 * DAY)).body.error, 'billing_day_not_final');
  const rolled = await call('POST /reconciler/roll', body('2026-12-01', 0), t0 + 4 * DAY - 3600_000);
  assert.equal(rolled.status, 409);  // snapshot (24h) already expired: owner must re-attest, nothing is extended
  assert.equal(rolled.body.error, 'snapshot_already_expired');
  // fresh snapshot: renewal extends the expiry by up to 48h, never the balance
  const second = await call('POST /admin/credit', {balance_microeur: 20_000_000, max_eur_per_usd_micros: 1_000_000,
    expires_at: new Date(t0 + 5 * DAY + 2 * 3600_000).toISOString(), evidence: 'test2'}, t0 + 4 * DAY);
  assert.equal(second.status, 200);
  const ok = await call('POST /reconciler/roll', body('2026-12-01', 0), t0 + 5 * DAY);
  assert.equal(ok.status, 200);
  assert.equal(ok.body.credit_expires_at, new Date(t0 + 7 * DAY).toISOString());
  // spend the ledger does not know about blocks renewal
  assert.equal((await call('POST /reconciler/roll', body('2026-12-01', 900_000), t0 + 5 * DAY + 1000)).body.error,
    'unexplained_subscription_spend');
  // never beyond 14 days after the attestation
  db.prepare('UPDATE credit_snapshot SET expires_at = ?').run(t0 + 18 * DAY);
  assert.equal((await call('POST /reconciler/roll', body('2026-12-01', 0), t0 + 4 * DAY + 15 * DAY)).body.error,
    'owner_reattestation_required');
});

test('a completed run settles at its upper bound after an hour; billing later replaces it without double counting', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call, db} = await ready(t0);
  assert.equal((await reserve(call, 'run-1', t0)).status, 201);
  const done = await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 10,
    input_tokens: 7755, output_tokens: 1162}, t0 + 1000);
  const bound = done.body.provisional_microusd;
  const billed = () => db.prepare("SELECT billed, billed_microeur, evidence FROM reservation WHERE run = 'run-1'").get();
  await call('GET /admin/status', {}, t0 + 30 * 60 * 1000);
  assert.equal(billed().billed, null);                       // still held at its ceiling inside the hour
  const status = await call('GET /admin/status', {}, t0 + 61 * 60 * 1000);
  assert.equal(billed().billed, bound);                      // settled at the bound, never below it
  assert.ok(billed().billed_microeur >= bound);              // EUR at the conservative snapshot rate (1.0)
  assert.equal(status.body.upper_bound_settled, 1);
  // a replay with different figures can no longer lower it
  assert.equal((await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 10,
    input_tokens: 10, output_tokens: 1}, t0 + 62 * 60 * 1000)).status, 409);
  // the actual debit replaces the bound: no unattributed row, total equals the bill
  const r = await call('POST /reconciler/day', {day: '2026-12-01', billed_microusd: 1000, billed_microeur: 900,
    evidence_sha256: H('d')}, t0 + 4 * DAY);
  assert.equal(r.status, 200);
  assert.equal(r.body.settled, 1);
  assert.equal(r.body.unattributed_microusd, 0);
  assert.equal(billed().billed, 1000);
  assert.equal(db.prepare("SELECT COUNT(*) AS n FROM reservation WHERE run LIKE 'unattributed:%'").get().n, 0);
});

test('a run with conflicting usage is never settled at a bound', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call, db} = await ready(t0);
  await reserve(call, 'run-1', t0);
  const body = {run: 'run-1', model: NANO, known_calls: 10, input_tokens: 7755, output_tokens: 1162};
  await call('POST /automatic/complete', body, t0 + 1000);
  await call('POST /automatic/complete', {...body, output_tokens: 1}, t0 + 2000);
  await call('GET /admin/status', {}, t0 + 2 * 60 * 60 * 1000);
  assert.equal(db.prepare("SELECT billed FROM reservation WHERE run = 'run-1'").get().billed, null);
});

test('credit refresh is allowed with completed unbilled runs, which stay counted, but not during a run', async () => {
  const t0 = Date.UTC(2026, 11, 1, 10);
  const {call} = await ready(t0);
  const credit = now => call('POST /admin/credit', {balance_microeur: 20_000_000, max_eur_per_usd_micros: 1_000_000,
    expires_at: new Date(now + DAY).toISOString(), evidence: 'refresh'}, now);
  await reserve(call, 'run-1', t0);
  assert.equal((await credit(t0 + 500)).body.error, 'another_run_is_unreconciled');
  await call('POST /automatic/complete', {run: 'run-1', model: NANO, known_calls: 10, input_tokens: 7755,
    output_tokens: 1162}, t0 + 1000);
  assert.equal((await credit(t0 + 2000)).status, 200);
  const s = await call('GET /admin/status', {}, t0 + 3000);
  // the unbilled run's whole EUR hold is still deducted from the refreshed balance
  assert.equal(s.body.available_above_reserve_microeur, 20_000_000 - 5_000_000 - 50_000);
});

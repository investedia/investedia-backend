const EUR_RESERVE = 5_000_000;
const CUMULATIVE_CAP = 5_500_000;
const AUTOMATIC_BATCH_CAP = 250_000;
// One model call per article; a reviewed packet holds at most 100 articles.
const MAX_KNOWN_CALLS = 100;
// A call that failed (HTTP 429/5xx, timeout, lost connection) has unknown usage. It is charged at the worst-case
// amount the runner reserved before sending it, so the run completes at an upper bound instead of blocking the
// ledger; billing reconciliation later records the actual debit.
const MAX_UNKNOWN_CALLS = 5;
// Automatic billing reconciliation: a UTC day is settled once, only after Azure cost data for it is final.
const RECONCILE_MIN_AGE_MS = 3 * 24 * 60 * 60 * 1000;
// Billed cost beyond the runs' provisional upper estimates on one day is recorded as unattributed; above this it
// pauses automatic reservations until an operator looks (a likely pricing or attribution fault).
const UNATTRIBUTED_PAUSE_MICROUSD = 250_000;
const dayPattern = /^\d{4}-\d{2}-\d{2}$/;
const digestPattern = /^[a-f0-9]{64}$/;
const NANO = 'gpt-4.1-nano-2025-04-14';
const TARIFF_MULTIPLIER = new Map([[NANO, 1], ['gpt-4.1-mini-2025-04-14', 4]]);
const ALLOCATION_CAPS = new Map([['pilot', 100_000], ['historical-evidence-v1', 10_000]]);
const SCALE = 1_000_000;
const SNAPSHOT_MAX_AGE = 48 * 60 * 60 * 1000;
// Automatic renewal only extends the expiry of an owner-attested snapshot; it never raises the balance. It is
// refused beyond ROLL_MAX_AGE after the attestation and whenever the subscription spent more than the ledger knows.
// Without a billing feed, a completed automatic run is settled at its own verified upper bound (confirmed tokens at
// the uncached tariff + the worst case of every call with unknown usage) one hour after completion, instead of
// holding its whole ceiling forever. Never under-counts; a later /reconciler/day replaces it with the actual debit.
const BOUND_SETTLE_AFTER_MS = 60 * 60 * 1000;
const UPPER_BOUND = 'upper-bound:';
const ROLL_MAX_AGE = 14 * 24 * 60 * 60 * 1000;
const ROLL_TOLERANCE_MICROEUR = 500_000;
const encoder = new TextEncoder();
const runPattern = /^[a-zA-Z0-9._:/-]{1,160}$/;
const routes = new Set([
  'GET /health', 'POST /reserve', 'GET /admin/status',
  'POST /automatic/reserve', 'POST /automatic/complete', 'POST /admin/automation',
  'POST /admin/credit', 'POST /admin/settle', 'POST /complete', 'POST /admin/reconcile', 'POST /admin/authorize',
  'POST /reconciler/day', 'POST /reconciler/roll', 'POST /admin/resume', 'GET /version',
]);

function json(status, body) {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: {'cache-control': 'no-store', 'content-type': 'application/json'},
  });
}

function integer(value, minimum, maximum = Number.MAX_SAFE_INTEGER) {
  return Number.isSafeInteger(value) && value >= minimum && value <= maximum;
}

async function authorized(request, token) {
  if (!token || token.length < 32) return false;
  const [presented, expected] = await Promise.all([
    crypto.subtle.digest('SHA-256', encoder.encode(request.headers.get('authorization') || '')),
    crypto.subtle.digest('SHA-256', encoder.encode('Bearer ' + token)),
  ]);
  return crypto.subtle.timingSafeEqual(presented, expected);
}

async function readBody(request) {
  const reader = request.body?.getReader();
  if (!reader) throw new Error('body_required');
  const bytes = new Uint8Array(2048);
  let length = 0;
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      if (length + value.length > bytes.length) throw new Error('body_too_large');
      bytes.set(value, length);
      length += value.length;
    }
  } finally {
    await reader.cancel();
  }
  const value = JSON.parse(new TextDecoder().decode(bytes.subarray(0, length)));
  if (!value || Array.isArray(value) || typeof value !== 'object') throw new Error('object_required');
  return value;
}

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    const route = request.method + ' ' + path;
    if (!routes.has(route)) return json(404, {error: 'not_found'});
    // Public, no state: lets the runner send bounded-usage completions only to a ledger that understands them.
    if (route === 'GET /version') return json(200, {bounded_usage: true, reconciler: true, upper_bound_settlement: true});
    const admin = path.startsWith('/admin/');
    const automatic = path.startsWith('/automatic/');
    const reconciler = path.startsWith('/reconciler/');
    const token = automatic ? env.AZURE_LEDGER_AUTOMATION : reconciler ? env.AZURE_LEDGER_RECONCILER
      : admin ? env.AZURE_LEDGER_ADMIN : env.AZURE_LEDGER_PILOT;
    if (path !== '/health' || request.headers.has('authorization')) {
      const others = [env.AZURE_LEDGER_ADMIN, env.AZURE_LEDGER_PILOT,
        ...(reconciler ? [env.AZURE_LEDGER_AUTOMATION] : [])];
      if (env.AZURE_LEDGER_ADMIN === env.AZURE_LEDGER_PILOT || ((automatic || reconciler) && others.includes(token))) {
        return json(503, {error: 'distinct_tokens_required'});
      }
      if (!await authorized(request, token)) {
        return json(403, {error: 'unauthorized'});
      }
    }
    return env.LEDGER.get(env.LEDGER.idFromName('original-azure-account')).fetch(request);
  },
};

export class AzureBudgetLedger {
  constructor(context, env) {
    this.storage = context.storage;
    this.sql = context.storage.sql;
    this.configured = typeof env.AZURE_LEDGER_PILOT === 'string' &&
      env.AZURE_LEDGER_PILOT.length >= 32 && typeof env.AZURE_LEDGER_ADMIN === 'string' &&
      env.AZURE_LEDGER_ADMIN.length >= 32 && env.AZURE_LEDGER_ADMIN !== env.AZURE_LEDGER_PILOT;
    this.sql.exec(`
      CREATE TABLE IF NOT EXISTS credit_snapshot (
        id INTEGER PRIMARY KEY CHECK(id=1), balance_microeur INTEGER NOT NULL,
        max_eur_per_usd_micros INTEGER NOT NULL, billed_at_snapshot INTEGER NOT NULL,
        expires_at INTEGER NOT NULL, evidence TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS credit_origin (
        id INTEGER PRIMARY KEY CHECK(id=1), attested_at INTEGER NOT NULL, attested_day TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS automation_policy (
        id INTEGER PRIMARY KEY CHECK(id=1), model TEXT NOT NULL, ceiling INTEGER NOT NULL,
        comparison_review_sha256 TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS allocation_authorization (
        name TEXT PRIMARY KEY, model TEXT NOT NULL, ceiling INTEGER NOT NULL, evidence TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS reservation (
        run TEXT PRIMARY KEY, ceiling INTEGER NOT NULL, reserved_microeur INTEGER NOT NULL,
        billed INTEGER, billed_microeur INTEGER, evidence TEXT
      );
    `);
    if (!this.sql.exec('PRAGMA table_info(reservation)').toArray().some(row => row.name === 'allocation')) {
      this.sql.exec("ALTER TABLE reservation ADD COLUMN allocation TEXT NOT NULL DEFAULT 'pilot'");
    }
    const columns = new Set(this.sql.exec('PRAGMA table_info(reservation)').toArray().map(row => row.name));
    if (!columns.has('automatic_model')) this.sql.exec('ALTER TABLE reservation ADD COLUMN automatic_model TEXT');
    if (!columns.has('packet_review_sha256')) this.sql.exec('ALTER TABLE reservation ADD COLUMN packet_review_sha256 TEXT');
    this.sql.exec('CREATE UNIQUE INDEX IF NOT EXISTS unique_reservation_allocation ON reservation(allocation)');
    for (const column of ['provisional_microusd', 'input_tokens', 'output_tokens', 'completed_at', 'usage_conflict',
                          'unknown_calls', 'unknown_reserved_microusd']) {
      if (!columns.has(column)) this.sql.exec(`ALTER TABLE reservation ADD COLUMN ${column} INTEGER`);
    }
    this.sql.exec(`
      CREATE TABLE IF NOT EXISTS reconciled_day (
        day TEXT PRIMARY KEY, billed_microusd INTEGER NOT NULL, billed_microeur INTEGER NOT NULL,
        evidence_sha256 TEXT NOT NULL, runs INTEGER NOT NULL, unattributed_microusd INTEGER NOT NULL,
        reconciled_at INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS automation_pause (id INTEGER PRIMARY KEY CHECK(id=1), reason TEXT NOT NULL, at INTEGER NOT NULL);
    `);
  }

  first(query, ...values) {
    return this.sql.exec(query, ...values).toArray()[0];
  }

  async fetch(request) {
    const route = request.method + ' ' + new URL(request.url).pathname;
    let body;
    if (request.method === 'POST') {
      try {
        body = await readBody(request);
      } catch {
        return json(400, {error: 'invalid_body'});
      }
    }
    return this.storage.transactionSync(() => this.apply(route, body, Date.now()));
  }

  apply(route, body, now) {
    const denied = error => json(409, {error});
    const snapshot = this.first('SELECT * FROM credit_snapshot WHERE id = 1');
    if (snapshot) {
      for (const row of this.sql.exec(`SELECT run, provisional_microusd, reserved_microeur FROM reservation
          WHERE billed IS NULL AND automatic_model IS NOT NULL AND completed_at IS NOT NULL
            AND usage_conflict IS NULL AND completed_at <= ?`, now - BOUND_SETTLE_AFTER_MS).toArray()) {
        const eur = Math.min(row.reserved_microeur,
          Math.ceil(row.provisional_microusd * snapshot.max_eur_per_usd_micros / SCALE));
        this.sql.exec('UPDATE reservation SET billed = ?, billed_microeur = ?, evidence = ? WHERE run = ?',
          row.provisional_microusd, eur, UPPER_BOUND + 'tokens-at-uncached-tariff', row.run);
      }
    }
    const pending = this.sql.exec('SELECT * FROM reservation WHERE billed IS NULL ORDER BY run').toArray();
    const open = pending.find(row => row.completed_at === null || row.usage_conflict !== null);
    const totals = this.first(`SELECT COALESCE(SUM(billed), 0) AS usd,
      COALESCE(SUM(billed_microeur), 0) AS eur FROM reservation`);
    const reserveUsd = pending.reduce((total, row) => total + row.ceiling, 0);
    const reserveEur = pending.reduce((total, row) => total + row.reserved_microeur, 0);
    const overrun = this.first(`SELECT 1 FROM reservation WHERE billed > ceiling
      OR billed_microeur > reserved_microeur LIMIT 1`);
    const ready = this.configured && snapshot && snapshot.expires_at > now;
    const available = snapshot
      ? snapshot.balance_microeur - EUR_RESERVE - (totals.eur - snapshot.billed_at_snapshot) - reserveEur
      : 0;
    const usdAvailable = CUMULATIVE_CAP - totals.usd - reserveUsd;

    switch (route) {
      case 'GET /health':
        return json(ready ? 204 : 503);
      case 'GET /admin/status':
        return json(200, {
          credit_ready: Boolean(ready),
          credit_expires_at: snapshot ? new Date(snapshot.expires_at).toISOString() : null,
          available_above_reserve_microeur: Math.max(0, available),
          open_run: open ? {run: open.run, ceiling: open.ceiling, reserved_microeur: open.reserved_microeur} : null,
          available_microusd: Math.max(0, usdAvailable),
          pending_billing: pending.filter(row => row.completed_at !== null).map(row => ({
            run: row.run, provisional_microusd: row.provisional_microusd,
            reserved_microusd: row.ceiling, reserved_microeur: row.reserved_microeur,
          })),
          exposure_overrun: Boolean(overrun),
          automation_enabled: Boolean(this.first('SELECT 1 FROM automation_policy WHERE id = 1')),
          pilot_claimed: Boolean(this.first("SELECT 1 FROM reservation WHERE allocation = 'pilot'")),
          evidence_test_claimed: Boolean(this.first("SELECT 1 FROM reservation WHERE allocation = 'historical-evidence-v1'")),
          bounded_runs: pending.filter(row => row.unknown_calls > 0).map(row => ({
            run: row.run, unknown_calls: row.unknown_calls, unknown_reserved_microusd: row.unknown_reserved_microusd,
          })),
          automation_paused: this.first('SELECT reason FROM automation_pause WHERE id = 1')?.reason ?? null,
          last_reconciled_day: this.first('SELECT MAX(day) AS day FROM reconciled_day')?.day ?? null,
          upper_bound_settled: this.first('SELECT COUNT(*) AS n FROM reservation WHERE evidence LIKE ?', UPPER_BOUND + '%').n,
        });
      case 'POST /admin/credit': {
        const {balance_microeur, max_eur_per_usd_micros, expires_at, evidence} = body;
        const expiry = typeof expires_at === 'string' && /(?:Z|[+-]\d{2}:\d{2})$/.test(expires_at)
          ? Date.parse(expires_at) : NaN;
        if (!integer(balance_microeur, EUR_RESERVE, 1_000_000_000) ||
            !integer(max_eur_per_usd_micros, SCALE, 10 * SCALE) ||
            !integer(expiry, now + 1, now + SNAPSHOT_MAX_AGE) ||
            typeof evidence !== 'string' || !evidence.trim() || evidence.length > 200) {
          return denied('current_credit_and_rate_evidence_required');
        }
        // Completed-but-unbilled runs stay fully reserved and are billed after the snapshot, so they are counted
        // against the new balance (conservative). Only a run still in flight blocks the refresh.
        if (open) return denied('another_run_is_unreconciled');
        this.sql.exec('INSERT OR REPLACE INTO credit_snapshot VALUES (1, ?, ?, ?, ?, ?)',
          balance_microeur, max_eur_per_usd_micros, totals.eur, expiry, evidence.trim());
        this.sql.exec('INSERT OR REPLACE INTO credit_origin VALUES (1, ?, ?)', now, new Date(now).toISOString().slice(0, 10));
        return json(200, {credit_ready: this.configured});
      }
      case 'POST /admin/authorize': {
        const {allocation, model, microusd, evidence} = body;
        if (typeof allocation !== 'string' || !/^historical-[a-z0-9][a-z0-9-]{0,40}$/.test(allocation) ||
            ALLOCATION_CAPS.has(allocation) || !TARIFF_MULTIPLIER.has(model) ||
            !integer(microusd, 1, CUMULATIVE_CAP) || typeof evidence !== 'string' ||
            !evidence.trim() || evidence.length > 200) return denied('invalid_allocation_authorization');
        const result = this.sql.exec(`INSERT INTO allocation_authorization VALUES (?, ?, ?, ?)
          ON CONFLICT(name) DO NOTHING`, allocation, model, microusd, evidence.trim());
        if (!result.rowsWritten) return denied('allocation_already_authorized');
        return json(201, {authorized: true});
      }
      case 'POST /admin/automation': {
        if (body.enabled === false) {
          this.sql.exec('DELETE FROM automation_policy WHERE id = 1');
          return json(200, {enabled: false});
        }
        const {enabled, model, microusd, comparison_review_sha256, accepted_articles} = body;
        if (enabled !== true || !TARIFF_MULTIPLIER.has(model) || !integer(microusd, 1, AUTOMATIC_BATCH_CAP) || !integer(accepted_articles, 1, 100) ||
            typeof comparison_review_sha256 !== 'string' || !digestPattern.test(comparison_review_sha256)) {
          return denied('invalid_automation_policy');
        }
        const comparisons = [
          [body.nano_run, NANO, 'historical-comparison-nano-%'],
          [body.mini_run, 'gpt-4.1-mini-2025-04-14', 'historical-comparison-mini-%'],
        ];
        const confirmed = comparisons.every(([run, expectedModel, pattern]) => typeof run === 'string' &&
          Boolean(this.first(`SELECT 1 FROM reservation AS r
            JOIN allocation_authorization AS a ON a.name = r.allocation
            WHERE r.run = ? AND a.model = ? AND r.allocation LIKE ?
              AND r.completed_at IS NOT NULL AND r.usage_conflict IS NULL AND r.billed IS NOT NULL`,
          run, expectedModel, pattern)));
        if (!confirmed || open || overrun) return denied('reconciled_comparison_required');
        this.sql.exec('INSERT OR REPLACE INTO automation_policy VALUES (1, ?, ?, ?)',
          model, microusd, comparison_review_sha256);
        return json(200, {enabled: true});
      }
      case 'POST /automatic/reserve':
      case 'POST /reserve': {
        const {run, microusd} = body;
        const automatic = route === 'POST /automatic/reserve';
        let allocation = body.allocation ?? 'pilot';
        let policy;
        if (automatic) {
          const {model, evidence_sha256, packet_review_sha256} = body;
          policy = this.first('SELECT * FROM automation_policy WHERE id = 1');
          const pause = this.first('SELECT reason FROM automation_pause WHERE id = 1');
          if (pause) return denied('automation_paused: ' + pause.reason);
          if (!policy || model !== policy.model ||
              ![evidence_sha256, packet_review_sha256].every(digest => typeof digest === 'string' && digestPattern.test(digest))) {
            return denied('reviewed_automatic_allocation_required');
          }
          allocation = 'auto:' + evidence_sha256;
        }
        if (typeof run !== 'string' || !runPattern.test(run) || !integer(microusd, 1)) {
          return json(400, {error: 'invalid_reservation'});
        }
        if (!ready) return denied('current_credit_required');
        if (open) return denied(open.run === run ? 'run_already_reserved' : 'another_run_is_unreconciled');
        if (typeof allocation !== 'string' || (!automatic && allocation.startsWith('auto:'))) {
          return json(400, {error: 'invalid_reservation'});
        }
        const ceiling = policy?.ceiling ?? ALLOCATION_CAPS.get(allocation) ?? this.first(
          'SELECT ceiling FROM allocation_authorization WHERE name = ?', allocation
        )?.ceiling;
        if (!ceiling || microusd > ceiling ||
            this.first('SELECT 1 FROM reservation WHERE allocation = ? OR run = ?', allocation, run)) {
          return denied('budget_exhausted');
        }
        if (allocation !== 'pilot' && !this.first("SELECT 1 FROM reservation WHERE allocation = 'pilot' AND billed IS NOT NULL")) {
          return denied('settled_pilot_required');
        }
        if (overrun) return denied('previous_billing_exceeded_reservation');
        if (microusd > usdAvailable) return denied('cumulative_budget_exhausted');
        const reserved = Math.ceil(microusd * snapshot.max_eur_per_usd_micros / SCALE);
        if (reserved > available) return denied('eur_reserve_would_be_breached');
        this.sql.exec(`INSERT INTO reservation (run, ceiling, reserved_microeur, allocation, automatic_model, packet_review_sha256)
          VALUES (?, ?, ?, ?, ?, ?)`, run, microusd, reserved, allocation,
          policy?.model ?? null, automatic ? body.packet_review_sha256 : null);
        return json(201, {run, reserved_microusd: microusd, reserved_microeur: reserved});
      }
      case 'POST /automatic/complete':
      case 'POST /complete': {
        const {run, model, input_tokens, output_tokens, known_calls} = body;
        const unknownCalls = body.unknown_calls ?? 0;

        const row = pending.find(entry => entry.run === run);
        if (!row || row.allocation === 'pilot' || Boolean(row.automatic_model) !== (route === 'POST /automatic/complete')) return denied('no_completion_eligible_run');
        if (row.usage_conflict !== null) return denied('completion_usage_conflicts');
        // Recovery of a run that stopped without a usage report: charge the whole reservation (the largest
        // amount the run could have spent), so nothing is ever under-counted.
        const atReservation = body.bound_at_reservation === true;
        if (atReservation && (unknownCalls < 1 || known_calls !== 0 || input_tokens !== 0 || output_tokens !== 0)) {
          return denied('verified_usage_required');
        }
        const unknownReserved = atReservation ? row.ceiling : (body.unknown_reserved_microusd ?? 0);
        const expected = row.automatic_model ?? (row.allocation === 'historical-evidence-v1' ? NANO : this.first(
          'SELECT model FROM allocation_authorization WHERE name = ?', row.allocation
        )?.model);
        const bounded = unknownCalls > 0;
        if (model !== expected || !TARIFF_MULTIPLIER.has(model) ||
            !integer(known_calls, bounded ? 0 : 1, MAX_KNOWN_CALLS) ||
            !integer(unknownCalls, 0, MAX_UNKNOWN_CALLS) || !integer(unknownReserved, bounded ? 1 : 0, row.ceiling) ||
            (!bounded && unknownReserved !== 0) ||
            (route === 'POST /complete' && bounded) ||
            !integer(input_tokens, known_calls ? 1 : 0, 1_000_000) || !integer(output_tokens, 0, 1_000_000) ||
            (!known_calls && (input_tokens || output_tokens))) {
          return denied('verified_usage_required');
        }
        // Uncached upper estimate for the confirmed calls, plus the pre-call worst case of every call whose usage
        // is unknown, in micro-USD. The authorized hold remains untouched until billing reconciliation.
        const provisional = Math.ceil(TARIFF_MULTIPLIER.get(model) * (input_tokens + 4 * output_tokens) / 10) + unknownReserved;
        if (provisional > row.ceiling) return denied('usage_exceeds_reservation');
        if (row.completed_at !== null) {
          if (row.input_tokens !== input_tokens || row.output_tokens !== output_tokens ||
              (row.unknown_calls ?? 0) !== unknownCalls || (row.unknown_reserved_microusd ?? 0) !== unknownReserved) {
            this.sql.exec('UPDATE reservation SET usage_conflict = ? WHERE run = ?', now, run);
            return denied('completion_usage_conflicts');
          }
        } else {
          this.sql.exec(`UPDATE reservation SET provisional_microusd=?, input_tokens=?,
            output_tokens=?, completed_at=?, unknown_calls=?, unknown_reserved_microusd=? WHERE run=?`,
          provisional, input_tokens, output_tokens, now, unknownCalls, unknownReserved, run);
        }
        return json(200, {completed: true, provisional_microusd: provisional, reserved_microusd: row.ceiling});
      }
      case 'POST /admin/settle':
      case 'POST /admin/reconcile': {
        const {evidence} = body;
        const rows = route === 'POST /admin/settle' ? [body] : body.runs;
        if (!Array.isArray(rows) || !rows.length || rows.length > 20 ||
            typeof evidence !== 'string' || !evidence.trim() || evidence.length > 200) {
          return denied('billing_evidence_required');
        }
        const seen = new Set();
        for (const row of rows) {
          if (!row || typeof row.run !== 'string' || !runPattern.test(row.run) ||
              !integer(row.billed_microusd, 0, 1_000_000_000) || !integer(row.billed_microeur, 0, 1_000_000_000) ||
              seen.has(row.run)) return denied('billing_evidence_required');
          if (!pending.some(entry => entry.run === row.run)) return denied('no_open_reservation');
          seen.add(row.run);
        }
        for (const row of rows) {
          this.sql.exec('UPDATE reservation SET billed = ?, billed_microeur = ?, evidence = ? WHERE run = ?',
            row.billed_microusd, row.billed_microeur, evidence.trim(), row.run);
        }
        return json(200, route === 'POST /admin/settle' ? {settled: true} : {settled: rows.length});
      }
      case 'POST /reconciler/day': {
        // Actual Azure debit for one UTC usage day, read by the reconciler from Azure Cost Management (read-only
        // access) for the dedicated OpenAI resource. Settles every completed automatic run of that day exactly once.
        const {day, billed_microusd, billed_microeur, evidence_sha256} = body;
        const start = typeof day === 'string' && dayPattern.test(day) ? Date.parse(day + 'T00:00:00Z') : NaN;
        if (!integer(start, 0) || new Date(start).toISOString().slice(0, 10) !== day ||
            !integer(billed_microusd, 0, 100_000_000) || !integer(billed_microeur, 0, 100_000_000) ||
            typeof evidence_sha256 !== 'string' || !digestPattern.test(evidence_sha256)) {
          return denied('billing_evidence_required');
        }
        const end = start + 24 * 60 * 60 * 1000;
        if (end + RECONCILE_MIN_AGE_MS > now) return denied('billing_day_not_final');
        const prior = this.first('SELECT * FROM reconciled_day WHERE day = ?', day);
        if (prior) {
          // Idempotent replay; a different amount for a settled day is never applied twice.
          return prior.billed_microusd === billed_microusd && prior.billed_microeur === billed_microeur &&
            prior.evidence_sha256 === evidence_sha256
            ? json(200, {settled: prior.runs, replay: true}) : denied('day_already_reconciled');
        }
        // Runs still open (reserved but not completed) on that day would be missed: wait for them.
        if (pending.some(row => row.completed_at === null && row.automatic_model)) return denied('run_still_open');
        // Runs held at their reservation or settled at their upper bound are both replaced by the actual debit.
        const rows = this.sql.exec(`SELECT * FROM reservation WHERE automatic_model IS NOT NULL
          AND completed_at IS NOT NULL AND usage_conflict IS NULL AND completed_at >= ? AND completed_at < ?
          AND (billed IS NULL OR evidence LIKE ?) ORDER BY run`, start, end, UPPER_BOUND + '%').toArray();
        const estimate = rows.reduce((total, row) => total + row.provisional_microusd, 0);
        // Pro-rata split of the day's debit by provisional estimate; no run is billed above its own estimate,
        // any excess is kept on an unattributed row so the totals stay exact.
        const attributedUsd = Math.min(billed_microusd, estimate);
        const share = (amount, total) => {
          const parts = rows.map(row => total ? Math.floor(amount * row.provisional_microusd / total) : 0);
          let rest = amount - parts.reduce((a, b) => a + b, 0);
          for (let i = 0; rest > 0 && rows.length; i = (i + 1) % rows.length, rest--) parts[i] += 1;
          return parts;
        };
        const usd = share(attributedUsd, estimate);
        const attributedEur = billed_microusd ? Math.ceil(billed_microeur * attributedUsd / billed_microusd) : 0;
        const eur = share(Math.min(attributedEur, billed_microeur), estimate);
        const evidence = 'azure-cost-management:' + day + ':' + evidence_sha256.slice(0, 16);
        rows.forEach((row, i) => this.sql.exec(
          'UPDATE reservation SET billed = ?, billed_microeur = ?, evidence = ? WHERE run = ?',
          usd[i], eur[i], evidence, row.run));
        const extraUsd = billed_microusd - attributedUsd;
        const extraEur = billed_microeur - eur.reduce((a, b) => a + b, 0);
        if (extraUsd > 0 || extraEur > 0) {
          this.sql.exec(`INSERT INTO reservation (run, ceiling, reserved_microeur, billed, billed_microeur, evidence,
            allocation) VALUES (?, ?, ?, ?, ?, ?, ?)`, 'unattributed:' + day, extraUsd, extraEur, extraUsd, extraEur,
          evidence, 'unattributed:' + day);
        }
        this.sql.exec('INSERT INTO reconciled_day VALUES (?, ?, ?, ?, ?, ?, ?)', day, billed_microusd,
          billed_microeur, evidence_sha256, rows.length, extraUsd, now);
        if (extraUsd > UNATTRIBUTED_PAUSE_MICROUSD) {
          this.sql.exec('INSERT OR REPLACE INTO automation_pause VALUES (1, ?, ?)',
            `unattributed Azure cost of ${extraUsd} micro-USD on ${day}`, now);
        }
        return json(200, {settled: rows.length, billed_microusd, unattributed_microusd: extraUsd});
      }
      case 'POST /reconciler/roll': {
        // Extend (never raise) the credit snapshot while the real subscription spend is fully explained by the
        // ledger. `subscription_cost_microeur` is the whole subscription's actual cost from the attestation day
        // through a final day, read-only from Azure Cost Management; spend the ledger does not know about means
        // the attested balance may be wrong, so the snapshot is left to expire and the owner re-attests.
        const {through_day, subscription_cost_microeur, evidence_sha256} = body;
        if (body.probe === true) {
          // Where the cost window must start: the day the owner last attested the balance.
          const at = this.first('SELECT * FROM credit_origin WHERE id = 1')?.attested_day ??
            (snapshot ? new Date(snapshot.expires_at - SNAPSHOT_MAX_AGE).toISOString().slice(0, 10) : null);
          return json(200, {attested_day: at, credit_expires_at: snapshot ? new Date(snapshot.expires_at).toISOString() : null});
        }
        const through = typeof through_day === 'string' && dayPattern.test(through_day) ? Date.parse(through_day + 'T00:00:00Z') : NaN;
        if (!snapshot || !integer(through, 0) || !integer(subscription_cost_microeur, 0, 1_000_000_000) ||
            typeof evidence_sha256 !== 'string' || !digestPattern.test(evidence_sha256)) {
          return denied('billing_evidence_required');
        }
        const origin = this.first('SELECT * FROM credit_origin WHERE id = 1')
          ?? {attested_at: snapshot.expires_at - SNAPSHOT_MAX_AGE,
              attested_day: new Date(snapshot.expires_at - SNAPSHOT_MAX_AGE).toISOString().slice(0, 10)};
        if (now - origin.attested_at > ROLL_MAX_AGE) return denied('owner_reattestation_required');
        if (through + 24 * 60 * 60 * 1000 + RECONCILE_MIN_AGE_MS > now) return denied('billing_day_not_final');
        if (snapshot.expires_at <= now) return denied('snapshot_already_expired');
        const known = totals.eur - snapshot.billed_at_snapshot;
        if (subscription_cost_microeur > known + ROLL_TOLERANCE_MICROEUR) return denied('unexplained_subscription_spend');
        const expiry = Math.min(now + SNAPSHOT_MAX_AGE, origin.attested_at + ROLL_MAX_AGE);
        if (expiry > snapshot.expires_at) {
          this.sql.exec('UPDATE credit_snapshot SET expires_at = ? WHERE id = 1', expiry);
          this.sql.exec('INSERT OR REPLACE INTO credit_origin VALUES (1, ?, ?)', origin.attested_at, origin.attested_day);
        }
        return json(200, {credit_expires_at: new Date(Math.max(expiry, snapshot.expires_at)).toISOString(),
          attested_day: origin.attested_day});
      }
      case 'POST /admin/resume': {
        const {evidence} = body;
        if (typeof evidence !== 'string' || !evidence.trim() || evidence.length > 200) return denied('evidence_required');
        this.sql.exec('DELETE FROM automation_pause WHERE id = 1');
        return json(200, {resumed: true});
      }
      default:
        return json(404, {error: 'not_found'});
    }
  }
}

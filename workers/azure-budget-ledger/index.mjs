const EUR_RESERVE = 5_000_000;
const CUMULATIVE_CAP = 5_500_000;
const AUTOMATIC_BATCH_CAP = 250_000;
// One model call per article; a reviewed packet holds at most 100 articles.
const MAX_KNOWN_CALLS = 100;
const digestPattern = /^[a-f0-9]{64}$/;
const NANO = 'gpt-4.1-nano-2025-04-14';
const TARIFF_MULTIPLIER = new Map([[NANO, 1], ['gpt-4.1-mini-2025-04-14', 4]]);
const ALLOCATION_CAPS = new Map([['pilot', 100_000], ['historical-evidence-v1', 10_000]]);
const SCALE = 1_000_000;
const SNAPSHOT_MAX_AGE = 48 * 60 * 60 * 1000;
const encoder = new TextEncoder();
const runPattern = /^[a-zA-Z0-9._:/-]{1,160}$/;
const routes = new Set([
  'GET /health', 'POST /reserve', 'GET /admin/status',
  'POST /automatic/reserve', 'POST /automatic/complete', 'POST /automatic/hold', 'POST /admin/automation',
  'POST /admin/credit', 'POST /admin/settle', 'POST /complete', 'POST /admin/reconcile', 'POST /admin/authorize',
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
    const admin = path.startsWith('/admin/');
    const automatic = path.startsWith('/automatic/');
    const token = automatic ? env.AZURE_LEDGER_AUTOMATION
      : admin ? env.AZURE_LEDGER_ADMIN : env.AZURE_LEDGER_PILOT;
    if (path !== '/health' || request.headers.has('authorization')) {
      if (env.AZURE_LEDGER_ADMIN === env.AZURE_LEDGER_PILOT || (automatic &&
          (token === env.AZURE_LEDGER_ADMIN || token === env.AZURE_LEDGER_PILOT))) {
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
    for (const column of ['provisional_microusd', 'input_tokens', 'output_tokens', 'completed_at', 'usage_conflict', 'known_calls']) {
      if (!columns.has(column)) this.sql.exec(`ALTER TABLE reservation ADD COLUMN ${column} INTEGER`);
    }
    if (!columns.has('hold_evidence')) this.sql.exec('ALTER TABLE reservation ADD COLUMN hold_evidence TEXT');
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
    const pending = this.sql.exec('SELECT * FROM reservation WHERE billed IS NULL ORDER BY run').toArray();
    const open = pending.find(row => row.usage_conflict !== null || (row.completed_at === null && !row.hold_evidence));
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
          held_unknown_usage: pending.filter(row => row.hold_evidence).map(row => ({
            run: row.run, reserved_microusd: row.ceiling, reserved_microeur: row.reserved_microeur,
            evidence_sha256: row.hold_evidence,
          })),
          exposure_overrun: Boolean(overrun),
          automation_enabled: Boolean(this.first('SELECT 1 FROM automation_policy WHERE id = 1')),
          pilot_claimed: Boolean(this.first("SELECT 1 FROM reservation WHERE allocation = 'pilot'")),
          evidence_test_claimed: Boolean(this.first("SELECT 1 FROM reservation WHERE allocation = 'historical-evidence-v1'")),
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
        if (pending.length) return denied('another_run_is_unreconciled');
        this.sql.exec('INSERT OR REPLACE INTO credit_snapshot VALUES (1, ?, ?, ?, ?, ?)',
          balance_microeur, max_eur_per_usd_micros, totals.eur, expiry, evidence.trim());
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
      case 'POST /automatic/hold': {
        const {run, evidence_sha256, http_status} = body;
        const row = typeof run === 'string' && runPattern.test(run)
          ? this.first('SELECT * FROM reservation WHERE run = ?', run) : null;
        if (!row?.automatic_model || row.billed !== null || row.completed_at !== null || row.usage_conflict !== null ||
            typeof evidence_sha256 !== 'string' || !digestPattern.test(evidence_sha256) ||
            ![408, 429, 500, 502, 503, 504].includes(http_status)) return denied('unconfirmed_transient_receipt_required');
        if (row.hold_evidence && row.hold_evidence !== evidence_sha256) return denied('hold_evidence_conflicts');
        // Full USD and EUR ceilings remain included in exposure until attributable settlement.
        this.sql.exec('UPDATE reservation SET hold_evidence = ? WHERE run = ?', evidence_sha256, run);
        return json(200, {held: true, reserved_microusd: row.ceiling, reserved_microeur: row.reserved_microeur});
      }
      case 'POST /automatic/complete':
      case 'POST /complete': {
        const {run, model, input_tokens, output_tokens, known_calls} = body;
        const row = typeof run === 'string' && runPattern.test(run)
          ? this.first('SELECT * FROM reservation WHERE run = ?', run) : null;
        if (!row || row.allocation === 'pilot' || Boolean(row.automatic_model) !== (route === 'POST /automatic/complete')) return denied('no_completion_eligible_run');
        if (row.usage_conflict !== null) return denied('completion_usage_conflicts');
        const expected = row.automatic_model ?? (row.allocation === 'historical-evidence-v1' ? NANO : this.first(
          'SELECT model FROM allocation_authorization WHERE name = ?', row.allocation
        )?.model);
        if (model !== expected || !TARIFF_MULTIPLIER.has(model) || !integer(known_calls, 1, MAX_KNOWN_CALLS) ||
            !integer(input_tokens, 1, 1_000_000) || !integer(output_tokens, 0, 1_000_000)) {
          return denied('verified_usage_required');
        }
        // Uncached upper estimate, in micro-USD. The authorized hold remains untouched.
        const provisional = Math.ceil(TARIFF_MULTIPLIER.get(model) * (input_tokens + 4 * output_tokens) / 10);
        if (provisional > row.ceiling) return denied('usage_exceeds_reservation');
        if (row.completed_at !== null) {
          if (row.input_tokens !== input_tokens || row.output_tokens !== output_tokens ||
              (row.known_calls !== null && row.known_calls !== known_calls)) {
            if (row.billed === null) this.sql.exec('UPDATE reservation SET usage_conflict = ? WHERE run = ?', now, run);
            return denied('completion_usage_conflicts');
          }
        } else {
          if (row.billed !== null) return denied('no_completion_eligible_run');
          this.sql.exec(`UPDATE reservation SET provisional_microusd=?, input_tokens=?,
            output_tokens=?, completed_at=?, known_calls=? WHERE run=?`, provisional, input_tokens, output_tokens, now, known_calls, run);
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
          const prior = this.first('SELECT billed, billed_microeur, evidence FROM reservation WHERE run = ?', row.run);
          if (!prior) return denied('no_open_reservation');
          if (prior.billed !== null && (prior.billed !== row.billed_microusd ||
              prior.billed_microeur !== row.billed_microeur || prior.evidence !== evidence.trim())) {
            return denied('settlement_conflicts_with_recorded_receipt');
          }
          seen.add(row.run);
        }
        for (const row of rows) {
          this.sql.exec('UPDATE reservation SET billed = ?, billed_microeur = ?, evidence = ? WHERE run = ? AND billed IS NULL',
            row.billed_microusd, row.billed_microeur, evidence.trim(), row.run);
        }
        return json(200, route === 'POST /admin/settle' ? {settled: true} : {settled: rows.length});
      }
      default:
        return json(404, {error: 'not_found'});
    }
  }
}

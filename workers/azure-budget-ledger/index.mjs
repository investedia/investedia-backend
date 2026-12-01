const EUR_RESERVE = 5_000_000;
const ALLOCATION_CAPS = new Map([['pilot', 100_000], ['historical-evidence-v1', 10_000]]);
const SCALE = 1_000_000;
const SNAPSHOT_MAX_AGE = 48 * 60 * 60 * 1000;
const encoder = new TextEncoder();
const runPattern = /^[a-zA-Z0-9._:/-]{1,160}$/;
const routes = new Set([
  'GET /health', 'POST /reserve', 'GET /admin/status',
  'POST /admin/credit', 'POST /admin/settle',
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
    if (path !== '/health' || request.headers.has('authorization')) {
      if (env.AZURE_LEDGER_ADMIN === env.AZURE_LEDGER_PILOT) {
        return json(503, {error: 'distinct_tokens_required'});
      }
      if (!await authorized(request, admin ? env.AZURE_LEDGER_ADMIN : env.AZURE_LEDGER_PILOT)) {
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
      CREATE TABLE IF NOT EXISTS reservation (
        run TEXT PRIMARY KEY, ceiling INTEGER NOT NULL, reserved_microeur INTEGER NOT NULL,
        billed INTEGER, billed_microeur INTEGER, evidence TEXT
      );
    `);
    if (!this.sql.exec('PRAGMA table_info(reservation)').toArray().some(row => row.name === 'allocation')) {
      this.sql.exec("ALTER TABLE reservation ADD COLUMN allocation TEXT NOT NULL DEFAULT 'pilot'");
    }
    this.sql.exec('CREATE UNIQUE INDEX IF NOT EXISTS unique_reservation_allocation ON reservation(allocation)');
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
    const open = this.first('SELECT * FROM reservation WHERE billed IS NULL LIMIT 1');
    const totals = this.first(`SELECT COALESCE(SUM(billed), 0) AS usd,
      COALESCE(SUM(billed_microeur), 0) AS eur FROM reservation`);
    const ready = this.configured && snapshot && snapshot.expires_at > now;
    const available = snapshot
      ? snapshot.balance_microeur - EUR_RESERVE - (totals.eur - snapshot.billed_at_snapshot)
      : 0;

    switch (route) {
      case 'GET /health':
        return json(ready ? 204 : 503);
      case 'GET /admin/status':
        return json(200, {
          credit_ready: Boolean(ready),
          credit_expires_at: snapshot ? new Date(snapshot.expires_at).toISOString() : null,
          available_above_reserve_microeur: Math.max(0, available),
          open_run: open ? {run: open.run, ceiling: open.ceiling, reserved_microeur: open.reserved_microeur} : null,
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
        if (open) return denied('another_run_is_unreconciled');
        this.sql.exec('INSERT OR REPLACE INTO credit_snapshot VALUES (1, ?, ?, ?, ?, ?)',
          balance_microeur, max_eur_per_usd_micros, totals.eur, expiry, evidence.trim());
        return json(200, {credit_ready: this.configured});
      }
      case 'POST /reserve': {
        const {run, microusd, allocation = 'pilot'} = body;
        if (typeof run !== 'string' || !runPattern.test(run) || !integer(microusd, 1)) {
          return json(400, {error: 'invalid_reservation'});
        }
        if (!ready) return denied('current_credit_required');
        if (open) return denied(open.run === run ? 'run_already_reserved' : 'another_run_is_unreconciled');
        if (!ALLOCATION_CAPS.has(allocation) || microusd > ALLOCATION_CAPS.get(allocation) ||
            this.first('SELECT 1 FROM reservation WHERE allocation = ? OR run = ?', allocation, run)) {
          return denied('budget_exhausted');
        }
        if (allocation !== 'pilot' && !this.first("SELECT 1 FROM reservation WHERE allocation = 'pilot' AND billed IS NOT NULL")) {
          return denied('settled_pilot_required');
        }
        if (totals.usd + microusd > 5_500_000) return denied('cumulative_budget_exhausted');
        const reserved = Math.ceil(microusd * snapshot.max_eur_per_usd_micros / SCALE);
        if (reserved > available) return denied('eur_reserve_would_be_breached');
        this.sql.exec('INSERT INTO reservation (run, ceiling, reserved_microeur, allocation) VALUES (?, ?, ?, ?)',
          run, microusd, reserved, allocation);
        return json(201, {run, reserved_microusd: microusd, reserved_microeur: reserved});
      }
      case 'POST /admin/settle': {
        const {run, billed_microusd, billed_microeur, evidence} = body;
        if (typeof run !== 'string' || !runPattern.test(run) || !integer(billed_microusd, 0) ||
            !integer(billed_microeur, 0) || typeof evidence !== 'string' ||
            !evidence.trim() || evidence.length > 200) return denied('billing_evidence_required');
        if (open?.run !== run) return denied('no_open_reservation');
        this.sql.exec('UPDATE reservation SET billed = ?, billed_microeur = ?, evidence = ? WHERE run = ?',
          billed_microusd, billed_microeur, evidence.trim(), run);
        return json(200, {settled: true});
      }
      default:
        return json(404, {error: 'not_found'});
    }
  }
}

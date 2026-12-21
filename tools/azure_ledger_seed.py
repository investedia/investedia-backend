#!/usr/bin/env python3
"""Operator tool for the Azure budget ledger Worker. Run from an operator terminal, or by .github/workflows/azure-ledger-admin.yml
(--public-log) after the owner approves each action.

  status     read-only: prints the non-secret admin status.
  credit     seeds the credit snapshot from a VERIFIED Azure credit balance. Refuses without --balance-eur,
             --evidence-date, --evidence and --confirm SEED-LEDGER; refuses while any reservation is unbilled;
             keeps the EUR 5 reserve (the Worker enforces it too); the snapshot expires at most 47 h after sending and
             at most 48 h after the evidence date.
  settle     records an attributed billed amount for one run (--confirm SETTLE).
  reconcile  posts a reviewed proposal file in batches of at most 20 runs to /admin/reconcile (--confirm RECONCILE),
             e.g. docs/azure-reconcile-2026-12-08.json after checking it against the Azure usage export.
  authorize  authorises one named historical-* allocation (--confirm AUTHORIZE). Grants no funds by itself.

Every write prints the exact JSON first and sends nothing with --dry-run. The admin token is read from the
AZURE_LEDGER_ADMIN environment variable or asked for without echo; it is never printed. Amounts are converted to
integer millionths: balances are rounded DOWN, billed charges are rounded UP. Stdlib only."""
import argparse, datetime as dt, getpass, json, os, re, sys, urllib.error, urllib.request
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR

LEDGER_URL = 'https://investedia-azure-budget-ledger.adonaykabeya10.workers.dev'
EUR_RESERVE_MICRO = 5_000_000          # fixed in workers/azure-budget-ledger/index.mjs
CUMULATIVE_CAP_MICROUSD = 5_500_000    # fixed in workers/azure-budget-ledger/index.mjs
SNAPSHOT_MAX_HOURS = 47                # the Worker accepts at most 48 h; keep one hour of margin
ALLOCATION = re.compile(r'^historical-[a-z0-9][a-z0-9-]{0,40}$')
RUN = re.compile(r'^[a-zA-Z0-9._:/-]{1,160}$')
ERROR_CODE = re.compile(r'[a-z_]{1,64}')
MODELS = ('gpt-4.1-nano-2025-04-14', 'gpt-4.1-mini-2025-04-14')
CONFIRM = {'credit': 'SEED-LEDGER', 'settle': 'SETTLE', 'reconcile': 'RECONCILE', 'authorize': 'AUTHORIZE'}


class Refused(Exception):
    pass


def micro(amount, rounding, what):
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise Refused(f'{what} must be a plain number')
    if not value.is_finite() or value < 0:
        raise Refused(f'{what} must be a non-negative amount')
    return int((value * 1_000_000).to_integral_value(rounding))


def evidence_text(evidence):
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence.strip()) > 200:
        raise Refused('evidence must be 1 to 200 characters naming where the figure came from')
    return evidence.strip()


def credit_payload(balance_eur, evidence_date, evidence, now, max_eur_per_usd='1.0'):
    """Build the /admin/credit body. `now` is an aware UTC datetime."""
    evidence = evidence_text(evidence)
    balance = micro(balance_eur, ROUND_FLOOR, 'balance')
    if balance <= EUR_RESERVE_MICRO:
        raise Refused('the verified balance must be above the EUR 5 reserve, or nothing could be spent')
    if balance > 1_000_000_000:
        raise Refused('balance above EUR 1000 is outside the ledger range; check the figure')
    rate = micro(max_eur_per_usd, ROUND_CEILING, 'max EUR per USD')
    if not 1_000_000 <= rate <= 10_000_000:
        raise Refused('max EUR per USD must be between 1.0 (the ledger minimum) and 10')
    try:
        day = dt.date.fromisoformat(evidence_date)
    except (TypeError, ValueError):
        raise Refused('evidence date must be YYYY-MM-DD')
    start = dt.datetime.combine(day, dt.time(0, 0), dt.timezone.utc)
    if start > now:
        raise Refused('evidence date is in the future')
    expires = min(now + dt.timedelta(hours=SNAPSHOT_MAX_HOURS), start + dt.timedelta(hours=48))
    if expires <= now + dt.timedelta(hours=1):
        raise Refused('balance evidence is older than 47 hours: read the balance again in the Azure portal')
    expires = expires.replace(microsecond=0)
    return {'balance_microeur': balance, 'max_eur_per_usd_micros': rate,
            'expires_at': expires.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'evidence': evidence_text(f'{evidence_date} {evidence}')}


def settle_payload(run, billed_usd, billed_eur, evidence):
    if not isinstance(run, str) or not RUN.match(run):
        raise Refused('run must look like investedia/investedia-backend/<run id>/<attempt>')
    return {'run': run, 'billed_microusd': micro(billed_usd, ROUND_CEILING, 'billed USD'),
            'billed_microeur': micro(billed_eur, ROUND_CEILING, 'billed EUR'), 'evidence': evidence_text(evidence)}


def reconcile_batches(proposal, evidence):
    """Turn a proposal file into /admin/reconcile bodies of at most 20 runs, re-validating every row."""
    evidence = evidence_text(evidence)
    batches, seen = [], set()
    for batch in proposal.get('batches') or []:
        if not isinstance(batch, list) or not 1 <= len(batch) <= 20:
            raise Refused('each batch must hold 1 to 20 runs')
        rows = []
        for row in batch:
            body = settle_payload(row.get('run'), Decimal(row.get('billed_microusd', -1)) / 1_000_000,
                                  Decimal(row.get('billed_microeur', -1)) / 1_000_000, evidence)
            if body['run'] in seen:
                raise Refused('run listed twice: ' + body['run'])
            seen.add(body['run'])
            rows.append({k: body[k] for k in ('run', 'billed_microusd', 'billed_microeur')})
        batches.append({'evidence': evidence, 'runs': rows})
    if not batches:
        raise Refused('the proposal file has no batches')
    return batches


def authorize_payload(allocation, model, max_usd, evidence):
    if not isinstance(allocation, str) or not ALLOCATION.match(allocation):
        raise Refused('allocation must look like historical-<name>')
    if model not in MODELS:
        raise Refused('model must be one of ' + ', '.join(MODELS))
    amount = micro(max_usd, ROUND_FLOOR, 'max USD')
    if not 1 <= amount <= CUMULATIVE_CAP_MICROUSD:
        raise Refused('max USD must be above zero and at most the $5.50 cumulative cap')
    return {'allocation': allocation, 'model': model, 'microusd': amount, 'evidence': evidence_text(evidence)}


def unsettled(status):
    """Reasons the ledger would refuse a new credit snapshot (or that need attention first)."""
    problems = []
    if status.get('open_run'):
        problems.append('open run ' + str(status['open_run'].get('run')))
    for row in status.get('pending_billing') or []:
        problems.append('pending billing ' + str(row.get('run')))
    for row in status.get('held_unknown_usage') or []:
        problems.append('held unknown usage ' + str(row.get('run')))
    if status.get('exposure_overrun'):
        problems.append('a billed amount exceeded its reservation')
    return problems


class Ledger:
    def __init__(self, url, token, opener=None):
        if not url.startswith('https://'):
            raise Refused('ledger URL must be https')
        self.url, self.token = url.rstrip('/'), token
        self.open = opener or urllib.request.urlopen

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json',
            'User-Agent': 'Investedia-Ledger-Operator/1.0'})
        try:
            with self.open(req, timeout=30) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read().decode('utf-8', 'replace')
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {'error': raw[:200]}


SHOWN = ('credit_ready', 'credit_expires_at', 'available_above_reserve_microeur', 'available_microusd', 'open_run',
         'pending_billing', 'held_unknown_usage', 'exposure_overrun', 'pilot_claimed', 'automation_enabled')


def execute(args, ledger, out=print, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    code, status = ledger.call('GET', '/admin/status')
    if code != 200 or not isinstance(status, dict):
        raise Refused(f'admin status answered HTTP {code}: check the URL and the admin token')
    out(json.dumps({k: status.get(k) for k in SHOWN}, indent=1))
    if args.cmd == 'status':
        return 0
    if args.confirm != CONFIRM[args.cmd]:
        raise Refused(f'--confirm {CONFIRM[args.cmd]} is required')
    if args.cmd == 'credit':
        problems = unsettled(status)
        if problems:
            raise Refused('settle these first (the ledger refuses a new snapshot while they exist): ' + '; '.join(problems))
        body, path = credit_payload(args.balance_eur, args.evidence_date, args.evidence, now, args.max_eur_per_usd), '/admin/credit'
        spendable = (body['balance_microeur'] - EUR_RESERVE_MICRO) / 1e6
        out(f'Spendable above the EUR 5 reserve: EUR {spendable:.2f} (still capped at $5.50 cumulative, minus what is billed or held).')
    elif args.cmd == 'settle':
        body, path = settle_payload(args.run, args.billed_usd, args.billed_eur, args.evidence), '/admin/settle'
    elif args.cmd == 'reconcile':
        with open(args.file) as f:
            batches = reconcile_batches(json.load(f), args.evidence)
        total = sum(r['billed_microusd'] for b in batches for r in b['runs'])
        out(f'{len(batches)} batches, {sum(len(b["runs"]) for b in batches)} runs, {total} micro-USD in total')
        for body in batches:
            out(f'POST /admin/reconcile {json.dumps(body)}')
            getattr(ledger, 'note', lambda *_: None)('/admin/reconcile', body)
            if args.dry_run:
                continue
            code, result = ledger.call('POST', '/admin/reconcile', body)
            out(f'HTTP {code} {json.dumps(result)}')
            if code != 200:
                return 1
        if args.dry_run:
            out('Dry run: nothing was sent.')
        return 0
    else:
        body, path = authorize_payload(args.allocation, args.model, args.max_usd, args.evidence), '/admin/authorize'
    out(f'POST {path} {json.dumps(body)}')
    getattr(ledger, 'note', lambda *_: None)(path, body)
    if args.dry_run:
        out('Dry run: nothing was sent.')
        return 0
    code, result = ledger.call('POST', path, body)
    out(f'HTTP {code} {json.dumps(result)}')
    if code not in (200, 201):
        return 1
    code, status = ledger.call('GET', '/admin/status')
    out(json.dumps({k: (status or {}).get(k) for k in SHOWN}, indent=1))
    return 0


class Recorder:
    """Wraps a Ledger and keeps what was planned and answered, for the public-log summary."""
    def __init__(self, ledger):
        self.ledger, self.calls, self.planned = ledger, [], []

    def note(self, path, body):
        self.planned.append((path, body))

    def call(self, method, path, body=None):
        code, result = self.ledger.call(method, path, body)
        self.calls.append((method, path, code, result))
        return code, result


def safe_status(status):
    """Readiness fields only. Never the EUR availability, which reveals the credit balance."""
    status = status if isinstance(status, dict) else {}
    return {'credit_ready': status.get('credit_ready'), 'credit_expires_at': status.get('credit_expires_at'),
            'open_run': status.get('open_run') is not None, 'pending_billing': len(status.get('pending_billing') or []),
            'held_unknown_usage': len(status.get('held_unknown_usage') or []),
            'exposure_overrun': status.get('exposure_overrun'), 'pilot_claimed': status.get('pilot_claimed'),
            'automation_enabled': status.get('automation_enabled'), 'available_microusd': status.get('available_microusd')}


def safe_body(path, body):
    """What a public log may show about a request: no credit balance; run spend and allocation ceilings are public data."""
    if path == '/admin/credit':
        return {'expires_at': body['expires_at'], 'max_eur_per_usd_micros': body['max_eur_per_usd_micros']}
    if path == '/admin/settle':
        return {k: body[k] for k in ('run', 'billed_microusd', 'billed_microeur')}
    if path == '/admin/reconcile':
        return {'runs': len(body['runs']), 'total_microusd': sum(r['billed_microusd'] for r in body['runs'])}
    if path == '/admin/authorize':
        return {k: body[k] for k in ('allocation', 'model', 'microusd')}
    return {}


def public_lines(args, recorder, rc, refused=None):
    lines = [f'action: {args.cmd}; dry run: {bool(getattr(args, "dry_run", False))}']
    for method, path, code, result in recorder.calls:
        error = result.get('error') if isinstance(result, dict) else None
        if error is not None and not (isinstance(error, str) and ERROR_CODE.fullmatch(error)):
            error = 'non-JSON error'  # free text could carry figures; only the ledger's own codes are printed
        line = f'{method} {path}: HTTP {code}' + (f' ({error})' if error else '')
        if path == '/admin/status' and code == 200:
            line += ' ' + json.dumps(safe_status(result))
        lines.append(line)
    for path, body in recorder.planned:
        lines.append(f'request {path}: ' + json.dumps(safe_body(path, body)))
    if refused:
        lines.append('Refused: ' + refused)
    lines.append('result: ' + {0: 'success', 1: 'ledger refused the request', 2: 'refused before sending'}.get(rc, 'error'))
    return lines


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ledger-url', default=os.environ.get('LEDGER_URL') or LEDGER_URL)
    ap.add_argument('--public-log', action='store_true',
                    help='for Actions: print only HTTP codes, refusal codes, counts and readiness; never the credit balance')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status')
    c = sub.add_parser('credit', help='seed the credit snapshot from a verified balance')
    c.add_argument('--balance-eur', required=True, help='remaining credit in EUR exactly as the Azure portal shows it')
    c.add_argument('--evidence-date', required=True, help='UTC date the balance was read, YYYY-MM-DD')
    c.add_argument('--evidence', required=True, help='where the figure came from (max 200 characters with the date)')
    c.add_argument('--max-eur-per-usd', default='1.0', help='upper bound for the EUR/USD conversion (ledger minimum 1.0)')
    s = sub.add_parser('settle', help='record the billed amount of one run')
    s.add_argument('--run', required=True)
    s.add_argument('--billed-usd', required=True)
    s.add_argument('--billed-eur', required=True)
    s.add_argument('--evidence', required=True)
    r = sub.add_parser('reconcile', help='post a reviewed reconciliation proposal in batches of 20')
    r.add_argument('--file', required=True)
    r.add_argument('--evidence', required=True, help='what the figures were checked against (max 200 characters)')
    a = sub.add_parser('authorize', help='authorise one historical-* allocation')
    a.add_argument('--allocation', required=True)
    a.add_argument('--model', required=True, choices=MODELS)
    a.add_argument('--max-usd', required=True)
    a.add_argument('--evidence', required=True)
    for p in (c, s, r, a):
        p.add_argument('--confirm', default='')
        p.add_argument('--dry-run', action='store_true')
    return ap


def main_public(args):
    recorder, refused = None, None
    try:
        if args.cmd != 'status' and args.confirm != CONFIRM[args.cmd]:
            raise Refused(f'--confirm {CONFIRM[args.cmd]} is required; nothing was sent')
        token = os.environ.get('AZURE_LEDGER_ADMIN', '')
        if len(token) < 32:
            raise Refused('AZURE_LEDGER_ADMIN is missing or too short')
        recorder = Recorder(Ledger(args.ledger_url, token))
        rc = execute(args, recorder, out=lambda *_: None)
    except Refused as e:
        rc, refused = 2, str(e)
    except Exception as e:  # never print a traceback or URL in a public log
        rc, refused = 3, 'unexpected ' + type(e).__name__
    for line in public_lines(args, recorder or Recorder(None), rc, refused):
        print(line)
    return rc


def main(argv=None):
    args = parser().parse_args(argv)
    if args.public_log:
        return main_public(args)
    try:
        if args.cmd != 'status' and args.confirm != CONFIRM[args.cmd]:
            raise Refused(f'--confirm {CONFIRM[args.cmd]} is required; nothing was sent')
        token = os.environ.get('AZURE_LEDGER_ADMIN') or getpass.getpass('Ledger admin token: ')
        if len(token) < 32:
            raise Refused('admin token missing or too short')
        return execute(args, Ledger(args.ledger_url, token))
    except Refused as e:
        print('Refused: ' + str(e), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())

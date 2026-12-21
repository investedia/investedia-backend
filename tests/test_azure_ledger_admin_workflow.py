"""Ledger admin workflow: dispatch-only on main, confirm word checked before any ledger contact, admin token only in
env, public log without the credit balance, token or ledger URL."""
import datetime as dt, importlib.util, io, json, os, pathlib, shutil, subprocess, tempfile, unittest
from contextlib import redirect_stdout
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/azure-ledger-admin.yml'
spec = importlib.util.spec_from_file_location('azure_ledger_seed_admin', ROOT / 'tools/azure_ledger_seed.py')
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)
TOKEN = 'a' * 64
URL = 'https://ledger.example.invalid'
STATUS = {'credit_ready': True, 'credit_expires_at': '2026-12-19T00:00:00Z', 'available_above_reserve_microeur': 53_123_456,
          'available_microusd': 4_280_000, 'open_run': None, 'pending_billing': [], 'held_unknown_usage': [],
          'exposure_overrun': False, 'pilot_claimed': True, 'automation_enabled': False}


class FakeLedger:
    instances = []

    def __init__(self, url, token, opener=None):
        self.url, self.token, self.posts = url, token, []
        FakeLedger.instances.append(self)

    def call(self, method, path, body=None):
        if method == 'GET':
            return 200, dict(STATUS)
        self.posts.append((path, body))
        return (201 if path == '/admin/authorize' else 200), {'ok': True}


def argparse_ns(cmd):
    import argparse
    return argparse.Namespace(cmd=cmd, dry_run=False)


def public(argv, env=None):
    FakeLedger.instances = []
    buf = io.StringIO()
    with mock.patch.object(seed, 'Ledger', FakeLedger), mock.patch.dict(os.environ, env or {'AZURE_LEDGER_ADMIN': TOKEN, 'LEDGER_URL': URL}), \
            redirect_stdout(buf):
        rc = seed.main(['--public-log'] + argv)
    return rc, buf.getvalue()


class PublicLog(unittest.TestCase):
    def assert_clean(self, text):
        for secret in (TOKEN, URL, 'ledger.example', '53123456', '53.12', 'available_above_reserve'):
            self.assertNotIn(secret, text)

    def test_credit_never_shows_the_balance(self):
        # Today's UTC date: the tool rightly refuses balance evidence older than 47 hours, so a fixed date expires.
        today = dt.datetime.now(dt.timezone.utc).date().isoformat()
        rc, text = public(['credit', '--balance-eur', '31.4321', '--evidence-date', today,
                           '--evidence', 'portal Credits page', '--confirm', 'SEED-LEDGER'])
        self.assertEqual(rc, 0)
        self.assertIn('POST /admin/credit: HTTP 200', text)
        self.assertIn('expires_at', text)
        for needle in ('31.4321', '31432100', '31,43', '26432100'):
            self.assertNotIn(needle, text)
        self.assert_clean(text)

    def test_status_shows_readiness_and_counts_only(self):
        rc, text = public(['status'])
        self.assertEqual(rc, 0)
        self.assertIn('"pending_billing": 0', text)
        self.assertIn('"open_run": false', text)
        self.assert_clean(text)

    def test_dry_run_sends_nothing_and_summarises(self):
        rc, text = public(['reconcile', '--file', str(ROOT / 'docs/azure-reconcile-2026-12-08.json'),
                           '--evidence', 'checked', '--confirm', 'RECONCILE', '--dry-run'])
        self.assertEqual(rc, 0)
        self.assertEqual(FakeLedger.instances[0].posts, [])
        self.assertEqual(text.count('request /admin/reconcile'), 7)
        self.assert_clean(text)

    def test_wrong_confirm_or_missing_token_refuses_before_contact(self):
        rc, text = public(['settle', '--run', 'investedia/investedia-backend/48084630425/1', '--billed-usd', '0.002125',
                           '--billed-eur', '0.002125', '--evidence', 'x', '--confirm', 'yes'])
        self.assertEqual(rc, 2)
        self.assertEqual(FakeLedger.instances, [])
        rc, text = public(['status'], env={'AZURE_LEDGER_ADMIN': '', 'LEDGER_URL': URL})
        self.assertEqual(rc, 2)
        self.assertEqual(FakeLedger.instances, [])
        self.assert_clean(text)

    def test_non_json_error_bodies_are_not_printed(self):
        class TextError(FakeLedger):
            def call(self, method, path, body=None):
                if method == 'GET':
                    return 200, dict(STATUS)
                # Ledger.call wraps a non-JSON body as {'error': <first 200 characters>}
                return 502, {'error': '<html>Bad gateway: balance 31.4321 EUR, upstream 10.0.0.7</html>'}
        buf = io.StringIO()
        with mock.patch.object(seed, 'Ledger', TextError), mock.patch.dict(os.environ, {'AZURE_LEDGER_ADMIN': TOKEN}), \
                redirect_stdout(buf):
            rc = seed.main(['--public-log', 'authorize', '--allocation', 'historical-pilot-4', '--model',
                            'gpt-4.1-mini-2025-04-14', '--max-usd', '0.015', '--evidence', 'ok', '--confirm', 'AUTHORIZE'])
        text = buf.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn('POST /admin/authorize: HTTP 502 (non-JSON error)', text)
        for needle in ('31.4321', 'Bad gateway', '10.0.0.7', 'html'):
            self.assertNotIn(needle, text)
        lines = seed.public_lines(argparse_ns('status'), type('R', (), {'calls': [('POST', '/admin/settle', 409, {'error': 'budget_exhausted'}),
                                                                                ('POST', '/admin/settle', 409, {'error': 'A' * 3}),
                                                                                ('POST', '/admin/settle', 409, {'error': 7})],
                                                                      'planned': []})(), 1)
        self.assertIn('POST /admin/settle: HTTP 409 (budget_exhausted)', lines)
        self.assertEqual(sum('(non-JSON error)' in line for line in lines), 2)

    def test_unexpected_errors_print_no_traceback(self):
        def boom(*a, **k):
            raise OSError('connect to ' + URL + ' failed')
        buf = io.StringIO()
        with mock.patch.object(seed, 'Ledger', boom), mock.patch.dict(os.environ, {'AZURE_LEDGER_ADMIN': TOKEN}), redirect_stdout(buf):
            rc = seed.main(['--public-log', 'status'])
        self.assertEqual(rc, 3)
        self.assert_clean(buf.getvalue())


class Workflow(unittest.TestCase):
    def setUp(self):
        self.wf = yaml.safe_load(WORKFLOW.read_text())
        self.job = self.wf['jobs']['admin']
        self.steps = self.job['steps']

    def test_trigger_branch_permissions_concurrency(self):
        self.assertEqual(list(self.wf[True]), ['workflow_dispatch'])
        self.assertIn("github.ref == 'refs/heads/main'", self.job['if'])
        self.assertEqual(self.wf['permissions'], {'contents': 'read'})
        self.assertEqual(self.wf['concurrency']['cancel-in-progress'], False)
        inputs = self.wf[True]['workflow_dispatch']['inputs']
        self.assertLessEqual(len(inputs), 10)
        self.assertEqual(inputs['dry_run']['default'], True)
        self.assertEqual(inputs['action']['options'], ['status', 'settle', 'reconcile', 'credit', 'authorize'])
        self.assertNotIn('upload-artifact', json.dumps(self.steps))

    def test_admin_token_only_in_the_tool_step_env(self):
        users = [s for s in self.steps if 'secrets.AZURE_LEDGER_ADMIN' in json.dumps(s)]
        tool = next(s for s in self.steps if 'azure_ledger_seed.py' in s.get('run', ''))
        self.assertEqual(tool['env']['AZURE_LEDGER_ADMIN'], '${{ secrets.AZURE_LEDGER_ADMIN }}')
        self.assertIn('--public-log', tool['run'])
        self.assertIn('::add-mask::$LEDGER_URL', tool['run'])
        for s in users:
            self.assertNotIn('secrets.AZURE_LEDGER_ADMIN', s.get('run', ''))
        check = self.steps[0]
        self.assertEqual(check['env']['HAS_ADMIN'], "${{ secrets.AZURE_LEDGER_ADMIN != '' }}")

    def test_amounts_and_evidence_never_in_step_env(self):
        # Actions prints each step's env values in the log, so the balance must not travel through env.
        for s in self.steps:
            env = json.dumps(s.get('env', {}))
            for name in ('amount_eur', 'amount_usd', 'evidence', 'target'):
                self.assertNotIn('inputs.' + name, env)
                self.assertNotIn('inputs.' + name, s.get('run', ''))
        first = self.steps[0]['run']
        self.assertLess(first.index('::add-mask::$AMOUNT_EUR'), first.index('TARGET="$(field target)"'))

    @unittest.skipUnless(shutil.which('bash') and shutil.which('jq'), 'bash and jq needed')
    def test_check_step_rejects_wrong_confirm_before_any_ledger_step(self):
        script = self.steps[0]['run']
        cases = [('settle', 'SEED-LEDGER', {'target': '48084630425/1', 'amount_usd': '0.002125', 'amount_eur': '0.002125', 'evidence': 'x'}, 1),
                 ('settle', 'SETTLE', {'target': '48084630425/1', 'amount_usd': '0.002125', 'amount_eur': '0.002125', 'evidence': 'x'}, 0),
                 ('settle', 'SETTLE', {'target': '48084630425', 'amount_usd': '1', 'amount_eur': '1', 'evidence': 'x'}, 1),
                 ('credit', 'SEED-LEDGER', {'amount_eur': '31.5', 'evidence_date': '2026-12-17', 'evidence': 'portal'}, 0),
                 ('credit', 'SEED-LEDGER', {'amount_eur': '31.5', 'evidence_date': '17/12', 'evidence': 'portal'}, 1),
                 ('reconcile', 'RECONCILE', {'target': '../secrets.json', 'evidence': 'x'}, 1),
                 ('authorize', 'AUTHORIZE', {'target': 'historical-pilot-4', 'amount_usd': '0.015', 'evidence': 'x'}, 0),
                 ('authorize', 'AUTHORIZE', {'target': 'historical-pilot-4', 'amount_usd': '0.015', 'evidence': ''}, 1),
                 ('status', 'STATUS', {}, 0), ('status', 'status', {}, 1)]
        for action, confirm, fields, want in cases:
            with tempfile.TemporaryDirectory() as d:
                event = pathlib.Path(d) / 'event.json'
                event.write_text(json.dumps({'inputs': fields}))
                env = {'PATH': os.environ['PATH'], 'REF': 'refs/heads/main', 'ACTION': action, 'CONFIRM': confirm,
                       'HAS_ADMIN': 'true', 'GITHUB_EVENT_PATH': str(event)}
                p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
                self.assertEqual(p.returncode != 0, bool(want), (action, confirm, fields, p.stdout, p.stderr))
                if action == 'credit':
                    self.assertIn('::add-mask::31.5', p.stdout)


if __name__ == '__main__':
    unittest.main()

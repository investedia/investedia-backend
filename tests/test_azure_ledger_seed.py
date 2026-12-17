"""Ledger operator tool: refuses without verified balance, evidence date and confirm word; keeps the EUR 5 reserve;
refuses while reservations are unbilled; rounds balances down and charges up. Deploy workflow: no allocation or seed."""
import argparse, datetime as dt, importlib.util, json, pathlib, unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('azure_ledger_seed', ROOT / 'tools/azure_ledger_seed.py')
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)
NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
CLEAN = {'credit_ready': False, 'open_run': None, 'pending_billing': [], 'held_unknown_usage': [], 'exposure_overrun': False}


class FakeLedger:
    def __init__(self, status=None):
        self.status, self.posts = dict(CLEAN, **(status or {})), []

    def call(self, method, path, body=None):
        if method == 'GET':
            return 200, self.status
        self.posts.append((path, body))
        return (201 if path == '/admin/authorize' else 200), {'ok': True}


def args(cmd, **kw):
    base = {'cmd': cmd, 'confirm': seed.CONFIRM.get(cmd, ''), 'dry_run': False, 'max_eur_per_usd': '1.0'}
    base.update(kw)
    return argparse.Namespace(**base)


class Credit(unittest.TestCase):
    def test_payload_rounds_down_and_expires_within_48h_of_evidence(self):
        body = seed.credit_payload('20.2299999', '2026-12-17', 'Azure portal Cost Management, Credits', NOW)
        self.assertEqual(body['balance_microeur'], 20_229_999)
        self.assertEqual(body['max_eur_per_usd_micros'], 1_000_000)
        self.assertEqual(body['expires_at'], '2026-12-19T00:00:00Z')  # evidence day 00:00 + 48 h is sooner than now + 47 h
        self.assertTrue(body['evidence'].startswith('2026-12-17 '))
        late = seed.credit_payload('10', '2026-12-17', 'portal', NOW.replace(hour=1))
        self.assertEqual(late['expires_at'], '2026-12-19T00:00:00Z')

    def test_refusals(self):
        cases = [('5', '2026-12-17', 'portal'), ('4.99', '2026-12-17', 'portal'), ('abc', '2026-12-17', 'portal'),
                 ('20', '2026-12-15', 'portal'), ('20', '2026-12-18', 'portal'), ('20', '17/12/2026', 'portal'),
                 ('20', '2026-12-17', ''), ('20', '2026-12-17', 'x' * 195), ('-1', '2026-12-17', 'portal'),
                 ('NaN', '2026-12-17', 'portal')]
        for balance, date, evidence in cases:
            with self.assertRaises(seed.Refused, msg=(balance, date)):
                seed.credit_payload(balance, date, evidence, NOW)
        with self.assertRaises(seed.Refused):
            seed.credit_payload('20', '2026-12-17', 'portal', NOW, max_eur_per_usd='0.93')

    def test_confirm_word_required_and_nothing_sent_without_it(self):
        ledger = FakeLedger()
        with self.assertRaises(seed.Refused):
            seed.execute(args('credit', confirm='yes', balance_eur='20', evidence_date='2026-12-17', evidence='portal'),
                         ledger, out=lambda *_: None, now=NOW)
        self.assertEqual(ledger.posts, [])
        self.assertEqual(seed.main(['credit', '--balance-eur', '20', '--evidence-date', '2026-12-17', '--evidence', 'p']), 2)

    def test_refuses_while_any_reservation_is_unbilled(self):
        for status in ({'open_run': {'run': 'r'}}, {'pending_billing': [{'run': 'r'}]},
                       {'held_unknown_usage': [{'run': 'r'}]}, {'exposure_overrun': True}):
            ledger = FakeLedger(status)
            with self.assertRaises(seed.Refused):
                seed.execute(args('credit', balance_eur='20', evidence_date='2026-12-17', evidence='portal'),
                             ledger, out=lambda *_: None, now=NOW)
            self.assertEqual(ledger.posts, [])

    def test_sends_one_credit_post_and_dry_run_sends_nothing(self):
        ledger = FakeLedger()
        seed.execute(args('credit', balance_eur='20', evidence_date='2026-12-17', evidence='portal', dry_run=True),
                     ledger, out=lambda *_: None, now=NOW)
        self.assertEqual(ledger.posts, [])
        lines = []
        self.assertEqual(seed.execute(args('credit', balance_eur='20', evidence_date='2026-12-17', evidence='portal'),
                                      ledger, out=lines.append, now=NOW), 0)
        self.assertEqual([p for p, _ in ledger.posts], ['/admin/credit'])
        self.assertTrue(any('EUR 15.00' in str(line) for line in lines))


class SettleAndAuthorize(unittest.TestCase):
    def test_settle_rounds_charges_up(self):
        body = seed.settle_payload('investedia/investedia-backend/48084630425/1', '0.0021241', '0.00212401', 'export')
        self.assertEqual((body['billed_microusd'], body['billed_microeur']), (2125, 2125))

    def test_reconcile_proposal_file_is_valid_and_batched(self):
        proposal = json.loads((ROOT / 'docs/azure-reconcile-2026-12-08.json').read_text())
        batches = seed.reconcile_batches(proposal, '8 Dec usage CSV checked')
        self.assertEqual([len(b['runs']) for b in batches], [20, 20, 20, 20, 20, 20, 13])
        self.assertEqual(sum(r['billed_microusd'] for b in batches for r in b['runs']), proposal['total_billed_microusd'])
        self.assertNotIn('investedia/investedia-backend/48084630425/1', json.dumps(batches))
        for audit in proposal['audit']:  # independent recomputation: tokens x Data Zone price, rounded up
            row = next(r for b in batches for r in b['runs'] if r['run'] == audit['run'])
            self.assertEqual(row['billed_microusd'], -(-(audit['input_tokens'] * 11 + audit['output_tokens'] * 44) // 100))
        ledger = FakeLedger()
        a = args('reconcile', file=str(ROOT / 'docs/azure-reconcile-2026-12-08.json'), evidence='checked')
        self.assertEqual(seed.execute(a, ledger, out=lambda *_: None, now=NOW), 0)
        self.assertEqual(len(ledger.posts), 7)
        with self.assertRaises(seed.Refused):
            seed.reconcile_batches({'batches': [batches[0]['runs'] * 2]}, 'x')

    def test_authorize_validates_name_model_and_cap(self):
        ok = seed.authorize_payload('historical-pilot-4', 'gpt-4.1-mini-2025-04-14', '0.015', 'owner approval')
        self.assertEqual(ok['microusd'], 15_000)
        for allocation, model, usd in (('pilot', 'gpt-4.1-mini-2025-04-14', '0.01'),
                                       ('historical-pilot-4', 'gpt-4o', '0.01'),
                                       ('historical-pilot-4', 'gpt-4.1-mini-2025-04-14', '6'),
                                       ('historical-pilot-4', 'gpt-4.1-mini-2025-04-14', '0')):
            with self.assertRaises(seed.Refused):
                seed.authorize_payload(allocation, model, usd, 'owner approval')


class DeployWorkflow(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / '.github/workflows/azure-ledger-deploy.yml'
        self.text = self.path.read_text()
        self.wf = yaml.safe_load(self.text)
        self.code = json.dumps(self.wf['jobs'])  # executable parts only, without the header comments

    def test_dispatch_only_main_only_confirm_word(self):
        self.assertEqual(list(self.wf[True]), ['workflow_dispatch'])
        self.assertIn("github.ref == 'refs/heads/main'", self.wf['jobs']['deploy']['if'])
        self.assertIn('DEPLOY-AZURE-LEDGER', self.text)

    def test_no_allocation_seed_reservation_or_settlement(self):
        for route in ('/admin/credit', '/admin/authorize', '/admin/settle', '/admin/reconcile', '/admin/automation',
                      '/reserve', '/complete', '-X POST', '--data'):
            self.assertNotIn(route, self.code)

    def test_tokens_go_through_stdin_only(self):
        store = next(s for s in self.wf['jobs']['deploy']['steps'] if s.get('name') == 'Store the three ledger tokens')
        self.assertIn("printf '%s' \"${!var}\" | npx --yes wrangler@4.170.0 secret put \"$name\"", store['run'])
        for name in ('AZURE_LEDGER_PILOT', 'AZURE_LEDGER_ADMIN', 'AZURE_LEDGER_AUTOMATION'):
            self.assertIn(name, store['run'])
            self.assertIn('secrets.' + name, json.dumps(store['env']))
        self.assertNotIn('set -x', self.text)


if __name__ == '__main__':
    unittest.main()

"""Four-call Azure pilot: hard worst-case bounds, one attempt per call, no spend beyond the reservation, workflow gates."""
import importlib.util, io, json, math, pathlib, random, re, tempfile, unittest, urllib.error

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('azure_history_pilot', ROOT / 'tools/azure_history_pilot.py')
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)
WORKFLOW = ROOT / '.github/workflows/azure-history-pilot.yml'
ENV = {'AZURE_OPENAI_ENDPOINT': 'https://example.invalid/', 'AZURE_OPENAI_API_KEY': 'k' * 32,
       'GITHUB_REPOSITORY': 'investedia/investedia-backend', 'GITHUB_RUN_ID': '1', 'GITHUB_RUN_ATTEMPT': '1'}
# Independent of the code under test: highest list price seen by the probe, USD per 1M tokens.
MAX_PRICE = {'gpt-4.1-nano': (0.11, 0.44), 'gpt-4.1-mini': (0.44, 1.76)}


class _Resp(io.BytesIO):
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False


class FakeAzure:
    """Each attempt: 'ok' (usage up to the request size and max_tokens), '500', '429' or 'timeout'."""
    def __init__(self, seq, model, draft=None):
        self.seq, self.model, self.requests, self.draft = list(seq), model, [], draft

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        kind = self.seq.pop(0) if self.seq else 'ok'
        if kind == 'ok':
            body = json.loads(req.data)
            t_in = min(len(req.data), random.randint(200, 1200))
            t_out = random.randint(1, body['max_tokens'])
            content = json.dumps(self.draft or {'headline': 'x', 'paragraphs': []})
            return _Resp(json.dumps({'id': 'chatcmpl-1', 'model': pilot.LEDGER_MODEL[self.model],
                                     'usage': {'prompt_tokens': t_in, 'completion_tokens': t_out},
                                     'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}).encode())
        if kind in ('500', '429'):
            raise urllib.error.HTTPError(req.full_url, int(kind), 'err', {}, io.BytesIO(b''))
        raise TimeoutError('timed out')


def prepared(model):
    tmp = tempfile.TemporaryDirectory()
    plan = pilot.prepare(model, tmp.name)
    (pathlib.Path(tmp.name) / 'reservation.json').write_text(json.dumps({'reserved_microusd': plan['microusd']}))
    return tmp, plan


class Bounds(unittest.TestCase):
    def test_exactly_four_items_and_worst_case_at_most_ten_cents(self):
        for model in pilot.LEDGER_MODEL:
            tmp, plan = prepared(model)
            with tmp:
                self.assertEqual(len(plan['calls']), 4)
                self.assertLessEqual(plan['microusd'], 100_000)
                pin, pout = MAX_PRICE[model]
                for call in plan['calls']:
                    body = (pathlib.Path(tmp.name) / 'requests' / f"{call['key']}.json").read_bytes()
                    self.assertEqual(len(body), call['bytes'])
                    self.assertEqual(json.loads(body)['max_tokens'], pilot.MAX_OUTPUT_TOKENS)
                    independent = math.ceil((len(body) + pilot.FRAMING_TOKENS) * pin + pilot.MAX_OUTPUT_TOKENS * pout)
                    self.assertGreaterEqual(call['worst_microusd'], independent)
                self.assertEqual(plan['microusd'], sum(c['worst_microusd'] for c in plan['calls']))

    def test_cap_holds_even_at_the_largest_allowed_requests(self):
        worst = 4 * pilot.worst_microusd('gpt-4.1-mini', pilot.MAX_REQUEST_BYTES)
        self.assertLessEqual(worst, pilot.TOTAL_CAP_MICROUSD)

    def test_oversized_request_is_refused_before_any_reservation(self):
        items = json.loads(pilot.ITEMS.read_text())
        items['items'][0]['facts']['F1'] = 'x' * (pilot.MAX_REQUEST_BYTES + 10)
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / 'items.json'
            path.write_text(json.dumps(items))
            with self.assertRaises(ValueError):
                pilot.prepare('gpt-4.1-mini', d, items_path=path)

    def test_items_are_licence_cleared_preferred_sources(self):
        doc = json.loads(pilot.ITEMS.read_text())
        families = {i['source_family'] for i in doc['items']}
        self.assertEqual(families, {'World Bank Projects & Operations', 'IATI', 'Federal Register', 'SEC EDGAR'})
        for i in doc['items']:
            self.assertEqual(i['rights_tier'], 'A')
            self.assertTrue(i['sources'] and i['attribution'] and re.fullmatch(r'[0-9a-f]{64}', i['origin']['record_sha256']))


class Run(unittest.TestCase):
    def run_pilot(self, seq, model='gpt-4.1-mini', draft=None):
        tmp, plan = prepared(model)
        fake = FakeAzure(seq, model, draft)
        with tmp:
            report = pilot.run(pathlib.Path(tmp.name) / 'plan.json', pathlib.Path(tmp.name) / 'reservation.json',
                               tmp.name, opener=fake, env=ENV)
            drafts = sorted(p.name for p in (pathlib.Path(tmp.name) / 'drafts').glob('*.json'))
        return plan, report, fake, drafts

    def test_four_successful_calls_and_usage_confirmed(self):
        plan, report, fake, drafts = self.run_pilot(['ok'] * 4)
        self.assertEqual(len(fake.requests), 4)
        self.assertEqual(drafts, ['P1.json', 'P2.json', 'P3.json', 'P4.json'])
        self.assertTrue(report['usage_confirmed'])
        self.assertEqual(report['calls'], 4)
        self.assertLessEqual(report['cost_usd_upper'] * 1e6, plan['microusd'])

    def test_any_failure_stops_without_retry_and_counts_worst_case(self):
        for _ in range(200):
            seq = [random.choice(['ok', 'ok', '500', '429', 'timeout']) for _ in range(6)]
            plan, report, fake, _ = self.run_pilot(seq)
            self.assertLessEqual(len(fake.requests), 4)
            self.assertLessEqual(math.ceil(report['cost_usd_upper'] * 1e6), plan['microusd'])
            failed = [s for s in seq[:len(fake.requests)] if s != 'ok']
            if failed:
                self.assertEqual(len(failed), 1)
                self.assertFalse(report['usage_confirmed'])
                self.assertEqual(report['unknown_attempts'], 1)

    def test_mismatched_reservation_makes_no_call(self):
        tmp, plan = prepared('gpt-4.1-nano')
        with tmp:
            (pathlib.Path(tmp.name) / 'reservation.json').write_text(json.dumps({'reserved_microusd': plan['microusd'] - 1}))
            fake = FakeAzure(['ok'] * 4, 'gpt-4.1-nano')
            with self.assertRaises(SystemExit):
                pilot.run(pathlib.Path(tmp.name) / 'plan.json', pathlib.Path(tmp.name) / 'reservation.json',
                          tmp.name, opener=fake, env=ENV)
            self.assertEqual(fake.requests, [])

    def test_changed_request_after_reservation_is_not_sent(self):
        tmp, plan = prepared('gpt-4.1-mini')
        with tmp:
            (pathlib.Path(tmp.name) / 'requests' / 'P1.json').write_bytes(b'{"messages": []}')
            fake = FakeAzure(['ok'] * 4, 'gpt-4.1-mini')
            report = pilot.run(pathlib.Path(tmp.name) / 'plan.json', pathlib.Path(tmp.name) / 'reservation.json',
                               tmp.name, opener=fake, env=ENV)
            self.assertEqual(fake.requests, [])
            self.assertFalse(report['usage_confirmed'])

    def test_invented_numbers_are_flagged(self):
        item = json.loads(pilot.ITEMS.read_text())['items'][3]
        draft = {'headline': 'Evertec stepped up share buybacks in fiscal 2015', 'summary': 'Evertec spent $55 million.',
                 'paragraphs': [{'text': 'Evertec spent $55 million, up from $26 million. ' * 8, 'facts': ['F1']},
                                {'text': 'Revenue was $374 million, or 14.7%. ' * 6, 'facts': ['F2']},
                                {'text': 'Shares rose 12% afterwards. ' * 4, 'facts': ['F9']}]}
        flags = pilot.check_draft(item, draft)
        self.assertIn('numbers_not_in_facts:12', flags)
        self.assertIn('paragraph_without_valid_fact_citation', flags)


class WorkflowGates(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()
        self.wf = yaml.safe_load(self.text)
        self.job = self.wf['jobs']['pilot']
        self.steps = self.job['steps']

    def test_dispatch_only_main_only_confirm_word(self):
        self.assertEqual(list(self.wf[True]), ['workflow_dispatch'])
        self.assertIn("github.ref == 'refs/heads/main'", self.job['if'])
        self.assertIn("inputs.confirm == 'RUN-AZURE-PILOT'", self.job['if'])
        self.assertEqual(self.wf['permissions'], {'contents': 'read'})

    def test_reservation_201_before_azure_secrets(self):
        names = [s.get('name', s.get('uses', '')) for s in self.steps]
        reserve = next(i for i, s in enumerate(self.steps) if 'Reserve' in s.get('name', ''))
        secret_steps = [i for i, s in enumerate(self.steps) if 'AZURE_OPENAI' in json.dumps(s.get('env', {}))]
        self.assertTrue(secret_steps, names)
        self.assertTrue(all(i > reserve for i in secret_steps))
        self.assertIn('historical-pilot-4', self.steps[reserve]['run'])
        self.assertIn('!= 201', self.steps[reserve]['run'])
        self.assertNotIn('if', self.steps[secret_steps[0]])  # skipped automatically when the reservation step fails

    def test_completion_posts_measured_usage(self):
        complete = next(s for s in self.steps if '/complete' in s.get('run', ''))
        self.assertEqual(complete.get('if'), 'always()')
        self.assertIn('usage_confirmed == true', complete['run'])


if __name__ == '__main__':
    unittest.main()

"""Company enrichment never starts an Azure attempt whose worst case could pass the cap, and counts unconfirmed attempts at worst case."""
import importlib.util, io, json, os, pathlib, random, unittest, urllib.error
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('company_enrich', ROOT / 'tools/company-enrich.py')
ce = importlib.util.module_from_spec(spec); spec.loader.exec_module(ce)


class Fake:
    """Plays Azure: each attempt is a success with real usage, a 5xx, a 429 or a timeout. Records the true worst-case spend."""
    def __init__(self, az, seq): self.az, self.seq, self.spent_upper = az, list(seq), 0.0
    def __call__(self, req, timeout=None):
        kind = self.seq.pop(0) if self.seq else 'ok'
        body = req.data; pi, po = ce.PRICES[self.az.model]; worst = (len(body) * pi + 6000 * po) / 1e6  # independent of the code under test
        if kind == 'ok':
            pin, pout = len(body) // 4, 900
            pi, po = ce.PRICES[self.az.model]; self.spent_upper += (pin * pi + pout * po) / 1e6
            payload = {'usage': {'prompt_tokens': pin, 'completion_tokens': pout}, 'choices': [{'message': {'content': '{"companies": []}'}}]}
            return io.BytesIO(json.dumps(payload).encode())
        if kind == '429':
            raise urllib.error.HTTPError(req.full_url, 429, 'rate', {}, io.BytesIO(b''))
        self.spent_upper += worst  # a 5xx or timeout may be billed up to the worst case
        if kind == '500':
            raise urllib.error.HTTPError(req.full_url, 500, 'err', {}, io.BytesIO(b''))
        raise TimeoutError('timed out')


class _Ctx(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


class Budget(unittest.TestCase):
    def run_until_stop(self, max_usd, seq, model='gpt-4.1-mini'):
        with mock.patch.dict(os.environ, {'AZURE_OPENAI_ENDPOINT': 'https://example.invalid', 'AZURE_OPENAI_API_KEY': 'k'}):
            az = ce.Azure(model, max_usd)
        fake = Fake(az, seq)
        opener = lambda req, timeout=None: _Ctx(fake(req, timeout).getvalue())
        with mock.patch.object(ce.urllib.request, 'urlopen', opener), mock.patch.object(ce.time, 'sleep', lambda s: None):
            for _ in range(10_000):
                try: az.ask('system ' * 200, 'user ' * 2000)
                except Exception as e:  # worst case: keep going after any failure (the real script stops on a non-RuntimeError)
                    if str(e) == 'budget_reached': break
                    continue
        return az, fake

    def test_never_exceeds_cap_even_with_failures(self):
        rng = random.Random(7)
        for trial in range(200):
            seq = [rng.choice(['ok', 'ok', 'ok', '500', 'timeout', '429']) for _ in range(400)]
            cap = rng.choice([0.02, 0.05, 0.1, 0.5, 1.0])
            az, fake = self.run_until_stop(cap, seq)
            self.assertLessEqual(fake.spent_upper, cap + 1e-12, (trial, cap))
            self.assertLessEqual(az.usd, cap + 1e-12)

    def test_cap_below_one_attempt_spends_nothing(self):
        az, fake = self.run_until_stop(0.001, ['ok'] * 5)
        self.assertEqual(az.calls, 0); self.assertEqual(fake.spent_upper, 0)

    def test_unconfirmed_attempts_are_counted(self):
        az, _ = self.run_until_stop(0.2, ['500', 'timeout', 'ok'])
        self.assertEqual(az.unknown_attempts, 2); self.assertGreater(az.unknown_usd, 0)

    def test_429_is_not_counted_as_spend(self):
        az, _ = self.run_until_stop(0.2, ['429', 'ok'])
        self.assertEqual(az.unknown_attempts, 0)


if __name__ == '__main__':
    unittest.main()

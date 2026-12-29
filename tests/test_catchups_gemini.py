"""Owner D21 (Dec 2026): the scheduled catch-ups write with the hourly robot's Gemini client, never the Claude key.
Offline only: fake transports, test-only keys, no network, nothing ingested."""
import copy, importlib.util, io, json, os, re, shutil, sys, tempfile, unittest, urllib.error
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('regional_d21', ROOT/'tools/regional-backfill.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
robot = m.robot
WF = ROOT/'.github/workflows'
ARTICLE = json.loads((ROOT/'tests/fixtures/regional-backfill/original-article.json').read_text())


class CatchUpWorkflowTests(unittest.TestCase):
    def setUp(self): self.text = (WF/'thin-recent.yml').read_text()

    def test_paused_while_cloudflare_publishes(self):
        self.assertIn("\n    if: vars.CLOUDFLARE_PRIORITY_NEWS_ENABLED != 'true'\n", self.text)

    def test_every_catch_up_start_uses_the_gemini_writer(self):
        starts = re.findall(r'gh workflow run (\S+)', self.text)
        self.assertEqual(starts, ['regional-backfill.yml', 'gdelt-backfill.yml'])  # review F1: one regional run per start
        self.assertEqual(re.findall(r'-f writer=(\S+)', self.text), ['gemini', 'gemini'])
        self.assertNotIn('writer=claude', self.text); self.assertNotIn('claude-', self.text)
        self.assertNotIn('ANTHROPIC', self.text)

    def test_call_caps_and_schedule_are_not_raised(self):
        self.assertEqual([int(x) for x in re.findall(r'-f gemini_calls=(\d+)', self.text)], [10, 15])  # was 10 + 10 + 15
        self.assertEqual(re.findall(r"cron: '([^']+)'", self.text), ['20 1,7,13,19 * * *'])  # same 4 starts a day
        self.assertEqual([int(x) for x in re.findall(r'-f batch_size=(\d+)', self.text)], [25, 25])
        self.assertEqual(re.findall(r'-f max_minutes=(\d+)', self.text), ['12'])

    def test_regional_start_waits_for_the_free_news_group_and_skips_otherwise(self):
        step = self.text[self.text.index('Start one thin-region'):self.text.index('Start the GDELT')]
        self.assertLess(step.index('tools/news_lock.py --wait-seconds 300'), step.index('gh workflow run regional-backfill.yml'))
        self.assertIn('skipped this time"; exit 0', step)

    def test_feed_sets_alternate_by_start_even_when_the_timer_is_late(self):
        step = self.text[self.text.index('Start one thin-region'):self.text.index('Start the GDELT')]
        pick = next(l.strip() for l in step.splitlines() if l.strip().startswith('if [ $(( (hour'))
        def feeds(hour):
            import subprocess
            return subprocess.run(['bash', '-c', 'hour=%d; %s; echo $feeds' % (hour, pick)], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual([feeds(h) for h in (1, 7, 13, 19)], ['extra-2026-11-12', 'extra-2026-11-17'] * 2)
        self.assertEqual([feeds(h) for h in (3, 9, 15, 21)], ['extra-2026-11-12', 'extra-2026-11-17'] * 2)  # 2 h late: same set

    def test_gemini_runs_get_only_the_gemini_secret(self):
        regional = (WF/'regional-backfill.yml').read_text()
        self.assertIn("GEMINI_API_KEY: ${{ inputs.writer == 'gemini' && secrets.GEMINI_API_KEY || '' }}", regional)
        self.assertIn("ANTHROPIC_API_KEY: ${{ inputs.writer != 'gemini' && secrets.ANTHROPIC_API_KEY || '' }}", regional)
        self.assertIn("if: inputs.writer != 'gemini'", regional)  # no Anthropic SDK install for Gemini runs
        self.assertIn('--max-minutes "$BACKFILL_MINUTES_INPUT"', regional)
        gdelt = (WF/'gdelt-backfill.yml').read_text()
        self.assertIn("GEMINI_API_KEY: ${{ inputs.writer == 'gemini' && secrets.GEMINI_API_KEY || '' }}", gdelt)
        self.assertIn("ANTHROPIC_API_KEY: ${{ startsWith(inputs.writer, 'claude') && secrets.ANTHROPIC_API_KEY || '' }}", gdelt)
        self.assertIn("AZURE_OPENAI_API_KEY: ${{ inputs.writer == 'azure-openai' && secrets.AZURE_OPENAI_API_KEY || '' }}", gdelt)
        self.assertIn('gemini) echo --provider gemini;;', gdelt)

    def test_gdelt_upload_job_is_queued_only_after_waiting_for_the_free_group(self):
        gdelt = (WF/'gdelt-backfill.yml').read_text()
        wait = gdelt[gdelt.index('  wait-for-news-group:'):gdelt.index('  ingest:')]
        ingest = gdelt[gdelt.index('  ingest:'):]
        self.assertIn('needs: [generate, wait-for-news-group]', ingest); self.assertIn('group: news-production', ingest)
        self.assertNotIn('group: news-production', wait)
        self.assertIn('tools/news_lock.py --wait-seconds 1800 --exclude-run "$THIS_RUN"', wait)
        self.assertIn("always() && needs.generate.result != 'skipped'", ingest)  # rescued batches are still ingested


class RegionalModelChoiceTests(unittest.TestCase):
    def test_worker_and_azure_placeholders_are_skipped_for_the_robot_model(self):
        live = {'meta': {'model': 'github-ingest'}}
        self.assertEqual(m.selected_model(None, live, {'gemini_model': 'gemini-robot', 'gemini_ok': True}), 'gemini-robot')
        self.assertEqual(m.selected_model(None, live, {'tiers': {'priority': {'gemini_model': 'gemini-tier'}},
                                                       'gemini_model': 'azure:backup', 'gemini_ok': True}), 'gemini-tier')
        with self.assertRaises(ValueError): m.selected_model(None, live, {'gemini_model': 'azure:backup', 'gemini_ok': True})
        with self.assertRaises(ValueError): m.selected_model(None, live, {'gemini_model': 'gemini-failed', 'gemini_ok': False})
        with self.assertRaises(ValueError): m.selected_model('github-ingest', live, {})  # an explicit name must be valid

    def test_gemini_headline_failure_keeps_the_original_headlines(self):
        stories = [{'headline': 'Paradoja exportadora en Argentina'}]
        def broken(prompt): raise RuntimeError('no usable model answer')
        self.assertEqual(m.english_headlines(broken, stories), 0)
        self.assertEqual(stories, [{'headline': 'Paradoja exportadora en Argentina'}])


class RegionalGeminiRunTests(unittest.TestCase):
    def test_missing_gemini_key_stops_before_any_request_or_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/'out'; inv = Path(tmp)/'inventory.json'; inv.write_text('{}')
            argv = ['regional-backfill.py', '--confirm', 'BACKFILL', '--dry-run', 'false', '--writer', 'gemini', '--days', '2',
                    '--gemini-calls', '10', '--inventory', str(inv), '--output', str(out), '--sources', 'extra-2026-11-12']
            env = {k: v for k, v in os.environ.items() if k not in ('GEMINI_API_KEY', 'ANTHROPIC_API_KEY')}
            env.update(WORKER_URL='https://worker.fixture.invalid', NEWS_INGEST_TOKEN='test-only-token')
            with patch.object(sys, 'argv', argv), patch.dict('os.environ', env, clear=True), \
                 patch.object(m, 'request', side_effect=AssertionError('no request without a key')), \
                 patch('sys.stderr', io.StringIO()) as err:
                with self.assertRaises(SystemExit) as stop: m.main()
            self.assertEqual(stop.exception.code, 2); self.assertIn('GEMINI_API_KEY', err.getvalue())
            self.assertFalse(out.exists())

    def test_gemini_refusal_ends_the_run_with_a_report_and_no_articles_or_state(self):
        original = copy.deepcopy(ARTICLE); original['impacts'] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); assets = root/'assets/globe'; assets.mkdir(parents=True); (root/'data').mkdir()
            shutil.copyfile(ROOT/'data/registry.json', root/'data/registry.json')
            for name in ['iso.json', 'markets.json', 'news-prices.json']: shutil.copyfile(ROOT/'assets/globe'/name, assets/name)
            for name in ['news-live.json', 'news-48h.json', 'news-archive.json']:
                (assets/name).write_text(json.dumps({'updated_at': ARTICLE['published_at'], 'stories': [original]}))
            initial = {p.name: p.read_bytes() for p in assets.iterdir() if p.is_file()}
            live = {'meta': {'fetched_at': ARTICLE['published_at'], 'model': 'github-ingest'}, 'data': {'stories': [original]}}
            google = []
            def request(url, data=None, headers=None, timeout=15, raw=False):
                if '/v1/news?' in url: return json.dumps(live)
                if url.endswith('/capabilities'): return json.dumps({'regional_backfill_version': 1, 'history_count': 0, 'history_capacity': 240, 'history_ids': []})
                if url.startswith('https://generativelanguage.googleapis.com/'):
                    google.append(url); self.assertEqual(headers.get('x-goog-api-key'), 'test-only-key')
                    raise urllib.error.HTTPError(url, 401, 'test-only refusal', {}, io.BytesIO(b''))
                raise AssertionError('unexpected HTTP request: ' + url)
            class FixedNow(m.datetime):
                @classmethod
                def now(cls, tz=None): return m.stamp(ARTICLE['published_at']) + timedelta(days=1)
            (assets/'news-status.json').write_text(json.dumps({'gemini_model': 'gemini-robot-fixture', 'gemini_ok': True}))
            with patch.object(m, 'ROOT', root), patch.object(m, 'request', side_effect=request), patch.object(robot, 'GEMINI', 'test-only-key'), \
                 patch.object(m.uploader, 'push', side_effect=AssertionError('nothing may be ingested')), \
                 patch.object(m, 'feed_sources', return_value=([], [])), patch.object(m, 'datetime', FixedNow):
                with self.assertRaises(ValueError) as stop:
                    m.run(2, False, False, {}, root/'review', 'https://worker.fixture.invalid', gemini_calls=10, sources_set='extra-2026-11-12', max_minutes=12)
            self.assertEqual(str(stop.exception), 'configured_model_unavailable_report_saved')
            self.assertEqual(len(google), 1)  # one refused call, no retries or fallbacks spending the budget
            self.assertIn('/models/gemini-robot-fixture:generateContent', google[0])
            report = json.loads((root/'review/report.json').read_text())
            self.assertEqual(report['writer'], 'gemini'); self.assertEqual(report['selected_model'], 'gemini-robot-fixture')
            self.assertEqual(report['gemini_calls'], 1); self.assertEqual(report['state'], 'incomplete')
            self.assertEqual(report['model_deadline_minutes'], 12)
            self.assertNotIn('test-only-key', json.dumps(report))
            self.assertEqual(sorted(p.name for p in (root/'review').iterdir()), ['report.json'])  # no articles, no acknowledgement
            self.assertEqual(initial, {p.name: p.read_bytes() for p in assets.iterdir() if p.is_file() and p.name != 'news-status.json'})


class RegionalDeadlineTests(unittest.TestCase):
    def test_model_deadline_is_bounded(self):
        for bad in (4, 25):
            with self.assertRaises(ValueError) as e: m.run(2, True, False, {}, Path(tempfile.gettempdir())/'unused', 'https://x.invalid', max_minutes=bad)
            self.assertEqual(str(e.exception), 'max_minutes_must_be_5_to_24')


class RobotStatusTests(unittest.TestCase):
    def test_tier_keeps_its_last_successful_gemini_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            g, d = Path(tmp)/'g', Path(tmp)/'d'; g.mkdir(); d.mkdir()
            def status_after(**fields):
                base = {'ran_at': 'test', 'tier': 'priority', 'errors': [], 'failed_sources': []}
                with patch.object(robot, 'G', str(g)), patch.object(robot, 'D', str(d)), patch.object(robot, 'TIER', 'priority'), \
                     patch.object(robot, 'status', {**base, **fields}):
                    robot.write_status([], True)
                return json.loads((g/'news-status.json').read_text())
            self.assertEqual(status_after(candidates=3, gemini_ok=True, gemini_model='gemini-robot')['tiers']['priority']['gemini_model'], 'gemini-robot')
            saved = status_after(candidates=0)  # nothing to write this hour: the last good model stays known
            self.assertEqual(saved['tiers']['priority']['gemini_model'], 'gemini-robot')
            self.assertEqual(m.selected_model(None, {'meta': {'model': 'github-ingest'}}, saved), 'gemini-robot')
            self.assertEqual(status_after(candidates=3, gemini_ok=True, gemini_model='azure:backup')['tiers']['priority']['gemini_model'], 'gemini-robot')


if __name__ == '__main__': unittest.main()

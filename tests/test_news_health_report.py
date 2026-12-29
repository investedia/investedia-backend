import datetime as dt, importlib.util, pathlib, unittest, yaml
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('news_health_report', ROOT / 'tools/news_health_report.py')
hr = importlib.util.module_from_spec(spec); spec.loader.exec_module(hr)

NOW = dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.timezone.utc)


def at(minutes_ago):
    return (NOW - dt.timedelta(minutes=minutes_ago)).strftime('%Y-%m-%dT%H:%M:%SZ')


def run(i, minutes_ago, conclusion='success', event='workflow_dispatch', cf=True, status='completed'):
    return {'id': i, 'event': event, 'status': status, 'conclusion': conclusion, 'created_at': at(minutes_ago),
            'updated_at': at(minutes_ago), 'display_title': 'Priority news (Cloudflare scheduler, slot x)' if cf else 'Priority news proposal'}


def healthy():
    return {
        'window_h': 26,
        'runs': {'priority': [run(i, 10 + 30 * i) for i in range(50)], 'broad': [run(100 + i, 20 + 120 * i) for i in range(12)]},
        'publish': [run(200 + i, 12 + 30 * i, event='workflow_run', cf=False) for i in range(20)],
        'deploys': [run(300 + i, 14 + 30 * i, event='push', cf=False) for i in range(20)],
        'feed_fetched_at': at(12), 'article_times': [at(30), at(90), at(200)],
        'newest': [{'id': 'a%d' % i, 'published_at': at(120 + i)} for i in range(5)],
        'missing_globe': [], 'missing_library': [], 'missing_search': [], 'archive_behind_min': 3, 'archive_total': 147000,
        'day_counts': {'2026-12-%02d' % d: 150 + d for d in range(1, 24)}, 'last24_count': 170, 'longest_empty_hours': 1, 'dup_headlines': 1,
    }


def codes(facts, level=None):
    return {c for l, c, _ in hr.evaluate(facts, NOW) if level in (None, l)}


class HealthyAndRed(unittest.TestCase):
    def test_healthy_pipeline_has_no_findings(self):
        self.assertEqual(hr.evaluate(healthy(), NOW), [])
        self.assertEqual(hr.overall([]), 0)

    def test_stale_robot_is_red(self):
        f = healthy(); f['runs']['priority'] = [run(1, 200)]
        self.assertIn('priority-stale', codes(f, 'RED'))
        f = healthy(); f['runs']['broad'] = [run(1, 300)]
        self.assertIn('broad-stale', codes(f, 'RED'))

    def test_three_failures_in_a_row_is_red_one_failure_is_amber(self):
        f = healthy(); f['runs']['priority'] += [run(900 + i, 5 - i, 'failure') for i in range(3)]
        self.assertIn('priority-failing', codes(f, 'RED'))
        f = healthy(); f['runs']['priority'].append(run(901, 2, 'failure'))
        self.assertIn('priority-failed', codes(f, 'AMBER')); self.assertNotIn('priority-failing', codes(f))

    def test_publish_and_deploy_failures(self):
        f = healthy(); f['publish'].insert(0, run(999, 1, 'failure', 'workflow_run', False))
        self.assertIn('publish-failed', codes(f, 'RED'))
        f = healthy(); f['publish'].append(run(998, 700, 'failure', 'workflow_run', False))
        self.assertIn('publish-failed-earlier', codes(f, 'AMBER'))
        f = healthy(); f['deploys'].insert(0, run(997, 1, 'failure', 'push', False))
        self.assertIn('deploy-failed', codes(f, 'RED'))

    def test_stale_news_feed_and_no_new_articles(self):
        f = healthy(); f['feed_fetched_at'] = at(150)
        self.assertIn('feed-stale', codes(f, 'RED'))
        f = healthy(); f['article_times'] = [at(500)]
        self.assertIn('no-new-articles', codes(f, 'RED'))

    def test_articles_missing_from_globe_library_search(self):
        for key, code in (('missing_globe', 'globe-missing'), ('missing_library', 'library-missing'), ('missing_search', 'search-missing')):
            f = healthy(); f[key] = ['a0', 'a1']
            self.assertIn(code, codes(f, 'RED'))
            f = healthy(); f[key] = ['a0']
            self.assertIn(code + '-one', codes(f, 'AMBER')); self.assertNotIn(code, codes(f))

    def test_very_new_articles_are_not_judged_yet(self):
        f = healthy(); f['newest'] = [{'id': 'new1', 'published_at': at(10)}, {'id': 'new2', 'published_at': at(20)}]; f['missing_library'] = ['new1', 'new2']
        self.assertEqual(codes(f), set())

    def test_archive_behind(self):
        f = healthy(); f['archive_behind_min'] = 500
        self.assertIn('archive-behind', codes(f, 'RED'))


class CloudflareMode(unittest.TestCase):
    def setUp(self):
        self.f = dict(healthy(), news_on_cloudflare=True, runs={'priority': [], 'broad': []}, publish=[])

    def test_no_github_runs_needed_only_in_cloudflare_mode(self):
        self.assertEqual(codes(self.f), set())
        self.assertIn('Cloudflare news feed', hr.render(self.f, [], NOW)[1])
        del self.f['news_on_cloudflare']
        self.assertEqual(codes(self.f, 'RED'), {'priority-never', 'broad-never', 'publish-none'})

    def test_refresh_boundary_and_quiet_feed(self):
        f = self.f
        f['feed_fetched_at'] = at(89)
        f['article_times'] = [at(360)]
        self.assertEqual(codes(f), set())
        f['article_times'] = [at(361)]
        self.assertEqual(codes(f, 'AMBER'), {'no-new-articles'})
        self.assertFalse(codes(f, 'RED'))
        f['article_times'] = [at(10)]
        f['feed_fetched_at'] = at(90)
        self.assertEqual(codes(f, 'RED'), {'feed-stale'})
        self.assertFalse(codes(dict(healthy(), feed_fetched_at=at(90))))

    def test_only_recent_automatic_successes_are_red(self):
        self.f['runs']['priority'] = [run(1, 5, cf=False), run(2, 5, 'failure'), run(3, 181),
                                      run(4, 2, 'cancelled', 'schedule'), run(5, 1, None, status='in_progress')]
        self.assertFalse(codes(self.f))
        self.f['runs']['priority'].append(dict(run(6, 190, event='schedule', cf=False), updated_at=at(180)))
        self.f['runs']['broad'].append(run(7, 10))
        self.assertEqual(codes(self.f, 'RED'), {'priority-double-publish', 'broad-double-publish'})

    def test_site_checks_still_apply(self):
        self.f['deploys'] = [run(1, 5, 'failure', 'push', False)]
        self.f['missing_search'] = self.f['missing_library'] = ['a0', 'a1']
        self.assertEqual(codes(self.f, 'RED'), {'deploy-failed', 'search-missing', 'library-missing'})

    def test_gather_switch_and_timestamps_offline(self):
        def response(url):
            if url.endswith('/v1/news'):
                return {'meta': {'fetched_at': at(95)}, 'data': {'stories': []}}
            if url.endswith('/v1/globe'):
                return {'data': {'events': []}}
            return {'rows': []}

        for value in (None, 'false', 'TRUE', 'true'):
            env = {} if value is None else {'NEWS_ON_CLOUDFLARE': value}
            with self.subTest(value=value), patch.dict(hr.os.environ, env, clear=True), patch.object(hr, 'http', response), patch.object(hr, 'gh_runs', return_value=[run(1, 10)]) as gh:
                f = hr.gather(NOW, deep_search=False)
                self.assertEqual(f['feed_fetched_at'], at(95))
                self.assertEqual('priority-double-publish' in codes(f, 'RED'), value == 'true')
                self.assertEqual('publish-library.yml' in [c.args[1] for c in gh.call_args_list], value != 'true')


class VolumeAndQuality(unittest.TestCase):
    def test_abnormal_volume_low_and_high(self):
        f = healthy(); f['last24_count'] = 20
        self.assertIn('volume-low', codes(f, 'AMBER'))
        f = healthy(); f['last24_count'] = 900
        self.assertIn('volume-high', codes(f, 'AMBER'))

    def test_empty_stretch_levels(self):
        f = healthy(); f['longest_empty_hours'] = 5
        self.assertIn('empty-stretch', codes(f, 'AMBER'))
        f['longest_empty_hours'] = 9
        self.assertIn('empty-stretch', codes(f, 'RED'))

    def test_duplicate_headlines_and_scheduler_silence(self):
        f = healthy(); f['dup_headlines'] = 20
        self.assertIn('duplicates', codes(f, 'AMBER'))
        f = healthy(); f['runs']['priority'] = [run(i, 10 + 30 * i, event='schedule', cf=False) for i in range(50)]
        self.assertIn('priority-no-scheduler', codes(f, 'AMBER'))

    def test_overall_and_exit_code(self):
        f = healthy(); f['feed_fetched_at'] = at(150)
        self.assertEqual(hr.overall(hr.evaluate(f, NOW)), 2)
        state, text = hr.render(f, hr.evaluate(f, NOW), NOW)
        self.assertEqual(state, 'RED'); self.assertIn('feed-stale', text)


class WorkflowShape(unittest.TestCase):
    wf = yaml.safe_load((ROOT / '.github/workflows/news-health-report.yml').read_text(encoding='utf-8'))

    def test_cloudflare_variable(self):
        env = self.wf['jobs']['report']['steps'][-1]['env']
        self.assertEqual(env['NEWS_ON_CLOUDFLARE'], '${{ vars.CLOUDFLARE_PRIORITY_NEWS_ENABLED }}')

    def test_read_only_no_secrets_manual_and_daily(self):
        text = (ROOT / '.github/workflows/news-health-report.yml').read_text(encoding='utf-8')
        import re
        self.assertEqual(re.findall(r'\$\{\{\s*secrets\.(\w+)', text), ['GITHUB_TOKEN'])
        on = self.wf.get('on') or self.wf.get(True)
        self.assertIn('workflow_dispatch', on); self.assertEqual(len(on['schedule']), 1)
        self.assertEqual(self.wf['permissions'], {'contents': 'read', 'actions': 'read'})

    def test_does_not_join_the_news_lock(self):
        self.assertNotIn('news-production', (ROOT / '.github/workflows/news-health-report.yml').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()

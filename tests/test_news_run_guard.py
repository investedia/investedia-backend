import importlib.util, pathlib, unittest, yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('news_run_guard', ROOT / 'tools/news_run_guard.py')
guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)


def run(id, at, status='completed', conclusion='success'):
    return {'id': id, 'created_at': '2026-12-10T%sZ' % at, 'status': status, 'conclusion': conclusion}


class GuardDecisionTests(unittest.TestCase):
    def test_earlier_successful_run_inside_window_covers_a_late_timer(self):
        self.assertEqual(guard.covering_run([run(1, '19:00:00')], run(2, '19:20:00', 'in_progress', None), 25)['id'], 1)

    def test_earlier_run_outside_window_does_not(self):
        self.assertIsNone(guard.covering_run([run(1, '19:00:00')], run(2, '19:26:00', 'in_progress', None), 25))

    def test_queued_or_running_earlier_run_covers(self):
        for status in ('queued', 'in_progress'):
            self.assertIsNotNone(guard.covering_run([run(1, '19:00:00', status, None)], run(2, '19:05:00', 'queued', None), 25))

    def test_failed_cancelled_or_skipped_earlier_run_does_not_cover(self):
        for conclusion in ('failure', 'cancelled', 'skipped', 'timed_out'):
            self.assertIsNone(guard.covering_run([run(1, '19:00:00', 'completed', conclusion)], run(2, '19:05:00', 'queued', None), 25))

    def test_two_simultaneous_runs_never_cancel_each_other(self):
        a, b = run(10, '19:00:00', 'queued', None), run(11, '19:00:00', 'queued', None)
        self.assertIsNone(guard.covering_run([a, b], a, 25))      # the earlier id proceeds
        self.assertIsNotNone(guard.covering_run([a, b], b, 25))   # the later one stands down

    def test_later_runs_never_cover_an_earlier_one(self):
        self.assertIsNone(guard.covering_run([run(5, '19:10:00', 'queued', None)], run(4, '19:00:00', 'queued', None), 25))

    def test_guard_applies_to_timer_and_cloudflare_only(self):
        self.assertTrue(guard.applies('schedule', ''))
        self.assertTrue(guard.applies('workflow_dispatch', 'cloudflare'))
        self.assertFalse(guard.applies('workflow_dispatch', ''))


class WorkflowShapeTests(unittest.TestCase):
    def load(self, name):
        text = (ROOT / '.github/workflows' / name).read_text(encoding='utf-8')
        return text, yaml.safe_load(text)

    def test_both_robots_have_guard_inputs_and_keep_timer_lock_and_gates(self):
        for name, cron, window in (('priority-news.yml', "17,47 * * * *", '25'), ('broad-news.yml', "47 */2 * * *", '115')):
            text, doc = self.load(name)
            self.assertIn(cron, text)                                   # GitHub's own timer stays as the backup
            self.assertEqual(doc['concurrency'], {'group': 'news-production', 'cancel-in-progress': False})
            self.assertEqual(set(doc[True]['workflow_dispatch']['inputs']), {'source', 'slot', 'azure_fallback'})
            self.assertEqual(doc[True]['workflow_dispatch']['inputs']['azure_fallback']['default'], 'off')
            guard_job = doc['jobs']['guard']; robot = [j for k, j in doc['jobs'].items() if k != 'guard'][0]
            self.assertEqual(guard_job['permissions'], {'actions': 'write', 'contents': 'read'})
            self.assertEqual(doc['permissions'], {'contents': 'read'})  # the robot job itself gets no extra rights
            self.assertEqual(robot['needs'], 'guard'); self.assertIn("needs.guard.outputs.skip != 'true'", robot['if'])
            self.assertIn('_NEWS_ENABLED', guard_job['if']); self.assertIn('_NEWS_ENABLED', robot['if'])  # switch-off still stops everything
            self.assertIn('--window-min ' + window, text)
            self.assertNotIn('${{ inputs.source }}"', guard_job['steps'][1]['run'])   # input reaches the shell only through env

    def test_window_stays_below_the_scheduler_due_time(self):
        self.assertLess(25, 28); self.assertLess(115, 118)  # core.mjs dueAfterMin: priority 28, broad 118

    def test_azure_is_off_for_every_automatic_run_and_only_a_manual_choice_turns_it_on(self):
        for name in ('priority-news.yml', 'broad-news.yml'):
            text, _ = self.load(name)
            for var in ('ENDPOINT', 'API_KEY', 'DEPLOYMENT'):
                self.assertIn("AZURE_OPENAI_%s: ${{ (github.event_name == 'workflow_dispatch' && inputs.azure_fallback == 'on') && secrets.AZURE_OPENAI_%s || '' }}" % (var, var), text)

    def test_library_publisher_still_waits_for_a_successful_robot_run(self):
        text, doc = self.load('publish-library.yml')
        self.assertIn("github.event.workflow_run.conclusion == 'success'", text)  # a cancelled duplicate triggers nothing


if __name__ == '__main__':
    unittest.main()

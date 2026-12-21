"""Offline: tools/news_lock.py reads GitHub run history through a fake `gh`; nothing is started or cancelled."""
import importlib.util, unittest, unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('news_lock', ROOT/'tools/news_lock.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)


def fake_gh(runs=None, jobs=None, fail=False):
    """runs: {workflow: [(id, status)]}; jobs: {run id: [(job name, status)]}."""
    calls = []
    def gh(args):
        calls.append(args)
        if fail: raise RuntimeError('gh_read_failed')
        if args[:2] == ['run', 'list']:
            return [{'databaseId': i, 'status': st} for i, st in (runs or {}).get(args[args.index('--workflow') + 1], [])]
        if args[:2] == ['run', 'view']:
            return {'jobs': [{'name': n, 'status': st} for n, st in (jobs or {}).get(int(args[2]), [])]}
        raise AssertionError('unexpected gh call %r' % (args,))
    gh.calls = calls
    return gh


class NewsLockTests(unittest.TestCase):
    def test_lists_cover_every_workflow_in_the_group(self):
        self.assertEqual(m.workflows_in_group(), sorted(set(m.GROUP_WORKFLOWS) | set(m.JOB_LEVEL)))
        for wf in m.JOB_LEVEL:  # job-level holders: the long first job is outside the group
            text = (ROOT/'.github/workflows'/wf).read_text()
            self.assertEqual(text.count('group: news-production'), 1)
            self.assertGreater(text.index('group: news-production'), text.index('\n  ingest:'))

    def test_free_when_every_run_is_completed(self):
        gh = fake_gh({'priority-news.yml': [(1, 'completed')], 'broad-news.yml': [(2, 'completed')], 'gdelt-backfill.yml': [(3, 'completed')]})
        self.assertEqual(m.busy(gh), [])
        self.assertTrue(all(c[:2] == ['run', 'list'] for c in gh.calls))  # read-only calls

    def test_running_or_waiting_robot_or_backfill_holds_the_group(self):
        for wf in ('priority-news.yml', 'broad-news.yml', 'regional-backfill.yml'):
            for status in ('in_progress', 'queued', 'waiting', 'pending', 'requested'):
                self.assertEqual(m.busy(fake_gh({wf: [(7, status)]})), ['%s:7' % wf])

    def test_gdelt_generation_does_not_hold_the_group_but_its_upload_does(self):
        runs = {'gdelt-backfill.yml': [(9, 'in_progress')]}
        self.assertEqual(m.busy(fake_gh(runs, {9: [('generate', 'in_progress'), ('ingest', 'queued')]})), [])
        self.assertEqual(m.busy(fake_gh(runs, {9: [('generate', 'completed'), ('wait-for-news-group', 'in_progress')]})), [])
        self.assertEqual(m.busy(fake_gh(runs, {9: [('generate', 'completed'), ('ingest', 'waiting')]})), ['gdelt-backfill.yml:9:ingest'])
        self.assertEqual(m.busy(fake_gh(runs, {9: [('generate', 'completed'), ('ingest', 'queued')]}), exclude_run=9), [])  # its own run

    def test_unreadable_history_counts_as_busy_and_waiting_ends(self):
        clock = {'t': 0.0}
        sleeps = []
        def sleep(s): sleeps.append(s); clock['t'] += s
        self.assertEqual(m.wait_until_free(60, gh=fake_gh(fail=True), sleep=sleep, clock=lambda: clock['t']), ['run_history_unreadable'])
        self.assertEqual(sleeps, [20, 20, 20])

    def test_waits_until_the_robot_finishes(self):
        state = {'n': 0}
        def gh(args):
            if args[:2] == ['run', 'list'] and args[3] == 'priority-news.yml':
                state['n'] += 1
                return [{'databaseId': 5, 'status': 'in_progress' if state['n'] < 3 else 'completed'}]
            return []
        sleeps = []
        self.assertEqual(m.wait_until_free(300, gh=gh, sleep=sleeps.append, clock=lambda: 0.0), [])
        self.assertEqual(len(sleeps), 2)

    def test_command_line_exit_codes(self):
        import io, contextlib
        with unittest.mock.patch.object(m, 'wait_until_free', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.main(['--wait-seconds', '0']), 0)
        with unittest.mock.patch.object(m, 'wait_until_free', return_value=['priority-news.yml:5']), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(m.main(['--wait-seconds', '0']), 3)
        self.assertIn('"free": false', out.getvalue())


if __name__ == '__main__': unittest.main()

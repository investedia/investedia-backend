"""The website-commit step of publish-library.yml, run for real against scratch git repositories.

The archive commit stamps the archive's article count into both site-stats.json files (so the committed files agree
with archive/meta.json). A problem there must never hold back the news library: the library commit is still pushed
and the run is turned red afterwards, exactly as when the archive builder itself fails.
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUILDER = '''# archive-withdrawals.json
import json, pathlib
for base in ('assets/globe/archive', 'docs/assets/globe/archive'):
    pathlib.Path(base).mkdir(parents=True, exist_ok=True)
    pathlib.Path(base, 'meta.json').write_text(json.dumps(META), encoding='utf-8')
'''


def step_script():
    doc = yaml.safe_load((ROOT / '.github/workflows/publish-library.yml').read_text(encoding='utf-8'))
    for job in doc['jobs'].values():
        for step in job.get('steps', []):
            if step.get('name') == 'Commit and push to the website':
                return step['run']
    raise AssertionError('website commit step not found')


@unittest.skipUnless(shutil.which('git') and shutil.which('bash'), 'needs git and bash')
class ArchiveStamp(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
                    'GIT_COMMITTER_EMAIL': 't@t', 'GITHUB_STEP_SUMMARY': os.devnull, 'ARCHIVE_OUTCOME': 'success'}
        self.git('init', '-q', '--bare', '-b', 'main', str(self.tmp / 'remote.git'), cwd=self.tmp)
        self.git('clone', '-q', str(self.tmp / 'remote.git'), 'frontend', cwd=self.tmp)
        self.fe = self.tmp / 'frontend'
        self.git('checkout', '-q', '-b', 'main')
        for base in ('assets/globe', 'docs/assets/globe'):
            self.write(f'{base}/site-stats.json', '{"articles":147050,"news":107000,"sources":5980}')
            self.write(f'{base}/archive/meta.json', '{"articles":147050}')
        self.write('tools/globe-news/build_globe_archive.py', BUILDER.replace('META', '{"articles": 147745}'))
        for d in ('library', 'library-days', 'library-index'):  # the step adds these paths by name
            self.write(f'assets/globe/{d}/.keep', '')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'init')
        self.git('push', '-q', 'origin', 'HEAD:main')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.fe, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def write(self, rel, text):
        p = self.fe / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')

    def publish_library(self, sources=5990):
        """What the publisher leaves before the step: news and sources refreshed in both site-stats files."""
        for base in ('assets/globe', 'docs/assets/globe'):
            p = self.fe / base / 'site-stats.json'
            try:
                cur = json.loads(p.read_text(encoding='utf-8'))
            except ValueError:
                continue
            cur.update(news=107868, sources=sources)
            p.write_text(json.dumps(cur, separators=(',', ':')), encoding='utf-8')
        self.write('assets/globe/library/new.json', '{"id":"new"}')

    def run_step(self):
        return subprocess.run(['bash', '-e', '-c', step_script()], cwd=self.fe, env=self.env,
                              capture_output=True, text=True)

    def remote(self, rel):
        return self.git('--git-dir', str(self.tmp / 'remote.git'), 'show', f'main:{rel}', cwd=self.tmp)

    def test_archive_commit_stamps_both_site_stats_files(self):
        self.publish_library()
        result = self.run_step()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for base in ('assets/globe', 'docs/assets/globe'):
            stats = json.loads(self.remote(f'{base}/site-stats.json'))
            self.assertEqual(stats, {'articles': 147745, 'news': 107868, 'sources': 5990})
            self.assertEqual(json.loads(self.remote(f'{base}/archive/meta.json'))['articles'], 147745)
        log = self.git('--git-dir', str(self.tmp / 'remote.git'), 'log', '--format=%s', '-2', 'main', cwd=self.tmp)
        self.assertEqual(log.splitlines(), ['Globe archive: refresh for new library articles',
                                            'Article library: add new articles from the news robot'])
        # The library commit itself still carries only news and sources.
        lib = self.git('--git-dir', str(self.tmp / 'remote.git'), 'show', 'main~1:assets/globe/site-stats.json',
                       cwd=self.tmp)
        self.assertEqual(json.loads(lib)['articles'], 147050)

    def test_malformed_site_stats_never_holds_back_the_library(self):
        self.write('docs/assets/globe/site-stats.json', '{not json')
        self.git('commit', '-qam', 'broken docs copy')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.publish_library()
        result = self.run_step()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('NOT updated', result.stdout + result.stderr)
        self.assertEqual(self.remote('assets/globe/library/new.json'), '{"id":"new"}')
        # Neither file is stamped and the archive is not committed.
        self.assertEqual(json.loads(self.remote('assets/globe/site-stats.json'))['articles'], 147050)
        self.assertEqual(json.loads(self.remote('assets/globe/archive/meta.json'))['articles'], 147050)
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_archive_meta_without_a_count_never_holds_back_the_library(self):
        self.write('tools/globe-news/build_globe_archive.py', BUILDER.replace('META', '{"total": 1}'))
        self.git('commit', '-qam', 'builder without count')
        self.git('push', '-q', 'origin', 'HEAD:main')
        self.publish_library()
        result = self.run_step()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote('assets/globe/library/new.json'), '{"id":"new"}')
        for base in ('assets/globe', 'docs/assets/globe'):
            self.assertEqual(json.loads(self.remote(f'{base}/site-stats.json'))['articles'], 147050)
        self.assertEqual(self.git('status', '--porcelain'), '')


if __name__ == '__main__':
    unittest.main()

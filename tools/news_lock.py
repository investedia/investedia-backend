"""Is GitHub's shared `news-production` concurrency group free? (owner D21 review, Dec 2026)

GitHub keeps only ONE waiting run per concurrency group and cancels the older waiting one. The hourly news robots
(priority, broad) and the backfill uploads share `news-production`, so a backfill run must never join the group while
another run is waiting or running in it, or it can cancel a robot run (or be cancelled by one).

Reads run history only (`gh run list` / `gh run view`, Actions read). Starts, cancels and changes nothing.
Exit 0: the group is free. Exit 3: still busy after --wait-seconds. Any read error counts as busy (fail closed).
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GROUP = 'news-production'
# Workflows that hold the group for the whole run.
GROUP_WORKFLOWS = ('priority-news.yml', 'broad-news.yml', 'regional-backfill.yml')
# Workflows that hold it only in one job, after a long job outside the group: workflow -> (job in the group, job before it).
JOB_LEVEL = {'gdelt-backfill.yml': ('ingest', 'generate'), 'news-outage-recovery.yml': ('ingest', 'generate')}


def workflows_in_group(root=ROOT):
    """Every workflow file that names the group (used by the tests to keep the lists above complete)."""
    return sorted(p.name for p in (root/'.github/workflows').glob('*.yml') if re.search(r'group:\s*' + GROUP + r'\b', p.read_text()))


def gh_json(args, run=subprocess.run):
    out = run(['gh', *args], capture_output=True, text=True, timeout=60)
    if out.returncode != 0: raise RuntimeError('gh_read_failed')
    return json.loads(out.stdout or 'null')


def busy(gh=gh_json, exclude_run=None):
    """Names of the runs holding or waiting for the group; [] when free."""
    found = []
    for wf in GROUP_WORKFLOWS:
        for r in gh(['run', 'list', '--workflow', wf, '--limit', '20', '--json', 'databaseId,status']) or []:
            if r.get('status') != 'completed' and str(r.get('databaseId')) != str(exclude_run): found.append('%s:%s' % (wf, r.get('databaseId')))
    for wf, (held, before) in JOB_LEVEL.items():
        for r in gh(['run', 'list', '--workflow', wf, '--limit', '20', '--json', 'databaseId,status']) or []:
            if r.get('status') == 'completed' or str(r.get('databaseId')) == str(exclude_run): continue
            jobs = (gh(['run', 'view', str(r['databaseId']), '--json', 'jobs']) or {}).get('jobs') or []
            done_before = any(j.get('name') == before and j.get('status') == 'completed' for j in jobs)
            if any(j.get('name') == held and j.get('status') != 'completed' for j in jobs) and done_before:
                found.append('%s:%s:%s' % (wf, r['databaseId'], held))
    return found


def wait_until_free(wait_seconds, gh=gh_json, exclude_run=None, sleep=time.sleep, clock=time.monotonic, poll=20):
    end = clock() + max(0, wait_seconds)
    while True:
        try: holders = busy(gh, exclude_run)
        except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError): holders = ['run_history_unreadable']
        if not holders: return []
        if clock() >= end: return holders
        sleep(poll)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--wait-seconds', type=int, default=0); p.add_argument('--exclude-run', default=None)
    a = p.parse_args(argv)
    if not 0 <= a.wait_seconds <= 3600: p.error('wait_seconds_must_be_0_to_3600')
    holders = wait_until_free(a.wait_seconds, exclude_run=a.exclude_run)
    print(json.dumps({'group': GROUP, 'free': not holders, 'holders': holders[:10]}))
    return 0 if not holders else 3


if __name__ == '__main__': sys.exit(main())

#!/usr/bin/env python3
"""Duplicate-run guard for the news robots (priority-news.yml, broad-news.yml).

Two systems may start the same robot: GitHub's own (late, unreliable) timer and the Cloudflare scheduler. GitHub's run
history is the shared, persistent record of both. A run asks: "did an EARLIER run of this robot already start within the
window, and is it queued, running or finished successfully?" If yes, this run cancels itself, so a late timer never
repeats work the scheduler already started. The earliest run always proceeds, so two simultaneous starts cannot cancel
each other. A manual run from the Actions page bypasses the guard. Any error fails OPEN (the run proceeds): a duplicate
is harmless (the robot de-duplicates articles), a lost run is not.
"""
import argparse, datetime as dt, json, os, sys, time, urllib.request

ACTIVE = {'queued', 'in_progress', 'waiting', 'pending', 'requested'}


def parse(value):
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00'))


def covering_run(runs, me, window_min):
    """Return the earlier run that already covers this one, or None. `me` and `runs` carry id, status, conclusion, created_at."""
    mine = (parse(me['created_at']), me['id'])
    for run in runs:
        if run['id'] == me['id']:
            continue
        theirs = (parse(run['created_at']), run['id'])
        if theirs >= mine or (mine[0] - theirs[0]).total_seconds() > window_min * 60:
            continue
        if run['status'] in ACTIVE or (run['status'] == 'completed' and run.get('conclusion') == 'success'):
            return run
    return None


def applies(event, source):
    """GitHub's timer and the Cloudflare scheduler are guarded; a human clicking Run workflow is not."""
    return event == 'schedule' or (event == 'workflow_dispatch' and source == 'cloudflare')


def api(path, token, method='GET'):
    req = urllib.request.Request('https://api.github.com' + path, method=method, headers={
        'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'investedia-run-guard'})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
        return json.loads(body) if body else {}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--workflow', required=True)
    ap.add_argument('--window-min', type=int, required=True)
    ap.add_argument('--event', default='')
    ap.add_argument('--source', default='')
    ap.add_argument('--no-cancel', action='store_true')
    a = ap.parse_args(argv)
    out = os.environ.get('GITHUB_OUTPUT')
    def emit(skip, why):
        print(('SKIP: ' if skip else 'RUN: ') + why)
        if out:
            with open(out, 'a') as f: f.write('skip=%s\n' % ('true' if skip else 'false'))
        summary = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary, 'a') as f: f.write(('Skipped as a duplicate: ' if skip else 'Proceeding: ') + why + '\n')
    if not applies(a.event, a.source):
        return emit(False, 'manual run, guard not applied')
    try:
        repo, run_id, token = os.environ['GITHUB_REPOSITORY'], int(os.environ['GITHUB_RUN_ID']), os.environ['GH_TOKEN']
        me = api('/repos/%s/actions/runs/%d' % (repo, run_id), token)
        runs = api('/repos/%s/actions/workflows/%s/runs?per_page=30&exclude_pull_requests=true' % (repo, a.workflow), token)['workflow_runs']
        other = covering_run(runs, me, a.window_min)
    except Exception as e:  # fail open
        return emit(False, 'could not read run history (%s); proceeding' % type(e).__name__)
    if not other:
        return emit(False, 'no earlier run covers this one')
    emit(True, 'run %s (%s) already covers this slot' % (other['id'], other['created_at']))
    if not a.no_cancel:
        try:
            api('/repos/%s/actions/runs/%d/cancel' % (repo, run_id), token, 'POST')
            time.sleep(45)  # the cancellation ends this job; the robot job is gated on the output as a fallback
        except Exception as e:
            print('cancel failed (%s); the robot job is skipped through the guard output' % type(e).__name__)
    return 0


if __name__ == '__main__':
    sys.exit(main())

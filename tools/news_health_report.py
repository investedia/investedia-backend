#!/usr/bin/env python3
"""Daily production health report for the news pipeline (read-only, standard library only, no secrets).

It reads public data only: GitHub run history of both repositories, the live News feed, Globe feed, article Library,
history archive and site search index. It answers: did the news robots run, did the publisher and site deploy succeed,
do the newest articles reach News, Globe, Library and Search, and is the article volume normal?

Result levels: OK, AMBER (look at it today), RED (act now). The exit code is 2 when RED, so a scheduled GitHub run turns
red and GitHub emails its normal "workflow failed" notice. Nothing here starts, cancels or changes anything.
"""
import argparse, collections, concurrent.futures as cf, datetime as dt, json, os, re, statistics, subprocess, sys, urllib.request

BACKEND, FRONTEND = 'investedia/investedia-backend', 'investedia/investedia-frontend'
API, SITE = 'https://api.investedia.com', 'https://www.investedia.com'
UA = 'investedia-health-report/1.0'
ROBOTS = {'priority': ('priority-news.yml', 90, 48), 'broad': ('broad-news.yml', 240, 12)}  # file, stale minutes, runs/day
LEVEL = {'OK': 0, 'AMBER': 1, 'RED': 2}


def parse(v):
    return dt.datetime.fromisoformat(v.replace('Z', '+00:00'))


def norm(h):
    return re.sub(r'[^a-z0-9]+', ' ', (h or '').lower()).strip()


# ---------------------------------------------------------------- judging (pure: facts in, findings out)
def check_github_news(f, now, add):
    for name, (_, stale_min, per_day) in ROBOTS.items():
        runs = sorted(f['runs'][name], key=lambda r: r['created_at'])
        live = [r for r in runs if r['status'] != 'completed' or r['conclusion'] == 'success']
        if not live:
            add('RED', f'{name}-never', f'No {name} news run in the last 26 hours.')
        else:
            age = (now - parse(live[-1]['created_at'])).total_seconds() / 60
            if age > stale_min:
                add('RED', f'{name}-stale', f'{name} news last started {age:.0f} min ago (limit {stale_min}).')
        done = [r for r in runs if r['status'] == 'completed' and r['conclusion'] in ('success', 'failure', 'timed_out')]
        tail = [r['conclusion'] for r in done[-3:]]
        if len(tail) == 3 and all(c != 'success' for c in tail):
            add('RED', f'{name}-failing', f'The last 3 {name} news runs all failed.')
        failed = [r for r in done if r['conclusion'] != 'success']
        if failed and not (len(tail) == 3 and all(c != 'success' for c in tail)):
            add('AMBER', f'{name}-failed', f'{len(failed)} {name} news run(s) failed in the last 26 h (latest {failed[-1]["created_at"][11:16]} UTC).')
        ok = len([r for r in runs if r['conclusion'] == 'success'])
        expected = per_day * f['window_h'] / 24
        if ok < 0.7 * expected:
            add('AMBER', f'{name}-few', f'Only {ok} successful {name} runs in {f["window_h"]} h (expected about {expected:.0f}).')
        cf_runs = [r for r in runs if r['event'] == 'workflow_dispatch' and 'Cloudflare scheduler' in (r.get('display_title') or '')]
        if not cf_runs:
            add('AMBER', f'{name}-no-scheduler', f'No {name} run was started by the Cloudflare scheduler (only GitHub timers or manual).')

    pub = sorted(f['publish'], key=lambda r: r['created_at'])
    pdone = [r for r in pub if r['status'] == 'completed' and r['conclusion'] in ('success', 'failure', 'timed_out')]
    if pdone and pdone[-1]['conclusion'] != 'success':
        add('RED', 'publish-failed', f'The latest library publish failed ({pdone[-1]["created_at"][11:16]} UTC).')
    elif any(r['conclusion'] in ('failure', 'timed_out') for r in pdone):
        add('AMBER', 'publish-failed-earlier', 'A library publish failed earlier in the window; a later one succeeded.')
    psucc = [r for r in pdone if r['conclusion'] == 'success']
    if not psucc:
        add('RED', 'publish-none', 'No successful library publish in the window.')
    elif (now - parse(psucc[-1]['created_at'])).total_seconds() > 3 * 3600:
        add('AMBER', 'publish-old', f'Last successful library publish was {(now - parse(psucc[-1]["created_at"])).total_seconds() / 3600:.1f} h ago.')


def evaluate(f, now):
    """`f` is the facts dict from gather(). Returns a list of (level, code, message)."""
    out = []

    def add(level, code, msg):
        out.append((level, code, msg))

    cloudflare = f.get('news_on_cloudflare', False)
    if cloudflare:
        cutoff = now - dt.timedelta(hours=3)
        for name, runs in f['runs'].items():
            for r in runs:
                automatic = r['event'] == 'schedule' or (r['event'] == 'workflow_dispatch' and 'Cloudflare scheduler' in (r.get('display_title') or ''))
                # GitHub run history gives the last update, normally completion for a finished run.
                if automatic and r['status'] == 'completed' and r['conclusion'] == 'success' and cutoff <= parse(r['updated_at']) <= now:
                    add('RED', f'{name}-double-publish', f'An automatic GitHub {name} news run succeeded in the last 3 h while Cloudflare publishing is enabled.')
                    break
    else:
        check_github_news(f, now, add)

    dep = sorted([r for r in f['deploys'] if r['status'] == 'completed' and r['conclusion'] in ('success', 'failure', 'timed_out')], key=lambda r: r['created_at'])
    if dep and dep[-1]['conclusion'] != 'success':
        add('RED', 'deploy-failed', f'The latest site deploy failed ({dep[-1]["created_at"][11:16]} UTC): new articles may not be on the site.')

    feed_age = (now - parse(f['feed_fetched_at'])).total_seconds() / 60
    if feed_age > 90 or (cloudflare and feed_age == 90):
        add('RED', 'feed-stale', f'News feed was last refreshed {feed_age:.0f} min ago.')
    newest = max((parse(a) for a in f['article_times']), default=None)
    if newest is None or (now - newest).total_seconds() > 6 * 3600:
        add('AMBER' if cloudflare else 'RED', 'no-new-articles', 'No article newer than 6 hours in the News feed.')

    settled = [s for s in f['newest'] if (now - parse(s['published_at'])).total_seconds() > 3600]
    for label, miss in (('Globe', f['missing_globe']), ('Library', f['missing_library']), ('Search', f['missing_search'])):
        gone = [i for i in miss if i in {s['id'] for s in settled}]
        if len(gone) > 1:
            add('RED', f'{label.lower()}-missing', f'{len(gone)} of the {len(settled)} newest settled articles are missing from {label}.')
        elif gone:
            add('AMBER', f'{label.lower()}-missing-one', f'One recent article is missing from {label} ({gone[0]}).')
    if f['archive_behind_min'] is not None and f['archive_behind_min'] > 360:
        add('RED', 'archive-behind', f'History archive is {f["archive_behind_min"] / 60:.1f} h behind the newest article.')

    day = f['day_counts']  # {YYYY-MM-DD: n} for full UTC days, oldest first
    if len(day) >= 7:
        base = statistics.median(day.values())
        last24 = f['last24_count']
        if base > 0 and last24 < 0.35 * base:
            add('AMBER', 'volume-low', f'Only {last24} articles in the last 24 h; normal is about {base:.0f}/day (28-day median).')
        if base > 0 and last24 > 3 * base:
            add('AMBER', 'volume-high', f'{last24} articles in the last 24 h; normal is about {base:.0f}/day. Check for a flood of duplicates.')
    gap = f['longest_empty_hours']
    if gap >= 8:
        add('RED', 'empty-stretch', f'{gap} hours in a row with no new article.')
    elif gap >= 4:
        add('AMBER', 'empty-stretch', f'{gap} hours in a row with no new article.')
    if f['last24_count'] and f['dup_headlines'] / f['last24_count'] > 0.03:
        add('AMBER', 'duplicates', f'{f["dup_headlines"]} repeated headlines among {f["last24_count"]} articles in the last 24 h.')
    return out


def overall(findings):
    return max((LEVEL[l] for l, *_ in findings), default=0)


# ---------------------------------------------------------------- gathering (network)
def http(url, token=None, raw=False):
    h = {'User-Agent': UA}
    if token and 'api.github.com' in url:
        h['Authorization'] = 'Bearer ' + token
        h['Accept'] = 'application/vnd.github+json'
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
        body = r.read()
    return body if raw else json.loads(body)


def code_of(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def gh_runs(repo, workflow, since, token):
    url = f'https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?per_page=100&created=%3E{since}'
    if token:
        return http(url, token).get('workflow_runs', [])
    return json.loads(subprocess.run(['gh', 'api', url.replace('https://api.github.com/', '')], capture_output=True, text=True, check=True).stdout).get('workflow_runs', [])


def gather(now, window_h=26, deep_search=True, token=None):
    since = (now - dt.timedelta(hours=window_h)).strftime('%Y-%m-%dT%H:%M:%SZ').replace(':', '%3A')
    cloudflare = os.environ.get('NEWS_ON_CLOUDFLARE') == 'true'
    fields = ('id', 'event', 'status', 'conclusion', 'created_at', 'display_title')
    keep = lambda rs, keys=fields: [{k: r.get(k) for k in keys} for r in rs]
    news_fields = fields + ('updated_at',) if cloudflare else fields
    runs = {n: keep(gh_runs(BACKEND, w, since, token), news_fields) for n, (w, _, _) in ROBOTS.items()}
    publish = [] if cloudflare else keep(gh_runs(BACKEND, 'publish-library.yml', since, token))
    deploys = keep(gh_runs(FRONTEND, 'deploy-pages.yml', since, token))

    feed = http(API + '/v1/news')
    stories = sorted(feed['data']['stories'], key=lambda s: s['published_at'], reverse=True)
    globe = {e['id'] for e in http(API + '/v1/globe')['data']['events']}
    newest = [{'id': s['id'], 'published_at': s['published_at']} for s in stories[:30]]
    with cf.ThreadPoolExecutor(8) as ex:
        codes = list(ex.map(lambda s: code_of(f'{SITE}/assets/globe/library/{s["id"]}.json'), newest))
    missing_library = [s['id'] for s, c in zip(newest, codes) if c != 200]
    missing_globe = [s['id'] for s in newest if s['id'] not in globe]

    missing_search = []
    if deep_search:
        manifest = http(SITE + '/assets/search/manifest.json')
        names = [v for k, v in manifest['files'].items() if k.startswith('d-')]
        with cf.ThreadPoolExecutor(16) as ex:
            blob = ''.join(ex.map(lambda n: http(f'{SITE}/assets/search/{n}', raw=True).decode('utf-8', 'replace'), names))
        missing_search = [s['id'] for s in newest if s['id'] not in blob]

    meta = http(SITE + '/assets/globe/archive/meta.json')
    months = sorted({now.strftime('%Y-%m'), (now - dt.timedelta(days=40)).strftime('%Y-%m'), (now - dt.timedelta(days=20)).strftime('%Y-%m')})
    rows = []
    for m in months:
        try:
            rows += http(f'{SITE}/assets/globe/archive/{m}.json')['rows']
        except Exception:
            pass
    stamps = [r[3] * 60 for r in rows]  # row[3] = minutes since epoch
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    per_day = collections.Counter(dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%d') for t in stamps)
    day_counts = {(today - dt.timedelta(days=i)).strftime('%Y-%m-%d'): per_day.get((today - dt.timedelta(days=i)).strftime('%Y-%m-%d'), 0) for i in range(28, 0, -1)}
    day_counts = {k: v for k, v in day_counts.items() if v}
    cut = (now - dt.timedelta(hours=24)).timestamp()
    last24 = [r for r in rows if r[3] * 60 >= cut]
    hours = {int((now.timestamp() - r[3] * 60) // 3600) for r in last24}
    gap = best = 0
    for h in range(0, 24):
        gap = 0 if h in hours else gap + 1
        best = max(best, gap)
    names = collections.Counter(norm(r[1]) for r in last24)
    behind = None
    if stamps and stories:
        behind = max(0, (parse(stories[0]['published_at']).timestamp() - meta['last'] * 60) / 60)
    # /v1/news exposes the stored snapshot generation time as meta.fetched_at.
    facts = {'window_h': window_h, 'runs': runs, 'publish': publish, 'deploys': deploys, 'feed_fetched_at': feed['meta']['fetched_at'],
            'article_times': [s['published_at'] for s in stories], 'newest': newest, 'missing_globe': missing_globe,
            'missing_library': missing_library, 'missing_search': missing_search, 'archive_behind_min': behind,
            'archive_total': meta.get('total'), 'day_counts': day_counts, 'last24_count': len(last24), 'longest_empty_hours': best,
            'dup_headlines': sum(c - 1 for c in names.values() if c > 1)}
    if cloudflare:
        facts['news_on_cloudflare'] = True
    return facts


# ---------------------------------------------------------------- report
def render(f, findings, now):
    state = ['OK', 'AMBER', 'RED'][overall(findings)]
    lines = [f'# News pipeline health: {state}', f'_{now.strftime("%Y-%m-%d %H:%M")} UTC, last {f["window_h"]} h. Read-only._', '']
    for level, code, msg in sorted(findings, key=lambda x: -LEVEL[x[0]]):
        lines.append(f'- **{level}** {msg} (`{code}`)')
    if not findings:
        lines.append('- Nothing needs attention.')
    lines += ['', '| Check | Result |', '|---|---|']
    if f.get('news_on_cloudflare'):
        lines.append(f'| Cloudflare news feed | Last refreshed {f["feed_fetched_at"]} |')
    else:
        for name in ROBOTS:
            rs = f['runs'][name]
            lines.append(f'| {name} news runs | {sum(r["conclusion"] == "success" for r in rs)} ok, {sum(r["conclusion"] in ("failure", "timed_out") for r in rs)} failed, '
                         f'{sum(r["conclusion"] == "cancelled" and r["event"] == "schedule" for r in rs)} duplicate timer runs cancelled by the guard |')
        lines.append(f'| library publishes | {sum(r["conclusion"] == "success" for r in f["publish"])} ok, {sum(r["conclusion"] in ("failure", "timed_out") for r in f["publish"])} failed |')
    lines.append(f'| site deploys | {sum(r["conclusion"] == "success" for r in f["deploys"])} ok, {sum(r["conclusion"] in ("failure", "timed_out") for r in f["deploys"])} failed |')
    lines.append(f'| articles in last 24 h | {f["last24_count"]} (28-day median {statistics.median(f["day_counts"].values()):.0f}/day) |' if f['day_counts'] else f'| articles in last 24 h | {f["last24_count"]} |')
    lines.append(f'| newest {len(f["newest"])} articles missing | Globe {len(f["missing_globe"])}, Library {len(f["missing_library"])}, Search {len(f["missing_search"])} |')
    lines.append(f'| history archive | {f["archive_total"]} articles, {"%.0f" % f["archive_behind_min"] if f["archive_behind_min"] is not None else "?"} min behind |')
    return state, '\n'.join(lines) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--no-deep-search', action='store_true', help='skip the full search-index download (about 40 MB)')
    ap.add_argument('--summary-file', default=os.environ.get('GITHUB_STEP_SUMMARY'))
    ap.add_argument('--json', help='also write facts and findings to this file')
    ap.add_argument('--now', help='ISO time override (tests)')
    a = ap.parse_args(argv)
    now = parse(a.now) if a.now else dt.datetime.now(dt.timezone.utc)
    f = gather(now, deep_search=not a.no_deep_search, token=os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN'))
    findings = evaluate(f, now)
    state, text = render(f, findings, now)
    print(text)
    if a.summary_file:
        with open(a.summary_file, 'a', encoding='utf-8') as fh:
            fh.write(text)
    if a.json:
        json.dump({'state': state, 'findings': findings, 'facts': f}, open(a.json, 'w'), indent=1)
    return 2 if state == 'RED' else 0


if __name__ == '__main__':
    sys.exit(main())

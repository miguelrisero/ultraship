"""Every CI reader on a host shares one cache per PR, run or commit; a fake `gh` stands in for GitHub."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/ship/skills/ship/scripts'
PR_STATE = SCRIPTS / 'pr_state.py'
URL = 'https://github.com/o/r/pull/7'
SHA = 'abc123' + '0' * 34
# Each call logs its lane and arguments, then takes the next queued answer of its kind; the last answer repeats.
# Like GitHub, an unchanged answer whose ETag the call sends comes back as 304, and only a 200 spends quota.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
folder = Path(os.environ['FAKE_GH'])
args = sys.argv[1:]
with open(folder / 'events', 'a') as events:
    events.write(json.dumps({'lane': os.environ.get('LANE', 'waiter'), 'call': args}) + '\n')
if args[1] == 'rate_limit':  # the filtered reset of a spent budget; empty when none is spent
    sys.exit(print((folder / 'rate_limit').read_text() if (folder / 'rate_limit').exists() else ''))
query = next((arg for arg in args if arg.startswith('query=')), '')
kind = 'required' if 'ref(qualifiedName' in query else 'graphql' if args[1] == 'graphql' else 'runs'
queue = folder / kind
answers = json.loads(queue.read_text())
answer = answers.pop(0) if len(answers) > 1 else answers[0]
queue.write_text(json.dumps(answers))
time.sleep(answer.get('delay', 0))
status, headers, body = answer.get('status', 200), answer.get('headers', {}), answer.get('body')
sent = args[args.index('-H') + 1].split(': ', 1)[1] if '-H' in args else None
if status == 200 and sent and sent == headers.get('ETag'):
    status, body = 304, None
elif status == 200:
    with open(folder / 'spent', 'a') as spent:
        spent.write('1\n')
sys.stdout.write(f'HTTP/2.0 {status} X\n' + ''.join(f'{name}: {value}\r\n' for name, value in headers.items())
                 + '\r\n' + ('' if body is None else json.dumps(body)))
if status > 299:
    sys.stderr.write(answer.get('error', f'gh: HTTP {status}') + '\n')
    sys.exit(1)
'''
# The fake sleep logs its pause, then runs SLEEP_HOOK as another lane: the time that passes while a waiter sleeps.
FAKE_SLEEP = '''#!/bin/sh
printf '{"lane": "%s", "sleep": %s}\\n' "${LANE:-waiter}" "$1" >> "$FAKE_GH/events"
[ -z "$SLEEP_HOOK" ] || LANE=other sh -c "$SLEEP_HOOK"
'''


def runs(status='completed', conclusion='success', etag='"r1"', **extra):
    run = {'id': 9, 'name': 'CI', 'path': '.github/workflows/ci.yml', 'status': status, 'conclusion': conclusion}
    return {'headers': {'ETag': etag, 'X-Ratelimit-Remaining': '4000'},
            'body': {'total_count': 1, 'workflow_runs': [run]}, **extra}


def one_run(run_id, status='completed', conclusion='success', etag='"o1"'):
    return {'headers': {'ETag': etag}, 'body': {'id': run_id, 'name': 'CI', 'path': '.github/workflows/ci.yml',
                                                'status': status, 'conclusion': conclusion}}


def pull_request(bucket, **extra):
    """A GraphQL answer for PR 7 in o/r whose required `build` check is pending, passed or failed."""
    status, conclusion = ('IN_PROGRESS', None) if bucket == 'pending' else ('COMPLETED', bucket.upper())
    check = {'__typename': 'CheckRun', 'name': 'build', 'status': status, 'conclusion': conclusion,
             'startedAt': '2026-12-09T10:00:00Z', 'detailsUrl': 'https://github.com/o/r/actions/runs/9/job/1',
             'isRequired': True, 'checkSuite': {'workflowRun': {
                 'databaseId': 9, 'createdAt': '2026-12-09T09:59:00Z', 'event': 'pull_request',
                 'workflow': {'name': 'CI'}}}}
    pr = {'url': URL, 'number': 7, 'state': 'OPEN', 'isDraft': True, 'headRefOid': SHA, 'baseRefName': 'main',
          'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN', 'mergedAt': None, 'mergeCommit': None,
          'timelineItems': {'nodes': []},
          'commits': {'nodes': [{'commit': {
              'oid': SHA, 'statusCheckRollup': {'state': 'PENDING', 'contexts': {
                  'pageInfo': {'hasNextPage': False, 'endCursor': 'C'}, 'nodes': [check]}},
              'checkSuites': {'pageInfo': {'hasNextPage': False, 'endCursor': 'S'}, 'nodes': []}}}]},
          'reviewThreads': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': []}}
    return {'headers': {'X-Ratelimit-Remaining': '4000'}, 'body': {'data': {
        'rateLimit': {'cost': 1, 'remaining': 4000, 'resetAt': '2026-12-09T11:00:00Z'},
        'repository': {'pullRequest': pr}}}, **extra}


REQUIRED = {'body': {'data': {'repository': {'ref': {
    'branchProtectionRule': {'requiresStatusChecks': True, 'requiredStatusCheckContexts': ['build']},
    'refUpdateRule': None, 'rules': {'pageInfo': {'hasNextPage': False}, 'nodes': []}}}}}}


def limited(reset, resource):
    """GitHub's answer once a budget is spent: REST says 403, GraphQL says RATE_LIMITED; both name the reset."""
    headers = {'X-Ratelimit-Remaining': '0', 'X-Ratelimit-Reset': str(reset), 'X-Ratelimit-Resource': resource}
    if resource == 'core':
        return {'status': 403, 'headers': headers, 'body': {'message': 'API rate limit exceeded'},
                'error': 'gh: API rate limit exceeded for user ID 1. (HTTP 403)'}
    return {'headers': headers, 'body': {'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]}}


class SharedCIStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in (('gh', FAKE_GH), ('sleep', FAKE_SLEEP)):
            (self.tmp / name).write_text(text)
            (self.tmp / name).chmod(0o755)
        self.state = self.tmp / 'state/ultraship/pr-state'
        self.env = {key: value for key, value in os.environ.items() if key not in (
            'BC_BACKEND_URL', 'PR_STATE_SOURCE', 'PR_STATE_CMD', 'GH_REPO', 'SLEEP_HOOK', 'LANE',
            'WATCH_CHECKS_IGNORE', 'GH_WAIT_INTERVAL', 'GH_WAIT_TIMEOUT')}
        self.env.update(PATH=f'{self.tmp}{os.pathsep}{os.environ["PATH"]}', FAKE_GH=str(self.tmp),
                        XDG_STATE_HOME=str(self.tmp / 'state'), TMPDIR=str(self.tmp), BC_DATA_DIR=str(self.tmp))

    def queue(self, kind, *answers):
        (self.tmp / kind).write_text(json.dumps(list(answers)))

    def events(self, lane=None):
        path = self.tmp / 'events'
        events = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [event for event in events if lane in (None, event['lane'])]

    def calls(self, lane=None):
        return [event['call'] for event in self.events(lane) if 'call' in event]

    def snapshot_calls(self, lane):
        return [call for call in self.calls(lane) if 'pullRequest(number' in ' '.join(call)]

    def spent(self):
        path = self.tmp / 'spent'
        return len(path.read_text().splitlines()) if path.exists() else 0

    def reader(self, *args):
        return subprocess.Popen(['python3', str(PR_STATE), *args], env=self.env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def read(self, *args):
        process = self.reader(*args)
        out, err = process.communicate(timeout=30)
        return process.returncode, out, err

    def entry(self, name):
        return self.state / f'ci-o-r-{name}.json'

    def age(self, name, seconds=61):
        """Make the cached answer `seconds` older, as if no reader had read it since."""
        kept = json.loads(self.entry(name).read_text())
        kept['polled'] -= seconds
        self.entry(name).write_text(json.dumps(kept))

    def test_two_concurrent_callers_make_one_fetch(self):
        self.queue('runs', runs(delay=1))
        commit_run = ('run', 'o/r', '--workflow', 'ci.yml', '--commit', SHA, '--cache-since', str(int(time.time())))
        first, second = self.reader(*commit_run), self.reader(*commit_run)
        for process in (first, second):
            out, err = process.communicate(timeout=30)
            self.assertEqual((process.returncode, out), (0, 'run 9 completed success\n'), err)
        self.assertEqual(len(self.calls()), 1)
        # Two waits on one PR share one snapshot read the same way.
        self.queue('graphql', pull_request('success', delay=1))
        since = str(int(time.time()))
        first, second = self.reader('snapshot', URL, '--cache-since', since), self.reader(
            'snapshot', URL, '--cache-since', since)
        outs = [process.communicate(timeout=30)[0] for process in (first, second)]
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(len(self.calls()), 2)
        # One file per key, readable by the user only, and no temporary file left behind.
        self.assertEqual(sorted(path.name for path in self.state.iterdir()),
                         [f'ci-o-r-{SHA}.json', f'ci-o-r-{SHA}.json.lock', 'ci-o-r-pr7.json', 'ci-o-r-pr7.json.lock'])
        for path in self.state.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path.name)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)

    def test_a_second_read_within_60_seconds_makes_no_call(self):
        self.queue('runs', runs('in_progress', None))
        commit_run = ('run', 'o/r', '--workflow', 'CI', '--commit', SHA, '--cache-since', str(int(time.time())))
        for _ in range(3):
            self.assertEqual(self.read(*commit_run)[:2], (0, 'run 9 in_progress\n'))
        self.assertEqual(len(self.calls()), 1)
        self.age(SHA)
        self.read(*commit_run)
        self.assertEqual(len(self.calls()), 2)
        # A wait's snapshot uses an answer polled after the wait started; a live read always reads GitHub.
        self.queue('graphql', pull_request('pending'))
        started = str(int(time.time()))
        self.assertEqual(self.read('snapshot', URL)[0], 0)
        self.assertEqual(self.read('snapshot', URL, '--cache-since', started)[0], 0)
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.read('snapshot', URL)[0], 0)
        self.assertEqual(len(self.calls()), 4)
        self.assertEqual(self.read('snapshot', URL, '--cache-since', str(int(time.time()) + 5))[0], 0)
        self.assertEqual(len(self.calls()), 5)

    def test_a_304_keeps_the_cached_answer_and_costs_no_quota(self):
        self.queue('runs', runs('in_progress', None, etag='"r1"'))
        self.assertEqual(self.read('run', 'o/r', '--workflow', 'ci.yml', '--commit', SHA)[:2],
                         (0, 'run 9 in_progress\n'))
        self.assertEqual(self.spent(), 1)
        kept = json.loads(self.entry(SHA).read_text())
        # A live read still sends the kept ETag.
        self.assertEqual(self.read('run', 'o/r', '--workflow', 'ci.yml', '--commit', SHA), (0, 'run 9 in_progress\n', ''))
        call = self.calls()[-1]
        self.assertEqual(call[call.index('-H') + 1], 'If-None-Match: "r1"')
        self.assertEqual(self.spent(), 1)
        again = json.loads(self.entry(SHA).read_text())
        self.assertEqual((again['answer'], again['etag'], again['free']), (kept['answer'], '"r1"', 1))
        self.assertGreaterEqual(again['polled'], kept['polled'])
        # A changed run comes back as 200 with a new ETag and replaces the answer.
        self.queue('runs', runs(etag='"r2"'))
        self.assertEqual(self.read('run', 'o/r', '--workflow', 'ci.yml', '--commit', SHA)[:2],
                         (0, 'run 9 completed success\n'))
        self.assertEqual((self.spent(), json.loads(self.entry(SHA).read_text())['etag']), (2, '"r2"'))

    def test_a_rate_limit_makes_every_waiter_sleep_until_the_reset(self):
        reset = int(time.time()) + 600
        self.queue('runs', limited(reset, 'core'), runs())
        code, _, err = self.read('run', 'o/r', '5')
        self.assertEqual(code, 75, err)
        self.assertIn('API rate limit exceeded', err)
        self.assertEqual((self.state / 'rate-limit-core').read_text(), str(reset))
        # Before the reset, no REST read on the host calls GitHub.
        for args in (('run', 'o/r', '5'), ('run', 'o/r', '6'), ('run', 'o/r', '--workflow', 'ci.yml', '--commit', SHA)):
            code, _, err = self.read(*args)
            self.assertEqual(code, 75, err)
            self.assertIn(f'API rate limit: the core budget is spent until {reset}', err)
        self.assertEqual(len(self.calls()), 1)
        # The GraphQL budget is separate, so PR snapshots still read.
        self.queue('graphql', limited(reset + 60, 'graphql'), pull_request('success'))
        self.assertEqual(self.read('snapshot', URL)[0], 75)
        self.assertEqual((self.state / 'rate-limit-graphql').read_text(), str(reset + 60))
        self.assertEqual(len(self.calls()), 2)
        # Each waiter sleeps until the later recorded reset plus a random 0-300 seconds. Before that it reads only the
        # free rate_limit endpoint. The fake sleep stands for the reset of the waiter's own budget passing, so the next
        # read calls GitHub once.
        self.queue('required', REQUIRED)
        waiters = (
            ('core', [str(SCRIPTS / 'gh-wait'), 'run', '--workflow', 'ci.yml', '--commit', SHA, '-R', 'o/r'],
             'gh-wait run --workflow ci.yml --commit {} -R o/r exit 0'.format(SHA)),
            ('graphql', ['bash', str(SCRIPTS / 'watch-checks.sh'), URL, '600', '5400'], 'pass\tbuild\t'),
        )
        for resource, argv, final in waiters:
            with self.subTest(resource=resource):
                (self.tmp / 'events').unlink()
                env = {**self.env, 'GH_WAIT_INTERVAL': '300', 'GH_WAIT_TIMEOUT': '5000',
                       'SLEEP_HOOK': f'rm "{self.state}/rate-limit-{resource}"'}
                before = time.time()
                result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
                after = time.time()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(final, result.stdout)
                events = self.events()
                slept = next(index for index, event in enumerate(events) if 'sleep' in event)
                self.assertEqual([event['call'][1] for event in events[:slept]], ['rate_limit'], events)
                pause = events[slept]['sleep']
                self.assertTrue(reset + 60 - after <= pause <= reset + 60 - before + 301, (pause, reset + 60 - before))
                self.assertEqual([event['lane'] for event in events[slept:] if 'call' in event][:1], ['waiter'])

    def test_waiters_report_green_pending_and_failed_through_the_cache(self):
        # The waiter's first poll is live. While it sleeps, another lane reads the PR live and fills the shared
        # file, so every later poll of the waiter reads that file and calls nothing.
        other = f'python3 "{PR_STATE}" snapshot {URL} >/dev/null 2>&1'
        watch = ['bash', str(SCRIPTS / 'watch-checks.sh'), URL, '600', '900']
        check = [str(SCRIPTS / 'gh-wait'), 'check', URL, 'build']
        for bucket, code, line in (('success', 0, 'pass\tbuild\t'), ('failure', 1, 'fail\tbuild\t'),
                                   ('pending', 3, 'checks still pending after 900s')):
            with self.subTest(waiter='watch-checks.sh', bucket=bucket):
                self.queue('graphql', pull_request('pending'), pull_request(bucket))
                self.queue('required', REQUIRED)
                (self.tmp / 'events').unlink(missing_ok=True)
                result = subprocess.run(watch, env={**self.env, 'SLEEP_HOOK': other}, capture_output=True,
                                        text=True, timeout=60)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(line, result.stdout)
                self.assertEqual(len(self.snapshot_calls('waiter')), 1)
                self.assertGreater(len(self.snapshot_calls('other')), 0)
        label = f'check build on PR {URL}'
        for bucket, code, line in (('success', 0, f'{label}: pass SUCCESS'), ('failure', 1, f'{label}: fail FAILURE'),
                                   ('pending', 124, f'{label}: timed out after 2s')):
            with self.subTest(waiter='gh-wait check', bucket=bucket):
                # gh-wait check sleeps one interval before its first, live read.
                self.queue('graphql', pull_request('pending'), pull_request('pending'), pull_request(bucket))
                (self.tmp / 'events').unlink(missing_ok=True)
                env = {**self.env, 'SLEEP_HOOK': other, 'GH_WAIT_TIMEOUT': '2'}
                result = subprocess.run(check, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(line, result.stdout)
                self.assertEqual(len(self.snapshot_calls('waiter')), 1)

    def test_a_new_run_wait_reads_live_after_a_rerun(self):
        # An earlier wait cached a failed run, then `gh run rerun` started it again: a new wait's first read calls
        # GitHub, and the changed ETag brings the new state.
        for argv, line in ((['run', '123', '-R', 'o/r'], 'run 123: run 123 completed success'),
                           (['run', '--workflow', 'ci.yml', '--commit', SHA, '-R', 'o/r'],
                            f'workflow ci.yml at {SHA}: run 9 completed success')):
            with self.subTest(argv=argv):
                by_id = argv[1] == '123'
                self.queue('runs', one_run(123, conclusion='failure') if by_id else runs(conclusion='failure'))
                self.assertIn('completed failure', self.read('run', 'o/r', *(
                    ['123'] if by_id else ['--workflow', 'ci.yml', '--commit', SHA]))[1])
                self.queue('runs', one_run(123, etag='"o2"') if by_id else runs(etag='"r2"'))
                env = {**self.env, 'GH_WAIT_INTERVAL': '300', 'GH_WAIT_TIMEOUT': '5'}
                result = subprocess.run([str(SCRIPTS / 'gh-wait'), *argv], env=env, capture_output=True, text=True,
                                        timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(line, result.stdout)
        # The forced GitHub source reads live even with --cache-since.
        calls = len(self.calls())
        self.queue('runs', one_run(123, 'in_progress', None, etag='"o3"'))
        self.env['PR_STATE_SOURCE'] = 'github'
        self.assertEqual(self.read('run', 'o/r', '123', '--cache-since', str(int(time.time())))[:2],
                         (0, 'run 123 in_progress\n'))
        self.assertEqual(len(self.calls()), calls + 1)

    def test_a_write_deletes_answer_files_older_than_a_day(self):
        self.state.mkdir(parents=True)
        old, old_lock, recent = self.entry('pr1'), self.state / 'ci-o-r-pr1.json.lock', self.entry('pr2')
        required = self.state / 'required-o-r-main.json'
        day_ago = time.time() - 86400 - 60
        for path in (old, old_lock, recent, required):
            path.write_text('{}')
        for path in (old, old_lock, required):
            os.utime(path, (day_ago, day_ago))
        self.queue('runs', one_run(5))
        self.assertEqual(self.read('run', 'o/r', '5')[:2], (0, 'run 5 completed success\n'))
        self.assertFalse(old.exists())
        self.assertTrue(all(path.exists() for path in (old_lock, recent, required, self.entry('run5'))))

    def test_a_recorded_reset_more_than_3700_seconds_ahead_is_ignored(self):
        # A host clock far behind GitHub must not block every read, the merge gate included, for over an hour.
        self.state.mkdir(parents=True)
        (self.state / 'rate-limit-core').write_text(str(int(time.time()) + 4000))
        self.queue('runs', one_run(5))
        self.assertEqual(self.read('run', 'o/r', '5')[:2], (0, 'run 5 completed success\n'))
        self.assertEqual(len(self.calls()), 1)
        (self.state / 'rate-limit-core').write_text(str(int(time.time()) + 3600))
        self.assertEqual(self.read('run', 'o/r', '6')[0], 75)
        self.assertEqual(len(self.calls()), 1)

    def test_an_existing_cache_folder_gets_mode_700(self):
        self.state.mkdir(parents=True)
        self.state.chmod(0o755)
        self.queue('runs', one_run(5))
        self.assertEqual(self.read('run', 'o/r', '5')[0], 0)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)


if __name__ == '__main__':
    unittest.main()

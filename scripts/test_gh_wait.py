"""gh-wait waits on GitHub in one background call; fake `gh`, pr_state.py, `sleep` and `timeout` commands stand in."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
GH_WAIT = ROOT / 'plugins/ship/skills/ship/scripts/gh-wait'
REAL_SLEEP = shutil.which('sleep')
spec = importlib.util.spec_from_file_location('bounded_loops', ROOT / 'scripts/test_bounded_loops.py')
bounded_loops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bounded_loops)

# Each call takes the next queued `<exit code>|<JSON>[|<error>]` line for its key; the last line repeats.
# The fake applies the caller's --jq filter as gh does, so the script's filters run too.
# A nonzero code prints the error, by default an HTTP 502, after the JSON when the line has one.
FAKE_GH = r'''#!/bin/sh
printf '%s\n' "$*" >> "$GH_FAKE/calls"
case "$*" in
  *statuses*) key=status ;;
  *deployments*) key=deploy ;;
  *) key=$1 ;;
esac
queue="$GH_FAKE/$key"
line=$(head -n 1 "$queue")
[ "$(wc -l < "$queue")" -le 1 ] || sed -i 1d "$queue"
filter=.
previous=
for argument in "$@"; do
  [ "$previous" = --jq ] && filter=$argument
  previous=$argument
done
code=${line%%|*}
rest=${line#*|}
body=${rest%%|*}
error=${rest#"$body"}
error=${error#|}
[ -z "$body" ] || printf '%s\n' "$body" | jq -r "$filter"
[ "$code" = 0 ] || echo "${error:-HTTP 502: fake outage}" >&2
exit "$code"
'''
# The fake pr_state.py takes the next queued `<exit code>|<answer>[|<error>]` line from the queue of its subcommand,
# prints the answer as is, and prints the error, by default a temporary outage, on a nonzero code.
FAKE_READER = r'''#!/bin/sh
printf 'pr_state %s\n' "$*" >> "$GH_FAKE/calls"
queue="$GH_FAKE/$1"
line=$(head -n 1 "$queue")
[ "$(wc -l < "$queue")" -le 1 ] || sed -i 1d "$queue"
code=${line%%|*}
rest=${line#*|}
body=${rest%%|*}
error=${rest#"$body"}
error=${error#|}
[ -z "$body" ] || printf '%s\n' "$body"
[ "$code" = 0 ] || echo "${error:-pr_state.py: HTTP 502: fake outage}" >&2
exit "$code"
'''
# The fake sleep records its argument and returns at once; the fake timeout records its cap and runs the command.
FAKE_SLEEP = '#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$GH_FAKE/sleeps"\n'
FAKE_TIMEOUT = '#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$GH_FAKE/caps"\nshift\nexec "$@"\n'
# The fake watch-checks.sh records its arguments and environment, then exits with FAKE_EXIT.
FAKE_WATCH = '''#!/usr/bin/env bash
printf '%s\\n' "$@" > "$GH_FAKE/watch-args"
printf '%s\\n' "$WATCH_CHECKS_IGNORE" > "$GH_FAKE/watch-env"
echo 'watch-checks output'
exit "$FAKE_EXIT"
'''
OPEN, MERGED = '0|{"state":"OPEN","checks":[]}', '0|{"state":"MERGED","checks":[]}'
RUN = '0|run 5 %s'
LIST = '0|run 9 %s'
DEPLOYMENT = '0|deployment 3 %s'
FAILED = '1|'
TEMPORARY_READ = '75|'
NOW = 1_800_000_000  # the fake `date` epoch
SHA = 'abc123' + '0' * 34  # GitHub filters runs by the full SHA
LIMITED_READ = '75||pr_state.py: GraphQL: API rate limit exceeded (RATE_LIMITED)'


def budget(core_remaining, core_reset, graphql_remaining=5000, graphql_reset=NOW + 3600):
    return '0|' + json.dumps({'resources': {'core': {'remaining': core_remaining, 'reset': core_reset},
                                            'graphql': {'remaining': graphql_remaining, 'reset': graphql_reset}}})


def checks(state, bucket, started='2026-12-05T10:05:00Z'):
    """A snapshot whose review check shows `state` the way `gh pr checks` does: the conclusion, or the status."""
    status, conclusion = (state, None) if bucket == 'pending' else ('COMPLETED', state)
    review = {'name': 'better-review/review', 'status': status, 'conclusion': conclusion, 'bucket': bucket,
              'startedAt': started}
    ci = {'name': 'ci', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'bucket': 'pass', 'startedAt': started}
    return '0|' + json.dumps({'state': 'OPEN', 'checks': [ci, review]})


class GhWaitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name)
        for name, text in (('gh', FAKE_GH), ('pr_state', FAKE_READER), ('sleep', FAKE_SLEEP),
                           ('timeout', FAKE_TIMEOUT)):
            (self.fake / name).write_text(text)
            (self.fake / name).chmod(0o755)

    def wait(self, args, queues=None, timeout='5', script=GH_WAIT, **env):
        for key, responses in (queues or {}).items():
            (self.fake / key).write_text(''.join(response + '\n' for response in responses))
        for name in ('calls', 'sleeps', 'caps'):
            (self.fake / name).write_text('')
        env = {**os.environ, 'PATH': f'{self.fake}{os.pathsep}{os.environ["PATH"]}', 'GH_FAKE': str(self.fake),
               'PR_STATE_CMD': str(self.fake / 'pr_state'), 'GH_WAIT_INTERVAL': '0', 'GH_WAIT_TIMEOUT': timeout,
               'XDG_STATE_HOME': str(self.fake / 'state'), **env}
        env = {key: value for key, value in env.items() if value is not None}
        result = subprocess.run([str(script), *args], env=env, capture_output=True, text=True, timeout=30)
        return result, (self.fake / 'calls').read_text().splitlines()

    def lines(self, name):
        return (self.fake / name).read_text().splitlines()

    def assert_exit(self, result, code, final):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], f'gh-wait {final} exit {code}')

    def test_merged(self):
        result, calls = self.wait(['merged', '7'], {'snapshot': [OPEN, MERGED]})
        self.assert_exit(result, 0, 'merged 7')
        self.assertEqual(result.stdout.splitlines(), ['PR 7: OPEN', 'PR 7: MERGED', 'gh-wait merged 7 exit 0'])
        # The first read is live; a later read can use a server answer polled after the wait started.
        self.assertEqual(calls[0], 'pr_state snapshot 7')
        self.assertRegex(calls[1], r'^pr_state snapshot 7 --cache-since [0-9]+$')
        self.assertLessEqual(abs(int(calls[1].split()[-1]) - time.time()), 30)
        # A failed first read leaves the next read live too.
        result, calls = self.wait(['merged', '7'], {'snapshot': [TEMPORARY_READ, OPEN, OPEN, MERGED]})
        self.assert_exit(result, 0, 'merged 7')
        self.assertEqual(calls[:2], ['pr_state snapshot 7', 'pr_state snapshot 7'])
        self.assertTrue(all(' --cache-since ' in call for call in calls[2:]), calls)
        result, _ = self.wait(['merged', '7'], {'snapshot': ['0|{"state":"CLOSED","checks":[]}']})
        self.assert_exit(result, 1, 'merged 7')
        result, calls = self.wait(['merged', '7'], {'snapshot': [OPEN]}, timeout='2')
        self.assert_exit(result, 124, 'merged 7')
        # Unchanged samples stay silent: one state line, the timeout line and the final line.
        self.assertEqual(result.stdout.splitlines(),
                         ['PR 7: OPEN', 'PR 7: timed out after 2s', 'gh-wait merged 7 exit 124'])
        self.assertGreater(len(calls), 1)
        result, _ = self.wait(['merged', '7'], {'snapshot': [OPEN, TEMPORARY_READ, MERGED]})
        self.assert_exit(result, 0, 'merged 7')
        self.assertIn('PR 7: read failed: pr_state.py: HTTP 502: fake outage', result.stdout)

    def test_first_read_errors(self):
        modes = (
            (['merged', '7'], 'snapshot', MERGED),
            (['check', '7', 'better-review/review'], 'snapshot', checks('SUCCESS', 'pass')),
            (['run', '5', '-R', 'o/r'], 'run', RUN % 'completed success'),
            (['run', '--workflow', 'ci.yml', '--commit', SHA, '-R', 'o/r'], 'run', LIST % 'completed success'),
            (['deploy', 'o/r', 'abc123', 'Preview'], 'deploy', DEPLOYMENT % 'success'),
        )
        # Every first-read error that is not known to be temporary ends the wait at once.
        for code, error in ((1, 'HTTP 404: Not Found'), (1, 'HTTP 401: Bad credentials'),
                            (1, 'HTTP 403: Resource not accessible by integration'),
                            (1, 'GraphQL: Could not resolve to a PullRequest with the number of 7.'),
                            (1, 'failed to run git: fatal: not a git repository (or any of the parent directories)'),
                            (1, 'could not find any workflows named ci.yml'),
                            (1, "GraphQL: Could not resolve to a Repository with the name 'acme/mtls-gateway'."),
                            (1, 'HTTP 404: Not Found (https://api.github.com/repos/acme/geofence-connection-pool)'),
                            (1, 'could not find any workflows named timeout-check.yml'),
                            (1, "GraphQL: Could not resolve to a Repository with the name 'acme/eof-tools'."),
                            (1, "GraphQL: Could not resolve to a Repository with the name 'acme/EOF'."),
                            (1, 'HTTP 404: Not Found (https://api.github.com/repos/acme/EOF)'),
                            (1, 'no pull requests found for branch "fix-timeout"'),
                            (4, 'To get started with GitHub CLI, please run:  gh auth login'),
                            # pr_state.py exit 4 is hard even when a repository name reads like a temporary error.
                            (4, "pr_state.py: GraphQL: Could not resolve to a Repository with the name 'acme/rate limit'."),
                            (127, "timeout: failed to run command 'gh': No such file or directory")):
            for args, key, success in modes:
                with self.subTest(error=error, args=args):
                    result, calls = self.wait(args, {key: [f'{code}||{error}', success]})
                    self.assert_exit(result, 4, ' '.join(args))
                    self.assertIn(f'first read failed: {error}', result.stdout)
                    self.assertEqual(len(calls), 1)
        # A known temporary error on the first read retries like any later read.
        for code, error in ((1, 'HTTP 502: Bad Gateway'), (1, 'HTTP 503: Service Unavailable'),
                            (1, 'HTTP 429: Too Many Requests'), (1, 'HTTP 403: API rate limit exceeded for user'),
                            (1, 'GraphQL: RATE_LIMITED'), (1, 'dial tcp: lookup api.github.com: i/o timeout'),
                            (1, 'read tcp: connection reset by peer'), (1, 'net/http: TLS handshake timeout'),
                            (1, 'unexpected EOF'), (124, 'stopped at the cap'),
                            (75, 'pr_state.py: the GitHub read timed out after 45 seconds'),
                            (1, 'Post "https://api.github.com/graphql": context deadline exceeded'),
                            (1, 'net/http: request canceled (Client.Timeout exceeded while awaiting headers)'),
                            (1, 'write tcp 10.0.0.2:443: write: broken pipe'),
                            (1, 'Get "https://api.github.com/repos/o/r/actions/runs/5": EOF')):
            for args, key, success in modes:
                with self.subTest(error=error, args=args):
                    result, calls = self.wait(args, {key: [f'{code}||{error}', success]})
                    self.assert_exit(result, 0, ' '.join(args))
                    self.assertIn(f'read failed: {error}', result.stdout)
                    self.assertNotIn('first read failed', result.stdout)

    def test_failed_reads_never_count_as_success(self):
        result, calls = self.wait(['merged', '7'], {'snapshot': [OPEN, TEMPORARY_READ]}, timeout='2')
        self.assert_exit(result, 124, 'merged 7')
        self.assertGreater(len(calls), 2)
        result, calls = self.wait(['merged', '7'], {'snapshot': [TEMPORARY_READ]}, timeout='2')
        self.assert_exit(result, 124, 'merged 7')
        self.assertGreater(len(calls), 2)

    def test_check(self):
        args = ['check', '7', 'better-review/review']
        label = 'check better-review/review on PR 7'
        absent = '0|' + json.dumps({'state': 'OPEN', 'checks': [
            {'name': 'ci', 'status': 'COMPLETED', 'conclusion': 'SUCCESS', 'bucket': 'pass',
             'startedAt': '2026-12-05T10:00:00Z'}]})
        result, calls = self.wait(args, {'snapshot': [absent, checks('IN_PROGRESS', 'pending'),
                                                      checks('SUCCESS', 'pass')]})
        self.assert_exit(result, 0, 'check 7 better-review/review')
        self.assertEqual(result.stdout.splitlines(), [
            f'{label}: not reported yet', f'{label}: pending IN_PROGRESS', f'{label}: pass SUCCESS',
            'gh-wait check 7 better-review/review exit 0'])
        self.assertEqual(calls[0], 'pr_state snapshot 7')
        # Babysit treats neutral as no coverage, so every final result except success fails the wait.
        for state, bucket in (('NEUTRAL', 'skipping'), ('SKIPPED', 'skipping'), ('FAILURE', 'fail'),
                              ('CANCELLED', 'cancel')):
            with self.subTest(state=state):
                result, _ = self.wait(args, {'snapshot': [checks(state, bucket)]})
                self.assert_exit(result, 1, 'check 7 better-review/review')
                self.assertIn(f'{label}: {bucket} {state}', result.stdout)
        result, _ = self.wait(args, {'snapshot': [checks('QUEUED', 'pending')]}, timeout='1')
        self.assert_exit(result, 124, 'check 7 better-review/review')
        result, _ = self.wait(args, {'snapshot': [checks('IN_PROGRESS', 'pending'), TEMPORARY_READ,
                                                  checks('SUCCESS', 'pass')]})
        self.assert_exit(result, 0, 'check 7 better-review/review')
        self.assertIn('read failed', result.stdout)
        # A head with no check yet is an absent check.
        result, _ = self.wait(args, {'snapshot': [OPEN, checks('SUCCESS', 'pass')]})
        self.assert_exit(result, 0, 'check 7 better-review/review')
        self.assertEqual(result.stdout.splitlines()[:-1], [f'{label}: not reported yet', f'{label}: pass SUCCESS'])

    def test_check_after_a_trigger_ignores_older_runs(self):
        old = checks('SUCCESS', 'pass', started='2026-12-05T09:00:00Z')
        queued = checks('QUEUED', 'pending', started=None)
        args = ['check', '7', 'better-review/review', '--after', '2026-12-05T10:00:00Z']
        result, _ = self.wait(args, {'snapshot': [old, queued, checks('IN_PROGRESS', 'pending'),
                                                  checks('SUCCESS', 'pass')]})
        self.assert_exit(result, 0, ' '.join(args))
        label = 'check better-review/review on PR 7'
        self.assertEqual(result.stdout.splitlines()[:-1], [
            f'{label}: not reported yet', f'{label}: pending IN_PROGRESS', f'{label}: pass SUCCESS'])
        result, _ = self.wait(args, {'snapshot': [old]}, timeout='1')
        self.assert_exit(result, 124, ' '.join(args))
        result, _ = self.wait(args[:3], {'snapshot': [old]})
        self.assert_exit(result, 0, 'check 7 better-review/review')

    def test_run_by_id(self):
        args = ['run', '5', '-R', 'o/r']
        result, calls = self.wait(args, {'run': [RUN % 'queued', RUN % 'completed success']})
        self.assert_exit(result, 0, 'run 5 -R o/r')
        self.assertEqual(result.stdout.splitlines()[:-1], ['run 5: run 5 queued', 'run 5: run 5 completed success'])
        # The first read is live, so a rerun after an earlier wait shows; a later read can use the host-wide cache.
        self.assertEqual(calls[0], 'pr_state run o/r 5')
        self.assertRegex(calls[1], r'^pr_state run o/r 5 --cache-since [0-9]+$')
        for conclusion in ('failure', 'cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                result, _ = self.wait(args, {'run': [RUN % f'completed {conclusion}']})
                self.assert_exit(result, 1, 'run 5 -R o/r')
        result, _ = self.wait(args, {'run': [RUN % 'in_progress']}, timeout='1')
        self.assert_exit(result, 124, 'run 5 -R o/r')
        result, _ = self.wait(args, {'run': [RUN % 'queued', TEMPORARY_READ, RUN % 'completed success']})
        self.assert_exit(result, 0, 'run 5 -R o/r')
        self.assertIn('read failed', result.stdout)

    def test_run_without_a_repository_names_the_working_directory_repository(self):
        result, calls = self.wait(['run', '5'], {'repo': ['0|{"nameWithOwner":"o/r"}'],
                                                 'run': [RUN % 'queued', RUN % 'completed success']})
        self.assert_exit(result, 0, 'run 5')
        self.assertTrue(calls[0].startswith('repo view --json nameWithOwner'))
        self.assertEqual(calls[1], 'pr_state run o/r 5')
        self.assertRegex(calls[2], r'^pr_state run o/r 5 --cache-since [0-9]+$')
        self.assertEqual(len(calls), 3)
        result, calls = self.wait(['run', '5'], {'repo': ['1||not a git repository']})
        self.assert_exit(result, 4, 'run 5')
        self.assertIn('first read failed: not a git repository', result.stdout)
        self.assertEqual(len(calls), 1)
        # A temporary error of the lookup retries like any first read.
        result, calls = self.wait(['run', '5'], {'repo': ['1||HTTP 502: Bad Gateway', '0|{"nameWithOwner":"o/r"}'],
                                                 'run': [RUN % 'completed success']})
        self.assert_exit(result, 0, 'run 5')
        self.assertIn('read failed: HTTP 502: Bad Gateway', result.stdout)
        self.assertEqual(calls[2], 'pr_state run o/r 5')

    def test_run_by_workflow_waits_for_a_run_to_exist(self):
        args = ['run', '--workflow', 'ci.yml', '--commit', SHA, '-R', 'o/r']
        final = ' '.join(args)
        result, calls = self.wait(args, {'run': ['0|no run yet', '0|no run yet', LIST % 'completed success']})
        self.assert_exit(result, 0, final)
        label = f'workflow ci.yml at {SHA}'
        self.assertEqual(result.stdout.splitlines()[:-1],
                         [f'{label}: no run yet', f'{label}: run 9 completed success'])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], f'pr_state run o/r --workflow ci.yml --commit {SHA}')
        self.assertRegex(calls[1], rf'^pr_state run o/r --workflow ci.yml --commit {SHA} --cache-since [0-9]+$')
        result, _ = self.wait(args, {'run': [LIST % 'completed failure']})
        self.assert_exit(result, 1, final)
        result, _ = self.wait(args, {'run': ['0|no run yet']}, timeout='1')
        self.assert_exit(result, 124, final)
        result, _ = self.wait(args, {'run': ['0|no run yet', TEMPORARY_READ, LIST % 'completed success']})
        self.assert_exit(result, 0, final)
        self.assertIn('read failed', result.stdout)

    def test_deploy(self):
        args = ['deploy', 'o/r', 'abc123', 'Preview']
        final = ' '.join(args)
        result, calls = self.wait(args, {'deploy': ['0|no deployment yet', DEPLOYMENT % 'pending',
                                                    DEPLOYMENT % 'in_progress', DEPLOYMENT % 'success']})
        self.assert_exit(result, 0, final)
        label = 'deployment of abc123 in o/r (Preview)'
        self.assertEqual(result.stdout.splitlines()[:-1], [
            f'{label}: no deployment yet', f'{label}: deployment 3 pending',
            f'{label}: deployment 3 in_progress', f'{label}: deployment 3 success'])
        self.assertEqual(calls[0], 'pr_state deploy o/r abc123 Preview')
        self.assertFalse([call for call in calls if not call.startswith('pr_state ')], 'a REST read ran')
        for state in ('failure', 'error', 'inactive'):
            with self.subTest(state=state):
                result, _ = self.wait(args, {'deploy': [DEPLOYMENT % state]})
                self.assert_exit(result, 1, final)
        result, _ = self.wait(args, {'deploy': [DEPLOYMENT % 'queued']}, timeout='1')
        self.assert_exit(result, 124, final)
        result, _ = self.wait(args, {'deploy': ['0|no deployment yet', TEMPORARY_READ, DEPLOYMENT % 'success']})
        self.assert_exit(result, 0, final)
        self.assertIn('read failed', result.stdout)

    def test_checks_runs_watch_checks_with_the_same_arguments(self):
        scripts = self.fake / 'scripts'
        scripts.mkdir()
        script = Path(shutil.copy2(GH_WAIT, scripts / 'gh-wait'))
        shutil.copy2(GH_WAIT.parent / 'installed-copy.sh', scripts)
        (scripts / 'watch-checks.sh').write_text(FAKE_WATCH)
        args = ['12', '0', '0']
        for code in (0, 1, 2, 3, 4, 5):
            with self.subTest(code=code):
                result, calls = self.wait(['checks', *args], script=script,
                                          FAKE_EXIT=str(code), WATCH_CHECKS_IGNORE='Merge Queue Gate')
                self.assert_exit(result, code, 'checks ' + ' '.join(args))
                self.assertEqual(result.stdout.splitlines()[0], 'watch-checks output')
                self.assertEqual(self.lines('watch-args'), args)
                self.assertEqual(self.lines('watch-env'), ['Merge Queue Gate'])
                self.assertEqual(calls, [])

    def test_checks_stops_its_child_when_stopped(self):
        scripts = self.fake / 'scripts'
        scripts.mkdir()
        script = Path(shutil.copy2(GH_WAIT, scripts / 'gh-wait'))
        shutil.copy2(GH_WAIT.parent / 'installed-copy.sh', scripts)
        pid_file = self.fake / 'child.pid'
        (scripts / 'watch-checks.sh').write_text(
            f'#!/usr/bin/env bash\nprintf "%s\\n" "$$" > "$GH_FAKE/child.pid"\nexec {REAL_SLEEP} 30\n')
        env = {**os.environ, 'PATH': f'{self.fake}{os.pathsep}{os.environ["PATH"]}', 'GH_FAKE': str(self.fake)}
        wait = subprocess.Popen([str(script), 'checks', '12'], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        child = None
        try:
            deadline = time.monotonic() + 10
            while not pid_file.exists() or not pid_file.read_text().strip():  # bound: the deadline assert exits
                self.assertLess(time.monotonic(), deadline, 'watch-checks.sh never started')
                time.sleep(0.05)
            child = int(pid_file.read_text())
            wait.send_signal(signal.SIGTERM)
            out, _ = wait.communicate(timeout=10)
            self.assertEqual(wait.returncode, 143)
            self.assertEqual(out.splitlines()[-1], 'gh-wait checks 12 exit 143')
            with self.assertRaises(ProcessLookupError):
                os.kill(child, 0)
        finally:
            if wait.poll() is None:
                wait.kill()
                wait.communicate(timeout=10)
            if child is not None:
                try:
                    os.kill(child, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_cadence_and_read_cap(self):
        defaults = {'GH_WAIT_INTERVAL': None, 'GH_WAIT_TIMEOUT': None}
        result, _ = self.wait(['merged', '7'], {'snapshot': [OPEN, OPEN, MERGED]}, **defaults)
        self.assert_exit(result, 0, 'merged 7')
        # Other modes read at once and pause one 300-second interval between reads.
        self.assertEqual(self.lines('sleeps'), ['300', '300'])
        self.assertEqual(self.lines('caps'), ['60', '60', '60'])
        result, _ = self.wait(['check', '7', 'better-review/review'],
                              {'snapshot': [checks('IN_PROGRESS', 'pending'), checks('SUCCESS', 'pass')]}, **defaults)
        self.assert_exit(result, 0, 'check 7 better-review/review')
        # The check mode waits one interval before its first read.
        self.assertEqual(self.lines('sleeps'), ['300', '300'])
        self.assertEqual(self.lines('caps'), ['60', '60'])

    def fake_date(self):
        (self.fake / 'date').write_text(f'#!/bin/sh\necho {NOW}\n')
        (self.fake / 'date').chmod(0o755)

    def test_limit_waits_for_the_spent_budget_plus_a_random_part(self):
        self.fake_date()
        for answer, low in ((budget(5, NOW + 600), 60),  # no budget spent: a secondary limit
                            (budget(0, NOW + 600), 600),
                            (budget(5, NOW + 600, 0, NOW + 9 * 3600), 3900),  # at most 65 minutes
                            (budget(0, NOW - 30), 60),
                            (FAILED, 60)):
            with self.subTest(answer=answer):
                result, calls = self.wait(['limit'], {'api': [answer]})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(low <= int(result.stdout) <= low + 300, result.stdout)
                self.assertEqual(len(calls), 1)
                self.assertTrue(calls[0].startswith('api rate_limit --jq'), calls)
        result, _ = self.wait(['limit', '300'], {'api': [budget(5, NOW + 600)]})  # the caller's poll is the floor
        self.assertTrue(300 <= int(result.stdout) <= 600, result.stdout)
        for args in (['limit', '1', '2'], ['limit', 'x'], ['limit', '-5']):
            result, calls = self.wait(args)
            self.assertEqual((result.returncode, calls), (64, []), args)

    def test_limit_takes_the_later_of_the_live_and_the_recorded_reset(self):
        # pr_state.py recorded a spent REST budget; the live read can name a later reset of the other budget.
        self.fake_date()
        record = self.fake / 'state/ultraship/pr-state/rate-limit-core'
        record.parent.mkdir(parents=True)
        for recorded, answer, low in ((NOW + 600, budget(5000, NOW + 3600, 0, NOW + 1200), 1200),
                                      (NOW + 600, budget(0, NOW + 300), 600),
                                      (NOW + 600, FAILED, 600),  # the recorded reset alone when the read fails
                                      (NOW + 3701, FAILED, 60)):  # a skewed clock's reset is ignored
            with self.subTest(recorded=recorded - NOW, answer=answer):
                record.write_text(str(recorded))
                result, calls = self.wait(['limit'], {'api': [answer]})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(low <= int(result.stdout) <= low + 300, result.stdout)
                self.assertEqual(len(calls), 1)
                self.assertTrue(calls[0].startswith('api rate_limit --jq'), calls)

    def test_two_waiters_released_by_one_reset_read_apart(self):
        # Both waiters see the same reset at the same second. One pair in 301 still draws the same random part,
        # so the test draws up to three pairs; all three share a second about once in 27 million runs.
        self.fake_date()
        for _ in range(3):
            pauses = []
            for _waiter in range(2):
                result, _ = self.wait(['merged', '7'], {'snapshot': [LIMITED_READ, MERGED],
                                                        'api': [budget(5000, NOW + 900, 0, NOW + 600)]},
                                      timeout='5000')
                self.assert_exit(result, 0, 'merged 7')
                self.assertIn('read failed: pr_state.py: GraphQL: API rate limit exceeded', result.stdout)
                pauses += self.lines('sleeps')
            self.assertEqual(len(pauses), 2)
            self.assertTrue(all(600 <= int(pause) <= 900 for pause in pauses), pauses)
            if pauses[0] != pauses[1]:
                break
        self.assertNotEqual(pauses[0], pauses[1])
        # The pause stays within the deadline, and a read error that is no rate limit keeps the interval.
        result, _ = self.wait(['merged', '7'], {'snapshot': [LIMITED_READ, MERGED], 'api': [budget(0, NOW + 600)]},
                              timeout='100')
        self.assert_exit(result, 0, 'merged 7')
        self.assertTrue(0 < int(self.lines('sleeps')[0]) <= 100, self.lines('sleeps'))
        result, calls = self.wait(['merged', '7'], {'snapshot': [TEMPORARY_READ, MERGED]}, timeout='5000',
                                  GH_WAIT_INTERVAL='300')
        self.assertEqual(self.lines('sleeps'), ['300'])
        self.assertFalse(any(call.startswith('api rate_limit') for call in calls), calls)

    def test_usage_errors_exit_64_without_reading_github(self):
        for args in ([], ['bogus'], ['checks'], ['check', '7'], ['check', '7', ''], ['check', '7', 'a', 'b'],
                     ['check', '7', 'a', '--after'], ['check', '7', 'a', '--after', '2026-12-05 10:00:00'],
                     ['check', '7', 'a', '--after', '2026-12-05T12:00:00+02:00'],
                     ['merged'], ['merged', '1', '2'], ['run'], ['run', 'abc'],
                     ['run', '5', '6'], ['run', '5', '--workflow', 'x.yml'], ['run', '--workflow', 'x.yml'],
                     ['run', '--commit', 'abc'], ['run', '--workflow', 'x.yml', '--commit', 'abc123'],
                     ['run', '--workflow', 'x.yml', '--commit', 'g' * 40],
                     ['run', '5', '-R'], ['run', '5', '--bogus', 'x'],
                     ['deploy', 'o/r'], ['deploy', 'o/r', 'abc'], ['deploy', 'o/r', 'abc', ''],
                     ['deploy', 'repo', 'abc', 'env'], ['deploy', 'o/r', 'abc', 'env', 'extra']):
            with self.subTest(args=args):
                result, calls = self.wait(args)
                self.assertEqual(result.returncode, 64, result.stdout + result.stderr)
                self.assertEqual(result.stdout.splitlines(), [' '.join(['gh-wait', *args, 'exit', '64'])])
                self.assertEqual(calls, [])
        for name, value in (('GH_WAIT_INTERVAL', 'x'), ('GH_WAIT_TIMEOUT', '-1'), ('GH_WAIT_TIMEOUT', '08')):
            with self.subTest(**{name: value}):
                result, calls = self.wait(['merged', '1'], **{name: value})
                self.assert_exit(result, 64, 'merged 1')
                self.assertEqual(calls, [])

    def test_mktemp_failure_exits_70_with_the_final_line(self):
        result, calls = self.wait(['merged', '7'], {'snapshot': [MERGED]}, TMPDIR=str(self.fake / 'missing'))
        self.assert_exit(result, 70, 'merged 7')
        self.assertEqual(calls, [])

    def test_briefs_carry_the_no_poll_rule(self):
        rule = ('Never poll GitHub: start gh-wait once with Bash run_in_background and end the turn. '
                'Batch only waits on different PRs that gate the same next action.')
        block = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text().split(
            '## Helper standing request\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        self.assertIn(rule, block)
        template = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text().split(
            '## Brief template\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        for line in block.splitlines():
            with self.subTest(template_line=line):
                self.assertIn(line, template)
        for name in ('agents/driver.md', 'agents/driver--sol.md', 'references/writer.md'):
            with self.subTest(name=name):
                self.assertIn('ci-and-locks.md', (ROOT / 'plugins/ship' / name).read_text())
        reference = (ROOT / 'plugins/ship/skills/ship/references/ci-and-locks.md').read_text()
        self.assertIn('Start the wait once, end the turn', reference)
        self.assertIn('Batch only waits on different PRs that gate the same next action', reference)

    def test_defaults_and_loop_bound(self):
        text = GH_WAIT.read_text()
        self.assertIn('interval="${GH_WAIT_INTERVAL:-300}"', text)
        self.assertIn('timeout="${GH_WAIT_TIMEOUT:-10800}"', text)
        self.assertEqual(bounded_loops.unbounded(Path('gh-wait.sh'), text), [])


if __name__ == '__main__':
    unittest.main()

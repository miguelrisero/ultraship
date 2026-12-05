"""gh-wait waits on GitHub in one background call; a fake `gh` stands in for GitHub."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GH_WAIT = ROOT / 'plugins/ship/skills/ship/scripts/gh-wait'
spec = importlib.util.spec_from_file_location('bounded_loops', ROOT / 'scripts/test_bounded_loops.py')
bounded_loops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bounded_loops)

# Each call takes the next queued `<exit code>|<JSON>` line for its key; the last line repeats.
# The fake applies the caller's --jq filter as gh does, so the script's filters run too.
# A nonzero code prints an error and exits with that code, after the JSON when the line has one.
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
body=${line#*|}
[ -z "$body" ] || printf '%s\n' "$body" | jq -r "$filter"
[ "$code" = 0 ] || echo 'HTTP 502: fake outage' >&2
exit "$code"
'''
# The fake watch-checks.sh records its arguments and environment, then exits with FAKE_EXIT.
FAKE_WATCH = '''#!/usr/bin/env bash
printf '%s\\n' "$@" > "$GH_FAKE/watch-args"
printf '%s\\n' "$WATCH_CHECKS_IGNORE" > "$GH_FAKE/watch-env"
exit "$FAKE_EXIT"
'''
RUN = '0|{"databaseId":5,"status":"%s","conclusion":"%s"}'
LIST = '0|[{"databaseId":9,"status":"%s","conclusion":"%s"}]'
STATUS = '0|[{"state":"%s"}]'
CHECKS = '%s|[{"name":"ci","state":"SUCCESS","bucket":"pass"},{"name":"better-review/review","state":"%s","bucket":"%s"}]'


class GhWaitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = Path(tmp.name)
        gh = self.fake / 'gh'
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)

    def wait(self, args, queues=None, timeout='5', script=GH_WAIT, **env):
        for key, responses in (queues or {}).items():
            (self.fake / key).write_text(''.join(response + '\n' for response in responses))
        calls = self.fake / 'calls'
        calls.write_text('')
        env = {**os.environ, 'PATH': f'{self.fake}{os.pathsep}{os.environ["PATH"]}', 'GH_FAKE': str(self.fake),
               'GH_WAIT_INTERVAL': '0', 'GH_WAIT_TIMEOUT': timeout, **env}
        result = subprocess.run([str(script), *args], env=env, capture_output=True, text=True, timeout=30)
        return result, calls.read_text().splitlines()

    def assert_exit(self, result, code):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def test_merged(self):
        result, calls = self.wait(['merged', '7'], {'pr': ['0|{"state":"OPEN"}', '0|{"state":"MERGED"}']})
        self.assert_exit(result, 0)
        self.assertEqual(result.stdout.splitlines(), ['PR 7: OPEN', 'PR 7: MERGED', 'PR 7: exit 0'])
        self.assertEqual(calls[0], 'pr view 7 --json state --jq .state')
        result, _ = self.wait(['merged', '7'], {'pr': ['0|{"state":"CLOSED"}']})
        self.assert_exit(result, 1)
        result, calls = self.wait(['merged', '7'], {'pr': ['0|{"state":"OPEN"}']}, timeout='1')
        self.assert_exit(result, 124)
        # Unchanged samples stay silent: one state line and one final line.
        self.assertEqual(result.stdout.splitlines(), ['PR 7: OPEN', 'PR 7: timed out after 1s'])
        self.assertGreater(len(calls), 1)
        result, _ = self.wait(['merged', '7'], {'pr': ['1|', '0|{"state":"MERGED"}']})
        self.assert_exit(result, 0)
        self.assertIn('PR 7: read failed: HTTP 502: fake outage', result.stdout)

    def test_check(self):
        args = ['check', '7', 'better-review/review']
        label = 'check better-review/review on PR 7'
        absent = '0|[{"name":"ci","state":"SUCCESS","bucket":"pass"}]'
        result, calls = self.wait(args, {'pr': [absent, CHECKS % (0, 'IN_PROGRESS', 'pending'),
                                                CHECKS % (0, 'SUCCESS', 'pass')]})
        self.assert_exit(result, 0)
        self.assertEqual(result.stdout.splitlines(), [
            f'{label}: not reported yet', f'{label}: pending IN_PROGRESS', f'{label}: pass SUCCESS', f'{label}: exit 0'])
        self.assertTrue(calls[0].startswith('pr checks 7 --json name,state,bucket'))
        # Babysit treats neutral as no coverage, so every final result except success fails the wait.
        for state, bucket in (('NEUTRAL', 'skipping'), ('SKIPPED', 'skipping'), ('FAILURE', 'fail'),
                              ('CANCELLED', 'cancel')):
            with self.subTest(state=state):
                result, _ = self.wait(args, {'pr': [CHECKS % (0, state, bucket)]})
                self.assert_exit(result, 1)
                self.assertIn(f'{label}: {bucket} {state}', result.stdout)
        result, _ = self.wait(args, {'pr': [CHECKS % (0, 'QUEUED', 'pending')]}, timeout='1')
        self.assert_exit(result, 124)
        result, _ = self.wait(args, {'pr': ['1|', CHECKS % (0, 'SUCCESS', 'pass')]})
        self.assert_exit(result, 0)
        self.assertIn('read failed', result.stdout)
        # gh can exit nonzero while checks are pending or failing; the printed rows still count.
        result, _ = self.wait(args, {'pr': [CHECKS % (8, 'IN_PROGRESS', 'pending'), CHECKS % (8, 'SUCCESS', 'pass')]})
        self.assert_exit(result, 0)
        self.assertNotIn('read failed', result.stdout)

    def test_failed_reads_never_count_as_success(self):
        result, calls = self.wait(['merged', '7'], {'pr': ['1|']}, timeout='1')
        self.assert_exit(result, 124)
        self.assertGreater(len(calls), 1)

    def test_run_by_id(self):
        args = ['run', '5', '-R', 'o/r']
        result, calls = self.wait(args, {'run': [RUN % ('queued', ''), RUN % ('completed', 'success')]})
        self.assert_exit(result, 0)
        self.assertEqual(result.stdout.splitlines(),
                         ['run 5: run 5 queued', 'run 5: run 5 completed success', 'run 5: exit 0'])
        self.assertTrue(calls[0].startswith('run view 5 -R o/r --json databaseId,status,conclusion'))
        for conclusion in ('failure', 'cancelled', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                result, _ = self.wait(args, {'run': [RUN % ('completed', conclusion)]})
                self.assert_exit(result, 1)
        result, _ = self.wait(args, {'run': [RUN % ('in_progress', '')]}, timeout='1')
        self.assert_exit(result, 124)
        result, _ = self.wait(args, {'run': ['1|', RUN % ('completed', 'success')]})
        self.assert_exit(result, 0)
        self.assertIn('read failed', result.stdout)

    def test_run_by_workflow_waits_for_a_run_to_exist(self):
        args = ['run', '--workflow', 'ci.yml', '--commit', 'abc123', '-R', 'o/r']
        result, calls = self.wait(args, {'run': ['0|[]', '0|[]', LIST % ('completed', 'success')]})
        self.assert_exit(result, 0)
        label = 'workflow ci.yml at abc123'
        self.assertEqual(result.stdout.splitlines(),
                         [f'{label}: no run yet', f'{label}: run 9 completed success', f'{label}: exit 0'])
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0].startswith(
            'run list --workflow ci.yml --commit abc123 --limit 1 -R o/r'))
        result, _ = self.wait(args, {'run': [LIST % ('completed', 'failure')]})
        self.assert_exit(result, 1)
        result, _ = self.wait(args, {'run': ['0|[]']}, timeout='1')
        self.assert_exit(result, 124)
        result, _ = self.wait(args, {'run': ['1|', LIST % ('completed', 'success')]})
        self.assert_exit(result, 0)
        self.assertIn('read failed', result.stdout)

    def test_deploy(self):
        args = ['deploy', 'o/r', 'abc123', 'Preview']
        result, calls = self.wait(args, {'deploy': ['0|[]', '0|[{"id":3}]'],
                                         'status': ['0|[]', STATUS % 'in_progress', STATUS % 'success']})
        self.assert_exit(result, 0)
        label = 'deployment of abc123 in o/r (Preview)'
        self.assertEqual(result.stdout.splitlines(), [
            f'{label}: no deployment yet', f'{label}: deployment 3 pending',
            f'{label}: deployment 3 in_progress', f'{label}: deployment 3 success', f'{label}: exit 0'])
        self.assertTrue(calls[0].startswith(
            'api -X GET repos/o/r/deployments -f sha=abc123 -f environment=Preview -f per_page=1'))
        self.assertTrue(calls[2].startswith('api repos/o/r/deployments/3/statuses?per_page=1'))
        for state in ('failure', 'error', 'inactive'):
            with self.subTest(state=state):
                result, _ = self.wait(args, {'deploy': ['0|[{"id":3}]'], 'status': [STATUS % state]})
                self.assert_exit(result, 1)
        result, _ = self.wait(args, {'deploy': ['0|[{"id":3}]'], 'status': [STATUS % 'queued']}, timeout='1')
        self.assert_exit(result, 124)
        result, calls = self.wait(args, {'deploy': ['1|', '0|[{"id":3}]'], 'status': ['1|', STATUS % 'success']})
        self.assert_exit(result, 0)
        self.assertIn('read failed', result.stdout)
        self.assertEqual(sum('statuses' in call for call in calls), 2)

    def test_checks_runs_watch_checks_with_the_same_arguments(self):
        scripts = self.fake / 'scripts'
        scripts.mkdir()
        script = Path(shutil.copy2(GH_WAIT, scripts / 'gh-wait'))
        (scripts / 'watch-checks.sh').write_text(FAKE_WATCH)
        args = ['12', '0', '0', '--named-checks', '/abs/policy.json']
        for code in (0, 1, 3, 4):
            with self.subTest(code=code):
                result, calls = self.wait(['checks', *args], script=script,
                                          FAKE_EXIT=str(code), WATCH_CHECKS_IGNORE='Merge Queue Gate')
                self.assert_exit(result, code)
                self.assertEqual((self.fake / 'watch-args').read_text().splitlines(), args)
                self.assertEqual((self.fake / 'watch-env').read_text(), 'Merge Queue Gate\n')
                self.assertEqual(calls, [])

    def test_usage_errors_exit_64_without_reading_github(self):
        for args in ([], ['bogus'], ['checks'], ['check', '7'], ['check', '7', ''], ['check', '7', 'a', 'b'],
                     ['merged'], ['merged', '1', '2'], ['run'], ['run', 'abc'],
                     ['run', '5', '6'], ['run', '5', '--workflow', 'x.yml'], ['run', '--workflow', 'x.yml'],
                     ['run', '--commit', 'abc'], ['run', '5', '-R'], ['run', '5', '--bogus', 'x'],
                     ['deploy', 'o/r'], ['deploy', 'repo', 'abc'], ['deploy', 'o/r', 'abc', 'env', 'extra']):
            with self.subTest(args=args):
                result, calls = self.wait(args)
                self.assert_exit(result, 64)
                self.assertEqual(calls, [])
        for name, value in (('GH_WAIT_INTERVAL', 'x'), ('GH_WAIT_TIMEOUT', '-1'), ('GH_WAIT_TIMEOUT', '08')):
            with self.subTest(**{name: value}):
                result, calls = self.wait(['merged', '1'], **{name: value})
                self.assert_exit(result, 64)
                self.assertEqual(calls, [])

    def test_briefs_carry_the_no_poll_rule(self):
        rule = ('Never poll GitHub: start gh-wait once with Bash run_in_background, end the turn, '
                'and batch several waits into one background call.')
        block = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text().split(
            '## Helper standing request\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        self.assertIn(rule, block)
        for name in ('agents/driver.md', 'agents/driver--sol.md', 'references/writer.md'):
            with self.subTest(name=name):
                self.assertIn(rule, (ROOT / 'plugins/ship' / name).read_text())

    def test_defaults_and_loop_bound(self):
        text = GH_WAIT.read_text()
        self.assertIn('interval="${GH_WAIT_INTERVAL:-300}"', text)
        self.assertIn('timeout="${GH_WAIT_TIMEOUT:-10800}"', text)
        self.assertEqual(bounded_loops.unbounded(Path('gh-wait.sh'), text), [])


if __name__ == '__main__':
    unittest.main()

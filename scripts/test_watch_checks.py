"""The watcher requires every configured context, including delayed reports; a fake pr_state.py stands in."""
from base64 import b64encode
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / 'plugins/ship/skills/ship/scripts/watch-checks.sh'
# Each call takes the next queued answer for its subcommand; the last answer repeats.
FAKE_READER = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
folder = Path(os.environ['FAKE_READER'])
with open(folder / 'calls', 'a') as calls:
    calls.write(' '.join(sys.argv[1:]) + '\\n')
queue = folder / sys.argv[1]
answers = json.loads(queue.read_text())
answer = answers.pop(0) if len(answers) > 1 else answers[0]
queue.write_text(json.dumps(answers))
sys.stderr.write(answer.get('err', ''))
sys.stdout.write(answer.get('out', ''))
sys.exit(answer.get('exit', 0))
'''
READY = '2026-11-30T10:00:00Z'
RUN = 'https://github.com/example/repo/actions/runs/'


def check(bucket, name, run=None, required=True, created='2026-11-30T09:00:00Z', conclusion=None):
    return {'bucket': bucket, 'name': name, 'link': f'{RUN}{run}/job/1' if run else 'url', 'isRequired': required,
            'runId': run, 'runCreatedAt': created if run else None,
            'conclusion': conclusion or {'pass': 'SUCCESS', 'skipping': 'SKIPPED', 'fail': 'FAILURE',
                                         'cancel': 'CANCELLED'}.get(bucket)}


def snapshot(checks=(), draft=True, ready=None, mergeable='MERGEABLE', state='CLEAN', rollup=None, suites=(),
             base_sha=None):
    return {'out': json.dumps({
        'url': 'https://github.com/example/repo/pull/7349', 'number': 7349, 'baseRefName': 'main', 'headRefOid': 'abc123',
        'isDraft': draft, 'mergeable': mergeable, 'mergeStateStatus': state, 'readyAt': ready, 'rollupState': rollup,
        'baseRefOid': base_sha,
        'checks': list(checks), 'suites': list(suites)})}


def suite(conclusion, run=7, status='COMPLETED'):
    return {'status': status, 'conclusion': conclusion, 'runId': run,
            'runCreatedAt': '2026-11-30T09:00:00Z' if run else None, 'runEvent': 'pull_request' if run else None,
            'workflow': 'CI' if run else None}


# A gh stand-in for the real pr_state.py: one GraphQL answer from $ANSWER, and the protection reads from $CLASSIC.
FAKE_GH = '''#!/usr/bin/env python3
import json, os, sys
query = next((word for word in sys.argv if word.startswith('query=')), '')
if sys.argv[1:3] != ['api', 'graphql']:
    sys.exit('gh: REST call refused by the fake')
if 'ref(qualifiedName' in query:
    classic = os.environ['CLASSIC']
    rule = (None if classic == 'NOTPROTECTED'
            else {'requiresStatusChecks': True, 'requiredStatusCheckContexts': [classic]})
    print(json.dumps({'data': {'repository': {'ref': {
        'branchProtectionRule': rule, 'refUpdateRule': None,
        'rules': {'pageInfo': {'hasNextPage': False}, 'nodes': []}}}}}))
else:
    print(open(os.environ['ANSWER']).read())
'''


def graphql_answer(nodes):
    """A minimal live answer for PR 7 in o/r on head abc123."""
    pull_request = {
        'url': 'https://github.com/o/r/pull/7', 'number': 7, 'state': 'OPEN', 'isDraft': True, 'headRefOid': 'abc123',
        'baseRefName': 'main', 'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN', 'mergedAt': None,
        'mergeCommit': None, 'timelineItems': {'nodes': []},
        'commits': {'nodes': [{'commit': {
            'oid': 'abc123', 'statusCheckRollup': {'state': 'FAILURE', 'contexts': {
                'pageInfo': {'hasNextPage': False, 'endCursor': 'C'}, 'nodes': nodes}},
            'checkSuites': {'pageInfo': {'hasNextPage': False, 'endCursor': 'S'}, 'nodes': []}}}]},
        'reviewThreads': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': []}}
    return {'data': {'rateLimit': {'cost': 1, 'remaining': 4999, 'resetAt': '2026-12-07T05:00:00Z'},
                     'repository': {'pullRequest': pull_request}}}


def required(*names):
    return {'out': ''.join(name + '\n' for name in names)}


class WatchChecksTests(unittest.TestCase):
    def watch(self, snapshots, listed=(required('build'),), ignore='', start='0', timeout='0', reset='',
              workflow=None, reusable=None, base_workflow=None, run_workflow=None, base_reusable=None,
              run_base='bad1230000000000000000000000000000000000', run_event='pull_request',
              cache_error=False, expired=False):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            reader = folder / 'pr_state'
            reader.write_text(FAKE_READER)
            reader.chmod(0o755)
            sleep = folder / 'sleep'
            sleep.write_text('#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$FAKE_READER/sleeps"\n')
            sleep.chmod(0o755)
            gh = folder / 'gh'
            gh.write_text('''#!/bin/sh
case "$2" in
  repos/*/contents/*)
    printf '%s\\n' "$2" >> "$FAKE_READER/contents"
    case "$2" in
      'repos/example/repo/contents/.github/workflows/security.yml?ref=def4560000000000000000000000000000000000')
        cat "$FAKE_READER/workflow" ;;
      'repos/example/repo/contents/.github/workflows/security.yml?ref=bad1230000000000000000000000000000000000')
        cat "$FAKE_READER/base-workflow" ;;
      'repos/example/repo/contents/.github/workflows/security.yml?ref=abc7890000000000000000000000000000000000')
        cat "$FAKE_READER/run-workflow" ;;
      'repos/example/shared/contents/.github/workflows/scan.yml?ref=abc1230000000000000000000000000000000000'|\
      'repos/example/repo/contents/.github/workflows/scan.yml?ref=def4560000000000000000000000000000000000')
        cat "$FAKE_READER/reusable" ;;
      'repos/example/repo/contents/.github/workflows/scan.yml?ref=bad1230000000000000000000000000000000000')
        cat "$FAKE_READER/base-reusable" ;;
      *) exit 1 ;;
    esac
    ;;
  repos/example/repo/actions/runs/111)
    printf '%s\\n' "$2" >> "$FAKE_READER/run-reads"
    cat "$FAKE_READER/run" ;;
  rate_limit)
    [ -n "$FAKE_RESET" ] || exit 1
    echo "$FAKE_RESET"
    ;;
  *) exit 1 ;;
esac
''')
            gh.chmod(0o755)
            for file, text in (('workflow', workflow), ('base-workflow', base_workflow),
                               ('run-workflow', run_workflow), ('reusable', reusable),
                               ('base-reusable', base_reusable)):
                if text is not None:
                    (folder / file).write_text(json.dumps({
                        'type': 'file', 'encoding': 'base64', 'content': b64encode(text.encode()).decode()}))
            (folder / 'run').write_text(json.dumps({
                'id': 111, 'event': run_event, 'head_sha': 'def4560000000000000000000000000000000000',
                'pull_requests': [{'number': 7349, 'base': {'sha': run_base}}] if run_base else []}))
            if cache_error:
                (folder / 'mktemp').write_text('''#!/bin/sh
count=0
[ ! -f "$FAKE_READER/mktemp-count" ] || read -r count < "$FAKE_READER/mktemp-count"
count=$((count + 1))
echo "$count" > "$FAKE_READER/mktemp-count"
if [ "$count" = 3 ]; then
  echo "$FAKE_READER/missing-cache"
else
  command -p mktemp
fi
''')
                (folder / 'mktemp').chmod(0o755)
            if expired:
                (folder / 'date').write_text('#!/bin/sh\necho 1\n')
                (folder / 'date').chmod(0o755)
            (folder / 'snapshot').write_text(json.dumps(list(snapshots)))
            (folder / 'required').write_text(json.dumps(list(listed)))
            env = {**os.environ, 'PATH': f'{folder}{os.pathsep}{os.environ["PATH"]}', 'PR_STATE_CMD': str(reader),
                   'FAKE_READER': str(folder), 'WATCH_CHECKS_IGNORE': ignore, 'FAKE_RESET': reset,
                   'XDG_STATE_HOME': str(folder / 'state')}
            result = subprocess.run(['bash', str(WATCH), '7349', start, timeout],
                                    env=env, capture_output=True, text=True, timeout=20)
            calls = folder / 'calls'
            result.calls = calls.read_text().splitlines() if calls.exists() else []
            sleeps = folder / 'sleeps'
            result.sleeps = [int(line) for line in sleeps.read_text().splitlines()] if sleeps.exists() else []
            contents = folder / 'contents'
            result.contents_reads = len(contents.read_text().splitlines()) if contents.exists() else 0
            run_reads = folder / 'run-reads'
            result.run_reads = len(run_reads.read_text().splitlines()) if run_reads.exists() else 0
            return result

    def test_missing_required_aggregate_stays_pending(self):
        result = self.watch([snapshot([check('pass', 'build')])],
                            [required('build', 'ci-gate · required aggregate')])
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('pending\tci-gate · required aggregate', result.stdout)

    def test_all_required_contexts_pass(self):
        result = self.watch([snapshot([check('pass', 'build'), check('pass', 'rules-only')])],
                            [required('build', 'rules-only')])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The first line names the head that the result judges.
        self.assertEqual(result.stdout, 'head abc123\npass\tbuild\turl\npass\trules-only\turl\n')

    def test_one_poll_reads_one_snapshot_and_the_required_list_once_per_run(self):
        result = self.watch([snapshot([check('pass', 'build')])])
        self.assertEqual(result.calls, ['snapshot 7349', 'required example/repo main'])
        before = int(time.time())
        result = self.watch([snapshot([check('pending', 'build')]), snapshot([check('pass', 'build')])],
                            start='600', timeout='600')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The first poll is live; a later poll can use a server answer polled after the script started.
        self.assertEqual(result.calls[:2], ['snapshot 7349', 'required example/repo main'])
        self.assertRegex(result.calls[2], r'^snapshot 7349 --cache-since [0-9]+$')
        self.assertLessEqual(abs(int(result.calls[2].split()[-1]) - before), 5)
        self.assertEqual(len(result.calls), 3)

    def test_same_named_jobs_of_two_workflows_both_count(self):
        # The real pr_state.py keeps one report per workflow, so the failing job of the second workflow decides.
        nodes = [{'__typename': 'CheckRun', 'name': 'build', 'status': 'COMPLETED', 'conclusion': conclusion,
                  'startedAt': started, 'detailsUrl': f'https://github.com/o/r/actions/runs/{run}/job/1',
                  'isRequired': False,
                  'checkSuite': {'workflowRun': {'databaseId': run, 'createdAt': '2026-12-07T02:46:00Z',
                                                 'event': 'pull_request', 'workflow': {'name': workflow}}}}
                 for conclusion, started, run, workflow in (('FAILURE', '2026-12-07T02:47:00Z', 1, 'Deploy'),
                                                            ('SUCCESS', '2026-12-07T02:48:00Z', 2, 'CI'))]
        for mode, classic, required in (('protected', 'build', True), ('every check', 'NOTPROTECTED', False)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                for node in nodes:
                    node['isRequired'] = required
                (folder / 'answer.json').write_text(json.dumps(graphql_answer(nodes)))
                gh = folder / 'gh'
                gh.write_text(FAKE_GH)
                gh.chmod(0o755)
                env = {key: value for key, value in os.environ.items()
                       if key not in ('PR_STATE_CMD', 'PR_STATE_SOURCE', 'BC_BACKEND_URL', 'GH_REPO')}
                env.update(PATH=f'{folder}{os.pathsep}{os.environ["PATH"]}', ANSWER=str(folder / 'answer.json'),
                           CLASSIC=classic, XDG_STATE_HOME=str(folder / 'state'), TMPDIR=str(folder),
                           WATCH_CHECKS_IGNORE='')
                result = subprocess.run(['bash', str(WATCH), 'https://github.com/o/r/pull/7', '0', '0'],
                                        env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('fail\tbuild\thttps://github.com/o/r/actions/runs/1/job/1', result.stdout.splitlines())
                self.assertIn('pass\tbuild\thttps://github.com/o/r/actions/runs/2/job/1', result.stdout.splitlines())

    def test_a_check_github_marks_required_counts_beside_the_cached_list(self):
        result = self.watch([snapshot([check('pass', 'build'), check('pending', 'new-gate')])])
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('pending\tnew-gate', result.stdout)
        # On a protected base, a same-named report that GitHub does not count leaves the context pending.
        result = self.watch([snapshot([check('pass', 'build', required=False), check('pass', 'lint')])],
                            [required('build', 'lint')])
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('pending\tbuild', result.stdout)

    def test_unknown_required_set_fails_closed(self):
        hard = {'exit': 4, 'err': 'pr_state.py: classic protection read failed: gh: Not Found (HTTP 404)\n'}
        result = self.watch([snapshot([check('pass', 'build')])], [hard])
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(result.stdout, 'head abc123\ncannot determine required contexts: classic protection read '
                                        'failed: gh: Not Found (HTTP 404)\n')
        result = self.watch([{'exit': 4, 'err': 'pr_state.py: bad PR reference: 7349\n'}])
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn('cannot determine required contexts: PR read failed: bad PR reference', result.stdout)

    def test_a_temporary_read_error_retries_and_never_counts_as_no_checks_started(self):
        outage = {'exit': 75, 'err': 'pr_state.py: gh: Server Error (HTTP 502)\n'}
        for snapshots, listed, line in (
                ([outage], [required('build')], 'PR state read failed: gh: Server Error (HTTP 502)'),
                ([snapshot([check('pass', 'build')])], [outage], 'required contexts read failed: gh: Server Error')):
            with self.subTest(line=line):
                result = self.watch(snapshots, listed)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(line, result.stdout)
                result = self.watch(snapshots, listed, start='600', timeout='600')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertNotIn('no required checks started', result.stdout)
        # The next poll after a failed read decides, and a hard error after a good read also retries.
        hard = {'exit': 4, 'err': 'pr_state.py: HTTP 401: Bad credentials\n'}
        result = self.watch([outage, snapshot([check('pending', 'build')]), hard, snapshot([check('pass', 'build')])],
                            [outage, required('build')], start='900', timeout='900')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Polls stay live until a read succeeds; only polls after the good read can use the server cache.
        snapshots = [call for call in result.calls if call.startswith('snapshot 7349')]
        self.assertEqual(snapshots[:2], ['snapshot 7349', 'snapshot 7349'])
        self.assertEqual(len(snapshots), 4)
        self.assertTrue(all(' --cache-since ' in call for call in snapshots[2:]), snapshots)

    def test_a_rate_limited_read_waits_by_the_gh_wait_rule_within_the_remaining_time(self):
        limited = {'exit': 75, 'err': 'pr_state.py: GraphQL: API rate limit exceeded (RATE_LIMITED)\n'}
        passed = snapshot([check('pass', 'build')])
        result = self.watch([limited, passed], start='5000', timeout='5000')  # no spent budget: a secondary limit
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(result.sleeps), 1)
        self.assertTrue(300 <= result.sleeps[0] <= 600, result.sleeps)  # never sooner than a normal poll
        reset = str(int(time.time()) + 3000)
        result = self.watch([limited, passed], start='5000', timeout='5000', reset=reset)
        self.assertTrue(2990 <= result.sleeps[0] <= 3310, result.sleeps)
        result = self.watch([limited, passed], start='900', timeout='900', reset=reset)
        self.assertTrue(895 <= result.sleeps[0] <= 900, result.sleeps)  # the cap is the time left, read from the clock
        # A temporary error that is no rate limit keeps the 300-second interval.
        outage = {'exit': 75, 'err': 'pr_state.py: gh: Server Error (HTTP 502)\n'}
        result = self.watch([outage, passed], start='5000', timeout='5000', reset=reset)
        self.assertEqual(result.sleeps, [300])

    def test_a_base_that_requires_no_check_requires_every_reported_check(self):
        unfinished = check('pending', 'Merge Queue Gate', run=9)
        for name, snapshots, ignore, code, extra in (
                ('skipped counts', [snapshot([check('pass', 'build'), check('skipping', 'lint')])], '', 0, {}),
                ('failure', [snapshot([check('pass', 'build'), check('fail', 'lint')])], '', 1, {}),
                ('pending', [snapshot([check('pass', 'build'), check('pending', 'lint')])], '', 3, {}),
                ('ignored pending', [snapshot([check('pass', 'build'), check('pending', 'Merge Queue Gate')])],
                 'Merge Queue Gate', 0, {}),
                ('none reported', [snapshot()], '', 4, {}),
                ('all ignored', [snapshot([check('pending', 'Merge Queue Gate')])], 'Merge Queue Gate', 4, {}),
                # An unfinished run between jobs has no pending check; its suite holds the wait, whatever the rollup.
                ('run between jobs', [snapshot([check('pass', 'build', run=4)], rollup='SUCCESS',
                                               suites=[suite(None, run=4, status='IN_PROGRESS')])], '', 3, {}),
                ('queued run with no check yet', [snapshot([check('pass', 'build', run=4)],
                                                           suites=[suite(None, run=5, status='QUEUED')])], '', 3, {}),
                # A run whose visible checks are all ignored, such as a queue gate, holds nothing.
                ('ignored run', [snapshot([check('pass', 'build', run=4), unfinished],
                                          suites=[suite(None, run=9, status='IN_PROGRESS')])],
                 'Merge Queue Gate', 0, {}),
                # An unfinished run with any other check can still add checks.
                ('unfinished run', [snapshot([check('pass', 'build', run=9), unfinished],
                                             suites=[suite(None, run=9, status='IN_PROGRESS')])],
                 'Merge Queue Gate', 3, {}),
                # A suite without a workflow run, such as an app's queued suite, and a finished run hold nothing.
                ('suites with no open run', [snapshot([check('pass', 'build', run=4)],
                                                      suites=[suite(None, run=None, status='QUEUED'),
                                                              suite('CANCELLED', run=4)])], '', 0, {}),
                # Checks that first report on a later poll are required, and the start bound waits for them.
                ('later report', [snapshot(), snapshot([check('pass', 'build')])], '', 0,
                 {'start': '600', 'timeout': '600'}),
                ('later failure', [snapshot([check('pass', 'build', run=4)],
                                            suites=[suite(None, run=4, status='IN_PROGRESS')]),
                                   snapshot([check('pass', 'build'), check('fail', 'lint')])], '', 1,
                 {'start': '600', 'timeout': '600'})):
            with self.subTest(name=name):
                result = self.watch(snapshots, [required()], ignore=ignore, **extra)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if name == 'unfinished run':
                    self.assertIn(f'pending\tworkflow run 9\t{RUN}9', result.stdout.splitlines())
                if name == 'run between jobs':
                    self.assertIn(f'pending\tworkflow run 4\t{RUN}4', result.stdout.splitlines())
                if name == 'queued run with no check yet':
                    self.assertIn(f'pending\tworkflow run 5\t{RUN}5', result.stdout.splitlines())
                if code == 4:
                    self.assertIn('WATCH_CHECKS_IGNORE removed every required context' if ignore
                                  else 'the base requires no check and the head reports none', result.stdout)
        # A draft-era run that skipped a job holds its checks on a ready PR, as on a protected base.
        result = self.watch([snapshot([check('pass', 'ci-gate', run=111),
                                       check('skipping', 'integration', run=111)], draft=False, ready=READY)],
                            [required()])
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('run 111 started while the PR was a draft and skipped a job', result.stdout)

    def test_a_workflow_run_that_failed_at_startup_fails_a_base_that_requires_no_check(self):
        # The run has a check suite and no check run, so only the suite shows the failure.
        for checks, suites, code, row in (
                ([], [suite('STARTUP_FAILURE')], 1, f'fail\tworkflow run 7\t{RUN}7'),
                ([check('pass', 'build')], [suite('STARTUP_FAILURE'), suite('SUCCESS', run=8)], 1,
                 f'fail\tworkflow run 7\t{RUN}7'),
                ([check('pass', 'build')], [suite('STARTUP_FAILURE', run=None)], 1, 'fail\tworkflow run\t'),
                ([check('pass', 'build')], [suite('SUCCESS')], 0, 'pass\tbuild\turl'),
                ([check('pass', 'build')], [suite('SUCCESS'), suite('SKIPPED', run=None)], 0, 'pass\tbuild\turl')):
            with self.subTest(checks=checks, suites=suites):
                result = self.watch([snapshot(checks, suites=suites)], [required()])
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(row, result.stdout.splitlines())
        # A protected base keeps its rule: only its required contexts decide.
        result = self.watch([snapshot([check('pass', 'build')], suites=[suite('STARTUP_FAILURE')])])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_ignore_uses_exact_newline_separated_names(self):
        listed = [required('build', 'Merge Queue Gate', 'other queue')]
        result = self.watch([snapshot([check('pass', 'build')])], listed, ignore='Merge Queue Gate\nother queue')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.watch([snapshot([check('pass', 'build')])], listed, ignore='Merge Queue')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_a_stale_queue_gate_never_holds_a_merge_and_a_red_required_check_still_does(self):
        # A cancelled queue entry leaves its gate pending with no run link on the head.
        listed = [required('build', 'Merge Queue Gate')]
        stale = check('pending', 'Merge Queue Gate')
        result = self.watch([snapshot([check('pass', 'build'), stale], draft=False)], listed, ignore='Merge Queue Gate')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('Merge Queue Gate', result.stdout)
        result = self.watch([snapshot([check('fail', 'build'), stale], draft=False)], listed, ignore='Merge Queue Gate')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('fail\tbuild', result.stdout)

    def test_ignore_that_empties_the_required_set_fails_closed(self):
        result = self.watch([snapshot()], [required('Merge Queue Gate')], ignore='Merge Queue Gate')
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn('WATCH_CHECKS_IGNORE removed every required context', result.stdout)

    def test_conflicted_pr_stops_the_wait_only_for_a_required_check_with_no_report(self):
        outage = {'exit': 75, 'err': 'pr_state.py: gh: Server Error (HTTP 502)\n'}
        for mergeable, state, conflicted in (('CONFLICTING', 'DIRTY', True), ('MERGEABLE', 'DIRTY', True),
                                             ('CONFLICTING', 'UNKNOWN', True), ('UNKNOWN', 'UNKNOWN', False)):
            def watch(snapshots, listed=(required('build'),), ready=None, **bounds):
                return self.watch([snapshot(checks, draft=ready is None, ready=ready, mergeable=mergeable, state=state)
                                   for checks in snapshots], listed, **bounds)
            with self.subTest(mergeable=mergeable, state=state):
                # No new run starts on a conflicting PR, so a check with no report exits 5 before the start timeout.
                # So does a ready PR whose only run started as a draft and skipped a job.
                draft_run = [check('pass', 'ci-gate', run=111),
                             check('skipping', 'integration', run=111, required=False)]
                for snapshots, listed, start, ready in (
                        ([[]], [required('build')], '0', None), ([[]], [required('build')], '600', None),
                        ([[check('pass', 'build')]], [required('build', 'lint')], '600', None),
                        ([[]], [required()], '600', None), ([draft_run], [required('ci-gate')], '600', READY)):
                    result = watch(snapshots, listed, ready=ready, start=start)
                    self.assertEqual(result.returncode == 5, conflicted, result.stdout + result.stderr)
                    self.assertEqual('branch conflicts with main; CI will not start' in result.stdout, conflicted)
                # A reported pending check belongs to a run that still finishes, and a temporary read error retries.
                green = 'head abc123\npass\tbuild\turl\n' + (
                    'branch conflicts with main; the merge path must resolve it\n' if conflicted else '')
                for snapshots, listed in (
                        ([[check('pending', 'build')], [check('pass', 'build')]], [required('build')]),
                        ([[check('pass', 'build')]], [outage, required('build')])):
                    result = watch(snapshots, listed, start='600', timeout='600')
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stdout, green)
                result = watch([[check('fail', 'build')]])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_no_required_check_started_exits_2(self):
        result = self.watch([snapshot([check('pass', 'other', required=False)])])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('no required checks started after 0s', result.stdout)

    def test_skipped_required_context_counts_as_done(self):
        result = self.watch([snapshot([check('skipping', 'build')])])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_nonpassing_required_context_refuses_success(self):
        for bucket, expected in (('fail', 1), ('cancel', 1), ('pending', 3)):
            with self.subTest(bucket=bucket):
                result = self.watch([snapshot([check(bucket, 'build')])])
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_ready_pr_counts_a_draft_run_only_when_it_skipped_no_job(self):
        skipped_job = check('skipping', 'integration', run=111, required=False)
        for name, checks, ready, draft, expected in (
                ('draft run skipped integration', [check('pass', 'ci-gate', run=111), skipped_job], READY, False, 3),
                ('draft run skipped no job', [check('pass', 'ci-gate', run=111)], READY, False, 0),
                ('never a draft', [check('pass', 'ci-gate', run=111), skipped_job], None, False, 0),
                ('run without a creation time', [check('pass', 'ci-gate', run=111, created=None)], READY, False, 3),
                ('run created after ready', [check('pass', 'ci-gate', run=111, created=READY), skipped_job], READY,
                 False, 0),
                ('draft PR', [check('pass', 'ci-gate', run=111), skipped_job], READY, True, 0)):
            with self.subTest(name=name):
                result = self.watch([snapshot(checks, draft=draft, ready=ready)], [required('ci-gate')])
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected == 3:
                    self.assertIn('pending\tci-gate', result.stdout)
                self.assertEqual('run 111 started while the PR was a draft and skipped a job' in result.stdout,
                                 name == 'draft run skipped integration')

    def draft_skip(self, workflow, timeout='0', reusable=None, name=None, event='pull_request',
                   base_sha='bad1230000000000000000000000000000000000', legacy_snapshot=False, **fixture):
        fixture.setdefault('base_workflow', workflow)
        fixture.setdefault('base_reusable', reusable)
        skipped = check('skipping', name or ('security / Secrets (gitleaks)' if reusable else 'Gitleaks'),
                        run=111, required=False)
        skipped.update(runPath='.github/workflows/security.yml', runRepo='example/repo', runEvent=event,
                       runHead='def4560000000000000000000000000000000000')
        state = snapshot([check('pass', 'build', run=111), skipped], draft=False, ready=READY, base_sha=base_sha)
        if not legacy_snapshot:
            body = json.loads(state['out'])
            body['runSkips'] = [skipped]
            state['out'] = json.dumps(body)
        return self.watch([state], workflow=workflow, timeout=timeout, reusable=reusable,
                          run_event=event, **fixture)

    def test_a_snapshot_without_run_skips_proves_no_opt_in(self):
        # An older reader writes no `runSkips`; the opt-in proof is skipped and the draft skip holds the check.
        caller = ('jobs:\n  security:\n    uses: ./.github/workflows/scan.yml\n'
                  '    with:\n      gitleaks_enabled: false\n')
        reusable = 'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: inputs.gitleaks_enabled\n'
        result = self.draft_skip(caller, reusable=reusable, legacy_snapshot=True)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_a_hidden_draft_skip_still_blocks(self):
        # A newer passing report hides the draft run's skip in `checks`; `runSkips` still holds it.
        workflow = 'jobs:\n  gitleaks:\n    name: Gitleaks\n    if: github.event.pull_request.draft == false\n'
        skipped = check('skipping', 'Gitleaks', run=111, required=False)
        skipped.update(runPath='.github/workflows/security.yml', runRepo='example/repo', runEvent='pull_request',
                       runHead='def4560000000000000000000000000000000000')
        state = snapshot([check('pass', 'build', run=111)], draft=False, ready=READY,
                         base_sha='bad1230000000000000000000000000000000000')
        body = json.loads(state['out'])
        body['runSkips'] = [skipped]
        state['out'] = json.dumps(body)
        result = self.watch([state], workflow=workflow, timeout='0', run_event='pull_request',
                            base_workflow=workflow)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_waits_when_a_literal_job_collides_with_a_reusable_job(self):
        caller = ('jobs:\n  call:\n    name: Build / Security\n'
                  '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n'
                  '    with:\n      scan_enabled: false\n')
        reusable = 'jobs:\n  scan:\n    name: Scan\n    if: inputs.scan_enabled\n'
        name = 'Build / Security / Scan'
        result = self.draft_skip(caller, name=name, reusable=reusable)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.draft_skip(caller + '  other:\n    name: Build / Security / Scan\n    if: inputs.scan_enabled\n',
                                 name=name, reusable=reusable)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_requires_equal_allowlisted_conditions_at_head_and_base(self):
        caller = ('jobs:\n  security:\n'
                  '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n')
        reusable = ('on:\n  workflow_call:\n    inputs:\n      gitleaks_enabled:\n        type: boolean\n'
                    'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: inputs.gitleaks_enabled\n')
        for base, code in ((caller, 0), (caller + '    if: github.event.pull_request.draft == false\n', 3),
                           (caller + '    if: true\n', 3), (caller + '# Same condition, different file\n', 3),
                           (caller.replace('\n', '\r\n'), 3), (None, 3)):
            with self.subTest(base=base):
                result = self.draft_skip(caller, reusable=reusable, event='pull_request',
                                         base_sha='bad1230000000000000000000000000000000000', base_workflow=base)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual(result.contents_reads, 3 if code == 0 else 2)
                if code == 3:
                    self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
        result = self.draft_skip(caller, reusable=reusable, base_sha=None)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_compares_the_historical_base_with_the_current_base(self):
        caller = ('jobs:\n  security:\n'
                  '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n')
        reusable = ('on:\n  workflow_call:\n    inputs:\n      gitleaks_enabled:\n        type: boolean\n'
                    'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: inputs.gitleaks_enabled\n')
        for historical, expected in ((caller, 0), (caller + '    if: github.event.pull_request.draft == false\n', 3),
                                     (None, 3)):
            with self.subTest(historical=historical):
                result = self.draft_skip(caller, reusable=reusable, event='pull_request', timeout='300',
                                         base_sha='bad1230000000000000000000000000000000000', base_workflow=caller,
                                         run_base='abc7890000000000000000000000000000000000', run_workflow=historical)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertEqual(result.contents_reads, 4 if expected == 0 else 3)
                self.assertEqual(result.run_reads, 1)
                if expected == 3:
                    self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
        result = self.draft_skip(caller, reusable=reusable, event='pull_request', run_base=None,
                                 base_sha='bad1230000000000000000000000000000000000', base_workflow=caller)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_waits_when_the_condition_has_no_input(self):
        caller = 'jobs:\n  security:\n    uses: ./.github/workflows/scan.yml\n'
        for condition in ('true', 'false', '1 == 2'):
            with self.subTest(condition=condition):
                result = self.draft_skip(caller, reusable=f'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: {condition}\n')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 4)

    def test_poll_sleep_caps_at_the_current_deadline(self):
        pending = snapshot([check('pending', 'build')])
        for answer in (pending, {'exit': 75, 'err': 'GraphQL: RATE_LIMITED'}):
            with self.subTest(answer=answer):
                result = self.watch([answer], timeout='12')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertTrue(result.sleeps)
                self.assertLessEqual(sum(result.sleeps), 12)

    def test_draft_run_waits_when_the_contents_read_is_unavailable(self):
        workflow = 'jobs:\n  scan:\n    name: Gitleaks\n    if: inputs.gitleaks_enabled\n'
        for fixture in ({'cache_error': True}, {'expired': True}):
            with self.subTest(fixture=fixture):
                result = self.draft_skip(workflow, **fixture)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 0)

    def test_draft_run_passes_with_an_opt_in_skip_in_a_reusable_workflow(self):
        workflow = ('jobs:\n  security:\n'
                    '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n')
        for inputs in ('', '    with:\n      gitleaks_enabled: false\n'):
            with self.subTest(inputs=inputs):
                caller = workflow + inputs
                result = self.draft_skip(caller, event='pull_request',
                                         base_sha='bad1230000000000000000000000000000000000', base_workflow=caller,
                                         reusable=(
                                             'on:\n  workflow_call:\n    inputs:\n      gitleaks_enabled:\n'
                                             '        type: boolean\n        default: false\n'
                                             'jobs:\n  scan:\n    name: Secrets (gitleaks)\n'
                                             '    if: ${{ inputs.gitleaks_enabled }}\n'))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.contents_reads, 3)

    def test_draft_run_passes_with_an_opt_in_skip(self):
        caller = ('jobs:\n  security:\n    uses: ./.github/workflows/scan.yml\n'
                  '    with:\n      gitleaks_enabled: false\n      enabled: true\n      mode: off\n')
        for condition in ('inputs.gitleaks_enabled', '"${{ !(inputs.enabled == true) && inputs.mode != \'on\' }}"'):
            with self.subTest(condition=condition):
                reusable = f'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: {condition}\n'
                for base in (reusable, reusable + '# Same condition, different file\n', None):
                    result = self.draft_skip(caller, reusable=reusable, base_reusable=base,
                                             event='pull_request_target')
                    self.assertEqual(result.returncode, 0 if base == reusable else 3, result.stdout + result.stderr)
                    self.assertEqual(result.contents_reads, 4)
                    if base != reusable:
                        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_dispatch_runs_cannot_pass_with_an_opt_in_skip(self):
        caller = ('jobs:\n  security:\n'
                  '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n')
        reusable = ('on:\n  workflow_call:\n    inputs:\n      gitleaks_enabled:\n        type: boolean\n'
                    'jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: inputs.gitleaks_enabled\n')
        for event in ('workflow_dispatch', 'repository_dispatch', 'workflow_run', 'push'):
            with self.subTest(event=event):
                result = self.draft_skip(caller, reusable=reusable, event=event)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 0)
                self.assertEqual(result.run_reads, 0)

    def test_draft_run_waits_when_the_skip_is_indirect(self):
        for name, properties in (
                ('Gitleaks', 'name: Gitleaks\n    if: needs.select.outputs.is_draft == \'false\''),
                ('Gitleaks (linux)', 'name: Gitleaks\n    if: inputs.gitleaks_enabled\n'
                                     '    strategy: {matrix: {os: [linux]}}'),
                ('Gitleaks', 'name: ${{ inputs.job_name }}\n    if: inputs.gitleaks_enabled'),
                ('Gitleaks', r'name: Gitleaks' + '\n' + r'    if: "github.event.pull_request.dr\x61ft == false"'),
                ('Gitleaks', 'name: Gitleaks\n    if: startsWith(github.ref, \'refs/heads/src/\')'),
                ('Gitleaks', 'name: Gitleaks\n    if: >-\n      inputs.gitleaks_enabled'),
                ('Gitleaks', "name: Gitleaks 'A # comment'\n    if: inputs.gitleaks_enabled"),
                ('Gitleaks', 'name: Gitleaks\n    if: inputs.gitleaks_enabled # draft guard elsewhere')):
            with self.subTest(properties=properties):
                caller = ('jobs:\n  security:\n    uses: ./.github/workflows/scan.yml\n'
                          '    with:\n      gitleaks_enabled: false\n')
                result = self.draft_skip(caller, reusable=f'jobs:\n  scan:\n    {properties}\n',
                                         name=f'security / {name}')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 4)

    def test_draft_run_waits_when_a_reusable_input_uses_an_expression(self):
        caller = ('jobs:\n  security:\n'
                  '    uses: example/shared/.github/workflows/scan.yml@abc1230000000000000000000000000000000000\n'
                  '    with:\n      gitleaks_enabled: ${{ github.event.pull_request.draft }}\n')
        result = self.draft_skip(caller, event='pull_request',
                                 base_sha='bad1230000000000000000000000000000000000', base_workflow=caller,
                                 reusable='jobs:\n  scan:\n    name: Secrets (gitleaks)\n    if: inputs.gitleaks_enabled\n')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_waits_when_a_pr_event_uses_input_conditions(self):
        result = self.draft_skip('jobs:\n  scan:\n    name: Gitleaks\n    if: inputs.gitleaks_enabled\n',
                                 event='pull_request')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('started while the PR was a draft and skipped a job', result.stdout)

    def test_draft_run_waits_when_the_skip_depends_on_draft_state(self):
        for properties in ('if: github.event.pull_request.draft == false',
                           'if: >-\n      github.event.action == \'ready_for_review\'',
                           'needs: [gate]\n    if: needs.gate.result == \'success\'', 'needs: gate'):
            with self.subTest(properties=properties):
                result = self.draft_skip(f'jobs:\n  scan:\n    name: Gitleaks\n    {properties}\n'
                                         '  gate:\n    if: github.event.pull_request.draft == false\n', timeout='300')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('run 111 started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 2)

    def test_draft_run_waits_when_the_workflow_cannot_be_read(self):
        for workflow in (None, 'jobs: {', 'jobs:\n  scan:\n    name: Gitleaks\n    if: [inputs.gitleaks_enabled\n'):
            with self.subTest(workflow=workflow):
                result = self.draft_skip(workflow)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn('run 111 started while the PR was a draft and skipped a job', result.stdout)
                self.assertEqual(result.contents_reads, 1 if workflow is None else 2)


if __name__ == '__main__':
    unittest.main()

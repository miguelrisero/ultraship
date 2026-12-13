"""The watcher requires every configured context, including delayed reports; a fake pr_state.py stands in."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / 'plugins/ship/skills/ship/scripts/watch-checks.sh'
# Each call takes the next queued answer for its subcommand; the last answer repeats. A call that skips the caches
# logs PR_STATE_SOURCE=github and takes its answer from the `<subcommand>.github` queue when the test gives one.
FAKE_READER = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
folder = Path(os.environ['FAKE_READER'])
live = os.environ.get('PR_STATE_SOURCE') == 'github'
with open(folder / 'calls', 'a') as calls:
    calls.write(('PR_STATE_SOURCE=github ' if live else '') + ' '.join(sys.argv[1:]) + '\\n')
queue = folder / sys.argv[1]
if live and (folder / (sys.argv[1] + '.github')).exists():
    queue = folder / (sys.argv[1] + '.github')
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
             base='main'):
    return {'out': json.dumps({
        'url': 'https://github.com/example/repo/pull/7349', 'number': 7349, 'baseRefName': base, 'headRefOid': 'abc123',
        'isDraft': draft, 'mergeable': mergeable, 'mergeStateStatus': state, 'readyAt': ready, 'rollupState': rollup,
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
    def watch(self, snapshots, listed=(required('build'),), start='0', timeout='0', reset='', fresh=None):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            reader = folder / 'pr_state'
            reader.write_text(FAKE_READER)
            reader.chmod(0o755)
            sleep = folder / 'sleep'
            sleep.write_text('#!/bin/sh\nprintf \'%s\\n\' "$1" >> "$FAKE_READER/sleeps"\n')
            sleep.chmod(0o755)
            # gh-wait limit reads `gh api rate_limit --jq ...`: the fake prints FAKE_RESET, or fails without it.
            gh = folder / 'gh'
            gh.write_text('#!/bin/sh\n[ -n "$FAKE_RESET" ] || exit 1\necho "$FAKE_RESET"\n')
            gh.chmod(0o755)
            (folder / 'snapshot').write_text(json.dumps(list(snapshots)))
            (folder / 'required').write_text(json.dumps(list(listed)))
            if fresh is not None:
                (folder / 'required.github').write_text(json.dumps(list(fresh)))
            env = {key: value for key, value in os.environ.items() if key != 'PR_STATE_SOURCE'}
            env.update({'PATH': f'{folder}{os.pathsep}{os.environ["PATH"]}', 'PR_STATE_CMD': str(reader),
                        'FAKE_READER': str(folder), 'FAKE_RESET': reset,
                        'XDG_STATE_HOME': str(folder / 'state')})
            result = subprocess.run(['bash', str(WATCH), '7349', start, timeout],
                                    env=env, capture_output=True, text=True, timeout=20)
            calls = folder / 'calls'
            result.calls = calls.read_text().splitlines() if calls.exists() else []
            sleeps = folder / 'sleeps'
            result.sleeps = [int(line) for line in sleeps.read_text().splitlines()] if sleeps.exists() else []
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
        # A pass adds one required-list read past the cache; a run that ends otherwise reads the list once.
        fresh = 'PR_STATE_SOURCE=github required example/repo main'
        result = self.watch([snapshot([check('pass', 'build')])])
        self.assertEqual(result.calls, ['snapshot 7349', 'required example/repo main', fresh])
        result = self.watch([snapshot([check('pending', 'build')])])
        self.assertEqual(result.calls, ['snapshot 7349', 'required example/repo main'])
        before = int(time.time())
        result = self.watch([snapshot([check('pending', 'build')]), snapshot([check('pass', 'build')])],
                            start='600', timeout='600')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The first poll is live; a later poll can use a server answer polled after the script started.
        self.assertEqual(result.calls[:2], ['snapshot 7349', 'required example/repo main'])
        self.assertRegex(result.calls[2], r'^snapshot 7349 --cache-since [0-9]+$')
        self.assertLessEqual(abs(int(result.calls[2].split()[-1]) - before), 5)
        self.assertEqual(result.calls[3:], [fresh])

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
                           CLASSIC=classic, XDG_STATE_HOME=str(folder / 'state'), TMPDIR=str(folder))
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
        for name, snapshots, code, extra in (
                ('skipped counts', [snapshot([check('pass', 'build'), check('skipping', 'lint')])], 0, {}),
                ('failure', [snapshot([check('pass', 'build'), check('fail', 'lint')])], 1, {}),
                ('pending', [snapshot([check('pass', 'build'), check('pending', 'lint')])], 3, {}),
                # A queue gate that reports on the head is required like any other reported check.
                ('reported queue gate', [snapshot([check('pass', 'build'), check('pending', 'Merge Queue Gate')])],
                 3, {}),
                ('none reported', [snapshot()], 4, {}),
                # An unfinished run between jobs has no pending check; its suite holds the wait, whatever the rollup.
                ('run between jobs', [snapshot([check('pass', 'build', run=4)], rollup='SUCCESS',
                                               suites=[suite(None, run=4, status='IN_PROGRESS')])], 3, {}),
                ('queued run with no check yet', [snapshot([check('pass', 'build', run=4)],
                                                           suites=[suite(None, run=5, status='QUEUED')])], 3, {}),
                # An unfinished run can still add checks.
                ('unfinished run', [snapshot([check('pass', 'build', run=9), unfinished],
                                             suites=[suite(None, run=9, status='IN_PROGRESS')])], 3, {}),
                # A suite without a workflow run, such as an app's queued suite, and a finished run hold nothing.
                ('suites with no open run', [snapshot([check('pass', 'build', run=4)],
                                                      suites=[suite(None, run=None, status='QUEUED'),
                                                              suite('CANCELLED', run=4)])], 0, {}),
                # Checks that first report on a later poll are required, and the start bound waits for them.
                ('later report', [snapshot(), snapshot([check('pass', 'build')])], 0,
                 {'start': '600', 'timeout': '600'}),
                ('later failure', [snapshot([check('pass', 'build', run=4)],
                                            suites=[suite(None, run=4, status='IN_PROGRESS')]),
                                   snapshot([check('pass', 'build'), check('fail', 'lint')])], 1,
                 {'start': '600', 'timeout': '600'})):
            with self.subTest(name=name):
                result = self.watch(snapshots, [required()], **extra)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertNotIn('queue-only', result.stdout)
                if name == 'unfinished run':
                    self.assertIn(f'pending\tworkflow run 9\t{RUN}9', result.stdout.splitlines())
                if name == 'run between jobs':
                    self.assertIn(f'pending\tworkflow run 4\t{RUN}4', result.stdout.splitlines())
                if name == 'queued run with no check yet':
                    self.assertIn(f'pending\tworkflow run 5\t{RUN}5', result.stdout.splitlines())
                if name == 'reported queue gate':
                    self.assertIn('pending\tMerge Queue Gate\turl', result.stdout.splitlines())
                if code == 4:
                    self.assertIn('the base requires no check and the head reports none', result.stdout)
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

    def test_a_required_context_outside_the_queue_only_list_is_always_awaited(self):
        # The listed gate and an unlisted context both have no report: only the gate goes unawaited.
        listed = [required('build', 'Merge Queue Gate', 'ci-gate')]
        quiet = snapshot([check('pass', 'build')], draft=False)
        result = self.watch([quiet], listed, start='600', timeout='600')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        # Two polls wait one interval each. A read that crosses a second boundary takes that second off the last.
        self.assertEqual(len(result.sleeps), 2, result.sleeps)
        self.assertTrue(all(abs(pause - 300) <= 1 for pause in result.sleeps), result.sleeps)
        lines = result.stdout.splitlines()
        self.assertIn('pending\tci-gate\t', lines)
        self.assertIn('queue-only, not awaited: Merge Queue Gate', lines)
        self.assertNotIn('queue-only, not awaited: ci-gate', lines)
        # A delayed report that fails still fails the wait.
        late = snapshot([check('pass', 'build'), check('fail', 'ci-gate')], draft=False)
        result = self.watch([quiet, late], listed, start='600', timeout='600')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.sleeps, [300])
        self.assertIn('fail\tci-gate\turl', result.stdout.splitlines())

    def test_a_queue_only_context_with_no_report_is_not_awaited_and_a_red_required_check_still_fails(self):
        # The queue gate reports only inside the merge queue, so the head has no check run and no status for it.
        listed = [required('Commit stage tests', 'ci-gate · required aggregate', 'Merge Queue Gate')]
        others = [check('pass', 'Commit stage tests', run=4), check('pass', 'ci-gate · required aggregate', run=4)]
        result = self.watch([snapshot(others, draft=False, suites=[suite('SUCCESS', run=4)])], listed)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f'head abc123\npass\tCommit stage tests\t{RUN}4/job/1\n'
                                        f'pass\tci-gate · required aggregate\t{RUN}4/job/1\n'
                                        'queue-only, not awaited: Merge Queue Gate\n')
        red = [check('fail', 'Commit stage tests', run=4), others[1]]
        result = self.watch([snapshot(red, draft=False, suites=[suite('FAILURE', run=4)])], listed)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f'fail\tCommit stage tests\t{RUN}4/job/1', result.stdout.splitlines())
        self.assertIn('queue-only, not awaited: Merge Queue Gate', result.stdout.splitlines())

    def test_a_queue_only_context_with_a_report_is_awaited(self):
        # Once the gate has any report on the head, it is an ordinary required context.
        listed = [required('build', 'Merge Queue Gate')]
        for gate, code, row in (
                (check('pending', 'Merge Queue Gate'), 3, 'pending\tMerge Queue Gate\turl'),
                (check('fail', 'Merge Queue Gate'), 1, 'fail\tMerge Queue Gate\turl'),
                # A same-named report that GitHub does not count is a report too, so the context stays pending.
                (check('pass', 'Merge Queue Gate', required=False), 3, 'pending\tMerge Queue Gate\t')):
            with self.subTest(bucket=gate['bucket'], required=gate['isRequired']):
                result = self.watch([snapshot([check('pass', 'build'), gate], draft=False)], listed)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(row, result.stdout.splitlines())
                self.assertNotIn('queue-only', result.stdout)

    def test_a_pass_on_a_cached_required_list_waits_for_a_newly_required_context(self):
        # The cached list predates the protection change that requires ci-gate, and nothing reports ci-gate or the
        # queue gate yet. Only the list read past the cache names ci-gate.
        green = snapshot([check('pass', 'build')], draft=False)
        cached = [required('build', 'Merge Queue Gate')]
        fresh = [required('build', 'Merge Queue Gate', 'ci-gate')]
        lists = ['required example/repo main', 'PR_STATE_SOURCE=github required example/repo main']
        result = self.watch([green], cached, fresh=fresh)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:-1], ['head abc123', 'pass\tbuild\turl', 'pending\tci-gate\t',
                                      'queue-only, not awaited: Merge Queue Gate'])
        self.assertRegex(lines[-1], r'^checks still pending after [0-9]+s$')
        self.assertEqual(result.calls, ['snapshot 7349', *lists])
        # A longer wait keeps the fresh list: a later report of ci-gate decides, with no further required read.
        for late, code in ((green, 3), (snapshot([check('pass', 'build'), check('pass', 'ci-gate')], draft=False), 0),
                           (snapshot([check('pass', 'build'), check('fail', 'ci-gate')], draft=False), 1)):
            with self.subTest(code=code):
                result = self.watch([green, late], cached, start='600', timeout='600', fresh=fresh)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertEqual([call for call in result.calls if 'required' in call], lists)
        # No new run starts on a conflicting PR, so the newly required context never reports.
        conflicted = snapshot([check('pass', 'build')], draft=False, mergeable='CONFLICTING', state='DIRTY')
        result = self.watch([conflicted], cached, start='600', timeout='600', fresh=fresh)
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn('branch conflicts with main; CI will not start', result.stdout)

    def test_a_pass_stands_when_the_fresh_required_list_matches_the_cache(self):
        listed = [required('build', 'Merge Queue Gate')]
        result = self.watch([snapshot([check('pass', 'build')], draft=False)], listed, fresh=listed)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, 'head abc123\npass\tbuild\turl\nqueue-only, not awaited: Merge Queue Gate\n')
        self.assertEqual(result.calls, ['snapshot 7349', 'required example/repo main',
                                        'PR_STATE_SOURCE=github required example/repo main'])

    def test_a_failed_fresh_required_read_never_passes(self):
        green = [snapshot([check('pass', 'build')], draft=False)]
        outage = {'exit': 75, 'err': 'pr_state.py: gh: Server Error (HTTP 502)\n'}
        result = self.watch(green, fresh=[outage])
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertRegex(lines[-2], r'^checks still pending after [0-9]+s$')
        self.assertEqual(lines[-1], 'required contexts read failed: gh: Server Error (HTTP 502)')
        # The next poll that passes reads the list past the cache again.
        result = self.watch(green, start='600', timeout='600', fresh=[outage, required('build')])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sum(call.startswith('PR_STATE_SOURCE=github required') for call in result.calls), 2)
        hard = {'exit': 4, 'err': 'pr_state.py: HTTP 401: Bad credentials\n'}
        result = self.watch(green, start='600', timeout='600', fresh=[hard])
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(result.stdout, 'head abc123\ncannot determine required contexts: HTTP 401: Bad credentials\n')

    def test_a_pass_after_a_base_change_reads_the_new_base_required_list(self):
        # The list for main read past the cache adds ci-gate. The PR then targets release, whose list read past the
        # cache adds deploy, and neither deploy nor the queue gate reports. The last cached answer repeats for release.
        cached = [required('build', 'Merge Queue Gate')]
        fresh = [required('build', 'Merge Queue Gate', 'ci-gate'),
                 required('build', 'Merge Queue Gate', 'ci-gate', 'deploy')]
        first = snapshot([check('pass', 'build')], draft=False)
        moved = snapshot([check('pass', 'build'), check('pass', 'ci-gate')], draft=False, base='release')
        lists = ['required example/repo main', 'PR_STATE_SOURCE=github required example/repo main',
                 'required example/repo release', 'PR_STATE_SOURCE=github required example/repo release']
        result = self.watch([first, moved], cached, start='600', timeout='600', fresh=fresh)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:-1], ['head abc123', 'pass\tbuild\turl', 'pass\tci-gate\turl', 'pending\tdeploy\t',
                                      'queue-only, not awaited: Merge Queue Gate'])
        self.assertRegex(lines[-1], r'^checks still pending after [0-9]+s$')
        self.assertEqual([call for call in result.calls if 'required' in call], lists)
        # A pass on a base that the run already read past the cache ends pending, with no second read for that base.
        back = snapshot([check('pass', 'build'), check('pass', 'ci-gate')], draft=False)
        result = self.watch([first, moved, back], cached, start='900', timeout='900', fresh=fresh)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:-2], ['head abc123', 'pass\tbuild\turl', 'pass\tci-gate\turl',
                                      'queue-only, not awaited: Merge Queue Gate'])
        self.assertRegex(lines[-2], r'^checks still pending after [0-9]+s$')
        self.assertEqual(lines[-1], 'required contexts for base main were read past the cache once in this run; '
                                    'start a new wait')
        self.assertEqual(len(result.sleeps), 2, result.sleeps)
        self.assertEqual([call for call in result.calls if 'required' in call], [*lists, 'required example/repo main'])

    def test_a_lone_required_context_with_no_report_is_no_check_started(self):
        # With no other required report, a context with no report fails closed as no check started.
        result = self.watch([snapshot()], [required('Merge Queue Gate')])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, 'head abc123\nno required checks started after 0s\n')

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

    def test_a_skip_in_run_skips_holds_a_draft_run_and_passes_a_ready_run(self):
        # A newer passing report hides the run's skip in `checks`; `runSkips` still holds it.
        for created, expected in (('2026-11-30T09:00:00Z', 3), (READY, 0)):
            with self.subTest(created=created):
                state = snapshot([check('pass', 'build', run=111, created=created)], draft=False, ready=READY)
                body = json.loads(state['out'])
                body['runSkips'] = [check('skipping', 'Gitleaks', run=111, required=False, created=created)]
                state['out'] = json.dumps(body)
                result = self.watch([state])
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertEqual('run 111 started while the PR was a draft and skipped a job; start a run while the '
                                 'PR is ready' in result.stdout, expected == 3)

    def test_poll_sleep_caps_at_the_current_deadline(self):
        pending = snapshot([check('pending', 'build')])
        for answer in (pending, {'exit': 75, 'err': 'GraphQL: RATE_LIMITED'}):
            with self.subTest(answer=answer):
                result = self.watch([answer], timeout='12')
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertTrue(result.sleeps)
                self.assertLessEqual(sum(result.sleeps), 12)


if __name__ == '__main__':
    unittest.main()

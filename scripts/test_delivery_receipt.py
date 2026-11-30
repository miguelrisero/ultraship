"""The receipt CLI owns the join between verified CI and independently verified review.

The watcher tests own GitHub validation; they cannot catch a receipt emitted after
refusal or a misbound review, policy, or attempt. Reuse their GitHub responses
and subprocess stub without adding a production test seam. Each call is synchronous.
"""
from contextlib import ExitStack, chdir, contextmanager, redirect_stderr, redirect_stdout
import copy
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_named_watch_checks import BRANCH, CHECK, GH_STUB, HEAD, JOBS, REPO, ROOT, RUN, RUNS, WORKFLOW, fixture, response

RECEIPT = ROOT / 'plugins/ship/skills/ship/scripts/delivery-receipt.py'
PR = 'https://github.com/example/repo/pull/7'
PR_ENDPOINT = f'{REPO}/pulls/7'
RECEIPT_GH_STUB = GH_STUB.replace(
    'index = counts.get(key, 0)',
    f'''if counts.get({PR_ENDPOINT!r}):
    values = fixture.get('after_canonical_lookup', {{}}).get(key, values)
if key == fixture.get('stall_endpoint'):
    import signal
    print('synthetic API output must stay private', flush=True)
    signal.alarm(75)
    while True:
        signal.pause()
index = counts.get(key, 0)''',
)


class DeliveryReceiptTests(unittest.TestCase):
    def setUp(self):
        self.policy, self.data = fixture()
        self.review = {
            'schema_version': 1, 'repository_id': 17, 'pr_url': PR, 'head': HEAD,
            'reviewer': 'sol-reviewer-2', 'verdict': 'pass', 'evidence_ref': 'review:sol:record-42',
        }
        self.data['api'][PR_ENDPOINT] = [response({
            'html_url': PR, 'number': 7, 'head': {'sha': HEAD}, 'base': {'repo': {'id': 17}, 'ref': 'main'},
        })]

    def run_receipt(self, *, pr=PR, head=HEAD, policy_digest=None, review_digest=None, review_bytes=None):
        scratch = ROOT.parent / '.scratch'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            directory = Path(tmp)
            gh = directory / 'gh'
            gh.write_text(RECEIPT_GH_STUB, encoding='utf-8')
            gh.chmod(0o755)
            sleep = directory / 'sleep'
            sleep.write_text('#!/bin/sh\nexit 99\n', encoding='utf-8')
            sleep.chmod(0o755)
            (directory / 'responses.json').write_text(json.dumps(self.data), encoding='utf-8')
            policy = directory / 'policy.json'
            policy_bytes = json.dumps(self.policy).encode()
            policy.write_bytes(policy_bytes)
            review = directory / 'review.json'
            if self.review is not None:
                if review_bytes is None:
                    review_bytes = json.dumps(self.review).encode()
                review.write_bytes(review_bytes)
            args = [
                str(RECEIPT), '--pr', pr, '--head', head,
                '--named-checks', str(policy), '--approved-policy-sha256',
                policy_digest or hashlib.sha256(policy_bytes).hexdigest(),
                '--review', str(review), '--verified-review-sha256',
                review_digest or hashlib.sha256(review_bytes or b'').hexdigest(),
            ]
            output, errors = io.StringIO(), io.StringIO()
            env = {'PATH': f'{directory}{os.pathsep}{os.environ["PATH"]}', 'WATCH_CHECKS_IGNORE': ''}

            def deadline(_signum, _frame):
                raise AssertionError('receipt fixture exceeded its 90-second deadline')

            # Run __main__ here so the fixture cannot strand a nested receipt process group.
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0), 'fixture needs an unused alarm')
            self.assertEqual(len(os.listdir('/proc/self/task')), 1, 'receipt fork tests need a single-threaded test process')
            previous = signal.signal(signal.SIGALRM, deadline)
            try:
                signal.setitimer(signal.ITIMER_REAL, 90)
                with (chdir(ROOT), patch.object(sys, 'argv', args), patch.dict(os.environ, env),
                      redirect_stdout(output), redirect_stderr(errors)):
                    with self.assertRaises(SystemExit) as exit_result:
                        runpy.run_path(str(RECEIPT), run_name='__main__')
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous)
            result = subprocess.CompletedProcess(args, exit_result.exception.code, output.getvalue(), errors.getvalue())
            counts = directory / 'counts.json'
            return result, json.loads(counts.read_text()) if counts.exists() else {}

    @contextmanager
    def watch_children(self, *, cancel_before_session=False, fail_stat_read=0):
        children = []
        reaped = {}
        stat_reads = 0
        parent = os.getpid()
        fork, setsid, waitpid = os.fork, os.setsid, os.waitpid
        read_text = Path.read_text

        def launch():
            pid = fork()
            if pid:
                children.append(pid)
            return pid

        def start_session():
            if not cancel_before_session:
                return setsid()
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.alarm(75)
            if os.getppid() == parent:
                os.kill(parent, signal.SIGTERM)
            while True:
                signal.pause()

        def reap(pid, options):
            child, status = waitpid(pid, options)
            if child:
                reaped[child] = os.waitstatus_to_exitcode(status)
            return child, status

        def read(path, *args, **kwargs):
            nonlocal stat_reads
            if children and path == Path(f'/proc/{children[0]}/stat'):
                stat_reads += 1
                if stat_reads == fail_stat_read:
                    raise PermissionError('synthetic process stat denial')
            return read_text(path, *args, **kwargs)

        previous = signal.signal(signal.SIGTERM, lambda *_: None)
        handler = signal.getsignal(signal.SIGTERM)
        try:
            with (patch.object(os, 'fork', launch), patch.object(os, 'setsid', start_session),
                  patch.object(os, 'waitpid', reap), patch.object(Path, 'read_text', read),
                  patch.object(os, 'killpg', wraps=os.killpg) as group_signal):
                yield children, reaped, group_signal
            self.assertIs(signal.getsignal(signal.SIGTERM), handler)
        finally:
            signal.signal(signal.SIGTERM, previous)
            for pid in set(children) - reaped.keys():
                # This fallback owns the direct child even if the receipt does not reap it.
                for signum, grace in ((signal.SIGTERM, 5), (signal.SIGKILL, 1)):
                    try:
                        exited = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    except ChildProcessError:
                        break
                    if exited is None:
                        os.kill(pid, signum)
                    deadline = time.monotonic() + grace
                    while time.monotonic() < deadline:
                        if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                            break
                        time.sleep(0.01)
                    else:
                        continue
                    self.assertEqual(waitpid(pid, os.WNOHANG)[0], pid)
                    break
                else:
                    self.fail('could not reap the fixture child')

    def assert_reaped(self, pid, reaped):
        self.assertIn(reaped[pid], (-signal.SIGTERM, -signal.SIGKILL))
        with self.assertRaises(ChildProcessError):
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    def refuse(self, reason, **kwargs):
        result, counts = self.run_receipt(**kwargs)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn(reason, result.stderr)
        return counts

    def test_receipt_binds_the_exact_pr_head_policy_workflow_attempt_and_review(self):
        # This is the current successful attempt of the same run, not a new run.
        self.data['api'][RUN][0]['body']['run_attempt'] = 3
        self.data['api'][RUNS][0]['body']['workflow_runs'][0]['run_attempt'] = 3
        job = self.data['api'].pop(JOBS)[0]['body']['jobs'][0]
        job['run_attempt'] = 3
        self.data['api'][JOBS.replace('/attempts/2/', '/attempts/3/')] = [response({
            'total_count': 1, 'jobs': [job],
        })]
        result, _ = self.run_receipt()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt['kind'], 'advisory-delivery-receipt')
        self.assertEqual((receipt['route'], receipt['base_protection']), ('named-checks', 'verified-unprotected'))
        observation = receipt['observation']
        start = datetime.fromisoformat(observation['started_at'])
        finish = datetime.fromisoformat(observation['finished_at'])
        self.assertIsNotNone(start.utcoffset())
        self.assertIsNotNone(finish.utcoffset())
        self.assertLessEqual(start, finish)
        self.assertEqual((receipt['pr_url'], receipt['repository_id'], receipt['head']), (PR, 17, HEAD))
        self.assertEqual(receipt['policy_sha256'], hashlib.sha256(json.dumps(self.policy).encode()).hexdigest())
        self.assertEqual(receipt['checks'], [{**self.policy['checks'][0], 'run_id': 41, 'run_attempt': 3}])
        self.assertEqual(receipt['review'], {
            'reviewer': 'sol-reviewer-2', 'verdict': 'pass', 'evidence_ref': 'review:sol:record-42',
            'sha256': hashlib.sha256(json.dumps(self.review).encode()).hexdigest(),
        })

    def test_expected_head_must_match_the_approved_policy(self):
        self.assertEqual(self.refuse('policy does not match the expected PR and head', head='c' * 40), {})

    def test_policy_bytes_must_match_the_approved_digest(self):
        self.assertEqual(self.refuse('policy digest does not match', policy_digest='0' * 64), {})

    def test_each_workflow_keeps_its_own_run_and_attempt(self):
        second = {**self.policy['checks'][0], 'workflow_id': 24,
                  'workflow_path': '.github/workflows/other.yml'}
        self.policy['checks'].insert(0, second)
        self.data['api'][WORKFLOW.replace('/23', '/24')] = [response({
            'id': 24, 'path': second['workflow_path'], 'state': 'active',
        })]
        self.data['api'][f'{REPO}/contents/{second["workflow_path"]}?ref={HEAD}'] = [response({
            'type': 'file', 'path': second['workflow_path'], 'sha': second['workflow_blob_sha'],
        })]
        run = {**self.data['api'][RUN][0]['body'], 'id': 42, 'workflow_id': 24,
               'path': second['workflow_path'], 'run_attempt': 1, 'check_suite_id': 52}
        self.data['api'][RUN.replace('/41', '/42')] = [response(run)]
        self.data['api'][RUNS.replace('/23/', '/24/')] = [response({'total_count': 1, 'workflow_runs': [run]})]
        job = {**self.data['api'][JOBS][0]['body']['jobs'][0], 'id': 72, 'run_id': 42, 'run_attempt': 1,
               'check_run_url': 'https://api.github.com/repos/example/repo/check-runs/62'}
        self.data['api'][JOBS.replace('/41/attempts/2/', '/42/attempts/1/')] = [response({
            'total_count': 1, 'jobs': [job],
        })]
        check = {**self.data['api'][CHECK][0]['body'], 'id': 62, 'check_suite': {'id': 52}}
        self.data['api'][f'{REPO}/check-runs/62'] = [response(check)]
        self.data['api'][f'{REPO}/check-suites/52'] = [response({
            'id': 52, 'head_sha': HEAD, 'app': {'id': 31},
        })]
        result, _ = self.run_receipt()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['checks'], [
            {**second, 'run_id': 42, 'run_attempt': 1},
            {**self.policy['checks'][1], 'run_id': 41, 'run_attempt': 2},
        ])

    def test_one_workflow_cannot_certify_checks_from_different_attempts(self):
        self.policy['checks'].append({**self.policy['checks'][0], 'check_name': 'second'})
        original = self.data['api'][RUN][0]['body']
        rerun = {**original, 'run_attempt': 3}
        self.data['api'][RUN] = [response(run) for run in (original, rerun, original, rerun)]
        self.data['api'][RUNS] = [response({'total_count': 1, 'workflow_runs': [run]})
                                 for run in (original, rerun, original, rerun)]
        job = {**self.data['api'][JOBS][0]['body']['jobs'][0], 'id': 72, 'run_attempt': 3,
               'name': 'second', 'check_run_url': f'https://api.github.com/{REPO}/check-runs/62'}
        self.data['api'][JOBS.replace('/attempts/2/', '/attempts/3/')] = [response({
            'total_count': 1, 'jobs': [job],
        })]
        check = {**self.data['api'][CHECK][0]['body'], 'id': 62, 'name': 'second'}
        self.data['api'][f'{REPO}/check-runs/62'] = [response(check)]
        self.assertEqual(self.refuse('named checker reported different attempts for one workflow')[RUN], 4)

    def test_noncanonical_pr_is_rejected_before_ci_reads(self):
        self.assertEqual(self.refuse('canonical GitHub PR URL and full head required', pr='7'), {})

    def test_pr_url_must_match_the_canonical_github_target(self):
        redirected = PR.replace('/example/repo/', '/example/other/')
        self.review['pr_url'] = redirected
        endpoint = 'repos/example/other/pulls/7'
        self.data['api'][endpoint] = self.data['api'][f'{REPO}/pulls/7']
        self.assertEqual(self.refuse('GitHub PR does not match the expected URL and head', pr=redirected)[endpoint], 1)

    def test_live_head_change_yields_no_receipt(self):
        self.data['pr'].append({**self.data['pr'][0], 'headRefOid': 'c' * 40})
        self.assertEqual(self.refuse('named checker did not confirm success')['pr'], 2)

    def test_rerun_during_canonical_lookup_yields_no_stale_receipt(self):
        pending = {**self.data['api'][RUN][0]['body'], 'run_attempt': 3,
                   'status': 'queued', 'conclusion': None}
        self.data['after_canonical_lookup'] = {
            RUN: [response(pending)], RUNS: [response({'total_count': 1, 'workflow_runs': [pending]})],
        }
        counts = self.refuse('named checker did not confirm success')
        self.assertEqual(counts[PR_ENDPOINT], 1)
        self.assertEqual(counts[RUN], 1)

    def test_new_attempt_under_same_run_id_yields_no_receipt(self):
        rerun = {**self.data['api'][RUN][0]['body'], 'run_attempt': 3}
        self.data['api'][RUN].append(response(rerun))
        self.data['api'][RUNS].append(response({'total_count': 1, 'workflow_runs': [rerun]}))
        self.assertEqual(self.refuse('named checker did not confirm success')[RUN], 2)

    def test_wrong_workflow_identity_yields_no_receipt(self):
        self.data['api'][WORKFLOW][0]['body']['id'] = 99
        self.assertEqual(self.refuse('named checker did not confirm success')[WORKFLOW], 1)

    def test_missing_or_unreadable_protection_yields_no_receipt(self):
        self.data['api'][f'{BRANCH}/protection'] = [response({'message': 'Forbidden'}, 403)]
        self.assertEqual(self.refuse('named checker did not confirm success (exit status 4)')[f'{BRANCH}/protection'], 1)

    def test_zero_checks_yields_no_receipt(self):
        self.policy['checks'] = []
        self.assertEqual(self.refuse('policy has no checks'), {})

    def test_pending_and_failed_ci_yield_no_receipt(self):
        for status, conclusion, code in (('queued', None, 3), ('completed', 'failure', 1)):
            with self.subTest(status=status):
                self.data['api'][RUN][0]['body'].update(status=status, conclusion=conclusion)
                self.assertEqual(self.refuse(f'named checker did not confirm success (exit status {code})')[RUN], 1)

    def test_timeout_refuses_without_printing_child_output(self):
        self.data['stall_endpoint'] = PR_ENDPOINT
        with self.watch_children() as (children, reaped, group_signal):
            result, _ = self.run_receipt()
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout, '')
            self.assertIn('timed out', result.stderr)
            self.assertNotIn('synthetic API output must stay private', result.stderr)
            self.assertEqual(len(children), 1)
            self.assert_reaped(children[0], reaped)
            group_signal.assert_any_call(children[0], signal.SIGTERM)

    def test_term_while_launch_is_pending_reaps_the_child_and_yields_no_receipt(self):
        with self.watch_children(cancel_before_session=True) as (children, reaped, group_signal):
            result, counts = self.run_receipt()
            self.assertEqual(result.returncode, 143)
            self.assertEqual(result.stdout, '')
            self.assertIn('cancelled', result.stderr)
            self.assertEqual(counts, {})
            self.assertEqual(len(children), 1)
            self.assert_reaped(children[0], reaped)
            group_signal.assert_not_called()

    def test_term_during_successful_cleanup_yields_no_receipt(self):
        with self.watch_children() as (children, reaped, group_signal):
            cleanup_signals = []

            class CancelDuringCleanup(ExitStack):
                def __exit__(self, *exc):
                    result = super().__exit__(*exc)
                    if (exc[0] is None and len(children) == 2 and not cleanup_signals
                            and all(reaped.get(pid) == 0 for pid in children)):
                        cleanup_signals.append(children[-1])
                        signal.raise_signal(signal.SIGTERM)
                    return result

            with patch('contextlib.ExitStack', CancelDuringCleanup):
                result, counts = self.run_receipt()
            self.assertEqual(len(children), 2)
            self.assertEqual(cleanup_signals, [children[-1]])
            self.assertEqual(reaped, dict.fromkeys(children, 0))
            self.assertEqual(counts[RUN], 2)
            self.assertEqual(result.returncode, 143)
            self.assertEqual(result.stdout, '')
            self.assertIn('cancelled', result.stderr)
            group_signal.assert_not_called()

    def test_unreadable_group_identity_reaps_only_the_direct_child(self):
        with self.watch_children(fail_stat_read=1) as (children, reaped, group_signal):
            self.assertEqual(self.refuse('cannot verify subprocess ownership'), {})
            self.assertEqual(len(children), 1)
            self.assert_reaped(children[0], reaped)
            group_signal.assert_not_called()

    def test_group_identity_lost_during_cleanup_reaps_only_the_direct_child(self):
        self.data['stall_endpoint'] = PR_ENDPOINT
        with self.watch_children(fail_stat_read=2) as (children, reaped, group_signal):
            self.refuse('could only verify and clean up the direct child')
            self.assertEqual(len(children), 1)
            self.assert_reaped(children[0], reaped)
            group_signal.assert_not_called()

    def test_missing_review_yields_no_receipt(self):
        self.review = None
        self.assertEqual(self.refuse('review file is unavailable'), {})

    def test_review_requires_matching_verdict_scope_and_independent_digest(self):
        baseline = copy.deepcopy(self.review)
        for change in ({'verdict': 'fail'}, {'pr_url': PR[:-1] + '8'}, {'repository_id': 99},
                       {'head': 'c' * 40}, {'reviewer': ''}, {'evidence_ref': ''}):
            with self.subTest(change=change):
                self.review = {**baseline, **change}
                self.assertEqual(self.refuse('review does not confirm the expected PR and head'), {})
        self.review = baseline
        self.assertEqual(self.refuse('review digest does not match', review_digest='0' * 64), {})
        duplicate = json.dumps(baseline).replace('"verdict": "pass"', '"verdict": "fail", "verdict": "pass"')
        self.assertEqual(self.refuse('review JSON is invalid', review_bytes=duplicate.encode()), {})
        self.review['verified'] = True
        self.assertEqual(self.refuse('review does not confirm the expected PR and head'), {})

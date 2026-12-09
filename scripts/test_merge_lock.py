"""merge_lock.py merges to a busy main through one host lock; fake gh and pr_state functions stand in for GitHub."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('merge_lock', ROOT / 'plugins/ship/scripts/merge_lock.py')
merge_lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_lock)
REPO, OLD, NEW, MERGED = 'acme/app', 'a' * 40, 'b' * 40, 'c' * 40
GREEN = [('result', 'pass'), ('build', 'skipping')]


class FakeGitHub:
    """Answers each gh call and pr_state.py read that merge_lock.py makes, and records the gh calls."""

    def __init__(self, behind=(), checks=(GREEN,), conflict=False, draft=False):
        self.head, self.behind, self.conflict, self.calls, self.merged = OLD, list(behind), conflict, [], False
        self.draft = draft
        self.merge_limits, self.lands_before_limit, self.failed_reads = 0, False, 0
        self.checks, self.reads = list(checks), 0  # each read takes the next check list; the last one repeats
        self.files, self.blobs = [], {}  # the PR's changed paths; ('head' or 'base', path) -> file text
        self.later_blobs, self.retries, self.reads_of_blobs = [], [], 0  # blob maps for later reads, in order; each gh call's retry flag

    def snapshot(self, repo, number):
        self.reads += 1
        if self.failed_reads:
            self.failed_reads -= 1
            return None
        checks = self.checks.pop(0) if len(self.checks) > 1 else self.checks[0]
        return {'state': 'MERGED' if self.merged else 'OPEN', 'isDraft': self.draft, 'headRefOid': self.head,
                'baseRefName': 'main', 'mergeCommitOid': MERGED if self.merged else None,
                'checks': [{'name': name, 'bucket': bucket, 'status': 'COMPLETED', 'conclusion': bucket.upper()}
                           for name, bucket in checks]}

    def gh(self, *args, retry=True):
        self.calls.append(args)
        self.retries.append(retry)
        joined = ' '.join(args)
        if args[:2] != ('api', 'graphql') and args[:2] != ('pr', 'merge'):
            raise AssertionError(f'REST call {args}; the lock must use GraphQL only')
        if 'compare(headRef' in joined:
            behind = self.behind.pop(0) if self.behind else 0
            return json.dumps({'data': {'repository': {'ref': {'compare': {'behindBy': behind}}}}})
        if 'files(first' in joined:
            files = {'nodes': [{'path': path} for path in self.files],
                     'pageInfo': {'hasNextPage': False, 'endCursor': None}}
            return json.dumps({'data': {'repository': {'pullRequest': {
                'baseRefName': 'main', 'headRefOid': self.head, 'files': files}}}})
        if 'object(expression' in joined:
            if self.reads_of_blobs:
                self.blobs = self.later_blobs.pop(0) if self.later_blobs else self.blobs
            self.reads_of_blobs += 1
            answer = {}
            for arg in args:
                key, _, expression = arg.partition('=')
                if key[:1] in ('h', 'b') and key[1:].isdigit():
                    revision, path = expression.split(':', 1)
                    text = self.blobs.get(('base' if revision.startswith('refs/heads/') else 'head', path))
                    answer[key] = None if text is None else {'text': text}
            return json.dumps({'data': {'repository': answer}})
        if 'pullRequest(number' in joined:
            return json.dumps({'data': {'repository': {'pullRequest': {'id': 'PR_node'}}}})
        if 'updatePullRequestBranch' in joined:
            if self.conflict:
                raise merge_lock.Stop('gh api graphql failed: gh: merge conflict between base and head')
            self.head = NEW
            return json.dumps({'data': {'updatePullRequestBranch': {'pullRequest': {'headRefOid': NEW}}}})
        if args[:2] == ('pr', 'merge'):
            if self.merge_limits:
                self.merge_limits -= 1
                self.merged = self.merged or self.lands_before_limit
                raise merge_lock.RateLimited('gh pr merge failed: GraphQL: API rate limit exceeded')
            self.merged = True
            return ''
        raise AssertionError(f'unexpected gh call {args}')


class MergeLockTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lock = folder / 'locks/acme_app.lock'
        self.config = folder / 'merge-lock'
        self.config.write_text('# busy repositories\n\nACME/app result  # the one required check\n')
        self.enterContext(patch.dict(os.environ, {'SHIP_MERGE_LOCK_DIR': str(self.lock.parent),
                                                  'SHIP_MERGE_LOCK_CONFIG': str(self.config)}))

    def run_main(self, fake, *argv):
        with patch.object(merge_lock, 'gh', fake.gh), patch.object(merge_lock, 'snapshot', fake.snapshot), \
                patch.object(merge_lock.time, 'sleep'), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = merge_lock.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def plugin_fake(self, head, base, files=('plugins/ship/README.md',)):
        """A PR that changes the ship plugin; head and base are (plugin.json, marketplace.json) versions."""
        fake = FakeGitHub()
        fake.files = list(files)
        for side, (plugin, marketplace) in (('head', head), ('base', base)):
            if plugin:  # '-' writes a plugin.json without a version
                fake.blobs[side, 'plugins/ship/.claude-plugin/plugin.json'] = json.dumps(
                    {'name': 'ship', **({} if plugin == '-' else {'version': plugin})})
            if marketplace:
                fake.blobs[side, '.claude-plugin/marketplace.json'] = json.dumps({'plugins': [
                    {'name': 'other', 'version': '0.0.1'}, {'name': 'ship', 'version': marketplace}]})
        return fake

    def test_a_plugin_version_not_above_the_base_stops_before_the_merge(self):
        for head, base, refusal in (
                (('1.21.5', '1.21.5'), ('1.21.6', '1.21.6'), "ship marketplace.json: version 1.21.5 is not above main's 1.21.6"),
                (('1.21.6', '1.21.6'), ('1.21.6', '1.21.6'), "ship marketplace.json: version 1.21.6 is not above main's 1.21.6"),
                (('1.21.5', '1.21.7'), ('1.21.6', '1.21.6'), "ship plugin.json: version 1.21.5 is not above main's 1.21.6"),
                (('1.21.7', '1.21.5'), ('1.21.6', '1.21.6'), "ship marketplace.json: version 1.21.5 is not above main's 1.21.6"),
                (('1.10.0', '1.10.0'), ('1.9.9', '1.9.9'), None),  # numeric order, not text order
                (('1.0.0', '1.0.0'), (None, None), None),  # a new plugin has no base version
                (('1.0.0', None), ('-', None), None),  # the base names no version
                (('1.0.0', None), ('1.0.0-beta', None), None),  # a version that is not numeric only refuses equal
                (('1.0.0-beta', None), ('1.0.0-beta', None), "ship plugin.json: version 1.0.0-beta is not above "
                                                              "main's 1.0.0-beta"),
                (('-', None), ('1.0.0', None), "ship plugin.json: version None is not above main's 1.0.0")):
            with self.subTest(head=head, base=base):
                fake = self.plugin_fake(head, base)
                code, _, err = self.run_main(fake, '7', '--repo', REPO)
                merges = [call for call in fake.calls if call[:2] == ('pr', 'merge')]
                if refusal is None:
                    self.assertEqual((code, len(merges)), (0, 1), err)
                else:
                    self.assertEqual((code, merges), (1, []), err)
                    self.assertEqual(err, f'merge_lock: acme/app#7 {refusal}: merge main and bump again\n')
        # A broken base file has no version to compare; a broken head file is named.
        fake = self.plugin_fake(('1.21.7', None), ('1.21.6', None))
        fake.blobs['base', 'plugins/ship/.claude-plugin/plugin.json'] = '{"version": '
        self.assertEqual(self.run_main(fake, '7', '--repo', REPO)[0], 0)
        fake = self.plugin_fake(('1.21.7', None), ('1.21.6', None))
        fake.blobs['head', 'plugins/ship/.claude-plugin/plugin.json'] = '["1.21.7"]'
        code, _, err = self.run_main(fake, '7', '--repo', REPO)
        self.assertEqual((code, err), (1, 'merge_lock: acme/app#7 plugins/ship/.claude-plugin/plugin.json at the head '
                                          'is not a JSON object: fix the file\n'))
        # A PR that changes no plugin reads no file.
        fake = self.plugin_fake(('1.0.0', '1.0.0'), ('2.0.0', '2.0.0'), files=('README.md', 'plugins'))
        self.assertEqual(self.run_main(fake, '7', '--repo', REPO)[0], 0)
        self.assertFalse(any('object(expression' in ' '.join(call) for call in fake.calls))

    def test_a_version_that_main_takes_before_the_merge_call_stops_it(self):
        fake = self.plugin_fake(('1.21.7', '1.21.7'), ('1.21.6', '1.21.6'))
        moved = dict(fake.blobs)
        moved['base', '.claude-plugin/marketplace.json'] = moved['head', '.claude-plugin/marketplace.json']
        fake.later_blobs = [moved]  # prepare reads the first base; the read before the merge call sees main at 1.21.7
        code, _, err = self.run_main(fake, '7', '--repo', REPO)
        self.assertEqual(code, 1, err)
        self.assertIn("ship marketplace.json: version 1.21.7 is not above main's 1.21.7", err)
        self.assertFalse(any(call[:2] == ('pr', 'merge') for call in fake.calls))

    def test_check_version_prints_the_result_and_exits_3_on_a_refusal(self):
        fake = self.plugin_fake(('1.21.5', '1.21.5'), ('1.21.6', '1.21.6'))
        code, out, _ = self.run_main(fake, '7', '--repo', REPO, '--check-version', '--head', NEW)
        self.assertEqual((code, out), (3, "acme/app#7 ship marketplace.json: version 1.21.5 is not above main's "
                                          '1.21.6: merge main and bump again\n'))
        self.assertIn(f'h0={NEW}:.claude-plugin/marketplace.json', [arg for call in fake.calls for arg in call])
        self.assertFalse(any(call[:2] == ('pr', 'merge') for call in fake.calls))
        code, out, _ = self.run_main(self.plugin_fake(('1.21.7', '1.21.7'), ('1.21.6', '1.21.6')),
                                     '7', '--repo', REPO, '--check-version')
        self.assertEqual((code, out), (0, 'version check: pass\n'))
        # The check mode reports a rate limit at once, inside the hook's 30-second limit.
        fake = self.plugin_fake(('1.21.7', '1.21.7'), ('1.21.6', '1.21.6'))
        self.run_main(fake, '7', '--repo', REPO, '--check-version')
        self.assertEqual(set(fake.retries), {False})

    def test_config_reads_repositories_and_required_checks(self):
        self.assertEqual(merge_lock.config(), {'acme/app': ['result']})
        self.config.unlink()
        self.assertEqual(merge_lock.config(), {})

    def test_second_run_waits_while_the_lock_is_held_and_continues_after_release(self):
        fake, result, out = FakeGitHub(), {}, io.StringIO()
        self.lock.parent.mkdir()
        holder = open(self.lock, 'a')
        fcntl.flock(holder, fcntl.LOCK_EX)
        Path(f'{self.lock}.holder').write_text(json.dumps(
            {'pr': 65, 'repo': REPO, 'pid': 4242, 'started': '2026-01-01T10:00:00Z'}))
        with patch.object(merge_lock, 'gh', fake.gh), patch.object(merge_lock, 'snapshot', fake.snapshot), \
                redirect_stdout(out):
            thread = threading.Thread(target=lambda: result.update(code=merge_lock.main(['66', '--repo', REPO])))
            thread.start()
            deadline = time.monotonic() + 10
            while 'waiting' not in out.getvalue() and time.monotonic() < deadline:  # bound: 10 s deadline
                time.sleep(0.05)
            time.sleep(1.5)
            self.assertIn('held by PR 65 (pid 4242, since 2026-01-01T10:00:00Z)', out.getvalue())
            self.assertTrue(thread.is_alive())
            self.assertEqual(fake.calls, [])
            holder.close()
            thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, {'code': 0})
        self.assertIn(f'merged 66 {MERGED}', out.getvalue())
        self.assertEqual(json.loads(Path(f'{self.lock}.holder').read_text())['pr'], 66)

    def test_behind_pr_is_updated_and_merged_at_the_new_head(self):
        fake = FakeGitHub(behind=[2])
        code, out, err = self.run_main(fake, '66', '--repo', REPO, '--', '--admin')
        self.assertEqual((code, err), (0, ''))
        self.assertIn(('api', 'graphql', '-f', f'query={merge_lock.PULL_REQUEST_ID}', '-f', 'owner=acme',
                       '-f', 'name=app', '-F', 'number=66'), fake.calls)
        self.assertIn(('api', 'graphql', '-f', f'query={merge_lock.UPDATE_BRANCH}', '-f', 'id=PR_node'), fake.calls)
        self.assertIn(('api', 'graphql', '-f', f'query={merge_lock.COMPARE}', '-f', 'owner=acme', '-f', 'name=app',
                       '-f', 'base=refs/heads/main', '-f', f'head={OLD}'), fake.calls)
        self.assertIn(('pr', 'merge', '66', '-R', REPO, '--merge', '--match-head-commit', NEW, '--admin'), fake.calls)
        self.assertTrue(out.endswith(f'merged 66 {MERGED}\n'), out)

    def test_a_required_check_that_has_not_started_keeps_the_wait_open(self):
        build = [('build', 'pass')]
        fake = FakeGitHub(checks=[build, build, build + [('result', 'pending')], GREEN])
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        # One read before CI, three CI reads (absent, pending, green) and one merge commit read.
        self.assertEqual(fake.reads, 5)

    def test_failed_result_stops_before_the_merge(self):
        fake = FakeGitHub(checks=[[('result', 'fail'), ('build', 'pass')]])
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertEqual(err, f'merge_lock: CI failed at {OLD}: result (fail)\n')
        self.assertFalse([call for call in fake.calls if call[:2] == ('pr', 'merge')])

    def test_conflict_ends_the_run_and_releases_the_lock(self):
        code, _, err = self.run_main(FakeGitHub(behind=[1], conflict=True), '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertIn('conflicts with its base; merge the base into the branch', err)
        with open(self.lock, 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_draft_stays_unmerged(self):
        fake = FakeGitHub(draft=True)
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertIn('is a draft; a draft stays unmerged', err)
        self.assertEqual(fake.calls, [])

    def test_a_repository_without_a_required_check_is_refused(self):
        self.config.write_text('acme/app\n')
        fake = FakeGitHub()
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertIn('names no required check for acme/app', err)
        self.assertEqual((fake.calls, fake.reads), ([], 0))

    def test_a_rate_limit_waits_for_the_reset_and_runs_the_call_again(self):
        limited = subprocess.CompletedProcess([], 1, '', 'gh: API rate limit exceeded for user ID 1. (HTTP 403)\n')
        done = subprocess.CompletedProcess([], 0, '3\n', '')
        with patch.object(merge_lock.subprocess, 'run', side_effect=[limited, done]) as run, \
                patch.object(merge_lock, 'rate_limit_reset', return_value=120), \
                patch.object(merge_lock.time, 'sleep') as sleep, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(merge_lock.gh('api', 'repos/acme/app/compare/main...x'), '3\n')
        sleep.assert_called_once_with(120)
        self.assertEqual(run.call_count, 2)
        self.assertIn('rate limit is reached; waiting 2 min', out.getvalue())

    def test_other_gh_failures_and_a_third_rate_limit_end_the_run(self):
        failed = subprocess.CompletedProcess([], 1, '', 'gh: Not Found (HTTP 404)\n')
        limited = subprocess.CompletedProcess([], 1, '', 'gh: API rate limit exceeded (HTTP 403)\n')
        with patch.object(merge_lock.subprocess, 'run', return_value=failed), \
                self.assertRaisesRegex(merge_lock.Stop, 'Not Found'):
            merge_lock.gh('api', 'x')
        with patch.object(merge_lock.subprocess, 'run', return_value=limited) as run, \
                patch.object(merge_lock, 'rate_limit_reset', return_value=0), \
                patch.object(merge_lock.time, 'sleep'), redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(merge_lock.RateLimited, 'rate limit'):
            merge_lock.gh('api', 'x')
        self.assertEqual(run.call_count, merge_lock.RATE_LIMIT_WAITS + 1)
        # A check named after rate limits is not a limit.
        named = subprocess.CompletedProcess([], 1, '', 'gh: required check "rate limit tests" failed\n')
        with patch.object(merge_lock.subprocess, 'run', return_value=named) as run, \
                self.assertRaises(merge_lock.Stop) as stop:
            merge_lock.gh('api', 'x')
        self.assertNotIsInstance(stop.exception, merge_lock.RateLimited)
        self.assertEqual(run.call_count, 1)

    def test_only_a_pause_beyond_the_random_part_counts_as_a_reset_wait(self):
        for pause, stops in ((360, False), (361, True)):
            fake = FakeGitHub()
            fake.failed_reads = merge_lock.RATE_LIMIT_WAITS + 1
            with self.subTest(pause=pause), patch.object(merge_lock, 'snapshot', fake.snapshot), \
                    patch.object(merge_lock.time, 'sleep') as sleep, \
                    patch.object(merge_lock, 'rate_limit_reset', return_value=pause) as reset, \
                    redirect_stdout(io.StringIO()):
                if stops:
                    with self.assertRaisesRegex(merge_lock.Stop, 'rate limit stopped the CI read'):
                        merge_lock.wait_ci(REPO, 66, OLD, ['result'])
                    # Each wait sleeps the pause it decided on, with no second draw.
                    self.assertEqual(reset.call_count, merge_lock.RATE_LIMIT_WAITS + 1)
                    self.assertEqual(sum(1 for call in sleep.call_args_list if call.args == (361,)),
                                     merge_lock.RATE_LIMIT_WAITS)
                else:
                    merge_lock.wait_ci(REPO, 66, OLD, ['result'])
                    self.assertNotIn((360,), [call.args for call in sleep.call_args_list])

    def test_the_reset_wait_comes_from_the_gh_wait_rule(self):
        with patch.object(merge_lock.subprocess, 'run',
                          return_value=subprocess.CompletedProcess([], 0, '725\n', '')) as run:
            self.assertEqual(merge_lock.rate_limit_reset(), 725)
        self.assertEqual(run.call_args[0][0], ['bash', str(merge_lock.GH_WAIT), 'limit'])
        self.assertTrue(merge_lock.GH_WAIT.is_file())
        for outcome in ({'return_value': subprocess.CompletedProcess([], 1, '', 'boom')},
                        {'side_effect': OSError('no bash')}):
            with patch.object(merge_lock.subprocess, 'run', **outcome):
                self.assertEqual(merge_lock.rate_limit_reset(), 60)

    def test_a_merge_that_landed_before_a_rate_limit_is_not_merged_again(self):
        fake = FakeGitHub()
        fake.merge_limits, fake.lands_before_limit = 1, True
        with patch.object(merge_lock, 'rate_limit_reset', return_value=60):
            code, out, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(len([call for call in fake.calls if call[:2] == ('pr', 'merge')]), 1)
        self.assertIn(f'merged 66 {MERGED}', out)

    def test_the_state_read_after_a_limit_retries_a_failed_read(self):
        fake = FakeGitHub()
        fake.merged, fake.failed_reads = True, 2
        with patch.object(merge_lock, 'snapshot', fake.snapshot), patch.object(merge_lock.time, 'sleep'):
            self.assertEqual(merge_lock.pr_state_after_limit(REPO, 66), 'MERGED')
            fake.failed_reads = 5
            self.assertIsNone(merge_lock.pr_state_after_limit(REPO, 66))

    def test_a_merge_refused_on_a_rate_limit_runs_again_after_the_reset(self):
        fake = FakeGitHub()
        fake.merge_limits = 1
        with patch.object(merge_lock, 'rate_limit_reset', return_value=60):
            code, out, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(len([call for call in fake.calls if call[:2] == ('pr', 'merge')]), 2)
        self.assertIn('rate limit is reached', out)

    def test_a_base_that_moved_during_the_merge_wait_updates_the_branch_again(self):
        # behind: prepare, before the merge, after the reset wait, then prepare of the second round.
        fake = FakeGitHub(behind=[0, 0, 1, 1])
        fake.merge_limits = 1
        with patch.object(merge_lock, 'rate_limit_reset', return_value=60):
            code, out, err = self.run_main(fake, '66', '--repo', REPO, '--', '--admin')
        self.assertEqual((code, err), (0, ''))
        merges = [call for call in fake.calls if call[:2] == ('pr', 'merge')]
        self.assertEqual([call[7] for call in merges], [OLD, NEW])
        self.assertTrue(any('updatePullRequestBranch' in ' '.join(call) for call in fake.calls))
        self.assertIn('the merge waited', out)
        self.assertIn(f'merged 66 {MERGED}', out)

    def test_a_missing_base_branch_stops_the_run(self):
        missing = json.dumps({'data': {'repository': {'ref': None}}})
        with patch.object(merge_lock, 'gh', return_value=missing), \
                self.assertRaisesRegex(merge_lock.Stop, 'has no branch main'):
            merge_lock.behind(REPO, 'main', OLD)

    def test_the_ci_wait_waits_out_a_spent_budget_a_bounded_number_of_times(self):
        fake = FakeGitHub()
        fake.failed_reads = merge_lock.RATE_LIMIT_WAITS
        with patch.object(merge_lock, 'snapshot', fake.snapshot), patch.object(merge_lock.time, 'sleep') as sleep, \
                patch.object(merge_lock, 'rate_limit_reset', return_value=600), redirect_stdout(io.StringIO()):
            merge_lock.wait_ci(REPO, 66, OLD, ['result'])
            self.assertEqual(sum(1 for call in sleep.call_args_list if call.args == (600,)),
                             merge_lock.RATE_LIMIT_WAITS)
            fake.failed_reads = merge_lock.RATE_LIMIT_WAITS + 1
            with self.assertRaisesRegex(merge_lock.Stop, 'rate limit stopped the CI read'):
                merge_lock.wait_ci(REPO, 66, OLD, ['result'])


if __name__ == '__main__':
    unittest.main()

"""merge_lock.py merges to a busy main through one host lock; fake gh and pr_state functions stand in for GitHub."""
from contextlib import chdir, redirect_stderr, redirect_stdout, suppress
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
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
PENDING, RED = [('result', 'pending'), ('build', 'pass')], [('result', 'fail'), ('build', 'pass')]
# A run in another process: it holds its ticket and the lock until the test stops or kills it.
OWNER = ('import importlib.util, sys, time\n'
         "spec = importlib.util.spec_from_file_location('merge_lock', sys.argv[1])\n"
         'merge_lock = importlib.util.module_from_spec(spec)\n'
         'spec.loader.exec_module(merge_lock)\n'
         "with merge_lock.host_lock('acme/app', 70):\n"
         "    print('ready', flush=True)\n"
         '    time.sleep(60)\n')


class Interrupt(Exception):
    """Ends a wait in a test."""


class FakeGitHub:
    """Answers each gh call and pr_state.py read that merge_lock.py makes, and records the gh calls."""

    def __init__(self, behind=(), checks=(GREEN,), conflict=False, draft=False):
        self.head, self.behind, self.conflict, self.calls, self.merged = OLD, list(behind), conflict, [], False
        self.draft = draft
        self.merge_limits, self.lands_before_limit, self.failed_reads = 0, False, 0
        self.checks, self.reads = list(checks), 0  # each read takes the next check list; the last one repeats
        self.files, self.blobs = [], {}  # the PR's changed paths; ('head' or 'base', path) -> file text
        self.later_blobs, self.retries, self.reads_of_blobs = [], [], 0  # blob maps for later reads, in order; each gh call's retry flag
        self.lines_after, self.touched = {}, set()  # (additions, deletions) by path at NEW; paths NEW changes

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
            lines = self.lines_after if self.head == NEW else {}
            files = {'nodes': [{'path': path, 'changeType': 'MODIFIED', 'additions': lines.get(path, (1, 1))[0],
                                'deletions': lines.get(path, (1, 1))[1]} for path in self.files],
                     'pageInfo': {'hasNextPage': False, 'endCursor': None}}
            return json.dumps({'data': {'repository': {'pullRequest': {
                'baseRefName': 'main', 'baseRef': {'target': {'oid': 'd' * 40}}, 'headRefOid': self.head,
                'files': files}}}})
        if 'Blob { oid }' in joined:
            answer = {}
            for arg in args:
                key, _, expression = arg.partition('=')
                if key[:1] in ('o', 'n') and key[1:].isdigit():
                    revision, path = expression.split(':', 1)
                    answer[key] = {'oid': f'{revision if path in self.touched else OLD}:{path}'}
            return json.dumps({'data': {'repository': answer}})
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
                patch.object(merge_lock.time, 'sleep') as self.sleep, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = merge_lock.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def tickets(self):
        return sorted(self.lock.parent.glob('*.ticket'))

    def watch(self, fake):
        """Record (head, check buckets, a ticket exists, the lock is held) at each read of the fake."""
        reads, snapshot = [], fake.snapshot

        def watched(repo, number):
            held = False
            if self.lock.exists():
                with open(self.lock, 'a') as probe:
                    try:
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        held = True
            pr = snapshot(repo, number)
            reads.append((pr['headRefOid'], [check['bucket'] for check in pr['checks']], bool(self.tickets()), held))
            return pr
        fake.snapshot = watched
        return reads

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
        # The reads before the queue and on the turn see the first base; the read before the merge call sees 1.21.7.
        fake.later_blobs = [dict(fake.blobs), moved]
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
        Path(f'{self.lock}.holder').write_text(json.dumps(  # a live pid: a holder whose pid is gone reads as stale
            {'pr': 65, 'repo': REPO, 'pid': os.getpid(), 'started': '2026-01-01T10:00:00Z'}))
        with patch.object(merge_lock, 'gh', fake.gh), patch.object(merge_lock, 'snapshot', fake.snapshot), \
                redirect_stdout(out):
            thread = threading.Thread(target=lambda: result.update(code=merge_lock.main(['66', '--repo', REPO])))
            thread.start()
            deadline = time.monotonic() + 10
            while 'waiting' not in out.getvalue() and time.monotonic() < deadline:  # bound: 10 s deadline
                time.sleep(0.05)
            time.sleep(1.5)
            self.assertIn(f'held by PR 65 (pid {os.getpid()}, since 2026-01-01T10:00:00Z); queue position 1',
                          out.getvalue())
            self.assertTrue(thread.is_alive())
            # The green wait before the queue reads the PR and its plugin files only; every later step waits.
            self.assertEqual([call for call in fake.calls if 'files(first' not in ' '.join(call)], [])
            self.assertEqual(len(self.tickets()), 1)
            holder.close()
            thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, {'code': 0})
        self.assertIn(f'merged 66 {MERGED}', out.getvalue())
        self.assertFalse(Path(f'{self.lock}.holder').exists())  # the run that merged removed its holder on release
        self.assertEqual(self.tickets(), [])

    def test_waiters_take_the_lock_in_arrival_order(self):
        self.lock.parent.mkdir()
        holder, order, real_sleep = open(self.lock, 'a'), [], time.sleep
        fcntl.flock(holder, fcntl.LOCK_EX)

        def sleep(seconds):  # C polls 100 times as often as A and B, so C polls first after each release
            real_sleep(0.002 if threading.current_thread().name == 'C' else 0.2)

        def run(name):
            with merge_lock.host_lock(REPO, name):
                order.append(name)
                real_sleep(0.5)  # the later waiters poll while the run holds the lock

        with patch.object(merge_lock.time, 'sleep', sleep), redirect_stdout(io.StringIO()) as out:
            threads = [threading.Thread(target=run, args=(name,), name=name) for name in 'ABC']
            for count, thread in enumerate(threads, 1):
                thread.start()
                deadline = time.monotonic() + 10
                while len(self.tickets()) < count and time.monotonic() < deadline:  # bound: 10 s deadline
                    real_sleep(0.01)
            real_sleep(0.3)
            holder.close()
            for thread in threads:
                thread.join(30)
        self.assertEqual(order, ['A', 'B', 'C'])
        for position in (1, 2, 3):
            self.assertIn(f'held by an unknown run; queue position {position}\n', out.getvalue())
        self.assertEqual(self.tickets(), [])

    def test_a_ticket_keeps_its_place_while_its_file_lock_is_held_whatever_its_pid(self):
        self.lock.parent.mkdir()
        child = subprocess.Popen([sys.executable, '-c', ''])  # its pid looks dead, as a pid of another namespace does
        child.wait()
        Path(f'{self.lock}.holder').write_text(json.dumps(
            {'pr': 65, 'repo': REPO, 'pid': 4242, 'started': '2026-01-01T09:00:00Z'}))  # the last run, which ended
        held, free = (Path(f'{self.lock}.{arrival:020d}-{child.pid}.ticket') for arrival in (1, 2))
        for path, pr in ((held, 71), (free, 72)):
            path.write_text(json.dumps({'pr': pr, 'repo': REPO, 'pid': child.pid, 'started': '2026-01-01T10:00:00Z'}))
        with open(held) as owner, patch.object(merge_lock.time, 'sleep', side_effect=Interrupt), \
                redirect_stdout(io.StringIO()) as out:
            fcntl.flock(owner, fcntl.LOCK_EX)
            self.assertEqual(merge_lock.queue(self.lock), [held])
            self.assertEqual(self.tickets(), [held])
            with self.assertRaises(Interrupt), merge_lock.host_lock(REPO, 66):
                self.fail('the run passed a held ticket')
        # The lock is free, so the wait line names the first ticket ahead, not the last run that held the lock.
        self.assertEqual(out.getvalue(), f'waiting 0 min for the merge lock {self.lock}; held by PR 71 '
                                         f'(pid {child.pid}, since 2026-01-01T10:00:00Z); queue position 2\n')
        self.assertEqual(self.tickets(), [held])

    def test_the_holder_is_removed_on_release_unless_another_run_wrote_it(self):
        holder = Path(f'{self.lock}.holder')
        with merge_lock.host_lock(REPO, 66):
            self.assertEqual(json.loads(holder.read_text())['pid'], os.getpid())
        self.assertFalse(holder.exists())
        other = json.dumps({'pr': 65, 'repo': REPO, 'pid': os.getpid(), 'started': '2026-01-01T10:00:00Z'})
        with merge_lock.host_lock(REPO, 66):
            holder.write_text(other)  # the same pid with another start is another run
        self.assertEqual(holder.read_text(), other)
        self.assertEqual(self.tickets(), [])

    def test_a_holder_whose_pid_is_gone_reads_as_stale(self):
        self.lock.parent.mkdir()
        child = subprocess.Popen([sys.executable, '-c', ''])
        child.wait()
        Path(f'{self.lock}.holder').write_text(json.dumps(
            {'pr': 65, 'repo': REPO, 'pid': child.pid, 'started': '2026-01-01T09:00:00Z'}))
        with open(self.lock, 'a') as other, patch.object(merge_lock.time, 'sleep', side_effect=Interrupt), \
                redirect_stdout(io.StringIO()) as out:
            fcntl.flock(other, fcntl.LOCK_EX)  # a run that wrote no holder holds the lock
            with self.assertRaises(Interrupt), merge_lock.host_lock(REPO, 66):
                self.fail('the run passed a held lock')
        self.assertEqual(out.getvalue(), f'waiting 0 min for the merge lock {self.lock}; held by an unknown run; '
                                         'queue position 1\n')

    def test_a_run_stopped_on_its_turn_keeps_the_place_for_a_new_run_of_its_pr(self):
        with self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
            raise merge_lock.Stop('re-review the new head')
        [rejoin] = self.tickets()
        until = json.loads(rejoin.read_text())['rejoin_until']
        self.assertTrue(merge_lock.utc_now() < until <= merge_lock.utc_now(merge_lock.REJOIN), until)
        self.assertFalse(Path(f'{self.lock}.holder').exists())
        newer = Path(f'{self.lock}.{time.time_ns():020d}-1.ticket')
        newer.write_text(json.dumps({'pr': 168, 'repo': REPO, 'pid': 1, 'started': '2026-01-01T10:00:00Z'}))
        with open(newer) as waiting, patch.object(merge_lock.time, 'sleep', side_effect=Interrupt), \
                redirect_stdout(io.StringIO()) as out:
            fcntl.flock(waiting, fcntl.LOCK_EX)  # a newer run waits for its turn
            # A run of another PR waits behind the rejoin ticket and names it.
            with self.assertRaises(Interrupt), merge_lock.host_lock(REPO, 169):
                self.fail('the run passed a rejoin ticket')
            self.assertEqual(out.getvalue(), f'waiting 0 min for the merge lock {self.lock}; held by PR 167 '
                                             f're-reviewing, holds its turn until {until}; queue position 3\n')
            # A new run of PR 167 adopts the rejoin ticket and takes the lock at once, ahead of the newer ticket.
            with merge_lock.host_lock(REPO, 167):
                self.assertEqual(self.tickets(), [rejoin, newer])
                body = json.loads(rejoin.read_text())
                self.assertNotIn('rejoin_until', body)
                self.assertEqual(body['pid'], os.getpid())
        self.assertEqual(self.tickets(), [newer])  # the run that merged removed its ticket

    def test_an_expired_or_unreadable_rejoin_ticket_is_removed(self):
        self.lock.parent.mkdir()
        expired, live, beyond, broken, garbled = (Path(f'{self.lock}.{arrival:020d}-1.ticket')
                                                  for arrival in (1, 2, 3, 4, 5))
        for path, until in ((expired, '2000-01-01T00:00:00Z'), (live, merge_lock.utc_now(60)),
                            (beyond, merge_lock.utc_now(merge_lock.REJOIN + 3600))):
            path.write_text(json.dumps({'pr': 167, 'repo': REPO, 'pid': 1, 'started': '2026-01-01T10:00:00Z',
                                        'rejoin_until': until}))
        broken.write_text('{"pr": 167, "rejoin_until": ')
        garbled.write_bytes(b'\xff\xfe')
        self.assertEqual(merge_lock.queue(self.lock), [live])
        self.assertEqual(self.tickets(), [live])

    def test_a_killed_or_stopped_owner_blocks_the_queue_only_while_it_holds_its_ticket_lock(self):
        with self.subTest(owner='stopped, then killed and not reaped'):
            owner = subprocess.Popen([sys.executable, '-c', OWNER, str(ROOT / 'plugins/ship/scripts/merge_lock.py')],
                                     stdout=subprocess.PIPE, text=True)
            self.addCleanup(owner.wait)
            self.addCleanup(owner.kill)
            self.addCleanup(owner.stdout.close)
            self.assertEqual(owner.stdout.readline(), 'ready\n')
            tickets = self.tickets()
            self.assertEqual(len(tickets), 1)
            os.kill(owner.pid, signal.SIGSTOP)
            self.assertEqual(merge_lock.queue(self.lock), tickets)  # a stopped owner with its ticket lock stays
            os.kill(owner.pid, signal.SIGKILL)
            os.waitid(os.P_PID, owner.pid, os.WEXITED | os.WNOWAIT)  # the owner ended and stays a zombie
            with patch.object(merge_lock.time, 'sleep', side_effect=AssertionError('a zombie ticket blocked')), \
                    merge_lock.host_lock(REPO, 66):
                self.assertEqual(len(self.tickets()), 1)
            self.assertEqual(self.tickets(), [])
        with self.subTest(owner='stopped without its ticket lock'):
            for leftover in self.tickets():
                leftover.unlink()
            sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
            self.addCleanup(sleeper.wait)
            self.addCleanup(sleeper.kill)
            os.kill(sleeper.pid, signal.SIGSTOP)
            # The ticket names a running process and its true start time, but no process holds the ticket lock.
            start = Path(f'/proc/{sleeper.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
            Path(f'{self.lock}.{1:020d}-{sleeper.pid}.ticket').write_text(json.dumps(
                {'pr': 72, 'repo': REPO, 'pid': sleeper.pid, 'proc_start': start, 'started': '2026-01-01T10:00:00Z'}))
            with patch.object(merge_lock.time, 'sleep', side_effect=AssertionError('a free ticket blocked')), \
                    merge_lock.host_lock(REPO, 66):
                self.assertEqual(len(self.tickets()), 1)
            self.assertEqual(self.tickets(), [])

    def test_a_run_that_ends_on_its_turn_releases_the_lock_and_keeps_its_place_only_while_the_pr_can_merge(self):
        failing = FakeGitHub()
        answer = failing.gh

        def gh(*args, retry=True):
            if 'compare(headRef' in ' '.join(args):
                raise RuntimeError('boom')
            return answer(*args, retry=retry)
        failing.gh = gh
        for case, fake, error, keeps in (
                ('conflict', FakeGitHub(behind=[1], conflict=True), 'conflicts with its base', False),
                ('red CI after the update', FakeGitHub(behind=[1], checks=[GREEN, GREEN, GREEN, PENDING, RED]),
                 f'merge_lock: CI failed at {NEW}: result (fail)\n', False),
                ('pending on the turn', FakeGitHub(checks=[GREEN, GREEN, PENDING]),
                 f'merge_lock: CI at {OLD} is not green on the turn of acme/app#66; run merge_lock.py again\n', True),
                # This run adopts the ticket that the pending run left, and an error frees it.
                ('exception', failing, 'merge_lock: RuntimeError: boom\n', False)):
            with self.subTest(case=case):
                reads = self.watch(fake)
                code, _, err = self.run_main(fake, '66', '--repo', REPO)
                self.assertEqual(code, 1)
                self.assertIn(error, err)
                self.assertFalse(any(call[:2] == ('pr', 'merge') for call in fake.calls))
                self.assertEqual(reads[2][2:], (True, True))  # the turn read ran with a ticket and the lock
                if keeps:
                    [ticket] = self.tickets()
                    body = json.loads(ticket.read_text())
                    self.assertEqual(body['pr'], 66)
                    self.assertGreater(body['rejoin_until'], merge_lock.utc_now())
                    self.assertEqual(merge_lock.queue(self.lock), [ticket])
                else:
                    self.assertEqual(self.tickets(), [])
                with open(self.lock, 'a') as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_red_ci_on_the_turn_frees_the_place_and_a_sigterm_on_the_turn_keeps_it(self):
        fake = FakeGitHub(behind=[1], checks=[GREEN, GREEN, GREEN, PENDING, RED])
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (1, f'merge_lock: CI failed at {NEW}: result (fail)\n'))
        self.assertEqual(self.tickets(), [])
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, lambda signum, frame: None)  # without the run's handler, the runner stays alive
        with self.assertRaises(SystemExit) as stop, merge_lock.host_lock(REPO, 66):
            os.kill(os.getpid(), signal.SIGTERM)  # the lane stops the run on its turn to re-review the new head
            time.sleep(5)
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)
        [ticket] = self.tickets()
        self.assertEqual(json.loads(ticket.read_text())['pr'], 66)
        self.assertIn('rejoin_until', json.loads(ticket.read_text()))

    def test_a_waiter_adopts_its_own_rejoin_ticket_ahead_once_a_queue_read_frees_it(self):
        with self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
            raise merge_lock.Stop('re-review the new head')
        [rejoin] = self.tickets()
        reader = open(rejoin)
        self.addCleanup(reader.close)
        fcntl.flock(reader, fcntl.LOCK_SH)  # a queue() read of another run holds the lock at the first try
        polls = []

        def poll(seconds):
            polls.append(seconds)
            reader.close()
        with patch.object(merge_lock.time, 'sleep', side_effect=poll), redirect_stdout(io.StringIO()), \
                merge_lock.host_lock(REPO, 167):
            self.assertEqual(self.tickets(), [rejoin])  # the run dropped its new ticket
            self.assertNotIn('rejoin_until', json.loads(rejoin.read_text()))
        self.assertEqual(polls, [1])
        self.assertEqual(self.tickets(), [])

    def test_reruns_of_one_pr_share_one_turn(self):
        with self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
            raise merge_lock.Stop('re-review the new head')
        [ticket] = self.tickets()
        body = json.loads(ticket.read_text())
        self.assertEqual(body['rejoin_until'], body['turn_until'])
        self.assertTrue(merge_lock.utc_now() < body['turn_until'] <= merge_lock.utc_now(merge_lock.REJOIN))
        late = merge_lock.utc_now(60)  # most of the turn is gone
        ticket.write_text(json.dumps({**body, 'turn_until': late, 'rejoin_until': late}))
        # A second adoption keeps turn_until, so its stop leaves the same end.
        with self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
            self.assertEqual(json.loads(ticket.read_text())['turn_until'], late)
            raise merge_lock.Stop('re-review again')
        self.assertEqual(self.tickets(), [ticket])
        body = json.loads(ticket.read_text())
        self.assertEqual((body['turn_until'], body['rejoin_until']), (late, late))
        # A stop after turn_until leaves no ticket.
        clock, real = [], merge_lock.utc_now
        with patch.object(merge_lock, 'utc_now', lambda later=0: clock[0] if clock else real(later)), \
                self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
            clock.append('2999-01-01T00:00:00Z')
            raise merge_lock.Stop('re-review after the turn')
        self.assertEqual(self.tickets(), [])

    def test_a_ci_wait_longer_than_rejoin_keeps_the_window_for_the_first_stop(self):
        real, shift = merge_lock.utc_now, []
        with patch.object(merge_lock, 'utc_now', lambda later=0: real(later + sum(shift))):
            with self.assertRaises(merge_lock.Stop), merge_lock.host_lock(REPO, 167):
                [ticket] = self.tickets()
                self.assertNotIn('turn_until', json.loads(ticket.read_text()))  # the front opens no window
                shift.append(merge_lock.REJOIN + 300)  # CI at the new head runs longer than REJOIN
                stopped = merge_lock.utc_now()
                raise merge_lock.Stop('re-review the new head')
            self.assertEqual(merge_lock.queue(self.lock), [ticket])
            body = json.loads(ticket.read_text())
            self.assertEqual(body['rejoin_until'], body['turn_until'])
            self.assertTrue(stopped < body['turn_until'] <= merge_lock.utc_now(merge_lock.REJOIN))

    def test_a_merge_refusal_on_the_turn_frees_the_place(self):
        fake = FakeGitHub()
        answer = fake.gh

        def gh(*args, retry=True):
            if args[:2] == ('pr', 'merge'):
                raise merge_lock.Stop('gh pr merge failed: Pull request is not mergeable')
            return answer(*args, retry=retry)
        fake.gh = gh
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (1, 'merge_lock: gh pr merge failed: Pull request is not mergeable\n'))
        self.assertEqual(self.tickets(), [])

    def test_a_signal_while_the_run_waits_for_its_turn_removes_its_ticket(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, signum, signal.getsignal(signum))

        def swallow(signum, frame):  # a run without its own handler fails the test and leaves the runner alive
            pass
        self.lock.parent.mkdir()
        holder = open(self.lock, 'a')
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        # An older run waits too, so the run ends before it reaches the front.
        older = Path(f'{self.lock}.{1:020d}-1.ticket')
        older.write_text(json.dumps({'pr': 65, 'repo': REPO, 'pid': 1, 'started': '2026-01-01T10:00:00Z'}))
        waiting = open(older)
        self.addCleanup(waiting.close)
        fcntl.flock(waiting, fcntl.LOCK_EX)
        for sent, ignored in ((signal.SIGTERM, signal.SIGHUP), (signal.SIGHUP, signal.SIGTERM)):
            with self.subTest(signal=sent.name):
                signal.signal(sent, swallow)
                signal.signal(ignored, signal.SIG_IGN)  # as nohup ignores SIGHUP; an ignored signal stays ignored
                seen, fake = [], FakeGitHub()

                def interrupt(seconds):
                    seen.append((self.tickets(), signal.getsignal(ignored)))
                    if len(seen) > 3:
                        raise AssertionError(f'{sent.name} did not end the run')
                    os.kill(os.getpid(), sent)

                with patch.object(merge_lock, 'gh', fake.gh), patch.object(merge_lock, 'snapshot', fake.snapshot), \
                        patch.object(merge_lock.time, 'sleep', side_effect=interrupt), redirect_stdout(io.StringIO()), \
                        redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                    merge_lock.main(['66', '--repo', REPO])
                self.assertEqual(stop.exception.code, 128 + sent)
                self.assertEqual(len(seen[0][0]), 2)
                self.assertEqual(seen[0][1], signal.SIG_IGN)
                self.assertEqual(self.tickets(), [older])
                self.assertIs(signal.getsignal(sent), swallow)

    def test_a_pending_or_red_pr_never_takes_a_ticket_or_the_lock(self):
        fake = FakeGitHub(checks=[PENDING, PENDING, PENDING, GREEN])
        reads = self.watch(fake)
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        # The read before CI and three CI reads run without a ticket or the lock; the turn read runs with both.
        self.assertEqual([read[2:] for read in reads[:5]], [(False, False)] * 4 + [(True, True)])
        self.assertEqual(reads[4][1], ['pass', 'skipping'])
        self.lock.unlink()
        fake = FakeGitHub(checks=[PENDING, PENDING, RED])
        reads = self.watch(fake)
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (1, f'merge_lock: CI failed at {OLD}: result (fail)\n'))
        self.assertEqual([read[2:] for read in reads], [(False, False)] * 3)
        self.assertFalse(self.lock.exists())

    def test_an_up_to_date_green_pr_merges_on_its_turn_without_a_second_ci_wait(self):
        fake = FakeGitHub()
        reads = self.watch(fake)
        code, out, err = self.run_main(fake, '66', '--repo', REPO, '--', '--admin')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(out, f'waiting for CI at {OLD}\nmerged 66 {MERGED}\n')
        self.sleep.assert_not_called()
        # The turn read and the merge commit read run with the lock.
        self.assertEqual([read[2:] for read in reads], [(False, False)] * 2 + [(True, True)] * 2)
        self.assertIn(('pr', 'merge', '66', '-R', REPO, '--merge', '--match-head-commit', OLD, '--admin'), fake.calls)
        self.assertEqual(self.tickets(), [])  # a run that merged leaves no ticket and no holder
        self.assertFalse(Path(f'{self.lock}.holder').exists())

    def test_a_behind_pr_keeps_its_turn_through_ci_at_the_new_head(self):
        fake = FakeGitHub(behind=[1], checks=[GREEN, GREEN, GREEN, PENDING, PENDING, GREEN])
        reads = self.watch(fake)
        code, out, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        at_new = [read for read in reads if read[0] == NEW]
        self.assertEqual({read[2:] for read in at_new}, {(True, True)})
        self.assertIn((NEW, ['pending', 'pass'], True, True), at_new)
        self.assertIn(f'waiting for CI at {NEW}', out)
        self.assertIn(('pr', 'merge', '66', '-R', REPO, '--merge', '--match-head-commit', NEW), fake.calls)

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

    def test_a_clean_update_prints_both_checks_and_proceeds_to_the_ci_wait_and_the_merge(self):
        fake = FakeGitHub(behind=[1], checks=[GREEN, GREEN, GREEN, PENDING, GREEN])
        fake.files = ['app.py', 'lib.py']
        with patch.object(merge_lock, 'local_check', return_value=None):
            code, out, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        self.assertIn(f'updated {REPO}#66 to {NEW}\npr diff unchanged: yes (GraphQL additions and deletions)\n'
                      f'main touched a PR file: no\nwaiting for CI at {NEW}\n', out)
        [blobs] = [call for call in fake.calls if 'Blob { oid }' in ' '.join(call)]
        self.assertTrue({f'o1={OLD}:lib.py', f'n1={NEW}:lib.py'} <= set(blobs), blobs)
        self.assertIn(('pr', 'merge', '66', '-R', REPO, '--merge', '--match-head-commit', NEW), fake.calls)

    def test_an_update_that_changes_the_pr_diff_or_touches_a_pr_file_ends_the_turn_unmerged(self):
        graphql = 'GraphQL additions and deletions'
        for case, lines_after, touched, local, printed, paths in (
                ('changed diff', {'app.py': (2, 1)}, set(), None,
                 f'pr diff unchanged: no ({graphql})\nmain touched a PR file: no\n', 'app.py lib.py'),
                ('overlap', {}, {'lib.py'}, None,
                 f'pr diff unchanged: yes ({graphql})\nmain touched a PR file: yes (lib.py)\n', 'lib.py'),
                ('changed diff by git', {}, set(), (False, {'app.py', 'lib.py'}, set()),
                 'pr diff unchanged: no (git patch-id)\nmain touched a PR file: no\n', 'app.py lib.py'),
                ('overlap by git', {}, set(), (True, {'app.py', 'lib.py'}, {'lib.py', 'README.md'}),
                 'pr diff unchanged: yes (git patch-id)\nmain touched a PR file: yes (lib.py)\n', 'lib.py')):
            with self.subTest(case=case):
                fake = FakeGitHub(behind=[1])
                fake.files, fake.lines_after, fake.touched = ['app.py', 'lib.py'], lines_after, touched
                with patch.object(merge_lock, 'local_check', return_value=local):
                    code, out, err = self.run_main(fake, '66', '--repo', REPO)
                self.assertEqual(code, 1)
                self.assertTrue(out.endswith(f'updated {REPO}#66 to {NEW}\n{printed}'), out)
                self.assertIn('; the turn ends unmerged. Review the overlap: the main commits that touched those '
                              f'files (git log -p {OLD}..{NEW} -- {paths}) plus the PR diff, then run merge_lock.py '
                              'again', err)
                self.assertFalse(any(call[:2] == ('pr', 'merge') for call in fake.calls))
                self.assertEqual(self.tickets(), [])  # no rejoin ticket: the lane re-reviews first
        # An update that cannot be compared fails closed: a rerun would find the PR up to date and skip the check.
        fake = FakeGitHub(behind=[1])
        answer = fake.gh

        def gh(*args, retry=True):
            if 'files(first' in ' '.join(args) and fake.head == NEW:
                raise merge_lock.Stop('gh api graphql failed: boom')
            return answer(*args, retry=retry)
        fake.gh = gh
        code, out, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertIn(f'the update to {NEW} could not be compared (gh api graphql failed: boom); the turn ends', err)
        self.assertNotIn('pr diff unchanged', out)
        self.assertEqual(self.tickets(), [])

    def test_an_unfinished_update_check_runs_on_the_next_turn_of_the_pr_after_its_ticket_expired(self):
        pending = merge_lock.pending_path(REPO, '66')
        for case, touched, merges in (('clean', set(), 1), ('overlap', {'lib.py'}, 0)):
            with self.subTest(case=case):
                fake = FakeGitHub(behind=[1])
                fake.files, fake.touched = ['app.py', 'lib.py'], touched
                # A signal ends the run during the check, after the update.
                with patch.object(merge_lock, 'local_check', side_effect=SystemExit(128 + signal.SIGTERM)), \
                        self.assertRaises(SystemExit):
                    self.run_main(fake, '66', '--repo', REPO)
                self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
                state = json.loads(pending.read_text())
                self.assertEqual((state['head'], state['lines']), (OLD, {'app.py': [1, 1], 'lib.py': [1, 1]}))
                [ticket] = self.tickets()
                body = json.loads(ticket.read_text())
                self.assertNotIn('pending_check', body)
                ticket.write_text(json.dumps({**body, 'rejoin_until': '2000-01-01T00:00:00Z'}))  # the turn expired
                # The PR is up to date now; the new run checks the update before the merge.
                with patch.object(merge_lock, 'local_check', return_value=None):
                    code, out, err = self.run_main(fake, '66', '--repo', REPO)
                self.assertIn(f'main touched a PR file: {"yes (lib.py)" if touched else "no"}\n', out)
                self.assertEqual(code, 1 - merges, err)
                self.assertEqual(len([call for call in fake.calls if call[:2] == ('pr', 'merge')]), merges)
                self.assertFalse(pending.exists())  # a clean check and the stop both remove it
                self.assertEqual(self.tickets(), [])

    def test_a_corrupt_or_foreign_pending_check_ends_the_turn_and_is_removed(self):
        pending = merge_lock.pending_path(REPO, '66')
        pending.parent.mkdir(parents=True)
        state = json.dumps({'head': OLD, 'base': None, 'files': {}, 'lines': {}})
        for case, text, uid in (('corrupt', '{"head": ', os.getuid()), ('no state', '[]', os.getuid()),
                                ('foreign', state, os.getuid() + 1)):
            with self.subTest(case=case):
                pending.write_text(text)
                fake = FakeGitHub()
                with patch.object(merge_lock.os, 'getuid', return_value=uid):
                    code, _, err = self.run_main(fake, '66', '--repo', REPO)
                self.assertEqual(code, 1)
                self.assertIn(f'the unfinished update check {pending} is unreadable', err)
                self.assertFalse(any(call[:2] == ('pr', 'merge') for call in fake.calls))
                self.assertFalse(pending.exists())
                self.assertEqual(self.tickets(), [])

    def test_a_checkout_of_the_repository_compares_an_update_by_git_patch_id(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))

        def git(*args):
            return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false',
                                   '-c', 'core.hooksPath=/dev/null', *args], check=True, capture_output=True,
                                  text=True).stdout.strip()

        def commit(branch, path, text):
            if git('branch', '--show-current') != branch:  # a checkout of the unborn main fails
                git('checkout', '-q', branch)
            Path(path).parent.mkdir(exist_ok=True)
            Path(path).write_text(text)
            git('add', path)
            git('commit', '-qm', path)
            return git('rev-parse', 'HEAD')

        def update(path, text):
            """Change a file on main, then merge main into the PR branch as the update does."""
            tip = commit('main', path, text)
            git('checkout', '-q', 'pr')
            git('merge', '-q', '--no-edit', 'main')
            return tip, git('rev-parse', 'HEAD')

        def check(old, new, old_tip, new_tip, files=(('a.txt', 'MODIFIED'),)):
            """Run the update check on GraphQL reads whose baseRefOid stays at the base the PR opened on."""
            reads = [{'baseRefName': 'main', 'baseRefOid': stale, 'baseRef': {'target': {'oid': tip}},
                      'headRefOid': head, 'files': [{'path': path, 'changeType': change, 'additions': 1,
                                                     'deletions': 1} for path, change in files]}
                     for head, tip in ((old, old_tip), (new, new_tip))]
            with patch.object(merge_lock, 'pr_files', side_effect=reads), redirect_stdout(io.StringIO()) as out:
                before = merge_lock.pr_diff(REPO, '66', old)
                with suppress(merge_lock.Final):
                    merge_lock.check_update(REPO, '66', old, new, before, Path('pending'))
            return out.getvalue()
        git('init', '-q', '-b', 'main')
        git('remote', 'add', 'origin', 'https://github.com/acme/app.git')
        commit('main', 'b.txt', 'x\n')
        tip = stale = commit('main', 'a.txt', '1\n2\n3\n4\n5\n')
        git('branch', 'pr')
        head = commit('pr', 'a.txt', '1\n2\n3pr\n4\n5\n')
        for path, text, printed in (
                ('b.txt', 'y\n', 'yes (git patch-id)\nmain touched a PR file: no'),  # main touches no PR file
                ('c.txt', 'z\n', 'yes (git patch-id)\nmain touched a PR file: no'),  # baseRefOid is stale from here
                ('a.txt', '0\n1\n2\n3\n4\n5\n',  # main touches the PR file; the PR lines only move
                 'yes (git patch-id)\nmain touched a PR file: yes (a.txt)'),
                ('a.txt', '0\n1\n2\n3pr\n4\n5\n',  # main takes the PR line: the PR diff changes
                 'no (git patch-id)\nmain touched a PR file: yes (a.txt)')):
            new_tip, new = update(path, text)
            self.assertEqual(check(head, new, tip, new_tip), f'pr diff unchanged: {printed}\n', path)
            tip, head = new_tip, new
        # The PR renames lib/a.py and edits it; main edits lib/a.py, and the update merges that edit into lib/b.py.
        lines = ''.join(f'{line}\n' for line in range(10))
        tip, _ = update('lib/a.py', lines)
        git('mv', 'lib/a.py', 'lib/b.py')
        Path('lib/b.py').write_text(lines.replace('2\n', '2pr\n'))
        git('commit', '-qam', 'rename')
        head = git('rev-parse', 'HEAD')
        new_tip, new = update('lib/a.py', lines.replace('8\n', '8main\n'))
        self.assertEqual(check(head, new, tip, new_tip, files=(('lib/b.py', 'RENAMED'),)),
                         'pr diff unchanged: yes (git patch-id)\nmain touched a PR file: yes (lib/a.py)\n')
        git('remote', 'set-url', 'origin', 'https://github.com/acme/application.git')
        self.assertIsNone(merge_lock.local_check(REPO, tip, head, tip, head))  # the cwd is no checkout of acme/app

    def test_a_required_check_that_has_not_started_keeps_the_wait_open(self):
        build = [('build', 'pass')]
        fake = FakeGitHub(checks=[build, build, build + [('result', 'pending')], GREEN])
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual((code, err), (0, ''))
        # One read before CI, three CI reads (absent, pending, green), the turn read and one merge commit read.
        self.assertEqual(fake.reads, 6)

    def test_failed_result_stops_before_the_merge(self):
        fake = FakeGitHub(checks=[[('result', 'fail'), ('build', 'pass')]])
        code, _, err = self.run_main(fake, '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertEqual(err, f'merge_lock: CI failed at {OLD}: result (fail)\n')
        self.assertFalse([call for call in fake.calls if call[:2] == ('pr', 'merge')])
        self.assertFalse(self.lock.exists())

    def test_conflict_ends_the_run_and_releases_the_lock(self):
        code, _, err = self.run_main(FakeGitHub(behind=[1], conflict=True), '66', '--repo', REPO)
        self.assertEqual(code, 1)
        self.assertIn('conflicts with its base; merge the base into the branch', err)
        with open(self.lock, 'a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.tickets(), [])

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

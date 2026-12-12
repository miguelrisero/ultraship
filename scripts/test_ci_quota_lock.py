"""Ship CI reads preserve quota and check flaky-guard lock occupancy."""
import importlib.util
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship'
LOCK_IDLE = SHIP / 'skills/ship/scripts/lock-idle.py'
POLICY_PATHS = (
    SHIP / 'agents/driver.md',
    SHIP / 'references/driver.md',
    SHIP / 'skills/babysit/SKILL.md',
)


class CIQuotaTests(unittest.TestCase):
    def test_watch_checks_reads_one_snapshot_every_five_minutes(self):
        text = (SHIP / 'skills/ship/scripts/watch-checks.sh').read_text()
        self.assertRegex(text, r'(?m)^interval=300$')
        self.assertIn('start_timeout="${2:-600}"', text)
        self.assertIn('timeout="${3:-5400}"', text)
        self.assertIn('reader=(python3 "$(dirname -- "${BASH_SOURCE[0]}")/pr_state.py")', text)
        self.assertEqual(text.count('"${reader[@]}" snapshot'), 1)
        self.assertEqual(text.count('"${reader[@]}" required'), 1)
        self.assertIn("printf '%s\\n' \"$rows\"", text)
        for forbidden in ('gh run watch', 'check-runs'):
            self.assertNotIn(forbidden, text)
        # No direct GitHub call: every read goes through pr_state.py.
        self.assertEqual([line for line in text.splitlines()
                          if re.search(r'\bgh (?:pr|api|run)\b', line) and not line.lstrip().startswith('#')], [])

    def test_completion_prints_names_and_links_with_one_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            reader = directory / 'pr_state'
            reader.write_text('''#!/bin/sh
printf '%s\\n' "$*" >> "$CALLS"
case "$1" in
  snapshot) printf '%s\\n' "$SNAPSHOT" ;;
  required) printf 'build\\n' ;;
esac
''')
            reader.chmod(0o755)
            calls = directory / 'calls'
            for bucket, expected in (('pass', 0), ('fail', 1), ('cancel', 1), ('', 2), ('pending', 3)):
                calls.write_text('')
                link = 'https://github.com/example/repo/actions/runs/123/job/1'
                row = f'{bucket}\tbuild\t{link}' if bucket else ''
                # A ready PR whose green run started before the ready event and skipped no job.
                checks = [{'bucket': bucket, 'name': 'build', 'link': link, 'isRequired': True, 'runId': 123,
                           'runCreatedAt': '2026-11-30T09:00:00Z', 'conclusion': None}] if bucket else []
                snapshot = {'url': 'https://github.com/example/repo/pull/123', 'baseRefName': 'main',
                            'headRefOid': 'abc123', 'isDraft': False, 'mergeable': 'MERGEABLE',
                            'mergeStateStatus': 'CLEAN',
                            'readyAt': '2026-11-30T10:00:00Z', 'rollupState': None, 'checks': checks,
                            'suites': []}
                env = {**os.environ, 'PR_STATE_CMD': str(reader), 'CALLS': str(calls),
                       'SNAPSHOT': json.dumps(snapshot), 'WATCH_CHECKS_IGNORE': ''}
                result = subprocess.run(
                    ['bash', str(SHIP / 'skills/ship/scripts/watch-checks.sh'), '123', '0', '0'],
                    env=env, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                # One poll: one live snapshot read and one required-context read.
                self.assertEqual(calls.read_text().splitlines(), ['snapshot 123', 'required example/repo main'])
                if bucket in ('pass', 'fail', 'cancel'):
                    self.assertEqual(result.stdout, 'head abc123\n' + row + '\n')

    def test_all_coordinators_carry_quota_and_lock_rules(self):
        reference = SHIP / 'skills/ship/references/ci-and-locks.md'
        text = reference.read_text()
        pr_state = (SHIP / 'skills/ship/references/pr-state.md').read_text()
        for phrase in (
            'BetterCoding server cache', 'A wait passes its own start time as `<t>`',
            'reads are live until one succeeds', 'polls are live until one read succeeds',
            'A single snapshot (`<PR> 0 0`) is always live', '`threads.sh`: always live',
            '`polled_at` is at or after `<t>`, at most 180 seconds old',
            'polled at or after `<t>` and at most 60 seconds ago',
            '`PR_STATE_SOURCE=github` skips the server cache, the [host-wide cache](#host-wide-cache) '
            'and the required-context cache',
            'classic protection', 'active rulesets', 'the rules a non-admin sees',
            'keeps the list for one hour',
        ):
            self.assertIn(phrase, pr_state)
        for phrase in (
            'GraphQL', '`pr_state.py`', '](pr-state.md)', '](pr-state.md#sources)',
            '](pr-state.md#host-wide-cache)', '](pr-state.md#required-contexts)',
            'always read live GitHub', 'Waits read every 300 seconds',
            'gh run watch', 'check-runs loop', 'job polling',
            'repeated status comments', 'once per failure',
            'gh run view <run-id> --log-failed', '/mq/queue',
            '/proc/locks', 'one holder at a time', 'one waiter',
            "no PID of the lane's own guard", 'never start a second guard',
            'make test-flaky-patterns', '/var/ops/CoC/gate/locks/flaky-guard.lock',
            'lock-idle.py', "guard's own bound unchanged", "guard's PID namespace",
            'every 60 seconds', 'up to 10 minutes', 'blocker',
            'one CI reader at a time', 'completion-gate reads',
            'skills/ship/SKILL.md', 'exempt',
        ):
            self.assertIn(phrase, text)
        for path in POLICY_PATHS:
            with self.subTest(path=path):
                link = '../ship/references/ci-and-locks.md' if path.name == 'SKILL.md' else '../skills/ship/references/ci-and-locks.md'
                self.assertIn(f']({link})', path.read_text())
        pipeline = (SHIP / 'skills/ship/references/pipeline.md').read_text()
        slices = pipeline.split('## 3. Slices', 1)[1].split('\n## ', 1)[0]
        self.assertIn('every writer brief that can run the flaky-pattern guard', slices)
        self.assertIn('ci-and-locks.md#flaky-guard-lock', slices)
        push = pipeline.split('## 9. Push and PR', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Apply the [writer brief rules](#3-slices) to every writer dispatched here.', push)
        for path in POLICY_PATHS[:2]:
            with self.subTest(driver=path):
                self.assertIn(
                    'Apply [CI reads and flaky guard locks](../skills/ship/references/ci-and-locks.md) '
                    'during polling and guard execution.', path.read_text(),
                )
        babysit = POLICY_PATHS[2].read_text().split('## One round', 1)[1]
        self.assertIn('/skills/ship/scripts/pr_state.py" snapshot <PR>', babysit)
        self.assertIn('](../ship/references/pr-state.md)', babysit)
        self.assertIn('](pr-state.md)', pipeline.split('## 10. Babysit', 1)[1].split('\n## ', 1)[0])


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('flock'), 'requires Linux and flock')
class LockIdleTests(unittest.TestCase):
    def probe(self, path):
        return subprocess.run([str(LOCK_IDLE), str(path)], capture_output=True, text=True, check=False)

    def test_usage(self):
        for args in ([], ['a', 'b']):
            result = subprocess.run([str(LOCK_IDLE), *args], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)

    def test_missing_and_idle_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guard.lock'
            result = self.probe(path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('missing', result.stdout)
            path.touch()
            self.assertEqual(self.probe(path).returncode, 0)
            self.assertEqual(path.read_bytes(), b'')

    def test_reaped_parent_with_inherited_child_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guard.lock'
            child_code = 'import sys; print("ready", flush=True); sys.stdin.read()'
            parent_code = (
                'import fcntl, os, subprocess, sys; '
                'fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600); '
                'fcntl.flock(fd, fcntl.LOCK_EX); '
                'child = subprocess.Popen([sys.executable, "-c", sys.argv[2]], pass_fds=(fd,)); '
                'print(child.pid, flush=True)'
            )
            parent = subprocess.Popen(
                [sys.executable, '-c', parent_code, str(path), child_code],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
            try:
                pid = parent.stdout.readline().strip()
                self.assertEqual(parent.stdout.readline().strip(), 'ready')
                parent.wait(timeout=5)
                result = self.probe(path)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('holders=1 waiters=0', result.stdout)
                self.assertIn(f'holder pid={pid}', result.stdout)
            finally:
                parent.stdin.close()
                parent.wait(timeout=5)
                parent.stdout.read()
                parent.stdout.close()

    def test_posix_ofd_and_unparseable_fdinfo_records(self):
        spec = importlib.util.spec_from_file_location('lock_idle', LOCK_IDLE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc / 'locks').write_text('1: POSIX ADVISORY WRITE 123 08:01:42 0 EOF\n')
            fdinfo = proc / '456/fdinfo'
            fdinfo.mkdir(parents=True)
            (fdinfo / '3').write_text(
                'lock:\t1: POSIX ADVISORY WRITE 123 08:01:42 0 EOF\n'
                'lock:\t2: OFDLCK ADVISORY WRITE -1 ff:ff:42 0 EOF\n'
                'lock:\t3: -> OFDLCK ADVISORY WRITE -1 ff:ff:42 1 EOF\n'
                'lock:\t4: FLOCK ADVISORY WRITE 456 <none>:0 0 EOF\n'
            )
            records = module.lock_records(SimpleNamespace(st_dev=os.makedev(8, 1), st_ino=42), proc)
            self.assertEqual(len(records), 3)
            self.assertEqual(sum(key[0] for key in records), 1)
            self.assertIn({'123', '456'}, records.values())
            self.assertIsNone(module.lock_record('1: FLOCK ADVISORY WRITE 1 <none>:0 0 EOF', 0))
            self.assertIsNotNone(module.lock_record('1: OFDLCK ADVISORY WRITE -1 ff:ff:42 0 EOF', 42))

    def test_holder_and_waiter_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guard.lock'
            other = Path(tmp) / 'other.lock'
            other.touch()
            processes = []
            try:
                holder = subprocess.Popen(
                    ['flock', str(path), sys.executable, '-c',
                     'import sys; print("ready", flush=True); sys.stdin.read()'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                )
                processes.append(holder)
                self.assertEqual(holder.stdout.readline().strip(), 'ready')
                result = self.probe(path)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('holders=1 waiters=0', result.stdout)
                self.assertEqual(self.probe(other).returncode, 0)
                waiter = subprocess.Popen(
                    ['flock', str(path), sys.executable, '-c', 'import sys; sys.stdin.read()'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                )
                processes.append(waiter)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    result = self.probe(path)
                    if 'holders=1 waiters=1' in result.stdout:
                        break
                    time.sleep(0.01)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('holders=1 waiters=1', result.stdout)
                self.assertIn(f'holder pid={holder.pid}', result.stdout)
                self.assertIn(f'waiter pid={waiter.pid}', result.stdout)
            finally:
                # Closing input lets each flock command and its child exit normally.
                for process in processes:
                    process.stdin.close()
                for process in processes:
                    process.wait(timeout=5)
                    process.stdout.close()
            self.assertEqual(self.probe(path).returncode, 0)
            self.assertTrue(path.exists())

    def test_waiting_lane_acquires_after_holder_exits_beside_other_waiters(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'guard.lock'
            child = 'import sys; print("acquired", flush=True); sys.stdin.read()'
            processes = []

            def start():
                process = subprocess.Popen(
                    ['flock', str(path), sys.executable, '-c', child],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                )
                processes.append(process)
                return process

            def wait_for_probe(text):
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    result = self.probe(path)
                    if text in result.stdout:
                        return result
                    time.sleep(0.01)
                self.fail(f'probe never reported {text!r}: {result.stdout}')

            def next_acquirer(waiters):
                with selectors.DefaultSelector() as selector:
                    for waiter in waiters:
                        selector.register(waiter.stdout, selectors.EVENT_READ, waiter)
                    ready = selector.select(timeout=5)
                self.assertEqual(len(ready), 1, 'exactly one waiter takes the lock')
                waiter = ready[0][0].data
                self.assertEqual(waiter.stdout.readline().strip(), 'acquired')
                return waiter

            def release(process):
                process.stdin.close()
                process.wait(timeout=5)

            try:
                holder = start()
                self.assertIs(next_acquirer([holder]), holder)
                waiters = [start(), start()]
                wait_for_probe('holders=1 waiters=2')
                release(holder)
                first = next_acquirer(waiters)
                other = next(w for w in waiters if w is not first)
                result = wait_for_probe('holders=1 waiters=1')
                self.assertIn(f'holder pid={first.pid}', result.stdout)
                self.assertIn(f'waiter pid={other.pid}', result.stdout)
                release(first)
                self.assertIs(next_acquirer([other]), other)
                release(other)
            finally:
                for process in processes:
                    if not process.stdin.closed:
                        process.stdin.close()
                for process in processes:
                    process.wait(timeout=5)
                    process.stdout.close()
            self.assertEqual(self.probe(path).returncode, 0)


if __name__ == '__main__':
    unittest.main()

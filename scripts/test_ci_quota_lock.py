"""Ship CI reads preserve quota and check flaky-guard lock occupancy."""
import importlib.util
import os
from pathlib import Path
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
    SHIP / 'agents/driver--sol.md',
    SHIP / 'skills/babysit/SKILL.md',
)


class CIQuotaTests(unittest.TestCase):
    def test_watch_checks_uses_five_minute_graphql_reads(self):
        text = (SHIP / 'skills/ship/scripts/watch-checks.sh').read_text()
        self.assertRegex(text, r'(?m)^interval=300$')
        self.assertIn('start_timeout="${2:-600}"', text)
        self.assertIn('timeout="${3:-5400}"', text)
        self.assertEqual(text.count('gh pr checks'), 1)
        self.assertIn('--json bucket,name,link', text)
        self.assertIn("printf '%s\\n' \"$rows\"", text)
        for forbidden in ('gh run watch', 'check-runs'):
            self.assertNotIn(forbidden, text)
        api_lines = [line for line in text.splitlines() if 'gh api' in line]
        self.assertIn('gh api "repos/$repo/branches/$base/protection/required_status_checks"', api_lines[0])
        self.assertIn('gh api "repos/$repo/rules/branches/$base"', api_lines[1])

    def test_completion_prints_names_and_links_with_one_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            gh = directory / 'gh'
            gh.write_text('''#!/bin/sh
printf '%s %s\\n' "$1" "$2" >> "$CALLS"
case "$1 $2" in
  'pr view') printf 'example/repo\\tmain\\tHEAD\\tfalse\\t123\\n' ;;
  'pr checks') printf '%s\\n' "$ROWS" ;;
  'api repos/example/repo/branches/main/protection/required_status_checks') printf 'build\\n' ;;
  'api repos/example/repo/rules/branches/main') exit 0 ;;
  'api repos/example/repo/issues/123/events') printf '2026-11-30T10:00:00Z\\n' ;;
  'api repos/example/repo/actions/runs/123') printf 'HEAD\\t2026-11-30T09:00:00Z\\n' ;;
  'api repos/example/repo/actions/runs/123/jobs?filter=latest') exit 0 ;;
  *) exit 99 ;;
esac
''')
            gh.chmod(0o755)
            calls = directory / 'calls'
            for bucket, expected in (('pass', 0), ('fail', 1), ('cancel', 1), ('', 2), ('pending', 3)):
                calls.write_text('')
                row = f'{bucket}\tbuild\thttps://github.com/example/repo/actions/runs/123' if bucket else ''
                env = {**os.environ, 'PATH': f'{directory}{os.pathsep}{os.environ["PATH"]}',
                       'CALLS': str(calls), 'ROWS': row, 'WATCH_CHECKS_IGNORE': ''}
                result = subprocess.run(
                    ['bash', str(SHIP / 'skills/ship/scripts/watch-checks.sh'), '123', '0', '0'],
                    env=env, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                # One poll: the setup reads once, then one merge-state read, the ready events, one checks read,
                # and the green run and its jobs once each.
                vetted = ['api repos/example/repo/actions/runs/123',
                          'api repos/example/repo/actions/runs/123/jobs?filter=latest'] if bucket == 'pass' else []
                self.assertEqual(calls.read_text().splitlines(), [
                    'pr view', 'api repos/example/repo/branches/main/protection/required_status_checks',
                    'api repos/example/repo/rules/branches/main', 'pr view',
                    'api repos/example/repo/issues/123/events',
                    'pr checks', *vetted])
                if bucket in ('pass', 'fail', 'cancel'):
                    self.assertEqual(result.stdout, row + '\n')

    def test_all_coordinators_carry_quota_and_lock_rules(self):
        reference = SHIP / 'skills/ship/references/ci-and-locks.md'
        text = reference.read_text()
        for phrase in (
            'GraphQL', 'gh pr checks', 'gh pr view',
            'at most once every 5 minutes per PR', 'each polling reader',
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
            with self.subTest(driver=path.name):
                self.assertIn(
                    'Apply [CI reads and flaky guard locks](../skills/ship/references/ci-and-locks.md) '
                    'during polling and guard execution.', path.read_text(),
                )
        babysit = POLICY_PATHS[2].read_text().split('## One round', 1)[1]
        self.assertIn('gh pr view --json statusCheckRollup', babysit)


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

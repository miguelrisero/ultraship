#!/usr/bin/env python3
"""Record an advisory observation of named CI and independently checked review."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import sys
import time


class Refused(Exception):
    pass


class Cancelled(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate JSON field')
    return obj


def evidence_file(path, digest, label):
    require(re.fullmatch(r'[0-9a-f]{64}', digest), f'{label} requires a SHA256 digest')
    try:
        require(path.is_absolute(), f'{label} requires an absolute file path')
        path = path.resolve(strict=True)
        require(path.is_file(), f'{label} file is unavailable')
        with path.open('rb') as stream:
            content = stream.read(1_048_577)
    except (OSError, ValueError, RuntimeError):
        raise Refused(f'{label} file is unavailable') from None
    require(len(content) <= 1_048_576, f'{label} file exceeds 1 MiB')
    require(hashlib.sha256(content).hexdigest() == digest, f'{label} digest does not match')
    try:
        obj = json.loads(content.decode('utf-8'), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise Refused(f'{label} JSON is invalid') from None
    require(isinstance(obj, dict), f'{label} JSON must be an object')
    return path, obj


BOOT_ID = Path('/proc/sys/kernel/random/boot_id')


def process_start(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    require(tuple(map(int, fields[1:4])) == (os.getpid(), pid, pid),
            'receipt cannot verify subprocess ownership')
    return fields[19]


def child_state(pid):
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)


def stop_child(pid, boot, start):
    # An unreaped direct child anchors the PID through each ownership check and signal.
    lost_group = False
    for signum in (signal.SIGTERM, signal.SIGKILL):
        try:
            exited = child_state(pid)
        except OSError:
            raise Refused('receipt cannot verify direct-child ownership') from None
        group = False
        if start is not None and not lost_group:
            try:
                group = BOOT_ID.read_text() == boot and process_start(pid) == start
            except (Refused, OSError, ValueError, IndexError):
                pass
            lost_group = not group
        if not group and exited is not None:
            break
        try:
            if group:
                os.killpg(pid, signum)
            else:
                os.kill(pid, signum)
        except ProcessLookupError:
            break
        except OSError:
            raise Refused('receipt could not stop subprocess') from None
        if signum == signal.SIGTERM:
            time.sleep(5)
    deadline = time.monotonic() + 1
    while os.waitpid(pid, os.WNOHANG)[0] == 0:
        require(time.monotonic() < deadline, 'receipt could not reap subprocess')
        time.sleep(0.01)
    require(not lost_group, 'receipt could only verify and clean up the direct child')


def exec_child(argv, env, gate, stdin, stdout, stderr):
    for name in ('SIGTERM', 'SIGPIPE', 'SIGXFZ', 'SIGXFSZ'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)
    os.setsid()
    gate.sendall(b'R')
    # The parent verifies the session before the command can start descendants.
    if gate.recv(1) == b'G':
        gate.close()
        for stream, descriptor in ((stdin, 0), (stdout, 1), (stderr, 2)):
            os.dup2(stream.fileno(), descriptor)
        for fd in map(int, os.listdir('/proc/self/fd')):
            if fd > 2:
                os.closerange(fd, fd + 1)
        os.execvpe(argv[0], argv, env)


def read_command(argv, reason, timeout, check_cancelled):
    deadline = time.monotonic() + timeout

    def remaining():
        check_cancelled()
        seconds = deadline - time.monotonic()
        require(seconds > 0, 'receipt observation timed out')
        return min(seconds, 0.25)

    try:
        boot = BOOT_ID.read_text()
    except OSError:
        raise Refused('receipt requires Linux process information') from None
    try:
        with ExitStack() as stack:
            for fd in (0, 1, 2):
                os.fstat(fd)
            gate, child_gate = socket.socketpair()
            stack.enter_context(gate)
            stack.enter_context(child_gate)
            gate.setblocking(False)
            stdin = stack.enter_context(open(os.devnull, 'rb'))
            streams = []
            for _ in range(2):
                read_fd, write_fd = os.pipe()
                streams.append((stack.enter_context(os.fdopen(read_fd, 'rb')),
                                stack.enter_context(os.fdopen(write_fd, 'wb'))))
            env = {**os.environ, 'GH_HOST': 'github.com', 'GH_PROMPT_DISABLED': '1'}
            remaining()
            pid = os.fork()
            if pid == 0:
                try:
                    gate.close()
                    exec_child(argv, env, child_gate, stdin, streams[0][1], streams[1][1])
                finally:
                    os._exit(127)
            start = None
            reaped = False
            try:
                child_gate.close()
                for _, writer in streams:
                    writer.close()
                with selectors.DefaultSelector() as events:
                    events.register(gate, selectors.EVENT_READ)
                    while not events.select(remaining()):
                        pass
                    require(gate.recv(1) == b'R', reason)
                    remaining()
                    try:
                        start = process_start(pid)
                    except (OSError, ValueError, IndexError):
                        raise Refused('receipt cannot verify subprocess ownership') from None
                    require(child_state(pid) is None, reason)
                    remaining()
                    gate.sendall(b'G')
                    events.unregister(gate)
                    gate.close()
                    buffers = [bytearray(), bytearray()]
                    for (reader, _), buffer in zip(streams, buffers, strict=True):
                        events.register(reader, selectors.EVENT_READ, buffer)
                    while events.get_map():
                        for key, _ in events.select(remaining()):
                            chunk = os.read(key.fd, 65536)
                            if chunk:
                                key.data.extend(chunk)
                            else:
                                events.unregister(key.fileobj)
                while child_state(pid) is None:
                    time.sleep(min(remaining(), 0.01))
                remaining()
                waited_pid, status = os.waitpid(pid, os.WNOHANG)
                reaped = waited_pid == pid
                require(reaped, 'receipt could not reap subprocess')
            finally:
                if not reaped:
                    try:
                        stop_child(pid, boot, start)
                    except OSError:
                        raise Refused('receipt could not reap subprocess') from None
                    finally:
                        gate.close()
            remaining()
            code = os.waitstatus_to_exitcode(status)
            require(code == 0 and not buffers[1], f'{reason} (exit status {code})')
            output = buffers[0].decode('utf-8')
    except (OSError, UnicodeError):
        raise Refused(reason) from None
    check_cancelled()
    return output


def named_attempts(args, policy_path, count, check_cancelled):
    checker = Path(__file__).resolve().with_name('named-checks.py')
    output = read_command([
        sys.executable, '-I', str(checker), args.pr, '0', '0',
        '--named-checks', str(policy_path), '--approved-policy-sha256', args.approved_policy_sha256,
    ], 'named checker did not confirm success', timeout=min(300, 45 + 15 * count), check_cancelled=check_cancelled)
    terminal = re.fullmatch(
        r'named-checks: success head=([0-9a-f]{40}) policy_sha256=([0-9a-f]{64})'
        r'((?: run=[1-9][0-9]* attempt=[1-9][0-9]*)+)\n', output)
    require(terminal and terminal[1] == args.head and terminal[2] == args.approved_policy_sha256,
            'named checker result does not match the expected head and policy')
    # The named checker writes one pair for each policy entry, in policy order.
    pairs = re.findall(r' run=([1-9][0-9]*) attempt=([1-9][0-9]*)', terminal[3])
    require(len(pairs) == count, 'named checker result does not match the policy check count')
    return [(int(run), int(attempt)) for run, attempt in pairs]


def receipt(args, check_cancelled):
    pr = re.fullmatch(r'https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)',
                      args.pr)
    require(pr and pr[1].rsplit('/', 1)[1] not in {'.', '..'} and re.fullmatch(r'[0-9a-f]{40}', args.head),
            'canonical GitHub PR URL and full head required')
    policy_path, policy = evidence_file(args.named_checks, args.approved_policy_sha256, 'policy')
    repository_id = policy.get('repository_id')
    require(type(repository_id) is int and repository_id > 0 and type(policy.get('pr')) is int
            and str(policy['pr']) == pr[2] and policy.get('head') == args.head,
            'policy does not match the expected PR and head')
    checks = policy.get('checks')
    require(isinstance(checks, list) and checks, 'policy has no checks')

    _, review = evidence_file(args.review, args.verified_review_sha256, 'review')
    require(set(review) == {'schema_version', 'repository_id', 'pr_url', 'head', 'reviewer', 'verdict', 'evidence_ref'}
            and type(review['schema_version']) is int and review['schema_version'] == 1
            and type(review['repository_id']) is int and review['repository_id'] == repository_id
            and review['pr_url'] == args.pr and review['head'] == args.head and review['verdict'] == 'pass'
            and all(isinstance(review[key], str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/#-]{0,199}', review[key])
                    for key in ('reviewer', 'evidence_ref')),
            'review does not confirm the expected PR and head')

    started_at = datetime.now(timezone.utc)
    # Resolve the URL before the checker takes its final run-attempt observations.
    reason = 'GitHub PR does not match the expected URL and head'
    current = json.loads(read_command([
        'gh', 'api', '--hostname', 'github.com', '--method', 'GET', f'repos/{pr[1]}/pulls/{pr[2]}',
    ], reason, timeout=10, check_cancelled=check_cancelled), object_pairs_hook=unique_object)
    require(current['html_url'] == args.pr and type(current['number']) is int and current['number'] == policy['pr']
            and current['head']['sha'] == args.head and current['base']['ref'] == policy['base']
            and type(current['base']['repo']['id']) is int and current['base']['repo']['id'] == repository_id,
            reason)
    attempts = named_attempts(args, policy_path, len(checks), check_cancelled)
    finished_at = datetime.now(timezone.utc)
    require(finished_at >= started_at, 'receipt clock moved backwards')
    workflow_attempts = {}
    for item, attempt in zip(checks, attempts, strict=True):
        require(workflow_attempts.setdefault(item['workflow_id'], attempt) == attempt,
                'named checker reported different attempts for one workflow')
    return {
        'schema_version': 1, 'kind': 'advisory-delivery-receipt',
        'route': 'named-checks', 'base_protection': 'verified-unprotected',
        'observation': {'started_at': started_at.isoformat(), 'finished_at': finished_at.isoformat()},
        'pr_url': args.pr, 'repository_id': repository_id, 'base': policy['base'], 'head': args.head,
        'policy_sha256': args.approved_policy_sha256,
        'checks': [{**item, 'run_id': run, 'run_attempt': attempt}
                   for item, (run, attempt) in zip(checks, attempts, strict=True)],
        'review': {'reviewer': review['reviewer'], 'verdict': review['verdict'],
                   'evidence_ref': review['evidence_ref'], 'sha256': args.verified_review_sha256},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--pr', required=True)
    parser.add_argument('--head', required=True)
    parser.add_argument('--named-checks', type=Path, required=True)
    parser.add_argument('--approved-policy-sha256', required=True)
    parser.add_argument('--review', type=Path, required=True)
    parser.add_argument('--verified-review-sha256', required=True)
    cancelled = False

    # A signal must not interrupt child ownership registration or cleanup.
    def cancel(_signum, _frame):
        nonlocal cancelled
        cancelled = True

    def check_cancelled():
        if cancelled:
            raise Cancelled

    previous = signal.signal(signal.SIGTERM, cancel)
    try:
        output = json.dumps(receipt(parser.parse_args(), check_cancelled))
        check_cancelled()
        print(output)
        return 0
    except Cancelled:
        print('delivery-receipt: cancelled', file=sys.stderr)
        return 128 + signal.SIGTERM
    except Refused as error:
        print(f'delivery-receipt: {error}', file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError):
        print('delivery-receipt: evidence is malformed', file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    sys.exit(main())

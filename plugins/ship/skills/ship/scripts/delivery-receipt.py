#!/usr/bin/env python3
"""Record an advisory observation of named CI and independently checked review."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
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


def process_start(process):
    fields = Path(f'/proc/{process.pid}/stat').read_text().rsplit(')', 1)[1].split()
    require(tuple(map(int, fields[1:4])) == (os.getpid(), process.pid, process.pid),
            'receipt cannot verify subprocess ownership')
    return fields[19]


def stop_child(process, boot, start):
    # Keep the direct child waitable so its PID anchors any verified group.
    if process.returncode is not None:
        return
    lost_group = False
    for signum in (signal.SIGTERM, signal.SIGKILL):
        try:
            exited = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            raise Refused('receipt cannot verify direct-child ownership') from None
        group = False
        if start is not None and not lost_group:
            try:
                group = BOOT_ID.read_text() == boot and process_start(process) == start
            except (Refused, OSError, ValueError, IndexError):
                pass
            lost_group = not group
        if not group and exited is not None:
            break
        try:
            if group:
                os.killpg(process.pid, signum)
            else:
                os.kill(process.pid, signum)
        except ProcessLookupError:
            break
        except OSError:
            raise Refused('receipt could not stop subprocess') from None
        if signum == signal.SIGTERM:
            time.sleep(5)
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        raise Refused('receipt could not reap subprocess') from None
    if lost_group:
        raise Refused('receipt could only verify and clean up the direct child')


def read_command(argv, reason, timeout):
    cancelled = False

    def cancel(_signum, _frame):
        nonlocal cancelled
        cancelled = True

    try:
        boot = BOOT_ID.read_text()
    except OSError:
        raise Refused('receipt requires Linux process information') from None
    # Defer SIGTERM until Popen returns and the child has an ownership record.
    previous = signal.signal(signal.SIGTERM, cancel)
    try:
        try:
            process = subprocess.Popen(argv, env={**os.environ, 'GH_HOST': 'github.com', 'GH_PROMPT_DISABLED': '1'},
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=True)
        except OSError:
            if cancelled:
                raise Cancelled from None
            raise Refused(reason) from None
        start = None
        try:
            try:
                start = process_start(process)
            except (OSError, ValueError, IndexError):
                raise Refused('receipt cannot verify subprocess ownership') from None
            # Poll cancellation without interrupting subprocess while it reaps the child.
            deadline = time.monotonic() + timeout
            while not cancelled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                try:
                    output, errors = process.communicate(timeout=min(remaining, 0.25))
                except subprocess.TimeoutExpired:
                    continue
                break
            if cancelled:
                raise Cancelled
        except BaseException as error:
            stop_child(process, boot, start)
            if cancelled:
                raise Cancelled from None
            if isinstance(error, subprocess.TimeoutExpired):
                raise Refused('receipt observation timed out') from None
            raise
        finally:
            process.stdout.close()
            process.stderr.close()
    finally:
        signal.signal(signal.SIGTERM, previous)
    if cancelled:
        raise Cancelled
    require(process.returncode == 0 and not errors, reason)
    try:
        return output.decode('utf-8')
    except UnicodeError:
        raise Refused(reason) from None


def named_attempts(args, policy_path, count):
    checker = Path(__file__).resolve().with_name('named-checks.py')
    output = read_command([
        sys.executable, '-I', str(checker), args.pr, '0', '0',
        '--named-checks', str(policy_path), '--approved-policy-sha256', args.approved_policy_sha256,
    ], 'named checker did not confirm success', timeout=60)
    terminal = re.fullmatch(
        r'named-checks: success head=([0-9a-f]{40}) policy_sha256=([0-9a-f]{64})'
        r'((?: run=[1-9][0-9]* attempt=[1-9][0-9]*)+)\n', output)
    require(terminal and terminal[1] == args.head and terminal[2] == args.approved_policy_sha256,
            'named checker result does not match the expected head and policy')
    # The named checker writes one pair for each policy entry, in policy order.
    pairs = re.findall(r' run=([1-9][0-9]*) attempt=([1-9][0-9]*)', terminal[3])
    require(len(pairs) == count, 'named checker result does not match the policy check count')
    return [(int(run), int(attempt)) for run, attempt in pairs]


def receipt(args):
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
    ], reason, timeout=10), object_pairs_hook=unique_object)
    require(current['html_url'] == args.pr and type(current['number']) is int and current['number'] == policy['pr']
            and current['head']['sha'] == args.head and current['base']['ref'] == policy['base']
            and type(current['base']['repo']['id']) is int and current['base']['repo']['id'] == repository_id,
            reason)
    attempts = named_attempts(args, policy_path, len(checks))
    finished_at = datetime.now(timezone.utc)
    require(finished_at >= started_at, 'receipt clock moved backwards')
    workflow_attempts = {}
    for item, attempt in zip(checks, attempts, strict=True):
        require(workflow_attempts.setdefault(item['workflow_id'], attempt) == attempt,
                'named checker reported different attempts for one workflow')
    return {
        'schema_version': 1, 'kind': 'advisory-delivery-receipt',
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
    try:
        output = receipt(parser.parse_args())
    except Cancelled:
        print('delivery-receipt: cancelled', file=sys.stderr)
        return 128 + signal.SIGTERM
    except Refused as error:
        print(f'delivery-receipt: {error}', file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError):
        print('delivery-receipt: evidence is malformed', file=sys.stderr)
        return 1
    print(json.dumps(output))
    return 0


if __name__ == '__main__':
    sys.exit(main())

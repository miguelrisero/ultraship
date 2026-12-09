#!/usr/bin/env python3
"""Merge one pull request to a busy main through one host merge lock per repository.

Usage: python3 merge_lock.py <PR number> --repo <owner/repo> [-- <extra gh pr merge flags, e.g. --admin>]

When main requires green checks on an up-to-date branch, each merge makes the running final CI run of the next PR
stale. Every merge on this host therefore waits for the lock, brings its PR up to date, waits for green CI at the
head and merges with `--match-head-commit`. The host config names the repositories and their required checks:
`${SHIP_MERGE_LOCK_CONFIG:-${XDG_STATE_HOME:-$HOME/.local/state}/ship/merge-lock}`, one line per repository,
`<owner>/<repo> [required-check-name ...]`, with blank lines and `#` comments allowed.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

PR_STATE = Path(__file__).resolve().parents[1] / 'skills/ship/scripts/pr_state.py'
POLL = 60  # seconds between CI reads and between lock-wait lines
JITTER = 300  # the random part of gh-wait's rate-limit pause (`% 301` in gh-wait's limit_pause)
GH_WAIT = Path(__file__).resolve().parents[1] / 'skills/ship/scripts/gh-wait'
CI_LIMIT = 75 * 60
RETRIES = 3  # times the run updates the branch again when the base moves during CI
RATE_LIMIT_WAITS = 2  # GitHub API rate-limit windows one gh call waits out before the run stops


class Stop(Exception):
    """Ends the run with one plain line that says why."""


class RateLimited(Stop):
    """GitHub refused a gh call on its API rate limit."""


RATE_LIMIT = re.compile(r'(?:secondary|API) rate limit', re.I)


def state_dir():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'ship'


def config():
    """Return {owner/repo in lower case: [required check names]} from the host config; {} without the file."""
    path = Path(os.environ.get('SHIP_MERGE_LOCK_CONFIG') or state_dir() / 'merge-lock')
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    repos = {}
    for number, line in enumerate(lines, 1):
        try:
            words = shlex.split(line, comments=True)
        except ValueError as error:
            raise ValueError(f'{path} line {number}: {error}') from None
        if words:
            repos[words[0].casefold()] = words[1:]
    return repos


def rate_limit_reset():
    """Seconds to wait for the GitHub API, by gh-wait's one rate-limit rule: the reset of a spent budget, or 60 seconds
    for a secondary limit, plus a random 0-300 seconds, so lock holders released by one reset call apart."""
    try:
        return int(subprocess.run(['bash', str(GH_WAIT), 'limit'], capture_output=True, text=True,
                                  timeout=90).stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return 60


def wait_for_rate_limit(pause=None):
    pause = rate_limit_reset() if pause is None else pause
    print(f'the GitHub API rate limit is reached; waiting {int(pause // 60)} min for its reset', flush=True)
    time.sleep(pause)
    return pause


def gh(*args, retry=True):
    """Run one gh command with an argv list and return its stdout; the tests replace this function.

    A rate-limit refusal waits for the reset and runs the command again: every session on the host shares the
    owner's API budget, and the run keeps its lock while it waits. `retry=False` raises RateLimited at once.
    """
    for waited in range(RATE_LIMIT_WAITS + 1):
        try:
            result = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Stop(f'gh {" ".join(args[:2])} could not run: {error}') from None
        if not result.returncode:
            return result.stdout
        lines = (result.stderr or result.stdout).strip().splitlines()
        reason = lines[-1] if lines else f'exit {result.returncode}'
        if not RATE_LIMIT.search(result.stderr or ''):
            raise Stop(f'gh {" ".join(args[:2])} failed: {reason}')
        if not retry or waited == RATE_LIMIT_WAITS:
            raise RateLimited(f'gh {" ".join(args[:2])} failed: {reason}')
        wait_for_rate_limit()
    raise AssertionError('unreachable')


def snapshot(repo, number):
    """Read the PR and its checks live through pr_state.py; None after a temporary error. The tests replace it."""
    env = {**os.environ, 'PR_STATE_SOURCE': 'github'}
    try:
        done = subprocess.run([sys.executable, str(PR_STATE), 'snapshot', f'https://github.com/{repo}/pull/{number}'],
                              capture_output=True, text=True, timeout=120, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode == 75:
        return None
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise Stop(lines[0] if lines else f'pr_state.py exited {done.returncode}')
    return json.loads(done.stdout)


def read(repo, number):
    pr = snapshot(repo, number)
    if pr is None:
        raise Stop(f'the read of {repo}#{number} failed for a temporary reason; run merge_lock.py again')
    return pr


def lock_path(repo):
    folder = Path(os.environ.get('SHIP_MERGE_LOCK_DIR') or state_dir() / 'merge-lock.d')
    return folder / (repo.casefold().replace('/', '_') + '.lock')


@contextlib.contextmanager
def host_lock(repo, number):
    """Hold the exclusive lock of the repository; the OS drops it when this process ends, also after a crash."""
    path = lock_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = Path(f'{path}.holder')
    with open(path, 'a') as handle:
        started, report = time.monotonic(), 0
        while True:  # bound: waits for the holder, which ends after its CI and rate-limit waits, or dies
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                waited = time.monotonic() - started
                if waited >= report:
                    try:
                        who = json.loads(holder.read_text())
                        who = f"PR {who['pr']} (pid {who['pid']}, since {who['started']})"
                    except (OSError, ValueError, KeyError, TypeError):
                        who = 'an unknown run'
                    print(f'waiting {int(waited // 60)} min for the merge lock {path}; held by {who}', flush=True)
                    report += POLL
                time.sleep(1)
        now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        holder.write_text(json.dumps({'pr': number, 'repo': repo, 'pid': os.getpid(), 'started': now}))
        yield


# Every read and write here uses GraphQL: its budget is apart from REST, which other host tools spend.
COMPARE = ('query($owner: String!, $name: String!, $base: String!, $head: String!) '
           '{ repository(owner: $owner, name: $name) { ref(qualifiedName: $base) { compare(headRef: $head) '
           '{ behindBy } } } }')
PULL_REQUEST_ID = ('query($owner: String!, $name: String!, $number: Int!) '
                   '{ repository(owner: $owner, name: $name) { pullRequest(number: $number) { id } } }')
UPDATE_BRANCH = ('mutation($id: ID!) { updatePullRequestBranch(input: {pullRequestId: $id, updateMethod: MERGE}) '
                 '{ pullRequest { headRefOid } } }')


def graphql(query, **fields):
    """Run one GraphQL call and return its data; an integer field goes as a number."""
    args = ['api', 'graphql', '-f', f'query={query}']
    for key, value in fields.items():
        args += ['-F' if isinstance(value, int) else '-f', f'{key}={value}']
    return json.loads(gh(*args))['data']


def behind(repo, base, head):
    owner, name = repo.split('/')
    ref = graphql(COMPARE, owner=owner, name=name, base=f'refs/heads/{base}', head=head)['repository']['ref']
    if ref is None:
        raise Stop(f'{repo} has no branch {base}')
    return int(ref['compare']['behindBy'])


def update_branch(repo, number, head):
    """Merge the base into the PR on GitHub and return the new head."""
    owner, name = repo.split('/')
    try:
        pull_request = graphql(PULL_REQUEST_ID, owner=owner, name=name, number=int(number))['repository']
        # shortcut: no expectedHeadOid, whose documented meaning is unclear; the CI wait and
        # --match-head-commit still stop a head that moves after the update.
        graphql(UPDATE_BRANCH, id=pull_request['pullRequest']['id'])
    except Stop as error:
        if 'conflict' in str(error).lower():
            raise Stop(f'{repo}#{number} conflicts with its base; merge the base into the branch, push, '
                       'and run merge_lock.py again') from None
        raise
    for _ in range(30):  # bound: GitHub applies the update within seconds; stop after 5 minutes
        time.sleep(10)
        new = (snapshot(repo, number) or {}).get('headRefOid', head)
        if new != head:
            print(f'updated {repo}#{number} to {new}', flush=True)
            return new
    raise Stop(f'GitHub accepted the update of {repo}#{number}, but its head stayed {head} for 5 minutes')


def prepare(repo, number):
    """Make the PR open, ready and up to date with its base; return the base name and head SHA."""
    pr = read(repo, number)
    if pr['state'] != 'OPEN':
        raise Stop(f'{repo}#{number} is {pr["state"].lower()}, not open')
    if pr['isDraft']:
        raise Stop(f'{repo}#{number} is a draft; a draft stays unmerged. Mark it ready when it may merge, '
                   'then run merge_lock.py again')
    head = pr['headRefOid']
    if behind(repo, pr['baseRefName'], head):
        head = update_branch(repo, number, head)
    return pr['baseRefName'], head


def pr_state_after_limit(repo, number):
    """The PR state, read up to 5 times a minute apart; None when no read succeeds."""
    for attempt in range(5):  # bound: 5 reads
        pr = snapshot(repo, number)
        if pr is not None:
            return pr['state']
        if attempt < 4:
            time.sleep(POLL)
    return None


def wait_ci(repo, number, head, required):
    """Return when every check at the head passed and every required check exists; raise on a failure."""
    deadline, missing, waits = time.monotonic() + CI_LIMIT, required, 0
    while True:  # bound: the 75-minute deadline below, moved only by at most RATE_LIMIT_WAITS reset waits
        pr = snapshot(repo, number)
        if pr is None:
            # pr_state.py reports a rate limit as a temporary error; a reset wait does not count as CI time.
            pause = rate_limit_reset()
            if pause > POLL + JITTER:  # a shorter pause is a secondary limit or a reset within the jitter
                if waits == RATE_LIMIT_WAITS:
                    raise Stop(f'the GitHub API rate limit stopped the CI read of {repo}#{number} '
                               f'{waits + 1} times; run merge_lock.py again')
                waits += 1
                deadline += wait_for_rate_limit(pause)
            print('retrying the CI read after a temporary error', flush=True)
        else:
            if pr['headRefOid'] != head:
                raise Stop(f'the head of {repo}#{number} moved from {head} to {pr["headRefOid"]} during CI')
            checks = pr['checks']
            failed = [f"{check['name']} ({(check['conclusion'] or check['status']).lower()})"
                      for check in checks if check['bucket'] in ('fail', 'cancel')]
            if failed:
                raise Stop(f'CI failed at {head}: {", ".join(failed)}')
            # A required check that has not started yet is absent, so a late workflow keeps the wait open.
            missing = [name for name in required if name not in {check['name'] for check in checks}]
            if checks and not missing and all(check['bucket'] in ('pass', 'skipping') for check in checks):
                return
        if time.monotonic() > deadline:
            raise Stop(f'CI at {head} did not finish within 75 minutes'
                       + (f'; missing required checks: {", ".join(missing)}' if missing else ''))
        time.sleep(POLL)


def merge(repo, number, extra, required):
    """Run the merge steps under the lock and return the merge commit SHA."""
    for _ in range(RETRIES + 1):
        base, head = prepare(repo, number)
        print(f'waiting for CI at {head}', flush=True)
        wait_ci(repo, number, head, required)
        merged = False
        while not behind(repo, base, head):  # bound: RATE_LIMIT_WAITS + 1 merge calls below
            for waited in range(RATE_LIMIT_WAITS + 1):
                try:
                    gh('pr', 'merge', number, '-R', repo, '--merge', '--match-head-commit', head, *extra, retry=False)
                    merged = True
                    break
                except RateLimited:
                    # gh pr merge makes several calls; the merge may have landed before a later one hit the limit.
                    # The state read uses the same budget, so it runs after the reset wait.
                    wait_for_rate_limit()
                    state = pr_state_after_limit(repo, number)
                    if state == 'MERGED':
                        merged = True
                        break
                    if state != 'OPEN' or waited == RATE_LIMIT_WAITS:
                        raise
                    # The base can move during the wait; CI at this head checked the old base only.
                    if behind(repo, base, head):
                        break
            break
        if merged:
            for _ in range(5):  # bound: GitHub sets the merge commit within seconds of the merge
                with contextlib.suppress(Stop):  # the merge succeeded; a failed read must not report a failure
                    commit = (snapshot(repo, number) or {}).get('mergeCommitOid')
                    if commit:
                        return commit
                time.sleep(5)
            return 'with an unread merge commit; read it on the PR'
        print(f'{base} moved while CI ran or the merge waited; updating {repo}#{number} again', flush=True)
    raise Stop(f'{base} moved {RETRIES + 1} times while CI ran; run merge_lock.py again')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    split = argv.index('--') if '--' in argv else len(argv)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('pr', type=int, help='pull request number')
    parser.add_argument('--repo', required=True, help='owner/repo')
    args = parser.parse_args(argv[:split])
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', args.repo):
        parser.error('--repo needs the form owner/repo')
    try:
        required = config().get(args.repo.casefold(), [])
        if not required:
            # Without a named check, the first fast check to pass at a new head would end the CI wait.
            raise Stop(f'the merge lock config names no required check for {args.repo}; add the line '
                       f'`{args.repo} <check name> ...`')
        with host_lock(args.repo, args.pr):
            commit = merge(args.repo, str(args.pr), argv[split + 1:], required)
    except Exception as error:  # every failure ends with one plain line
        print(f'merge_lock: {error}' if isinstance(error, Stop) else f'merge_lock: {type(error).__name__}: {error}',
              file=sys.stderr, flush=True)
        return 1
    print(f'merged {args.pr} {commit}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())

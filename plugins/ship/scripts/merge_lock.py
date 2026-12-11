#!/usr/bin/env python3
"""Merge one pull request to a busy main through one host merge lock per repository.

Usage: python3 merge_lock.py <PR number> --repo <owner/repo> [-- <extra gh pr merge flags, e.g. --admin>]
       python3 merge_lock.py <PR number> --repo <owner/repo> --check-version [--head <SHA>]

When main requires green checks on an up-to-date branch, each merge makes the running final CI run of the next PR
stale. Every merge on this host therefore waits for green CI at its head outside the lock, then takes a ticket and
waits for its turn: runs take the lock in arrival order. On its turn a run reads the PR again and merges an up-to-date
green head with `--match-head-commit` at once; a PR behind its base is updated and keeps the turn through CI at the
new head. After each update the run prints `pr diff unchanged: yes|no (<source>)` and `main touched a PR file: yes|no
(<paths>)`, from git patch-id in a checkout of the repository in the cwd, else from GraphQL. A changed PR diff or a
touched PR file ends the turn unmerged and without a rejoin ticket, so the lane reviews the overlap and runs
merge_lock.py again. A run that reached the front and ends by a signal, or by a Stop that leaves its PR able to merge
soon, leaves its ticket as a rejoin ticket up to REJOIN after the PR's first such stop, and a new run of the same PR
adopts it, so a re-review keeps the PR's place. `<lock>.holder` names the run that holds the lock: that run removes it
on release, and a waiter reads a holder whose pid is gone as stale. The host config names the repositories and their
required checks:
`${SHIP_MERGE_LOCK_CONFIG:-${XDG_STATE_HOME:-$HOME/.local/state}/ship/merge-lock}`, one line per repository,
`<owner>/<repo> [required-check-name ...]`, with blank lines and `#` comments allowed.

Before each merge, every plugin the PR changes must carry a `plugin.json` and `marketplace.json` version above its base
branch's, so two PRs never ship the same plugin version. `--check-version` runs only that check: it prints the refusal
and exits 3, or prints `version check: pass`; the Ship hook runs it before a direct `gh pr merge`.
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
import signal
import subprocess
import sys
import threading
import time

PR_STATE = Path(__file__).resolve().parents[1] / 'skills/ship/scripts/pr_state.py'
POLL = 120  # seconds between CI reads and between lock-wait lines
JITTER = 300  # the random part of gh-wait's rate-limit pause (`% 301` in gh-wait's limit_pause)
LIMIT_FLOOR = 60  # the fixed part of gh-wait's rate-limit pause (its limit_pause default)
GH_WAIT = Path(__file__).resolve().parents[1] / 'skills/ship/scripts/gh-wait'
CI_LIMIT = 75 * 60
RETRIES = 3  # times the run updates the branch again when the base moves during CI
RATE_LIMIT_WAITS = 2  # GitHub API rate-limit windows one gh call waits out before the run stops
REJOIN = 20 * 60  # seconds a rejoin ticket keeps its place for a new run of its PR
TIME = '%Y-%m-%dT%H:%M:%SZ'


class Stop(Exception):
    """Ends the run with one plain line that says why."""


class Final(Stop):
    """Ends the run and the PR's turn, because the PR cannot merge soon: red CI, a conflict or a failed branch update,
    an update that needs a review of its overlap, a closed or merged PR, a version refusal, a merge refusal, or CI past
    CI_LIMIT."""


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
    owner's API budget, and the run keeps any lock or ticket it holds while it waits. `retry=False` raises RateLimited at
    once.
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


def utc_now(later=0):
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=later)).strftime(TIME)


def rejoin_until(text):
    """The UTC time up to which a ticket body keeps its place for a new run of its PR; None after it or without one.
    A time beyond REJOIN from now, as after a clock step back, counts as none, so no ticket holds a turn longer."""
    try:
        until = json.loads(text)['rejoin_until']
        datetime.datetime.strptime(until, TIME)
    except (ValueError, KeyError, TypeError):
        return None
    return until if utc_now() < until <= utc_now(REJOIN) else None


def queue(lock):
    """The tickets of the runs that wait for the lock or hold it, oldest first. Each run holds a file lock on its own
    ticket while it lives; the OS drops that lock when the run ends, also for a killed run that is not reaped yet.
    A ticket whose lock is free is removed, unless it is a rejoin ticket before its rejoin_until."""
    live = []
    for ticket in sorted(lock.parent.glob(f'{lock.name}.*.ticket')):
        try:
            with open(ticket, errors='replace') as handle:  # bytes that are not UTF-8 make an unreadable body
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if rejoin_until(handle.read()):
                    live.append(ticket)
                else:
                    ticket.unlink(missing_ok=True)
        except BlockingIOError:
            live.append(ticket)
        except FileNotFoundError:
            pass  # its run removed it after the listing
    return live


def adopt(tickets, number):
    """Return (ticket, its open file with the ticket lock held, its body) for a free rejoin ticket of the PR."""
    for ticket in tickets:
        try:
            mine = open(ticket, 'r+', errors='replace')
        except OSError:
            continue
        try:
            # A lock that a queue() read holds for a moment fails here; the next poll of the wait tries again.
            fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
            text = mine.read()
            # The same file still has the name: a queue() read removes an expired ticket before this lock.
            body = rejoin_until(text) and json.loads(text)
            if body and body['pr'] == number and body['turn_until'] == body['rejoin_until'] and \
                    os.path.samestat(os.fstat(mine.fileno()), os.stat(ticket)):
                return ticket, mine, body
        except (OSError, KeyError):
            pass
        mine.close()
    return None


def rewrite(handle, body):
    handle.seek(0)
    handle.truncate()
    handle.write(json.dumps(body))
    handle.flush()


def alive(pid):
    """False only when no process has the pid; a process of another user counts as alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def describe(path, live=False):
    """Name the run of a ticket or of .holder; None when the file is unreadable or, with live, when its pid is gone."""
    try:
        run = json.loads(path.read_text())
        if live and not alive(run['pid']):
            return None
        if 'rejoin_until' in run:
            return f"PR {run['pr']} re-reviewing, holds its turn until {run['rejoin_until']}"
        return f"PR {run['pr']} (pid {run['pid']}, since {run['started']})"
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def unlocked(handle):
    """True when no run holds the lock of the open file; the check holds a shared lock for a moment."""
    try:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    fcntl.flock(handle, fcntl.LOCK_UN)
    return True


def stop_on_signal(signum, frame):
    raise SystemExit(128 + signum)  # the finally blocks end the ticket; the OS drops the lock


@contextlib.contextmanager
def host_lock(repo, number):
    """Hold the exclusive lock of the repository in arrival order; the OS drops it when this process ends, also after
    a crash. Each waiter holds a file lock on a ticket whose name sorts by arrival, and takes the lock only when no
    older ticket remains. A run that reached the front and ends by a signal, an interrupt, or a Stop other than Final
    leaves a rejoin ticket; a waiter adopts the rejoin ticket of its own PR ahead of it, with its place. The PR's first
    such stop sets turn_until, which every adopter keeps: its reruns get one absence window of REJOIN in total."""
    path = lock_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = Path(f'{path}.holder')
    ticket = Path(f'{path}.{time.time_ns():020d}-{os.getpid()}.ticket')
    draft = Path(f'{ticket}.tmp')
    # Python runs signal handlers in the main thread only; a signal that the caller ignores (nohup) stays ignored.
    main = threading.current_thread() is threading.main_thread()
    previous = {signum: signal.signal(signum, stop_on_signal) for signum in (signal.SIGTERM, signal.SIGHUP)
                if main and signal.getsignal(signum) != signal.SIG_IGN}
    try:
        with contextlib.ExitStack() as tickets, open(path, 'a') as handle:
            mine = tickets.enter_context(open(draft, 'w'))
            fcntl.flock(mine, fcntl.LOCK_EX)
            run = {'pr': number, 'repo': repo, 'pid': os.getpid(), 'started': utc_now()}
            rewrite(mine, run)
            draft.rename(ticket)  # the ticket appears with its lock held, so no reader takes it for a gone run
            front = rejoin = False
            mark = None
            try:
                started, report = time.monotonic(), 0
                while True:  # bound: each older ticket leaves when its run ends, or a rejoin ticket after REJOIN
                    ahead = [other for other in queue(path) if other.name < ticket.name]
                    adopted = adopt(ahead, number)
                    if adopted:  # a run never waits behind its own PR
                        ticket.unlink(missing_ok=True)  # before the close frees the ticket lock
                        mine.close()
                        ticket, mine, body = adopted
                        tickets.enter_context(mine)
                        run['turn_until'] = body['turn_until']
                        rewrite(mine, run)  # the adopted name keeps its arrival place; the body drops rejoin_until
                        continue
                    if not ahead:
                        front = True
                        with contextlib.suppress(BlockingIOError):
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                    waited = time.monotonic() - started
                    if waited >= report:
                        # .holder names the run that holds the lock; while the lock is free, the turn is ahead[0]'s.
                        source = ahead[0] if ahead and unlocked(handle) else holder
                        who = describe(source, live=source is holder) or 'an unknown run'
                        print(f'waiting {int(waited // 60)} min for the merge lock {path}; held by {who}; '
                              f'queue position {len(ahead) + 1}', flush=True)
                        report += POLL
                    time.sleep(1)
                mark = json.dumps({'pr': number, 'repo': repo, 'pid': os.getpid(), 'started': utc_now()})
                holder.write_text(mark)
                yield
            except BaseException as error:
                # A lane stops a run by a signal to re-review; a Final Stop leaves a PR that cannot merge soon.
                # The PR's first such stop opens its one absence window; adopters keep that turn_until.
                rejoin = front and isinstance(error, (SystemExit, KeyboardInterrupt, Stop)) and \
                    not isinstance(error, Final) and utc_now() < run.setdefault('turn_until', utc_now(REJOIN))
                raise
            finally:
                with contextlib.suppress(OSError):
                    if mark and holder.read_text() == mark:  # it still names this run, not one that wrote it since
                        holder.unlink()
                if rejoin:
                    rewrite(mine, {**run, 'rejoin_until': run['turn_until']})  # the close frees it for an adopter
                else:
                    ticket.unlink(missing_ok=True)  # before the close frees the ticket lock
    finally:
        draft.unlink(missing_ok=True)
        for signum, handler in previous.items():
            signal.signal(signum, handler)


# Every read and write here uses GraphQL: its budget is apart from REST, which other host tools spend.
COMPARE = ('query($owner: String!, $name: String!, $base: String!, $head: String!) '
           '{ repository(owner: $owner, name: $name) { ref(qualifiedName: $base) { compare(headRef: $head) '
           '{ behindBy } } } }')
PULL_REQUEST_ID = ('query($owner: String!, $name: String!, $number: Int!) '
                   '{ repository(owner: $owner, name: $name) { pullRequest(number: $number) { id } } }')
UPDATE_BRANCH = ('mutation($id: ID!) { updatePullRequestBranch(input: {pullRequestId: $id, updateMethod: MERGE}) '
                 '{ pullRequest { headRefOid } } }')


PR_FILES = ('query($owner: String!, $name: String!, $number: Int!, $after: String) '
            '{ repository(owner: $owner, name: $name) { pullRequest(number: $number) { baseRefName '
            'baseRef { target { oid } } headRefOid files(first: 100, after: $after) '
            '{ nodes { path changeType additions deletions } pageInfo { hasNextPage endCursor } } } } }')


def graphql(query, retry=True, **fields):
    """Run one GraphQL call and return its data; an integer field goes as a number."""
    args = ['api', 'graphql', '-f', f'query={query}']
    for key, value in fields.items():
        args += ['-F' if isinstance(value, int) else '-f', f'{key}={value}']
    return json.loads(gh(*args, retry=retry))['data']


def pr_files(repo, number, retry=True):
    """Read the PR's base, its head and its changed files, one page per 100 files."""
    owner, name = repo.split('/')
    nodes, after = [], None
    while True:  # bound: one page per 100 changed files
        pr = graphql(PR_FILES, retry, owner=owner, name=name, number=int(number),
                     **({} if after is None else {'after': after}))['repository']['pullRequest']
        nodes += pr['files']['nodes']
        if not pr['files']['pageInfo']['hasNextPage']:
            return {**pr, 'files': nodes}
        after = pr['files']['pageInfo']['endCursor']


def blob_fields(repo, expressions, field, retry=True):
    """Read one field of the blob that each `<revision>:<path>` expression names, in one GraphQL call."""
    owner, name = repo.split('/')
    query = ('query($owner: String!, $name: String!, ' + ', '.join(f'${key}: String!' for key in expressions)
             + ') { repository(owner: $owner, name: $name) { '
             + ' '.join(f'{key}: object(expression: ${key}) {{ ... on Blob {{ {field} }} }}' for key in expressions)
             + ' } }')
    return graphql(query, retry, owner=owner, name=name, **expressions)['repository']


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
            raise Final(f'{repo}#{number} conflicts with its base; merge the base into the branch, push, '
                        'and run merge_lock.py again') from None
        raise Final(str(error)) from None  # a failed branch update ends the turn
    for _ in range(30):  # bound: GitHub applies the update within seconds; stop after 5 minutes
        time.sleep(10)
        new = (snapshot(repo, number) or {}).get('headRefOid', head)
        if new != head:
            print(f'updated {repo}#{number} to {new}', flush=True)
            return new
    raise Final(f'GitHub accepted the update of {repo}#{number}, but its head stayed {head} for 5 minutes')


def pr_diff(repo, number, head):
    """Read the PR at head from GraphQL: the live tip of its base branch, its files with their change type, and their
    line counts. baseRefOid can stay at an old base after a push, so the tip comes from the base branch itself."""
    pr = pr_files(repo, number)
    if pr['headRefOid'] != head:
        raise Stop(f'GitHub reads {repo}#{number} at {pr["headRefOid"]}, not at {head}; run merge_lock.py again')
    return {'base': pr['baseRef']['target']['oid'], 'files': {node['path']: node['changeType'] for node in pr['files']},
            'lines': {node['path']: [node['additions'], node['deletions']] for node in pr['files']}}  # JSON keeps lists


def git(*args, stdin=None):
    """Run one git command in the cwd and return its stdout; raise on a failure."""
    return subprocess.run(['git', *args], input=stdin, capture_output=True, text=True, timeout=300,
                          check=True).stdout


def local_check(repo, old_base, old, new_base, new):
    """Compare an update in a checkout of the repository in the cwd, which fetches the commits it lacks. Each base is a
    base branch tip, and each diff starts at the merge base of that tip and its head. Return (the git patch-ids of the
    PR's own changed lines match, the PR's paths before and after the update, the paths main changed between the old
    and the new merge base); None when the cwd is no checkout of the repository or git fails. Both path lists name
    each side of a rename, so a PR file that main changed under its old name still counts."""

    def names(*revisions):
        return set(git('diff', '-z', '--no-renames', '--name-only', *revisions).split('\0')) - {''}
    try:
        remote = next(line.split()[0] for line in git('remote', '-v').splitlines()
                      if re.search(rf'github\.com[:/]{re.escape(repo)}(?:\.git)?\s', line, re.I))
        missing = [oid for oid in (old_base, old, new_base, new) if subprocess.run(
            ['git', 'cat-file', '-e', f'{oid}^{{commit}}'], capture_output=True, timeout=60).returncode]
        if missing:
            git('fetch', '--quiet', '--no-tags', remote, *missing)
        forks, ids, paths = [], [], set()
        for base, head in ((old_base, old), (new_base, new)):
            forks.append(git('merge-base', base, head).strip())
            diff = git('diff', '--no-color', '--no-ext-diff', '-U0', f'{base}...{head}').splitlines(True)
            # A rename's similarity changes when main edits the old file, though no PR line changes.
            diff = ''.join(line for line in diff if not line.startswith(('similarity index ', 'dissimilarity index ')))
            ids.append(git('patch-id', '--stable', stdin=diff).partition(' ')[0])
            paths |= names(f'{base}...{head}')
        return ids[0] == ids[1], paths, names(*forks)
    except (OSError, subprocess.SubprocessError, StopIteration):
        return None


def changed_blobs(repo, old, new, paths):
    """The paths whose blob differs between two commits, read through GraphQL; a missing file reads as none."""
    changed = []
    for start in range(0, len(paths), 100):  # bound: one call per 100 paths
        chunk = paths[start:start + 100]
        expressions = {f'{side}{index}': f'{oid}:{path}' for index, path in enumerate(chunk)
                       for side, oid in (('o', old), ('n', new))}
        found = blob_fields(repo, expressions, 'oid')
        changed += [path for index, path in enumerate(chunk) if found.get(f'o{index}') != found.get(f'n{index}')]
    return changed


def pending_path(repo, number):
    """The file that keeps the state before an update of the PR until its check ends; it outlives every ticket."""
    return Path(f'{lock_path(repo)}.{repo.casefold().replace("/", "_")}.{number}.pending')


def write_pending(path, state):
    """Write the state before an update as a new file of mode 0600 and rename it into place."""
    draft = Path(f'{path}.{os.getpid()}.tmp')
    draft.unlink(missing_ok=True)
    with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
        json.dump(state, handle)
    os.replace(draft, path)


def read_pending(repo, number, path):
    """The state before an update whose check has not ended, or None. A corrupt file, a link, or a file of another
    user counts as a failed check: it is removed and ends the turn."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as handle:
            if os.fstat(handle.fileno()).st_uid != os.getuid():
                raise ValueError('another user owns it')
            state = json.load(handle)
        if isinstance(state, dict) and isinstance(state.get('head'), str) and \
                all(isinstance(state.get(key), dict) for key in ('files', 'lines')):
            return state
        raise ValueError('it holds no update state')
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)  # the lane re-reviews the overlap, so its rerun must not stop again
        raise Final(f'{repo}#{number}: the unfinished update check {path} is unreadable ({error}); the turn ends '
                    'unmerged. Review the overlap of its last update: the main commits it brought plus the PR diff, '
                    'then run merge_lock.py again') from None


def check_update(repo, number, old, new, before, pending):
    """Print whether the update from old to new kept the PR diff and whether main touched a PR file. End the turn
    when either fails, because the PR's completion review saw neither change. Remove the pending file on either end;
    a signal during the check keeps it for the next run of the PR."""
    paths = sorted(before['files'])
    try:
        after = pr_diff(repo, number, new)
        paths = sorted(before['files'].keys() | after['files'].keys())
        local = local_check(repo, before['base'], old, after['base'], new)
        if local:
            source, same = 'git patch-id', before['files'] == after['files'] and local[0]
            paths, main = sorted(local[1]), local[2]
        else:
            source = 'GraphQL additions and deletions'
            same = (before['files'], before['lines']) == (after['files'], after['lines'])
            # shortcut: a GraphQL compare lists no files, so this reads the PR files whose blob the update changed;
            # a main change that the PR already had changes no blob but changes the PR diff, which the line above reads.
            main = changed_blobs(repo, old, new, paths)
    except Exception as error:  # an update that the run cannot compare fails closed
        cause, touched = f'could not be compared ({error})', []
    else:
        touched = [path for path in paths if path in main]
        print(f'pr diff unchanged: {"yes" if same else "no"} ({source})', flush=True)
        print(f'main touched a PR file: {"yes (" + ", ".join(touched) + ")" if touched else "no"}', flush=True)
        if same and not touched:
            pending.unlink(missing_ok=True)
            return
        cause = ' and '.join(([] if same else ['changed the PR diff'])
                             + ([f'brought main changes to {", ".join(touched)}'] if touched else []))
    pending.unlink(missing_ok=True)  # the lane re-reviews the overlap, so its rerun must not stop again
    raise Final(f'{repo}#{number}: the update to {new} {cause}; the turn ends unmerged. Review the overlap: the main '
                f'commits that touched those files (git log -p {old}..{new} -- {shlex.join(touched or paths)}) plus '
                'the PR diff, then run merge_lock.py again')


def version_key(version):
    return tuple(map(int, version.split('.'))) if isinstance(version, str) and re.fullmatch(r'\d+(?:\.\d+)*',
                                                                                            version) else None


def version_denial(repo, number, head=None, retry=True):
    """Name a plugin the PR changes whose plugin.json or marketplace.json version is not above its base branch's."""
    pr = pr_files(repo, number, retry)
    # shortcut: GraphQL gives a renamed file's new path only, so a move out of plugins/<name>/ goes unseen;
    # read the REST file list for its previous_filename if such a move ships a stale version.
    plugins = {path.split('/')[1] for path in (node['path'] for node in pr['files'])
               if path.startswith('plugins/') and path.count('/') >= 2}
    if not plugins:
        return None
    head, base = head or pr['headRefOid'], pr['baseRefName']
    paths = {'.claude-plugin/marketplace.json': None,
             **{f'plugins/{plugin}/.claude-plugin/plugin.json': plugin for plugin in sorted(plugins)}}
    expressions = {}
    for index, path in enumerate(paths):
        expressions[f'h{index}'], expressions[f'b{index}'] = f'{head}:{path}', f'refs/heads/{base}:{path}'
    blobs = blob_fields(repo, expressions, 'text', retry)
    versions = []
    for index, (path, plugin) in enumerate(paths.items()):
        texts = [(blobs.get(f'{side}{index}') or {}).get('text') for side in 'hb']
        if None in texts:  # a new or deleted file has no version to compare
            continue
        try:
            new = json.loads(texts[0])
        except ValueError:
            new = None
        if not isinstance(new, dict):
            return f'{repo}#{number} {path} at the head is not a JSON object: fix the file'
        try:
            old = json.loads(texts[1])
        except ValueError:
            old = None
        if not isinstance(old, dict):  # a broken base file has no version to compare
            continue
        if plugin is not None:
            versions.append((f'{plugin} plugin.json', new.get('version'), old.get('version')))
            continue
        new, old = ({entry.get('name'): entry.get('version') for entry in value.get('plugins', [])
                     if isinstance(entry, dict)} for value in (new, old))
        versions += [(f'{plugin} marketplace.json', new[plugin], old[plugin])
                     for plugin in sorted(plugins) if plugin in new and plugin in old]
    for label, new, old in versions:
        if old is None:  # the base names no version, as for a new plugin
            continue
        new_key, old_key = version_key(new), version_key(old)
        if new_key <= old_key if new_key and old_key else new == old or new is None:
            return f'{repo}#{number} {label}: version {new} is not above {base}\'s {old}: merge {base} and bump again'
    return None


def ready(repo, number):
    """Read the PR and return the read; refuse a closed PR, a draft, or a plugin version not above the base's."""
    pr = read(repo, number)
    if pr['state'] != 'OPEN':
        raise Final(f'{repo}#{number} is {pr["state"].lower()}, not open')
    if pr['isDraft']:
        raise Stop(f'{repo}#{number} is a draft; a draft stays unmerged. Mark it ready when it may merge, '
                   'then run merge_lock.py again')
    # Each read checks the base again, so a version that main took during a wait stops the merge here.
    reason = version_denial(repo, number, pr['headRefOid'])
    if reason:
        raise Final(reason)
    return pr


def pr_state_after_limit(repo, number):
    """The PR state, read up to 5 times POLL seconds apart; None when no read succeeds."""
    for attempt in range(5):  # bound: 5 reads
        pr = snapshot(repo, number)
        if pr is not None:
            return pr['state']
        if attempt < 4:
            time.sleep(POLL)
    return None


def ci_state(pr, head, required):
    """Return (green, missing required check names) for the checks of a read at the head; raise on a failed check.
    Green means every check passed and every required check exists."""
    checks = pr['checks']
    failed = [f"{check['name']} ({(check['conclusion'] or check['status']).lower()})"
              for check in checks if check['bucket'] in ('fail', 'cancel')]
    if failed:
        raise Final(f'CI failed at {head}: {", ".join(failed)}')
    # A required check that has not started yet is absent, so a late workflow keeps the wait open.
    missing = [name for name in required if name not in {check['name'] for check in checks}]
    return bool(checks) and not missing and all(check['bucket'] in ('pass', 'skipping') for check in checks), missing


def wait_ci(repo, number, head, required):
    """Return when every check at the head passed and every required check exists; raise on a failure."""
    deadline, missing, waits = time.monotonic() + CI_LIMIT, required, 0
    while True:  # bound: the 75-minute deadline below, moved only by at most RATE_LIMIT_WAITS reset waits
        pr = snapshot(repo, number)
        if pr is None:
            # pr_state.py reports a rate limit as a temporary error; a reset wait does not count as CI time.
            pause = rate_limit_reset()
            if pause > LIMIT_FLOOR + JITTER:  # a shorter pause is a secondary limit or a reset within the jitter
                if waits == RATE_LIMIT_WAITS:
                    raise Stop(f'the GitHub API rate limit stopped the CI read of {repo}#{number} '
                               f'{waits + 1} times; run merge_lock.py again')
                waits += 1
                deadline += wait_for_rate_limit(pause)
            print('retrying the CI read after a temporary error', flush=True)
        else:
            if pr['headRefOid'] != head:
                raise Stop(f'the head of {repo}#{number} moved from {head} to {pr["headRefOid"]} during CI')
            green, missing = ci_state(pr, head, required)
            if green:
                return
        if time.monotonic() > deadline:
            raise Final(f'CI at {head} did not finish within 75 minutes'
                        + (f'; missing required checks: {", ".join(missing)}' if missing else ''))
        time.sleep(POLL)


def merge(repo, number, extra, required):
    """Run the merge steps on the run's turn and return the merge commit SHA."""
    pending = pending_path(repo, number)
    state = read_pending(repo, number, pending)
    if state:  # an earlier run updated the PR and stopped before its check; the PR looks up to date now
        check_update(repo, number, state['head'], read(repo, number)['headRefOid'], state, pending)
    for _ in range(RETRIES + 1):
        pr = ready(repo, number)
        base, head = pr['baseRefName'], pr['headRefOid']
        if behind(repo, base, head):
            # The run keeps its turn through this CI wait: a merge before it would make the PR behind again.
            before = pr_diff(repo, number, head)
            write_pending(pending, {'head': head, **before})
            new = update_branch(repo, number, head)
            check_update(repo, number, head, new, before, pending)
            head = new
            print(f'waiting for CI at {head}', flush=True)
            wait_ci(repo, number, head, required)
        elif not ci_state(pr, head, required)[0]:
            raise Stop(f'CI at {head} is not green on the turn of {repo}#{number}; run merge_lock.py again')
        merged = False
        while not behind(repo, base, head):  # bound: RATE_LIMIT_WAITS + 1 merge calls below
            # The base can take this version after the turn read; read it again right before the merge.
            reason = version_denial(repo, number, head)
            if reason:
                raise Final(reason)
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
                    if state == 'CLOSED':
                        raise Final(f'{repo}#{number} is closed, not open') from None
                    if state != 'OPEN' or waited == RATE_LIMIT_WAITS:
                        raise
                    # The base can move during the wait; CI at this head checked the old base only.
                    if behind(repo, base, head):
                        break
                except Stop as error:  # GitHub refused the merge for a cause other than a rate limit
                    raise Final(str(error)) from None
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
    parser.add_argument('--check-version', action='store_true', help='run only the plugin version check')
    parser.add_argument('--head', help='the head SHA the version check reads; default: the PR head')
    args = parser.parse_args(argv[:split])
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', args.repo):
        parser.error('--repo needs the form owner/repo')
    if args.head is not None and not (args.check_version and re.fullmatch(r'[0-9a-f]{7,64}', args.head)):
        parser.error('--head needs --check-version and a hexadecimal SHA')
    if args.check_version:
        try:
            reason = version_denial(args.repo, args.pr, args.head, retry=False)
        except Exception as error:  # every failure ends with one plain line
            print(f'merge_lock: {error}' if isinstance(error, Stop) else f'merge_lock: {type(error).__name__}: {error}',
                  file=sys.stderr, flush=True)
            return 1
        print(reason or 'version check: pass', flush=True)
        return 3 if reason else 0
    try:
        required = config().get(args.repo.casefold(), [])
        if not required:
            # Without a named check, the first fast check to pass at a new head would end the CI wait.
            raise Stop(f'the merge lock config names no required check for {args.repo}; add the line '
                       f'`{args.repo} <check name> ...`')
        # A PR joins the queue only when green, so a red or pending PR never holds the lock or a turn.
        head = ready(args.repo, str(args.pr))['headRefOid']
        print(f'waiting for CI at {head}', flush=True)
        wait_ci(args.repo, str(args.pr), head, required)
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

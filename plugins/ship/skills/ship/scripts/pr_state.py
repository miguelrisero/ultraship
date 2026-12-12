#!/usr/bin/env python3
"""Read the state, checks and review threads of one pull request as one JSON snapshot.

Usage:
  pr_state.py snapshot <PR URL or number> [--cache-since <UTC epoch seconds>]
  pr_state.py ready <board.json>
  pr_state.py required <owner/repo> <base branch>
  pr_state.py run <owner/repo> <run ID> [--cache-since <t>]
  pr_state.py run <owner/repo> --workflow <file or name> --commit <full SHA> [--cache-since <t>]
  pr_state.py deploy <owner/repo> <SHA> <environment>

`snapshot` reads live GitHub: one `gh api graphql` call with QUERY. A list with more than 100 items adds one call
per page. With --cache-since, it first asks the BetterCoding server cache and uses an answer polled at or after
that time and at most 180 seconds ago, then the host-wide cache below.
`required` prints the base branch's required contexts, one per line, from a one-hour cache or from one GitHub
GraphQL call. `run` prints `run <ID> <status> [<conclusion>]`, or `no run yet` for a commit with no run of the
workflow. `deploy` prints `deployment <ID> <state>`, or `no deployment yet`.
Snapshots and runs go through one host-wide cache: one file per PR, run or commit, which one process at a time
fills. A read with --cache-since uses an answer polled at or after that time and at most 60 seconds ago; a read
without it is live. `run` reads REST with the kept ETag, so an unchanged run costs no quota. A read that finds a
GitHub budget spent records its reset, and no read on the host runs before it.
PR_STATE_SOURCE=github skips the server cache, the host-wide cache and the required-context cache.
Exit 0 with the answer; 4 with a reason on a hard error; 75 on a temporary error (HTTP 5xx or 429,
a rate limit, a network error or a timeout); 64 on a usage error. The reason goes to stderr first,
then one line for each refused server answer.
references/pr-state.md documents the snapshot fields.
"""
from base64 import b64decode
from datetime import datetime, timezone
import fcntl
import grp
import http.client
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlsplit
import urllib.request

# The BetterCoding server sends this text verbatim.
QUERY = '''\
query PrState($owner: String!, $repo: String!, $number: Int!) {
  rateLimit { cost remaining resetAt }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      url
      number
      state
      isDraft
      headRefOid
      baseRefName
      baseRefOid
      mergeable
      mergeStateStatus
      reviewDecision
      mergedAt
      mergeCommit { oid }
      timelineItems(itemTypes: [READY_FOR_REVIEW_EVENT], last: 1) {
        nodes { ... on ReadyForReviewEvent { createdAt } }
      }
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on CheckRun {
                    name
                    status
                    conclusion
                    startedAt
                    detailsUrl
                    isRequired(pullRequestNumber: $number)
                    checkSuite {
                      commit { oid }
                      workflowRun { file { path repositoryName } databaseId createdAt event workflow { name } }
                    }
                  }
                  ... on StatusContext {
                    context
                    state
                    targetUrl
                    createdAt
                    isRequired(pullRequestNumber: $number)
                  }
                }
              }
            }
            checkSuites(first: 100) { pageInfo { hasNextPage endCursor } nodes { status conclusion workflowRun { databaseId createdAt event workflow { name } } } }
          }
        }
      }
      reviewThreads(first: 100) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          path
          line
          comments(first: 1) { nodes { author { login } } }
        }
      }
    }
  }
}
'''
# Later pages add only `after:` cursors.
PAGED_QUERY = (QUERY
               .replace('$number: Int!)',
                        '$number: Int!, $contextsAfter: String, $suitesAfter: String, $threadsAfter: String)', 1)
               .replace('contexts(first: 100)', 'contexts(first: 100, after: $contextsAfter)', 1)
               .replace('checkSuites(first: 100)', 'checkSuites(first: 100, after: $suitesAfter)', 1)
               .replace('reviewThreads(first: 100)', 'reviewThreads(first: 100, after: $threadsAfter)', 1))
SERVER_MAX_AGE = 180
SERVER_MAX_FUTURE = 5
REQUIRED_MAX_AGE = 3600
SHARED_MAX_AGE = 60
SHARED_KEEP = 86400
RESET_MAX_AHEAD = 3700
MAX_PAGES = 20
HARD, TEMPORARY = 4, 75
# Fixed gh and GitHub phrases only: an error text also carries repository and branch names.
TEMPORARY_TEXT = re.compile(r'HTTP 5[0-9]{2}|HTTP 429|rate limit|RATE_LIMITED|i/o timeout|connection (refused|reset)'
                            r'|internet connection|TLS handshake|unexpected EOF|something went wrong'
                            r'|context deadline exceeded|Client\.Timeout|broken pipe'
                            # A bare EOF is the whole error message, as in `Post "<url>": EOF`, never a name.
                            r'|(?-i:(?m:(?:^|: )EOF$))', re.I)
# RFC 3339 UTC, such as 2026-12-07T05:00:00Z or 2026-12-07T05:00:00.123+00:00.
POLLED_AT = re.compile(r'([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]{1,9})?(?:Z|\+00:00)')
# `gh pr checks` buckets; every other state is pending.
BUCKETS = {'SUCCESS': 'pass', 'SKIPPED': 'skipping', 'NEUTRAL': 'skipping', 'ERROR': 'fail', 'FAILURE': 'fail',
           'TIMED_OUT': 'fail', 'ACTION_REQUIRED': 'fail', 'CANCELLED': 'cancel'}
NAME = r'[A-Za-z0-9_.-]+'


class ReadError(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # A redirect could carry the access header to another host.


# No proxy: the access header goes to 127.0.0.1 only.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def now_utc():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def pr_reference(reference):
    match = re.fullmatch(rf'https://github\.com/({NAME})/({NAME})/pull/([1-9][0-9]*)/?', reference)
    if match:
        return match[1], match[2], int(match[3])
    if re.fullmatch(r'[1-9][0-9]*', reference):
        # shortcut: a bare number names a PR in GH_REPO or the origin remote; pass a URL for any other repository.
        repo = os.environ.get('GH_REPO', '')
        if not repo:
            try:
                repo = subprocess.run(['git', 'remote', 'get-url', 'origin'], capture_output=True, text=True,
                                      timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                repo = ''
        match = re.search(rf'(?:^|github\.com[:/])({NAME})/({NAME}?)(?:\.git)?/?$', repo)
        if match:
            return match[1], match[2], int(reference)
        raise ReadError(HARD, f'bad PR reference: {reference} needs GH_REPO or a GitHub origin remote; pass the PR URL')
    raise ReadError(HARD, f'bad PR reference: {reference}')


def run_fields(run):
    """The workflow run fields of a check run or a check suite; every field is None without a run.
    A run without its workflow name raises KeyError, because checks would merge across workflows."""
    if not run:
        return {'runId': None, 'runCreatedAt': None, 'runEvent': None, 'workflow': None}
    return {'runId': run['databaseId'], 'runCreatedAt': run['createdAt'], 'runEvent': run['event'],
            'workflow': run['workflow']['name']}


def raw_check_rows(nodes):
    rows = []
    for node in nodes:
        if node['__typename'] == 'CheckRun':
            state = node['conclusion'] if node['status'] == 'COMPLETED' else node['status']
            suite = node['checkSuite'] or {}
            run = suite.get('workflowRun')
            row = {'name': node['name'], 'kind': 'check', 'status': node['status'],
                   'conclusion': node['conclusion'], 'bucket': BUCKETS.get(state, 'pending'),
                   'isRequired': node['isRequired'], 'startedAt': node['startedAt'], 'link': node['detailsUrl'],
                   **run_fields(run)}
            file = (run or {}).get('file')
            if file:
                row.update(runPath=file.get('path'), runRepo=file.get('repositoryName'),
                           runHead=(suite.get('commit') or {}).get('oid'))
            rows.append(row)
        elif node['__typename'] == 'StatusContext':
            rows.append({'name': node['context'], 'kind': 'status', 'status': node['state'], 'conclusion': None,
                         'bucket': BUCKETS.get(node['state'], 'pending'), 'isRequired': node['isRequired'],
                         'startedAt': node['createdAt'], 'link': node['targetUrl'], **run_fields(None)})
    return rows


def run_skip_rows(nodes):
    # Every skipped job of every run, before the newest-report filter, so a newer report cannot hide a draft-era skip.
    return [row for row in raw_check_rows(nodes) if row['runId'] is not None and row['conclusion'] == 'SKIPPED']


def check_rows(nodes):
    rows = raw_check_rows(nodes)
    # Keep the newest report of each check of each workflow and event, as `gh pr checks` does. A report with no
    # start time is queued, so it counts as the newest and an older pass cannot hide it.
    seen, unique = set(), []
    for row in sorted(rows, key=lambda row: row['startedAt'] or '9999', reverse=True):
        key = (row['kind'], row['workflow'], row['name'], row['runEvent'])
        if key not in seen:
            seen.add(key)
            unique.append(row)
    return unique


def normalize(pr, source, polled_at, rate_limit):
    """Turn one GraphQL `pullRequest` object, from either source, into the snapshot."""
    commits = pr['commits']['nodes']
    commit = commits[-1]['commit'] if commits else None
    if commit and commit['oid'] != pr['headRefOid']:
        raise ReadError(TEMPORARY, 'the PR head moved during the read')
    empty = {'pageInfo': {'hasNextPage': False}, 'nodes': []}
    rollup = commit['statusCheckRollup'] if commit else None
    contexts = rollup['contexts'] if rollup else empty
    suites = commit['checkSuites'] if commit else empty
    threads = pr['reviewThreads']
    if any(found['pageInfo']['hasNextPage'] for found in (contexts, suites, threads)):
        raise ReadError(TEMPORARY, 'a list has more items than the answer holds')
    ready = pr['timelineItems']['nodes']
    return {
        'source': source, 'polled_at': polled_at, 'url': pr['url'], 'number': pr['number'], 'state': pr['state'],
        'isDraft': pr['isDraft'], 'headRefOid': pr['headRefOid'], 'baseRefName': pr['baseRefName'],
        'baseRefOid': pr.get('baseRefOid'), 'reviewDecision': pr.get('reviewDecision'),
        'mergeable': pr['mergeable'], 'mergeStateStatus': pr['mergeStateStatus'], 'mergedAt': pr['mergedAt'],
        'mergeCommitOid': (pr['mergeCommit'] or {}).get('oid'),
        'readyAt': ready[-1]['createdAt'] if ready else None,
        'rollupState': rollup['state'] if rollup else None,
        'checks': check_rows(contexts['nodes']),
        'runSkips': run_skip_rows(contexts['nodes']),
        # A workflow run that fails at startup has a check suite and no check run.
        'suites': [{'status': suite['status'], 'conclusion': suite['conclusion'], **run_fields(suite['workflowRun'])}
                   for suite in suites['nodes']],
        'threads': [{'id': thread['id'], 'isResolved': thread['isResolved'], 'path': thread['path'],
                     'line': thread['line'],
                     'author': ((thread['comments']['nodes'] or [{}])[0].get('author') or {}).get('login')}
                    for thread in threads['nodes']],
        'rateLimit': rate_limit,
    }


def owner_identity():
    """Return the user's uid, primary gid and login name, or None for an unknown name."""
    uid = os.getuid()
    try:
        return uid, os.getgid(), pwd.getpwuid(uid).pw_name
    except KeyError:
        return uid, os.getgid(), None


def trusted(info, uid, gid, user, group_lookup, accounts):
    """True when the entry is the user's own, is no symbolic link, and no other user can write it."""
    if stat.S_ISLNK(info.st_mode) or info.st_uid != uid or info.st_mode & stat.S_IWOTH:
        return False
    if not info.st_mode & stat.S_IWGRP:
        return True
    # A group-writable entry is safe only in the user's own private group: no other member, and no other account
    # with it as primary group.
    try:
        group = group_lookup(info.st_gid)
        sharing = [account for account in accounts() if account.pw_gid == info.st_gid and account.pw_name != user]
    except KeyError:
        return False
    return (info.st_gid == gid and user is not None and group.gr_name == user and not set(group.gr_mem) - {user}
            and not sharing)


def private_text(folder, name):
    """Read folder/name only when both pass trusted(); return None otherwise. A shared /tmp lets others plant files."""
    uid, gid, user = owner_identity()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        folder_fd = os.open(folder, flags | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        if not trusted(os.fstat(folder_fd), uid, gid, user, grp.getgrgid, pwd.getpwall):
            return None
        # O_NOFOLLOW plus fstat of the open file leave no gap between the check and the read.
        with os.fdopen(os.open(name, flags, dir_fd=folder_fd)) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not trusted(info, uid, gid, user, grp.getgrgid, pwd.getpwall):
                return None
            return handle.read(4096)
    except (OSError, ValueError):
        return None
    finally:
        os.close(folder_fd)


class Refused(Exception):
    """The reader refuses a server answer; the message is one line of reason and never the access header."""


def server_port():
    """Return the server's port on 127.0.0.1 from BC_BACKEND_URL or the port file, or None."""
    url = os.environ.get('BC_BACKEND_URL')
    if url:
        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError:
            port = None
        # The reader connects to 127.0.0.1 for both names, so the listener check guards the connection.
        if (parts.scheme != 'http' or parts.hostname not in ('127.0.0.1', 'localhost') or not port
                or parts.path.strip('/')):
            raise Refused('BC_BACKEND_URL is not http://127.0.0.1:<port> or http://localhost:<port>')
        return port
    text = private_text(Path(os.environ.get('TMPDIR') or '/tmp', 'bettercoding'), 'bettercoding.port')
    try:
        value = json.loads(text)
        port = str(value['main_port'] if isinstance(value, dict) else value)
    except (ValueError, KeyError, TypeError):
        return None
    return int(port) if re.fullmatch(r'[1-9][0-9]{0,4}', port) and int(port) < 65536 else None


def socket_tables():
    """The kernel's TCP socket tables; a missing table reads as empty."""
    tables = {}
    for name in ('tcp', 'tcp6'):
        try:
            tables[name] = Path('/proc/net', name).read_text()
        except OSError:
            tables[name] = ''
    return tables


# Addresses whose listener receives a connection to 127.0.0.1, as /proc/net/tcp and tcp6 write them.
LOOPBACK_LISTENERS = {'tcp': {'0100007F', '00000000'}, 'tcp6': {'0000000000000000FFFF00000100007F', '0' * 32}}


def listener_owned(port, uid, tables):
    """True when a socket listens for 127.0.0.1:<port> and every such socket belongs to uid."""
    owners = []
    for name, text in tables.items():
        for line in text.splitlines()[1:]:
            fields = line.split()
            # Fields: slot, local address:port, remote address:port, state (0A is LISTEN), queues, timer, retries, uid.
            if len(fields) < 8 or fields[3] != '0A':
                continue
            address, _, hex_port = fields[1].partition(':')
            if (address.upper() in LOOPBACK_LISTENERS.get(name, ()) and re.fullmatch(r'[0-9A-Fa-f]{4}', hex_port)
                    and int(hex_port, 16) == port):
                owners.append(int(fields[7]) if fields[7].isdigit() else -1)
    return bool(owners) and all(owner == uid for owner in owners)


def access_header():
    """Return the access header name and value, or None. Never print or log the value."""
    folder = os.environ.get('BC_DATA_DIR') or os.path.join(os.path.expanduser('~'), '.local/share/bettercoding')
    line = (private_text(folder, 'access-token.header') or '').strip()
    name, _, value = line.partition(':')
    if name.strip().casefold() != 'authorization' or not value.strip() or re.search(r'[\r\n]', line):
        return None
    return 'Authorization', value.strip()


def polled_time(value):
    """Epoch seconds of an RFC 3339 UTC time; any other form raises Refused."""
    match = POLLED_AT.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise Refused('polled_at is not an RFC 3339 UTC time')
    try:
        moment = datetime.strptime(match[1], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        raise Refused(f'polled_at {value} is not a real time') from None
    return moment.timestamp() + float(match[2] or 0)


def server_snapshot(owner, repo, number, since, notes):
    """Return the server's snapshot when it is fresh and polled at or after since; else add a reason to notes."""
    try:
        port = server_port()
        if not port:
            return None
        if not listener_owned(port, os.getuid(), socket_tables()):
            raise Refused(f'no listener of this user on 127.0.0.1:{port}')
        request = urllib.request.Request(f'http://127.0.0.1:{port}/api/pull-requests/{quote(owner)}/{quote(repo)}/'
                                         f'{number}', headers={'Accept': 'application/json'})
        header = access_header()
        if header:
            request.add_header(*header)
        try:
            with OPENER.open(request, timeout=5) as response:
                answer = json.load(response)
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise Refused(f'no usable answer: {type(error).__name__}') from None
        polled = polled_time(answer['polled_at'])
        if not since <= polled <= time.time() + SERVER_MAX_FUTURE or time.time() - polled > SERVER_MAX_AGE:
            raise Refused(f'polled_at {answer["polled_at"]} is older than {SERVER_MAX_AGE} s, in the future, '
                          'or before --cache-since')
        snapshot = normalize(answer['pull_request'], 'bettercoding', answer['polled_at'], answer.get('rate_limit'))
        if (snapshot['number'] != number or snapshot['url'].casefold()
                != f'https://github.com/{owner}/{repo}/pull/{number}'.casefold()):
            raise Refused('the answer names another PR')
        return snapshot
    except (Refused, ReadError) as error:
        notes.append(f'server cache refused: {error}')
    except (TypeError, KeyError, IndexError, AttributeError) as error:
        notes.append(f'server cache refused: missing or invalid field: {type(error).__name__} {error}')
    return None


def state_folder():
    return Path(os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local/state'),
                'ultraship/pr-state')


def private_folder(folder):
    """Create the folder if needed and give it mode 700, also when it already existed."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)


def write_private(path, text):
    """Write a temporary file that only the user can read, then rename it. The caches only save reads, so a failed
    write leaves no file behind and no error."""
    temporary = None
    try:
        private_folder(path.parent)
        with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix=f'.{path.name}-', delete=False) as handle:
            temporary = handle.name
            handle.write(text)
        os.replace(temporary, path)
    except OSError:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def spent_until(resource):
    """The recorded reset (epoch seconds) of a spent `core` or `graphql` budget, or None when it has passed."""
    try:
        reset = int((state_folder() / f'rate-limit-{resource}').read_text())
    except (OSError, ValueError):
        return None
    # A budget resets within one hour, so a later reset comes from a skewed clock and must not block every read.
    return reset if time.time() < reset <= time.time() + RESET_MAX_AHEAD else None


def gh_api(*args, etag=None, timeout=45):
    """Run one `gh api` read. Return the HTTP status (0 when gh got no answer), the lower-case headers, the body and
    the finished process. Every reader on the host waits out a budget that a read found spent."""
    resource = 'graphql' if args[0] == 'graphql' else 'core'
    reset = spent_until(resource)
    if reset:
        raise ReadError(TEMPORARY, f'API rate limit: the {resource} budget is spent until {reset} (epoch seconds)')
    argv = ['gh', 'api', *args, '--include'] + (['-H', f'If-None-Match: {etag}'] if etag else [])
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ReadError(TEMPORARY, f'the GitHub read timed out after {timeout:g} seconds') from None
    except OSError as error:
        raise ReadError(HARD, f'gh could not run: {error.strerror}') from None
    status, headers, body = 0, {}, done.stdout
    lines = done.stdout.split('\n')
    match = re.match(r'HTTP/\S+ ([0-9]{3})', lines[0])
    if match:  # --include puts the status line and the headers before the body
        status = int(match[1])
        for index, line in enumerate(lines[1:], 1):
            name, _, value = line.rstrip('\r').partition(':')
            if not name:
                body = '\n'.join(lines[index + 1:])
                break
            headers[name.strip().lower()] = value.strip()
    reset = headers.get('x-ratelimit-reset', '')
    if headers.get('x-ratelimit-remaining') == '0' and reset.isdigit():
        write_private(state_folder() / f'rate-limit-{resource}', reset)
    return status, headers, body, done


def shared(key, fetch, since):
    """Read one answer through the host-wide cache: one file per key, which one process at a time fills while the
    others wait on its lock. An answer polled at or after `since` and at most SHARED_MAX_AGE seconds ago serves every
    caller with no call; since=None always fetches. fetch(etag) returns (ETag, answer), or None when GitHub
    answers 304 Not Modified, which keeps the cached answer and costs no quota. PR_STATE_SOURCE=github always
    fetches. A write deletes answer files older than SHARED_KEEP seconds; lock files stay."""
    if os.environ.get('PR_STATE_SOURCE') == 'github':
        since = None
    path = state_folder() / ('ci-' + '-'.join(key) + '.json')
    try:
        private_folder(path.parent)
        lock = open(os.open(f'{path}.lock', os.O_RDWR | os.O_CREAT, 0o600))
    except OSError:
        return fetch(None)[1]
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # the lock ends when the file closes, also when the process dies
        try:
            kept = json.loads(path.read_text())
            # Two keys can share a file name, so the file names its key.
            if kept['key'] != list(key) or not isinstance(kept['polled'], (int, float)) or 'answer' not in kept:
                kept = None
        except (OSError, ValueError, KeyError, TypeError):
            kept = None
        if (kept and since is not None and since <= kept['polled'] <= time.time()
                and time.time() - kept['polled'] <= SHARED_MAX_AGE):
            return kept['answer']
        polled = time.time()
        fresh = fetch(kept.get('etag') if kept else None)
        if fresh is None:
            kept.update(polled=polled, free=kept.get('free', 0) + 1)
        else:
            kept = {'key': list(key), 'polled': polled, 'etag': fresh[0], 'answer': fresh[1], 'free': 0}
        write_private(path, json.dumps(kept))
    for old in path.parent.glob('ci-*.json'):
        try:
            if time.time() - old.stat().st_mtime > SHARED_KEEP:
                old.unlink()
        except OSError:
            pass  # another reader deleted it first
    return kept['answer']


def rest(path, etag, keep, missing, *, timeout=45):
    """One REST read of path, sent with If-None-Match when an ETag is kept. Return (ETag, keep(answer)), or None
    for 304 Not Modified. HTTP 404 is a hard error with the reason `missing`."""
    status, headers, body, done = gh_api(path, etag=etag, timeout=timeout)
    if status == 304 and etag:
        return None
    if status == 404:
        raise ReadError(HARD, missing)
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise ReadError(TEMPORARY if TEMPORARY_TEXT.search(done.stderr) else HARD,
                        lines[0] if lines else f'gh api exited {done.returncode}')
    try:
        return headers.get('etag'), keep(json.loads(body))
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ReadError(HARD, f'the GitHub answer lacks an expected field: {type(error).__name__} {error}') from None


def yaml_fields(lines):
    fields = {}
    indent = lines[0][0] if lines else 0
    for depth, line in lines:
        if depth == indent:
            key, sep, value = line.partition(':')
            key = key.strip()
            if len(key) >= 2 and key[0] in '\'"' and key[-1] == key[0]:
                key = key[1:-1]
            if (not sep or value and not value.startswith((' ', '\t'))
                    or not re.fullmatch(r'[A-Za-z0-9_-]+', key) or key in fields):
                raise ValueError('unsupported workflow mapping')
            nested = []
            fields[key] = (value.strip(), nested)
        elif depth > indent:
            nested.append((depth, line))
        else:
            raise ValueError('invalid workflow indentation')
    return fields


def yaml_value(value):
    # Only a space outside quotes can start an inline comment.
    quote_char = None
    for i, char in enumerate(value):
        if quote_char:
            if char == quote_char and not (char == '"' and value[i - 1] == '\\'):
                quote_char = None
        elif char == '#' and (i == 0 or value[i - 1].isspace()):
            return value[:i].rstrip()
        elif char in '\'"' and (i == 0 or value[i - 1] in ' ([=,!'):
            quote_char = char
    if quote_char:
        raise ValueError('unclosed workflow quote')
    return value


def block_mapping(field, *, fold_keys=False):
    raw, nested = field
    if yaml_value(raw):
        raise ValueError('unsupported workflow mapping')
    fields = yaml_fields(nested)
    if fold_keys:
        folded = {key.lower(): value for key, value in fields.items()}
        if len(folded) != len(fields):
            raise ValueError('ambiguous workflow keys')
        return folded
    return fields


def simple_scalar(field, *, expression=False):
    raw, nested = field
    value = yaml_value(raw)
    if not value or nested or '\\' in value or value[0] in '[{&*|>%@`' or value.startswith(('! ', '!!', '!<')):
        raise ValueError('unsupported workflow scalar')
    if value[0] in '\'"':
        if value[-1] != value[0] or value[0] in value[1:-1]:
            raise ValueError('unsupported quoted workflow scalar')
        value = value[1:-1]
    elif ': ' in value or value.startswith('!'):
        raise ValueError('unsupported plain workflow scalar')
    if not expression and '${{' in value:
        raise ValueError('workflow scalar contains an expression')
    return value


PLAIN_NAME = re.compile(r'[A-Za-z0-9 _.()/-]+', re.ASCII)


def plain_name(raw, nested=()):
    # Accept only names that need no YAML interpretation, so the checker and YAML read the same text.
    if nested or not PLAIN_NAME.fullmatch(raw.strip()):
        raise ValueError('unsupported workflow job name')
    return raw.strip()


INPUT = r'inputs\.([A-Za-z_][A-Za-z0-9_-]*)'
OPERAND = re.compile(rf'{INPUT}|true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\'[^\']*\'', re.ASCII)
OPERATOR = re.compile(r'&&|\|\||==|!=|<=|>=|<|>')


def condition_inputs(field):
    if '#' in field[0]:
        raise ValueError('comment in workflow condition')
    value = simple_scalar(field, expression=True)
    if value.startswith('${{') and value.endswith('}}'):
        value = value[3:-2].strip()
    if not value or '${{' in value:
        raise ValueError('unsupported workflow expression')
    inputs, depth, operand = set(), 0, True
    while value:
        if operand and value[0] in '!(':
            depth += value[0] == '('
            value = value[1:].lstrip()
            continue
        if not operand and depth and value[0] == ')':
            depth -= 1
            value = value[1:].lstrip()
            continue
        match = (OPERAND if operand else OPERATOR).match(value)
        if not match:
            raise ValueError('condition requires a context other than inputs or uses unsupported syntax')
        if operand and match[1]:
            inputs.add(match[1].lower())
        operand = not operand
        value = value[match.end():].lstrip()
    if operand or depth:
        raise ValueError('incomplete workflow expression')
    return inputs


def workflow_fields(body):
    # shortcut: read simple block mappings, keep unfamiliar YAML pending until a parser can prove it safe.
    if any(c.isspace() and c not in ' \t\r\n' for c in body):
        raise ValueError('unsupported workflow whitespace')
    lines = [(len(line) - len(line.lstrip(' ')), line.strip()) for line in body.splitlines()
             if line.strip() and not line.lstrip().startswith('#')]
    if any(line.lstrip(' ').startswith('\t') for line in body.splitlines()):
        raise ValueError('unsupported workflow indentation')
    if not lines or lines[0][0] != 0:
        raise ValueError('unsupported workflow indentation')
    return block_mapping(('', lines), fold_keys=True)


def draft_skip_rows(snapshot):
    ready = snapshot['readyAt']
    return [row for row in snapshot.get('runSkips', snapshot['checks'])
            if row['runId'] is not None and row['conclusion'] == 'SKIPPED'
            and row['runCreatedAt'] and ready and row['runCreatedAt'] < ready and not snapshot['isDraft']]


def draft_skips(snapshot, rows, cache, deadline):
    """Return runs for which at least one skip lacks proof of draft independence."""
    runs = cache.setdefault('runs', {})
    workflows = cache.setdefault('workflows', {})
    run_bases = cache.setdefault('run_bases', {})
    for row in snapshot['checks'] + snapshot.get('runSkips', []):
        if row['runId'] is not None and row.get('runPath') and row.get('runRepo') and row.get('runHead'):
            runs[str(row['runId'])] = [row['runRepo'], row['runPath'], row['runHead'], row.get('runEvent')]

    def historical_base(run, sha, event):
        if run not in run_bases:
            run_bases[run] = None
            owner, repo, number = pr_reference(snapshot['url'])
            if not re.fullmatch(r'[1-9][0-9]*', run):
                raise ValueError('invalid workflow run ID')
            left = deadline - time.time()
            if left <= 0:
                raise ValueError('workflow read deadline reached')
            _, details = rest(f'repos/{owner}/{repo}/actions/runs/{run}', None, lambda answer: answer,
                              f'run {run} not found', timeout=min(45, left))
            if str(details['id']) != run or details['head_sha'].lower() != sha.lower() or details['event'] != event:
                raise ValueError('workflow run metadata does not match the check')
            matches = [pr for pr in details['pull_requests'] if pr['number'] == number]
            if len(matches) == 1:
                run_bases[run] = matches[0]['base']['sha']
        return run_bases[run]

    def workflow_text(endpoint):
        def decode(file):
            if file['type'] != 'file' or file['encoding'] != 'base64' or 'target' in file or 'submodule_git_url' in file:
                raise ValueError('unsupported workflow contents')
            return b64decode(''.join(file['content'].splitlines()), validate=True).decode('utf-8')

        if endpoint not in workflows:
            workflows[endpoint] = None
            left = deadline - time.time()
            if left > 0:
                _, workflows[endpoint] = rest(endpoint, None, decode, 'workflow not found', timeout=min(45, left))
        return workflows[endpoint]

    def read_workflow(repo, path, revisions):
        repo = repo.removeprefix('https://github.com/').strip('/').lower()
        if not (re.fullmatch(rf'{NAME}/{NAME}', repo) and re.fullmatch(r'\.github/workflows/[\w.-]+\.ya?ml', path)
                and all(isinstance(sha, str) and re.fullmatch(r'[0-9a-fA-F]{40}', sha) for sha in revisions)):
            raise ValueError('workflow location missing or invalid')
        head = None
        for sha in dict.fromkeys(sha.lower() for sha in revisions):
            body = workflow_text(f'repos/{repo}/contents/{quote(path)}?ref={sha}')
            if body is None or (head is not None and head != body):
                raise ValueError('workflow contents are missing or differ across revisions')
            head = body
        return repo, workflow_fields(head)

    def paths(repo, path, revisions, name, seen=()):
        repo, workflow = read_workflow(repo, path, revisions)
        identity = (repo, path, revisions[0].lower())
        if identity in seen:
            raise ValueError('cyclic workflow call')
        for key, fields in block_mapping(workflow['jobs']).items():
            job = block_mapping(fields, fold_keys=True)
            label = plain_name(*job['name']) if 'name' in job else plain_name(key)
            prefix = label + ' / '
            if 'strategy' in job and name.startswith(label + ' ('):
                raise ValueError('possible matrix job')
            step = (job, workflow)
            if name == label:
                yield (step,)
            elif 'uses' in job and name.startswith(prefix):
                uses = simple_scalar(job['uses'])
                if uses.startswith('./'):
                    target = (repo, uses[2:], revisions)
                else:
                    remote, _, ref = uses.partition('@')
                    owner, repository, file = remote.split('/', 2)
                    # A full SHA in identical callers names the same reusable file at every revision.
                    target = (f'{owner}/{repository}', file, (ref,))
                for tail in paths(*target, name[len(prefix):], (*seen, identity)):
                    yield (step, *tail)

    def independent(repo, path, revisions, name):
        plain_name(name)
        candidates = paths(repo, path, revisions, name)
        match = next(candidates, None)
        if not match or next(candidates, None) is not None:
            return False
        bindings = None
        for index, (job, workflow) in enumerate(match):
            if 'strategy' in job or 'needs' in job:
                return False
            if index == len(match) - 1 and ('uses' in job or 'if' not in job):
                return False
            if 'if' in job:
                inputs = condition_inputs(job['if'])
                if not inputs or bindings is None:
                    return False
                for name in inputs:
                    if name in bindings:
                        simple_scalar(bindings[name])
                    else:
                        triggers = block_mapping(workflow['on'], fold_keys=True)
                        call = block_mapping(triggers['workflow_call'], fold_keys=True)
                        declared = block_mapping(call['inputs'], fold_keys=True)
                        options = block_mapping(declared[name], fold_keys=True)
                        if 'default' in options:
                            simple_scalar(options['default'])
                        elif simple_scalar(options['type']) not in ('boolean', 'number', 'string'):
                            return False
            bindings = block_mapping(job.get('with', ('', [])), fold_keys=True)
        return True

    bad = set()
    for row in rows:
        run = str(row['runId'])
        if run not in bad:
            try:
                repo, path, sha, event = runs[run]
                if event not in ('pull_request', 'pull_request_target'):
                    bad.add(run)
                    continue
                revisions = (sha, snapshot.get('baseRefOid'), historical_base(run, sha, event))
                if not independent(repo, path, revisions, row['name']):
                    bad.add(run)
            except (ReadError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                bad.add(run)
    return bad


def graphql_data(query, **fields):
    """Run one GraphQL query and return its data. An integer field goes as a number; an empty field is left out."""
    args = ['graphql', '-f', f'query={query}']
    for name, value in fields.items():
        if isinstance(value, int):
            args += ['-F', f'{name}={value}']
        elif value:
            args += ['-f', f'{name}={value}']
    _, _, body, done = gh_api(*args)
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    errors = answer.get('errors') if isinstance(answer, dict) else None
    if errors:
        message = 'GraphQL: ' + '; '.join(str(error.get('message', error)) for error in errors)
        limited = any(error.get('type') == 'RATE_LIMITED' for error in errors) or TEMPORARY_TEXT.search(message)
        raise ReadError(TEMPORARY if limited else HARD, message)
    if done.returncode or not isinstance(answer, dict) or not isinstance(answer.get('data'), dict):
        lines = done.stderr.strip().splitlines()
        raise ReadError(TEMPORARY if TEMPORARY_TEXT.search(done.stderr) else HARD,
                        lines[0] if lines else f'gh api graphql exited {done.returncode}')
    return answer['data']


def graphql(query, owner, repo, number, **cursors):
    data = graphql_data(query, owner=owner, repo=repo, number=int(number), **cursors)
    pr = (data.get('repository') or {}).get('pullRequest')
    if not pr:
        raise ReadError(HARD, f'PR not found: {owner}/{repo}#{number}')
    return pr, data.get('rateLimit') or {}


def github_snapshot(owner, repo, number):
    pr, rate = graphql(QUERY, owner, repo, number)
    cost = rate.get('cost') or 0

    def lists(answer):
        """Each pageable list of an answer by its cursor variable; a commit without a check has no rollup."""
        commits = answer['commits']['nodes']
        commit = commits[-1]['commit'] if commits else {}
        rollup = commit.get('statusCheckRollup')
        return {'contextsAfter': rollup['contexts'] if rollup else None, 'suitesAfter': commit.get('checkSuites'),
                'threadsAfter': answer['reviewThreads']}

    current = lists(pr)
    for _ in range(MAX_PAGES):  # normalize() rejects a list that still has a next page
        more = [name for name, found in current.items() if found and found['pageInfo']['hasNextPage']]
        if not more:
            break
        # A finished list passes its last cursor, so its page adds nothing.
        page, rate = graphql(PAGED_QUERY, owner, repo, number,
                             **{name: found and found['pageInfo']['endCursor'] for name, found in current.items()})
        cost += rate.get('cost') or 0
        if page['headRefOid'] != pr['headRefOid']:
            raise ReadError(TEMPORARY, 'the PR head moved during the read')
        fresh = lists(page)
        for name in more:
            if not fresh[name]:
                raise ReadError(TEMPORARY, 'a list vanished during paging')
            current[name]['nodes'] += fresh[name]['nodes']
            current[name]['pageInfo'] = fresh[name]['pageInfo']
    return normalize(pr, 'github', now_utc(), {**rate, 'cost': cost} if rate else None)


def snapshot(reference, since=None, notes=None):
    """Read live GitHub; with since (epoch seconds), first try a server answer, then a host-wide cache answer, polled
    at or after it."""
    owner, repo, number = pr_reference(reference)
    if os.environ.get('PR_STATE_SOURCE') == 'github':
        since = None
    if since is not None:
        cached = server_snapshot(owner, repo, number, since, notes if notes is not None else [])
        if cached:
            return cached
    try:
        return shared((owner.lower(), repo.lower(), f'pr{number}'),
                      lambda _: (None, github_snapshot(owner, repo, number)), since)
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ReadError(HARD, f'the GitHub answer lacks an expected field: {type(error).__name__} {error}') from None


# Only the ready command loads the bundled site reader. Keep ordinary snapshots independent of discovery.
def load_site():
    path = Path(__file__).resolve().parents[3] / 'scripts/site.py'
    spec = importlib.util.spec_from_file_location('ship_site', path)
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    return site


# Each row gives the outcomes for MERGEABLE, CONFLICTING and UNKNOWN respectively.
# Refuse inconsistent or unrecognized states. Both refusal and hold withhold the handoff.
MERGE_STATES = {
    'CLEAN':     ('accept',   'hold', 'hold'),
    'BLOCKED':   ('approval', 'hold', 'hold'),
    'BEHIND':    ('hold',     'hold', 'hold'),
    'DIRTY':     ('hold',     'hold', 'hold'),
    'UNKNOWN':   ('hold',     'hold', 'hold'),
    'UNSTABLE':  ('hold',     'hold', 'hold'),
    'HAS_HOOKS': ('hold',     'hold', 'hold'),
    'DRAFT':     ('refuse',   'hold', 'hold'),
}
REQUIRED_FACTS = {'clean', 'pushed', 'ci', 'completion_review', 'review_coverage', 'threads', 'claim_rows'}
CONDITIONAL_FACTS = {'integration', 'planning', 'protected_review', 'browser'}


def check_facts(board):
    """Each board verdict attests to one condition on the same full head, including verified exclusions."""
    head, facts = board['head'], board['facts']
    if not re.fullmatch('[0-9a-f]{40}', head) or facts.keys() != REQUIRED_FACTS | CONDITIONAL_FACTS:
        raise ReadError(HARD, 'Hold: incomplete head or completion evidence')
    for name, fact in facts.items():
        if fact == {'head': head, 'result': 'pass'}:
            continue
        if name in CONDITIONAL_FACTS and fact == {'head': head, 'result': 'inapplicable'}:
            continue
        raise ReadError(HARD, f'Hold: verify {name} on the pushed head')


def check_live_ci(board, live):
    """Veto a changed required set or a regression since watch-checks judged this head."""
    required, checks = board['required'], live['checks']
    if (not isinstance(required, list) or not all(isinstance(name, str) and name.strip() for name in required)
            or not isinstance(checks, list) or not checks or live['rollupState'] != 'SUCCESS'
            or any(type(row['isRequired']) is not bool for row in checks)):
        raise ReadError(HARD, 'Hold: missing or inconsistent CI evidence')
    marked = [row for row in checks if row['isRequired']]
    if set(required) != {row['name'] for row in marked}:
        raise ReadError(HARD, 'Hold: verify required contexts again')
    if any(row['bucket'] not in ('pass', 'skipping') for row in (marked or checks)):
        raise ReadError(HARD, 'Hold: CI regressed')
    if not marked and any(s['conclusion'] == 'STARTUP_FAILURE' or s['runId'] and s['status'] != 'COMPLETED'
                          for s in live['suites']):
        raise ReadError(HARD, 'Hold: failed or unfinished workflow')


def ready(board_path):
    """Return the maintainer handoff or raise ReadError (4/75). See pr-state.md for the board and live inputs."""
    try:
        site = load_site()
    except Exception:
        raise ReadError(HARD, 'Hold: cannot load the site reader') from None
    try:
        board = json.loads(Path(board_path).read_text(encoding='utf-8'), object_pairs_hook=site.unique_fields)
        if board.keys() != {'binding', 'repository', 'url', 'number', 'head', 'base', 'required', 'facts', 'blocker'}:
            raise ReadError(HARD, 'Hold: incomplete or unknown board fields')
        bound, reference, number = board['binding'], board['url'], board['number']
        site.require_binding(bound, bound)
        record = bound['site']
        if (record.get('merge.method') != 'ready' or type(number) is not int or number < 1
                or not re.fullmatch(rf'{NAME}/{NAME}', board['repository'])
                or board['repository'].split('/')[0] not in record['org.allow']
                or reference != f'https://github.com/{board["repository"]}/pull/{number}'
                or not isinstance(board['base'], str) or not board['base'].strip()):
            raise ReadError(HARD, 'Hold: verify the ready site and intended PR')
        check_facts(board)
        live = snapshot(reference)
        if (live['source'] != 'github' or live['url'] != reference or type(live['number']) is not int
                or live['number'] != number or live['headRefOid'] != board['head']
                or live['baseRefName'] != board['base'] or live['state'] != 'OPEN' or live['isDraft'] is not False
                or live['mergedAt'] is not None or live['mergeCommitOid'] is not None):
            raise ReadError(HARD, 'Hold: verify the live PR and pushed head again')
        if not isinstance(live['threads'], list) or any(t['isResolved'] is not True for t in live['threads']):
            raise ReadError(HARD, 'Hold: verify thread dispositions again')
        check_live_ci(board, live)
        column = ('MERGEABLE', 'CONFLICTING', 'UNKNOWN').index(live['mergeable'])
        outcome = MERGE_STATES[live['mergeStateStatus']][column]
        if not (outcome == 'accept' and board['blocker'] == 'none'
                or outcome == 'approval' and board['blocker'] == 'maintainer-approval'
                and live['reviewDecision'] == 'REVIEW_REQUIRED'):
            raise ReadError(HARD, 'Hold: verify mergeability and the sole blocker')
        site.require_binding(bound, site.discover())
        return f'pull request ready\n{reference}\n{board["head"]}\nThe customer maintainer merges this pull request.'
    except (OSError, ImportError, SyntaxError, RecursionError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise ReadError(HARD, f'Hold: invalid readiness input ({type(error).__name__})') from None
    except site.Hold as error:
        raise ReadError(HARD, f'Hold: {error}') from None


# Classic protection and the active rulesets of one branch. A rule that a non-admin cannot read shows in
# refUpdateRule, so the union misses no required context.
REQUIRED_QUERY = (
    'query($owner: String!, $repo: String!, $ref: String!) { repository(owner: $owner, name: $repo) { '
    'ref(qualifiedName: $ref) { '
    'branchProtectionRule { requiresStatusChecks requiredStatusCheckContexts } '
    'refUpdateRule { requiredStatusCheckContexts } '
    'rules(first: 100) { pageInfo { hasNextPage } nodes { type parameters { '
    '... on RequiredStatusChecksParameters { requiredStatusChecks { context } } } } } } } }')


def required_contexts(repo, base):
    """Read the required contexts of one branch from GitHub through GraphQL."""
    owner, name = repo.split('/')
    try:
        ref = (graphql_data(REQUIRED_QUERY, owner=owner, repo=name, ref=f'refs/heads/{base}')
               .get('repository') or {}).get('ref')
    except ReadError as error:
        raise ReadError(error.code, f'branch rules read failed: {error}') from None
    if ref is None:
        raise ReadError(HARD, f'branch rules read failed: {repo} has no branch {base}')
    try:
        if ref['rules']['pageInfo']['hasNextPage']:
            raise ReadError(HARD, f'branch rules read failed: {repo} branch {base} has more than 100 rules')
        contexts = [check['context'] for rule in ref['rules']['nodes'] if rule['type'] == 'REQUIRED_STATUS_CHECKS'
                    for check in rule['parameters']['requiredStatusChecks']]
        classic, viewer = ref['branchProtectionRule'], ref['refUpdateRule']
        if classic and classic['requiresStatusChecks']:
            contexts += classic['requiredStatusCheckContexts'] or []
        viewer_contexts = (viewer or {}).get('requiredStatusCheckContexts') or []
        # A user who may bypass the rule sees it with no contexts; only an admin read tells the contexts then.
        if classic is None and viewer is not None and not viewer_contexts:
            raise ReadError(HARD, f'branch rules read failed: {repo} branch {base} has a classic protection rule '
                                  'that this token cannot read')
        contexts += viewer_contexts
    except (KeyError, TypeError) as error:
        raise ReadError(HARD, f'branch rules read failed: the GitHub answer lacks {type(error).__name__} {error}'
                        ) from None
    return [context for context in contexts if context]


def required(repo, base):
    """Return the base branch's required contexts from classic protection and branch rules."""
    owner, name = repo.split('/')
    cache = state_folder() / f'required-{owner}-{name}-{quote(base, safe="")}.json'
    if os.environ.get('PR_STATE_SOURCE') != 'github':
        try:
            kept = json.loads(cache.read_text())
            # Two repositories can share a file name, so the file names its repository and base.
            if (kept['repo'] == repo and kept['base'] == base
                    and 0 <= time.time() - kept['fetched_at'] < REQUIRED_MAX_AGE):
                return kept['contexts']
        except (OSError, ValueError, KeyError, TypeError):
            pass
    contexts = sorted(set(required_contexts(repo, base)))
    write_private(cache, json.dumps({'repo': repo, 'base': base, 'fetched_at': time.time(), 'contexts': contexts}))
    return contexts


DEPLOY_QUERY = (
    'query($owner: String!, $repo: String!, $environment: String!) { repository(owner: $owner, name: $repo) { '
    'deployments(environments: [$environment], first: 100, orderBy: {field: CREATED_AT, direction: DESC}) { '
    'nodes { databaseId commitOid latestStatus { state } } } } }')


def run_line(run_id, run):
    """`run <ID> <status> [<conclusion>]` in lower case."""
    words = ('run', str(run_id), (run['status'] or '').lower(), (run['conclusion'] or '').lower())
    return ' '.join(word for word in words if word)


def rest_run(run):
    return {'id': run['id'], 'name': run.get('name'), 'path': run.get('path') or '', 'status': run['status'],
            'conclusion': run['conclusion']}


def workflow_run(repo, run_id, since=None):
    run = shared((*repo.lower().split('/'), f'run{run_id}'), lambda etag: rest(
        f'repos/{repo}/actions/runs/{run_id}', etag, rest_run, f'run {run_id} not found in {repo}'), since)
    return run_line(run_id, run)


def commit_run(repo, workflow, commit, since=None):
    """The newest run of `workflow` (its file name or its name) at `commit`, from one read of every run there."""
    commit = commit.lower()
    runs = shared((*repo.lower().split('/'), commit), lambda etag: rest(
        f'repos/{repo}/actions/runs?head_sha={commit}&per_page=100', etag,
        lambda answer: [rest_run(run) for run in answer['workflow_runs']], f'{repo} not found'), since)
    # shortcut: the newest 100 runs of a commit only; read more pages if an older run ever matters.
    found = [run for run in runs if workflow in (run['path'].split('@')[0].rsplit('/', 1)[-1], run['name'])]
    return run_line(*max(((run['id'], run) for run in found), key=lambda pair: pair[0])) if found else 'no run yet'


def deployment(repo, sha, environment):
    """The newest deployment of `sha` in `environment` with its latest state, as the REST reads gave it."""
    owner, name = repo.split('/')
    nodes = (((graphql_data(DEPLOY_QUERY, owner=owner, repo=name, environment=environment).get('repository') or {})
              .get('deployments') or {}).get('nodes') or [])
    # shortcut: the newest 100 deployments of the environment only; page further if one ever needs an older one.
    found = next((node for node in nodes if (node.get('commitOid') or '').startswith(sha.lower())), None)
    if found is None:
        return 'no deployment yet'
    state = (found.get('latestStatus') or {}).get('state') or 'pending'
    return f'deployment {found["databaseId"]} {state.lower()}'


def main(argv):
    notes, code, since = [], 0, None
    # A run read takes --cache-since last, with the snapshot's rule.
    if (argv[1:2] == ['run'] and len(argv) in (6, 9) and argv[-2] == '--cache-since'
            and re.fullmatch(r'[0-9]+(\.[0-9]+)?', argv[-1])):
        argv, since = argv[:-2], float(argv[-1])
    try:
        if argv[1:2] == ['ready'] and len(argv) == 3 and not argv[2].startswith('--'):
            print(ready(argv[2]))
        elif (argv[1:2] == ['snapshot'] and len(argv) in (3, 5)
                and (len(argv) == 3 or argv[3] == '--cache-since' and re.fullmatch(r'[0-9]+(\.[0-9]+)?', argv[4]))):
            print(json.dumps(snapshot(argv[2], float(argv[4]) if len(argv) == 5 else None, notes), indent=1))
        elif (len(argv) == 4 and argv[1] == 'required' and re.fullmatch(rf'{NAME}/{NAME}', argv[2])
              and argv[3]):
            for context in required(argv[2], argv[3]):
                print(context)
        elif (len(argv) == 4 and argv[1] == 'run' and re.fullmatch(rf'{NAME}/{NAME}', argv[2])
              and re.fullmatch(r'[1-9][0-9]*', argv[3])):
            print(workflow_run(argv[2], argv[3], since))
        elif (len(argv) == 7 and argv[1] == 'run' and re.fullmatch(rf'{NAME}/{NAME}', argv[2])
              and argv[3] == '--workflow' and argv[4] and argv[5] == '--commit'
              and re.fullmatch(r'[0-9a-fA-F]{40}', argv[6])):
            print(commit_run(argv[2], argv[4], argv[6], since))
        elif (len(argv) == 5 and argv[1] == 'deploy' and re.fullmatch(rf'{NAME}/{NAME}', argv[2])
              and re.fullmatch(r'[0-9a-fA-F]{7,40}', argv[3]) and argv[4]):
            print(deployment(argv[2], argv[3], argv[4]))
        else:
            print('usage: pr_state.py snapshot <PR URL or number> [--cache-since <UTC epoch seconds>]'
                  ' | ready <board.json> | required <owner/repo> <base branch> | run <owner/repo> <run ID> [--cache-since <t>]'
                  ' | run <owner/repo> --workflow <file or name> --commit <full SHA> [--cache-since <t>]'
                  ' | deploy <owner/repo> <SHA> <environment>', file=sys.stderr)
            return 64
    except ReadError as error:
        # The reason comes first, so a caller that shows one line shows it.
        print(f'pr_state.py: {error}', file=sys.stderr)
        code = error.code
    for note in notes:
        print(f'pr_state.py: {note}', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))

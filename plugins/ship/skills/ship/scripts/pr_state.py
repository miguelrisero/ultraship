#!/usr/bin/env python3
"""Read the state, checks and review threads of one pull request as one JSON snapshot.

Usage:
  pr_state.py snapshot <PR URL or number>
  pr_state.py required <owner/repo> <base branch>

`snapshot` uses the first usable source:
1. The BetterCoding server cache, when its answer is at most 180 seconds old.
2. GitHub: one `gh api graphql` call with QUERY. A list with more than 100 items adds one call per page.
`required` prints the base branch's required contexts, one per line, from a one-hour cache or from GitHub.
PR_STATE_SOURCE=github skips the server cache and the required-context cache.
Exit 0 with the answer; 4 with a reason on a hard error; 75 on a temporary error (HTTP 5xx or 429,
a rate limit, a network error or a timeout); 64 on a usage error. The reason goes to stderr.
references/pr-state.md documents the snapshot fields.
"""
from datetime import datetime, timezone
import grp
import http.client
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

# The BetterCoding server sends this text verbatim; keep it byte for byte equal to references/pr-state.md.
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
      mergeable
      mergeStateStatus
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
                    checkSuite { workflowRun { databaseId createdAt event } }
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
            checkSuites(first: 100) { pageInfo { hasNextPage endCursor } nodes { status conclusion workflowRun { databaseId createdAt event } } }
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
REQUIRED_MAX_AGE = 3600
MAX_PAGES = 20
HARD, TEMPORARY = 4, 75
# Fixed gh and GitHub phrases only: an error text also carries repository and branch names.
TEMPORARY_TEXT = re.compile(r'HTTP 5[0-9]{2}|HTTP 429|rate limit|RATE_LIMITED|i/o timeout|connection (refused|reset)'
                            r'|internet connection|TLS handshake|unexpected EOF|something went wrong', re.I)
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


def check_rows(nodes):
    rows = []
    for node in nodes:
        if node['__typename'] == 'CheckRun':
            run = (node['checkSuite'] or {}).get('workflowRun') or {}
            state = node['conclusion'] if node['status'] == 'COMPLETED' else node['status']
            rows.append({'name': node['name'], 'kind': 'check', 'status': node['status'],
                         'conclusion': node['conclusion'], 'bucket': BUCKETS.get(state, 'pending'),
                         'isRequired': node['isRequired'], 'startedAt': node['startedAt'], 'link': node['detailsUrl'],
                         'runId': run.get('databaseId'), 'runCreatedAt': run.get('createdAt'),
                         'runEvent': run.get('event')})
        elif node['__typename'] == 'StatusContext':
            rows.append({'name': node['context'], 'kind': 'status', 'status': node['state'], 'conclusion': None,
                         'bucket': BUCKETS.get(node['state'], 'pending'), 'isRequired': node['isRequired'],
                         'startedAt': node['createdAt'], 'link': node['targetUrl'], 'runId': None,
                         'runCreatedAt': None, 'runEvent': None})
    # Keep the newest report of each check, as `gh pr checks` does.
    # shortcut: the shared query reads no workflow name, so same-named jobs of two workflows with one event collapse
    # to the newest; add `workflow { name }` to the query to keep both.
    seen, unique = set(), []
    for row in sorted(rows, key=lambda row: row['startedAt'] or '', reverse=True):
        key = (row['kind'], row['name'], row['runEvent'])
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
        'mergeable': pr['mergeable'], 'mergeStateStatus': pr['mergeStateStatus'], 'mergedAt': pr['mergedAt'],
        'mergeCommitOid': (pr['mergeCommit'] or {}).get('oid'),
        'readyAt': ready[-1]['createdAt'] if ready else None,
        'rollupState': rollup['state'] if rollup else None,
        'checks': check_rows(contexts['nodes']),
        # A workflow run that fails at startup has a check suite and no check run.
        'suites': [{'status': suite['status'], 'conclusion': suite['conclusion'],
                    'runId': (suite['workflowRun'] or {}).get('databaseId'),
                    'runCreatedAt': (suite['workflowRun'] or {}).get('createdAt'),
                    'runEvent': (suite['workflowRun'] or {}).get('event')} for suite in suites['nodes']],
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


def trusted(info, uid, gid, user, group_lookup):
    """True when the entry is the user's own, is no symbolic link, and no other user can write it."""
    if stat.S_ISLNK(info.st_mode) or info.st_uid != uid or info.st_mode & stat.S_IWOTH:
        return False
    if not info.st_mode & stat.S_IWGRP:
        return True
    # A group-writable entry is safe only in the user's own private group.
    try:
        group = group_lookup(info.st_gid)
    except KeyError:
        return False
    return info.st_gid == gid and user is not None and group.gr_name == user and not set(group.gr_mem) - {user}


def private_text(folder, name):
    """Read folder/name only when both pass trusted(); return None otherwise. A shared /tmp lets others plant files."""
    uid, gid, user = owner_identity()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        folder_fd = os.open(folder, flags | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        if not trusted(os.fstat(folder_fd), uid, gid, user, grp.getgrgid):
            return None
        # O_NOFOLLOW plus fstat of the open file leave no gap between the check and the read.
        with os.fdopen(os.open(name, flags, dir_fd=folder_fd)) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not trusted(info, uid, gid, user, grp.getgrgid):
                return None
            return handle.read(4096)
    except (OSError, ValueError):
        return None
    finally:
        os.close(folder_fd)


def server_base():
    if os.environ.get('BC_BACKEND_URL'):
        return os.environ['BC_BACKEND_URL'].rstrip('/')
    port = os.environ.get('BACKEND_PORT', '')
    if not port:
        text = private_text(Path(os.environ.get('TMPDIR') or '/tmp', 'bettercoding'), 'bettercoding.port')
        try:
            value = json.loads(text)
            port = str(value['main_port'] if isinstance(value, dict) else value)
        except (ValueError, KeyError, TypeError):
            return None
    return f'http://127.0.0.1:{port}' if re.fullmatch(r'[1-9][0-9]{0,4}', port) else None


def access_header():
    """Return the access header name and value, or None. Never print or log the value."""
    folder = os.environ.get('BC_DATA_DIR') or os.path.join(os.path.expanduser('~'), '.local/share/bettercoding')
    line = (private_text(folder, 'access-token.header') or '').strip()
    name, _, value = line.partition(':')
    if name.strip().casefold() != 'authorization' or not value.strip() or re.search(r'[\r\n]', line):
        return None
    return 'Authorization', value.strip()


def polled_time(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def server_snapshot(owner, repo, number):
    """Return the server's snapshot, or None when it is absent, unusable or older than SERVER_MAX_AGE."""
    base = server_base()
    if not base:
        return None
    request = urllib.request.Request(f'{base}/api/pull-requests/{quote(owner)}/{quote(repo)}/{number}',
                                     headers={'Accept': 'application/json'})
    if urlsplit(base).hostname == '127.0.0.1':
        header = access_header()
        if header:
            request.add_header(*header)
    try:
        with OPENER.open(request, timeout=5) as response:
            answer = json.load(response)
        if time.time() - polled_time(answer['polled_at']) > SERVER_MAX_AGE:
            return None
        snapshot = normalize(answer['pull_request'], 'bettercoding', answer['polled_at'], answer.get('rate_limit'))
        if (snapshot['number'] != number or snapshot['url'].casefold()
                != f'https://github.com/{owner}/{repo}/pull/{number}'.casefold()):
            return None
        return snapshot
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, http.client.HTTPException,
            ReadError):
        return None


def graphql(query, owner, repo, number, **cursors):
    argv = ['gh', 'api', 'graphql', '-f', f'query={query}', '-f', f'owner={owner}', '-f', f'repo={repo}',
            '-F', f'number={number}']
    for name, value in cursors.items():
        if value:
            argv += ['-f', f'{name}={value}']
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired:
        raise ReadError(TEMPORARY, 'the GitHub read timed out after 45 seconds') from None
    except OSError as error:
        raise ReadError(HARD, f'gh could not run: {error.strerror}') from None
    try:
        answer = json.loads(done.stdout)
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
    pr = (answer['data'].get('repository') or {}).get('pullRequest')
    if not pr:
        raise ReadError(HARD, f'PR not found: {owner}/{repo}#{number}')
    return pr, answer['data'].get('rateLimit') or {}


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
            current[name]['nodes'] += fresh[name]['nodes'] if fresh[name] else []
            current[name]['pageInfo'] = fresh[name]['pageInfo'] if fresh[name] else {'hasNextPage': False}
    return normalize(pr, 'github', now_utc(), {**rate, 'cost': cost} if rate else None)


def snapshot(reference):
    owner, repo, number = pr_reference(reference)
    if os.environ.get('PR_STATE_SOURCE') != 'github':
        cached = server_snapshot(owner, repo, number)
        if cached:
            return cached
    try:
        return github_snapshot(owner, repo, number)
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ReadError(HARD, f'the GitHub answer lacks an expected field: {type(error).__name__} {error}') from None


def gh_api_lines(path, jq, what, paginate=False, absent=None):
    argv = ['gh', 'api', path, *(['--paginate'] if paginate else []), '--jq', jq]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired:
        raise ReadError(TEMPORARY, f'{what} read timed out after 45 seconds') from None
    except OSError as error:
        raise ReadError(HARD, f'{what} read failed: gh could not run: {error.strerror}') from None
    if done.returncode:
        if absent and 'HTTP 404' in done.stderr and re.search(absent, done.stderr):
            return []
        lines = done.stderr.strip().splitlines()
        raise ReadError(TEMPORARY if TEMPORARY_TEXT.search(done.stderr) else HARD,
                        f'{what} read failed: ' + (lines[0] if lines else f'gh exited {done.returncode}'))
    return [line for line in done.stdout.splitlines() if line]


def required(repo, base):
    """Return the base branch's required contexts from classic protection and branch rules."""
    owner, name = repo.split('/')
    folder = Path(os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local/state'),
                  'ultraship/pr-state')
    cache = folder / f'required-{owner}-{name}-{quote(base, safe="")}.json'
    if os.environ.get('PR_STATE_SOURCE') != 'github':
        try:
            kept = json.loads(cache.read_text())
            # Two repositories can share a file name, so the file names its repository and base.
            if (kept['repo'] == repo and kept['base'] == base
                    and 0 <= time.time() - kept['fetched_at'] < REQUIRED_MAX_AGE):
                return kept['contexts']
        except (OSError, ValueError, KeyError, TypeError):
            pass
    branch = quote(base, safe='')
    # Only a 404 for absent classic protection means an empty classic set; every other error is unknown.
    contexts = gh_api_lines(f'repos/{repo}/branches/{branch}/protection/required_status_checks', '.contexts[]',
                            'classic protection', absent='Branch not protected|Required status checks not enabled')
    contexts += gh_api_lines(f'repos/{repo}/rules/branches/{branch}',
                             '.[] | select(.type == "required_status_checks") '
                             '| .parameters.required_status_checks[].context', 'branch rules', paginate=True)
    contexts = sorted(set(contexts))
    temporary = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', dir=folder, prefix='.required-', delete=False) as handle:
            temporary = handle.name
            json.dump({'repo': repo, 'base': base, 'fetched_at': time.time(), 'contexts': contexts}, handle)
        os.replace(temporary, cache)
    except OSError:
        if temporary:  # The cache only saves reads; a failed write leaves no file behind.
            Path(temporary).unlink(missing_ok=True)
    return contexts


def main(argv):
    try:
        if len(argv) == 3 and argv[1] == 'snapshot':
            print(json.dumps(snapshot(argv[2]), indent=1))
        elif (len(argv) == 4 and argv[1] == 'required' and re.fullmatch(rf'{NAME}/{NAME}', argv[2])
              and argv[3]):
            for context in required(argv[2], argv[3]):
                print(context)
        else:
            print('usage: pr_state.py snapshot <PR URL or number> | required <owner/repo> <base branch>',
                  file=sys.stderr)
            return 64
    except ReadError as error:
        print(f'pr_state.py: {error}', file=sys.stderr)
        return error.code
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))

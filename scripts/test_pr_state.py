"""pr_state.py turns one GraphQL answer, from live GitHub or an opt-in BetterCoding cache, into one PR snapshot."""
import contextlib
import copy
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'plugins/ship/skills/ship/scripts/pr_state.py'
RECORDED = json.loads((ROOT / 'scripts/fixtures/pr_state_10654.json').read_text())
URL = 'https://github.com/bettergroupinc/patricia-monorepo/pull/10654'
HEAD = 'ce3e3e91e0eb03c862f7d5eadedc129d9e1a8894'
TOKEN = 'Bearer test-access-value-7f3a'
TABLE_HEADER = '  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n'
spec = importlib.util.spec_from_file_location('pr_state', SCRIPT)
pr_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_state)


def recorded_pr():
    return copy.deepcopy(RECORDED['data']['repository']['pullRequest'])


def commit_of(pr):
    return pr['commits']['nodes'][0]['commit']


def contexts(pr):
    return commit_of(pr)['statusCheckRollup']['contexts']


def check_run(name, status='COMPLETED', conclusion='SUCCESS', started='2026-12-07T02:47:00Z', event='pull_request',
              run=1, required=False, workflow='CI'):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'startedAt': started, 'detailsUrl': f'https://github.com/o/r/actions/runs/{run}/job/1',
            'isRequired': required,
            'checkSuite': {'workflowRun': {'databaseId': run, 'createdAt': '2026-12-07T02:46:00Z', 'event': event,
                                           'workflow': {'name': workflow}}}}


def rest(body, status='200 OK', **headers):
    """What `gh api --include` prints for one REST answer: exit 1 and `gh: HTTP <code>` above 299, as gh does."""
    code = int(status.split()[0])
    head = ''.join(f'{name.replace("_", "-")}: {value}\r\n' for name, value in headers.items())
    return (int(code > 299), f'HTTP/2.0 {status}\n{head}\r\n' + ('' if body is None else json.dumps(body)),
            f'gh: HTTP {code}\n' if code > 299 else '')


def utc(epoch):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))


def socket_line(address, port, state='0A', uid=None):
    uid = os.getuid() if uid is None else uid
    return (f'   0: {address}:{port:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000 {uid:>5}'
            '        0 12345 1 0000000000000000 100 0 0 10 0\n')


class Server:
    """A local BetterCoding stand-in: each request gets the configured answer; requests record their headers."""

    def __init__(self):
        self.status, self.body, self.location, self.requests = 200, b'', None, []
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append((self.path, dict(self.headers)))
                self.send_response(owner.status)
                if owner.location:
                    self.send_header('Location', owner.location)
                self.send_header('Content-Length', str(len(owner.body)))
                self.end_headers()
                self.wfile.write(owner.body)

            def log_message(self, *args):
                pass

        self.http = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, pr=None, age=10, **overrides):
        body = {'source': 'bettercoding', 'polled_at': utc(time.time() - age), 'head_sha': HEAD,
                'pull_request': recorded_pr() if pr is None else pr, 'rate_limit': {'cost': 1}, **overrides}
        self.status, self.body = 200, json.dumps(body).encode()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class PrStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / 'data').mkdir(mode=0o700)
        self.header = self.tmp / 'data/access-token.header'
        self.header.write_text(f'Authorization: {TOKEN}\n')
        self.header.chmod(0o600)
        env = {key: value for key, value in os.environ.items()
               if key not in ('BC_BACKEND_URL', 'BACKEND_PORT', 'PR_STATE_SOURCE', 'GH_REPO')}
        env.update(TMPDIR=str(self.tmp), BC_DATA_DIR=str(self.tmp / 'data'), XDG_STATE_HOME=str(self.tmp / 'state'))
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.calls, self.queues = [], {}
        self.enterContext(patch.object(pr_state.subprocess, 'run', side_effect=self.fake_run))

    def queue(self, kind, *answers):
        """Each answer is (exit code, stdout, stderr), a JSON-ready object for stdout, or an exception."""
        self.queues[kind] = list(answers)

    def fake_run(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == 'git':
            return subprocess.CompletedProcess(argv, 0, 'git@github.com:bettergroupinc/patricia-monorepo.git\n', '')
        kind = ('graphql' if argv[2] == 'graphql' else 'runs' if '/actions/runs' in argv[2]
                else 'classic' if '/protection/' in argv[2] else 'rules')
        answers = self.queues.get(kind) or [(1, '', 'unexpected call')]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, BaseException):
            raise answer
        if not isinstance(answer, tuple):
            answer = (0, json.dumps(answer), '')
        return subprocess.CompletedProcess(argv, *answer)

    def gh_calls(self):
        return [argv for argv in self.calls if argv[0] == 'gh']

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pr_state.main(['pr_state.py', *args])
        return code, out.getvalue(), err.getvalue()

    def snapshot(self, reference=URL, since=None):
        code, out, err = self.run_main('snapshot', reference, *(['--cache-since', str(since)] if since is not None
                                                                else []))
        self.assertEqual(code, 0, err)
        # Check without printing: a failed assertion message would show the header value.
        self.assertFalse('test-access-value' in out + err, 'the output shows the access header')
        self.stderr = err
        return json.loads(out)

    def server(self):
        server = Server()
        self.addCleanup(server.close)
        os.environ['BC_BACKEND_URL'] = f'http://127.0.0.1:{server.port}'
        return server

    def port_file(self, port):
        folder = self.tmp / 'bettercoding'
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / 'bettercoding.port'
        path.write_text(json.dumps({'main_port': port}))
        path.chmod(0o600)
        return path

    def test_pages_add_only_cursors_to_the_query(self):
        self.assertEqual(pr_state.QUERY.count('databaseId createdAt event workflow { name } }'), 2)
        paged = pr_state.PAGED_QUERY
        for added in (', $contextsAfter: String, $suitesAfter: String, $threadsAfter: String',
                      ', after: $contextsAfter', ', after: $suitesAfter', ', after: $threadsAfter'):
            self.assertEqual(paged.count(added), 1, added)
            paged = paged.replace(added, '')
        self.assertEqual(paged, pr_state.QUERY)

    def test_snapshot_carries_the_workflow_file_and_run_head(self):
        answer = copy.deepcopy(RECORDED)
        pr = answer['data']['repository']['pullRequest']
        row = next(node for node in contexts(pr)['nodes'] if node.get('conclusion') == 'SKIPPED')
        suite = row['checkSuite']
        suite['commit'] = {'oid': 'def4560000000000000000000000000000000000'}
        suite['workflowRun']['file'] = {'path': '.github/workflows/security.yml', 'repositoryName': 'owner/repo'}
        self.queue('graphql', answer)
        check = next(check for check in self.snapshot()['checks'] if check['name'] == row['name'])
        self.assertEqual((check['runPath'], check['runRepo'], check['runHead']),
                         ('.github/workflows/security.yml', 'owner/repo', suite['commit']['oid']))

    def test_recorded_answer_becomes_the_snapshot(self):
        self.queue('graphql', RECORDED)
        snapshot = self.snapshot()
        self.assertEqual(self.gh_calls(), [['gh', 'api', 'graphql', '-f', 'query=' + pr_state.QUERY,
                                            '-f', 'owner=bettergroupinc', '-f', 'repo=patricia-monorepo',
                                            '-F', 'number=10654', '--include']])
        self.assertEqual({key: snapshot[key] for key in (
            'source', 'url', 'number', 'state', 'isDraft', 'headRefOid', 'baseRefName', 'mergeable',
            'mergeStateStatus', 'mergedAt', 'mergeCommitOid', 'readyAt', 'rollupState', 'threads', 'rateLimit')}, {
            'source': 'github', 'url': URL, 'number': 10654, 'state': 'OPEN', 'isDraft': True, 'headRefOid': HEAD,
            'baseRefName': 'main', 'mergeable': 'UNKNOWN', 'mergeStateStatus': 'UNKNOWN', 'mergedAt': None,
            'mergeCommitOid': None, 'readyAt': None, 'rollupState': 'SUCCESS', 'threads': [],
            'rateLimit': {'cost': 1, 'remaining': 2826, 'resetAt': '2026-12-07T04:23:21Z'}})
        self.assertRegex(snapshot['polled_at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        checks = {check['name']: check for check in snapshot['checks']}
        self.assertEqual({name: (check['bucket'], check['isRequired']) for name, check in checks.items()}, {
            'security / Secrets (TruffleHog)': ('pass', True), 'security / Secrets (gitleaks)': ('skipping', False),
            'Commit stage tests': ('pass', True), 'Dispatch Better Review automatic review': ('skipping', False),
            'Vercel Preview Comments': ('pass', False), 'Vercel \u2013 patricia-app': ('pass', False)})
        self.assertEqual(checks['Commit stage tests'], {
            'name': 'Commit stage tests', 'kind': 'check', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
            'bucket': 'pass', 'isRequired': True, 'startedAt': '2026-12-07T02:47:41Z',
            'link': 'https://github.com/bettergroupinc/patricia-monorepo/actions/runs/47737917035/job/146362200167',
            'runId': 47737917035, 'runCreatedAt': '2026-12-07T02:47:04Z', 'runEvent': 'pull_request',
            'workflow': 'Commit stage'})
        self.assertIsNone(checks['Vercel Preview Comments']['runId'])
        self.assertIsNone(checks['Vercel Preview Comments']['workflow'])
        self.assertEqual(snapshot['suites'], [
            {'status': 'COMPLETED', 'conclusion': conclusion, 'runId': run,
             'runCreatedAt': run and '2026-12-07T02:47:04Z', 'runEvent': run and 'pull_request', 'workflow': name}
            for conclusion, run, name in (('SKIPPED', 47737917081, 'Better Review'), ('SUCCESS', 47737917390, 'Security'),
                                          ('SUCCESS', 47737917035, 'Commit stage'), ('SUCCESS', None, None))])
        status = checks['Vercel \u2013 patricia-app']
        self.assertEqual((status['kind'], status['status'], status['conclusion'], status['startedAt']),
                         ('status', 'SUCCESS', None, '2026-12-07T02:48:07Z'))

    def test_run_skips_keep_a_skip_that_a_newer_report_hides(self):
        nodes = [check_run('scan', conclusion='SKIPPED', started='2026-12-07T02:47:00Z', run=1),
                 check_run('scan', conclusion='SUCCESS', started='2026-12-07T03:47:00Z', run=2)]
        self.assertEqual([row['runId'] for row in pr_state.check_rows(nodes)], [2])
        self.assertEqual([row['runId'] for row in pr_state.run_skip_rows(nodes)], [1])

    def test_buckets_follow_gh_and_keep_the_newest_report(self):
        cases = {'SUCCESS': 'pass', 'SKIPPED': 'skipping', 'NEUTRAL': 'skipping', 'FAILURE': 'fail',
                 'TIMED_OUT': 'fail', 'ACTION_REQUIRED': 'fail', 'CANCELLED': 'cancel', 'STARTUP_FAILURE': 'pending'}
        nodes = [check_run(name, conclusion=name) for name in cases]
        nodes += [check_run('queued', status='QUEUED', conclusion=None, started=None),
                  check_run('running', status='IN_PROGRESS', conclusion=None)]
        nodes += [{'__typename': 'StatusContext', 'context': state, 'state': state, 'targetUrl': 'https://x',
                   'createdAt': '2026-12-07T02:47:00Z', 'isRequired': False}
                  for state in ('PENDING', 'EXPECTED', 'ERROR', 'FAILURE')]
        # A newer report of the same check, workflow and event replaces an older one; another event or another
        # workflow keeps its own report.
        nodes += [check_run('build', conclusion='FAILURE', started='2026-12-07T01:00:00Z', run=2),
                  check_run('build', conclusion='SUCCESS', started='2026-12-07T03:00:00Z', run=3),
                  check_run('build', conclusion='CANCELLED', started='2026-12-07T02:00:00Z', run=4, event='push'),
                  check_run('build', conclusion='FAILURE', started='2026-12-07T02:30:00Z', run=7, workflow='Deploy')]
        # A queued re-run has no start time; it counts as newer than an earlier pass.
        nodes += [check_run('lint', started='2026-12-07T03:00:00Z', run=5),
                  check_run('lint', status='QUEUED', conclusion=None, started=None, run=6)]
        buckets = {(row['kind'], row['name'], row['runId']): row['bucket'] for row in pr_state.check_rows(nodes)}
        expected = {('check', name, 1): bucket for name, bucket in cases.items()}
        expected.update({('check', 'queued', 1): 'pending', ('check', 'running', 1): 'pending',
                         ('status', 'PENDING', None): 'pending', ('status', 'EXPECTED', None): 'pending',
                         ('status', 'ERROR', None): 'fail', ('status', 'FAILURE', None): 'fail',
                         ('check', 'build', 3): 'pass', ('check', 'build', 4): 'cancel',
                         ('check', 'build', 7): 'fail', ('check', 'lint', 6): 'pending'})
        self.assertEqual(buckets, expected)

    def test_merge_ready_and_thread_fields(self):
        pr = recorded_pr()
        pr.update(state='MERGED', mergedAt='2026-12-07T05:00:00Z', mergeCommit={'oid': 'f00d'},
                  timelineItems={'nodes': [{'createdAt': '2026-12-07T04:00:00Z'}]})
        pr['reviewThreads']['nodes'] = [
            {'id': 'PRRT_a', 'isResolved': False, 'path': 'a.py', 'line': 3,
             'comments': {'nodes': [{'author': {'login': 'betterreview'}}]}},
            {'id': 'PRRT_b', 'isResolved': True, 'path': 'b.py', 'line': None, 'comments': {'nodes': [{'author': None}]}}]
        snapshot = pr_state.normalize(pr, 'github', 'now', None)
        self.assertEqual((snapshot['state'], snapshot['mergedAt'], snapshot['mergeCommitOid'], snapshot['readyAt']),
                         ('MERGED', '2026-12-07T05:00:00Z', 'f00d', '2026-12-07T04:00:00Z'))
        self.assertEqual(snapshot['threads'], [
            {'id': 'PRRT_a', 'isResolved': False, 'path': 'a.py', 'line': 3, 'author': 'betterreview'},
            {'id': 'PRRT_b', 'isResolved': True, 'path': 'b.py', 'line': None, 'author': None}])
        commit_of(pr)['statusCheckRollup'] = None
        snapshot = pr_state.normalize(pr, 'github', 'now', None)
        self.assertEqual((snapshot['checks'], snapshot['rollupState']), ([], None))

    def test_a_moved_head_or_a_vanished_list_is_a_temporary_error(self):
        moved = copy.deepcopy(RECORDED)
        commit_of(moved['data']['repository']['pullRequest'])['oid'] = 'f00d'
        first, page_moved = copy.deepcopy(RECORDED), copy.deepcopy(RECORDED)
        contexts(first['data']['repository']['pullRequest'])['pageInfo'] = {'hasNextPage': True, 'endCursor': 'C1'}
        page_moved['data']['repository']['pullRequest']['headRefOid'] = 'f00d'
        vanished = copy.deepcopy(RECORDED)
        commit_of(vanished['data']['repository']['pullRequest'])['statusCheckRollup'] = None
        for name, answers, reason in (('head moved in the answer', [moved], 'the PR head moved during the read'),
                                      ('head moved between pages', [first, page_moved],
                                       'the PR head moved during the read'),
                                      ('list vanished between pages', [first, vanished],
                                       'a list vanished during paging')):
            with self.subTest(name=name):
                self.queue('graphql', *answers)
                code, out, err = self.run_main('snapshot', URL)
                self.assertEqual((code, out), (75, ''), err)
                self.assertEqual(err, f'pr_state.py: {reason}\n')

    def ready_case(self, status='CLEAN'):
        record = {'source': 'fixed', 'revision': 'a' * 64, 'org.allow': ['bettergroupinc'],
                  'merge.method': 'ready', 'review.bot': '', 'tracker': ''}
        binding = {'site': record, 'site_sha256': record['revision']}
        names = ('clean', 'pushed', 'ci', 'completion_review', 'review_coverage', 'threads', 'claim_rows',
                 'integration', 'planning', 'protected_review', 'browser')
        board = {'binding': binding, 'repository': 'bettergroupinc/patricia-monorepo', 'url': URL,
                 'number': 10654, 'head': HEAD, 'base': 'main',
                 'required': ['security / Secrets (TruffleHog)', 'Commit stage tests'],
                 'blocker': 'maintainer-approval' if status == 'BLOCKED' else 'none',
                 'facts': {name: {'head': HEAD, 'result': 'pass'} for name in names}}
        answer = copy.deepcopy(RECORDED)
        pr = answer['data']['repository']['pullRequest']
        pr.update(isDraft=False, mergeable='MERGEABLE', mergeStateStatus=status)
        if status == 'BLOCKED':
            pr['reviewDecision'] = 'REVIEW_REQUIRED'
        return board, answer

    def run_ready(self, board, answer, *, candidate=None, expect=4):
        path = self.tmp / 'board.json'
        path.write_text(json.dumps(board) if isinstance(board, dict) else board)
        site = pr_state.load_site()
        if candidate is None:
            candidate = self.ready_case()[0]['binding']
        self.queue('graphql', answer)
        with patch.object(pr_state, 'load_site', return_value=site), patch.object(
                site, 'discover', return_value=candidate) as discover:
            code, out, err = self.run_main('ready', str(path))
        self.assertEqual(code, expect, err)
        if expect:
            self.assertEqual(out, '')
            self.assertTrue(err)
        else:
            self.assertEqual(err, '')
            self.assertEqual(out.splitlines(), ['pull request ready', URL, HEAD,
                                                 'The customer maintainer merges this pull request.'])
            discover.assert_called_once_with()
        return discover

    def test_ready_mergeability_matrix(self):
        states = ('CLEAN', 'BLOCKED', 'BEHIND', 'DIRTY', 'UNKNOWN', 'UNSTABLE', 'HAS_HOOKS', 'DRAFT')
        self.assertEqual(set(pr_state.MERGE_STATES), set(states))
        for mergeable in ('MERGEABLE', 'CONFLICTING', 'UNKNOWN', None, 'future'):
            for status in (*states, None, 'future'):
                with self.subTest(mergeable=mergeable, status=status):
                    board, answer = self.ready_case(status)
                    answer['data']['repository']['pullRequest']['mergeable'] = mergeable
                    passes = mergeable == 'MERGEABLE' and status in ('CLEAN', 'BLOCKED')
                    self.run_ready(board, answer, expect=0 if passes else 4)
        for status, blocker in (('CLEAN', 'maintainer-approval'), ('BLOCKED', 'none'), ('BLOCKED', 'unknown')):
            board, answer = self.ready_case(status)
            self.run_ready(dict(board, blocker=blocker), answer)

    def test_ready_requires_live_confirmation_of_the_approval_blocker(self):
        board, answer = self.ready_case('BLOCKED')
        self.run_ready(board, answer, expect=0)
        self.assertIn('reviewDecision', pr_state.QUERY.split())
        pr = answer['data']['repository']['pullRequest']
        del pr['reviewDecision']
        self.run_ready(board, answer).assert_not_called()
        for decision in (None, 'APPROVED', 'CHANGES_REQUESTED', 'unknown'):
            with self.subTest(decision=decision):
                pr['reviewDecision'] = decision
                self.run_ready(board, answer).assert_not_called()

    def test_ready_holds_on_unexpected_site_loader_failure(self):
        with patch.object(pr_state, 'load_site', side_effect=RuntimeError('private diagnostic')):
            self.assertEqual(self.run_main('ready', 'board.json'),
                             (4, '', 'pr_state.py: Hold: cannot load the site reader\n'))
        self.assertEqual(self.gh_calls(), [])

    def test_ready_refuses_cache_options_before_loading_the_board(self):
        with patch.object(pr_state, 'ready') as ready:
            for args in (('--cache-since',), ('--cache-since=0',), ('board.json', '--cache-since', '0')):
                with self.subTest(args=args):
                    code, out, err = self.run_main('ready', *args)
                    self.assertEqual((code, out), (64, ''))
                    self.assertIn('usage:', err)
            ready.assert_not_called()

    def test_ready_requires_each_board_condition_at_the_pushed_head_even_for_approval(self):
        board, answer = self.ready_case('BLOCKED')
        for name in board['facts']:
            for replacement in (None, {'head': 'b' * 40, 'result': 'pass'}, {'head': HEAD, 'result': 'failed'},
                                {'head': HEAD, 'result': 'unknown'}, {'head': HEAD, 'result': 'inapplicable'}):
                with self.subTest(name=name, replacement=replacement):
                    facts = board['facts'].copy()
                    if replacement is None:
                        del facts[name]
                    else:
                        facts[name] = replacement
                    excluded = (name in ('integration', 'planning', 'protected_review', 'browser')
                                and replacement and replacement['result'] == 'inapplicable')
                    self.run_ready(dict(board, facts=facts), answer, expect=0 if excluded else 4)

    def test_ready_refuses_invalid_or_inconsistent_boards_before_reading_github(self):
        board, answer = self.ready_case()
        for name in board:
            partial = board.copy()
            del partial[name]
            self.run_ready(partial, answer)
        for field, value in (('head', 'abc'), ('repository', 'bettergroupinc/other'), ('url', URL + '/'),
                             ('number', 10654.0), ('binding', {}), ('extra', True)):
            self.run_ready({**board, field: value}, answer)
        for field, value in (('org.allow', ['other']), ('merge.method', 'queue')):
            bound = copy.deepcopy(board['binding'])
            bound['site'][field] = value
            self.run_ready(dict(board, binding=bound), answer, candidate=bound)
        self.run_ready(dict(board, binding={'site': {'source': 'absent'},
                                           'site_sha256': pr_state.load_site().ABSENT_DIGEST}), answer)
        self.run_ready('{"head":"bad",' + json.dumps(board)[1:], answer)
        self.run_ready('[]', answer)
        self.assertEqual(self.gh_calls(), [])

    def test_ready_rechecks_site_after_live_head_and_holds_on_movement(self):
        board, answer = self.ready_case()
        other = 'b' * 40
        moved = copy.deepcopy(answer)
        pr = moved['data']['repository']['pullRequest']
        pr['headRefOid'] = commit_of(pr)['oid'] = other
        self.run_ready(board, moved)
        changed = copy.deepcopy(board['binding'])
        changed['site']['revision'] = changed['site_sha256'] = 'b' * 64
        site = pr_state.load_site()
        with patch.object(pr_state, 'load_site', return_value=site), patch.object(
                site, 'discover', side_effect=site.Hold('unavailable')):
            self.queue('graphql', answer)
            code, out, err = self.run_main('ready', str(self.tmp / 'board.json'))
            self.assertEqual((code, out), (4, ''))
            self.assertIn('unavailable', err)
        self.calls.clear()
        current = copy.deepcopy(board['binding'])
        snapshot = pr_state.snapshot

        def move_site(reference):
            live = snapshot(reference)
            current.update(changed)
            return live

        with patch.object(pr_state, 'snapshot', side_effect=move_site) as read:
            self.run_ready(board, answer, candidate=current).assert_called_once_with()
            read.assert_called_once_with(URL)
        self.assertEqual(len(self.gh_calls()), 1)
        self.run_ready(board, answer, candidate={'site': {'source': 'absent'}, 'site_sha256': site.ABSENT_DIGEST})
        self.run_ready(board, (1, '', 'HTTP 502'), expect=75)

    def test_ready_rejects_live_contradictions(self):
        board, answer = self.ready_case()
        for field, value in (('url', URL.replace('patricia-monorepo', 'other')), ('number', 10655),
                             ('isDraft', True), ('isDraft', 0), ('state', 'CLOSED'), ('state', 'MERGED'),
                             ('mergedAt', 'now'), ('mergeCommit', {'oid': HEAD}), ('baseRefName', 'other')):
            with self.subTest(field=field, value=value):
                bad = copy.deepcopy(answer)
                bad['data']['repository']['pullRequest'][field] = value
                self.run_ready(board, bad)
        self.run_ready(dict(board, required=[]), answer)
        pr = answer['data']['repository']['pullRequest']
        for field in ('mergeable', 'mergeStateStatus', 'headRefOid', 'state', 'isDraft', 'number', 'url'):
            saved = pr.pop(field)
            self.run_ready(board, answer)
            pr[field] = saved
        pr['reviewThreads']['nodes'] = [{'id': 'new', 'isResolved': False, 'path': 'a', 'line': 1,
                                         'comments': {'nodes': []}}]
        self.run_ready(board, answer)
        pr['reviewThreads']['nodes'].clear()
        commit_of(pr)['statusCheckRollup']['state'] = 'PENDING'
        self.run_ready(board, answer)
        commit_of(pr)['statusCheckRollup']['state'] = 'SUCCESS'
        contexts(pr)['nodes'] = [check_run(name, required=True, conclusion='FAILURE') for name in board['required']]
        self.run_ready(board, answer)
        board['required'] = []
        contexts(pr)['nodes'] = [check_run('unprotected')]
        self.run_ready(board, answer, expect=0)
        commit_of(pr)['checkSuites']['nodes'][0]['status'] = 'IN_PROGRESS'
        self.run_ready(board, answer)
        contexts(pr)['nodes'] = []
        self.run_ready(board, answer)

    def test_ready_uses_live_graphql_despite_two_successful_caches(self):
        board, answer = self.ready_case()
        self.assertEqual(pr_state.state_folder(), self.tmp / 'state/ultraship/pr-state')
        self.run_ready(board, answer, expect=0)
        self.calls.clear()
        since = int(time.time()) - 60
        self.assertEqual(self.snapshot(since=since)['mergeStateStatus'], 'CLEAN')
        server = self.server()
        server.answer(pr=answer['data']['repository']['pullRequest'])
        self.assertEqual(self.snapshot(since=since)['source'], 'bettercoding')
        self.assertEqual(self.gh_calls(), [])
        answer['data']['repository']['pullRequest']['mergeStateStatus'] = 'DIRTY'
        with patch.object(pr_state, 'snapshot', wraps=pr_state.snapshot) as read:
            self.run_ready(board, answer)
            read.assert_called_once_with(URL)
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(len(self.gh_calls()), 1)
        self.assertIn('query=' + pr_state.QUERY, self.gh_calls()[0])

    def test_default_read_is_live_even_with_a_fresh_server_answer(self):
        server = self.server()
        server.answer()
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot()['source'], 'github')
        self.assertEqual(server.requests, [])

    def test_fresh_server_answer_after_cache_since_needs_no_github_read(self):
        server = self.server()
        server.answer()
        snapshot = self.snapshot(since=int(time.time()) - 60)
        self.assertEqual((snapshot['source'], snapshot['headRefOid']), ('bettercoding', HEAD))
        self.assertEqual((self.gh_calls(), self.stderr), ([], ''))
        path, headers = server.requests[0]
        self.assertEqual(path, '/api/pull-requests/bettergroupinc/patricia-monorepo/10654')
        self.assertTrue(headers.get('Authorization') == TOKEN, 'the access header did not arrive')

    def test_server_answer_must_be_rfc_3339_utc_fresh_and_after_cache_since(self):
        server = self.server()
        now = time.time()
        recent = utc(now - 10)
        for name, polled_at, since, expected in (
                ('after cache-since', recent, now - 60, 'bettercoding'),
                ('fraction and +00:00', recent[:-1] + '.250+00:00', now - 60, 'bettercoding'),
                ('2 seconds ahead', utc(now + 2), 0, 'bettercoding'),
                ('before cache-since', recent, now - 5, 'github'),
                ('older than 180 seconds', utc(now - 181), 0, 'github'),
                ('more than 5 seconds ahead', utc(now + 30), 0, 'github'),
                ('another offset', recent[:-1] + '+02:00', 0, 'github'),
                ('no zone', recent[:-1], 0, 'github'),
                ('space separator', recent.replace('T', ' '), 0, 'github'),
                ('epoch number', now - 10, 0, 'github'),
                ('missing', None, 0, 'github'),
                # The pattern accepts these, but no calendar has them.
                ('leap second', '2026-12-07T23:59:60Z', 0, 'github'),
                ('February 30', '2026-02-30T00:00:00Z', 0, 'github')):
            with self.subTest(name=name):
                server.answer(polled_at=polled_at)
                self.queue('graphql', RECORDED)
                self.assertEqual(self.snapshot(since=since)['source'], expected)
                self.assertEqual('server cache refused' in self.stderr, expected == 'github', self.stderr)
                if name in ('leap second', 'February 30'):
                    self.assertIn(f'polled_at {polled_at} is not a real time', self.stderr)

    def test_unusable_server_answers_fall_back_to_github_with_one_reason_line(self):
        server = self.server()
        missing = recorded_pr()
        del missing['mergedAt']
        more = recorded_pr()
        contexts(more)['pageInfo']['hasNextPage'] = True
        more_suites = recorded_pr()
        commit_of(more_suites)['checkSuites']['pageInfo']['hasNextPage'] = True
        other = recorded_pr()
        other['number'] = 1
        moved = recorded_pr()
        commit_of(moved)['oid'] = 'f00d'
        # An answer from a query without `workflow { name }` would merge same-named jobs of two workflows.
        old_check = recorded_pr()
        del contexts(old_check)['nodes'][0]['checkSuite']['workflowRun']['workflow']
        old_suite = recorded_pr()
        del commit_of(old_suite)['checkSuites']['nodes'][0]['workflowRun']['workflow']
        for name, setup, reason in (
                ('check run without a workflow name', lambda: server.answer(old_check), "KeyError 'workflow'"),
                ('suite without a workflow name', lambda: server.answer(old_suite), "KeyError 'workflow'"),
                ('stale', lambda: server.answer(age=181), 'older than 180 s'),
                ('not found', lambda: setattr(server, 'status', 404), 'no usable answer: HTTPError'),
                ('server error', lambda: setattr(server, 'status', 502), 'no usable answer: HTTPError'),
                ('not JSON', lambda: (server.answer(), setattr(server, 'body', b'<html>')),
                 'no usable answer: JSONDecodeError'),
                ('missing key', lambda: server.answer(missing), "KeyError 'mergedAt'"),
                ('next page', lambda: server.answer(more), 'a list has more items'),
                ('next suite page', lambda: server.answer(more_suites), 'a list has more items'),
                ('head moved', lambda: server.answer(moved), 'the PR head moved'),
                ('other PR', lambda: server.answer(other), 'the answer names another PR')):
            with self.subTest(name=name):
                self.calls.clear()
                # The previous subtest's GitHub answer would serve this read from the host-wide cache.
                for path in (self.tmp / 'state/ultraship/pr-state').glob('ci-*.json'):
                    path.unlink()
                server.status, server.body = 200, b'{"registered": true}'
                setup()
                self.queue('graphql', RECORDED)
                snapshot = self.snapshot(since=0)
                self.assertEqual(snapshot['source'], 'github')
                self.assertEqual(len(self.gh_calls()), 1)
                self.assertEqual(len(self.stderr.splitlines()), 1, self.stderr)
                self.assertTrue(self.stderr.startswith('pr_state.py: server cache refused: '), self.stderr)
                self.assertIn(reason, self.stderr)

    def test_server_down_or_redirected_falls_back_without_leaking_the_header(self):
        target = self.server()
        server = self.server()
        server.status, server.location = 302, f'http://127.0.0.1:{target.port}/elsewhere'
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertEqual(target.requests, [])
        server.close()
        os.environ['BC_BACKEND_URL'] = f'http://127.0.0.1:{server.port}'
        self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertIn(f'no listener of this user on 127.0.0.1:{server.port}', self.stderr)

    def test_forced_github_source_skips_the_server(self):
        server = self.server()
        server.answer()
        os.environ['PR_STATE_SOURCE'] = 'github'
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertEqual(server.requests, [])

    def test_server_url_must_name_127_0_0_1_or_localhost(self):
        server = self.server()
        server.answer()
        # localhost names the port only: the reader connects to 127.0.0.1, which the listener check covers.
        os.environ['BC_BACKEND_URL'] = f'http://localhost:{server.port}/'
        self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
        self.assertTrue(server.requests[0][1].get('Authorization') == TOKEN, 'the access header did not arrive')
        other = os.getuid() + 1
        tables = {'tcp': TABLE_HEADER + socket_line('0100007F', server.port, uid=other), 'tcp6': TABLE_HEADER}
        server.requests.clear()
        with patch.object(pr_state, 'socket_tables', return_value=tables):
            self.queue('graphql', RECORDED)
            self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertEqual(server.requests, [])
        for url in (f'https://127.0.0.1:{server.port}', f'http://example.com:{server.port}',
                    f'http://127.0.0.1:{server.port}/api', 'http://127.0.0.1'):
            with self.subTest(url=url):
                os.environ['BC_BACKEND_URL'] = url
                self.queue('graphql', RECORDED)
                self.assertEqual(self.snapshot(since=0)['source'], 'github')
                self.assertEqual(server.requests, [])
                self.assertIn('BC_BACKEND_URL is not http://127.0.0.1:<port> or http://localhost:<port>',
                              self.stderr)

    def test_server_port_comes_from_bc_backend_url_or_the_port_file(self):
        server = self.server()
        server.answer()
        self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
        del os.environ['BC_BACKEND_URL']
        port_file = self.port_file(server.port)
        self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
        port_file.write_text(f'{server.port}\n')
        self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
        # BACKEND_PORT names no server source.
        port_file.unlink()
        os.environ['BACKEND_PORT'] = str(server.port)
        server.requests.clear()
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertEqual(server.requests, [])

    def test_listener_must_belong_to_the_user(self):
        uid, other, port = os.getuid(), os.getuid() + 1, 8080
        v4, v6 = '0100007F', '0000000000000000FFFF00000100007F'
        for name, tcp, tcp6, expected in (
                ('own 127.0.0.1', [socket_line(v4, port)], [], True),
                ('own wildcard', [socket_line('00000000', port)], [], True),
                ('own mapped IPv6', [], [socket_line(v6, port)], True),
                ('other user', [socket_line(v4, port, uid=other)], [], False),
                ('other user on the wildcard', [socket_line(v4, port), socket_line('00000000', port, uid=other)], [],
                 False),
                ('other user on the IPv6 wildcard', [socket_line(v4, port)], [socket_line('0' * 32, port, uid=other)],
                 False),
                ('no listener', [], [], False),
                ('not listening', [socket_line(v4, port, state='01')], [], False),
                ('another port', [socket_line(v4, port + 1)], [], False),
                ('IPv6 loopback only', [], [socket_line('0' * 24 + '01000000', port)], False)):
            with self.subTest(name=name):
                tables = {'tcp': TABLE_HEADER + ''.join(tcp), 'tcp6': TABLE_HEADER + ''.join(tcp6)}
                self.assertEqual(pr_state.listener_owned(port, uid, tables), expected)
        # Another user's listener on the port gets no request and no header.
        server = self.server()
        server.answer()
        tables = {'tcp': TABLE_HEADER + socket_line(v4, server.port, uid=other), 'tcp6': TABLE_HEADER}
        with patch.object(pr_state, 'socket_tables', return_value=tables):
            self.queue('graphql', RECORDED)
            self.assertEqual(self.snapshot(since=0)['source'], 'github')
        self.assertEqual(server.requests, [])
        self.assertEqual(self.stderr,
                         f'pr_state.py: server cache refused: no listener of this user on 127.0.0.1:{server.port}\n')

    def test_trust_rule_for_the_port_and_header_files(self):
        def entry(mode, uid=1000, gid=1000, kind=stat.S_IFREG):
            return SimpleNamespace(st_mode=kind | mode, st_uid=uid, st_gid=gid)

        groups = {1000: SimpleNamespace(gr_name='miguel', gr_mem=[]), 1001: SimpleNamespace(gr_name='dev', gr_mem=[]),
                  1002: SimpleNamespace(gr_name='miguel', gr_mem=['other']),
                  1003: SimpleNamespace(gr_name='miguel', gr_mem=['miguel'])}
        alone = [SimpleNamespace(pw_name='miguel', pw_gid=gid) for gid in (1000, 1001, 1002, 1003)]
        shared = alone + [SimpleNamespace(pw_name='other', pw_gid=1000)]
        for name, info, user_gid, user, accounts, expected in (
                ('private file', entry(0o600), 1000, 'miguel', alone, True),
                ('readable folder', entry(0o755, kind=stat.S_IFDIR), 1000, 'miguel', alone, True),
                ('symbolic link', entry(0o777, kind=stat.S_IFLNK), 1000, 'miguel', alone, False),
                ('other owner', entry(0o600, uid=1001), 1000, 'miguel', alone, False),
                ('world-writable', entry(0o602), 1000, 'miguel', alone, False),
                ('group-writable, private group', entry(0o664), 1000, 'miguel', alone, True),
                ('group-writable, not the primary group', entry(0o664), 1005, 'miguel', alone, False),
                ('group-writable, group named for another user', entry(0o664, gid=1001), 1001, 'miguel', alone,
                 False),
                ('group-writable, another member', entry(0o664, gid=1002), 1002, 'miguel', alone, False),
                ('group-writable, only the user listed', entry(0o664, gid=1003), 1003, 'miguel', alone, True),
                ('group-writable, primary group of another account', entry(0o664), 1000, 'miguel', shared, False),
                ('group-writable, unknown group', entry(0o664, gid=1004), 1004, 'miguel', alone, False),
                ('group-writable, unknown user name', entry(0o664), 1000, None, alone, False)):
            with self.subTest(name=name):
                self.assertEqual(pr_state.trusted(info, 1000, user_gid, user, groups.__getitem__,
                                                  lambda: accounts), expected)

    def test_untrusted_port_or_header_files_give_no_server_source_and_no_header(self):
        server = self.server()
        server.answer()
        del os.environ['BC_BACKEND_URL']
        port_file = self.port_file(server.port)
        self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
        self.assertTrue(server.requests[0][1].get('Authorization') == TOKEN, 'the access header did not arrive')
        uid, gid, user = pr_state.owner_identity()
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir(mode=0o700)
        (elsewhere / 'bettercoding.port').write_text(json.dumps({'main_port': server.port}))
        (elsewhere / 'bettercoding.port').chmod(0o600)
        private = SimpleNamespace(gr_name='me', gr_mem=[])
        shared = SimpleNamespace(gr_name='me', gr_mem=['other'])
        only_me = [SimpleNamespace(pw_name='me', pw_gid=gid)]
        for name, change, identity, group, expected in (
                ('world-writable folder', lambda: port_file.parent.chmod(0o777), None, None, 'github'),
                ('world-writable file', lambda: port_file.chmod(0o606), None, None, 'github'),
                ('group-writable file, private group', lambda: port_file.chmod(0o660), (uid, gid, 'me'), private,
                 'bettercoding'),
                ('group-writable file, shared group', lambda: port_file.chmod(0o660), (uid, gid, 'me'), shared,
                 'github'),
                ('symbolic link file', lambda: (port_file.unlink(), port_file.symlink_to(
                    elsewhere / 'bettercoding.port')), None, None, 'github'),
                ('symbolic link folder', lambda: (port_file.unlink(), port_file.parent.rmdir(),
                                                  port_file.parent.symlink_to(elsewhere)), None, None, 'github'),
                ('other owner', lambda: None, (uid + 1, gid, user), None, 'github')):
            with self.subTest(name=name):
                if port_file.parent.is_symlink():
                    port_file.parent.unlink()
                elif port_file.is_symlink():
                    port_file.unlink()
                port_file = self.port_file(server.port)
                port_file.parent.chmod(0o700)
                change()
                server.requests.clear()
                with contextlib.ExitStack() as stack:
                    if identity:
                        stack.enter_context(patch.object(pr_state, 'owner_identity', return_value=identity))
                    if group:
                        stack.enter_context(patch.object(pr_state.grp, 'getgrgid', return_value=group))
                        stack.enter_context(patch.object(pr_state.pwd, 'getpwall', return_value=only_me))
                    self.queue('graphql', RECORDED)
                    self.assertEqual(self.snapshot(since=0)['source'], expected)
                self.assertEqual(len(server.requests), expected == 'bettercoding')
        # A trusted port file with an untrusted header file reaches the server without the header.
        if port_file.parent.is_symlink():
            port_file.parent.unlink()
        port_file = self.port_file(server.port)
        port_file.parent.chmod(0o700)
        for name, change in (('world-writable header', lambda: self.header.chmod(0o602)),
                             ('world-writable header folder', lambda: self.header.parent.chmod(0o777)),
                             ('symbolic link header', lambda: (self.header.rename(self.tmp / 'moved.header'),
                                                               self.header.symlink_to(self.tmp / 'moved.header')))):
            with self.subTest(name=name):
                change()
                server.requests.clear()
                self.assertEqual(self.snapshot(since=0)['source'], 'bettercoding')
                self.assertFalse('Authorization' in server.requests[0][1], 'an untrusted header file was sent')
                self.header.parent.chmod(0o700)
                if self.header.is_symlink():
                    self.header.unlink()
                    (self.tmp / 'moved.header').rename(self.header)
                self.header.chmod(0o600)

    def test_bare_number_uses_gh_repo_or_the_origin_remote(self):
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot('10654')['number'], 10654)
        self.assertIn('owner=bettergroupinc', self.gh_calls()[-1])
        os.environ['GH_REPO'] = 'acme/widgets'
        self.snapshot('10654')
        self.assertEqual(self.gh_calls()[-1][6:9], ['owner=acme', '-f', 'repo=widgets'])
        for reference in ('abc', 'https://github.com/o/r/issues/7', '0', 'https://example.com/o/r/pull/7'):
            with self.subTest(reference=reference):
                code, out, err = self.run_main('snapshot', reference)
                self.assertEqual((code, out), (4, ''))
                self.assertIn('bad PR reference', err)

    def test_temporary_errors_exit_75_and_hard_errors_exit_4(self):
        rate_limited = {'data': None, 'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]}
        missing = {'data': {'repository': None},
                   'errors': [{'type': 'NOT_FOUND', 'message': 'Could not resolve to a Repository'}]}
        named = {'data': None, 'errors': [{'type': 'NOT_FOUND', 'message':
                                           "Could not resolve to a Repository with the name 'acme/eof-tools'."}]}
        upper = {'data': None, 'errors': [{'type': 'NOT_FOUND', 'message':
                                           "Could not resolve to a Repository with the name 'acme/EOF'."}]}
        for answer, code in (
                ((1, '', 'gh: Server Error (HTTP 502)'), 75), ((1, '', 'HTTP 429: Too Many Requests'), 75),
                ((1, '', 'HTTP 403: API rate limit exceeded for user'), 75), ((1, json.dumps(rate_limited), ''), 75),
                ((1, '', 'dial tcp: lookup api.github.com: i/o timeout'), 75),
                ((1, '', 'Post "https://api.github.com/graphql": context deadline exceeded'), 75),
                ((1, '', 'net/http: request canceled (Client.Timeout exceeded while awaiting headers)'), 75),
                ((1, '', 'write tcp 10.0.0.2:443: write: broken pipe'), 75),
                ((1, '', 'Post "https://api.github.com/graphql": EOF'), 75),
                (subprocess.TimeoutExpired(['gh'], 45), 75),
                ((1, '', 'HTTP 401: Bad credentials (https://api.github.com/graphql)'), 4),
                ((4, '', 'To get started with GitHub CLI, please run:  gh auth login'), 4),
                ((1, json.dumps(missing), ''), 4), ((1, json.dumps(named), ''), 4), ((1, json.dumps(upper), ''), 4),
                ((1, '', "HTTP 404: Not Found (https://api.github.com/repos/acme/EOF)"), 4),
                ((1, '', 'read: unexpected EOF\n'), 75),
                ((0, '{"data": {"repository": {"pullRequest": null}}}', ''), 4),
                (FileNotFoundError(2, 'No such file or directory'), 4)):
            with self.subTest(answer=answer):
                self.queue('graphql', answer)
                result, out, err = self.run_main('snapshot', URL)
                self.assertEqual((result, out), (code, ''), err)
                self.assertTrue(err.startswith('pr_state.py: '), err)
        for args in (['snapshot'], ['snapshot', URL, '--cache-since'], ['snapshot', URL, '--cache-since', 'soon'],
                     ['snapshot', URL, '--since', '1']):
            with self.subTest(args=args):
                self.assertEqual(self.run_main(*args)[0], 64)

    def test_the_failure_reason_comes_before_refused_server_answers(self):
        server = self.server()
        server.answer(age=181)
        self.queue('graphql', (1, '', 'gh: Server Error (HTTP 502)'))
        code, out, err = self.run_main('snapshot', URL, '--cache-since', '0')
        self.assertEqual((code, out), (75, ''))
        lines = err.splitlines()
        self.assertEqual(lines[0], 'pr_state.py: gh: Server Error (HTTP 502)')
        self.assertTrue(lines[1].startswith('pr_state.py: server cache refused: polled_at'), err)
        self.assertEqual(len(lines), 2)

    def test_lists_past_100_items_page_with_cursors(self):
        first = copy.deepcopy(RECORDED)
        pr = first['data']['repository']['pullRequest']
        contexts(pr)['pageInfo'] = {'hasNextPage': True, 'endCursor': 'C1'}
        second = copy.deepcopy(RECORDED)
        contexts(second['data']['repository']['pullRequest'])['nodes'] = [check_run('late', run=9)]
        self.queue('graphql', first, second)
        snapshot = self.snapshot()
        calls = self.gh_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][4], 'query=' + pr_state.PAGED_QUERY)
        self.assertIn('contextsAfter=C1', calls[1])
        self.assertFalse(any(argument.startswith('threadsAfter=') for argument in calls[1]))
        self.assertIn('late', [check['name'] for check in snapshot['checks']])
        self.assertEqual((len(snapshot['checks']), snapshot['rateLimit']['cost']), (7, 2))
        # More than 100 threads page the same way; a finished list passes its last cursor and adds nothing.
        thread = {'id': 'PRRT_{}', 'isResolved': False, 'path': 'a.py', 'line': 1,
                  'comments': {'nodes': [{'author': {'login': 'betterreview'}}]}}
        first, second = copy.deepcopy(RECORDED), copy.deepcopy(RECORDED)
        contexts(first['data']['repository']['pullRequest'])['pageInfo']['endCursor'] = 'C9'
        first['data']['repository']['pullRequest']['reviewThreads'] = {
            'pageInfo': {'hasNextPage': True, 'endCursor': 'T1'}, 'nodes': [{**thread, 'id': 'PRRT_1'}]}
        contexts(second['data']['repository']['pullRequest'])['nodes'] = [check_run('ignored', run=8)]
        second['data']['repository']['pullRequest']['reviewThreads'] = {
            'pageInfo': {'hasNextPage': False, 'endCursor': 'T2'}, 'nodes': [{**thread, 'id': 'PRRT_2'}]}
        self.calls.clear()
        self.queue('graphql', first, second)
        snapshot = self.snapshot()
        calls = self.gh_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn('threadsAfter=T1', calls[1])
        self.assertIn('contextsAfter=C9', calls[1])
        self.assertEqual([thread['id'] for thread in snapshot['threads']], ['PRRT_1', 'PRRT_2'])
        self.assertNotIn('ignored', [check['name'] for check in snapshot['checks']])
        # More than 100 check suites page with their own cursor.
        first, second = copy.deepcopy(RECORDED), copy.deepcopy(RECORDED)
        suites = commit_of(first['data']['repository']['pullRequest'])['checkSuites']
        suites['pageInfo'] = {'hasNextPage': True, 'endCursor': 'S1'}
        commit_of(second['data']['repository']['pullRequest'])['checkSuites'] = {
            'pageInfo': {'hasNextPage': False, 'endCursor': 'S2'},
            'nodes': [{'status': 'COMPLETED', 'conclusion': 'STARTUP_FAILURE',
                       'workflowRun': {'databaseId': 77, 'createdAt': '2026-12-07T02:50:00Z', 'event': 'push',
                                       'workflow': {'name': 'Deploy'}}}]}
        self.calls.clear()
        self.queue('graphql', first, second)
        snapshot = self.snapshot()
        self.assertIn('suitesAfter=S1', self.gh_calls()[1])
        self.assertEqual([(suite['runId'], suite['conclusion']) for suite in snapshot['suites']][-2:],
                         [(None, 'SUCCESS'), (77, 'STARTUP_FAILURE')])
        self.assertEqual(len(snapshot['suites']), 5)

    @staticmethod
    def branch(rules=(), classic=None, viewer=None, more=False, enforced=True):
        """A GraphQL answer for one branch: ruleset contexts per rule, plus classic and non-admin contexts."""
        nodes = [{'type': 'PULL_REQUEST', 'parameters': {}}] + [
            {'type': 'REQUIRED_STATUS_CHECKS', 'parameters': {'requiredStatusChecks': [{'context': c} for c in rule]}}
            for rule in rules]
        return {'data': {'repository': {'ref': {
            'branchProtectionRule': None if classic is None else {'requiresStatusChecks': enforced,
                                                                  'requiredStatusCheckContexts': list(classic)},
            'refUpdateRule': None if viewer is None else {'requiredStatusCheckContexts': list(viewer)},
            'rules': {'pageInfo': {'hasNextPage': more}, 'nodes': nodes}}}}}

    def test_required_contexts_are_read_once_an_hour(self):
        self.queue('graphql', self.branch(rules=[['build', 'lint'], ['build']]))
        self.assertEqual(self.run_main('required', 'o/r', 'release/1'), (0, 'build\nlint\n', ''))
        [call] = self.gh_calls()
        self.assertEqual(call[:3], ['gh', 'api', 'graphql'])
        self.assertIn('ref=refs/heads/release/1', call)
        cache = self.tmp / 'state/ultraship/pr-state/required-o-r-release%2F1.json'
        self.assertEqual(json.loads(cache.read_text())['contexts'], ['build', 'lint'])
        self.assertEqual([path.name for path in cache.parent.iterdir()], [cache.name])
        self.calls.clear()
        self.assertEqual(self.run_main('required', 'o/r', 'release/1')[:2], (0, 'build\nlint\n'))
        self.assertEqual(self.gh_calls(), [])
        # A forced GitHub read, an old entry, or an entry for another repository reads GitHub again.
        for name, setup in (('forced', lambda: os.environ.__setitem__('PR_STATE_SOURCE', 'github')),
                            ('old', lambda: cache.write_text(json.dumps(
                                {**json.loads(cache.read_text()), 'fetched_at': time.time() - 3601}))),
                            ('other repository', lambda: cache.write_text(json.dumps(
                                {**json.loads(cache.read_text()), 'repo': 'o-r/x'})))):
            with self.subTest(name=name):
                os.environ.pop('PR_STATE_SOURCE', None)
                setup()
                self.calls.clear()
                self.assertEqual(self.run_main('required', 'o/r', 'release/1')[:2], (0, 'build\nlint\n'))
                self.assertEqual(len(self.gh_calls()), 1)

    def test_required_contexts_join_rulesets_classic_protection_and_the_non_admin_view(self):
        os.environ['PR_STATE_SOURCE'] = 'github'
        for answer, printed in ((self.branch(rules=[['rule']], classic=['classic'], viewer=['viewer']),
                                 'classic\nrule\nviewer\n'),
                                # Classic contexts that GitHub does not enforce require nothing.
                                (self.branch(classic=['old'], enforced=False), ''),
                                (self.branch(viewer=['viewer']), 'viewer\n'),
                                (self.branch(), '')):
            with self.subTest(printed=printed):
                self.queue('graphql', answer)
                self.assertEqual(self.run_main('required', 'o/r', 'main'), (0, printed, ''))

    def test_required_context_read_errors(self):
        os.environ['PR_STATE_SOURCE'] = 'github'
        for answer, code, reason in (
                ((1, '', 'gh: Server Error (HTTP 502)'), 75, 'branch rules read failed: gh: Server Error'),
                ({'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]}, 75,
                 'branch rules read failed: GraphQL: API rate limit exceeded'),
                ({'errors': [{'type': 'FORBIDDEN', 'message': 'Resource not accessible'}]}, 4,
                 'branch rules read failed: GraphQL: Resource not accessible'),
                ({'data': {'repository': {'ref': None}}}, 4, 'o/r has no branch main'),
                ({'data': {'repository': None}}, 4, 'o/r has no branch main'),
                (self.branch(more=True), 4, 'more than 100 rules'),
                (self.branch(viewer=[]), 4, 'a classic protection rule that this token cannot read'),
                ({'data': {'repository': {'ref': {'rules': None}}}}, 4, 'the GitHub answer lacks')):
            with self.subTest(reason=reason):
                self.queue('graphql', answer)
                result, _, err = self.run_main('required', 'o/r', 'main')
                self.assertEqual(result, code, err)
                self.assertIn(reason, err)
        self.assertEqual(self.run_main('required', 'not-a-repo', 'main')[0], 64)

    def test_a_workflow_run_reads_rest(self):
        self.queue('runs', rest({'id': 5, 'status': 'completed', 'conclusion': 'timed_out'}))
        self.assertEqual(self.run_main('run', 'o/r', '5'), (0, 'run 5 completed timed_out\n', ''))
        self.assertEqual(self.gh_calls()[0][:3], ['gh', 'api', 'repos/o/r/actions/runs/5'])
        self.queue('runs', rest({'id': 6, 'status': 'queued', 'conclusion': None}))
        self.assertEqual(self.run_main('run', 'o/r', '6')[:2], (0, 'run 6 queued\n'))
        self.queue('runs', rest({'message': 'Not Found'}, '404 Not Found'))
        code, _, err = self.run_main('run', 'o/r', '7')
        self.assertEqual(code, 4)
        self.assertIn('run 7 not found in o/r', err)

    def test_the_newest_run_of_a_workflow_at_a_commit(self):
        def run(number, path, name, status='completed', conclusion='success'):
            return {'id': number, 'path': path, 'name': name, 'status': status, 'conclusion': conclusion}
        runs = [run(7, '.github/workflows/ci.yml', 'CI', conclusion='failure'),
                run(9, '.github/workflows/ci.yml', 'CI'),
                run(11, '.github/workflows/deploy.yml@refs/heads/main', 'Deploy', 'in_progress', None)]
        self.queue('runs', rest({'total_count': 3, 'workflow_runs': runs}))
        commit, since = 'ABC123' + '0' * 34, str(int(time.time()))
        for workflow, printed in (('ci.yml', 'run 9 completed success'), ('CI', 'run 9 completed success'),
                                  ('deploy.yml', 'run 11 in_progress'), ('Deploy', 'run 11 in_progress'),
                                  ('lint.yml', 'no run yet')):
            with self.subTest(workflow=workflow):
                self.assertEqual(self.run_main('run', 'o/r', '--workflow', workflow, '--commit', commit,
                                               '--cache-since', since), (0, printed + '\n', ''))
        # Within a wait, one read of every run at the commit answers every workflow.
        self.assertEqual([call[2] for call in self.gh_calls()],
                         [f'repos/o/r/actions/runs?head_sha={commit.lower()}&per_page=100'])
        # A commit with no run yet.
        self.queue('runs', rest({'total_count': 0, 'workflow_runs': []}))
        self.assertEqual(self.run_main('run', 'o/r', '--workflow', 'ci.yml', '--commit', 'f' * 40)[:2],
                         (0, 'no run yet\n'))
        # The REST filter needs the full SHA: a short one would match no run.
        self.assertEqual(self.run_main('run', 'o/r', '--workflow', 'ci.yml', '--commit', 'abc123')[0], 64)

    def test_the_newest_deployment_of_a_commit_in_an_environment(self):
        nodes = [{'databaseId': 4, 'commitOid': 'f' * 40, 'latestStatus': {'state': 'SUCCESS'}},
                 {'databaseId': 3, 'commitOid': 'abc1234' + '0' * 33, 'latestStatus': {'state': 'IN_PROGRESS'}},
                 {'databaseId': 2, 'commitOid': 'abc1234' + '0' * 33, 'latestStatus': {'state': 'FAILURE'}}]
        answer = {'data': {'repository': {'deployments': {'nodes': nodes}}}}
        self.queue('graphql', answer)
        self.assertEqual(self.run_main('deploy', 'o/r', 'ABC1234', 'Preview'), (0, 'deployment 3 in_progress\n', ''))
        self.assertIn('environment=Preview', self.gh_calls()[0])
        nodes[1]['latestStatus'] = None
        self.queue('graphql', answer)
        self.assertEqual(self.run_main('deploy', 'o/r', 'abc1234', 'Preview')[:2], (0, 'deployment 3 pending\n'))
        self.queue('graphql', answer)
        self.assertEqual(self.run_main('deploy', 'o/r', 'bbbbbbb', 'Preview')[:2], (0, 'no deployment yet\n'))
        for args in (('run', 'o/r', 'x'), ('run', 'o/r', '--workflow', 'ci.yml'), ('deploy', 'o/r', 'not-a-sha', 'e')):
            with self.subTest(args=args):
                self.assertEqual(self.run_main(*args)[0], 64)

if __name__ == '__main__':
    unittest.main()

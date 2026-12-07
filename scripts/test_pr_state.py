"""pr_state.py turns one GraphQL answer, from the BetterCoding cache or GitHub, into one PR snapshot."""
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
REFERENCE = ROOT / 'plugins/ship/skills/ship/references/pr-state.md'
RECORDED = json.loads((ROOT / 'scripts/fixtures/pr_state_10654.json').read_text())
URL = 'https://github.com/bettergroupinc/patricia-monorepo/pull/10654'
HEAD = 'ce3e3e91e0eb03c862f7d5eadedc129d9e1a8894'
TOKEN = 'Bearer test-access-value-7f3a'
spec = importlib.util.spec_from_file_location('pr_state', SCRIPT)
pr_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_state)


def recorded_pr():
    return copy.deepcopy(RECORDED['data']['repository']['pullRequest'])


def contexts(pr):
    return pr['commits']['nodes'][0]['commit']['statusCheckRollup']['contexts']


def check_run(name, status='COMPLETED', conclusion='SUCCESS', started='2026-12-07T02:47:00Z', event='pull_request',
              run=1, required=False):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'startedAt': started, 'detailsUrl': f'https://github.com/o/r/actions/runs/{run}/job/1',
            'isRequired': required,
            'checkSuite': {'workflowRun': {'databaseId': run, 'createdAt': '2026-12-07T02:46:00Z', 'event': event}}}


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
        polled = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - age))
        body = {'source': 'bettercoding', 'polled_at': polled, 'head_sha': HEAD,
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
        kind = 'graphql' if argv[2] == 'graphql' else 'classic' if '/protection/' in argv[2] else 'rules'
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

    def snapshot(self, reference=URL):
        code, out, err = self.run_main('snapshot', reference)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def server(self):
        server = Server()
        self.addCleanup(server.close)
        os.environ['BC_BACKEND_URL'] = f'http://127.0.0.1:{server.port}'
        return server

    def test_query_text_matches_the_reference_and_pages_add_only_cursors(self):
        block = REFERENCE.read_text().split('```graphql\n', 1)[1].split('```', 1)[0]
        self.assertEqual(pr_state.QUERY, block)
        paged = pr_state.PAGED_QUERY
        for added in (', $contextsAfter: String, $suitesAfter: String, $threadsAfter: String',
                      ', after: $contextsAfter', ', after: $suitesAfter', ', after: $threadsAfter'):
            self.assertEqual(paged.count(added), 1, added)
            paged = paged.replace(added, '')
        self.assertEqual(paged, pr_state.QUERY)

    def test_recorded_answer_becomes_the_snapshot(self):
        self.queue('graphql', RECORDED)
        snapshot = self.snapshot()
        self.assertEqual(self.gh_calls(), [['gh', 'api', 'graphql', '-f', 'query=' + pr_state.QUERY,
                                            '-f', 'owner=bettergroupinc', '-f', 'repo=patricia-monorepo',
                                            '-F', 'number=10654']])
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
            'runId': 47737917035, 'runCreatedAt': '2026-12-07T02:47:04Z', 'runEvent': 'pull_request'})
        self.assertIsNone(checks['Vercel Preview Comments']['runId'])
        self.assertEqual(snapshot['suites'], [
            {'status': 'COMPLETED', 'conclusion': conclusion, 'runId': run,
             'runCreatedAt': run and '2026-12-07T02:47:04Z', 'runEvent': run and 'pull_request'}
            for conclusion, run in (('SKIPPED', 47737917081), ('SUCCESS', 47737917390), ('SUCCESS', 47737917035),
                                    ('SUCCESS', None))])
        status = checks['Vercel \u2013 patricia-app']
        self.assertEqual((status['kind'], status['status'], status['conclusion'], status['startedAt']),
                         ('status', 'SUCCESS', None, '2026-12-07T02:48:07Z'))

    def test_buckets_follow_gh_and_keep_the_newest_report(self):
        cases = {'SUCCESS': 'pass', 'SKIPPED': 'skipping', 'NEUTRAL': 'skipping', 'FAILURE': 'fail',
                 'TIMED_OUT': 'fail', 'ACTION_REQUIRED': 'fail', 'CANCELLED': 'cancel', 'STARTUP_FAILURE': 'pending'}
        nodes = [check_run(name, conclusion=name) for name in cases]
        nodes += [check_run('queued', status='QUEUED', conclusion=None, started=None),
                  check_run('running', status='IN_PROGRESS', conclusion=None)]
        nodes += [{'__typename': 'StatusContext', 'context': state, 'state': state, 'targetUrl': 'https://x',
                   'createdAt': '2026-12-07T02:47:00Z', 'isRequired': False}
                  for state in ('PENDING', 'EXPECTED', 'ERROR', 'FAILURE')]
        # A newer report of the same check and event replaces an older one; another event keeps its own report.
        nodes += [check_run('build', conclusion='FAILURE', started='2026-12-07T01:00:00Z', run=2),
                  check_run('build', conclusion='SUCCESS', started='2026-12-07T03:00:00Z', run=3),
                  check_run('build', conclusion='CANCELLED', started='2026-12-07T02:00:00Z', run=4, event='push')]
        buckets = {(row['kind'], row['name'], row['runId']): row['bucket'] for row in pr_state.check_rows(nodes)}
        expected = {('check', name, 1): bucket for name, bucket in cases.items()}
        expected.update({('check', 'queued', 1): 'pending', ('check', 'running', 1): 'pending',
                         ('status', 'PENDING', None): 'pending', ('status', 'EXPECTED', None): 'pending',
                         ('status', 'ERROR', None): 'fail', ('status', 'FAILURE', None): 'fail',
                         ('check', 'build', 3): 'pass', ('check', 'build', 4): 'cancel'})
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
        pr['commits']['nodes'][0]['commit']['statusCheckRollup'] = None
        snapshot = pr_state.normalize(pr, 'github', 'now', None)
        self.assertEqual((snapshot['checks'], snapshot['rollupState']), ([], None))

    def test_fresh_server_answer_needs_no_github_read(self):
        server = self.server()
        server.answer()
        code, out, err = self.run_main('snapshot', URL)
        self.assertEqual(code, 0, err)
        snapshot = json.loads(out)
        self.assertEqual((snapshot['source'], snapshot['headRefOid']), ('bettercoding', HEAD))
        self.assertEqual(self.gh_calls(), [])
        path, headers = server.requests[0]
        self.assertEqual(path, '/api/pull-requests/bettergroupinc/patricia-monorepo/10654')
        # Compare without printing: a failed assertEqual would show the header value.
        self.assertTrue(headers.get('Authorization') == TOKEN, 'the access header did not arrive')
        self.assertFalse('test-access-value' in out + err, 'the output shows the access header')

    def test_unusable_server_answers_fall_back_to_github(self):
        server = self.server()
        missing = recorded_pr()
        del missing['mergedAt']
        more = recorded_pr()
        contexts(more)['pageInfo']['hasNextPage'] = True
        more_suites = recorded_pr()
        more_suites['commits']['nodes'][0]['commit']['checkSuites']['pageInfo']['hasNextPage'] = True
        other = recorded_pr()
        other['number'] = 1
        for name, setup in (
                ('stale', lambda: server.answer(age=181)),
                ('not found', lambda: setattr(server, 'status', 404)),
                ('server error', lambda: setattr(server, 'status', 502)),
                ('not JSON', lambda: (server.answer(), setattr(server, 'body', b'<html>'))),
                ('missing key', lambda: server.answer(missing)),
                ('next page', lambda: server.answer(more)),
                ('next suite page', lambda: server.answer(more_suites)),
                ('other PR', lambda: server.answer(other)),
                ('no polled_at', lambda: server.answer(polled_at=None))):
            with self.subTest(name=name):
                self.calls.clear()
                server.status, server.body = 200, b'{"registered": true}'
                setup()
                self.queue('graphql', RECORDED)
                snapshot = self.snapshot()
                self.assertEqual(snapshot['source'], 'github')
                self.assertEqual(len(self.gh_calls()), 1)

    def test_server_down_or_redirected_falls_back_without_leaking_the_header(self):
        target = self.server()
        server = self.server()
        server.status, server.location = 302, f'http://127.0.0.1:{target.port}/elsewhere'
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot()['source'], 'github')
        self.assertEqual(target.requests, [])
        server.close()
        os.environ['BC_BACKEND_URL'] = f'http://127.0.0.1:{server.port}'
        self.assertEqual(self.snapshot()['source'], 'github')

    def test_forced_github_source_skips_the_server(self):
        server = self.server()
        server.answer()
        os.environ['PR_STATE_SOURCE'] = 'github'
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot()['source'], 'github')
        self.assertEqual(server.requests, [])

    def test_access_header_goes_only_to_127_0_0_1(self):
        server = self.server()
        server.answer()
        os.environ['BC_BACKEND_URL'] = f'http://localhost:{server.port}/'
        self.assertEqual(self.snapshot()['source'], 'bettercoding')
        self.assertFalse('Authorization' in server.requests[0][1], 'the header went to a host other than 127.0.0.1')

    def test_server_port_comes_from_the_environment_or_the_port_file(self):
        server = self.server()
        server.answer()
        del os.environ['BC_BACKEND_URL']
        port_file = self.port_file(server.port)
        port_file.unlink()
        for name, setup in (('BACKEND_PORT', lambda: os.environ.__setitem__('BACKEND_PORT', str(server.port))),
                            ('JSON file', lambda: self.port_file(server.port)),
                            ('bare file', lambda: port_file.write_text(f'{server.port}\n'))):
            with self.subTest(name=name):
                os.environ.pop('BACKEND_PORT', None)
                setup()
                self.assertEqual(self.snapshot()['source'], 'bettercoding')
        os.environ.pop('BACKEND_PORT', None)
        port_file.unlink()
        self.queue('graphql', RECORDED)
        self.assertEqual(self.snapshot()['source'], 'github')

    def port_file(self, port):
        folder = self.tmp / 'bettercoding'
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / 'bettercoding.port'
        path.write_text(json.dumps({'main_port': port}))
        path.chmod(0o600)
        return path

    def test_trust_rule_for_the_port_and_header_files(self):
        def entry(mode, uid=1000, gid=1000, kind=stat.S_IFREG):
            return SimpleNamespace(st_mode=kind | mode, st_uid=uid, st_gid=gid)

        groups = {1000: SimpleNamespace(gr_name='miguel', gr_mem=[]), 1001: SimpleNamespace(gr_name='dev', gr_mem=[]),
                  1002: SimpleNamespace(gr_name='miguel', gr_mem=['other']),
                  1003: SimpleNamespace(gr_name='miguel', gr_mem=['miguel'])}
        for name, info, user_gid, user, expected in (
                ('private file', entry(0o600), 1000, 'miguel', True),
                ('readable folder', entry(0o755, kind=stat.S_IFDIR), 1000, 'miguel', True),
                ('symbolic link', entry(0o777, kind=stat.S_IFLNK), 1000, 'miguel', False),
                ('other owner', entry(0o600, uid=1001), 1000, 'miguel', False),
                ('world-writable', entry(0o602), 1000, 'miguel', False),
                ('group-writable, private group', entry(0o664), 1000, 'miguel', True),
                ('group-writable, not the primary group', entry(0o664), 1005, 'miguel', False),
                ('group-writable, group named for another user', entry(0o664, gid=1001), 1001, 'miguel', False),
                ('group-writable, another member', entry(0o664, gid=1002), 1002, 'miguel', False),
                ('group-writable, only the user listed', entry(0o664, gid=1003), 1003, 'miguel', True),
                ('group-writable, unknown group', entry(0o664, gid=1004), 1004, 'miguel', False),
                ('group-writable, unknown user name', entry(0o664), 1000, None, False)):
            with self.subTest(name=name):
                self.assertEqual(pr_state.trusted(info, 1000, user_gid, user, groups.__getitem__), expected)

    def test_untrusted_port_or_header_files_give_no_server_source_and_no_header(self):
        server = self.server()
        server.answer()
        del os.environ['BC_BACKEND_URL']
        port_file = self.port_file(server.port)
        self.assertEqual(self.snapshot()['source'], 'bettercoding')
        self.assertTrue(server.requests[0][1].get('Authorization') == TOKEN, 'the access header did not arrive')
        uid, gid, user = pr_state.owner_identity()
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir(mode=0o700)
        (elsewhere / 'bettercoding.port').write_text(json.dumps({'main_port': server.port}))
        (elsewhere / 'bettercoding.port').chmod(0o600)
        private = SimpleNamespace(gr_name='me', gr_mem=[])
        shared = SimpleNamespace(gr_name='me', gr_mem=['other'])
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
                    self.queue('graphql', RECORDED)
                    self.assertEqual(self.snapshot()['source'], expected)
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
                self.assertEqual(self.snapshot()['source'], 'bettercoding')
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
        os.environ['PR_STATE_SOURCE'] = 'github'
        rate_limited = {'data': None, 'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]}
        missing = {'data': {'repository': None},
                   'errors': [{'type': 'NOT_FOUND', 'message': 'Could not resolve to a Repository'}]}
        for answer, code in (
                ((1, '', 'gh: Server Error (HTTP 502)'), 75), ((1, '', 'HTTP 429: Too Many Requests'), 75),
                ((1, '', 'HTTP 403: API rate limit exceeded for user'), 75), ((1, json.dumps(rate_limited), ''), 75),
                ((1, '', 'dial tcp: lookup api.github.com: i/o timeout'), 75),
                (subprocess.TimeoutExpired(['gh'], 45), 75),
                ((1, '', 'HTTP 401: Bad credentials (https://api.github.com/graphql)'), 4),
                ((4, '', 'To get started with GitHub CLI, please run:  gh auth login'), 4),
                ((1, json.dumps(missing), ''), 4), ((0, '{"data": {"repository": {"pullRequest": null}}}', ''), 4),
                (FileNotFoundError(2, 'No such file or directory'), 4)):
            with self.subTest(answer=answer):
                self.queue('graphql', answer)
                result, out, err = self.run_main('snapshot', URL)
                self.assertEqual((result, out), (code, ''), err)
                self.assertTrue(err.startswith('pr_state.py: '), err)
        self.assertEqual(self.run_main('snapshot')[0], 64)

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
        suites = first['data']['repository']['pullRequest']['commits']['nodes'][0]['commit']['checkSuites']
        suites['pageInfo'] = {'hasNextPage': True, 'endCursor': 'S1'}
        second['data']['repository']['pullRequest']['commits']['nodes'][0]['commit']['checkSuites'] = {
            'pageInfo': {'hasNextPage': False, 'endCursor': 'S2'},
            'nodes': [{'status': 'COMPLETED', 'conclusion': 'STARTUP_FAILURE',
                       'workflowRun': {'databaseId': 77, 'createdAt': '2026-12-07T02:50:00Z', 'event': 'push'}}]}
        self.calls.clear()
        self.queue('graphql', first, second)
        snapshot = self.snapshot()
        self.assertIn('suitesAfter=S1', self.gh_calls()[1])
        self.assertEqual([(suite['runId'], suite['conclusion']) for suite in snapshot['suites']][-2:],
                         [(None, 'SUCCESS'), (77, 'STARTUP_FAILURE')])
        self.assertEqual(len(snapshot['suites']), 5)

    def test_required_contexts_are_read_once_an_hour(self):
        self.queue('classic', (1, '', 'gh: Branch not protected (HTTP 404)'))
        self.queue('rules', (0, 'build\nlint\nbuild\n', ''))
        self.assertEqual(self.run_main('required', 'o/r', 'release/1'), (0, 'build\nlint\n', ''))
        self.assertEqual([argv[2] for argv in self.gh_calls()],
                         ['repos/o/r/branches/release%2F1/protection/required_status_checks',
                          'repos/o/r/rules/branches/release%2F1'])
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
                self.assertEqual(len(self.gh_calls()), 2)

    def test_required_context_read_errors(self):
        os.environ['PR_STATE_SOURCE'] = 'github'
        self.queue('rules', (0, '', ''))
        for classic, code, reason in (
                ((1, '', 'gh: Server Error (HTTP 502)'), 75, 'classic protection read failed: gh: Server Error'),
                ((1, '', 'gh: Not Found (HTTP 404)'), 4, 'classic protection read failed: gh: Not Found'),
                ((1, '', 'gh: Resource not accessible by integration (HTTP 403)'), 4, 'classic protection'),
                ((1, '', 'gh: Required status checks not enabled (HTTP 404)'), 0, '')):
            with self.subTest(classic=classic):
                self.queue('classic', classic)
                result, _, err = self.run_main('required', 'o/r', 'main')
                self.assertEqual(result, code, err)
                self.assertIn(reason, err)
        self.queue('classic', (0, 'build\n', ''))
        self.queue('rules', (1, '', 'gh: Server Error (HTTP 503)'))
        result, _, err = self.run_main('required', 'o/r', 'main')
        self.assertEqual(result, 75)
        self.assertIn('branch rules read failed', err)
        self.assertEqual(self.run_main('required', 'not-a-repo', 'main')[0], 64)


if __name__ == '__main__':
    unittest.main()

"""Thread ownership checks and the Bash boundary for review-thread writes."""
import contextlib
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'plugins/ship/skills/babysit/scripts/thread_reply.py'
spec = importlib.util.spec_from_file_location('ultraship_thread_reply', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)

LOOKUP = 'query($id:ID!){node(id:$id){__typename ... on PullRequestReviewThread{pullRequest{number repository{nameWithOwner}}}}}'
REPLY = 'mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body}){comment{url}}}'
RESOLVE = 'mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}'
PR = 'https://github.com/o/r/pull/7'
THREAD = 'PRRT_kwDOabc'
COMMENT = PR + '#discussion_r123'
PREFIX = ['api', '--hostname', 'github.com', 'graphql']
SENTINEL_FILE = 'should-never-exist'
SENTINEL = f'$(echo x > {SENTINEL_FILE})'

class HelperTests(unittest.TestCase):
    def lookup(self, repository='o/r', number=7):
        return {'data': {'node': {'__typename': 'PullRequestReviewThread', 'pullRequest': {
            'number': number, 'repository': {'nameWithOwner': repository}}}}}

    def call(self, query, body=None, after=None):
        words = PREFIX + ['-f', 'query=' + query, '-f', 'id=' + THREAD]
        return (words + (['-f', 'body=' + body] if body is not None else [])
                + (['-f', 'after=' + after] if after is not None else []))

    def run_helper(self, responses, action='reply', pr=PR, thread=THREAD, body='@done\nEvidence: café', draft=None):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            cwd = folder / 'workspace' / 'repo'
            scratch = cwd / '.scratch'
            scratch.mkdir(parents=True)
            stub = folder / 'gh'
            stub.write_text(f'#!{sys.executable}\n' + '''import json, os, sys
from pathlib import Path
log = Path(os.environ['GH_TEST_LOG'])
with log.open('a') as stream:
    stream.write(json.dumps(sys.argv[1:]) + '\\n')
responses = Path(os.environ['GH_TEST_RESPONSES'])
queue = json.loads(responses.read_text())
response = queue.pop(0)
responses.write_text(json.dumps(queue))
print(response['stdout'])
sys.exit(response['code'])
''')
            stub.chmod(0o700)
            log = folder / 'calls.jsonl'
            canned = folder / 'responses.json'
            canned.write_text(json.dumps([{'stdout': value if isinstance(value, str) else json.dumps(value),
                                          'code': code} for value, code in responses]))
            body_file = scratch / 'body.txt'
            body_file.write_text(body, encoding='utf-8')
            arguments = [sys.executable, '-B', str(HELPER), action, pr, thread]
            if action == 'reply':
                arguments.append(str(draft(cwd, body_file) if draft else body_file))
            result = subprocess.run(arguments, text=True, capture_output=True, cwd=cwd, timeout=5,
                                    env={**os.environ, 'PATH': directory, 'GH_TEST_LOG': str(log),
                                         'GH_TEST_RESPONSES': str(canned)})
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            self.assertFalse((cwd / SENTINEL_FILE).exists())
            return result, calls

    def test_reply_accepts_a_draft_in_either_scratch_tree(self):
        def parent_draft(cwd, source):
            target = cwd.parent / '.scratch/runs/body.txt'
            target.parent.mkdir(parents=True)
            target.write_bytes(source.read_bytes())
            return '../.scratch/runs/body.txt'

        body = 'é' * 32768
        responses = [(self.lookup(), 0), ({'data': {
            'addPullRequestReviewThreadReply': {'comment': {'url': COMMENT}}}}, 0)]
        for draft in (lambda cwd, source: source.relative_to(cwd), parent_draft):
            result, calls = self.run_helper(responses, body=body, draft=draft)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, COMMENT + '\n', ''))
            self.assertEqual(calls, [self.call(LOOKUP), self.call(REPLY, body)])

    def test_reply_refuses_unsafe_drafts_before_github_access(self):
        def make_draft(cwd, source, kind):
            target = source.with_name('synthetic.txt')
            if kind == 'outside':
                target = cwd / target.name
                target.write_text('synthetic draft', encoding='utf-8')
            elif kind == 'traversal':
                return '.scratch/../.scratch/body.txt'
            elif kind == 'ancestor':
                target = cwd.parent.parent / '.scratch' / target.name
                target.parent.mkdir()
                target.write_text('synthetic draft', encoding='utf-8')
            elif kind == 'final link':
                target.symlink_to(source)
            elif kind == 'directory link':
                target.symlink_to(source.parent, target_is_directory=True)
                target /= source.name
            elif kind == 'cwd alias':
                alias = cwd.parent / 'alias'
                alias.symlink_to(cwd, target_is_directory=True)
                target = alias / source.relative_to(cwd)
            elif kind == 'scratch link':
                scratch = source.parent
                moved = scratch.rename(scratch.with_name('other'))
                scratch.symlink_to(moved, target_is_directory=True)
                target = source
            elif kind == 'hard link':
                os.link(source, target)
            elif kind == 'directory':
                target.mkdir()
            elif kind == 'fifo':
                os.mkfifo(target)
            elif kind == 'oversize':
                target.write_bytes(b'x' * 65537)
            elif kind == 'encoding':
                target.write_bytes(b'\xff')
            return target

        for kind in ('outside', 'traversal', 'ancestor', 'final link', 'directory link', 'cwd alias',
                     'scratch link', 'hard link', 'directory', 'fifo', 'oversize', 'encoding'):
            with self.subTest(kind=kind):
                result, calls = self.run_helper([], draft=lambda cwd, source: make_draft(cwd, source, kind))
                self.assertEqual((result.returncode, result.stdout, calls), (2, '', []))
                self.assertTrue(result.stderr.startswith('refused: '), result.stderr)
                self.assertNotIn('synthetic.txt', result.stderr)

    def test_reply_checks_open_file_owner_and_caps_the_read(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            draft = Path('.scratch/body.txt')
            draft.parent.mkdir()
            draft.write_bytes(b'x' * 65537)
            info = draft.stat()
            cases = ((info.st_uid + 1, 'owned by the current user'),
                     (info.st_uid, 'exceeds 64 KiB'))
            for owner, reason in cases:
                with self.subTest(reason=reason), patch.object(reply_helper.os, 'fstat', return_value=Mock(
                        st_uid=owner, st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=1)):
                    with self.assertRaisesRegex(ValueError, reason):
                        reply_helper.read_reply_body(str(draft))

    def test_reply_checks_ownership_before_sending_raw_body(self):
        body = '@done\nEvidence: café'
        result, calls = self.run_helper([(self.lookup(), 0), ({'data': {
            'addPullRequestReviewThreadReply': {'comment': {'url': COMMENT}}}}, 0)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.stdout, COMMENT + '\n')
        self.assertEqual(calls, [self.call(LOOKUP), self.call(REPLY, body)])

    def test_resolve_checks_ownership_before_resolving(self):
        result, calls = self.run_helper([(self.lookup(), 0), ({'data': {
            'resolveReviewThread': {'thread': {'isResolved': True}}}}, 0)], action='resolve')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.stdout, 'resolved ' + THREAD + '\n')
        self.assertEqual(calls, [self.call(LOOKUP), self.call(RESOLVE)])

    def test_lookup_refusals_never_send_a_mutation(self):
        cases = {
            'repository': (self.lookup('other/repo'), 0),
            'number': (self.lookup(number=8), 0),
            'exit': ('lookup failed', 1),
            'errors': ({'errors': [{'message': 'denied'}], **self.lookup()}, 0),
            'null': ({'data': {'node': None}}, 0),
            'type': ({'data': {'node': {'__typename': 'Issue'}}}, 0),
            'repository missing': ({'data': {'node': {'__typename': 'PullRequestReviewThread',
                                                      'pullRequest': {'number': 7}}}}, 0),
            'json': ('invalid json', 0),
            'shape': ([], 0),
            'number type': (self.lookup(number='7'), 0),
        }
        for name, response in cases.items():
            with self.subTest(case=name):
                result, calls = self.run_helper([response])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('refused: '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [self.call(LOOKUP)])

    def test_invalid_arguments_make_zero_calls(self):
        cases = [{'pr': pr} for pr in (PR + '/', PR + '?x=1', 'http://github.com/o/r/pull/7',
                                       PR.replace('/7', '/0'), 'x' + PR, PR + '\n')]
        cases += [{'thread': 'PRRT_'}, {'thread': 'PRRC_x'}, {'body': ' \n\t'}]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                result, calls = self.run_helper([], **arguments)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('refused: '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [])

    def test_bad_mutation_results_fail(self):
        for response in ({'data': {'addPullRequestReviewThreadReply': {'comment': {'url': url}}}}
                         for url in ('https://github.com/other/repo/pull/7#discussion_r1', PR + '0#discussion_r1')):
            with self.subTest(response=response):
                result, calls = self.run_helper([(self.lookup(), 0), (response, 0)])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(result.stderr.strip())
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [self.call(LOOKUP), self.call(REPLY, '@done\nEvidence: café')])
        for action, query in (('reply', REPLY), ('resolve', RESOLVE)):
            for response in (('failed', 1), ('bad json', 0), ({'errors': []}, 0),
                             ({'data': {'resolveReviewThread': {'thread': {'isResolved': False}}}}, 0)):
                with self.subTest(action=action, response=response):
                    result, calls = self.run_helper([(self.lookup(), 0), response], action=action)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.strip())
                    self.assertEqual(result.stdout, '')
                    self.assertEqual(calls, [self.call(LOOKUP), self.call(query, '@done\nEvidence: café'
                                                                                  if action == 'reply' else None)])

    def test_repository_names_compare_case_insensitively(self):
        result, calls = self.run_helper([(self.lookup('O/R'), 0), ({'data': {
            'addPullRequestReviewThreadReply': {'comment': {'url': 'https://github.com/O/R/pull/7#discussion_r123'}}}}, 0)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(calls, [self.call(LOOKUP), self.call(REPLY, '@done\nEvidence: café')])

    def test_sentinel_substitution_creates_the_file_under_the_harness_path(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(['/bin/sh', '-c', 'x=' + SENTINEL], cwd=directory,
                                    env={**os.environ, 'PATH': directory})
            self.assertEqual(result.returncode, 0)
            self.assertTrue((Path(directory) / SENTINEL_FILE).exists())

    def test_read_preserves_complete_bodies_and_attribution(self):
        query = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'
        body = ('<details><summary>Finding</summary>\n\nAction: preserve café 日本語.\n'
                '```sh\nprintf `literal` ' + SENTINEL + '\n```\n'
                '{"looks": "like JSON"}\n</details>\n')
        nodes = [
            {'author': {'login': 'reviewer'}, 'url': COMMENT, 'body': body},
            {'author': None, 'url': PR + '#discussion_r124', 'body': 'Second\ncomment\n'},
            {'author': {'login': 'other'}, 'url': PR.upper() + '?x=1', 'body': ''},
        ]
        page = {'data': {'node': {'comments': {
            'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': nodes}}}}
        result, calls = self.run_helper([(self.lookup(), 0), (page, 0)], action='read')
        expected = {'thread': THREAD, 'comments': [
            {'author': 'reviewer', 'url': COMMENT, 'body': body},
            {'author': 'ghost', 'url': PR + '#discussion_r124', 'body': 'Second\ncomment\n'},
            {'author': 'other', 'url': PR.upper() + '?x=1', 'body': ''},
        ]}
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(result.stdout, json.dumps(expected, ensure_ascii=False) + '\n')
        self.assertEqual(calls, [self.call(LOOKUP), self.call(query)])

    def test_read_paginates_in_order_with_exact_cursor_arguments(self):
        query = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'
        nodes = [{'author': {'login': login}, 'url': PR + '#discussion_' + login, 'body': login}
                 for login in ('first', 'second')]
        pages = [{'data': {'node': {'comments': {
            'pageInfo': {'hasNextPage': more, 'endCursor': cursor}, 'nodes': [node]}}}}
            for node, more, cursor in zip(nodes, (True, False), ('cursor=+/café', None))]
        result, calls = self.run_helper([(self.lookup(), 0)] + [(page, 0) for page in pages], action='read')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout), {'thread': THREAD, 'comments': [
            {'author': 'first', 'url': PR + '#discussion_first', 'body': 'first'},
            {'author': 'second', 'url': PR + '#discussion_second', 'body': 'second'}]})
        self.assertEqual(calls, [self.call(LOOKUP), self.call(query), self.call(query, after='cursor=+/café')])

    def test_read_refuses_unknown_or_foreign_ownership_before_comment_access(self):
        cases = [self.lookup('foreign/repository'), self.lookup(number=8),
                 {'data': {'node': None}}, {'data': {'node': {'__typename': 'Issue'}}},
                 {'errors': [], **self.lookup()}, [], 'bad json', self.lookup(number='7')]
        for response, code in [(value, 0) for value in cases] + [('failed lookup', 1)]:
            with self.subTest(response=response, code=code):
                result, calls = self.run_helper([(response, code)], action='read')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('refused: '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [self.call(LOOKUP)])

    def test_read_invalid_arguments_make_zero_calls(self):
        for arguments in ({'pr': PR + '/'}, {'pr': PR + '\n'}, {'pr': PR.replace('/7', '/0')},
                          {'pr': 'http://github.com/o/r/pull/7'}, {'thread': 'PRRT_'},
                          {'thread': 'PRRC_x'}):
            with self.subTest(arguments=arguments):
                result, calls = self.run_helper([], action='read', **arguments)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('refused: '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [])

    def test_read_page_failures_keep_stdout_empty_even_after_valid_pages(self):
        query = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'
        comment = {'author': {'login': 'reviewer'}, 'url': COMMENT, 'body': 'Complete\nbody'}
        connection = {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [comment]}
        bad_connections = [
            None, [], {}, {'nodes': [comment]},
            {**connection, 'pageInfo': None}, {**connection, 'pageInfo': []},
            {**connection, 'pageInfo': {}},
            {**connection, 'pageInfo': {'hasNextPage': False}},
            *[{**connection, 'pageInfo': {'hasNextPage': False, 'endCursor': value}}
              for value in ('', 1, [], {})],
            *[{**connection, 'pageInfo': {'hasNextPage': value}} for value in (None, 0, 1, 'false', [], {})],
            {'pageInfo': connection['pageInfo']},
            *[{**connection, 'nodes': value} for value in (None, {}, 'comments', 1)],
            *[{**connection, 'nodes': [value]} for value in (None, [], 'comment', {})],
            *[{**connection, 'nodes': [{**comment, field: value}]}
              for field in ('body', 'url') for value in (None, 1, [], {})],
            *[{**connection, 'nodes': [{key: value for key, value in comment.items() if key != field}]}
              for field in ('author', 'url', 'body')],
            *[{**connection, 'nodes': [{**comment, 'author': value}]}
              for value in ({}, [], 'author', {'login': None}, {'login': 1}, {'login': ''})],
            *[{**connection, 'nodes': [{**comment, 'url': url}]} for url in (
                'https://github.com/foreign/repository/pull/7#discussion_r1',
                PR.replace('/7', '/8') + '#discussion_r1', PR + '0#discussion_r1',
                'http://github.com/o/r/pull/7', 'x' + COMMENT)],
            {**connection, 'pageInfo': {'hasNextPage': True}},
            *[{**connection, 'pageInfo': {'hasNextPage': True, 'endCursor': value}}
              for value in (None, '', 1, [], {})],
        ]
        responses = [('failed page', 1), ('invalid json', 0), ([], 0),
                     ({'errors': [], 'data': {'node': {'comments': connection}}}, 0),
                     ({}, 0), ({'data': None}, 0), ({'data': {}}, 0)]
        responses += [({'data': {'node': node}}, 0) for node in
                      (None, [], 'node', {'__typename': 'Issue'})]
        responses += [({'data': {'node': {'comments': value}}}, 0) for value in bad_connections]
        first = {'data': {'node': {'comments': {
            **connection, 'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor1'}}}}}
        for response in responses:
            for later_page in (False, True):
                with self.subTest(response=response, later_page=later_page):
                    prefix = [(self.lookup(), 0)] + ([(first, 0)] if later_page else [])
                    result, calls = self.run_helper(prefix + [response], action='read')
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.startswith('failed: '), result.stderr)
                    self.assertEqual(result.stdout, '')
                    expected = [self.call(LOOKUP), self.call(query)]
                    if later_page:
                        expected.append(self.call(query, after='cursor1'))
                    self.assertEqual(calls, expected)

    def test_read_repeated_cursor_fails_before_another_request(self):
        query = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'
        page = {'data': {'node': {'comments': {
            'pageInfo': {'hasNextPage': True, 'endCursor': 'same'},
            'nodes': [{'author': None, 'url': COMMENT, 'body': 'Pending\ncontent'}]}}}}
        result, calls = self.run_helper([(self.lookup(), 0), (page, 0), (page, 0)], action='read')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(result.stderr.startswith('failed: '), result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertEqual(calls, [self.call(LOOKUP), self.call(query), self.call(query, after='same')])

    def test_read_empty_thread_and_cursor_cycles_fail_without_mutations(self):
        query = 'query($id:ID!,$after:String){node(id:$id){... on PullRequestReviewThread{comments(first:100,after:$after){pageInfo{hasNextPage endCursor}nodes{author{login}url body}}}}}'
        empty = {'data': {'node': {'comments': {
            'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': []}}}}
        page = lambda cursor: {'data': {'node': {'comments': {
            'pageInfo': {'hasNextPage': True, 'endCursor': cursor}, 'nodes': []}}}}
        for pages, cursors in (([empty], [None]), ([page('one'), empty], [None, 'one']),
                               ([page('one'), page('two'), page('one')], [None, 'one', 'two'])):
            with self.subTest(pages=pages):
                result, calls = self.run_helper([(self.lookup(), 0)] + [(value, 0) for value in pages], action='read')
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertTrue(result.stderr.startswith('failed: '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(calls, [self.call(LOOKUP)] + [self.call(query, after=cursor) for cursor in cursors])


reply_spec = importlib.util.spec_from_file_location('thread_reply_helper', HELPER)
reply_helper = importlib.util.module_from_spec(reply_spec)
reply_spec.loader.exec_module(reply_helper)


class WatcherTests(unittest.TestCase):
    """threads.sh lists unresolved threads from one pr_state.py snapshot, which pages past 100 threads."""

    def threads(self, *args, code=0):
        snapshot = {'threads': [
            {'id': 'PRRT_a', 'isResolved': False, 'path': 'a.py', 'line': 3, 'author': 'betterreview[bot]'},
            {'id': 'PRRT_b', 'isResolved': True, 'path': 'b.py', 'line': 4, 'author': 'betterreview'},
            {'id': 'PRRT_c', 'isResolved': False, 'path': 'c.py', 'line': None, 'author': None},
            {'id': 'PRRT_d', 'isResolved': False, 'path': 'd.py', 'line': 9, 'author': 'betterreview'}]}
        with tempfile.TemporaryDirectory() as directory:
            reader = Path(directory) / 'pr_state'
            reader.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > "{directory}/args"\n'
                              f"printf '%s\\n' '{json.dumps(snapshot)}'\nexit {code}\n")
            reader.chmod(0o700)
            result = subprocess.run(['/bin/bash', str(HELPER.with_name('threads.sh')), *args], text=True,
                                    capture_output=True, env={**os.environ, 'PR_STATE_CMD': str(reader)}, timeout=10)
            result.args_read = (Path(directory) / 'args').read_text()
            return result

    def test_watcher_prints_unresolved_threads_from_the_snapshot(self):
        result = self.threads('7')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.args_read, 'snapshot 7\n')
        self.assertEqual(result.stdout, 'PRRT_a\tbetterreview[bot]\ta.py:3\t\nPRRT_c\tghost\tc.py:0\t\n'
                                        'PRRT_d\tbetterreview\td.py:9\t\n')
        self.assertEqual(self.threads('7', 'betterreview').stdout,
                         'PRRT_a\tbetterreview[bot]\ta.py:3\t\nPRRT_d\tbetterreview\td.py:9\t\n')
        self.assertEqual(self.threads('7', 'ghost').stdout, 'PRRT_c\tghost\tc.py:0\t\n')
        failed = self.threads('7', code=75)
        self.assertEqual(failed.returncode, 75)
        self.assertEqual(failed.stdout, '')
        self.assertIn('/../../ship/scripts/pr_state.py', HELPER.with_name('threads.sh').read_text())


class ApiGateTests(unittest.TestCase):
    def assert_guarded(self, result):
        """The rule denies the write."""
        self.assertEqual(result.get('permissionDecision'), 'deny', result)

    def decision(self, command, agent_type, cwd=None, session_id=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            try:
                ultraship.pre({'agent_type': agent_type, 'cwd': cwd, 'tool_name': 'Bash', 'session_id': session_id,
                               'tool_input': {'command': command}})
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        text = output.getvalue()
        return json.loads(text)['hookSpecificOutput'] if text else {}

    def test_writer_admits_literal_commit_abbreviation_override(self):
        command = ('git -C /abs/lane -c core.abbrev=40 commit --only '
                   '-m "fix(mcp): pull editable skill versions" -- src/example.py')
        self.assertEqual(self.decision(command, 'ship:writer--sol'), {})
        for shell, rule in (
            ('git -C /abs/lane config --local core.abbrev 40', 'git stored config write rule'),
            ('git -C /abs/lane -c core.abbrev=40 status', 'git config value rule'),
            (command.replace('core.abbrev=40', 'core.editor=cat'), 'git config value rule'),
            (command.replace('core.abbrev=40', 'core.abbrev=12'), 'git config value rule'),
            (command + ' && git push origin HEAD', 'git remote writer rule (push)'),
        ):
            with self.subTest(command=shell):
                result = self.decision(shell, 'ship:writer--sol')
                self.assert_guarded(result)
                self.assertIn(rule, result['permissionDecisionReason'])

    def test_encoded_shell_decisions_match_the_base(self):
        for caller in ('', 'ship:driver'):
            with self.subTest(caller=caller):
                self.assertNotEqual(self.decision("printf '%s' $'api'", caller).get('permissionDecision'), 'deny')
                self.assert_guarded(self.decision(r"printf '%s' $'\x1b api'", caller))
                self.assertNotEqual(self.decision('printf "%s" "unterminated gh', caller).get('permissionDecision'), 'deny')
                self.assert_guarded(self.decision('git --config-env=alias.x=V x', caller))

    def test_quoted_api_writes_stay_refused_for_each_caller(self):
        for route in ('issues/7/comments', 'pulls/7/comments'):
            command = f'test "$(gh api -X POST repos/o/r/{route} -f body=x)" = abc'
            for caller in ('', 'ship:driver', 'ship:writer--sol'):
                with self.subTest(route=route, caller=caller):
                    self.assert_guarded(self.decision(command, caller))

    def test_relative_comment_body_file_stays_behind_the_merge_gate(self):
        result = self.decision('gh pr comment 7 --body-file .scratch/reconciliation.md', 'ship:driver')
        self.assert_guarded(result)
        self.assertIn('one lone command with a literal absolute `--body-file` path', result['permissionDecisionReason'])

    def test_only_the_coc_session_writes_rulesets(self):
        writes = ('gh api --method PUT repos/o/r/rulesets/123 --input ruleset.json',
                  'gh api -X POST repos/o/.github/rulesets --input ruleset.json',
                  'gh api repos/o/r/rulesets --input ruleset.json',
                  "cd /work/coc/.scratch && gh api -X PUT repos/o/r/rulesets/123 --input rs.json --jq '[.rules[].type]'")
        refused = ('gh api -X PATCH repos/o/r/rulesets/123 --input ruleset.json',
                   'gh api -X DELETE repos/o/r/rulesets/123',
                   'gh api -X PUT repos/o/r/rulesets --input ruleset.json',
                   'gh api -X POST repos/o/r/rulesets/123 --input ruleset.json',
                   'gh api -X PUT repos/o/r/rulesets/123 --input "$BODY_FILE"',
                   'gh api -X PUT repos/o/r/rulesets/123 --input rs.json && gh api -X POST repos/o/r/issues/1/comments -f body=x',
                   'gh api -X POST repos/o/r/issues/1/comments -f body=x',
                   'gh api -X PUT repos/o/r/branches/main/protection --input p.json')
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime.json'
            runtime.write_text(json.dumps({'owner': {'session_id': 'coc-session', 'workspace': directory}}))
            with patch.object(ultraship, 'COC_RUNTIME', runtime):
                for command in writes:
                    with self.subTest(command=command):
                        self.assertEqual(self.decision(command, '', session_id='coc-session'), {})
                        for caller, session in (('', 'lane-session'), ('', None), ('ship:driver', 'coc-session'),
                                                ('ship:writer--sol', 'coc-session')):
                            self.assert_guarded(self.decision(command, caller, session_id=session))
                for command in refused:
                    with self.subTest(command=command):
                        self.assert_guarded(self.decision(command, '', session_id='coc-session'))
            with patch.object(ultraship, 'COC_RUNTIME', Path(directory) / 'missing.json'):
                self.assert_guarded(self.decision(writes[0], '', session_id='coc-session'))


if __name__ == '__main__':
    unittest.main()

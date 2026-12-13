"""Synthetic row conflict resolution: per-block choices, merge-state proofs, and a closed output grammar."""
import contextlib
import errno
import hashlib
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'plugins/ship/skills/ship/scripts/row_conflict.py'
CLAIM_ROWS = ROOT / 'plugins/ship/skills/ship/scripts/claim_rows.py'
spec = importlib.util.spec_from_file_location('row_conflict_tool', TOOL)
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

SENTINEL = 'PRIVATE_SENTINEL_5d1e'
ROWS, OTHER, THIRD = 'tests/mutation/rows.toml', 'tests/mutation/other.toml', 'tests/mutation/third.toml'
KINDS = ('row', 'hand_run', 'retired')
ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'Fixture',
       'GIT_AUTHOR_EMAIL': 'fixture@example.invalid', 'GIT_COMMITTER_NAME': 'Fixture',
       'GIT_COMMITTER_EMAIL': 'fixture@example.invalid'}
ID = r'[A-Za-z0-9][A-Za-z0-9._:/@+-]*'
# A4's key pattern is [a-z_]+; B3's `file_sha256` field adds digits after the first letter.
LINE = re.compile(rf'[a-z_][a-z0-9_]*=([0-9]+|yes|no|[0-9a-f]{{64}}|({ID})(,{ID})*|)')
TYPES = {'int': '[0-9]+', 'flag': 'yes|no', 'hex': '[0-9a-f]{64}', 'choice': 'ours|theirs|both',
         'ids': rf'(?:{ID}(?:,{ID})*)?'}
FIELDS = {'file_sha256': 'hex', 'blocks': 'int', 'block': 'int', 'lines': 'int', 'markers': 'int', 'split': 'flag',
          'ours_ids': 'ids', 'theirs_ids': 'ids', 'base_ids': 'ids', 'shared_ids': 'ids', 'differing_ids': 'ids',
          'choice': 'choice', 'kept_ids': 'ids', 'dropped_ids': 'ids', 'changed_ids': 'ids', 'outside_equal': 'flag',
          'parse': 'flag', 'written': 'flag', 'ids': 'ids', 'main_tip': 'flag'}
BLOCK_FIELDS = {'block', 'lines', 'markers', 'split', 'ours_ids', 'theirs_ids', 'base_ids', 'shared_ids',
                'differing_ids', 'choice', 'kept_ids', 'dropped_ids', 'changed_ids'}
PROJECT = f'[project]\nname = "{SENTINEL}"\n'


def table(row_id, kind='row', **fields):
    values = {'claim': 'c', 'file': 'app.py', 'old': 'o', 'new': 'n', 'test': 't', **fields}
    return f'\n[[{kind}]]\nid = "{row_id}"\n' + ''.join(f'{key} = "{SENTINEL} {value}"\n' for key, value in values.items())


BASE = PROJECT + table('X') + table('Y')
MAIN_DUPS = table('B01') + table('B02')  # IDs that main already repeats across sibling row files


def two_blocks(row_id):
    """A row whose ID and `test` differ per side; Git joins conflicts that fewer than four lines separate."""
    return table(row_id, test='t' + row_id, failure_contains='f')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def records(out):
    """Group output lines into files, and each file's block lines into blocks."""
    files = []
    for line in out:
        key, _, value = line.partition('=')
        if not files or key == 'file_sha256' or 'written' in files[-1]:
            files.append({'_blocks': []})
        if key == 'block':
            files[-1]['_blocks'].append({})
        (files[-1]['_blocks'][-1] if key in BLOCK_FIELDS else files[-1])[key] = value
    return files


def ids_by_kind(path):
    document = tomllib.loads(Path(path).read_text())
    return {kind: [table['id'] for table in document.get(kind, [])] for kind in KINDS if kind in document}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        self.env = {**os.environ, **ENV}
        self.repos = itertools.count()

    def git(self, *args, check=True):
        return subprocess.run(['git', '-C', str(self.repo), *args], capture_output=True, env=self.env, check=check)

    def conflict(self, files, style='merge'):
        """Merge origin/main into the lane with a conflict; `files` maps a path to its base, lane and main text.

        A text of None deletes the file in that commit.
        """
        self.repo = self.root / f'repo{next(self.repos)}'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')

        def commit(index, message):
            for name, texts in files.items():
                (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
                if texts[index] is None:
                    (self.repo / name).unlink(missing_ok=True)
                else:
                    (self.repo / name).write_bytes(texts[index].encode())
            self.git('add', '-A')
            self.git('commit', '-qm', message)
        commit(0, 'base')
        self.git('checkout', '-qb', 'lane')
        commit(1, 'lane')
        self.git('checkout', '-q', 'main')
        commit(2, 'main')
        self.git('update-ref', 'refs/remotes/origin/main', 'main')
        self.git('checkout', '-q', 'lane')
        self.assertEqual(self.git('-c', f'merge.conflictStyle={style}', 'merge', '-q', 'origin/main',
                                  check=False).returncode, 1)
        return [self.repo / name for name in files]

    def t1(self, style='merge'):
        return self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B'))}, style)[0]

    def check_streams(self, *streams):
        for stream in streams:
            self.assertNotIn(SENTINEL, stream)
            for line in stream.splitlines():
                if line.startswith('refused: '):
                    self.assertIn(line.removeprefix('refused: '), rc.REASONS, line)
                    continue
                self.assertRegex(line, '^' + LINE.pattern + '$')
                key, _, value = line.partition('=')
                self.assertIn(key, FIELDS, line)
                self.assertRegex(value, '^(?:' + TYPES[FIELDS[key]] + ')$', line)

    def tool(self, *args, env=None):
        done = subprocess.run([sys.executable, '-I', str(TOOL), *map(str, args)], capture_output=True, text=True,
                              env=env or self.env, timeout=60)
        self.check_streams(done.stdout, done.stderr)
        self.assertEqual(done.stderr, '')
        return done.returncode, done.stdout.splitlines()

    def in_process(self, *args):
        output = io.StringIO()
        with patch.dict(os.environ, ENV), contextlib.redirect_stdout(output):
            code = rc.main([str(arg) for arg in args])
        self.check_streams(output.getvalue())
        return code, output.getvalue().splitlines()

    def listed(self, *paths):
        code, out = self.tool('list', *paths)
        self.assertEqual(code, 0, out)
        return records(out)

    def apply_args(self, path, *choices):
        return [path, digest(path)] + [word for number, choice in enumerate(choices, 1)
                                        for word in ('--hunk', f'{number}={choice}')]

    def applied(self, args):
        code, out = self.tool('apply', *args)
        self.assertEqual(code, 0, out)
        return records(out)

    def assert_clean_folder(self, path):
        self.assertEqual([name for name in os.listdir(path.parent) if name.startswith('.row-')], [])

    def assert_refused(self, args, reason, *context, run=None):
        paths = [Path(arg) for arg in args if str(arg).endswith('.toml') and Path(arg).exists()]
        before = {path: path.read_bytes() for path in paths}
        code, out = (run or self.tool)(*args)
        self.assertEqual(code, 2, out)
        self.assertEqual(out, [*context, 'refused: ' + reason])
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
            self.assert_clean_folder(path)


class ListTests(Case):
    def test_t1_append_append_splits_a_row(self):
        path = self.t1()
        listed, = self.listed(path)
        self.assertEqual((listed['file_sha256'], listed['blocks']), (digest(path), '1'))
        start = path.read_text().splitlines().index('<<<<<<< HEAD') + 1
        self.assertEqual(listed['_blocks'], [{
            'block': '1', 'lines': str(start), 'markers': '3', 'split': 'yes', 'ours_ids': 'A', 'theirs_ids': 'B',
            'base_ids': '', 'shared_ids': '', 'differing_ids': ''}])

    def test_t2_both_sides_change_one_row(self):
        for style, markers, base in (('merge', '3', ''), ('diff3', '4', 'X'), ('zdiff3', '4', 'X')):
            with self.subTest(style=style):
                path, = self.conflict({ROWS: (BASE, PROJECT + table('X', old='o2') + table('Y'),
                                              PROJECT + table('X', old='o3') + table('Y'))}, style)
                block, = self.listed(path)[0]['_blocks']
                self.assertEqual((block['markers'], block['base_ids'], block['ours_ids'], block['theirs_ids'],
                                  block['shared_ids'], block['differing_ids'], block['split']),
                                 (markers, base, 'X', 'X', 'X', 'X', 'yes'))

    def test_t11_conflict_outside_row_tables_is_refused(self):
        path, = self.conflict({ROWS: (BASE, BASE.replace(f'"{SENTINEL}"', f'"{SENTINEL} lane"'),
                                      BASE.replace(f'"{SENTINEL}"', f'"{SENTINEL} main"'))})
        self.assert_refused(['list', path], 'conflict outside row tables')
        self.assert_refused(['apply', *self.apply_args(path, 'ours')], 'conflict outside row tables')

    def test_b2_list_refuses_a_duplicate_id_across_files(self):
        paths = self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                               OTHER: (PROJECT, PROJECT + table('P'), PROJECT + table('B'))})
        self.assert_refused(['list', *paths], 'duplicate row id', 'ids=B')


class ApplyTests(Case):
    def test_t3_both_keeps_every_table_and_leaves_the_index_unmerged(self):
        path = self.t1()
        image = path.read_text()
        result, = self.applied(self.apply_args(path, 'both'))
        self.assertEqual(result, {'_blocks': [{'block': '1', 'choice': 'both', 'kept_ids': 'A,B', 'dropped_ids': '',
                                               'changed_ids': ''}], 'outside_equal': 'yes', 'parse': 'yes',
                                  'written': 'yes'})
        # The replaced span starts at the hoisted header's blank line, so everything before it stays byte-equal.
        self.assertEqual(path.read_text(), BASE + table('A') + table('B'))
        self.assertTrue(image.startswith(BASE))
        self.assertTrue(self.git('ls-files', '-u', '--', ROWS).stdout)
        self.assert_clean_folder(path)

    def test_b1_both_emits_complete_tables_with_their_shared_suffix(self):
        path = self.t1()
        self.applied(self.apply_args(path, 'both'))
        rows = tomllib.loads(path.read_text())['row']
        self.assertEqual([row['id'] for row in rows], ['X', 'Y', 'A', 'B'])
        for row in rows:
            self.assertEqual(set(row), {'id', 'claim', 'file', 'old', 'new', 'test'})

    def test_t4_identical_shared_table_appears_once(self):
        # merge-ort's histogram diff keeps C outside the blocks: B is inserted before C, and A after it.
        path, = self.conflict({ROWS: (BASE, BASE + table('C') + table('A'), BASE + table('B') + table('C'))})
        listed = self.listed(path)[0]['_blocks']
        self.assertEqual([(block['ours_ids'], block['theirs_ids']) for block in listed], [('C', 'B,C'), ('A', '')])
        result, = self.applied(self.apply_args(path, 'both', 'both'))
        self.assertEqual([block['kept_ids'] for block in result['_blocks']], ['C,A,B', 'C,A,B'])
        self.assertEqual(path.read_text(), BASE + table('C') + table('A') + table('B'))

    def test_identical_retired_tables_in_one_block(self):
        shared = table('R', 'retired') + table('S', 'retired')
        path, = self.conflict({ROWS: (BASE, BASE + shared + table('A'), BASE + table('B') + shared)}, 'diff3')
        block, = self.listed(path)[0]['_blocks']
        self.assertEqual(block['shared_ids'], 'R,S')
        result, = self.applied(self.apply_args(path, 'both'))
        self.assertEqual(result['_blocks'][0]['kept_ids'], 'R,S,A,B')
        self.assertEqual(path.read_bytes(), (BASE + shared + table('A') + table('B')).encode())

    def separated(self, first, last):
        middle = table('X') + table('Y')
        base = PROJECT + table('L') + middle + table('M')
        lane = PROJECT + first + middle + table('A')
        main = PROJECT + table('B') + middle + last
        path, = self.conflict({ROWS: (base, lane, main)}, 'diff3')
        self.assertEqual(self.listed(path)[0]['blocks'], '2')
        return path

    def test_identical_retired_tables_in_separate_blocks(self):
        shared = table('R', 'retired') + table('S', 'retired')
        path = self.separated(shared, shared)
        self.assert_refused(['apply', *self.apply_args(path, 'ours', 'theirs')], 'row id dropped', 'ids=A,B')
        self.applied(self.apply_args(path, 'both', 'both'))
        self.assertEqual(ids_by_kind(path), {'row': ['B', 'X', 'Y', 'A'], 'retired': ['R', 'S']})

    def test_shared_tables_require_exact_bytes(self):
        shared = table('R', 'retired')
        lines = shared.splitlines(keepends=True)
        lines[-2], lines[-1] = lines[-1], lines[-2]
        for difference, other in (('whitespace', ' \t\n' + shared), ('comment', f'# {SENTINEL}\n' + shared),
                                  ('field order', ''.join(lines))):
            with self.subTest(difference=difference, blocks=1):
                path, = self.conflict({ROWS: (BASE, BASE + shared + table('A'), BASE + table('B') + other)}, 'diff3')
                self.assert_refused(['apply', *self.apply_args(path, 'both')], 'row id differs on both sides',
                                    'block=1', 'ids=R')
            with self.subTest(difference=difference, blocks=2):
                path = self.separated(shared, other)
                self.assert_refused(['apply', *self.apply_args(path, 'both', 'both')], 'row id differs on both sides',
                                    'ids=R')

    def test_identical_row_in_a_block_and_a_clean_merge(self):
        shared = table('K')
        lane = PROJECT + shared + table('X') + table('Y') + table('A')
        path, = self.conflict({ROWS: (BASE, lane, BASE + shared)}, 'diff3')
        self.applied(self.apply_args(path, 'both'))
        self.assertEqual(path.read_bytes(), lane.encode())

    def test_separate_blocks_name_only_differing_ids(self):
        shared = table('R', 'retired')
        path = self.separated(table('K') + shared + table('Z'),
                              table('K', old='other') + shared + table('Z').replace('id =', 'id  ='))
        self.assert_refused(['apply', *self.apply_args(path, 'both', 'both')], 'row id differs on both sides',
                            'ids=K,Z')

    def test_identical_repeat_in_one_parent_is_refused_even_inside_one_block(self):
        path, = self.conflict({ROWS: (BASE, BASE + table('A') * 2, BASE + table('B'))}, 'diff3')
        self.assert_refused(['apply', *self.apply_args(path, 'both')], 'duplicate row id', 'ids=A')

    def test_unchosen_parent_repeats_a_selected_id(self):
        once = BASE + table('A')
        twice = BASE + table('A', old='other') + table('A', 'retired')
        for choice, lane, main in (('ours', once, twice), ('theirs', twice, once)):
            with self.subTest(choice=choice):
                path, = self.conflict({ROWS: (BASE, lane, main)}, 'diff3')
                self.assert_refused(['apply', *self.apply_args(path, choice)], 'duplicate row id', 'ids=A')

    def test_ours_refuses_to_drop_ids_only_theirs_has(self):
        main = BASE + table('R', 'retired') + table('H', 'hand_run')
        path, = self.conflict({ROWS: (BASE, BASE + table('A'), main)}, 'diff3')
        self.assert_refused(['apply', *self.apply_args(path, 'ours')], 'row id dropped', 'ids=H,R')

    def test_both_refuses_a_clean_deletion_outside_the_block(self):
        path, = self.conflict({ROWS: (BASE, PROJECT + table('Y') + table('A'), BASE + table('B'))})
        self.assert_refused(['apply', *self.apply_args(path, 'both')], 'row id dropped', 'ids=X')

    def test_t5_differing_shared_id_refuses_both_and_passes_one_side(self):
        files = {ROWS: (BASE, PROJECT + table('X', old='o2') + table('Y'), PROJECT + table('X', old='o3') + table('Y'))}
        path, = self.conflict(files)
        self.assert_refused(['apply', *self.apply_args(path, 'both')], 'row id differs on both sides',
                            'block=1', 'ids=X')
        for choice in ('ours', 'theirs'):
            with self.subTest(choice=choice):
                path, = self.conflict(files)
                block, = self.applied(self.apply_args(path, choice))[0]['_blocks']
                self.assertEqual((block['kept_ids'], block['dropped_ids'], block['changed_ids']), ('X', '', 'X'))
                self.assertEqual(path.read_text(), files[ROWS][1 if choice == 'ours' else 2])

    def test_t6_ours_and_claim_rows_refuse_a_missing_main_row(self):
        path = self.t1()
        self.assert_refused(['apply', *self.apply_args(path, 'ours')], 'row id dropped', 'ids=B')
        path.write_text(BASE + table('A'))  # exercise the independent claim check on a lossy merge
        self.git('add', '--', ROWS)
        self.git('commit', '-q', '--no-edit')
        head = self.git('rev-parse', 'HEAD').stdout.decode().strip()
        body = self.root / 'body.md'
        body.write_text('')
        done = subprocess.run([sys.executable, '-I', str(CLAIM_ROWS), '--worktree', str(self.repo), '--head', head,
                               '--body-file', str(body)], capture_output=True, text=True, env=self.env)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertRegex(done.stdout, rf'^refused: {ROWS}#B from the main merge base [0-9a-f]{{12}} is missing')
        self.assertNotIn(SENTINEL, done.stdout + done.stderr)

    def test_t7_theirs_refuses_the_unclaimed_lane_loss(self):
        path = self.t1()
        self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'row id dropped', 'ids=A')

    def test_t12_row_and_retired_table_with_one_id(self):
        path, = self.conflict({ROWS: (BASE, BASE + table('Z'), BASE + table('Z', kind='retired'))})
        block, = self.listed(path)[0]['_blocks']
        self.assertEqual((block['shared_ids'], block['differing_ids']), ('Z', 'Z'))
        self.assert_refused(['apply', *self.apply_args(path, 'both')], 'row id differs on both sides',
                            'block=1', 'ids=Z')
        block, = self.applied(self.apply_args(path, 'theirs'))[0]['_blocks']
        self.assertEqual((block['dropped_ids'], block['changed_ids']), ('', 'Z'))
        self.assertEqual(ids_by_kind(path), {'row': ['X', 'Y'], 'retired': ['Z']})

    def test_t13_choice_and_digest_refusals(self):
        path = self.t1()
        sha = digest(path)
        for words, reason in (([], 'hunk choices do not match blocks'),
                              (['--hunk', '1=both', '--hunk', '2=ours'], 'hunk choices do not match blocks'),
                              (['--hunk', '1=both', '--hunk', '1=both'], 'repeated hunk'),
                              (['--hunk', '1=mine'], 'invalid arguments'),
                              (['--hunk', '1=Both'], 'invalid arguments')):
            with self.subTest(words=words):
                self.assert_refused(['apply', path, sha, *words], reason)
        self.assert_refused(['apply', path, '0' * 64, '--hunk', '1=both'], 'row file digest differs')

    def test_t14_crlf_file_keeps_its_line_endings(self):
        def crlf(text):
            return text.replace('\n', '\r\n')
        path, = self.conflict({ROWS: (crlf(BASE), crlf(BASE + table('A')), crlf(BASE + table('B')))})
        self.assertEqual(self.listed(path)[0]['_blocks'][0]['split'], 'yes')
        self.applied(self.apply_args(path, 'both'))
        self.assertEqual(path.read_bytes(), crlf(BASE + table('A') + table('B')).encode())

    def test_t14_failed_replace_leaves_the_file_and_no_stage_file(self):
        path = self.t1()
        with patch.object(rc.os, 'replace', side_effect=OSError(SENTINEL)):
            self.assert_refused(['apply', *self.apply_args(path, 'both')], 'write failed', run=self.in_process)

    def test_t15_two_raw_blocks_in_one_table_take_their_own_choices(self):
        files = {ROWS: (BASE, BASE + two_blocks('A'), BASE + two_blocks('B'))}
        path, = self.conflict(files)
        self.assertEqual(len(self.listed(path)[0]['_blocks']), 2)
        self.assert_refused(['apply', *self.apply_args(path, 'both', 'ours')], 'mixed choices in one table span',
                            'block=2')
        self.assert_refused(['apply', *self.apply_args(path, 'theirs', 'both')], 'mixed choices in one table span',
                            'block=1')
        self.assert_refused(['apply', *self.apply_args(path, 'ours', 'theirs')], 'row id dropped', 'ids=B')
        lane = BASE + two_blocks('A')
        main = BASE + two_blocks('A').replace('id =', 'id  =').replace('tA', 'tB')
        path, = self.conflict({ROWS: (BASE, lane, main)})
        result, = self.applied(self.apply_args(path, 'ours', 'theirs'))
        self.assertEqual([(block['choice'], block['kept_ids'], block['dropped_ids'], block['changed_ids'])
                          for block in result['_blocks']], [('ours', 'A', '', 'A'), ('theirs', 'A', '', 'A')])
        self.assertEqual(path.read_text(), main.replace('id  = "A"', 'id = "A"'))

    def test_c1_both_on_two_blocks_in_one_table_keeps_each_table_once(self):
        path, = self.conflict({ROWS: (BASE, BASE + two_blocks('A'), BASE + two_blocks('B'))})
        self.assertEqual(len(self.listed(path)[0]['_blocks']), 2)
        result, = self.applied(self.apply_args(path, 'both', 'both'))
        self.assertEqual([block['kept_ids'] for block in result['_blocks']], ['A,B', 'A,B'])
        self.assertEqual(path.read_text(), BASE + two_blocks('A') + two_blocks('B'))

    def test_c1_both_on_blocks_in_two_touching_tables(self):
        path, = self.conflict({ROWS: (BASE, BASE + table('A') + table('C'), BASE + table('B') + table('D'))})
        self.assertEqual(len(self.listed(path)[0]['_blocks']), 2)
        self.applied(self.apply_args(path, 'both', 'both'))
        self.assertEqual(path.read_text(), BASE + table('A') + table('C') + table('B') + table('D'))

    def test_b1_two_files_take_different_choices_in_two_calls(self):
        paths = self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                               OTHER: (PROJECT, PROJECT + table('P'), PROJECT + table('P', old='other'))})
        first, = self.applied(self.apply_args(paths[0], 'both'))
        second, = self.applied(self.apply_args(paths[1], 'ours'))
        self.assertEqual((first['_blocks'][0]['kept_ids'], second['_blocks'][0]['changed_ids']), ('A,B', 'P'))
        self.assertEqual((paths[0].read_text(), paths[1].read_text()),
                         (BASE + table('A') + table('B'), PROJECT + table('P')))

    def test_b2_apply_takes_one_row_file(self):
        paths = self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                               OTHER: (PROJECT, PROJECT + table('P'), PROJECT + table('Q'))})
        for args in ([*self.apply_args(paths[0], 'both'), *self.apply_args(paths[1], 'both')],
                     [*self.apply_args(paths[0]), *self.apply_args(paths[1], 'both')]):
            with self.subTest(args=len(args)):
                self.assert_refused(['apply', *args], 'invalid arguments')

    def test_c2_a_later_call_refuses_an_id_that_a_sibling_file_keeps(self):
        paths = self.conflict({ROWS: (BASE, BASE + table('K'), BASE + table('B')),
                               OTHER: (PROJECT, PROJECT + table('P'), PROJECT + table('K'))})
        self.applied(self.apply_args(paths[0], 'both'))  # the sibling still holds markers, so it is skipped
        self.assert_refused(['apply', *self.apply_args(paths[1], 'both')], 'duplicate row id', 'ids=K')
        self.assert_refused(['apply', *self.apply_args(paths[1], 'ours')], 'row id dropped', 'ids=K')

    def test_c2_the_sibling_scan_and_the_replace_run_under_the_folder_lock(self):
        files = {ROWS: (BASE, BASE + table('K'), BASE + table('B')),
                 OTHER: (PROJECT, PROJECT + table('P'), PROJECT + table('K'))}
        lock, scan, replace, events = rc.folder_lock, rc.sibling_ids, os.replace, []

        @contextlib.contextmanager
        def after_another_call(folder):
            with lock(folder):
                events.append('lock')
                if resolve_sibling:  # another call wrote the sibling just before this call took the lock
                    paths[1].write_text(PROJECT + table('P') + table('K'))
                yield
                events.append('unlock')

        def scanned(*args):
            events.append('scan')
            return scan(*args)

        def replaced(source, target):
            events.append('replace')
            return replace(source, target)
        with patch.object(rc, 'folder_lock', after_another_call), patch.object(rc, 'sibling_ids', scanned), \
                patch.object(rc.os, 'replace', replaced):
            resolve_sibling, paths = True, self.conflict(files)
            self.assert_refused(['apply', *self.apply_args(paths[0], 'both')], 'duplicate row id', 'ids=K',
                                run=self.in_process)
            self.assertEqual(events, ['lock', 'scan'])
            resolve_sibling, paths, events[:] = False, self.conflict(files), []
            self.assertEqual(self.in_process('apply', *self.apply_args(paths[0], 'both'))[0], 0)
            self.assertEqual(events, ['lock', 'scan', 'replace', 'unlock'])

    def main_duplicates(self, rows_lane=table('A'), other_main=''):
        """Main and its merge base repeat B01 and B02 in a sibling; the lane and main each append to the row file."""
        return self.conflict({ROWS: (BASE + MAIN_DUPS, BASE + MAIN_DUPS + rows_lane, BASE + MAIN_DUPS + table('B')),
                              OTHER: (PROJECT + MAIN_DUPS, PROJECT + MAIN_DUPS, PROJECT + MAIN_DUPS + other_main)})

    def test_main_sibling_duplicates_pass_every_choice(self):
        for choice, added in (('theirs', table('B')), ('ours', table('B', old='other')), ('both', table('A') + table('B'))):
            with self.subTest(choice=choice):
                path, other = self.main_duplicates(rows_lane=table('A') if choice == 'both' else table('B', old='other'))
                result, = self.applied(self.apply_args(path, choice))
                self.assertEqual((result['_blocks'][0]['choice'], result['written']), (choice, 'yes'))
                self.assertEqual(path.read_text(), BASE + MAIN_DUPS + added)
                self.assertEqual(other.read_text(), PROJECT + MAIN_DUPS)

    def test_a_new_sibling_duplicate_beside_main_duplicates_is_refused(self):
        for choice in ('ours', 'both'):  # main adds A to the sibling, and these choices keep the lane's A
            with self.subTest(choice=choice):
                path, _ = self.main_duplicates(other_main=table('A'))
                self.assert_refused(['apply', *self.apply_args(path, choice)], 'duplicate row id', 'ids=A')
        path, _ = self.main_duplicates(other_main=table('A'))
        self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'row id dropped', 'ids=A')

    def test_a_duplicate_inside_the_result_is_refused_beside_main_duplicates(self):
        path, _ = self.main_duplicates(rows_lane=table('B01', old='o2'))
        self.assertEqual(len(self.listed(path)[0]['_blocks']), 1)
        self.assert_refused(['apply', *self.apply_args(path, 'ours')], 'duplicate row id', 'ids=B01')
        self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'duplicate row id', 'ids=B01')

    def test_a_third_sibling_duplicate_beside_a_main_duplicate_is_refused(self):
        # Main adds K to the row file and to its sibling; the lane adds L to the row file and K to a third file.
        files = {ROWS: (BASE, BASE + table('L'), BASE + table('K')),
                 OTHER: (PROJECT, PROJECT, PROJECT + table('K')),
                 THIRD: (PROJECT, PROJECT + table('K'), PROJECT)}
        for choice in ('theirs', 'both'):  # these choices write main's K beside the third file's K
            with self.subTest(choice=choice):
                path = self.conflict(files)[0]
                self.assert_refused(['apply', *self.apply_args(path, choice)], 'duplicate row id', 'ids=K')
        path = self.conflict(files)[0]
        self.assert_refused(['apply', *self.apply_args(path, 'ours')], 'row id dropped', 'ids=K')

    def test_a_duplicate_in_a_third_file_after_the_lane_deletes_the_main_sibling_is_refused(self):
        # Main keeps K in the row file and in its sibling; the lane deletes the sibling and adds K to a third file.
        files = {ROWS: (BASE + table('K'), BASE + table('K') + table('L'), BASE + table('K') + table('M')),
                 OTHER: (PROJECT + table('K'), None, PROJECT + table('K')),
                 THIRD: (PROJECT, PROJECT + table('K'), PROJECT)}
        for choice in ('ours', 'theirs', 'both'):
            with self.subTest(choice=choice):
                path, other, _ = self.conflict(files)
                self.assertFalse(other.exists())
                self.assert_refused(['apply', *self.apply_args(path, choice)], 'duplicate row id', 'ids=K')

    def test_a_sibling_with_a_marker_like_string_line_keeps_its_ids(self):
        sibling = PROJECT + "\n[[row]]\nid = \"K\"\nold = '''\n=======\n" + SENTINEL + "\n'''\n"
        self.assertEqual(tomllib.loads(sibling)['row'][0]['id'], 'K')
        files = {ROWS: (BASE, BASE + table('K'), BASE + table('B')), OTHER: (sibling,) * 3}
        for choice in ('ours', 'both'):  # these choices add the lane's K beside the sibling's K
            with self.subTest(choice=choice):
                path = self.conflict(files)[0]
                self.assert_refused(['apply', *self.apply_args(path, choice)], 'duplicate row id', 'ids=K')
        path = self.conflict(files)[0]
        self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'row id dropped', 'ids=K')

    def test_an_unreadable_sibling_refuses_the_resolution(self):
        files = {ROWS: (BASE, BASE + table('K'), BASE + table('B')), OTHER: (PROJECT + table('K'),) * 3}
        path, other = self.conflict(files)
        self.assert_refused(['apply', *self.apply_args(path, 'both')], 'duplicate row id', 'ids=K')
        opened = os.open

        def failing_open(target, *args, **kwargs):
            if os.fspath(target) == str(other):
                raise PermissionError(errno.EACCES, SENTINEL)
            return opened(target, *args, **kwargs)

        class FailingRead(io.FileIO):
            def read(self, *args):
                raise OSError(errno.EIO, SENTINEL)

        def failing_read(handle, mode):
            if os.path.samestat(os.fstat(handle), os.stat(other)):
                return FailingRead(handle, 'r')
            return open(handle, mode)
        for step, seam in (('open', patch.object(rc.os, 'open', failing_open)),
                           ('read', patch.object(rc, 'open', failing_read, create=True))):
            for choice in ('ours', 'both', 'theirs'):  # the sibling's IDs are unknown, so every choice refuses
                with self.subTest(step=step, choice=choice):
                    path, other = self.conflict(files)
                    with seam:
                        self.assert_refused(['apply', *self.apply_args(path, choice)], 'sibling row file unreadable',
                                            run=self.in_process)
                    self.assertEqual(other.read_text(), PROJECT + table('K'))
        path, other = self.conflict(files)
        self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'row id dropped', 'ids=K')
        other.write_text(PROJECT)
        self.applied(self.apply_args(path, 'both'))
        self.assertEqual(path.read_text(), BASE + table('K') + table('B'))

    def test_a6_table_kind_transitions(self):
        for first, second in itertools.permutations(KINDS, 2):
            with self.subTest(first=first, second=second):
                path, = self.conflict({ROWS: (BASE, BASE + table('A', kind=first), BASE + table('B', kind=second))})
                self.applied(self.apply_args(path, 'both'))
                expected = {'row': ['X', 'Y']}
                for kind, row_id in ((first, 'A'), (second, 'B')):
                    expected.setdefault(kind, []).append(row_id)
                self.assertEqual(ids_by_kind(path), expected)
                path, = self.conflict({ROWS: (BASE, BASE + table('Z', kind=first), BASE + table('Z', kind=second))})
                self.assert_refused(['apply', *self.apply_args(path, 'both')], 'row id differs on both sides',
                                    'block=1', 'ids=Z')

    def test_a6_bytes_outside_raw_blocks_stay_exact(self):
        head = f'# note {SENTINEL}  \n\n'
        base = head + PROJECT + table('X') + '\n\n# middle\t\n' + table('Y') + '\n'
        lane = base.replace('# note', '# lane note').replace(f'old = "{SENTINEL} o"', f'old = "{SENTINEL} o2"', 1)
        main_y = (f'id = "Y"\nclaim = "{SENTINEL} c"', f'id = "Y"\nclaim = "{SENTINEL} c9"')
        main = base.replace(f'old = "{SENTINEL} o"', f'old = "{SENTINEL} o3"', 1).replace(*main_y)
        path, = self.conflict({ROWS: (base, lane, main)})
        self.assertEqual(len(self.listed(path)[0]['_blocks']), 1)
        self.applied(self.apply_args(path, 'ours'))
        self.assertEqual(path.read_text(), lane.replace(*main_y))


class CustodyTests(Case):
    def setUp(self):
        super().setUp()
        self.env['HOME'] = str(self.root)
        self.env['XDG_STATE_HOME'] = str(self.root / 'state')
        self.path = self.t1()
        self.folder = self.root / '.vk-worktrees/.bettercoding-workspaces/lane/.scratch/coc/rows'
        self.folder.mkdir(parents=True)
        self.decision = self.folder / 'decision.json'
        self.result = self.folder / 'resolved.toml'
        self.data = (BASE + table('A') + table('B', 'retired')).replace('\n', '\r\n').encode()
        self.freeze(self.result, self.data)
        self.fields = {'schema': 1, 'pr_url': 'https://github.com/o/r/pull/42', 'row_file': ROWS,
                       'head': self.git('rev-parse', 'HEAD').stdout.decode().strip(),
                       'merge_head': self.git('rev-parse', 'MERGE_HEAD').stdout.decode().strip(),
                       'result': {'path': str(self.result), 'sha256': digest(self.result)}, 'decided_by': 'CoC'}

    def freeze(self, path, data):
        path.unlink(missing_ok=True)
        path.write_bytes(data)
        path.chmod(0o400)

    def args(self, **fields):
        self.freeze(self.decision, json.dumps({**self.fields, **fields}).encode())
        return ['custody', self.path, digest(self.path), '--pr', self.fields['pr_url'],
                '--decision', self.decision, '--decision-sha256', digest(self.decision)]

    def advance_main(self):
        # The new tip has a different row blob and a different merge base with the lane.
        tip = self.git('commit-tree', 'HEAD^{tree}', '-p', 'MERGE_HEAD', '-p', 'HEAD', '-m', 'advance main')
        self.git('update-ref', 'refs/remotes/origin/main', tip.stdout.decode().strip())

    def test_custody_stages_pinned_merge_after_main_advances(self):
        # Only the pinned main parent already shares B with the sibling.
        self.path, _ = self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                                      OTHER: (PROJECT, PROJECT, PROJECT + table('B'))})
        args = self.args(head=self.git('rev-parse', 'HEAD').stdout.decode().strip(),
                         merge_head=self.git('rev-parse', 'MERGE_HEAD').stdout.decode().strip())
        self.advance_main()
        code, out = self.tool(*args)
        self.assertEqual(code, 0, out)
        self.assertEqual(out, ['file_sha256=' + digest(self.result), 'ids=A,B,X,Y', 'main_tip=no', 'written=yes'])
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.data)

    def test_main_merge_after_pinned_custody_keeps_retirement_and_removes_duplicate(self):
        self.path, other = self.conflict({ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                                          OTHER: (PROJECT, PROJECT, PROJECT + table('B'))})
        self.freeze(self.result, (BASE + table('B') + table('A')).encode())
        args = self.args(head=self.git('rev-parse', 'HEAD').stdout.decode().strip(),
                         merge_head=self.git('rev-parse', 'MERGE_HEAD').stdout.decode().strip(),
                         result={'path': str(self.result), 'sha256': digest(self.result)})
        tip = self.git('commit-tree', 'MERGE_HEAD^{tree}', '-p', 'MERGE_HEAD', '-m', 'advance main')
        self.git('update-ref', 'refs/remotes/origin/main', tip.stdout.decode().strip())
        code, out = self.tool(*args)
        self.assertEqual(code, 0, out)
        self.assertIn('main_tip=no', out)
        self.git('commit', '-qm', 'merge pinned parent')
        self.assertEqual(ids_by_kind(other), {'row': ['B']})

        self.git('checkout', '-q', '--detach', 'origin/main')
        self.path.write_text(BASE + table('B', 'retired') + table('C'))
        other.write_text(PROJECT)
        self.git('commit', '-qam', 'retire B and remove its sibling copy')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('checkout', '-q', 'lane')
        self.assertEqual(self.git('merge', '-q', 'origin/main', check=False).returncode, 1)
        self.assertEqual(other.read_text(), PROJECT)
        apply = self.apply_args(self.path, 'both')
        other.write_text(PROJECT + table('B'))
        self.assert_refused(['apply', *apply], 'duplicate row id', 'ids=B')
        other.write_text(PROJECT)
        self.applied(apply)
        self.git('add', '--', ROWS)
        self.git('commit', '-qm', 'merge current main')
        self.assertEqual(ids_by_kind(self.path), {'row': ['X', 'Y', 'A', 'C'], 'retired': ['B']})
        self.assertEqual(self.git('show', 'HEAD:' + OTHER).stdout, PROJECT.encode())

    def test_custody_refuses_stage_three_from_the_new_tip(self):
        args = self.args()
        self.advance_main()
        blob = self.git('rev-parse', 'origin/main:' + ROWS).stdout.decode().strip()
        subprocess.run(['git', '-C', str(self.repo), 'update-index', '--index-info'], check=True, env=self.env,
                       input=f'100644 {blob} 3\t{ROWS}\n'.encode(), capture_output=True)
        before = self.git('ls-files', '-u', '--', ROWS).stdout
        self.assert_refused(args, 'index stages differ from the merge commits')
        self.assertEqual(self.git('ls-files', '-u', '--', ROWS).stdout, before)

    def test_custody_refuses_merge_parent_outside_main_history(self):
        args = self.args()
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.assert_refused(args, 'custody parents differ')

    def test_apply_and_list_require_the_current_main_tip(self):
        self.advance_main()
        self.assert_refused(['apply', *self.apply_args(self.path, 'both')], 'MERGE_HEAD must name origin/main alone')
        self.assert_refused(['list', self.path], 'MERGE_HEAD must name origin/main alone')

    def test_exact_bytes_and_only_the_target_staged(self):
        extra = self.repo / 'unrelated'
        extra.write_text(SENTINEL)
        code, out = self.tool(*self.args())
        self.assertEqual(code, 0, out)
        self.assertEqual(out, ['file_sha256=' + digest(self.result), 'ids=A,B,X,Y', 'main_tip=yes', 'written=yes'])
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.data)
        self.assertEqual(self.git('diff', '--cached', '--name-only').stdout, (ROWS + '\n').encode())
        self.assert_clean_folder(self.path)

    def test_custody_refuses_parent_or_sibling_repeats(self):
        for lane, sibling in ((BASE + table('A') * 2, PROJECT), (BASE + table('A'), PROJECT + table('A'))):
            with self.subTest(sibling=sibling != PROJECT):
                self.path, _ = self.conflict({ROWS: (BASE, lane, BASE + table('B')), OTHER: (sibling,) * 3})
                args = self.args(head=self.git('rev-parse', 'HEAD').stdout.decode().strip(),
                                 merge_head=self.git('rev-parse', 'MERGE_HEAD').stdout.decode().strip())
                self.assert_refused(args, 'duplicate row id')

    def test_custody_refuses_another_pr(self):
        self.assert_refused(self.args(pr_url='https://github.com/o/r/pull/43'), 'custody decision invalid')
        args = self.args()
        self.assert_refused([*args[:3], *args[5:]], 'invalid arguments')

    def during_git(self, command, change):
        git_in = rc.git_in

        def wrap(folder):
            git = git_in(folder)

            def run(*words, **kwargs):
                if words[:len(command)] == command:
                    change()
                return git(*words, **kwargs)
            return run

        with patch.dict(os.environ, self.env), patch.object(rc, 'git_in', wrap):
            return self.in_process(*self.args())

    def test_custody_reports_main_advance_at_the_staging_recheck(self):
        code, out = self.during_git(('hash-object', '--path=' + ROWS), self.advance_main)
        self.assertEqual(code, 0, out)
        self.assertIn('main_tip=no', out)

    def test_custody_refuses_merge_quit_during_hashing(self):
        before = self.git('ls-files', '-s', '-z', '--', ROWS).stdout
        conflict = self.path.read_bytes()
        result = self.during_git(('hash-object', '--path=' + ROWS), lambda: self.git('merge', '--quit'))
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.git('ls-files', '-s', '-z', '--', ROWS).stdout, before)
        self.assertEqual(self.path.read_bytes(), conflict)

    def test_custody_rechecks_merge_before_staging(self):
        before = self.git('ls-files', '-s', '-z', '--', ROWS).stdout
        conflict = self.path.read_bytes()
        replace = os.replace

        def quit_after_write(source, target):
            replace(source, target)
            if target == self.path and target.read_bytes() == self.data:
                self.git('merge', '--quit')

        with patch.dict(os.environ, self.env), patch.object(rc.os, 'replace', quit_after_write):
            result = self.in_process(*self.args())
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.git('ls-files', '-s', '-z', '--', ROWS).stdout, before)
        self.assertEqual(self.path.read_bytes(), conflict)

    def test_custody_preserves_concurrent_resolution(self):
        conflict = self.path.read_bytes()
        result = self.during_git(('hash-object', '--path=' + ROWS), lambda: self.git('reset', 'HEAD', '--', ROWS))
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.git('show', 'HEAD:' + ROWS).stdout)
        self.assertEqual(self.path.read_bytes(), conflict)

    def test_failed_verification_restores_owned_stages_and_bytes(self):
        before = self.git('ls-files', '-s', '-z', '--', ROWS).stdout
        conflict = self.path.read_bytes()

        def fail():
            raise rc.Refused('git command failed')

        result = self.during_git(('cat-file', 'blob', ':' + ROWS), fail)
        self.assertEqual(result, (2, ['refused: git command failed']))
        self.assertEqual(self.git('ls-files', '-s', '-z', '--', ROWS).stdout, before)
        self.assertEqual(self.path.read_bytes(), conflict)

    def test_custody_preserves_newer_working_bytes(self):
        newer = self.data + b'# another writer\n'
        result = self.during_git(('cat-file', 'blob', ':' + ROWS), lambda: self.path.write_bytes(newer))
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.path.read_bytes(), newer)
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.data)

    def test_custody_preserves_newer_index_entry(self):
        result = self.during_git(('cat-file', 'blob', ':' + ROWS), lambda: self.git('reset', 'HEAD', '--', ROWS))
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.git('show', 'HEAD:' + ROWS).stdout)

    def test_replaced_result_keeps_only_verified_bytes_in_index(self):
        replace = os.replace
        newer = self.data + b'# unapproved\n'

        def swap_result(source, target):
            if target == self.path and source.read_bytes() == self.data:
                replacement = self.repo / 'replacement'
                replacement.write_bytes(newer)
                replace(replacement, source)
            replace(source, target)

        with patch.dict(os.environ, self.env), patch.object(rc.os, 'replace', swap_result):
            result = self.in_process(*self.args())
        self.assertEqual(result, (2, ['refused: row file changed during apply']))
        self.assertEqual(self.git('show', ':' + ROWS).stdout, self.data)
        self.assertEqual(self.path.read_bytes(), newer)
        self.assert_clean_folder(self.path)

    def test_failed_add_restores_the_conflict(self):
        lock = self.repo / '.git/index.lock'
        lock.touch()
        self.assert_refused(self.args(), 'git command failed')
        self.assertTrue(self.git('ls-files', '-u', '--', ROWS).stdout)

    def test_custody_rechecks_the_git_image(self):
        self.path.write_bytes(self.path.read_bytes() + b'# edited\n')
        self.assert_refused(self.args(), 'working file differs from the Git conflict image')

    def test_digest_and_permissions(self):
        args = self.args()
        self.assert_refused([*args[:-1], '0' * 64], 'custody decision invalid')
        self.assert_refused([*args[:2], '0' * 64, *args[3:]], 'row file digest differs')
        self.decision.chmod(0o600)
        self.assert_refused(args, 'custody decision invalid')
        args = self.args()
        self.result.chmod(0o444 | 0o020)
        self.assert_refused(args, 'custody result invalid')
        self.assertTrue(self.git('ls-files', '-u', '--', ROWS).stdout)

    def test_decision_fields_and_parents(self):
        for fields in ({'schema': True}, {'decided_by': ' '}, {'extra': 1}, {'row_file': OTHER},
                       {'pr_url': SENTINEL}, {'result': {**self.fields['result'], 'patch': SENTINEL}}):
            with self.subTest(field=next(iter(fields))):
                self.assert_refused(self.args(**fields), 'custody decision invalid')
        for field in ('head', 'merge_head'):
            with self.subTest(field=field):
                self.assert_refused(self.args(**{field: '0' * 40}), 'custody parents differ')
        args = self.args()
        self.freeze(self.decision, b'{"schema":1,' + self.decision.read_bytes()[1:])
        self.assert_refused([*args[:-1], digest(self.decision)], 'custody decision invalid')

    def test_result_validation(self):
        result = self.fields['result']
        self.assert_refused(self.args(result={**result, 'sha256': '0' * 64}), 'custody result invalid')
        for data, reason in ((b'[[', 'custody result invalid'), (self.data + b'<<<<<<< HEAD\n', 'custody result invalid'),
                             ((BASE + table('A')).encode(), 'row id dropped'),
                             (self.data + table('A').encode(), 'duplicate row id'),
                             (self.data + table('EXTRA').encode(), 'custody result invalid')):
            with self.subTest(reason=reason):
                self.freeze(self.result, data)
                self.assert_refused(self.args(result={**result, 'sha256': digest(self.result)}), reason)

    def test_frozen_paths_and_sizes(self):
        outside = self.root / 'elsewhere'
        self.freeze(outside, self.data)
        alias = self.folder / 'alias'
        alias.symlink_to(self.result)
        for path in (outside, alias):
            self.assert_refused(self.args(result={'path': str(path), 'sha256': digest(path)}), 'custody result invalid')
        args = self.args()
        self.freeze(outside, self.decision.read_bytes())
        self.assert_refused([*args[:6], outside, *args[7:]], 'custody decision invalid')
        (self.folder / 'hardlink').hardlink_to(self.decision)
        self.assert_refused(args, 'custody decision invalid')
        self.freeze(self.result, self.data + b' ' * (1024 * 1024))
        self.assert_refused(self.args(result={'path': str(self.result), 'sha256': digest(self.result)}),
                            'custody result invalid')


class ProofTests(Case):
    def merge_head(self):
        return Path(self.git('rev-parse', '--path-format=absolute', '--git-path', 'MERGE_HEAD').stdout.decode().strip())

    def test_t8_and_a6_merge_state_refusals(self):
        def no_merge_head():
            self.merge_head().unlink()

        def other_merge_head():
            self.merge_head().write_text(self.git('rev-parse', 'lane~1').stdout.decode())

        def two_merge_heads():
            with self.merge_head().open('a') as handle:
                handle.write(self.git('rev-parse', 'lane~1').stdout.decode())

        def added():
            self.git('add', '--', ROWS)

        def head_on_main():
            self.git('branch', '-D', 'main')
            self.git('branch', '-m', 'main')

        def replace_ref():
            self.git('update-ref', 'refs/replace/' + self.git('rev-parse', 'lane~1').stdout.decode().strip(), 'lane')

        def altered_stage():
            blob = self.git('rev-parse', 'lane~1:' + ROWS).stdout.decode().strip()
            subprocess.run(['git', '-C', str(self.repo), 'update-index', '--index-info'], check=True, env=self.env,
                           input=f'100644 {blob} 2\t{ROWS}\n'.encode(), capture_output=True)

        for change, reason in ((no_merge_head, 'MERGE_HEAD must name origin/main alone'),
                               (other_merge_head, 'MERGE_HEAD must name origin/main alone'),
                               (two_merge_heads, 'MERGE_HEAD must name origin/main alone'),
                               (added, 'row file is not unmerged'),
                               (head_on_main, 'HEAD must be on a lane branch'),
                               (replace_ref, 'replace refs present'),
                               (altered_stage, 'index stages differ from the merge commits')):
            with self.subTest(change=change.__name__):
                path = self.t1()
                sha = digest(path)
                self.assertEqual(self.tool('list', path)[0], 0)
                change()
                self.assert_refused(['list', path], reason)
                self.assert_refused(['apply', path, sha, '--hunk', '1=both'], reason)

    def test_t9_and_a6_hand_edits_are_refused(self):
        for old, new in (('id = "A"', 'id = "Q"'), (f'name = "{SENTINEL}"', f'name = "{SENTINEL}!"'),
                         (f'test = "{SENTINEL} t"\n\n[[row]]\nid = "Y"', f'test = "{SENTINEL} t"\n[[row]]\nid = "Y"')):
            with self.subTest(old=old.replace(SENTINEL, 'S')):
                path = self.t1()
                path.write_text(path.read_text().replace(old, new, 1))
                self.assert_refused(['list', path], 'working file differs from the Git conflict image')
                self.assert_refused(['apply', *self.apply_args(path, 'both')],
                                    'working file differs from the Git conflict image')

    def test_t9_unedited_control_case_passes_in_every_style(self):
        for style in ('merge', 'diff3', 'zdiff3'):
            with self.subTest(style=style):
                self.assertEqual(self.listed(self.t1(style))[0]['blocks'], '1')

    def test_t10_marker_refusals(self):
        for old, new in (('id = "A"\n', 'id = "A"\n<<<<<<< nested\n'), ('>>>>>>> origin/main\n', ''),
                         ('>>>>>>> origin/main', '>>>>>>>> origin/main'), ('=======\n', '========\n')):
            with self.subTest(new=new):
                path = self.t1()
                path.write_text(path.read_text().replace(old, new, 1))
                self.assert_refused(['list', path], 'working file differs from the Git conflict image')
        value = PROJECT + table('X') + "\n[[row]]\nid = \"Y\"\nold = '''\n=======\n" + SENTINEL + "\n'''\n"
        path, = self.conflict({ROWS: (value, value + table('A'), value + table('B'))})
        self.assert_refused(['list', path], 'parent holds marker-like lines')

    def test_a6_concurrent_change_before_the_replace_is_refused(self):
        path = self.t1()
        staged = rc.staged_bytes

        @contextlib.contextmanager
        def racing(target, data, mode, held=None):
            with staged(target, data, mode) as stage:
                target.write_bytes(target.read_bytes() + b'# another writer\n')
                yield stage
        args = ['apply', *self.apply_args(path, 'both')]
        with patch.object(rc, 'staged_bytes', racing):
            code, out = self.in_process(*args)
        self.assertEqual((code, out), (2, ['refused: row file changed during apply']))
        self.assertTrue(path.read_text().endswith('# another writer\n'))
        self.assert_clean_folder(path)

    def test_b3_malformed_arguments_refuse_with_a_fixed_line(self):
        path = self.t1()
        sha = digest(path)
        for args in ([], ['list'], ['--help'], ['frob', path], ['list', 'tests/mutation/rows.toml'],
                     ['apply', path], ['apply', path, 'xyz'], ['apply', path, sha, '--hunk'],
                     ['apply', path, sha, '--hunk', '0=ours'], ['apply', path, sha, '--bogus', '1=ours'],
                     ['apply', path, sha, '--hunk=1=ours'], ['apply', path, sha, path, sha],
                     ['apply', path, sha, '--hunk', '1=both', path, sha]):
            with self.subTest(args=args):
                self.assert_refused(args, 'invalid arguments')
        reason = 'row file must be an absolute canonical tests/mutation TOML file'
        for value in (str(path.parent) + '/../mutation/rows.toml', str(self.root / 'tests/mutation/missing.toml'),
                      str(self.repo / 'rows.toml')):
            with self.subTest(value=value):
                self.assert_refused(['list', value], reason)
        self.assert_refused(['list', path, path], 'repeated row file')

    def test_b3_git_failure_and_forced_exception(self):
        loose = self.root / 'loose/tests/mutation/rows.toml'
        loose.parent.mkdir(parents=True)
        loose.write_text(BASE)
        env = {**self.env, 'GIT_CEILING_DIRECTORIES': str(self.root)}
        self.assert_refused(['list', loose], 'git command failed', run=lambda *args: self.tool(*args, env=env))
        path = self.t1()
        with patch.object(rc, 'units', side_effect=RuntimeError(SENTINEL)):
            self.assert_refused(['list', path], 'internal error', run=self.in_process)

    def test_b3_unsafe_ids_never_print(self):
        for unsafe in ('A,B', 'C=D', 'E F', '-G', 7):
            with self.subTest(unsafe=unsafe):
                lane = BASE + table(unsafe).replace('"7"', '7')
                path, = self.conflict({ROWS: (BASE, lane, BASE + table('B'))})
                self.assert_refused(['list', path], 'unsafe row id')
                self.assert_refused(['apply', *self.apply_args(path, 'theirs')], 'unsafe row id')

    def test_every_table_needs_an_id_on_both_sides(self):
        for kind in KINDS:
            missing = table('A', kind=kind).replace('id = "A"\n', '')
            for side, files in (('ours', (BASE, BASE + missing, BASE + table('B'))),
                                ('theirs', (BASE, BASE + table('A'), BASE + missing)),
                                ('outside', (BASE + missing, BASE + missing + table('A'),
                                             BASE + missing + table('B')))):
                with self.subTest(kind=kind, side=side):
                    path, = self.conflict({ROWS: files})
                    self.assert_refused(['list', path], 'row without id')
                    for choice in ('ours', 'theirs', 'both'):
                        self.assert_refused(['apply', *self.apply_args(path, choice)], 'row without id')

    def test_an_id_inside_a_string_never_prints(self):
        value = f'"{SENTINEL} v"'

        def text(first, second, third, fourth):
            def filler(prefix, count):
                return ''.join(f'{prefix}{number} = {value}\n' for number in range(count))
            hidden = '[[row]]\nid = "LEAKED"\n' * 2  # string text that a mixed resolution exposes as two tables
            return (PROJECT + f'\n[[row]]\nid = "X"\nclaim = {value}\n' + first + filler('c1_', 4) + second
                    + filler('c2_', 2) + hidden + filler('c3_', 2) + third + filler('c4_', 4) + fourth
                    + filler('c5_', 4))
        path, = self.conflict({ROWS: (text("k0 = '''\n", f'b2 = {value}\n', "zb'''\n", f'm5b = {value}\n'),
                                      text("k1 = '''\n", f'o2 = {value}\n', "zo'''\n", f'm5 = {value}\n'),
                                      text(f't1 = {value}\n', "k2 = '''\n", f't3 = {value}\n', "zt'''\n"))})
        blocks = self.listed(path)[0]['_blocks']
        self.assertEqual([(block['ours_ids'], block['theirs_ids']) for block in blocks], [('X', 'X')] * 4)
        mixed = ['apply', *self.apply_args(path, 'ours', 'theirs', 'theirs', 'ours')]
        self.assert_refused(mixed, 'unverified row id')
        self.assert_refused(mixed, 'unverified row id', run=self.in_process)

    def test_a_consistent_marker_width_change_is_refused(self):
        for style in ('merge', 'diff3'):
            with self.subTest(style=style):
                path = self.t1(style)
                path.write_text(re.sub(r'^([<|=>])\1{6}', r'\g<0>\1', path.read_text(), flags=re.M))
                self.assertIn('\n========\n', path.read_text())
                self.assert_refused(['list', path], 'working file differs from the Git conflict image')
                self.assert_refused(['apply', *self.apply_args(path, 'both')],
                                    'working file differs from the Git conflict image')

    def test_the_marker_width_comes_from_the_git_attribute(self):
        files = {ROWS: (BASE, BASE + table('A'), BASE + table('B')),
                 '.gitattributes': ('tests/mutation/*.toml conflict-marker-size=9\n',) * 3}
        path, _ = self.conflict(files)
        self.assertIn('\n=========\n', path.read_text())
        self.assertEqual(self.listed(path)[0]['blocks'], '1')
        self.applied(self.apply_args(path, 'both'))
        self.assertEqual(path.read_text(), BASE + table('A') + table('B'))
        for width, reason in ((10, 'working file differs from the Git conflict image'), (7, 'no conflict blocks')):
            with self.subTest(width=width):
                path, _ = self.conflict(files)
                path.write_text(re.sub(r'^([<|=>])\1{8}', lambda match: match[1] * width, path.read_text(), flags=re.M))
                self.assert_refused(['list', path], reason)


if __name__ == '__main__':
    unittest.main()

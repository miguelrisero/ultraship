"""Synthetic re-anchor and exact-command admission guarantees."""
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import time
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'plugins/ship/skills/ship/scripts/row_reanchor.py'
spec = importlib.util.spec_from_file_location('reanchor_tool', TOOL)
reanchor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reanchor)
spec = importlib.util.spec_from_file_location('reanchor_hook', ROOT / 'plugins/ship/hooks/ultraship.py')
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
SENTINEL = 'PRIVATE_SENTINEL_8ac7'
NEIGHBOR = '\n[[row]]\nid = "neighbor"\nclaim = "other"\nfile = "subject.txt"\nold = "x"\nnew = "y"\ntest = "test_other"\n'


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.row = self.root / 'rows.toml'
        self.subject = self.root / 'subject.txt'
        self.git('init', '-q')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=t',
                                        '-c', 'user.email=t@example.invalid', *args], stderr=subprocess.PIPE,
                                       env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull,
                                            'GIT_CONFIG_NOSYSTEM': '1'}).decode().strip()

    def commit(self):
        self.git('add', '--', self.row.relative_to(self.root).as_posix(), 'subject.txt', 'other.txt')
        self.git('commit', '--allow-empty', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def nest_row(self):
        """Keep the row file in a folder, so its repository-relative path differs from its path in that folder."""
        self.row = self.root / 'nested' / 'rows.toml'
        self.row.parent.mkdir()

    def setup_pair(self, old=None, new=None, head=None, literal=False, extra='', row_id='target'):
        block = ''.join('    deleted_%s()\n' % i for i in range(11))
        self.old = old if old is not None else SENTINEL + '\nbegin()\n' + block + 'middle()\ncall(\n    argument,\n)\nend()\n'
        self.new = new if new is not None else self.old.replace(block, '').replace('    argument,\n', '    replacement,\n')
        self.head = head if head is not None else self.old.replace('middle()\n', 'middle()\ngrown_a()\ngrown_b()\n')
        old_field = "'''\n" + self.old + "'''" if literal else reanchor.basic(self.old)
        new_field = "'''\n" + self.new + "'''" if literal else reanchor.basic(self.new)
        self.row.write_text('[project]\nname = "' + SENTINEL + '"\n\n[[row]]\nid = ' + reanchor.basic(row_id)
                            + '\nclaim = "same guarantee"\nfile = "subject.txt"\nold = ' + old_field
                            + '\nnew = ' + new_field + '\ntest = "test_subject"\n' + extra
                            + '\n[[hand_run]]\nid = "hand"\n[[retired]]\nid = "retired"\n')
        (self.root / 'other.txt').write_text('other subject\n')
        self.subject.write_text('outside_before\n' + self.old + 'outside_after\n')
        self.base = self.commit()
        self.subject.write_text('outside_before\n' + self.head + 'outside_after\n')
        self.head_sha = self.commit()

    def invoke(self, expected=0, reason=None, cwd=None, path=None, trace_env=None, **overrides):
        before = self.row.read_bytes()
        options = {'row-file': str(self.row), 'row-id': 'target', 'subject': 'subject.txt',
                   'base': self.base, 'head': self.head_sha}
        options.update(overrides)
        env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        if path is not None:
            env['PATH'] = path
        env.update(trace_env or {})
        result = subprocess.run([sys.executable if path is not None else 'python3', '-I', str(TOOL),
                                 *[word for key, value in options.items() for word in ('--' + key, value)]],
                                capture_output=True, text=True, cwd=cwd, env=env)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertNotIn(SENTINEL, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        if expected:
            self.assertTrue(result.stdout.startswith('REFUSED: '))
            self.assertIsNotNone(reason)
            self.assertIn('REFUSED: ' + reason, result.stdout)
            self.assertEqual(self.row.read_bytes(), before)
        else:
            self.assertTrue(result.stdout.startswith('PASS\n'))
        return before, result.stdout

    def test_long_span_preserves_interior_and_all_other_bytes(self):
        self.setup_pair()
        self.assertEqual(self.head.count(self.old), 0)
        before_blob = self.git('hash-object', '--no-filters', '--', self.row.name)
        before, output = self.invoke()
        after_blob = self.git('hash-object', '--no-filters', '--', self.row.name)
        self.assertNotEqual(before_blob, after_blob)
        after = self.row.read_bytes()
        parsed_before, parsed_after = tomllib.loads(before.decode()), tomllib.loads(after.decode())
        row = parsed_after['row'][0]
        self.assertEqual(self.subject.read_text().count(row['old']), 1)
        self.assertIn('grown_a()\ngrown_b()', row['new'])
        self.assertNotIn('deleted_0()', row['new'])
        self.assertIn('replacement,', row['new'])
        row['old'], row['new'] = parsed_before['row'][0]['old'], parsed_before['row'][0]['new']
        self.assertEqual(parsed_before, parsed_after)
        _, before_fields, _ = reanchor.row_statements(before.decode(), 'target')
        _, after_fields, _ = reanchor.row_statements(after.decode(), 'target')
        for key in ('old', 'new'):
            self.assertNotEqual(before_fields[key][2], after_fields[key][2])
        def without_pair(text, fields):
            source = reanchor.lines(text)
            for start, end, _ in sorted((fields['old'], fields['new']), reverse=True):
                source[start:end] = []
            return ''.join(source)
        self.assertEqual(without_pair(before.decode(), before_fields), without_pair(after.decode(), after_fields))
        self.assertIn('changed_statements=2', output)
        self.assertIn('tomllib=PASS', output)

    def record_path(self):
        return self.root / self.git('rev-parse', '--git-path', 'ship/row-auth.json')

    def test_record_schema_path_and_permissions_in_linked_worktree(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        original_record = self.record_path()
        linked = self.root / 'linked'
        self.git('worktree', 'add', '-qb', 'linked-lane', str(linked), self.head_sha)
        self.root, self.row = linked, linked / self.row.name
        record = self.record_path()
        _, output = self.invoke()
        self.assertEqual(output.splitlines()[-1], f'record={record}')
        self.assertTrue(record.is_absolute())
        self.assertFalse(original_record.exists())
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(record.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads(record.read_bytes()), {
            'schema': 1, 'lane': 'linked-lane', 'base': self.base, 'head': self.head_sha,
            'rows': [{'row_file': 'rows.toml', 'row_id': 'target', 'subject': 'subject.txt',
                      'expected_count': 1, 'head_old_count': 1, 'hunk_count': 2,
                      'mutant_unchanged': True, 'changed_statements': 0,
                      'base_lines': [4, 10], 'lines': [4, 10]}],
        })

    def test_receipt_dir_holds_the_record_and_the_lock_and_the_default_stays_in_the_git_directory(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        default = self.record_path()
        untouched = sorted(default.parent.iterdir())
        receipts = self.root / 'receipts'
        _, output = self.invoke(**{'receipt-dir': str(receipts)})
        record = receipts / 'row-auth.json'
        self.assertEqual(output.splitlines()[-1], f'record={record}')
        self.assertEqual(sorted(path.name for path in receipts.iterdir()), ['row-auth.json', 'row-auth.lock'])
        self.assertEqual((record.stat().st_mode & 0o777, receipts.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual(json.loads(record.read_bytes())['rows'][0]['row_id'], 'target')
        self.assertFalse(default.exists())
        self.assertEqual(sorted(default.parent.iterdir()), untouched)
        link, real = self.root / 'link', self.root / 'real'
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        final_link = self.root / 'final-link'
        final_link.symlink_to(receipts, target_is_directory=True)
        for value in ('receipts', str(self.root / 'a' / '..' / 'receipts'), str(receipts) + '/',
                      '/' + str(receipts), str(link / 'receipts'), str(final_link)):
            with self.subTest(value=value):
                self.invoke(2, 'receipt directory must be absolute and canonical', **{'receipt-dir': value})
        self.assertEqual(list(real.iterdir()), [])
        _, output = self.invoke()  # no option: the record is in the Git directory, as before
        self.assertEqual(output.splitlines()[-1], f'record={default}')

    def test_parent_swapped_for_a_link_after_the_path_check_redirects_no_receipt_file(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        home = Path.cwd()
        # The swap happens before the tool enters the receipt directory, then after it.
        for swap_at, written in (('folder_lock', []), ('record_lock', ['receipts', 'row-auth.json', 'row-auth.lock'])):
            with self.subTest(swap_at=swap_at):
                lane, guarded, moved = (self.root / (name + '-' + swap_at) for name in ('lane', 'guarded', 'moved'))
                lane.mkdir()
                guarded.mkdir()
                original = getattr(reanchor, swap_at)

                @contextlib.contextmanager
                def swap_then_continue(path):
                    lane.rename(moved)
                    lane.symlink_to(guarded, target_is_directory=True)
                    with original(path):
                        yield

                args = Namespace(row_file=str(self.row), row_id='target', subject='subject.txt', base=self.base,
                                 head=self.head_sha, restoration=None, receipt_dir=str(lane / 'receipts'))
                with patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}), \
                        patch.object(reanchor, swap_at, swap_then_continue), self.assertRaises(OSError):
                    reanchor.run(args)
                self.assertEqual(list(guarded.iterdir()), [])
                self.assertEqual(sorted(path.name for path in moved.rglob('*')), written)
                self.assertEqual(Path.cwd(), home)

    def test_relative_path_entry_finds_git_after_the_tool_enters_the_receipt_dir(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        launch, tools, marker = self.root / 'launch', self.root / 'tools', self.root / 'decoy-ran'
        for folder in (launch / 'bin', tools / 'bin', tools / 'subdir'):
            folder.mkdir(parents=True)
        git = os.path.abspath(shutil.which('git'))
        (launch / 'bin/git').symlink_to(git)
        (launch / 'link').symlink_to(tools / 'subdir', target_is_directory=True)
        receipts = self.root / 'receipts'
        _, output = self.invoke(cwd=launch, path='bin', **{'receipt-dir': str(receipts)})
        self.assertEqual(output.splitlines()[-1], f'record={receipts / "row-auth.json"}')
        # `link/../bin` names `tools/bin` through the link; a lexical cleanup would name `launch/bin`.
        (launch / 'bin/git').unlink()
        (tools / 'bin/git').symlink_to(git)
        _, output = self.invoke(cwd=launch, path='link/../bin', **{'receipt-dir': str(receipts)})
        self.assertEqual(output.splitlines()[-1], f'record={receipts / "row-auth.json"}')
        # A program outside PATH never stands in for a missing `git`.
        decoy = launch / 'git'
        decoy.write_text(f'#!/bin/sh\n: > {marker}\nexit 1\n')  # a builtin, so the marker needs no PATH
        decoy.chmod(0o755)
        self.invoke(2, 'git executable not found', cwd=launch, path=str(self.root / 'missing'),
                    **{'receipt-dir': str(receipts)})
        self.assertFalse(marker.exists())

    def test_file_put_at_the_record_path_after_the_replace_gets_a_refusal(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        replace = os.replace
        for intrusion in ('file', 'link'):  # another file, then a link to the written record under another name
            with self.subTest(intrusion=intrusion):
                receipts = self.root / ('receipts-' + intrusion)
                record = receipts / 'row-auth.json'

                def replace_then_intrude(source, target):
                    replace(source, target)
                    if Path(target).name == record.name:
                        intruder = receipts / 'intruder'
                        if intrusion == 'file':
                            intruder.write_text('{}')
                        else:
                            replace(record, receipts / 'kept')
                            intruder.symlink_to('kept')
                        replace(intruder, record)

                args = Namespace(row_file=str(self.row), row_id='target', subject='subject.txt', base=self.base,
                                 head=self.head_sha, restoration=None, receipt_dir=str(receipts))
                output = io.StringIO()
                with patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}), \
                        patch.object(reanchor.os, 'replace', side_effect=replace_then_intrude), \
                        contextlib.redirect_stdout(output), \
                        self.assertRaisesRegex(reanchor.Refused, '^record path must name the written record$'):
                    reanchor.run(args)
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(record.is_symlink(), intrusion == 'link')

    def test_printed_fields_match_the_record_entry(self):
        self.setup_pair(literal=True, extra='[row.mutant]\noperator = "replace"\n')
        self.invoke()
        self.head_sha = self.commit()
        _, output = self.invoke()
        record = self.record_path()
        data = json.loads(record.read_bytes())
        entry, = data.pop('rows')
        self.assertEqual(entry['base_lines'], [4, 39])
        self.assertEqual(entry['lines'], [4, 12])
        fields = dict(line.split('=', 1) for line in output.splitlines()[1:])
        for key, value in {**data, **entry, 'record': str(record)}.items():
            self.assertEqual(fields[key], value if isinstance(value, str) else json.dumps(value))

    def test_edit_does_not_create_or_change_a_record(self):
        self.setup_pair()
        record = self.record_path()
        prior = b'{"schema": 1, "lane": "expired", "rows": []}'
        for exists in (False, True):
            with self.subTest(existing_record=exists):
                if exists:
                    record.write_bytes(prior)
                before, output = self.invoke()
                self.assertEqual(output.splitlines()[-1], 'record=none')
                self.assertIn('changed_statements=2', output.splitlines())
                self.assertNotEqual(self.row.read_bytes(), before)
                if exists:
                    self.assertEqual(record.read_bytes(), prior)
                else:
                    self.assertFalse(record.exists())
                self.row.write_bytes(before)

    def test_record_expires_on_new_head_and_rerun_changes_zero_statements(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        self.invoke()
        record = self.record_path()
        old_record = json.loads(record.read_bytes())
        target = old_record['rows'][0]
        old_record['rows'].append({**target, 'row_id': 'other'})
        record.write_text(json.dumps(old_record))
        self.head_sha = self.commit()
        before, output = self.invoke()
        self.assertEqual(self.row.read_bytes(), before)
        self.assertIn('changed_statements=0', output.splitlines())
        self.assertEqual(json.loads(record.read_bytes()), {
            **old_record, 'head': self.head_sha, 'rows': [{**target, 'changed_statements': 0}],
        })

    def test_same_head_replaces_one_entry_and_keeps_other_rows(self):
        self.setup_pair('start\nend\n', 'start\ninserted\nend\n', 'start\nend\n', literal=True)
        other_row = self.row.with_name('other.toml')
        other_row.write_bytes(self.row.read_bytes())
        self.git('add', '--', other_row.name)
        self.base = self.head_sha = self.commit()
        self.invoke()
        self.invoke(**{'row-file': str(other_row)})
        record = self.record_path()
        before = json.loads(record.read_bytes())
        self.assertEqual([(row['row_file'], row['row_id']) for row in before['rows']],
                         [('rows.toml', 'target'), ('other.toml', 'target')])
        expected = {**before, 'rows': [dict(row) for row in before['rows']]}
        before['rows'][0]['changed_statements'] = 2
        record.write_text(json.dumps(before))
        original, output = self.invoke()
        self.assertEqual(self.row.read_bytes(), original)
        self.assertIn('changed_statements=0', output.splitlines())
        self.assertEqual(json.loads(record.read_bytes()), expected)

    def test_concurrent_tool_writers_keep_both_entries(self):
        self.setup_pair()
        other_row = self.row.with_name('other.toml')
        other_row.write_bytes(self.row.read_bytes().replace(b'id = "target"', b'id = "other"'))
        head_subject = self.subject.read_bytes()
        self.subject.write_text(self.old)
        self.git('add', '--', other_row.name)
        self.base = self.commit()
        self.subject.write_bytes(head_subject)
        self.head_sha = self.commit()
        self.invoke()
        self.invoke(**{'row-file': str(other_row), 'row-id': 'other'})
        self.git('add', '--', other_row.name)
        self.head_sha = self.commit()
        with ThreadPoolExecutor(max_workers=2) as writers:
            first = writers.submit(self.invoke)
            second = writers.submit(self.invoke, **{'row-file': str(other_row), 'row-id': 'other'})
            first.result()
            second.result()
        entries = json.loads(self.record_path().read_bytes())['rows']
        self.assertCountEqual([(row['row_file'], row['row_id']) for row in entries],
                              [('rows.toml', 'target'), ('other.toml', 'other')])

    def restoration_fixture(self):
        old = SENTINEL + '\nstart\nend\n'
        self.setup_pair(old, old.replace('end', 'inserted\nend'), old,
                        extra='[row.mutant]\noperator = "replace"\n')
        prefix, header, tail = self.row.read_text().partition('[[row]]\n')
        table, next_header, suffix = tail.partition('[[hand_run]]\n')
        return prefix, header + table, next_header + suffix

    def commit_rows(self, text):
        self.row.write_text(text)
        self.head_sha = self.commit()
        return self.head_sha

    def test_restoration_inserts_deleted_row_at_base_position(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        before, output = self.invoke(restoration=restoration)
        self.assertEqual(self.row.read_bytes(), before)
        # The restored hunk includes the separator before the row.
        fields = {'restoration': restoration, 'restoration_parent': starting,
                  'restoration_lines': [4, 12], 'starting_lines': None, 'insert_after': 2,
                  'restored_rows': 1, 'restoration_base_equal': True, 'restoration_outside_equal': True,
                  'changed_statements': 0}
        record = self.record_path()
        entry, = json.loads(record.read_bytes())['rows']
        for key, value in fields.items():
            self.assertEqual(entry[key], value)
            printed = value if isinstance(value, str) else json.dumps(value)
            self.assertIn(f'{key}={printed}', output.splitlines())
        self.assertEqual(output.splitlines()[-1], f'record={record}')

    def test_restoration_accepts_plain_revert_and_preserves_unrelated_edit(self):
        prefix, table, suffix = self.restoration_fixture()
        deletion = self.commit_rows(prefix + suffix)
        edited_suffix = suffix.replace('id = "retired"', 'id = "lane-retired"')
        starting = self.commit_rows(prefix + edited_suffix)
        self.git('revert', '--no-edit', deletion)
        self.head_sha = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.row.read_text(), prefix + table + edited_suffix)
        _, output = self.invoke(restoration=self.head_sha)
        self.assertEqual(self.row.read_text(), prefix + table + edited_suffix)
        self.assertIn(f'restoration_parent={starting}', output.splitlines())
        self.assertIn('restoration_outside_equal=true', output.splitlines())

    def test_restoration_with_empty_net_row_diff_only_writes_record(self):
        prefix, table, suffix = self.restoration_fixture()
        edited = self.commit_rows(prefix + table.replace('claim =', 'claim  =') + suffix)
        self.subject.write_text('# outside the pair\n' + self.subject.read_text())
        starting = self.commit()
        self.git('revert', '--no-edit', edited)
        self.head_sha = self.git('rev-parse', 'HEAD')
        self.git('diff', '--quiet', self.base, self.head_sha, '--', self.row.name)
        self.assertEqual(self.git('--no-optional-locks', 'status', '--porcelain'), '')
        index = self.root / self.git('rev-parse', '--git-path', 'index')
        index_before = index.read_bytes()
        row_inode = self.row.stat().st_ino
        record = self.record_path()
        self.assertFalse(record.exists())

        before, output = self.invoke(restoration=self.head_sha)

        self.assertIn('changed_statements=0', output.splitlines())
        self.assertIn(f'record={record}', output.splitlines())
        data = json.loads(record.read_bytes())
        entry, = data['rows']
        self.assertEqual(data['head'], self.head_sha)
        self.assertEqual(entry['row_id'], 'target')
        self.assertEqual(entry['changed_statements'], 0)
        self.assertEqual(entry['restoration'], self.head_sha)
        self.assertEqual(entry['restoration_parent'], starting)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.head_sha)
        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual(self.row.stat().st_ino, row_inode)
        self.assertEqual(self.row.read_bytes(), before)
        self.assertEqual(self.git('--no-optional-locks', 'status', '--porcelain'), '')

    def test_restoration_missing_head_subject_reports_only_git_operation_and_exit(self):
        prefix, table, suffix = self.restoration_fixture()
        deletion = self.commit_rows(prefix + suffix)
        self.git('revert', '--no-edit', deletion)
        restoration = self.git('rev-parse', 'HEAD')
        self.git('rm', '--', self.subject.name)
        self.git('commit', '-qm', 'remove fixture subject')
        self.head_sha = self.git('rev-parse', 'HEAD')

        reason = 'read head subject blob (Git exit 128)'
        _, output = self.invoke(2, reason, restoration=restoration)

        self.assertEqual(output, f'REFUSED: {reason}\n')
        self.assertFalse(self.record_path().exists())

    def test_restoration_keeps_lane_edit_in_the_deleted_row_hunk(self):
        prefix, table, suffix = self.restoration_fixture()
        base_prefix = prefix.removesuffix('\n') + '# base comment\n'
        self.base = self.commit_rows(base_prefix + table + suffix)
        lane_prefix = base_prefix.replace('# base comment', '# lane comment')
        self.commit_rows(lane_prefix + suffix)
        restoration = self.commit_rows(lane_prefix + table + suffix)
        _, output = self.invoke(restoration=restoration)
        self.assertEqual(self.row.read_text(), lane_prefix + table + suffix)
        self.assertIn('insert_after=3', output.splitlines())

    def test_restoration_removes_child_table_appended_to_the_row(self):
        prefix, table, suffix = self.restoration_fixture()
        child = '[row.extra]\nvalue = "lane"\n'
        self.commit_rows(prefix + table.rstrip('\n') + '\n' + child + '\n' + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        _, output = self.invoke(restoration=restoration)
        self.assertEqual(self.row.read_text(), prefix + table + suffix)
        self.assertIn('starting_lines=[4, 14]', output.splitlines())

    def test_restoration_positions_two_deleted_rows_with_identical_headers(self):
        prefix, table, suffix = self.restoration_fixture()
        other = table.replace('id = "target"', 'id = "second"')
        middle = '[marker]\nname = "between"\n\n'
        self.base = self.commit_rows(prefix + table + middle + other + suffix)
        self.commit_rows(prefix + middle + suffix)
        restoration = self.commit_rows(prefix + table + middle + other + suffix)
        for row_id, position in (('target', 2), ('second', 5)):
            _, output = self.invoke(restoration=restoration, **{'row-id': row_id})
            self.assertIn(f'insert_after={position}', output.splitlines())
        entries = json.loads(self.record_path().read_bytes())['rows']
        self.assertEqual([(entry['row_id'], entry['insert_after']) for entry in entries],
                         [('target', 2), ('second', 5)])

    def test_restoration_accepts_revert_of_whole_row_file_deletion(self):
        _, table, _ = self.restoration_fixture()
        self.base = self.commit_rows(table)
        self.git('rm', '--', self.row.name)
        self.git('commit', '-qm', 'delete row file')
        starting = self.git('rev-parse', 'HEAD')
        self.git('revert', '--no-edit', starting)
        self.head_sha = self.git('rev-parse', 'HEAD')
        _, output = self.invoke(restoration=self.head_sha)
        self.assertEqual(self.row.read_text(), table)
        self.assertIn('starting_lines=null', output.splitlines())
        self.assertIn('insert_after=0', output.splitlines())

    def test_restoration_rerun_at_later_head_uses_restoration_parent(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + table.replace('claim =', 'claim  =') + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(restoration=restoration)
        self.head_sha = self.commit()
        _, output = self.invoke(restoration=restoration)
        record = json.loads(self.record_path().read_bytes())
        entry, = record['rows']
        self.assertEqual(record['head'], self.head_sha)
        self.assertEqual(entry['restoration'], restoration)
        self.assertEqual(entry['restoration_parent'], starting)
        self.assertEqual(entry['starting_lines'], [4, 12])
        self.assertIn('changed_statements=0', output.splitlines())

    def test_restoration_refuses_one_changed_row_byte(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table.replace('"replace"', '"replacE"') + suffix)
        self.invoke(2, 'restored row differs from the merge base', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_blank_line_change_inside_row(self):
        prefix, table, suffix = self.restoration_fixture()
        table = table.replace('claim = "same guarantee"', "claim = '''same\n\nguarantee'''")
        self.base = self.commit_rows(prefix + table + suffix)
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table.replace('same\n\n', 'same\n') + suffix)
        self.invoke(2, 'restored row differs from the merge base', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_adjacent_nonblank_change_in_same_hunk(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix.removesuffix('\n') + '# lane comment\n' + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'restoration changed bytes outside restored rows', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_a_comment_in_the_deleted_rows_place(self):
        prefix, table, suffix = self.restoration_fixture()
        lane_prefix = prefix.removesuffix('\n') + '# lane comment\n'
        self.commit_rows(lane_prefix + suffix)
        restoration = self.commit_rows(lane_prefix + table + suffix)
        self.invoke(2, 'restored row position is ambiguous', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_a_leading_blank_when_restoring_a_deleted_file(self):
        _, table, _ = self.restoration_fixture()
        self.base = self.commit_rows(table)
        self.git('rm', '--', self.row.name)
        self.git('commit', '-qm', 'delete row file')
        restoration = self.commit_rows('\n' + table)
        self.invoke(2, 'restoration changed bytes outside restored rows', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_an_extra_blank_next_to_the_row(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + '\n' + table + suffix)
        self.invoke(2, 'restoration changed bytes outside restored rows', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_dropping_a_starting_head_separator(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table.removesuffix('\n') + suffix)
        self.invoke(2, 'restoration changed bytes outside restored rows', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_outside_edit_and_misplaced_row(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + suffix)
        for case, restored in (
            ('outside edit', prefix + table + suffix.replace('id = "retired"', 'id = "retireD"')),
            ('misplaced row', prefix + suffix + '\n' + table),
        ):
            with self.subTest(case=case):
                self.git('checkout', '-qb', case.replace(' ', '-'), starting)
                restoration = self.commit_rows(restored)
                self.invoke(2, 'restoration changed bytes outside restored rows', restoration=restoration)
                self.assertFalse(self.record_path().exists())

    def test_restoration_records_both_rows_from_one_commit(self):
        prefix, table, suffix = self.restoration_fixture()
        other = table.replace('id = "target"', 'id = "second"')
        original = prefix + table + other + suffix
        self.base = self.commit_rows(original)
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(original)
        for row_id in ('target', 'second'):
            _, output = self.invoke(restoration=restoration, **{'row-id': row_id})
            self.assertIn('restored_rows=2', output.splitlines())
        entries = json.loads(self.record_path().read_bytes())['rows']
        self.assertEqual([(entry['row_id'], entry['restored_rows']) for entry in entries],
                         [('target', 2), ('second', 2)])
        self.assertEqual(self.row.read_text(), original)

    def test_restoration_refuses_unchanged_row(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + table + suffix.replace('"retired"', '"lane-retired"'))
        self.invoke(2, 'restoration commit leaves the row unchanged', restoration=self.head_sha)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_another_changed_path(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        (self.root / 'other.txt').write_text('another edit\n')
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'restoration commit must change only the row file', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_a_file_mode_change_back_to_base(self):
        prefix, table, suffix = self.restoration_fixture()
        self.git('config', 'core.filemode', 'true')
        base_mode = self.row.stat().st_mode & 0o777
        self.row.chmod(base_mode | 0o100)
        self.commit_rows(prefix + suffix)
        self.row.chmod(base_mode)
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'restoration commit must change only the row file', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_replacing_a_symlink_with_a_row_file(self):
        prefix, table, suffix = self.restoration_fixture()
        self.row.unlink()
        # Use valid TOML in the link so only the path guard can refuse it.
        os.symlink(prefix + suffix, self.row)
        self.commit()
        self.row.unlink()
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'restoration commit must change only the row file', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_a_row_moved_in_its_starting_head(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix + '\n' + table.replace('claim =', 'claim  ='))
        restoration = self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'restored row moved', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_a_deleted_row_between_two_changed_lines(self):
        prefix, table, suffix = self.restoration_fixture()
        self.base = self.commit_rows(prefix + '# first\n' + table + '# last\n' + suffix)
        self.commit_rows(prefix + '# lane\n' + suffix)
        restoration = self.commit_rows(prefix + '# lane\n' + table + suffix)
        self.invoke(2, 'restored row position is ambiguous', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_the_merge_base_itself(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        self.base = self.commit_rows(prefix + table + suffix)
        self.head_sha = self.commit()
        self.invoke(2, 'merge base must be an ancestor of the restoration parent', restoration=self.base)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_merge_commit(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + suffix)
        lane = self.git('branch', '--show-current')
        self.git('checkout', '-qb', 'restore-side', starting)
        self.commit_rows(prefix + table + suffix)
        self.git('checkout', '-q', lane)
        self.git('merge', '--no-ff', '--no-edit', 'restore-side')
        self.head_sha = self.git('rev-parse', 'HEAD')
        self.invoke(2, 'restoration must have exactly one parent', restoration=self.head_sha)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_commit_outside_head_history(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        self.git('checkout', '-qb', 'different-lane', starting)
        self.head_sha = self.commit()
        self.invoke(2, 'restoration must be HEAD or an ancestor of HEAD', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_reports_fatal_git_ancestry_failures(self):
        prefix, table, suffix = self.restoration_fixture()
        starting = self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table + suffix)
        self.head_sha = self.commit()
        original = self.row.read_bytes()
        record = self.record_path()
        record.parent.mkdir(mode=0o700)
        prior = b'{"schema": 1, "lane": "expired", "rows": []}'
        record.write_bytes(prior)
        argv = [str(TOOL), '--row-file', str(self.row), '--row-id', 'target', '--subject', 'subject.txt',
                '--base', self.base, '--head', self.head_sha, '--restoration', restoration]
        env = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        run = subprocess.run

        for operation, commits in (('check restoration ancestry', [restoration, self.head_sha]),
                                   ('check base ancestry', [self.base, starting])):
            with self.subTest(operation=operation):
                def fail_ancestry(command, **kwargs):
                    if command[-4:] == ['merge-base', '--is-ancestor', *commits]:
                        result = subprocess.CompletedProcess(command, 128, SENTINEL.encode(), SENTINEL.encode())
                        if kwargs.get('check'):
                            result.check_returncode()
                        return result
                    return run(command, **kwargs)

                stdout, stderr = io.StringIO(), io.StringIO()
                with patch.dict(os.environ, env), patch('sys.argv', argv), \
                        patch.object(reanchor.subprocess, 'run', side_effect=fail_ancestry), \
                        contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    self.assertEqual(reanchor.main(), 2)
                self.assertTrue(stdout.getvalue() == f'REFUSED: {operation} (Git exit 128)\n',
                                'stdout must contain only the fixed refusal')
                self.assertFalse(stderr.getvalue(), 'stderr must be empty')
                self.assertEqual(self.row.read_bytes(), original)
                self.assertEqual(record.read_bytes(), prior)

    def test_restoration_refuses_duplicate_row_id(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        restoration = self.commit_rows(prefix + table + table + suffix)
        self.commit_rows(prefix + table + suffix)
        self.invoke(2, 'row ID must match exactly once', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def test_restoration_refuses_duplicate_row_id_under_quoted_header(self):
        prefix, table, suffix = self.restoration_fixture()
        self.commit_rows(prefix + suffix)
        restored = prefix + table + suffix
        restoration = self.commit_rows(restored + '\n[["row"]]\nid = "target"\n')
        self.commit_rows(restored)
        self.invoke(2, 'row ID must match exactly once', restoration=restoration)
        self.assertFalse(self.record_path().exists())

    def run_with_lock_held(self, while_locked, held=None, receipt_dir=None):
        """Run the tool while the test holds `held`: the record lock, or the row file's folder."""
        if held is None:
            record = Path(receipt_dir) / 'row-auth.json' if receipt_dir else self.record_path()
            record.parent.mkdir(mode=0o700, exist_ok=True)
            held = record.with_suffix('.lock')
        output = io.StringIO()
        args = Namespace(row_file=str(self.row), row_id='target', subject='subject.txt',
                         base=self.base, head=self.head_sha, restoration=None, receipt_dir=receipt_dir)
        lock_checked_or_done = Event()
        flock = fcntl.flock

        def observe_lock(descriptor, operation):
            self.assertEqual(operation, fcntl.LOCK_EX)
            if not os.path.samestat(os.fstat(descriptor), os.fstat(lock)):
                return flock(descriptor, operation)
            with self.assertRaises(BlockingIOError):
                flock(descriptor, operation | fcntl.LOCK_NB)
            lock_checked_or_done.set()
            return flock(descriptor, operation)

        env = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        with patch.dict(os.environ, env), contextlib.redirect_stdout(output), \
                ThreadPoolExecutor(max_workers=1) as writer:
            lock = os.open(held, os.O_RDONLY if held.is_dir() else os.O_RDONLY | os.O_CREAT, 0o600)
            try:
                flock(lock, fcntl.LOCK_EX)
                with patch.object(reanchor.fcntl, 'flock', side_effect=observe_lock):
                    deadline = time.monotonic() + 5
                    result = writer.submit(reanchor.run, args)
                    result.add_done_callback(lambda _: lock_checked_or_done.set())
                    self.assertTrue(lock_checked_or_done.wait(deadline - time.monotonic()),
                                    'tool did not attempt to acquire the lock')
                    if result.done():
                        result.result()
                        self.fail('tool finished while the lock was held')
                    while_locked()
            finally:
                os.close(lock)
            result.result(timeout=deadline - time.monotonic())
        return output.getvalue()

    def test_record_write_waits_for_the_receipt_dir_lock(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        receipts = self.root / 'receipts'
        record = receipts / 'row-auth.json'
        self.run_with_lock_held(lambda: self.assertFalse(record.exists()), receipt_dir=str(receipts))
        entry, = json.loads(record.read_bytes())['rows']
        self.assertEqual((entry['row_file'], entry['row_id']), ('rows.toml', 'target'))
        self.assertFalse(self.record_path().exists())

    def test_run_with_another_receipt_dir_or_none_waits_for_the_row_folder_lock(self):
        self.setup_pair()
        original = self.row.read_bytes()
        first_edit = original + b'# a run with another receipt directory edited another row\n'
        for receipt_dir in (str(self.root / 'second'), None):
            with self.subTest(receipt_dir=receipt_dir):
                self.row.write_bytes(original)
                record = Path(receipt_dir) / 'row-auth.json' if receipt_dir else self.record_path()

                def first_run_edits_the_row():
                    # The waiting run holds no record lock yet, so only the row folder orders the two runs.
                    self.assertFalse(record.parent.exists())
                    self.assertEqual(self.row.read_bytes(), original)
                    self.row.write_bytes(first_edit)

                with self.assertRaisesRegex(reanchor.Refused, '^row file changed during derivation$'):
                    self.run_with_lock_held(first_run_edits_the_row, held=self.row.parent, receipt_dir=receipt_dir)
                self.assertEqual(self.row.read_bytes(), first_edit)
                self.assertFalse(record.exists())

    def test_record_write_waits_for_exclusive_lock(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        record = self.record_path()
        prior = json.dumps({'schema': 1, 'lane': self.git('branch', '--show-current'),
                            'base': self.base, 'head': self.head_sha, 'rows': []}).encode()
        record.write_bytes(prior)
        self.run_with_lock_held(lambda: self.assertEqual(record.read_bytes(), prior))
        entry, = json.loads(record.read_bytes())['rows']
        self.assertEqual((entry['row_file'], entry['row_id']), ('rows.toml', 'target'))

    def test_row_edit_waits_for_exclusive_lock_before_checking_bytes(self):
        self.setup_pair()
        original = self.row.read_bytes()
        read_bytes = Path.read_bytes
        replace = os.replace
        flock = fcntl.flock
        row_reads = []
        lock_path = self.record_path().with_suffix('.lock')

        def observe_read(path):
            if path == self.row:
                row_reads.append(path)
            return read_bytes(path)

        def observe_replace(source, target):
            if target == self.row:
                with lock_path.open('r+b') as lock, self.assertRaises(BlockingIOError):
                    flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                folder = os.open(self.row.parent, os.O_RDONLY)
                try:
                    with self.assertRaises(BlockingIOError):
                        flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(folder)
            replace(source, target)

        def check_waiting_edit():
            self.assertEqual(row_reads, [self.row])
            self.assertEqual(read_bytes(self.row), original)

        with patch.object(Path, 'read_bytes', observe_read), patch.object(os, 'replace', observe_replace):
            output = self.run_with_lock_held(check_waiting_edit)
        row, = tomllib.loads(self.row.read_text())['row']
        self.assertEqual(row['old'], self.head)
        self.assertIn('record=none', output.splitlines())
        self.assertFalse(self.record_path().exists())

    def test_subject_commit_while_waiting_for_lock_refuses_without_writing(self):
        self.setup_pair()
        original = self.row.read_bytes()
        record = self.record_path()
        record.parent.mkdir(mode=0o700)
        prior = b'{"schema": 1, "lane": "expired", "rows": []}'
        record.write_bytes(prior)

        def commit_subject_change():
            self.subject.write_text(self.subject.read_text().replace('grown_b()', 'new_at_head()'))
            self.assertNotEqual(self.commit(), self.head_sha)
            self.assertEqual(self.row.read_bytes(), original)

        with self.assertRaisesRegex(reanchor.Refused, '^HEAD changed during derivation$'):
            self.run_with_lock_held(commit_subject_change)
        self.assertEqual(self.row.read_bytes(), original)
        self.assertEqual(record.read_bytes(), prior)

    def test_subject_commit_after_staging_refuses_both_replacements(self):
        self.setup_pair()
        record = self.record_path()
        record.parent.mkdir(mode=0o700)
        prior = b'{"schema": 1, "lane": "expired", "rows": []}'
        record.write_bytes(prior)
        staged_bytes = reanchor.staged_bytes
        output = io.StringIO()
        env = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}

        for destination in (self.row, record):
            with self.subTest(destination=destination):
                if destination == record:
                    self.invoke()
                    self.head_sha = self.commit()
                original = self.row.read_bytes()
                args = Namespace(row_file=str(self.row), row_id='target', subject='subject.txt',
                                 base=self.base, head=self.head_sha, restoration=None)

                @contextlib.contextmanager
                def stage_then_commit(path, data, mode):
                    with staged_bytes(path, data, mode) as stage:
                        self.assertEqual(path, destination)
                        with self.subject.open('a') as subject:
                            subject.write('subject changed during staging\n')
                        self.assertNotEqual(self.commit(), self.head_sha)
                        yield stage

                with patch.dict(os.environ, env), contextlib.redirect_stdout(output), \
                        patch.object(reanchor, 'staged_bytes', stage_then_commit):
                    with self.assertRaisesRegex(reanchor.Refused, '^HEAD changed during staged write$'):
                        reanchor.run(args)
                self.assertEqual(self.row.read_bytes(), original)
                self.assertEqual(record.read_bytes(), prior)
                self.head_sha = self.git('rev-parse', 'HEAD')
        self.assertEqual(output.getvalue(), '')

    def test_detached_head_refuses_before_writing(self):
        self.setup_pair()
        self.git('checkout', '--detach', '-q', self.head_sha)
        self.invoke(2, 'lane branch required')
        self.assertFalse(self.record_path().parent.exists())

    def test_control_characters_quotes_backslashes_and_unicode_round_trip(self):
        old = 'unique_start\nremove_first()\n' + SENTINEL + ' "café" \\path\t\x01\x7f\u2028\nremove()\nend\n'
        new = old.replace('remove_first()\n', '').replace('remove()', 'replace()')
        self.setup_pair(old, new, old.replace('remove()', 'extra()\nremove()'))
        self.invoke()
        values = tomllib.loads(self.row.read_text())['row'][0]
        self.assertIn('"café" \\path\t\x01\x7f\u2028', values['new'])
        self.assertIn('\\u0001', self.row.read_text())
        self.assertIn('\\u007F', self.row.read_text())

    def test_multiline_literal_pair(self):
        self.setup_pair(literal=True)
        self.invoke()

    def test_pure_insertion(self):
        self.setup_pair('start\nmiddle\nend\n', 'start\ninserted\nmiddle\nend\n', 'start\nmiddle\nend\n')
        self.invoke()
        self.assertIn('inserted\n', tomllib.loads(self.row.read_text())['row'][0]['new'])

    def test_pure_insertion_at_start(self):
        self.setup_pair('start\nend\n', 'inserted\nstart\nend\n', 'start\nend\n')
        self.invoke()

    def test_missing_id(self):
        self.setup_pair()
        self.invoke(2, 'row ID must match exactly once', **{'row-id': 'missing'})

    def test_duplicate_id(self):
        self.setup_pair()
        text = self.row.read_text()
        self.row.write_text(text + '\n[[row]]\nid = "target"\n')
        self.head_sha = self.commit()
        self.invoke(2, 'row ID must match exactly once')

    def test_subject_mismatch(self):
        self.setup_pair()
        self.invoke(2, 'subject mismatch', subject='other.txt')

    def test_head_must_equal_current_head(self):
        self.setup_pair()
        self.invoke(2, 'head must equal HEAD', head=self.base)

    def test_dirty_row_file(self):
        self.setup_pair()
        self.row.write_bytes(self.row.read_bytes() + b'\n')
        self.invoke(2, 'working row file differs from head')

    def test_base_old_count_must_equal_one(self):
        self.setup_pair()
        self.git('checkout', '-qb', 'duplicate-base', self.base)
        self.subject.write_text(self.old + self.old)
        self.base = self.commit()
        self.head_sha = self.base
        self.invoke(2, 'base old count must be 1')

    def test_first_anchor_must_be_unique_at_head(self):
        self.setup_pair()
        block = SENTINEL + '\nbegin()\n' + ''.join('    deleted_%s()\n' % i for i in range(11))
        self.subject.write_text(self.subject.read_text() + block)
        self.head_sha = self.commit()
        record = self.record_path()
        self.assertFalse(record.exists())
        before_blob = self.git('hash-object', '--no-filters', '--', self.row.name)
        _, output = self.invoke(2, 'anchor 1 must be unique')
        after_blob = self.git('hash-object', '--no-filters', '--', self.row.name)
        self.assertEqual(output.splitlines(), ['REFUSED: anchor 1 must be unique', 'attempt=pre-write-refusal'])
        self.assertEqual(before_blob, after_blob)
        self.assertFalse(record.parent.exists())

        # Clear the duplicate, then verify that the next edit and its committed authorization both succeed.
        self.subject.write_text(self.subject.read_text().removesuffix(block))
        self.head_sha = self.commit()
        _, output = self.invoke()
        self.assertIn('changed_statements=2', output.splitlines())
        self.assertFalse(record.exists())
        self.head_sha = self.commit()
        self.invoke()
        entry, = json.loads(record.read_bytes())['rows']
        self.assertEqual((entry['row_id'], entry['changed_statements']), ('target', 0))

    def test_anchor_refusal_does_not_write_git_traces(self):
        old = 'unique_start\nremove()\nkeep()\nchange()\n'
        new = 'unique_start\nkeep()\nreplace()\n'
        self.setup_pair(old, new, old + 'unique_start\nremove()\n')
        paths = [self.root / name for name in ('trace', 'trace2', 'event', 'perf')]
        config = self.root / 'global.gitconfig'
        config.write_text(f'[trace2]\n\teventTarget = {paths[2]}\n\tperfTarget = {paths[3]}\n')
        _, output = self.invoke(2, 'anchor 1 must be unique', trace_env={
            'GIT_TRACE': str(paths[0]), 'GIT_TRACE2': str(paths[1]), 'GIT_CONFIG_GLOBAL': str(config),
        })
        self.assertIn('attempt=pre-write-refusal', output.splitlines())
        self.assertEqual([path.name for path in paths if path.exists()], [])
        self.assertFalse(self.record_path().parent.exists())

    def test_missing_promised_blob_refuses_without_fetching_it(self):
        self.setup_pair()
        upstream = self.root / 'upstream.git'
        self.git('clone', '-q', '--bare', '.', str(upstream))
        self.git('remote', 'add', 'origin', str(upstream))
        self.git('config', 'remote.origin.promisor', 'true')
        self.git('config', 'remote.origin.partialclonefilter', 'blob:none')
        blob = self.git('rev-parse', f'{self.head_sha}:subject.txt')
        objects = self.root / '.git/objects'
        (objects / blob[:2] / blob[2:]).unlink()
        before = sorted(objects.rglob('*'))
        _, output = self.invoke(2, 'read head subject blob (Git exit 128)')
        self.assertNotIn('attempt=pre-write-refusal', output)
        self.assertEqual(sorted(objects.rglob('*')), before)
        self.assertFalse(self.record_path().parent.exists())

    def test_edit_site_must_exist_at_head(self):
        self.setup_pair()
        self.subject.write_text(self.subject.read_text().replace('    argument,\n', '    absent,\n'))
        self.head_sha = self.commit()
        self.invoke(2, 'edit site missing at head')

    def test_expect_two(self):
        self.setup_pair(extra='expect = 2\n')
        self.invoke(2, 'expect must be 1')

    def test_later_anchor_must_be_first_occurrence_on_main(self):
        old = 'start\nremove_first\nkeep\nduplicate\nspacer\nduplicate\nafter\nremove_last\nend\n'
        new = 'start\nkeep\nduplicate\nspacer\nchanged\nafter\nend\n'
        self.setup_pair(old, new, old)
        self.invoke(2, 'anchor is not the first occurrence on main')

    def test_later_anchor_matches_only_at_a_line_start(self):
        # The second anchor `    )` is also the tail of the more indented `        )` line before it.
        old = 'unique_start\nremove_first()\n    call(\n        inner(\n        )\n    )\n'
        new = 'unique_start\n    call(\n        inner(\n        )\n    ) + 1\n'
        grow = lambda text: text.replace('    call(\n', '    call(\n        grown(),\n')
        self.setup_pair(old, new, grow(old))
        _, output = self.invoke()
        self.assertIn('changed_statements=2', output.splitlines())
        row, = [row for row in tomllib.loads(self.row.read_text())['row'] if row['id'] == 'target']
        self.assertEqual((row['old'], row['new']), (grow(old), grow(new)))

    def test_first_anchor_may_start_inside_a_line(self):
        old = 'value()\nremove_first()\nkeep()\nchange()\n'
        new = 'value()\nkeep()\nchanged()\n'
        head = old.replace('keep()\n', 'keep()\ngrown()\n')
        self.setup_pair(old, new, head)
        self.subject.write_text('lead = ' + old + 'tail\n')
        self.base = self.commit()
        self.subject.write_text('lead = ' + head + 'tail\n')
        self.head_sha = self.commit()
        _, output = self.invoke()
        self.assertIn('changed_statements=2', output.splitlines())
        row, = [row for row in tomllib.loads(self.row.read_text())['row'] if row['id'] == 'target']
        self.assertEqual((row['old'], row['new']), (head, new.replace('keep()\n', 'keep()\ngrown()\n')))

    def test_frozen_pair_refuses_the_same_edit_at_another_site(self):
        old, new = 'def a():\n    return x > 0\n', 'def a():\n    return x < 0\n'
        self.setup_pair(old, new, old)
        self.subject.write_text('outside_before\n' + old + 'def b():\n    return x > 0\noutside_after\n')
        self.base = self.commit()
        wrong = {'id': 'target', 'old': 'def b():\n    return x > 0\n', 'new': 'def b():\n    return x < 0\n'}
        # With `n1` and `n2` added below, a mapping that ignored block bounds would send line 2 onto `b()`.
        for added in ('', 'n1\nn2\n'):
            with self.subTest(added=added):
                self.subject.write_text('outside_before\ndef a(y):\n    return x > 0\ndef b():\n    return x > 0\n'
                                        + added + 'outside_after\n')
                self.head_sha = self.commit()
                self.invoke(2, 'mutant site moved', **self.freeze_pairs([wrong]))
        right = {'id': 'target', 'old': 'def a(y):\n    return x > 0\n', 'new': 'def a(y):\n    return x < 0\n'}
        self.invoke(**self.freeze_pairs([right]))

    def test_frozen_pair_accepts_an_insertion_on_either_edge_of_a_pr_insertion(self):
        self.setup_pair('p\nq\n', 'p\nm\nq\n', 'p\nn\nq\n')
        for new in ('p\nm\nn\nq\n', 'p\nn\nm\nq\n'):
            with self.subTest(new=new):
                before, output = self.invoke(**self.freeze_pairs([{'id': 'target', 'old': 'p\nn\nq\n', 'new': new}]))
                self.assertIn('changed_statements=2', output.splitlines())
                self.row.write_bytes(before)

    def test_frozen_pair_accepts_a_deletion_that_difflib_assigns_to_the_other_identical_line(self):
        # The base diff deletes the second `x`; the head diff, with four added lines below, deletes the first.
        old, new = 'p1\np2\np3\nx\nx\ns1\n', 'p1\np2\np3\nx\ns1\n'
        added = 't1\nt2\nt3\nt4\n'
        self.setup_pair(old, new, old + added)
        pair = {'id': 'target', 'old': old + added, 'new': new + added}
        _, output = self.invoke(**self.freeze_pairs([pair]))
        self.assertIn('changed_statements=2', output.splitlines())

    def freeze_pairs(self, rows, row_file=None, mode=0o444, extra=b'', raw=None):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = folder / 'pairs.json'
        data = raw or json.dumps({'row_file': row_file or str(self.row), 'rows': rows}).encode() + extra
        path.write_bytes(data)
        path.chmod(mode)
        return {'pairs': str(path), 'pairs-sha256': hashlib.sha256(data).hexdigest()}

    def rewritten_anchor(self):
        """Commit a head that rewrites a line inside the first anchor, as a PR that changes the guarded code does."""
        self.setup_pair()
        block = ''.join('    deleted_%s()\n' % i for i in range(11))
        head_old = self.old.replace('begin()\n', 'begin(fast=True)\n')
        self.subject.write_text('outside_before\n' + head_old + 'outside_after\n')
        self.head_sha = self.commit()
        return {'id': 'target', 'old': head_old,
                'new': head_old.replace(block, '').replace('    argument,\n', '    replacement,\n')}

    def test_frozen_pair_moves_a_row_whose_first_anchor_the_pr_rewrote(self):
        entry = self.rewritten_anchor()
        self.invoke(2, 'anchor 1 must be unique')
        options = self.freeze_pairs([{'id': 'other', 'old': 'x', 'new': 'y'}, entry])
        _, output = self.invoke(**options)
        self.assertIn('changed_statements=2', output.splitlines())
        self.assertIn('pairs_sha256=' + options['pairs-sha256'], output.splitlines())
        row, = [row for row in tomllib.loads(self.row.read_text())['row'] if row['id'] == 'target']
        self.assertEqual((row['old'], row['new']), (entry['old'], entry['new']))
        self.head_sha = self.commit()
        _, output = self.invoke(**options)
        self.assertIn('changed_statements=0', output.splitlines())
        record, = json.loads(self.record_path().read_bytes())['rows']
        self.assertEqual(record['pairs_sha256'], options['pairs-sha256'])

    def test_frozen_pair_keeps_the_identical_mutant_and_a_unique_head_old(self):
        entry = self.rewritten_anchor()
        for reason, old, new in (
                ('whole-file mutant hunks differ', entry['old'], entry['new'].replace('replacement', 'other')),
                ('whole-file mutant hunks differ', entry['old'], entry['old']),
                ('pair old must be unique at head', self.old, self.new),
                ('pair old must be unique at head', 'outside', 'inside')):
            with self.subTest(reason=reason, old=old[:20], new=new[-30:]):
                options = self.freeze_pairs([{'id': 'target', 'old': old, 'new': new}])
                _, output = self.invoke(2, reason, **options)
                self.assertEqual('attempt=pre-write-refusal' in output.splitlines(), reason.startswith('pair old'))
        self.assertFalse(self.record_path().parent.exists())

    def test_frozen_pair_file_guards(self):
        entry = self.rewritten_anchor()
        options = self.freeze_pairs([entry])
        linked = self.freeze_pairs([entry])
        os.link(linked['pairs'], linked['pairs'] + '.link')
        link = Path(options['pairs']).with_name('link.json')
        link.symlink_to(options['pairs'])
        refused = 'pair file must hold one id, old and new entry for the row'
        # Without the guard, the parser keeps the last `new` and the edit passes.
        repeated = json.dumps({'row_file': str(self.row), 'rows': [entry]}).replace('"new": ', '"new": "x", "new": ')
        for reason, overrides in (
                ('pair file repeats a JSON key', self.freeze_pairs(None, raw=repeated.encode())),
                ('pair file and its SHA-256 go together', {'pairs': options['pairs']}),
                ('pair file and its SHA-256 go together', {'pairs-sha256': options['pairs-sha256']}),
                ('pair file SHA-256 differs', {**options, 'pairs-sha256': '0' * 64}),
                ('pair file must be absolute and canonical', {**options, 'pairs': 'pairs.json'}),
                ('pair file must be absolute and canonical', {**options, 'pairs': str(link)}),
                ('pair file must be a regular read-only file with one link', self.freeze_pairs([entry], mode=0o644)),
                ('pair file must be a regular read-only file with one link', linked),
                ('pair file exceeds 1 MiB', self.freeze_pairs([entry], extra=b' ' * reanchor.PAIR_BYTES)),
                ('pair file must name this row file', self.freeze_pairs([entry], row_file=str(self.subject))),
                (refused, self.freeze_pairs([{**entry, 'id': 'other'}])),
                (refused, self.freeze_pairs([entry, entry])),
                (refused, self.freeze_pairs([{**entry, 'claim': 'x'}])),
                (refused, self.freeze_pairs([{**entry, 'new': None}]))):
            with self.subTest(reason=reason, overrides=overrides):
                self.invoke(2, reason, **overrides)
        self.assertFalse(self.record_path().parent.exists())

    def test_frozen_pair_accepts_a_repository_relative_row_file(self):
        self.nest_row()
        entry = self.rewritten_anchor()
        _, output = self.invoke(**self.freeze_pairs([entry], row_file='nested/rows.toml'))
        for line in ('changed_statements=2', 'row_file=nested/rows.toml'):
            self.assertIn(line, output.splitlines())
        self.assertEqual((self.target_row()['old'], self.target_row()['new']), (entry['old'], entry['new']))

    def test_frozen_row_statement_must_be_byte_identical(self):
        self.setup_pair()
        self.row.write_text(self.row.read_text().replace('claim =', 'claim  ='))
        self.head_sha = self.commit()
        self.invoke(2, 'frozen row statements differ')

    def test_symlink_row_file(self):
        self.setup_pair()
        link = self.root / 'link.toml'
        link.symlink_to(self.row)
        self.invoke(2, 'row file must be absolute, regular and canonical without links', **{'row-file': str(link)})

    def test_wrong_whole_file_hunks_refuse(self):
        self.setup_pair('start\nremove_first\nmiddle\nremove_last\nend\n', 'start\nmiddle\nend\n',
                        'start\nremove_first\nremove_last\nend\n')
        _, output = self.invoke(2, 'whole-file mutant hunks differ')
        self.assertIn('whole-file mutant hunks differ', output)

    def test_nested_table_stays_equal(self):
        self.setup_pair(extra='[row.mutant]\noperator = "replace"\n')
        self.invoke()
        self.assertEqual(tomllib.loads(self.row.read_text())['row'][0]['mutant'], {'operator': 'replace'})

    def test_disjoint_child_table_refuses_without_recording_a_partial_range(self):
        self.setup_pair(extra='[other]\nkey = "value"\n["row".mutant]\noperator = "replace"\n')
        self.invoke(2, 'row table is not contiguous')
        self.assertFalse(self.record_path().exists())

    def test_nested_statement_is_frozen(self):
        self.setup_pair(extra='[row.mutant]\noperator = "replace"\n')
        self.row.write_text(self.row.read_text().replace('operator =', 'operator  ='))
        self.head_sha = self.commit()
        _, output = self.invoke(2, 'frozen row statements differ')
        self.assertIn('frozen row statements differ', output)

    def test_moved_copy_refuses(self):
        old, new = 'A\nr1\nB\nr2\nC\n', 'A\nB\nC\n'
        head = 'A\nr1\nB2\nr2\nC\nB\nr2\nC\n'
        self.setup_pair(old, new, head)
        self.invoke(2, 'anchor does not map to its base equal block')

    def test_three_hunks_with_insertion_preserve_grown_interior(self):
        old = 'A\nr1\nB\nD\nE\nF\nr2\nC\n'
        new = 'A\nB\nD\ninserted\nE\nF\nC\n'
        head = 'A\nr1\nB\ngrown\nD\nE\nF\nr2\nC\n'
        self.setup_pair(old, new, head)
        self.invoke()
        row = tomllib.loads(self.row.read_text())['row'][0]
        self.assertEqual(self.subject.read_text().replace(row['old'], row['new'], 1),
                         'outside_before\nA\nB\ngrown\nD\ninserted\nE\nF\nC\noutside_after\n')

    def test_staged_write_failure_preserves_original_and_removes_stage(self):
        self.setup_pair()
        original = self.row.read_bytes()
        argv = [str(TOOL), '--row-file', str(self.row), '--row-id', 'target', '--subject', 'subject.txt',
                '--base', self.base, '--head', self.head_sha]
        output = io.StringIO()
        with patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}), \
                patch('sys.argv', argv), patch.object(reanchor.os, 'fsync', side_effect=OSError(SENTINEL)), \
                contextlib.redirect_stdout(output):
            self.assertEqual(reanchor.main(), 2)
        self.assertEqual(output.getvalue(), 'REFUSED: OSError\n')
        self.assertEqual(self.row.read_bytes(), original)
        self.assertEqual(list(self.root.glob('.row-reanchor-*')), [])

    def test_record_replace_failure_preserves_original_row_and_prior_record(self):
        self.setup_pair()
        self.invoke()
        self.head_sha = self.commit()
        record = self.record_path()
        prior = b'{"schema": 1, "lane": "expired", "rows": []}'
        record.write_bytes(prior)
        original = self.row.read_bytes()
        argv = [str(TOOL), '--row-file', str(self.row), '--row-id', 'target', '--subject', 'subject.txt',
                '--base', self.base, '--head', self.head_sha]
        replace = os.replace

        def fail_record_replace(source, target):
            if target == record:
                self.assertEqual(self.row.read_bytes(), original)
                raise OSError(SENTINEL)
            replace(source, target)

        output = io.StringIO()
        with patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}), \
                patch('sys.argv', argv), patch.object(reanchor.os, 'replace', side_effect=fail_record_replace), \
                contextlib.redirect_stdout(output):
            self.assertEqual(reanchor.main(), 2)
        self.assertEqual(output.getvalue(), 'REFUSED: OSError\n')
        self.assertEqual(self.row.read_bytes(), original)
        self.assertEqual(record.read_bytes(), prior)
        self.assertCountEqual(record.parent.iterdir(), [record, record.with_suffix('.lock')])
        self.assertEqual(list(self.root.glob('.row-reanchor-*')), [])

    def setup_adapt(self, head, old='start()\nguard(x)\nend()\n', new='start()\nend()\n', extra=''):
        """Commit a head whose own change removed or moved the mutant site, with a neighbor row after the target."""
        self.setup_pair(old, new, head, extra=extra + NEIGHBOR)

    def freeze_adapt(self, rows, mode=0o444, top=None, decision=None, raw=None, row_file=None):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        frozen = folder / 'decision.json'
        frozen.write_bytes(b'{"decision": "approved"}')
        frozen.chmod(0o444)
        decision = decision or {'path': str(frozen), 'sha256': hashlib.sha256(frozen.read_bytes()).hexdigest()}
        data = raw or json.dumps({'row_file': row_file or str(self.row), 'decision': decision, 'rows': rows,
                                  **(top or {})}).encode()
        path = folder / 'adapt.json'
        path.write_bytes(data)
        path.chmod(mode)
        return {'adapt': str(path), 'adapt-sha256': hashlib.sha256(data).hexdigest()}

    def freeze_review(self, text):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / 'review.md'
        path.write_text(text)
        path.chmod(0o444)
        return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}

    def target_row(self):
        row, = [row for row in tomllib.loads(self.row.read_text())['row'] if row['id'] == 'target']
        return row

    def assert_only_target_changed(self, before, after):
        start, neighbor = before.index(b'[[row]]\nid = "target"'), b'\n[[row]]\nid = "neighbor"'
        self.assertEqual(before[:start], after[:start])
        self.assertEqual(before[before.index(neighbor):], after[after.index(neighbor):])

    def test_adapt_writes_a_new_mutant_when_the_pr_deleted_the_anchor(self):
        head_old = SENTINEL + '\nguard_v2(x, y)\n'
        self.setup_adapt('start()\n' + head_old + 'end()\n')
        self.invoke(2, 'anchor 1 must be unique')
        entry = {'id': 'target', 'old': head_old, 'new': SENTINEL + '\nguard_v2(y, x)\n'}
        options = self.freeze_adapt([{'id': 'neighbor', 'old': 'x', 'new': 'z'}, entry])
        before, output = self.invoke(**options)
        after = self.row.read_bytes()
        self.assert_only_target_changed(before, after)
        self.assertIn(b"old = '''\n", after)
        row = self.target_row()
        self.assertEqual((row['old'], row['new'], row['test'], row['claim']),
                         (entry['old'], entry['new'], 'test_subject', 'same guarantee'))
        self.assertNotIn('expect', row)
        for line in ('kind=adapt', 'changed_statements=2', 'mutant_unchanged=false', 'record=none'):
            self.assertIn(line, output.splitlines())
        self.head_sha = self.commit()
        _, output = self.invoke(**options)
        self.assertIn('changed_statements=0', output.splitlines())
        record, = json.loads(self.record_path().read_bytes())['rows']
        decision = json.loads(Path(options['adapt']).read_bytes())['decision']
        self.assertEqual({key: record[key] for key in (
            'kind', 'expected_count', 'head_old_count', 'hunk_count', 'mutant_unchanged', 'changed_statements',
            'adapt_sha256', 'decision_sha256', 'row_blob_before', 'row_blob_after')}, {
            'kind': 'adapt', 'expected_count': 1, 'head_old_count': 1, 'hunk_count': 1, 'mutant_unchanged': False,
            'changed_statements': 0, 'adapt_sha256': options['adapt-sha256'], 'decision_sha256': decision['sha256'],
            'row_blob_before': self.git('rev-parse', self.base + ':rows.toml'),
            'row_blob_after': self.git('rev-parse', self.head_sha + ':rows.toml')})

    def test_adapt_accepts_expect_two_and_adds_the_key_before_a_child_table(self):
        self.setup_adapt('start()\nguard_v2()\nguard_v2()\nend()\n', extra='[row.mutant]\noperator = "replace"\n')
        options = self.freeze_adapt([{'id': 'target', 'old': 'guard_v2()\n', 'new': 'guard_v3()\n', 'expect': 2}])
        before, output = self.invoke(**options)
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertIn('test = "test_subject"\nexpect = 2\n[row.mutant]', self.row.read_text())
        row = self.target_row()
        self.assertEqual((row['expect'], row['mutant']), (2, {'operator': 'replace'}))
        self.assertIn('changed_statements=3', output.splitlines())
        self.head_sha = self.commit()
        _, output = self.invoke(**options)
        for line in ('expected_count=2', 'head_old_count=2', 'changed_statements=0'):
            self.assertIn(line, output.splitlines())

    def test_adapt_accepts_a_moved_site(self):
        self.setup_adapt('A\nr1\nB2\nr2\nC\nB\nr2\nC\n', 'A\nr1\nB\nr2\nC\n', 'A\nB\nC\n')
        self.invoke(2, 'anchor does not map to its base equal block')
        before, output = self.invoke(**self.freeze_adapt([{'id': 'target', 'old': 'A\nr1\nB2\n', 'new': 'A\nB2\n'}]))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertEqual((self.target_row()['old'], self.target_row()['new']), ('A\nr1\nB2\n', 'A\nB2\n'))
        self.assertIn('changed_statements=2', output.splitlines())

    def test_adapt_accepts_a_rewrite_inside_the_mutant_span(self):
        # The PR deleted `middle` between the two mutant hunks, so the same mutant now makes one merged hunk.
        self.setup_adapt('start\nremove_first\nremove_last\nend\n', 'start\nremove_first\nmiddle\nremove_last\nend\n',
                         'start\nmiddle\nend\n')
        self.invoke(2, 'whole-file mutant hunks differ')
        entry = {'id': 'target', 'old': 'remove_first\nremove_last\n', 'new': 'remove_last\n'}
        before, output = self.invoke(**self.freeze_adapt([entry]))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertEqual((self.target_row()['old'], self.target_row()['new']), (entry['old'], entry['new']))
        self.assertIn('changed_statements=2', output.splitlines())

    def test_adapt_accepts_a_base_with_two_copies_of_old(self):
        self.setup_adapt('start()\nguard_v2(x)\nend()\n')
        self.subject.write_text('outside_before\n' + self.old + self.old + 'outside_after\n')
        self.base = self.commit()
        self.subject.write_text('outside_before\n' + self.head + 'outside_after\n')
        self.head_sha = self.commit()
        self.invoke(2, 'base old count must be 1')
        before, output = self.invoke(**self.freeze_adapt([{'id': 'target', 'old': 'guard_v2(x)\n',
                                                           'new': 'guard_v3(x)\n'}]))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertIn('changed_statements=2', output.splitlines())

    def test_adapt_accepts_a_missing_later_edit_site(self):
        self.setup_pair(extra=NEIGHBOR)
        self.subject.write_text(self.subject.read_text().replace('    argument,\n', '    absent,\n'))
        self.head_sha = self.commit()
        self.invoke(2, 'edit site missing at head')
        before, output = self.invoke(**self.freeze_adapt([{'id': 'target', 'old': '    absent,\n',
                                                           'new': '    present,\n'}]))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertIn('changed_statements=2', output.splitlines())

    def test_adapt_replaces_the_designated_test_and_adds_failure_contains(self):
        self.setup_adapt('start()\nguard_v2(x)\nend()\n')
        entry = {'id': 'target', 'old': 'guard_v2(x)', 'new': 'guard_v2(-x)', 'test': 'test_guard_v2',
                 'failure_contains': 'guard_v2'}
        before, output = self.invoke(**self.freeze_adapt([entry]))
        self.assert_only_target_changed(before, self.row.read_bytes())
        row = self.target_row()
        self.assertEqual({key: row[key] for key in entry}, entry)
        self.assertEqual((row['claim'], row['file']), ('same guarantee', 'subject.txt'))
        self.assertIn('changed_statements=4', output.splitlines())

    def test_adapt_changes_the_claim_only_with_a_review_that_names_the_delta(self):
        self.setup_adapt('start()\nguard_v2(x)\nend()\n')
        claim, reason = 'guard_v2 rejects a negative x', 'a claim change needs a review that names the old and new claim'
        entry = {'id': 'target', 'old': 'guard_v2(x)', 'new': 'guard_v2(-x)', 'claim': claim}
        delta = self.freeze_review('Not weaker.\nOld claim: same\n  guarantee. New claim: ' + claim + '.\n')
        narrowed = {'id': 'target', 'old': 'guard_v2(x)', 'new': 'guard_v2(-x)', 'claim': 'same'}
        for top, packet in (({}, entry), ({'review': self.freeze_review('Not weaker. New claim: ' + claim + '.\n')}, entry),
                            ({'review': self.freeze_review('Not weaker. Old claim: same guarantee.\n')}, entry),
                            ({'review': self.freeze_review('Not weaker. Old claim: same guarantee.\n')}, narrowed)):
            with self.subTest(top=top):
                self.invoke(2, reason, **self.freeze_adapt([packet], top=top))
        decision = self.freeze_adapt([entry])
        frozen = Path(decision['adapt']).with_name('decision.json')
        same = {'path': str(frozen), 'sha256': hashlib.sha256(frozen.read_bytes()).hexdigest()}
        copy = self.freeze_review(frozen.read_text())
        for review in (same, copy):
            with self.subTest(review=review):
                self.invoke(2, 'the review file must differ from the decision file',
                            **self.freeze_adapt([entry], top={'review': review}, decision=same))
        before, _ = self.invoke(**self.freeze_adapt([entry], top={'review': delta}))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertEqual((self.target_row()['claim'], self.target_row()['new']), (claim, 'guard_v2(-x)'))
        # A claim change on a mutant that re-anchors unchanged takes the adapt route too.
        self.setup_adapt('start()\nguard(x)\nend()\nadded()\n')
        pair = {'id': 'target', 'old': self.old, 'new': self.new, 'claim': claim}
        self.invoke(2, reason, **self.freeze_adapt([pair]))
        before, output = self.invoke(**self.freeze_adapt([pair], top={'review': delta}))
        self.assertEqual(self.row.read_bytes(), before.replace(b'"same guarantee"', ('"' + claim + '"').encode(), 1))
        self.assertIn('mutant_unchanged=true', output.splitlines())

    def test_adapt_refuses_a_row_the_derivation_handles_or_refuses_for_another_cause(self):
        self.setup_pair()
        old, new = reanchor.derive(self.old, self.new, 'outside_before\n' + self.old + 'outside_after\n',
                                   'outside_before\n' + self.head + 'outside_after\n')[:2]
        self.invoke(2, 'the same mutant re-anchors at head; use the plain re-anchor route',
                    **self.freeze_adapt([{'id': 'target', 'old': old, 'new': new}]))
        entry = {'id': 'target', 'old': 'middle()\n', 'new': 'muddle()\n'}
        old = 'start\nremove_first\nkeep\nduplicate\nspacer\nduplicate\nafter\nremove_last\nend\n'
        self.setup_pair(old, 'start\nkeep\nduplicate\nspacer\nchanged\nafter\nend\n', old)
        self.invoke(2, 'anchor is not the first occurrence on main', **self.freeze_adapt([entry]))

    def test_adapt_changes_only_the_test_or_failure_text_when_the_mutant_re_anchors_unchanged(self):
        for key, value, written in (('test', 'test_renamed', b'test = "test_renamed"\n'),
                                    ('failure_contains', 'guard(x)',
                                     b'test = "test_subject"\nfailure_contains = "guard(x)"\n')):
            with self.subTest(key=key):
                self.setup_adapt('start()\nguard(x)\nend()\nadded()\n')
                options = self.freeze_adapt([{'id': 'target', 'old': self.old, 'new': self.new, key: value}])
                before, output = self.invoke(**options)
                self.assertEqual(self.row.read_bytes(), before.replace(b'test = "test_subject"\n', written, 1))
                for line in ('kind=adapt', 'changed_statements=1', 'mutant_unchanged=true', 'record=none'):
                    self.assertIn(line, output.splitlines())
                # The rerun at the committed head compares with the base row, so it admits and records the receipt.
                self.head_sha = self.commit()
                _, output = self.invoke(**options)
                for line in ('changed_statements=0', 'mutant_unchanged=true'):
                    self.assertIn(line, output.splitlines())

    def test_adapt_vitest_changes_only_the_named_field(self):
        for key, old, new in (('test_name_pattern', 'checks input', 'checks "input"'),
                              ('vitest_suite', 'unit', 'component')):
            with self.subTest(key=key):
                self.setup_adapt('start()\nguard(x)\nend()\nadded()\n',
                                 extra='test_name_pattern = "checks input"\nvitest_suite = "unit"\n')
                entry = {'id': 'target', 'old': self.old, 'new': self.new, key: new}
                self.invoke(2, 'adapt packet has unknown or missing keys',
                            **self.freeze_adapt([{**entry, 'unknown': 'x'}]))
                options = self.freeze_adapt([entry])
                before, output = self.invoke(**options)
                self.assertEqual(self.row.read_bytes(), before.replace(reanchor.basic(old).encode(),
                                                                        reanchor.basic(new).encode(), 1))
                self.assertEqual(self.target_row()[key], new)
                self.assertIn('mutant_unchanged=true', output.splitlines())
                self.assertIn('changed_statements=1', output.splitlines())
                self.head_sha = self.commit()
                _, output = self.invoke(**options)
                self.assertIn('changed_statements=0', output.splitlines())

    def test_adapt_refuses_a_re_anchoring_mutant_unless_the_packet_repeats_the_pair_and_changes_the_test(self):
        self.setup_adapt('start()\nguard(x)\nend()\nadded()\n')
        pair = {'id': 'target', 'old': self.old, 'new': self.new}
        for entry in (pair, {**pair, 'test': 'test_subject'}, {**pair, 'test': 'test_renamed', 'expect': 2},
                      {'id': 'target', 'old': 'guard(x)\n', 'new': ''}):  # a smaller pair for the same mutant
            with self.subTest(entry=entry):
                self.invoke(2, 'the same mutant re-anchors at head; use the plain re-anchor route',
                            **self.freeze_adapt([entry]))

    def test_adapt_writes_a_new_mutant_at_an_unchanged_site(self):
        # A change elsewhere can make the base mutant crash where its site still re-anchors unchanged.
        self.setup_adapt('start()\nguard(x)\nend()\nadded()\n')
        for entry, unchanged in (({'id': 'target', 'old': self.old, 'new': 'start()\nguard(y)\nend()\n'}, 'false'),
                                 ({'id': 'target', 'old': 'guard(x)\n', 'new': 'guard(y)\n', 'test': 'test_renamed'},
                                  'false'),
                                 ({'id': 'target', 'old': 'guard(x)\n', 'new': '', 'test': 'test_renamed'}, 'true')):
            with self.subTest(entry=entry):
                before, output = self.invoke(**self.freeze_adapt([entry]))
                self.assert_only_target_changed(before, self.row.read_bytes())
                self.assertEqual((self.target_row()['old'], self.target_row()['new']), (entry['old'], entry['new']))
                self.assertIn('mutant_unchanged=' + unchanged, output.splitlines())
                self.row.write_bytes(before)

    def test_adapt_carries_a_deletion_mutant_when_only_the_test_changes(self):
        self.setup_adapt('start()\nguard(x)\nend()\nadded()\n', new='')
        entry = {'id': 'target', 'old': self.old, 'new': '', 'test': 'test_renamed'}
        self.invoke(2, 'adapt packet holds an invalid value', **self.freeze_adapt([{**entry, 'old': '', 'new': 'x\n'}]))
        before, output = self.invoke(**self.freeze_adapt([entry]))
        self.assertEqual(self.row.read_bytes(), before.replace(b'test = "test_subject"\n', b'test = "test_renamed"\n', 1))
        self.assertIn('mutant_unchanged=true', output.splitlines())

    def test_adapt_packet_guards(self):
        self.setup_adapt('start()\nguard_v2(x)\nguard_v2(x)\nend()\n')
        entry = {'id': 'target', 'old': 'guard_v2(x)\n', 'new': 'guard_v3(x)\n', 'expect': 2}
        good, linked = self.freeze_adapt([entry]), self.freeze_adapt([entry])
        os.link(linked['adapt'], linked['adapt'] + '.link')
        link = Path(good['adapt']).with_name('link.json')
        link.symlink_to(good['adapt'])
        frozen = str(Path(good['adapt']).with_name('decision.json'))
        keys, invalid = 'adapt packet has unknown or missing keys', 'adapt packet holds an invalid value'
        missing, count = 'adapt packet must hold one entry for the row', 'head old count must equal expect'
        repeated = json.dumps({'row_file': str(self.row), 'rows': [entry]}).replace('"new": ', '"new": "x", "new": ')
        for reason, overrides in (
                (keys, self.freeze_adapt([entry], top={'pr_url': 'x'})),
                ('a claim change needs a review that names the old and new claim',
                 self.freeze_adapt([{**entry, 'claim': 'x'}])),
                (keys, self.freeze_adapt([entry], top={'review': {'path': frozen, 'sha256': '0' * 64, 'note': 'x'}})),
                (keys, self.freeze_adapt([entry], top={'review': None})),
                ('review file SHA-256 differs', self.freeze_adapt([entry], top={'review': {'path': frozen, 'sha256': '0' * 64}})),
                (keys, self.freeze_adapt([{'id': 'target', 'old': entry['old']}])),
                (keys, self.freeze_adapt([entry], decision={'path': frozen, 'sha256': '0' * 64, 'note': 'x'})),
                (missing, self.freeze_adapt([{**entry, 'id': 'other'}])),
                (missing, self.freeze_adapt([entry, entry])),
                (invalid, self.freeze_adapt([{**entry, 'new': entry['old']}])),
                (invalid, self.freeze_adapt([{**entry, 'expect': 0}])),
                (invalid, self.freeze_adapt([{**entry, 'expect': True}])),
                (invalid, self.freeze_adapt([{**entry, 'test': ''}])),
                (count, self.freeze_adapt([{**entry, 'expect': 1}])),
                (count, self.freeze_adapt([{key: value for key, value in entry.items() if key != 'expect'}])),
                (count, self.freeze_adapt([{**entry, 'old': 'absent\n'}])),
                ('adapt packet repeats a JSON key', self.freeze_adapt(None, raw=repeated.encode())),
                ('adapt packet SHA-256 differs', {**good, 'adapt-sha256': '0' * 64}),
                ('decision file SHA-256 differs', self.freeze_adapt([entry], decision={'path': frozen, 'sha256': '0' * 64})),
                ('adapt packet must be a regular read-only file with one link', self.freeze_adapt([entry], mode=0o644)),
                ('adapt packet must be a regular read-only file with one link', linked),
                ('adapt packet must be absolute and canonical', {**good, 'adapt': str(link)}),
                ('adapt packet must name this row file', self.freeze_adapt(None, raw=b'{"rows": []}')),
                ('adapt packet and its SHA-256 go together', {'adapt': good['adapt']}),
                ('adapt excludes pairs and restoration', {**good, **self.freeze_pairs([entry])}),
                ('adapt excludes pairs and restoration', {**good, 'restoration': self.head_sha})):
            with self.subTest(reason=reason, overrides=overrides):
                self.invoke(2, reason, **overrides)
        self.assertFalse(self.record_path().parent.exists())
        self.invoke(**good)

    def test_adapt_accepts_a_repository_relative_row_file(self):
        self.nest_row()
        entry = self.setup_carry()
        before, output = self.invoke(**self.freeze_adapt([entry], row_file='nested/rows.toml'))
        self.assert_only_target_changed(before, self.row.read_bytes())
        self.assertEqual((self.target_row()['old'], self.target_row()['new']), (entry['old'], entry['new']))
        for line in ('kind=adapt', 'row_file=nested/rows.toml'):
            self.assertIn(line, output.splitlines())

    def test_packets_refuse_a_relative_row_file_that_names_another_file(self):
        self.nest_row()
        entry = self.setup_carry()
        decoy = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        shutil.copy(self.row, decoy / 'rows.toml')
        (self.root / 'linked').symlink_to(decoy)
        (self.root / 'alias').symlink_to('missing/../nested')
        (self.root / 'l0').symlink_to('nested')
        for depth in range(1, 41):
            (self.root / ('l%d' % depth)).symlink_to('l%d' % (depth - 1))
        # In order: another file, a path from the row folder, a link to a copy, a path outside the repository,
        # two paths that reach the row file only without the normal-form check, a NUL byte, a non-string,
        # a lone surrogate, a link that reaches the row folder only through a missing folder, and a chain
        # of 41 links that the system refuses to open.
        for row_file in ('subject.txt', 'rows.toml', 'linked/rows.toml', str(decoy / 'rows.toml'),
                         './nested/rows.toml', 'other/../nested/rows.toml', 'nested/rows.toml\0', 1,
                         '\ud800', 'alias/rows.toml', 'l40/rows.toml'):
            for name, options in (('pair file', self.freeze_pairs([entry], row_file=row_file)),
                                  ('adapt packet', self.freeze_adapt([entry], row_file=row_file))):
                with self.subTest(row_file=row_file, name=name):
                    self.invoke(2, name + ' must name this row file', **options)
        self.assertFalse(self.record_path().parent.exists())

    def setup_carry(self):
        """Commit a head whose own change rewrote the mutant site; return the packet row entry for it."""
        head_old = SENTINEL + '\nguard_v2(x, y)\n'
        self.setup_adapt('start()\n' + head_old + 'end()\n')
        return {'id': 'target', 'old': head_old, 'new': SENTINEL + '\nguard_v2(y, x)\n'}

    def carry(self, entry, head):
        return self.freeze_adapt([entry], top={'head': head, 'tests': ['other.txt']})

    def side_commit(self, change):
        """Commit `change` on a branch from the base, return to the lane branch, and return the side commit."""
        lane = self.git('branch', '--show-current')
        self.git('checkout', '-q', '-b', 'main-side', self.base)
        change()
        side = self.commit()
        self.git('checkout', '-q', lane)
        return side

    def merge_main(self, change, resolve=None):
        """Merge a base-branch change into the lane head; the merged base commit becomes the run's base."""
        self.base = self.side_commit(change)
        try:
            self.git('merge', '-q', '--no-commit', '--no-ff', 'main-side')
        except subprocess.CalledProcessError:
            self.assertIsNotNone(resolve)
        if resolve:
            resolve()
        self.git('add', '--', 'rows.toml', 'subject.txt', 'other.txt')
        self.git('commit', '-q', '--no-edit')
        self.head_sha = self.git('rev-parse', 'HEAD')

    def prepend(self):
        self.subject.write_text('main_line\n' + self.subject.read_text())

    def test_adapt_decision_outlives_a_clean_base_merge(self):
        entry = self.setup_carry()
        decided = self.head_sha
        options = self.carry(entry, decided)
        # A lane commit that leaves the subject alone, a neighbor row change on main, and a conflict outside the subject.
        extra = self.root / 'extra.txt'
        extra.write_text('lane\n')
        self.git('add', 'extra.txt')
        self.commit()

        def main_change():
            self.prepend()
            self.row.write_text(self.row.read_text().replace('"test_other"', '"test_other_2"'))
            extra.write_text('main\n')
            self.git('add', 'extra.txt')

        def resolve():
            extra.write_text('lane\n')
            self.git('add', 'extra.txt')

        self.merge_main(main_change, resolve)
        _, output = self.invoke(**options)
        self.assertIn('changed_statements=2', output.splitlines())
        # The writer's row-only commit after the merge keeps the decision.
        self.head_sha = self.commit()
        _, output = self.invoke(**options)
        record, = json.loads(self.record_path().read_bytes())['rows']
        subject = {name: self.git('rev-parse', sha + ':subject.txt') for name, sha in
                   (('subject_blob_decided', decided), ('subject_blob_head', self.head_sha))}
        self.assertEqual({key: record[key] for key in ('decision_head', *subject)}, {'decision_head': decided, **subject})
        self.assertNotEqual(subject['subject_blob_decided'], subject['subject_blob_head'])
        for key, value in {'decision_head': decided, **subject}.items():
            self.assertIn(key + '=' + value, output.splitlines())
        # Without `head` and `tests`, the record names no decision head.
        self.setUp()
        options = self.freeze_adapt([self.setup_carry()])
        self.invoke(**options)
        self.head_sha = self.commit()
        self.invoke(**options)
        record, = json.loads(self.record_path().read_bytes())['rows']
        self.assertFalse({'decision_head', 'subject_blob_decided', 'subject_blob_head'} & record.keys())

    def test_adapt_decision_needs_a_re_freeze_unless_the_later_head_only_merged_the_base(self):
        def lane_edit(entry):
            self.subject.write_text(self.subject.read_text() + 'lane_line\n')
            self.head_sha = self.commit()

        def merge_outside_base(entry):
            base = self.base
            self.merge_main(self.prepend)
            self.base = base

        def hand_edit(entry):
            self.merge_main(self.prepend, lambda: self.subject.write_text(self.subject.read_text() + 'hand\n'))

        def octopus(entry):
            lane = self.git('branch', '--show-current')
            for name in ('side-a', 'side-b'):
                self.git('checkout', '-q', '-b', name, self.base)
                (self.root / (name + '.txt')).write_text(name + '\n')
                self.git('add', name + '.txt')
                self.git('commit', '-qm', name)
                self.git('checkout', '-q', lane)
            self.git('merge', '-q', '--no-ff', '-m', 'octopus', 'side-a', 'side-b')
            self.head_sha = self.git('rev-parse', 'HEAD')

        def conflict(entry):
            kept = self.subject.read_text()
            self.merge_main(lambda: self.subject.write_text(self.subject.read_text().replace('guard(x)', 'guard(z)')),
                            lambda: self.subject.write_text(kept))

        def second_copy(entry):
            self.merge_main(lambda: self.subject.write_text(self.subject.read_text() + entry['old']))

        def row_change(entry):
            self.merge_main(lambda: self.row.write_text(self.row.read_text().replace('"same guarantee"', '"new"')))

        def test_change(entry):
            self.merge_main(lambda: (self.root / 'other.txt').write_text('changed test\n'))

        for reason, scenario in (
                ('a commit after the decision head changes the subject', lane_edit),
                ('a merge after the decision head must merge a base commit', merge_outside_base),
                ('a merge after the decision head changes the subject beyond the clean merge', hand_edit),
                ('a merge after the decision head has a conflict in the subject', conflict),
                ('a commit after the decision head has more than two parents', octopus),
                ('head old count must equal expect', second_copy),
                ('the row changed since the decision head', row_change),
                ('a designated test file changed since the decision head', test_change)):
            with self.subTest(reason=reason):
                self.setUp()
                entry = self.setup_carry()
                options = self.carry(entry, self.head_sha)
                scenario(entry)
                self.invoke(2, reason, **options)
        # The decided head must sit on the head's own first-parent chain.
        self.setUp()
        entry = self.setup_carry()
        side = self.side_commit(self.prepend)
        self.invoke(2, 'decision head is not an ancestor of head', **self.carry(entry, side))
        self.git('branch', '-q', '-D', 'main-side')
        self.merge_main(self.prepend)
        self.invoke(2, 'decision head is not on the first-parent chain of head', **self.carry(entry, self.base))
        keys, invalid = 'adapt packet has unknown or missing keys', 'adapt packet holds an invalid value'
        for reason, top in ((keys, {'head': self.head_sha}), (keys, {'tests': ['other.txt']}),
                            (invalid, {'head': self.head_sha[:12], 'tests': ['other.txt']}),
                            (invalid, {'head': self.head_sha.upper(), 'tests': ['other.txt']}),
                            (invalid, {'head': self.head_sha, 'tests': []}),
                            (invalid, {'head': self.head_sha, 'tests': 'other.txt'}),
                            (invalid, {'head': self.head_sha, 'tests': ['../other.txt']}),
                            (invalid, {'head': self.head_sha, 'tests': ['/other.txt']}),
                            (invalid, {'head': self.head_sha, 'tests': ['other.txt', 'other.txt']})):
            with self.subTest(reason=reason, top=top):
                self.invoke(2, reason, **self.freeze_adapt([entry], top=top))


class HookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / 'state'
        self.row = self.root / 'tests/mutation/rows.toml'
        self.row.parent.mkdir(parents=True)
        self.row.write_text('synthetic')
        self.record = self.state / 'row-reanchor/agent-1.json'
        self.record.parent.mkdir(parents=True)
        self.fields = {'pr': 'https://github.com/example/repo/pull/1', 'agent_id': 'agent-1',
                       'row_file': str(self.row), 'row_id': 'target',
                       'expires_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 3600))}
        self.write_record()
        self.command = ('python3 -I ' + str(TOOL) + ' --row-file ' + str(self.row)
                        + ' --row-id target --subject subject.py --base main --head HEAD')

    def write_record(self):
        self.record.write_text(json.dumps(self.fields))
        self.record.chmod(0o600)

    def denied(self, command=None, agent_type='ship:writer--sol', tool='Bash', tin=None, state=None):
        payload = {'agent_type': agent_type, 'agent_id': 'agent-1', 'cwd': str(self.root),
                   'tool_name': tool, 'tool_input': tin if tin is not None else {'command': command or self.command}}
        output = io.StringIO()
        with patch.object(hook, 'STATE', state or self.state), contextlib.redirect_stdout(output):
            try:
                hook.pre(payload)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        result = output.getvalue()
        decision = json.loads(result)['hookSpecificOutput'] if result else {}
        self.reason = decision.get('permissionDecisionReason', '')
        return decision.get('permissionDecision') == 'deny'

    def test_exact_writer_form(self):
        self.assertFalse(self.denied(), self.reason)

    def test_writer_hook_loads_driver_record_from_another_working_directory(self):
        state_home = self.root / 'shared-state'
        self.record = state_home / 'ultraship' / 'row-reanchor' / 'agent-1.json'
        self.record.parent.mkdir(parents=True)
        self.write_record()
        writer_cwd = self.root / 'writer'
        writer_cwd.mkdir()
        hook_path = ROOT / 'plugins/ship/hooks/ultraship.py'

        def run_hook(command=self.command):
            payload = {'agent_type': 'ship:writer--sol', 'agent_id': 'agent-1', 'cwd': str(writer_cwd),
                       'tool_name': 'Bash', 'tool_input': {'command': command}}
            return subprocess.run([sys.executable, '-I', str(hook_path), 'pre'], cwd=writer_cwd,
                                  env={**os.environ, 'XDG_STATE_HOME': str(state_home)},
                                  input=json.dumps(payload), text=True, capture_output=True, check=True, timeout=10).stdout

        self.assertEqual(run_hook(), '')
        driver = (ROOT / 'plugins/ship/agents/driver.md').read_text(encoding='utf-8')
        block, fence, _ = driver.partition('\n```row-handoff\n')[2].partition('\n```\n')
        self.assertTrue(fence)
        commit_form = 'git -C <worktree> commit -m <message> -- <row file>'
        self.assertIn(f'`{commit_form}`', block)
        command = commit_form.replace('<worktree>', str(self.root)).replace('<message>', 'row')
        output = run_hook(command.replace('<row file>', str(self.row)))
        decision = json.loads(output)['hookSpecificOutput'] if output else {}
        self.assertNotEqual(decision.get('permissionDecision'), 'deny', decision.get('permissionDecisionReason'))

        self.record.unlink()
        denied = json.loads(run_hook())['hookSpecificOutput']
        self.assertEqual(denied['permissionDecision'], 'deny')
        self.assertIn('admission record', denied['permissionDecisionReason'])

    def test_exact_restoration_suffix(self):
        sha = 'a' * 40
        suffix = f' --restoration {sha}'
        self.assertFalse(self.denied(self.command + suffix), self.reason)
        self.assertFalse(self.denied(self.command.replace(' --head', suffix + ' --head')), self.reason)
        for command in (self.command + ' --restoration', self.command + suffix * 2,
                        self.command + f' --restoration "{sha}"', self.command + ' --restoration -' + sha):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('[--restoration <commit>]', self.reason)

    def test_exact_receipt_dir_suffix(self):
        receipts = str(self.root / 'receipts')
        suffix = ' --receipt-dir ' + receipts
        restoration = ' --restoration ' + 'a' * 40
        self.assertTrue(self.denied(self.command + suffix), self.reason)  # the record names no receipt directory
        self.assertIn('`receipt_dir` equals', self.reason)
        self.fields['receipt_dir'] = receipts
        self.write_record()
        for command in (self.command + suffix, self.command + restoration + suffix):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)
        for command in (self.command, self.command + restoration, self.command + suffix + '2',
                        self.command + ' --receipt-dir', self.command + suffix * 2,
                        self.command + ' --receipt-dir receipts', self.command + ' --receipt-dir /tmp/a/../b',
                        self.command + ' --receipt-dir "/tmp/a"',
                        self.command + ' --restoration --receipt-dir' + suffix):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('[--receipt-dir <abs>]', self.reason)

    def test_exact_pairs_suffix(self):
        pairs, digest = self.root / 'decisions/pairs.json', 'a' * 64
        pairs.parent.mkdir()
        suffix = f' --pairs {pairs} --pairs-sha256 {digest}'
        restoration, receipts = ' --restoration ' + 'b' * 40, str(self.root / 'receipts')
        self.assertTrue(self.denied(self.command + suffix), self.reason)  # the record names no pair file
        self.assertIn('`pairs` and `pairs_sha256` equal', self.reason)
        self.fields.update(pairs=str(pairs), pairs_sha256=digest)
        self.write_record()
        for command in (self.command + suffix, self.command + restoration + suffix):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)
        self.fields['receipt_dir'] = receipts
        self.write_record()
        self.assertFalse(self.denied(self.command + suffix + ' --receipt-dir ' + receipts), self.reason)
        self.assertFalse(self.denied(self.command + ' --receipt-dir ' + receipts + suffix), self.reason)
        del self.fields['receipt_dir']
        self.write_record()
        for command in (self.command, self.command + f' --pairs {pairs}', self.command + f' --pairs-sha256 {digest}',
                        self.command + suffix.replace(digest, 'b' * 64), self.command + suffix.replace(digest, 'A' * 64),
                        self.command + suffix.replace(str(pairs), str(pairs) + '2'), self.command + suffix * 2):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('[--pairs <abs> --pairs-sha256 <hex>]', self.reason)

    def test_pair_file_stays_outside_guarded_folders(self):
        digest, link, real = 'a' * 64, self.root / 'link', self.root / 'real'
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        for value in (str(self.row.parent / 'pairs.json'), str(self.root / 'tests/Mutation/pairs.json'),
                      str(self.state / 'pairs.json'), str(link / 'pairs.json'), str(self.root) + '/./pairs.json',
                      'pairs.json'):
            with self.subTest(value=value):
                self.fields.update(pairs=value, pairs_sha256=digest)
                self.write_record()
                self.assertTrue(self.denied(self.command + f' --pairs {value} --pairs-sha256 {digest}'), self.reason)
                self.assertIn('The pair file is a canonical absolute path outside', self.reason)
        self.fields['pairs'] = str(real / 'pairs.json')
        self.write_record()
        self.assertFalse(self.denied(self.command + f' --pairs {real}/pairs.json --pairs-sha256 {digest}'), self.reason)

    def test_exact_adapt_suffix(self):
        packet, digest = self.root / 'decisions/adapt.json', 'c' * 64
        packet.parent.mkdir()
        suffix, receipts = f' --adapt {packet} --adapt-sha256 {digest}', str(self.root / 'receipts')
        self.assertTrue(self.denied(self.command + suffix), self.reason)  # the record names no adapt packet
        self.assertIn('`adapt` and `adapt_sha256` equal', self.reason)
        self.fields.update(adapt=str(packet), adapt_sha256=digest)
        self.write_record()
        self.assertFalse(self.denied(self.command + suffix), self.reason)
        self.fields['receipt_dir'] = receipts
        self.write_record()
        self.assertFalse(self.denied(self.command + suffix + ' --receipt-dir ' + receipts), self.reason)
        del self.fields['receipt_dir']
        for fields, named in (({key: value for key, value in self.fields.items() if key != 'adapt'}, '`adapt`'),
                              ({key: value for key, value in self.fields.items() if key != 'adapt_sha256'}, '`adapt`'),
                              ({**self.fields, 'pairs': str(packet), 'pairs_sha256': digest}, '`pairs`')):
            with self.subTest(fields=sorted(fields)):
                self.record.write_text(json.dumps(fields))
                self.assertTrue(self.denied(self.command + suffix), self.reason)
                self.assertIn(named + ' and ', self.reason)
        self.write_record()
        for command in (self.command, self.command + suffix.replace(digest, 'd' * 64),
                        self.command + suffix.replace(str(packet), str(packet) + '2')):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('`adapt` and `adapt_sha256` equal', self.reason)
        for command in (self.command + suffix + f' --pairs {packet} --pairs-sha256 {digest}',
                        self.command + f' --pairs {packet} --pairs-sha256 {digest}' + suffix,
                        self.command + ' --restoration ' + 'b' * 40 + suffix, self.command + f' --adapt {packet}',
                        self.command + suffix.replace(digest, 'C' * 64), self.command + suffix * 2):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('[--adapt <abs> --adapt-sha256 <hex>]', self.reason)
        inside = str(self.row.parent / 'adapt.json')
        self.fields['adapt'] = inside
        self.write_record()
        self.assertTrue(self.denied(self.command + f' --adapt {inside} --adapt-sha256 {digest}'), self.reason)
        self.assertIn('The adapt packet is a canonical absolute path outside', self.reason)

    def test_receipt_dir_matches_the_record_and_stays_outside_guarded_folders(self):
        self.fields['receipt_dir'] = None
        self.write_record()
        self.assertTrue(self.denied(), self.reason)
        self.assertIn('`receipt_dir` equals', self.reason)
        link, real = self.root / 'link', self.root / 'real'
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        receipts = str(self.root / 'receipts')
        for value in (str(self.row.parent), str(self.row.parent / 'receipts'),
                      str(self.root / 'other/tests/mutation/receipts'), str(self.root / 'Tests/Mutation'),
                      str(self.state), str(self.state / 'receipts'),
                      '/' + receipts, receipts + '/', str(link / 'receipts'), str(self.root) + '/./receipts',
                      'receipts', receipts + '/../receipts'):
            with self.subTest(value=value):
                self.fields['receipt_dir'] = value
                self.write_record()
                self.assertTrue(self.denied(self.command + ' --receipt-dir ' + value), self.reason)
                self.assertIn('The receipt directory is a canonical absolute path outside', self.reason)
        # A row file named `mutation` has an unprotected folder; the row-folder rule covers it.
        row = self.root / 'flat/tests/mutation'
        row.parent.mkdir(parents=True)
        row.write_text('synthetic')
        command = self.command.replace(str(self.row), str(row))
        for value, denied in ((str(row.parent / 'receipts'), True), (str(self.root / 'flat/receipts'), False)):
            with self.subTest(value=value):
                self.fields.update(row_file=str(row), receipt_dir=value)
                self.write_record()
                self.assertEqual(self.denied(command + ' --receipt-dir ' + value), denied, self.reason)

    def receipt_denied(self, value, **options):
        self.fields['receipt_dir'] = value
        self.write_record()
        denied = self.denied(self.command + ' --receipt-dir ' + value, **options)
        if denied:
            self.assertIn('The receipt directory is a canonical absolute path outside', self.reason)
        return denied

    def test_receipt_dir_with_a_link_at_any_existing_part_is_denied(self):
        loop, link, real = self.root / 'loop', self.root / 'link', self.root / 'real'
        loop.symlink_to('loop')
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        (real / 'made').mkdir()
        for value in (str(loop), str(loop / 'receipts'), str(link), str(link / 'made'),
                      str(self.root / 'missing/receipts')):
            with self.subTest(value=value):
                self.assertTrue(self.receipt_denied(value), self.reason)
        for value in (str(real / 'made'), str(real / 'new')):  # an existing directory, and a final part to create
            with self.subTest(value=value):
                self.assertFalse(self.receipt_denied(value), self.reason)

    def test_receipt_dir_state_folder_containment(self):
        state_link, root_link, upper = self.root / 'state-link', self.root / 'root-link', self.root / 'STATE'
        state_link.symlink_to(self.state, target_is_directory=True)
        root_link.symlink_to('/', target_is_directory=True)
        upper.mkdir(exist_ok=True)
        # The state root named through a link still closes the real folder.
        self.assertTrue(self.receipt_denied(str(self.state / 'receipts'), state=state_link), self.reason)
        # The comparison folds case, so a folder that differs from the state root only by case is closed too.
        self.assertTrue(self.receipt_denied(str(upper / 'out')), self.reason)
        # A sibling that shares the name prefix is outside the state root.
        self.assertFalse(self.receipt_denied(str(self.root / 'state-other')), self.reason)
        # A state root that resolves to `/` closes every path.
        with patch.object(hook, 'row_record', return_value=(self.fields, '')):
            for value in (str(self.root / 'receipts'), '/receipts'):
                with self.subTest(value=value):
                    self.assertTrue(self.receipt_denied(value, state=root_link), self.reason)

    def test_record_conditions(self):
        for condition in ('missing', 'wrong_id', 'wrong_file', 'expired', 'group_write', 'future', 'link', 'array'):
            with self.subTest(condition=condition):
                if self.record.is_symlink():
                    self.record.unlink()
                self.write_record()
                if condition == 'missing':
                    self.record.unlink()
                elif condition == 'group_write':
                    self.record.chmod(0o620)
                elif condition == 'link':
                    actual = self.root / 'record.json'
                    actual.write_text(self.record.read_text())
                    self.record.unlink()
                    self.record.symlink_to(actual)
                elif condition == 'array':
                    self.record.write_text('[]')
                else:
                    fields = dict(self.fields)
                    if condition == 'wrong_id':
                        fields['row_id'] = 'other'
                    elif condition == 'wrong_file':
                        fields['row_file'] = str(self.row.parent / 'other.toml')
                    else:
                        fields['expires_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(
                            time.time() + (5 * 3600 if condition == 'future' else -1)))
                    self.record.write_text(json.dumps(fields))
                self.assertTrue(self.denied(), self.reason)
                self.assertIn('admission record', self.reason)
                self.assertIn('must exist and meet this condition', self.reason)

    def test_exact_command_boundary(self):
        for command in (
            self.command.replace(str(TOOL), '/another/row_reanchor.py'),
            self.command.replace(str(TOOL), 'row_reanchor.py'),
            self.command.replace(str(self.row), 'tests/mutation/rows.toml'),
            self.command.replace(' -I ', ' '), self.command + ' --extra x',
            self.command + ' && true', self.command + ' | cat', 'X=1 ' + self.command,
            self.command.replace('target', '"target"'),
            self.command + '\n', self.command.replace('--row-id target', '--row-id other'),
        ):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), self.reason)
                self.assertIn('Row re-anchor gate', self.reason)

    def test_disguised_options_and_tool_copies_trigger_gate(self):
        self.record.unlink()
        for command in (self.command.replace('--row-file', '--"row-file"'),
                        self.command.replace('--row-file', r'--row\-file'),
                        self.command.replace(str(TOOL), '/another/copied.py'),
                        self.command.replace(str(TOOL), '/another/copied.py')
                        .replace('--row-file', '--"row-file"').replace('--row-id', '--"row-id"'),
                        self.command.replace(str(TOOL), '/another/copied.py')
                        .replace('--row-file', r'--\row-file').replace('--row-id', r'--\row-id'),
                        'python3 -I /another/copied.py --row-id target'):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))
                self.assertIn('Row re-anchor gate', self.reason)

    def test_other_callers(self):
        for caller in ('ship:reviewer--sol', 'ship:driver--sol', ''):
            with self.subTest(caller=caller):
                self.assertTrue(self.denied(agent_type=caller))

    def test_unrelated_commands_keep_their_decision(self):
        for command in ('git add -- plugins/ship/skills/ship/scripts/row_reanchor.py',
                        'python3 -m unittest discover -s scripts -p test_row_reanchor.py'):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_record_custody(self):
        for tool, tin in (
            ('Write', {'file_path': str(self.record), 'content': '{}'}),
            ('Edit', {'file_path': str(self.record), 'old_string': 'x', 'new_string': 'y'}),
            ('NotebookEdit', {'notebook_path': str(self.record)}),
            ('Bash', {'command': 'cat /x/ultraship/row-reanchor/agent-1.json'}),
        ):
            with self.subTest(tool=tool):
                self.assertTrue(self.denied(tool=tool, tin=tin))
                self.assertIn('Only the driver and the main session', self.reason)


class RowConflictHookTests(unittest.TestCase):
    """The complete `ultraship.py pre` hook on Claude Code PreToolUse payloads for the row conflict commands."""

    def setUp(self):
        self.root = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        self.repo = self.root / 'repo'
        self.row = self.repo / 'tests/mutation/rows.toml'
        self.row.parent.mkdir(parents=True)
        self.row.write_text('synthetic')
        tool = 'python3 -I ' + str(ROOT / 'plugins/ship/skills/ship/scripts/row_conflict.py')
        self.tool = tool
        self.list = f'{tool} list {self.row}'
        self.apply = f'{tool} apply {self.row} {"a" * 64} --hunk 1=both --hunk 2=ours'
        self.exact = 'Row conflict gate: a command that names row_conflict must be one literal invocation'

    def decision(self, command, agent_type):
        payload = {'session_id': 'session-1', 'transcript_path': str(self.root / 'session-1.jsonl'),
                   'cwd': str(self.repo), 'permission_mode': 'default', 'hook_event_name': 'PreToolUse',
                   'tool_name': 'Bash', 'tool_input': {'command': command, 'description': 'Resolve row conflicts'},
                   'tool_use_id': 'toolu_1'}
        if agent_type is not None:
            payload.update(agent_id='agent-1', agent_type=agent_type)
        done = subprocess.run([sys.executable, '-I', str(ROOT / 'plugins/ship/hooks/ultraship.py'), 'pre'],
                              input=json.dumps(payload), text=True, capture_output=True, check=True, timeout=20,
                              env={**os.environ, 'XDG_STATE_HOME': str(self.root / 'state')}, cwd=self.repo)
        output = json.loads(done.stdout)['hookSpecificOutput'] if done.stdout else {}
        return output.get('permissionDecision') == 'deny', output.get('permissionDecisionReason', '')

    def assert_admitted(self, command, agent_type):
        denied, reason = self.decision(command, agent_type)
        self.assertFalse(denied, reason)

    def assert_refused(self, command, agent_type, text):
        denied, reason = self.decision(command, agent_type)
        self.assertTrue(denied)
        self.assertIn(text, reason)

    def test_writer_runs_list_and_apply(self):
        for command in (self.list, self.apply, f'{self.list} {self.row.with_name("other.toml")}',
                        self.apply.replace(' --hunk 1=both --hunk 2=ours', ''),
                        self.apply.replace('1=both', '12=theirs')):
            with self.subTest(command=command):
                self.assert_admitted(command, 'ship:writer--sol')

    def test_driver_and_main_session_run_list_only(self):
        for caller in ('ship:driver--sol', 'ship:driver', '', None):
            with self.subTest(caller=caller):
                self.assert_admitted(self.list, caller)
                self.assert_refused(self.apply, caller, 'runs only in a ship writer seat')

    def test_other_roles_are_refused_for_both_steps(self):
        for caller in ('ship:reviewer--sol', 'ship:planner--opus', 'ship:triage--sol', 'ship:verifier--opus',
                       'ship:researcher--luna', 'writer--sol', 'other:writer--sol', 'ship:writer', 'ship:driverx'):
            for command in (self.list, self.apply):
                with self.subTest(caller=caller, command=command.split()[3]):
                    self.assert_refused(command, caller, 'Reviewers, planners, triage, verifiers, researchers')

    def test_every_role_needs_the_exact_form(self):
        tool = str(ROOT / 'plugins/ship/skills/ship/scripts/row_conflict.py')
        for command in (self.apply.replace(' -I ', ' '), self.apply.replace(tool, '/copy/row_conflict.py'),
                        self.apply + ' && true', self.apply + '\n', 'X=1 ' + self.apply,
                        self.apply.replace('1=both', '1="both"'), self.apply.replace('1=both', '1=mine'),
                        self.apply.replace(str(self.row), 'tests/mutation/rows.toml'),
                        self.apply.replace(str(self.row), str(self.root / 'repo/rows.toml')),
                        self.apply.replace(str(self.row), str(self.repo / 'tests/../tests/mutation/rows.toml')),
                        self.apply.replace('a' * 64, 'a' * 63), self.list.replace(' list ', ' "list" '),
                        self.list.replace(' list ', '  list '), self.list.replace('list', 'LIST'),
                        f'{self.apply} {self.row.with_name("other.toml")} {"b" * 64}'):
            for caller in ('ship:writer--sol', 'ship:driver--sol', None, 'ship:reviewer--sol'):
                with self.subTest(command=command, caller=caller):
                    self.assert_refused(command, caller, self.exact)

    def test_a_built_step_or_a_wrapper_is_refused(self):
        rest = self.apply.removeprefix(self.tool + ' apply ')
        for command in (f'S=apply; {self.tool} $S {rest}', f'S=apply; {self.tool} "$S" {rest}',
                        f'{self.tool} $(printf apply) {rest}', f"sh -c '{self.apply}'", f'bash -c "{self.apply}"',
                        f"sh -c '{self.list}'", f'eval "{self.apply}"',
                        self.apply.replace('row_conflict', "row_con''flict")):
            for caller in ('ship:writer--sol', 'ship:driver--sol'):
                with self.subTest(command=command, caller=caller):
                    self.assert_refused(command, caller, self.exact)

    def test_commands_that_name_the_resolver_file_are_refused(self):
        for command in ('git add -- plugins/ship/skills/ship/scripts/row_conflict.py scripts/test_row_conflict.py',
                        'python3 -m unittest discover -s scripts -p test_row_conflict.py',
                        'grep -n apply plugins/ship/skills/ship/scripts/row_conflict.py'):
            for caller in ('ship:writer--sol', 'ship:reviewer--sol', None):
                with self.subTest(command=command, caller=caller):
                    self.assert_refused(command, caller, self.exact)

    def test_commands_that_name_the_folder_keep_their_decision(self):
        for command in ('git add -- plugins/ship/skills/ship/scripts scripts',
                        "python3 -m unittest discover -s scripts -p 'test_*.py'"):
            for caller in ('ship:writer--sol', 'ship:reviewer--sol', None):
                with self.subTest(command=command, caller=caller):
                    self.assert_admitted(command, caller)


if __name__ == '__main__':
    unittest.main()

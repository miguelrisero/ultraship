"""Retirement appends preserve existing bytes and refuse invalid records."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship'
SCRIPT = SHIP / 'skills/ship/scripts/retire-rows.py'
spec = importlib.util.spec_from_file_location('retire_rows_hook', SHIP / 'hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)


class RetireRowsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(os.path.realpath(temp.name))
        self.path = self.directory / 'tests/mutation/x.toml'
        self.path.parent.mkdir(parents=True)
        self.old = b'title = "existing"'
        self.path.write_bytes(self.old)
        self.rows = [{'id': 'R1', 'reason': 'removed "guard"\\\n\t\x7f',
                      'replacement': 'café "guard"\\\n\t\x7f'},
                     {'id': 'R2', 'reason': 'removed other behavior', 'replacement': 'R4'}]
        self.record = {'row_file': str(self.path), 'rows': self.rows}
        self.record_path = self.directory / 'record.json'

    def run_script(self, record=None):
        self.record_path.write_text(json.dumps(self.record if record is None else record),
                                    encoding='utf-8')
        return subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.record_path)],
                              capture_output=True, text=True)

    def test_appends_round_trip_records_and_preserves_existing_bytes(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        content = self.path.read_bytes()
        self.assertTrue(content.startswith(self.old + b'\n[[retired]]\n'))
        self.assertTrue(content.endswith(b'\nid = "R2"\nreason = "removed other behavior"\nreplacement = "R4"\n'))
        self.assertEqual(tomllib.loads(content.decode()),
                         {'title': 'existing', 'retired': self.rows})
        self.assertEqual(result.stdout,
                         f'appended 2 [[retired]] tables to {self.path}: R1, R2\n')
        self.assertEqual(result.stderr, '')

    @unittest.skipIf(os.geteuid() == 0, 'root bypasses file read permissions')
    def test_write_only_row_file_succeeds(self):
        self.path.chmod(0o200)
        try:
            result = self.run_script()
        finally:
            self.path.chmod(0o600)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(tomllib.loads(self.path.read_text())['retired'], self.rows)

    def test_invalid_records_refuse_without_writing(self):
        outside = self.directory / 'outside.toml'
        outside.write_bytes(self.old)
        link = self.path.with_name('link.toml')
        link.symlink_to(self.path)
        parent_link = self.path.parent / 'linked'
        parent_link.symlink_to(self.path.parent, target_is_directory=True)
        records = [
            {'row_file': str(self.path.parent) + '/../../outside.toml', 'rows': self.rows},
            {'row_file': str(parent_link / self.path.name), 'rows': self.rows},
            {'row_file': 'tests/mutation/x.toml', 'rows': self.rows},
            {'row_file': str(outside), 'rows': self.rows},
            {'row_file': str(self.path.with_name('missing.toml')), 'rows': self.rows},
            {'row_file': str(link), 'rows': self.rows},
            {'row_file': str(self.path), 'rows': [self.rows[0], self.rows[0]]},
            {'row_file': str(self.path), 'rows': [{**self.rows[0], 'reason': ''}]},
            {**self.record, 'extra': True},
            {'rows': self.rows},
            {'row_file': 1, 'rows': self.rows},
            {**self.record, 'rows': []},
            {**self.record, 'rows': {}},
            {**self.record, 'rows': [{**self.rows[0], 'id': ''}]},
            {**self.record, 'rows': [{**self.rows[0], 'reason': 1}]},
            {**self.record, 'rows': [{**self.rows[0], 'extra': True}]},
        ]
        for record in records:
            with self.subTest(record=record):
                result = self.run_script(record)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith('REFUSE '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(self.path.read_bytes(), self.old)
                self.assertEqual(outside.read_bytes(), self.old)
        self.assertFalse(self.path.with_name('missing.toml').exists())

    def test_missing_empty_or_identical_replacement_refuses_without_writing(self):
        for row in ({'id': 'R1', 'reason': 'removed'}, {**self.rows[0], 'replacement': ''},
                    {**self.rows[0], 'replacement': 'R1'}):
            with self.subTest(row=row):
                result = self.run_script({**self.record, 'rows': [self.rows[1], row]})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('replacement', result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(self.path.read_bytes(), self.old)

    def freeze(self, name, data, mode=0o444):
        path = self.directory / name
        path.write_bytes(data)
        path.chmod(mode)
        return {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}

    def freeze_decision(self, name, entries, mode=0o444, checkout=None):
        content = {'checkout': str(checkout or self.directory), 'retire_without_replacement': entries}
        return self.freeze(name, json.dumps(content).encode(), mode)

    def test_frozen_decision_retires_listed_row_without_replacement(self):
        decision = self.freeze_decision('decision.json', [{'rows_file': 'tests/mutation/x.toml', 'id': 'R3'}])
        rows = [self.rows[1], {'id': 'R3', 'reason': 'deleted the guarded code'}]
        result = self.run_script({**self.record, 'rows': rows, 'decision': decision})
        self.assertEqual(result.returncode, 0, result.stderr)
        content = self.path.read_bytes()
        self.assertTrue(content.endswith(b'\n[[retired]]\nid = "R3"\nreason = "deleted the guarded code"\n'))
        self.assertEqual(tomllib.loads(content.decode())['retired'], rows)

    def test_unlisted_or_unverified_decision_refuses_row_without_replacement(self):
        entry = {'rows_file': 'tests/mutation/x.toml', 'id': 'R3'}
        listed = self.freeze_decision('listed.json', [entry])
        inside = self.path.parent / 'inside.json'
        inside.write_bytes(Path(listed['path']).read_bytes())
        inside.chmod(0o444)
        link = self.directory / 'link.json'
        link.symlink_to(listed['path'])
        linked = self.freeze_decision('linked.json', [entry])
        hardlink = self.directory / 'hardlink.json'
        os.link(linked['path'], hardlink)
        unlisted = 'needs a replacement'
        shape = 'retire_without_replacement entries'
        cases = [
            (self.freeze_decision('other-row.json', [{**entry, 'id': 'R4'}]), unlisted),
            (self.freeze_decision('other-file.json', [{**entry, 'rows_file': 'tests/mutation/y.toml'}]), unlisted),
            (self.freeze_decision('outer.json', [entry], checkout=self.directory.parent), unlisted),
            (self.freeze_decision('bare.json', [{**entry, 'rows_file': 'x.toml'}], checkout=self.path.parent), unlisted),
            (self.freeze_decision('writable.json', [entry], mode=0o644), 'frozen read-only'),
            (self.freeze_decision('extra.json', [{**entry, 'replacement': 'R4'}]), shape),
            (self.freeze_decision('number.json', [{**entry, 'id': 3}]), shape),
            (self.freeze('object.json', json.dumps({'checkout': str(self.directory),
                                                    'retire_without_replacement': {}}).encode()), shape),
            (self.freeze_decision('relative.json', [entry], checkout='repo'), 'checkout'),
            (self.freeze('list.json', b'[]'), 'checkout'),
            (self.freeze('large.json', b' ' * (64 * 1024) + b'{}'), 'exceeds 64 KiB'),
            (self.freeze('deep.json', b'[' * 30000 + b']' * 30000), 'recursion'),
            ({**listed, 'sha256': '0' * 64}, 'sha256 does not match'),
            ({**listed, 'extra': 'x'}, 'exactly path and sha256'),
            ({**listed, 'path': 1}, 'exactly path and sha256'),
            ({'path': str(inside), 'sha256': listed['sha256']}, 'outside tests/mutation'),
            ({**listed, 'path': str(link)}, 'canonical single-link'),
            ({**linked, 'path': str(hardlink)}, 'canonical single-link'),
        ]
        row = {'id': 'R3', 'reason': 'deleted the guarded code'}
        for decision, message in cases:
            with self.subTest(decision=decision):
                result = self.run_script({**self.record, 'rows': [row], 'decision': decision})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith('REFUSE '), result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(self.path.read_bytes(), self.old)

    def test_linked_or_protected_records_refuse_without_writing(self):
        protected = self.path.with_name('record.json')
        protected.write_text(json.dumps(self.record), encoding='utf-8')
        symlink = self.directory / 'symlink.json'
        symlink.symlink_to(protected)
        hardlink = self.directory / 'hardlink.json'
        os.link(protected, hardlink)
        single = self.path.with_name('single.json')
        single.write_bytes(protected.read_bytes())
        paths = (self.path, protected, symlink, hardlink, single)
        before = {path: path.read_bytes() for path in paths}
        for record_path in (symlink, hardlink, single):
            with self.subTest(record_path=record_path):
                result = subprocess.run(
                    [sys.executable, '-I', str(SCRIPT), str(record_path)],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertTrue(result.stderr.startswith('REFUSE '), result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual({path: path.read_bytes() for path in paths}, before)

    def test_unreadable_or_invalid_json_refuses_without_writing(self):
        for content in (None, '{', '[]'):
            with self.subTest(content=content):
                if content is not None:
                    self.record_path.write_text(content)
                result = subprocess.run(
                    [sys.executable, '-I', str(SCRIPT), str(self.record_path)],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stderr.startswith('REFUSE '), result.stderr)
                self.assertEqual(self.path.read_bytes(), self.old)

    def test_wrong_argument_count_prints_usage(self):
        for args in ([], ['one', 'two']):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, '-I', str(SCRIPT), *args],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, 'usage: retire-rows.py <record-file>\n')
                self.assertEqual(self.path.read_bytes(), self.old)

    def test_writer_hook_admits_record_file_command(self):
        output = io.StringIO()
        payload = {'agent_type': 'ship:writer--sol', 'tool_name': 'Bash',
                   'tool_input': {'command': 'python3 -I "/abs/plugin/skills/ship/scripts/'
                                 'retire-rows.py" /abs/scratch/record.json'}}
        with contextlib.redirect_stdout(output):
            try:
                ultraship.pre(payload)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        result = json.loads(output.getvalue())['hookSpecificOutput'] if output.getvalue() else {}
        self.assertNotEqual(result.get('permissionDecision'), 'deny',
                            result.get('permissionDecisionReason', ''))


if __name__ == '__main__':
    unittest.main()

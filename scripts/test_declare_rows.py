"""Declarations append only pending [[hand_run]] tables to the base row file, and print IDs only."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship'
SCRIPT = SHIP / 'skills/ship/scripts/declare-rows.py'
spec = importlib.util.spec_from_file_location('declare_rows_hook', SHIP / 'hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)
SENTINEL = 'PRIVATE_SENTINEL_5d1e'
BASE = (f'[project]\nname = "{SENTINEL}"\n\n[[row]]\nid = "10"\nclaim = "{SENTINEL} row"\nfile = "app.py"\n'
        f'old = "{SENTINEL}_OLD"\nnew = "{SENTINEL}_NEW"\ntest = "test_guard"\n'
        f'\n[[hand_run]]\nid = "11"\nclaim = "{SENTINEL} hand"\nfile = "app.py"\nmutant = "{SENTINEL} drop"\n'
        f'verdict = "pass"\nevidence = "{SENTINEL} log"\nreason = "{SENTINEL} manual"\ntested_head = "{"0" * 40}"\n'
        f'record = "{SENTINEL} record"\n'
        f'\n[[retired]]\nid = "12"\nreason = "{SENTINEL} gone"\nreplacement = "10"\n')


def hand_run(row_id='13', verdict='pending', claim=f'{SENTINEL} guard claim', drop=(), extra=''):
    fields = {'id': row_id, 'claim': claim, 'file': 'app.py', 'mutant': f'{SENTINEL} flip the guard',
              'verdict': verdict, 'evidence': f'{SENTINEL} not run yet', 'reason': f'{SENTINEL} needs a device'}
    return '\n[[hand_run]]\n' + ''.join(f'{key} = "{value}"\n' for key, value in fields.items()
                                        if key not in drop) + extra


class DeclareRowsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.row = self.root / 'rows.toml'
        self.git('init', '-q')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=t',
                                        '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false', *args],
                                       stderr=subprocess.PIPE, env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull,
                                                                    'GIT_CONFIG_NOSYSTEM': '1'}).decode().strip()

    def declare(self, head, base=BASE):
        self.row.write_text(base)
        self.git('add', 'rows.toml')
        self.git('commit', '--allow-empty', '-qm', 'base')
        self.row.write_text(head)
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.row), self.git('rev-parse', 'HEAD')],
                                capture_output=True, text=True)
        self.assertNotIn(SENTINEL, result.stdout + result.stderr)
        self.assertEqual(self.row.read_text(), head)
        return result

    def assert_refused(self, head, reason, base=BASE):
        result = self.declare(head, base)
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertEqual(result.stderr, f'REFUSE {reason}\n')

    def test_pending_append_passes(self):
        result = self.declare(BASE + hand_run() + hand_run('14'))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout, f'declared 2 pending [[hand_run]] tables in {self.row}: 13, 14\n')

    def test_changed_existing_row_byte_is_refused(self):
        self.assert_refused(BASE.replace('test_guard', 'test_guarD') + hand_run(),
                            'the base bytes changed; a declaration only appends after them')

    def test_appended_row_table_is_refused(self):
        self.assert_refused(BASE + hand_run() + '\n[[row]]\nid = "15"\nclaim = "x"\n',
                            'the appended text must hold only [[hand_run]] tables')

    def test_non_pending_verdict_is_refused(self):
        self.assert_refused(BASE + hand_run(verdict='pass'), 'hand_run 13: verdict must be "pending"')

    def test_empty_description_is_refused(self):
        self.assert_refused(BASE + hand_run(claim=''), 'hand_run 13: claim must be a nonempty string')

    def test_missing_mutant_is_refused(self):
        self.assert_refused(BASE + hand_run(drop=('mutant',)), 'hand_run 13: mutant must be a nonempty string')

    def test_measured_field_on_pending_is_refused(self):
        for extra in (f'tested_head = "{"0" * 40}"\n', f'record = "{SENTINEL}"\n'):
            with self.subTest(extra=extra.split(' ')[0]):
                self.assert_refused(BASE + hand_run(extra=extra),
                                    'hand_run 13: tested_head and record belong only to a measured result')

    def test_id_collision_is_refused(self):
        for row_id in ('10', '11', '12'):
            with self.subTest(row_id=row_id):
                self.assert_refused(BASE + hand_run(row_id),
                                    f'hand_run {row_id}: the id is already a [[row]], [[hand_run]] or [[retired]] id')
        self.assert_refused(BASE + hand_run() + hand_run(),
                            'hand_run 13: the id is already a [[row]], [[hand_run]] or [[retired]] id')

    def test_middle_insertion_is_refused(self):
        middle = BASE.index('\n[[retired]]')
        self.assert_refused(BASE[:middle] + hand_run() + BASE[middle:],
                            'the base bytes changed; a declaration only appends after them')

    def test_base_without_trailing_newline(self):
        base = BASE.rstrip('\n')
        result = self.declare(base + hand_run(), base)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout, f'declared 1 pending [[hand_run]] tables in {self.row}: 13\n')
        # Without the boundary newline the first appended line joins the base's last line.
        self.assert_refused(base + hand_run().lstrip('\n'),
                            'the row file or the appended text is not valid UTF-8 TOML', base)

    def test_writer_hook_admits_the_command(self):
        output = io.StringIO()
        payload = {'agent_type': 'ship:writer--sol', 'tool_name': 'Bash',
                   'tool_input': {'command': 'python3 -I /abs/plugin/skills/ship/scripts/declare-rows.py '
                                             '/abs/repo/tests/mutation/rows.toml ' + '0' * 40}}
        with contextlib.redirect_stdout(output):
            try:
                ultraship.pre(payload)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        result = json.loads(output.getvalue())['hookSpecificOutput'] if output.getvalue() else {}
        self.assertNotEqual(result.get('permissionDecision'), 'deny', result.get('permissionDecisionReason', ''))


if __name__ == '__main__':
    unittest.main()

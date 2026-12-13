"""push_window.py voids a push word when a commit main gained since the word touches a migration file, an Alembic
configuration or a PR file, or when main's Alembic heads change.

Each test builds real local repositories: a seed repository that owns main, a bare origin, and a lane clone on a
feature branch. Main advances when the bare origin fetches the seed's main, so no test needs a network.
"""
import ast
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import warnings

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'plugins/ship/skills/ship/scripts/push_window.py'
spec = importlib.util.spec_from_file_location('push_window', SCRIPT)
push_window = importlib.util.module_from_spec(spec)
spec.loader.exec_module(push_window)

SHA = 'a' * 40
# The patricia-monorepo layout: the ini sits in backend/api and its script location names migrations/postgresql.
INI = 'backend/api/alembic.ini'
VERSIONS = 'backend/api/migrations/postgresql/versions'
ALEMBIC_INI = '''\
[alembic]
script_location = %(here)s/migrations/postgresql
path_separator = os

[loggers]
keys = root
'''


def migration(revision, down):
    return (f'"""{revision}"""\nfrom typing import Sequence, Union\n\nfrom alembic import op\n\n'
            f'revision: str = {revision!r}\ndown_revision: Union[str, Sequence[str], None] = {down!r}\n'
            'branch_labels = None\ndepends_on = None\n\n\ndef upgrade() -> None:\n    pass\n')


class PushWindowTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='push-window-')
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        home = self.tmp / 'home'
        home.mkdir()
        self.env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(home), 'LC_ALL': 'C',
                    'TMPDIR': str(self.tmp), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                    'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
                    'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}
        self.seed = self.tmp / 'seed'
        self.git(self.tmp, 'init', '-q', '-b', 'main', str(self.seed))
        self.commit(self.seed, {INI: ALEMBIC_INI, f'{VERSIONS}/0001_base.py': migration('0001', None),
                                f'{VERSIONS}/0002_users.py': migration('0002', '0001'),
                                'app/models.py': 'MODELS = 1\n', 'README.md': 'readme\n'})
        self.origin = self.tmp / 'origin.git'
        self.git(self.tmp, 'clone', '-q', '--bare', str(self.seed), str(self.origin))
        self.lane = self.tmp / 'lane'
        self.git(self.tmp, 'clone', '-q', str(self.origin), str(self.lane))
        self.git(self.lane, 'switch', '-q', '-c', 'feature')
        self.commit(self.lane, {'app/models.py': 'MODELS = 2\n', 'app/feature.py': 'FEATURE = 1\n'})
        self.record_file = self.tmp / 'run' / 'push-window.json'
        self.record_file.parent.mkdir()

    def git(self, folder, *args):
        result = subprocess.run(['git', '-C', str(folder), *args], env=self.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, repository, files, remove=(), move=None):
        for name, content in files.items():
            path = repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        for name in remove:
            self.git(repository, 'rm', '-q', '-r', name)
        if move:
            self.git(repository, 'mv', *move)
        self.git(repository, 'add', '-A')
        self.git(repository, 'commit', '-q', '-m', 'change')
        return self.git(repository, 'rev-parse', 'HEAD')

    def advance_main(self, files=None, remove=(), move=None):
        """Commit on the seed's main and let the bare origin fetch it; return the new main SHA."""
        sha = self.commit(self.seed, files or {}, remove, move)
        self.publish_main()
        return sha

    def publish_main(self):
        """Let the bare origin fetch the seed's main as it is."""
        self.git(self.origin, 'fetch', '-q', str(self.seed), '+refs/heads/main:refs/heads/main')

    def main_sha(self):
        return self.git(self.origin, 'rev-parse', 'refs/heads/main')

    def run_window(self, command, worktree=None, record_file=None, env=None, cwd=None):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), command, str(worktree or self.lane),
                               str(record_file or self.record_file)], env=env or self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=300, check=False, cwd=cwd)

    def recorded(self):
        result = self.run_window('record')
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.main_sha()

    def test_record_writes_a_private_record(self):
        old = self.main_sha()
        result = self.run_window('record')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f'push window: recorded main {old}, Alembic heads 0002 and 2 PR files in '
                                        f'{self.record_file}\n')
        self.assertEqual(stat.S_IMODE(self.record_file.stat().st_mode), 0o600)
        saved = json.loads(self.record_file.read_text())
        self.assertEqual(saved['worktree'], os.path.realpath(self.lane))
        self.assertEqual(saved['head'], self.git(self.lane, 'rev-parse', 'HEAD'))
        self.assertEqual(saved['main'], old)
        self.assertEqual(saved['alembic_heads'], ['0002'])
        self.assertEqual(saved['pr_files'], ['app/feature.py', 'app/models.py'])
        self.assertRegex(saved['recorded_at'], r'\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z')

    def test_unchanged_main_passes(self):
        old = self.recorded()
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, f'push window: main unchanged at {old}\n', ''))

    def test_new_migration_head_voids_the_word(self):
        old = self.recorded()
        new = self.advance_main({f'{VERSIONS}/0003_orders.py': migration('0003', '0002')})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed migration files since the word: {VERSIONS}/0003_orders.py '
            f'(main {old}..{new})',
            f"push word void: main's Alembic heads changed from 0002 to 0003 (main {old}..{new})"])

    def test_pr_file_change_on_main_voids_the_word(self):
        old = self.recorded()
        new = self.advance_main({'app/models.py': 'MODELS = 3\n'})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_both_reasons_print_two_lines(self):
        old = self.recorded()
        new = self.advance_main({f'{VERSIONS}/0003_orders.py': migration('0003', '0002'),
                                 'app/models.py': 'MODELS = 3\n', 'app/feature.py': 'FEATURE = 0\n'})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed migration files since the word: {VERSIONS}/0003_orders.py '
            f'(main {old}..{new})',
            f"push word void: main's Alembic heads changed from 0002 to 0003 (main {old}..{new})",
            f'push word void: main changed PR files since the word: app/feature.py, app/models.py '
            f'(main {old}..{new})'])

    def test_unrelated_main_move_passes(self):
        old = self.recorded()
        new = self.advance_main({'README.md': 'new readme\n', 'docs/guide.md': 'guide\n'})
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, f'push window: main moved {old}..{new}; no Alembic head or PR file change\n', ''))

    def test_branches_and_a_tuple_merge_migration_give_the_right_heads(self):
        self.advance_main({f'{VERSIONS}/0003_a.py': migration('0003a', '0002'),
                           f'{VERSIONS}/0003_b.py': migration('0003b', '0002')})
        old = self.recorded()
        self.assertEqual(json.loads(self.record_file.read_text())['alembic_heads'], ['0003a', '0003b'])
        new = self.advance_main({f'{VERSIONS}/0004_merge.py': migration('0004', ('0003a', '0003b'))})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed migration files since the word: {VERSIONS}/0004_merge.py '
            f'(main {old}..{new})',
            f"push word void: main's Alembic heads changed from 0003a,0003b to 0004 (main {old}..{new})"])

    def test_existing_record_file_is_refused(self):
        self.record_file.write_text('keep\n')
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertEqual(result.stderr, f'push window: record file exists: {self.record_file}\n')
        self.assertEqual(self.record_file.read_text(), 'keep\n')

    def test_unparseable_migration_exits_2_and_names_the_path(self):
        sha = self.advance_main({f'{VERSIONS}/0003_broken.py': "revision = '0003'\ndown_revision = (\n"})
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertTrue(result.stderr.startswith(
            f'push window: unparseable migration {VERSIONS}/0003_broken.py at {sha}: '), result.stderr)
        self.assertFalse(self.record_file.exists())

    def test_unparseable_migration_at_check_exits_2(self):
        self.recorded()
        sha = self.advance_main({f'{VERSIONS}/0003_dynamic.py': "revision = make_id()\ndown_revision = '0002'\n"})
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertEqual(result.stderr, f'push window: unparseable migration {VERSIONS}/0003_dynamic.py at {sha}: '
                                        'revision is not a literal\n')

    def test_no_alembic_config_exits_2(self):
        sha = self.advance_main(remove=[INI])
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: no Alembic config at {sha}\n'))
        self.assertFalse(self.record_file.exists())

    def test_zero_migration_files_at_record_exits_2(self):
        sha = self.advance_main({f'{VERSIONS}/README': 'no migrations\n'},
                                remove=[f'{VERSIONS}/0001_base.py', f'{VERSIONS}/0002_users.py'])
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: zero migration files for {INI} [alembic] script_location at {sha}\n'))
        self.assertFalse(self.record_file.exists())

    def test_zero_migration_files_after_main_empties_the_folder_exits_2(self):
        self.recorded()
        sha = self.advance_main(remove=[VERSIONS])
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: zero migration files for {INI} [alembic] script_location at {sha}\n'))

    def test_zero_migration_files_after_main_moves_the_folder_exits_2(self):
        self.recorded()
        sha = self.advance_main(move=['backend/api/migrations', 'backend/api/schema'])
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: zero migration files for {INI} [alembic] script_location at {sha}\n'))

    def test_record_from_another_worktree_exits_2(self):
        self.recorded()
        other = self.tmp / 'other'
        self.git(self.tmp, 'clone', '-q', str(self.origin), str(other))
        result = self.run_window('check', worktree=other)
        self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertEqual(result.stderr, f'push window: record {self.record_file} belongs to worktree '
                                        f'{os.path.realpath(self.lane)}\n')

    def test_unreadable_record_exits_2(self):
        for content in ('not json\n', '{"version": 1}\n'):
            with self.subTest(content=content):
                self.record_file.write_text(content)
                result = self.run_window('check')
                self.assertEqual((result.returncode, result.stdout), (2, ''))
                self.assertTrue(result.stderr.startswith(f'push window: unreadable record {self.record_file}: '),
                                result.stderr)
        self.record_file.unlink()
        result = self.run_window('check')
        self.assertEqual(result.returncode, 2)
        self.assertIn('unreadable record', result.stderr)

    def test_usage_errors_exit_2(self):
        for args in ([], ['record', str(self.lane)], ['push', str(self.lane), str(self.record_file)],
                     ['check', '', str(self.record_file)]):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env=self.env,
                                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (2, '', 'usage: push_window.py record|check <worktree> <record-file>\n'))

    def test_migration_added_then_removed_on_main_voids_the_word(self):
        old = self.recorded()
        self.advance_main({f'{VERSIONS}/0003_orders.py': migration('0003', '0002')})
        new = self.advance_main(remove=[f'{VERSIONS}/0003_orders.py'])
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed migration files since the word: {VERSIONS}/0003_orders.py '
            f'(main {old}..{new})'])

    def test_pr_file_changed_then_restored_on_main_voids_the_word(self):
        old = self.recorded()
        self.advance_main({'app/models.py': 'MODELS = 3\n'})
        new = self.advance_main({'app/models.py': 'MODELS = 1\n'})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_recorded_pr_file_the_lane_dropped_still_voids_the_word(self):
        old = self.recorded()
        new = self.advance_main({'app/models.py': 'MODELS = 3\n'})
        self.commit(self.lane, {'app/models.py': 'MODELS = 1\n'})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_second_alembic_config_reusing_the_head_id_voids_the_word(self):
        old = self.recorded()
        new = self.advance_main({'other/alembic.ini': '[alembic]\nscript_location = %(here)s/migrations\n',
                                 'other/migrations/versions/0001_other.py': migration('0002', None)})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'push word void: main changed migration files since the word: other/migrations/versions/0001_other.py '
            f'(main {old}..{new})',
            'push word void: main changed Alembic configuration since the word: other/alembic.ini '
            f'(main {old}..{new})'])

    def test_heads_line_names_the_configuration_when_there_are_several(self):
        self.advance_main({'other/alembic.ini': '[alembic]\nscript_location = %(here)s/migrations\n',
                           'other/migrations/versions/0001_other.py': migration('a1', None)})
        old = self.recorded()
        new = self.advance_main({'other/migrations/versions/0002_other.py': migration('a2', 'a1')})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'push word void: main changed migration files since the word: other/migrations/versions/0002_other.py '
            f'(main {old}..{new})',
            f"push word void: main's Alembic heads changed in other/alembic.ini [alembic] from a1 to a2 "
            f'(main {old}..{new})'])

    def test_invalid_script_location_with_version_locations_exits_2(self):
        sha = self.advance_main({INI: '[alembic]\nscript_location = %(missing)s/migrations/postgresql\n'
                                      'version_locations = %(here)s/migrations/postgresql/versions\n'})
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: cannot parse {INI} at {sha}: InterpolationMissingOptionError\n'))
        self.assertFalse(self.record_file.exists())

    def test_unparseable_config_prints_no_config_text(self):
        # The parser quotes the line without a section header, and the space in the URL ends its redaction.
        self.recorded()
        sha = self.advance_main({INI: 'sqlalchemy.url = postgresql://db.example/my db?password=SYNTHETIC_SECRET\n'
                                      + ALEMBIC_INI})
        fresh = self.tmp / 'run' / 'fresh.json'
        for command, record_file in (('check', self.record_file), ('record', fresh)):
            with self.subTest(command=command):
                result = self.run_window(command, record_file=record_file)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (2, '', f'push window: cannot parse {INI} at {sha}: MissingSectionHeaderError at '
                                         'line 1\n'))
                self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
        self.assertFalse(fresh.exists())

    def test_unparseable_migration_prints_no_migration_text(self):
        self.recorded()
        sha = self.advance_main({f'{VERSIONS}/0003_broken.py': "revision = '0003'\ndown_revision = '0002'\n"
                                 "URL = 'postgresql://db.example/my db?password=SYNTHETIC_SECRET\n"})
        fresh = self.tmp / 'run' / 'fresh.json'
        for command, record_file in (('check', self.record_file), ('record', fresh)):
            with self.subTest(command=command):
                result = self.run_window(command, record_file=record_file)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (2, '', f'push window: unparseable migration {VERSIONS}/0003_broken.py at {sha}: '
                                         'SyntaxError at line 3\n'))
                self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
        self.assertFalse(fresh.exists())

    def test_parser_warning_prints_no_migration_text(self):
        # The invalid escape `\I` makes the parser warn, and Python's warning printer quotes the source line when the
        # migration's path resolves from the current folder. The migration still parses.
        old = self.recorded()
        name = f'{VERSIONS}/0003_connection.py'
        content = migration('0003', '0002') + 'DB = "Server=host\\INSTANCE;Password=SYNTHETIC_SECRET"\n'
        new = self.advance_main({name: content})
        (self.lane / name).write_text(content)
        fresh = self.tmp / 'run' / 'fresh.json'
        void = (f'push word void: main changed migration files since the word: {name} (main {old}..{new})\n'
                f"push word void: main's Alembic heads changed from 0002 to 0003 (main {old}..{new})\n")
        recorded = f'push window: recorded main {new}, Alembic heads 0003 and 2 PR files in {fresh}\n'
        for command, record_file, outcome in (('check', self.record_file, (1, void, '')),
                                              ('record', fresh, (0, recorded, ''))):
            with self.subTest(command=command):
                result = self.run_window(command, record_file=record_file, cwd=self.lane)
                self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
                self.assertNotIn('Warning', result.stdout + result.stderr)
                self.assertEqual((result.returncode, result.stdout, result.stderr), outcome)

    def test_rewritten_main_without_the_recorded_main_voids_the_word(self):
        self.advance_main({'docs/a.md': 'a\n'})
        old = self.recorded()
        self.git(self.seed, 'reset', '-q', '--hard', 'HEAD~1')
        new = self.advance_main({'docs/b.md': 'b\n'})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f"push word void: main's history does not contain the recorded main {old} (main {old}..{new})"])

    def test_main_moved_onto_a_merge_off_the_recorded_main_voids_the_word(self):
        base = self.main_sha()
        self.advance_main({'docs/a.md': 'a\n'})
        old = self.recorded()
        # Main changes a PR file and restores it; a branch from before the recorded main merges that history as its
        # second parent, and main fast-forwards to the merge.
        self.commit(self.seed, {'app/models.py': 'MODELS = 3\n'})
        restored = self.commit(self.seed, {'app/models.py': 'MODELS = 1\n'})
        self.git(self.seed, 'switch', '-q', '-c', 'side', base)
        side = self.commit(self.seed, {'docs/side.md': 'side\n'})
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-edit', 'main')
        self.git(self.seed, 'switch', '-q', 'main')
        self.git(self.seed, 'merge', '-q', '--ff-only', 'side')
        self.publish_main()
        new = self.main_sha()
        self.assertEqual(self.git(self.seed, 'rev-parse', f'{new}^1', f'{new}^2').split(), [side, restored])
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_foxtrot_merge_from_the_recorded_main_voids_the_word(self):
        old = self.recorded()
        # A branch from the recorded main merges main's later history as its second parent: main changes a PR file
        # and restores it. Main fast-forwards to the merge, so the recorded main stays on its first-parent chain.
        self.git(self.seed, 'switch', '-q', '-c', 'side', old)
        side = self.commit(self.seed, {'docs/side.md': 'side\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        self.commit(self.seed, {'app/models.py': 'MODELS = 3\n'})
        restored = self.commit(self.seed, {'app/models.py': 'MODELS = 1\n'})
        self.git(self.seed, 'switch', '-q', 'side')
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-edit', 'main')
        self.git(self.seed, 'switch', '-q', 'main')
        self.git(self.seed, 'merge', '-q', '--ff-only', 'side')
        self.publish_main()
        new = self.main_sha()
        self.assertEqual(self.git(self.seed, 'rev-parse', f'{new}^1', f'{new}^2').split(), [side, restored])
        self.assertEqual(self.git(self.seed, 'rev-parse', f'{side}^1'), old)
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_migration_revision_edited_then_restored_voids_the_word(self):
        old = self.recorded()
        self.advance_main({f'{VERSIONS}/0002_users.py': migration('0003', '0001')})
        new = self.advance_main({f'{VERSIONS}/0002_users.py': migration('0002', '0001')})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed migration files since the word: {VERSIONS}/0002_users.py '
            f'(main {old}..{new})'])

    def test_side_branch_commit_from_before_the_word_merged_after_it_voids_the_word(self):
        self.git(self.seed, 'switch', '-q', '-c', 'side')
        self.commit(self.seed, {'app/models.py': 'MODELS = 3\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        self.advance_main({'docs/a.md': 'a\n'})
        old = self.recorded()
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-edit', 'side')
        self.publish_main()
        new = self.main_sha()
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_unrelated_merge_passes(self):
        self.advance_main({'docs/guide.md': 'one\ntwo\nthree\nfour\nfive\n'})
        self.git(self.seed, 'switch', '-q', '-c', 'side')
        self.commit(self.seed, {'docs/guide.md': 'ONE\ntwo\nthree\nfour\nfive\n', 'docs/side.md': 'side\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        old = self.recorded()
        self.commit(self.seed, {'docs/guide.md': 'one\ntwo\nthree\nfour\nFIVE\n', 'README.md': 'new readme\n'})
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-edit', 'side')
        self.publish_main()
        new = self.main_sha()
        self.assertEqual(self.git(self.seed, 'show', f'{new}:docs/guide.md'), 'ONE\ntwo\nthree\nfour\nFIVE')
        result = self.run_window('check')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, f'push window: main moved {old}..{new}; no Alembic head or PR file change\n', ''))

    def test_merge_that_takes_a_pr_file_from_before_the_word_voids_the_word(self):
        # A branch keeps the PR file from before main's last change to it, and main's merge takes the branch's file.
        # The merge matches one parent and no commit since the word changes the file, but main's file differs.
        self.git(self.seed, 'switch', '-q', '-c', 'side')
        self.commit(self.seed, {'docs/side.md': 'side\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        self.advance_main({'app/models.py': 'MODELS = 3\n'})
        old = self.recorded()
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-commit', 'side')
        self.git(self.seed, 'checkout', 'side', '--', 'app/models.py')
        self.git(self.seed, 'commit', '-q', '-m', 'merge side')
        self.publish_main()
        new = self.main_sha()
        self.assertEqual(self.git(self.seed, 'show', f'{new}:app/models.py'), 'MODELS = 1')
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_two_merges_that_take_a_pr_file_from_each_parent_void_the_word(self):
        # Before the word, main merges a branch that changes the PR file and keeps main's file.
        self.git(self.seed, 'switch', '-q', '-c', 'side')
        self.commit(self.seed, {'app/models.py': 'MODELS = 3\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        self.git(self.seed, 'merge', '-q', '--no-ff', '--no-commit', 'side')
        self.git(self.seed, 'checkout', 'main', '--', 'app/models.py')
        self.git(self.seed, 'commit', '-q', '-m', 'merge side')
        self.publish_main()
        old = self.recorded()
        # After the word, one merge takes the branch's file and the next merge takes the recorded file back. Each merge
        # matches one parent, no commit since the word changes the file, and main's file matches the recorded file.
        self.git(self.seed, 'switch', '-q', '-c', 'second', 'side')
        self.commit(self.seed, {'docs/second.md': 'second\n'})
        self.git(self.seed, 'switch', '-q', '-c', 'third', old)
        self.commit(self.seed, {'docs/third.md': 'third\n'})
        self.git(self.seed, 'switch', '-q', 'main')
        for branch in ('second', 'third'):
            self.git(self.seed, 'merge', '-q', '--no-ff', '--no-commit', branch)
            self.git(self.seed, 'checkout', branch, '--', 'app/models.py')
            self.git(self.seed, 'commit', '-q', '-m', f'merge {branch}')
        self.publish_main()
        new = self.main_sha()
        self.assertEqual(self.git(self.seed, 'show', f'{new}^1:app/models.py'), 'MODELS = 3')
        self.assertEqual(self.git(self.seed, 'show', f'{new}:app/models.py'), 'MODELS = 1')
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: app/models.py (main {old}..{new})'])

    def test_ignored_submodules_config_still_lists_a_submodule_pr_file(self):
        # The lane's Git config hides submodule changes, and the feature branch and main each commit a different
        # revision of the same submodule.
        self.git(self.lane, 'config', 'diff.ignoreSubmodules', 'all')
        self.git(self.lane, 'update-index', '--add', '--cacheinfo', f'160000,{"1" * 40},vendor/lib')
        self.git(self.lane, 'commit', '-q', '-m', 'feature submodule')
        old = self.recorded()
        self.assertEqual(json.loads(self.record_file.read_text())['pr_files'],
                         ['app/feature.py', 'app/models.py', 'vendor/lib'])
        self.git(self.seed, 'update-index', '--add', '--cacheinfo', f'160000,{"2" * 40},vendor/lib')
        self.git(self.seed, 'commit', '-q', '-m', 'main submodule')
        self.publish_main()
        new = self.main_sha()
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'push word void: main changed PR files since the word: vendor/lib (main {old}..{new})'])

    def test_alembic_section_added_then_removed_on_main_voids_the_word(self):
        old = self.recorded()
        self.advance_main({INI: ALEMBIC_INI + '\n[second]\nscript_location = %(here)s/migrations/postgresql\n'})
        new = self.advance_main({INI: ALEMBIC_INI})
        result = self.run_window('check')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'push word void: main changed Alembic configuration since the word: {INI} (main {old}..{new})'])

    def test_script_location_that_is_a_file_exits_2(self):
        sha = self.advance_main({INI: '[alembic]\nscript_location = %(here)s/env.txt\n'
                                      'version_locations = %(here)s/migrations/postgresql/versions\n',
                                 'backend/api/env.txt': 'not a folder\n'})
        result = self.run_window('record')
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (2, '', f'push window: {INI} [alembic] script_location is not a directory at {sha}\n'))
        self.assertFalse(self.record_file.exists())

    def assert_folder_refusal_prints_no_config_value(self, ini, reason):
        """Main gains the ini after the word; check and a new record each exit 2 with the reason and no value."""
        self.recorded()
        sha = self.advance_main({INI: ini})
        fresh = self.tmp / 'run' / 'fresh.json'
        for command, record_file in (('check', self.record_file), ('record', fresh)):
            with self.subTest(command=command):
                result = self.run_window(command, record_file=record_file)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (2, '', f'push window: {reason} at {sha}\n'))
                self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
        self.assertFalse(fresh.exists())

    def test_indented_credential_under_script_location_prints_no_value(self):
        # The indented line continues the script location, so its version folder holds zero migration files.
        self.assert_folder_refusal_prints_no_config_value(
            '[alembic]\nscript_location = migrations\n    password = SYNTHETIC_SECRET\n',
            f'zero migration files for {INI} [alembic] script_location')

    def test_indented_credential_under_script_location_with_version_locations_prints_no_value(self):
        # The version folder holds the migrations, and the continued script location is not a folder in the tree.
        self.assert_folder_refusal_prints_no_config_value(
            '[alembic]\nscript_location = migrations\n    password = SYNTHETIC_SECRET\n'
            'version_locations = %(here)s/migrations/postgresql/versions\n',
            f'{INI} [alembic] script_location is not a directory')

    def test_indented_credential_under_version_locations_prints_no_value(self):
        # The indented line continues the version locations, and `os` splits them only on the OS path separator.
        self.assert_folder_refusal_prints_no_config_value(
            '[alembic]\nscript_location = %(here)s/migrations/postgresql\n'
            'version_locations = %(here)s/migrations/postgresql/versions\n    password = SYNTHETIC_SECRET\n'
            'path_separator = os\n',
            f'zero migration files for {INI} [alembic] version_locations')

    def test_record_write_failure_exits_2_and_leaves_no_file(self):
        # The script reconfigures its streams, so they are text wrappers over bytes.
        stdout, stderr = (io.TextIOWrapper(io.BytesIO(), encoding='utf-8') for _ in range(2))
        full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(push_window.os, 'fsync', side_effect=full) as fsync, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = push_window.main(['record', str(self.lane), str(self.record_file)])
        stdout.flush()
        stderr.flush()
        self.assertEqual(fsync.call_count, 1)
        self.assertEqual((code, stdout.buffer.getvalue().decode(), stderr.buffer.getvalue().decode()),
                         (2, '', f'push window: cannot write record {self.record_file}: {os.strerror(errno.ENOSPC)}\n'))
        self.assertFalse(os.path.lexists(self.record_file))

    def test_entry_point_prints_no_python_warning(self):
        def warn(worktree, path):
            warnings.warn('SYNTHETIC_SECRET', UserWarning)
            return 0

        for command in ('record', 'check'):
            with self.subTest(command=command):
                stdout, stderr = (io.TextIOWrapper(io.BytesIO(), encoding='utf-8') for _ in range(2))
                with warnings.catch_warnings(), mock.patch.object(push_window, command, side_effect=warn), \
                        contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    warnings.simplefilter('always')
                    code = push_window.main([command, str(self.lane), str(self.record_file)])
                stdout.flush()
                stderr.flush()
                self.assertEqual((code, stdout.buffer.getvalue().decode(), stderr.buffer.getvalue().decode()),
                                 (0, '', ''))

    def test_fetch_reads_only_origin_main_without_tags_or_submodules(self):
        real = shutil.which('git', path=self.env['PATH'])
        self.assertIsNotNone(real)
        bin_folder = self.tmp / 'bin'
        bin_folder.mkdir()
        log = self.tmp / 'git-argv.log'
        fake = bin_folder / 'git'
        fake.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\" >> \"$GIT_ARGV_LOG\"\nprintf '\\n' >> \"$GIT_ARGV_LOG\"\n"
                        f'exec {shlex.quote(real)} "$@"\n')
        fake.chmod(0o755)
        env = dict(self.env, PATH=f'{bin_folder}{os.pathsep}{self.env["PATH"]}', GIT_ARGV_LOG=str(log))
        self.assertEqual(self.run_window('record', env=env).returncode, 0)
        self.advance_main({'README.md': 'new readme\n'})
        self.assertEqual(self.run_window('check', env=env).returncode, 0)
        calls = [line.split('\0')[:-1] for line in log.read_text().splitlines()]
        fetch = ['-C', os.path.realpath(self.lane), '--no-replace-objects', '-c', 'submodule.recurse=false', 'fetch',
                 '--quiet', '--no-tags', '--no-auto-gc', '--no-recurse-submodules', 'origin',
                 '+refs/heads/main:refs/remotes/origin/main']
        self.assertEqual([argv for argv in calls if 'fetch' in argv], [fetch, fetch])

    def test_git_error_text_prints_no_url(self):
        real = shutil.which('git', path=self.env['PATH'])
        self.assertIsNotNone(real)
        self.recorded()
        bin_folder = self.tmp / 'bin'
        bin_folder.mkdir()
        fake = bin_folder / 'git'
        env = dict(self.env, PATH=f'{bin_folder}{os.pathsep}{self.env["PATH"]}')
        # Each fetch fails with a URL that carries a synthetic credential, on its stdout and its stderr.
        errors = (
            "fatal: unable to access 'https://example.invalid/repo.git?token=SYNTHETIC_SECRET': Could not resolve "
            'host: example.invalid',
            "fatal: unable to access 'https://example.invalid/my repo.git?token=SYNTHETIC_SECRET': URL rejected",
            "fatal: Authentication failed for 'https://x-access-token:SYNTHETIC_SECRET@example.invalid/repo.git/'",
            "fatal: 'deploy@example.invalid:SYNTHETIC_SECRET/repo.git' does not appear to be a git repository")
        for number, error in enumerate(errors):
            fake.write_text('#!/bin/sh\nfor arg in "$@"; do\n  if [ "$arg" = fetch ]; then\n'
                            f'    printf "%s\\n" {shlex.quote(error)}\n'
                            f'    printf "%s\\n" {shlex.quote(error)} >&2\n    exit 128\n  fi\ndone\n'
                            f'exec {shlex.quote(real)} "$@"\n')
            fake.chmod(0o755)
            fresh = self.tmp / 'run' / f'fresh-{number}.json'
            for command, record_file in (('check', self.record_file), ('record', fresh)):
                with self.subTest(error=error, command=command):
                    result = self.run_window(command, record_file=record_file, env=env)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (2, '', 'push window: git fetch failed (exit 128)\n'))
                    self.assertNotIn('SYNTHETIC_SECRET', result.stdout + result.stderr)
            self.assertFalse(fresh.exists())


class AlembicConfigTest(unittest.TestCase):
    def folders(self, body, ini=INI):
        sections = push_window.version_folders(ini, ('[alembic]\n' + body).encode(), SHA)
        return [folder for section in sections.values() for folder in section.folders]

    def refusal(self, body, ini=INI):
        with self.assertRaises(push_window.Refusal) as caught:
            self.folders(body, ini)
        return str(caught.exception)

    def test_script_location_gives_its_versions_folder(self):
        self.assertEqual(self.folders('script_location = %(here)s/migrations/postgresql\n'), [(VERSIONS, False)])
        self.assertEqual(self.folders('script_location = migrations/postgresql\n'), [(VERSIONS, False)])
        self.assertEqual(self.folders('script_location = alembic\n', ini='alembic.ini'), [('alembic/versions', False)])

    def test_version_locations_split_on_the_configured_separator(self):
        locations = {'space': 'a b', 'newline': 'a\n  b', 'os': 'a' + os.pathsep + 'b', ':': 'a:b', ';': 'a;b',
                     ',': 'a,b'}
        for separator, value in locations.items():
            with self.subTest(separator=separator):
                body = f'script_location = alembic\nversion_locations = {value}\npath_separator = {separator}\n'
                self.assertEqual(self.folders(body, ini='alembic.ini'), [('a', False), ('b', False)])
        legacy = 'script_location = alembic\nversion_locations = %(here)s/a, %(here)s/b c\n'
        self.assertEqual(self.folders(legacy, ini='alembic.ini'), [('a', False), ('b', False), ('c', False)])
        older = 'script_location = alembic\nversion_locations = a;b\nversion_path_separator = ;\n'
        self.assertEqual(self.folders(older, ini='alembic.ini'), [('a', False), ('b', False)])

    def test_recursive_version_locations(self):
        body = 'script_location = alembic\nrecursive_version_locations = true\n'
        self.assertEqual(self.folders(body, ini='alembic.ini'), [('alembic/versions', True)])
        self.assertTrue(push_window.in_folder('alembic/versions/2026/0001.py', 'alembic/versions', True))
        self.assertFalse(push_window.in_folder('alembic/versions/2026/0001.py', 'alembic/versions', False))
        self.assertFalse(push_window.in_folder('alembic/versions/__pycache__/0001.py', 'alembic/versions', True))

    def test_unusable_configs_are_refused(self):
        outside = 'script_location names a folder outside the repository'
        cases = {'script_location = alembic\nversion_locations = a b\npath_separator = pipe\n':
                 'path_separator names an unknown separator',
                 'script_location = myapp:migrations\n': 'script_location names a package resource',
                 'script_location = %(here)s/../../../outside\n': outside,
                 'script_location = /srv/app/migrations\n': outside,
                 'script_location = %(missing)s/migrations\n': 'InterpolationMissingOptionError',
                 'version_locations = a\n': 'no script_location',
                 'script_location\n': 'ParsingError at line 2'}
        for body, reason in cases.items():
            with self.subTest(body=body):
                self.assertEqual(self.refusal(body), f'cannot parse {INI} at {SHA}: {reason}')

    def test_config_refusals_print_no_config_text(self):
        cases = {b'sqlalchemy.url = postgresql://db.example/my db?password=SYNTHETIC_SECRET\n[alembic]\n'
                 b'script_location = alembic\n': 'MissingSectionHeaderError at line 1',
                 b'[alembic]\nscript_location = alembic\nSYNTHETIC_SECRET\npassword SYNTHETIC_SECRET\n':
                 'ParsingError at lines 3, 4',
                 b'[alembic]\nscript_location = alembic\nscript_location = SYNTHETIC_SECRET\n':
                 'DuplicateOptionError at line 3',
                 b'[alembic]\nscript_location = %SYNTHETIC_SECRET\n': 'InterpolationSyntaxError',
                 b'[alembic]\nscript_location = \xffSYNTHETIC_SECRET\n': 'UnicodeDecodeError',
                 b'[alembic]\nscript_location = alembic\nversion_locations = a:SYNTHETIC_SECRET\n':
                 'version_locations names a package resource',
                 b'[alembic]\nscript_location = alembic\nversion_locations = /SYNTHETIC_SECRET\n':
                 'version_locations names a folder outside the repository',
                 b'[alembic]\nscript_location = alembic\nversion_locations = a\npath_separator = SYNTHETIC_SECRET\n':
                 'path_separator names an unknown separator',
                 b'[SYNTHETIC_SECRET]\nscript_location = alembic\nversion_locations = ,\n':
                 'version_locations names no folder'}
        for content, reason in cases.items():
            with self.subTest(content=content):
                with self.assertRaises(push_window.Refusal) as caught:
                    push_window.version_folders(INI, content, SHA)
                self.assertEqual(str(caught.exception), f'cannot parse {INI} at {SHA}: {reason}')


class MigrationEntryTest(unittest.TestCase):
    def entry(self, source):
        return push_window.migration_entry('versions/x.py', source.encode(), SHA)

    def test_down_revision_forms(self):
        self.assertEqual(self.entry("revision = 'b'\ndown_revision = 'a'\n"), ('b', ('a',)))
        self.assertEqual(self.entry("revision = 'a'\ndown_revision = None\n"), ('a', ()))
        self.assertEqual(self.entry("revision = 'm'\ndown_revision = ('a', 'b')\n"), ('m', ('a', 'b')))
        self.assertEqual(self.entry("revision: str = 'm'\ndown_revision: list = ['a', 'b']\n"), ('m', ('a', 'b')))

    def test_unusable_migrations_are_refused(self):
        cases = {"revision = 'b'\n": 'no module-level down_revision',
                 "down_revision = 'a'\n": 'no module-level revision',
                 "revision = 'b'\ndown_revision = 3\n": 'down_revision is not a string',
                 "revision = ('b',)\ndown_revision = 'a'\n": 'revision is not a string',
                 "revision = 'b'\ndown_revision = PARENT\n": 'down_revision is not a literal',
                 "def f(:\n": 'SyntaxError at line 1',
                 "revision = 'b'\x00\n": 'SyntaxError'}
        for source, reason in cases.items():
            with self.subTest(source=source):
                with self.assertRaises(push_window.Refusal) as caught:
                    self.entry(source)
                message = str(caught.exception)
                self.assertTrue(message.startswith(f'unparseable migration versions/x.py at {SHA}: '), message)
                self.assertIn(reason, message)

    def test_migration_refusals_print_no_migration_text(self):
        # The unknown encoding error quotes the coding line, and Python gives it line 0.
        cases = {b"# -*- coding: SYNTHETIC_SECRET -*-\nrevision = 'b'\n": 'SyntaxError',
                 b"revision = 'b'\ndown_revision = 'a'\nURL = 'SYNTHETIC_SECRET\n": 'SyntaxError at line 3',
                 b"revision = '\xffSYNTHETIC_SECRET'\n": 'SyntaxError at line 1'}
        for content, reason in cases.items():
            with self.subTest(content=content):
                with self.assertRaises(push_window.Refusal) as caught:
                    push_window.migration_entry('versions/x.py', content, SHA)
                self.assertEqual(str(caught.exception), f'unparseable migration versions/x.py at {SHA}: {reason}')

    def test_parser_warnings_stay_inside_a_direct_call(self):
        content = b"revision = 'b'\ndown_revision = 'a'\nDB = \"Server=host\\INSTANCE;Password=SYNTHETIC_SECRET\"\n"
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            ast.parse(content, filename='versions/x.py')
        self.assertEqual([warning.category for warning in caught], [SyntaxWarning])
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('error')
            self.assertEqual(push_window.migration_entry('versions/x.py', content, SHA), ('b', ('a',)))
        self.assertEqual(caught, [])

    def test_heads_ignore_init_and_lock_files(self):
        for name in ('__init__.py', '.#0001.py', 'notes.txt', 'module.pyc'):
            self.assertIsNone(push_window.MIGRATION_NAME.fullmatch(name), name)
        self.assertIsNotNone(push_window.MIGRATION_NAME.fullmatch('0001_base.py'))


if __name__ == '__main__':
    unittest.main()

"""PR-body mutation claims must name rows committed at the head."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'plugins/ship/skills/ship/scripts/claim_rows.py'
ROWS = 'backend/api/tests/mutation/guards.toml'
OTHER = 'backend/api/tests/mutation/other.toml'
FIXTURE = 'backend/api/tests/fixtures/rows.toml'
# Rows-file TOML values and body claim text that no output line may carry.
SECRET_VALUES = ('SYNTHETIC_OLD_TEXT', 'SYNTHETIC_NEW_TEXT', 'synthetic guard claim', 'test_synthetic_guard',
                 'refuses bad input', 'flip the guard')
HEADER = '| claim | claim state | mutant edit | verdict | proof | survivor resolution |'
HAND_RUN = '\n[[hand_run]]\nid = "11"\nclaim = "synthetic guard claim"\nverdict = "pending"\n'
RETIRED = '\n[[retired]]\nid = "9"\nreason = "removed"\nreplacement = "10"\n'


def row_table(row_id):
    return (f'\n[[row]]\nid = "{row_id}"\nclaim = "synthetic guard claim"\nfile = "backend/api/app.py"\n'
            'old = "SYNTHETIC_OLD_TEXT"\nnew = "SYNTHETIC_NEW_TEXT"\ntest = "test_synthetic_guard"\n')


def table(*claims, row_column=True):
    header = HEADER + (' row |' if row_column else '')
    divider = '|---' * (7 if row_column else 6) + '|'
    return '\n'.join([header, divider, *claims]) + '\n'


def claim(state, cell=None, verdict='pending', resolution='—'):
    return (f'| refuses bad input \\| synthetic | {state} | flip the guard | {verdict} | R10 | {resolution} |'
            + ('' if cell is None else f' {cell} |'))


class ClaimRowsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.repo = self.root / 'repo'
        self.git('init', '-q', str(self.repo))
        for path, text in ((ROWS, row_table('10') + HAND_RUN + RETIRED), (OTHER, row_table('20')),
                           (FIXTURE, row_table('10'))):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        self.git('-C', str(self.repo), 'add', '.')
        self.git('-C', str(self.repo), 'commit', '-qm', 'fixture')
        self.head = self.git('-C', str(self.repo), 'rev-parse', 'HEAD')
        self.git('-C', str(self.repo), 'update-ref', 'refs/remotes/origin/main', self.head)

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                        '-c', 'commit.gpgsign=false', *args], stderr=subprocess.PIPE,
                                       env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull,
                                            'GIT_CONFIG_NOSYSTEM': '1'}).decode().strip()

    def run_script(self, *bodies, head=None):
        files = []
        for number, body in enumerate(bodies, 1):
            files += ['--body-file', str(self.root / f'body{number}.md')]
            Path(files[-1]).write_text(body)
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), '--worktree', str(self.repo),
                                 '--head', head or self.head, *files], capture_output=True, text=True)
        for value in SECRET_VALUES:
            self.assertNotIn(value, result.stdout + result.stderr)
        return result

    def assert_passes(self, body, summary):
        result = self.run_script(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], f'{summary} head={self.head}')
        return result

    def assert_refused(self, body, *reasons):
        result = self.run_script(body)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn('claims=', result.stdout)
        lines = [line for line in result.stdout.splitlines() if line.startswith('refused: ')]
        self.assertEqual(len(lines), len(reasons), result.stdout)
        for line, reason in zip(lines, reasons):
            self.assertIn(reason, line)
        return result

    def start_merge(self, main_rows):
        def git(*args):
            return self.git('-C', str(self.repo), *args)

        path = self.repo / ROWS
        base = path.read_text()

        def commit(rows, message):
            path.write_text(base + rows)
            git('commit', '-qam', message)
            self.head = git('rev-parse', 'HEAD')

        git('branch', '-M', 'main')
        git('checkout', '-qb', 'lane')
        commit(row_table('A'), 'lane adds A')
        git('checkout', '-q', 'main')
        commit(main_rows, 'main adds a row')
        git('update-ref', 'refs/remotes/origin/main', self.head)
        git('checkout', '-q', 'lane')
        git('merge', '--no-commit', '-s', 'ours', 'main')
        return commit

    def assert_missing_main_row(self, row_id, bases=None):
        if bases is None:
            bases = [self.git('-C', str(self.repo), 'rev-parse', 'main')]
        prefixes = ','.join(base[:12] for base in bases)
        result = self.assert_refused('', f'{ROWS}#{row_id}')
        self.assertEqual(result.stdout, f'refused: {ROWS}#{row_id} from the main merge base {prefixes} is missing at the head\n')

    def test_merge_accepts_row_in_another_file(self):
        commit = self.start_merge(row_table('B'))
        other = self.repo / OTHER
        other.write_text(other.read_text() + row_table('B'))
        commit(row_table('A'), 'move B to another rows file')
        self.assert_passes('', 'claims=0 rows=0 legacy=0')

    def test_merge_refuses_dropped_hand_run_from_main(self):
        commit = self.start_merge('\n[[hand_run]]\nid = "B"\n')
        commit(row_table('A'), 'drop hand_run B')
        self.assert_missing_main_row('B')

    def test_merge_keeps_both_parents_rows_at_the_head(self):
        commit = self.start_merge(row_table('B'))
        commit(row_table('A') + row_table('B'), 'keep both rows')
        self.assert_passes('', 'claims=0 rows=0 legacy=0')
        commit(row_table('A'), 'drop B')
        self.assert_missing_main_row('B')
        commit(row_table('B'), 'restore B and drop A')
        self.assert_passes('', 'claims=0 rows=0 legacy=0')
        commit(row_table('A') + '\n[[retired]]\nid = "B"\n', 'retire B')
        self.assert_passes('', 'claims=0 rows=0 legacy=0')

    def test_rows_main_deleted_before_a_later_main_merge_pass(self):
        commit = self.start_merge(row_table('B'))
        commit(row_table('A') + row_table('B'), 'merge main into lane')
        self.git('-C', str(self.repo), 'checkout', '-q', 'main')
        commit('', 'main deletes B')
        self.git('-C', str(self.repo), 'update-ref', 'refs/remotes/origin/main', self.head)
        self.git('-C', str(self.repo), 'checkout', '-q', 'lane')
        self.git('-C', str(self.repo), 'merge', '--no-commit', '-s', 'ours', 'main')
        commit(row_table('A'), 'merge main deletion into lane')
        self.assert_passes('', 'claims=0 rows=0 legacy=0')

    def test_nested_main_merge_refuses_row_dropped_before_feature_merge(self):
        base = self.head
        commit = self.start_merge(row_table('B'))
        commit(row_table('A') + row_table('B'), 'merge main into feature')
        commit(row_table('A'), 'drop B before merging feature')
        self.git('-C', str(self.repo), 'branch', '-m', 'feature')
        self.git('-C', str(self.repo), 'checkout', '-qb', 'lane', base)
        self.git('-C', str(self.repo), 'merge', '--no-ff', '-qm', 'merge feature', 'feature')
        self.head = self.git('-C', str(self.repo), 'rev-parse', 'HEAD')
        self.assert_missing_main_row('B')

    def test_criss_cross_merge_bases_keep_rows_from_every_base(self):
        def git(*args):
            return self.git('-C', str(self.repo), *args)

        path = self.repo / ROWS
        base = path.read_text()
        git('branch', '-M', 'main')
        path.write_text(base + row_table('X'))
        git('commit', '-qam', 'main adds X')
        git('checkout', '-qb', 'side', self.head)
        path.write_text(base + row_table('Y'))
        git('commit', '-qam', 'side adds Y')

        git('checkout', '-qb', 'lane')
        git('merge', '-s', 'ours', '-qm', 'keep Y and drop X', 'main')
        self.head = git('rev-parse', 'HEAD')
        git('checkout', '-q', 'main')
        git('merge', '--no-commit', '-s', 'ours', 'side')
        path.write_text(base + row_table('X') + row_table('Y'))
        git('commit', '-qam', 'keep X and Y')
        git('update-ref', 'refs/remotes/origin/main', 'HEAD')

        bases = git('merge-base', '--all', 'refs/remotes/origin/main', self.head).splitlines()
        self.assertEqual(len(bases), 2)
        self.assert_missing_main_row('X', bases)

    def test_missing_origin_main_is_an_error(self):
        self.git('-C', str(self.repo), 'update-ref', '-d', 'refs/remotes/origin/main')
        result = self.run_script(table(claim('current', f'`{ROWS}#10`')))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stderr, 'error: refs/remotes/origin/main is missing; run git fetch origin main\n')
        self.assertEqual(result.stdout, '')

    def test_live_rows_pass(self):
        body = 'Intro text.\n\n' + table(claim('current', f'`{ROWS}#10`'),
                                         claim('`refuted`', f'`{OTHER}#20`', 'survived', 'claim-refuted'),
                                         claim('current', f'`{ROWS}#10`', 'killed-by-test_x'))
        result = self.assert_passes(body, 'claims=3 rows=2 legacy=0')
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_hand_run_claim_passes(self):
        self.assert_passes(table(claim('current', f'`{ROWS}#11`')), 'claims=1 rows=1 legacy=0')

    def test_retired_claim_passes(self):
        self.assert_passes(table(claim('retired', f'`{ROWS}#9`', '— no current subject')), 'claims=1 rows=1 legacy=0')

    def test_zero_tables_pass(self):
        self.assert_passes('Mutation claims: not applicable; the diff changes only docs.\n', 'claims=0 rows=0 legacy=0')

    def test_missing_row_column_is_advisory(self):
        result = self.assert_passes('Intro.\n\n' + table(claim('current'), row_column=False), 'claims=0 rows=0 legacy=1')
        self.assertEqual(result.stdout.splitlines()[0], 'advisory: table at line 1:3 has no row column (legacy)')

    def test_legacy_table_beside_a_valid_table_still_refuses_a_bad_row(self):
        legacy = table(claim('current'), row_column=False)
        valid = table(claim('current', f'`{ROWS}#10`'), claim('current', f'`{ROWS}#7`'))
        result = self.assert_refused(legacy + '\n' + valid, f'table at line 1:5: {ROWS}#7: not a [[row]] or [[hand_run]] id')
        self.assertIn('advisory: table at line 1:1 has no row column (legacy)', result.stdout)

    def test_mixed_case_aligned_header_passes(self):
        body = ('| Claim | Claim State | Mutant edit | Verdict | Proof | Survivor resolution | Row |\n'
                '|:---|---:|:---:|---|---|---|---|\n' + claim('Current', f'`{ROWS}#10`'))
        self.assert_passes(body, 'claims=1 rows=1 legacy=0')

    def test_fenced_or_commented_tables_are_skipped(self):
        bad = table(claim('current', f'`{ROWS}#7`'))
        for body in ('```markdown\n' + bad + '```\n', '~~~~\n' + bad + '~~~\n```\n~~~~\n',
                     '<!-- example\n' + bad + '-->\n', '<!--\n' + bad):
            with self.subTest(body=body):
                self.assert_passes(body, 'claims=0 rows=0 legacy=0')

    def test_line_numbers_count_lines_inside_comments_and_fences(self):
        body = '<!-- one\ntwo -->\n```\n' + table(claim('current', f'`{ROWS}#7`')) + '```\n\n'
        self.assert_refused(body + '```inline``` text\n' + table(claim('current', f'`{ROWS}#7`')),
                            f'table at line 1:10: {ROWS}#7: not a [[row]]')

    def test_pipe_less_note_line_keeps_the_table_open(self):
        for note in ('Note: the next claim waits for review.', '<https://example.com/run/1>', '#note'):
            with self.subTest(note=note):
                result = self.run_script(table(claim('current', f'`{ROWS}#10`'), note, claim('current', f'`{ROWS}#7`')))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('claim at line 1:4: row cell must hold', result.stdout)
                self.assertIn(f'table at line 1:1: {ROWS}#7: not a [[row]]', result.stdout)

    def test_comment_opener_outside_a_block_start_hides_no_table(self):
        bad = table(claim('current', f'`{ROWS}#7`'))
        for prefix in ('Adds `<!--` handling.\n\n', '<!-- one-line note -->\n\n', '```\n<!--\n```\n\n',
                       '<!-->\n', '<!--->\n'):
            with self.subTest(prefix=prefix):
                self.assert_refused(prefix + bad, f'{ROWS}#7: not a [[row]]')

    def test_table_ends_at_an_html_block_or_thematic_break(self):
        for end in ('</details>', '***', '- - -', '___'):
            with self.subTest(end=end):
                body = '<details>\n\n' + table(claim('current', f'`{ROWS}#10`')) + end + '\n'
                self.assert_passes(body, 'claims=1 rows=1 legacy=0')

    def test_html_line_with_a_pipe_stays_in_the_table(self):
        body = table(claim('current', f'`{ROWS}#10`'),
                     f'<b>note</b> | current | x | pending | — | — | `{ROWS}#7` |')
        self.assert_refused(body, f'table at line 1:1: {ROWS}#7: not a [[row]]')

    def test_each_body_file_is_parsed_on_its_own(self):
        first = table(claim('current', f'`{ROWS}#10`')) + '```\n'
        result = self.run_script(first, table(claim('current', f'`{ROWS}#7`')))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f'refused: table at line 2:1: {ROWS}#7: not a [[row]] or [[hand_run]] id in that file\n')

    def test_absent_row_id_refused(self):
        # The PR 10394 shape: the body claims a row that the PR never committed.
        self.assert_refused(table(claim('current', f'`{ROWS}#7`')), f'table at line 1:1: {ROWS}#7: not a [[row]]')

    def test_proof_cell_r_prefix_refused(self):
        self.assert_refused(table(claim('current', f'`{ROWS}#R10`')), f'{ROWS}#R10: drop the `R` prefix')

    def test_row_live_only_in_another_file_refused(self):
        self.assert_refused(table(claim('current', f'`{ROWS}#20`')), f'{ROWS}#20: not a [[row]] or [[hand_run]] id')

    def test_retired_claim_naming_a_live_only_row_refused(self):
        for row_id in ('10', '11'):
            with self.subTest(row_id=row_id):
                self.assert_refused(table(claim('retired', f'`{ROWS}#{row_id}`')), 'not a [[retired]] id')

    def test_malformed_or_unknown_cells_refused(self):
        cases = [
            (claim('current', ''), 'claim at line 1:3: row cell must hold'),
            (claim('current', f'{ROWS}#10'), 'claim at line 1:3: row cell must hold'),
            (claim('current', f'`{ROWS}`'), 'claim at line 1:3: row cell must hold'),
            (claim('current', f'`{ROWS}#10` `{OTHER}#20`'), 'claim at line 1:3: row cell must hold'),
            (claim('current'), 'claim at line 1:3: row cell must hold'),
            (claim('pending', f'`{ROWS}#10`'), f'{ROWS}#10: unknown claim state'),
            (claim('current', f'`{FIXTURE}#10`'), 'path is not a rows file at the head'),
            (claim('current', '`backend/api/tests/mutation/missing.toml#10`'), 'path is not a rows file at the head'),
        ]
        for entry, reason in cases:
            with self.subTest(entry=entry):
                self.assert_refused(table(entry), reason)

    def test_non_full_or_unknown_head_is_a_usage_error(self):
        for head in (self.head[:12], self.head.upper(), 'f' * 40):
            with self.subTest(head=head):
                result = self.run_script(table(claim('current', f'`{ROWS}#10`')), head=head)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()

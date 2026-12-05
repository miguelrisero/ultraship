"""Synthetic guarantees for generated CoC row handoffs."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / 'plugins/ship/skills/ship/scripts/row_handoff.py'
DRIVER = ROOT / 'plugins/ship/agents/driver.md'
spec = importlib.util.spec_from_file_location('handoff_hook', ROOT / 'plugins/ship/hooks/ultraship.py')
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
SENTINEL = 'EDIT_SENTINEL_5d1e'
PR = 'https://github.com/example/repo/pull/7'
EVIDENCE = {'subject_line': 'subject.txt:3', 'test_path': 'test_guard_v2 calls guard_v2 at subject.txt:3',
            'assertion': 'tests/test_subject.py:12'}
GIT_ENV = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           **{f'GIT_{role}_{field}': value for role in ('AUTHOR', 'COMMITTER')
              for field, value in (('NAME', 't'), ('EMAIL', 't@example.invalid'))}}
OLD = 'begin()\nguard_a()\nmiddle()\nguard_b()\nend()\n'
NEW = 'begin()\nmiddle()\nend()\n'
BLOCK = re.search(r'^```row-handoff\n(.*?)^```$', DRIVER.read_text(), re.M | re.S)[1]
PLACES = ("must be canonical without links, with an existing parent, outside the row file's folder, "
          'every protected row path and the ship state folder')


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.out, self.state = self.root / 'repo', self.root / 'out', self.root / 'state'
        self.row = self.repo / 'tests/mutation/rows.toml'
        self.row.parent.mkdir(parents=True)
        self.row.write_text('[[row]]\nid = "target"\nclaim = "same guarantee"\nfile = "subject.txt"\nold = '
                            + json.dumps(OLD) + '\nnew = ' + json.dumps(NEW) + '\ntest = "test_subject"\n')
        self.git('init', '-q')
        self.base = self.head = self.commit('before()\n' + OLD + 'after()\n')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), '-c', 'user.name=t',
                                        '-c', 'user.email=t@example.invalid', *args],
                                       env=GIT_ENV, stderr=subprocess.PIPE).decode().strip()

    def commit(self, subject):
        (self.repo / 'subject.txt').write_text(subject)
        self.git('add', '--', 'subject.txt', 'tests/mutation/rows.toml')
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def hook_decision(self, command, agent_type, cwd=None):
        payload = {'agent_type': agent_type, 'agent_id': 'agent-1', 'cwd': cwd or str(self.repo),
                   'tool_name': 'Bash', 'tool_input': {'command': command}}
        printed = io.StringIO()
        with patch.object(hook, 'STATE', self.state), contextlib.redirect_stdout(printed):
            try:
                hook.pre(payload)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        output = json.loads(printed.getvalue())['hookSpecificOutput'] if printed.getvalue() else {}
        return output.get('permissionDecision'), output.get('permissionDecisionReason')

    def generate(self, kind='plain', fields=None, expected=0, reason=None, generator=GENERATOR, env=None, **overrides):
        options = {'pr': PR, 'worktree': str(self.repo), 'rows-path': str(self.row), 'entry': 'target',
                   'subject': 'subject.txt', 'base': self.base, 'head': self.head, 'kind': kind, 'out': str(self.out)}
        if fields is not None:
            descriptor, path = tempfile.mkstemp(suffix='.json', dir=self.root)
            with os.fdopen(descriptor, 'w') as handle:
                json.dump(fields, handle)
            options['edit'] = path
        options.update(overrides)
        words = [word for key, value in options.items() if value is not None for word in ('--' + key, value)]
        if not expected:
            # The CoC and the driver run the generator, so the writer-only row gate must not catch its command.
            for agent_type in ('', 'ship:driver--sol'):
                decision = self.hook_decision(' '.join(['python3', '-I', str(generator), *words]), agent_type)
                self.assertNotEqual(decision[0], 'deny', decision[1])
        result = subprocess.run([sys.executable, '-I', str(generator), *words], capture_output=True, text=True,
                                env={**os.environ, **(env or {})})
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertNotIn(SENTINEL, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        if expected:
            self.assertEqual(result.stdout, 'REFUSED: ' + reason + '\n')
        return result.stdout

    def writer_run(self, command, fields):
        """Write the driver's record from the printed fields, pass the writer's command through the hook, then run it."""
        record = self.state / 'row-reanchor/agent-1.json'
        record.parent.mkdir(parents=True, exist_ok=True)
        expires = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 3600))
        record.write_text(json.dumps({**fields, 'agent_id': 'agent-1', 'expires_at': expires}))
        record.chmod(0o600)
        decision = self.hook_decision(command, 'ship:writer--opus', cwd=str(self.root))
        self.assertNotEqual(decision[0], 'deny', decision[1])
        result = subprocess.run(command.split(' '), cwd=self.root, env=GIT_ENV, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith('PASS\n'), result.stdout)
        return result.stdout.splitlines()

    def admitted(self, output):
        """Run the command, commit the row file alone, then run the rerun command at the new head."""
        fields = json.loads(output.splitlines()[-1].removeprefix('admission='))
        command = output.split('\nCommand:\n', 1)[1].splitlines()[0]
        rerun = output.split('\nRerun command:\n', 1)[1].splitlines()[0]
        self.assertEqual(rerun, command.replace(' --head ' + self.head, ' --head <new full head>'))
        lines = self.writer_run(command, fields)
        # The block's commit form, run by a writer whose session checkout is another directory.
        commit = f'git -C {self.repo} commit -m row -- {self.row}'
        self.assertIn('`git -C <worktree> commit -m <message> -- <row file>`', BLOCK)
        self.assertNotEqual(self.hook_decision(commit, 'ship:writer--opus', cwd=str(self.root))[0], 'deny')
        committed = subprocess.run(commit.split(' '), cwd=self.root, env=GIT_ENV, capture_output=True, text=True)
        self.assertEqual(committed.returncode, 0, committed.stdout + committed.stderr)
        rerun_lines = self.writer_run(rerun.replace('<new full head>', self.git('rev-parse', 'HEAD')), fields)
        self.assertIn('changed_statements=0', rerun_lines)
        return fields, lines

    def frozen(self):
        """Every generated file is read-only with one link; return the parsed JSON files."""
        parsed = {}
        for path in self.out.iterdir():
            info = path.lstat()
            self.assertTrue(stat.S_ISREG(info.st_mode))
            self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink), (0o444, 1), path.name)
            if path.suffix == '.json':
                parsed[path.name] = json.loads(path.read_bytes())
        return parsed

    def target_row(self):
        row, = [row for row in tomllib.loads(self.row.read_text())['row'] if row['id'] == 'target']
        return row

    def test_plain_handoff_is_admitted_and_the_tool_keeps_the_mutant(self):
        self.head = self.commit('before()\n' + OLD.replace('middle()\n', 'middle()\ngrown()\n') + 'after()\n')
        receipts = str(self.root / 'receipts')
        output = self.generate(**{'receipt-dir': receipts})
        fields, lines = self.admitted(output)
        self.assertEqual(fields, {'pr': PR, 'row_file': str(self.row), 'row_id': 'target', 'receipt_dir': receipts})
        self.assertIn('mutant_unchanged=true', lines)
        self.assertIn('changed_statements=2', lines)
        self.assertEqual(self.frozen(), {'decision.json': {
            'pr_url': PR, 'row_file': str(self.row), 'row_id': 'target', 'subject': 'subject.txt',
            'base': self.base, 'head': self.head, 'kind': 'plain'}})

    def test_pairs_handoff_is_admitted_and_the_tool_writes_the_frozen_pair(self):
        rewritten = 'begin(fast)  # ' + SENTINEL + '\n'
        self.head = self.commit('before()\n' + OLD.replace('begin()\n', rewritten) + 'after()\n')
        edit = {'old': OLD.replace('begin()\n', rewritten), 'new': NEW.replace('begin()\n', rewritten)}
        fields, lines = self.admitted(self.generate('pairs', edit))
        pairs = str(self.out / 'pairs.json')
        digest = hashlib.sha256(Path(pairs).read_bytes()).hexdigest()
        self.assertEqual(fields, {'pr': PR, 'row_file': str(self.row), 'row_id': 'target',
                                  'pairs': pairs, 'pairs_sha256': digest})
        self.assertIn('pairs_sha256=' + digest, lines)
        self.assertEqual({key: self.target_row()[key] for key in edit}, edit)
        parsed = self.frozen()
        self.assertEqual(parsed['pairs.json'], {'pr_url': PR, 'head': self.head, 'row_file': str(self.row),
                                                'rows': [{'id': 'target', **edit}]})
        self.assertEqual(parsed['decision.json']['packet'], pairs)

    def test_adapt_handoff_is_admitted_and_the_tool_writes_the_new_mutant(self):
        self.head = self.commit('before()\nbegin()\nguard_v2(x, y)  # ' + SENTINEL + '\nend()\nafter()\n')
        edit = {'old': 'guard_v2(x, y)  # ' + SENTINEL + '\n', 'new': 'guard_v2(y, x)  # ' + SENTINEL + '\n',
                'test': 'test_guard_v2'}
        fields, lines = self.admitted(self.generate('adapt', {**edit, 'guarantee_evidence': EVIDENCE}))
        adapt, decision = self.out / 'adapt.json', self.out / 'decision.json'
        self.assertEqual(fields['adapt_sha256'], hashlib.sha256(adapt.read_bytes()).hexdigest())
        self.assertEqual(fields['adapt'], str(adapt))
        for line in ('kind=adapt', 'changed_statements=3', 'adapt_sha256=' + fields['adapt_sha256']):
            self.assertIn(line, lines)
        self.assertEqual({key: self.target_row()[key] for key in edit}, edit)
        parsed = self.frozen()
        self.assertEqual(parsed['adapt.json'], {'row_file': str(self.row), 'rows': [{'id': 'target', **edit}], 'decision': {
            'path': str(decision), 'sha256': hashlib.sha256(decision.read_bytes()).hexdigest()}})
        self.assertEqual(parsed['decision.json']['packet'], str(adapt))
        self.assertEqual(parsed['decision.json']['kind'], 'adapt')
        self.assertEqual(parsed['decision.json']['guarantee_evidence'], EVIDENCE)

    def test_adapt_handoff_changes_only_the_test_when_the_mutant_re_anchors_unchanged(self):
        self.head = self.commit('before()\n' + OLD + 'after()\nadded()\n')
        before = self.row.read_text()
        edit = {'old': OLD, 'new': NEW, 'test': 'test_renamed', 'guarantee_evidence': EVIDENCE}
        _, lines = self.admitted(self.generate('adapt', edit))
        for line in ('kind=adapt', 'mutant_unchanged=true', 'changed_statements=1'):
            self.assertIn(line, lines)
        self.assertEqual(self.row.read_text(), before.replace('test = "test_subject"\n', 'test = "test_renamed"\n'))

    def test_decision_names_the_packet_path_that_the_command_uses(self):
        for kind, edit in (('pairs', {'old': OLD, 'new': NEW}),
                           ('adapt', {'old': OLD, 'new': NEW, 'guarantee_evidence': EVIDENCE})):
            self.out = self.root / ('out-' + kind)
            output = self.generate(kind, edit)
            named = json.loads((self.out / 'decision.json').read_text())['packet']
            command = next(line for line in output.splitlines() if line.startswith('python3 -I '))
            self.assertEqual(named, command.split(' --' + kind + ' ')[1].split(' ')[0])
            self.assertEqual(named, str(self.out / (kind + '.json')))

    def test_handoff_holds_the_driver_block_verbatim_and_the_generator_fails_without_it(self):
        output = self.generate()
        version = json.loads((ROOT / 'plugins/ship/.claude-plugin/plugin.json').read_text())['version']
        self.assertEqual(output.splitlines()[0], f'Row handoff for {PR}, row target, kind plain.')
        self.assertIn('\n\n' + BLOCK + f'\nShip version: {version}. The writer session must load the ship version in '
                      'the command path. On a mismatch, the writer stops and reports the version to the driver.\nWorktree: '
                      + str(self.repo) + '\nHead: ' + self.head + '\n', output)
        self.assertEqual((self.out / 'handoff.txt').read_text(), output.rsplit('admission=', 1)[0])
        plugin = self.root / 'plugin'
        shutil.copytree(ROOT / 'plugins/ship', plugin)
        text = DRIVER.read_text()
        without = text.replace('```row-handoff\n' + BLOCK + '```\n', '')
        self.assertNotEqual(without, text)
        (plugin / 'agents/driver.md').write_text(without)
        self.out = self.root / 'out-2'
        self.generate(expected=2, reason='driver.md must hold one row-handoff block',
                      generator=plugin / 'skills/ship/scripts/row_handoff.py')
        self.assertFalse(self.out.exists())

    def test_output_and_receipt_paths_follow_the_gate_rule(self):
        for folder in ('real', 'Tests/Mutation', 'xdg/ultraship', 'repo/plain'):
            (self.root / folder).mkdir(parents=True)
        (self.root / 'link').symlink_to(self.root / 'real')
        (self.root / 'loop').symlink_to(self.root / 'loop')
        xdg = {'XDG_STATE_HOME': str(self.root / 'xdg')}
        for name, value, overrides in (
                ('out', self.root / 'link/out', {}),
                ('out', self.root / 'loop', {}),
                ('out', self.root / 'missing/out', {}),
                ('out', self.root / 'Tests/Mutation/out', {}),
                ('out', self.row.parent / 'out', {}),
                ('out', self.repo / 'plain/out', {'rows-path': str(self.repo / 'plain/rows.toml')}),
                ('out', self.root / 'xdg/ultraship/out', {}),
                ('receipt-dir', self.root / 'Tests/Mutation/receipts', {}),
                ('receipt-dir', self.root / 'xdg/ultraship', {}),
                ('receipt-dir', self.root / 'link/receipts', {}),
                ('receipt-dir', 'receipts', {})):
            with self.subTest(name=name, value=value):
                self.generate(expected=2, reason='--' + name + ' ' + PLACES, env=xdg, **{name: str(value)}, **overrides)
                self.assertFalse(self.out.exists())
        self.assertEqual(sorted(path.name for path in (self.root / 'real').iterdir()), [])
        self.generate(env=xdg, **{'receipt-dir': str(self.root / 'xdg/receipts')})

    def test_refusals_write_nothing_and_print_no_edit_value(self):
        edit = {'old': SENTINEL + 'a', 'new': SENTINEL + 'b'}
        keys = 'edit file has unknown or missing keys'
        evidence = 'guarantee_evidence needs subject_line as subject:line, assertion as file:line, and a test_path'
        proven = {**edit, 'guarantee_evidence': EVIDENCE}
        for reason, kind, given, overrides in (
                ('edit file goes with pairs and adapt only', 'plain', edit, {}),
                ('edit file goes with pairs and adapt only', 'pairs', None, {}),
                ('edit file goes with pairs and adapt only', 'adapt', None, {}),
                (keys, 'pairs', {**edit, 'test': SENTINEL}, {}),
                (keys, 'adapt', {**proven, 'claim': SENTINEL}, {}),
                (keys, 'adapt', {'old': SENTINEL, 'guarantee_evidence': EVIDENCE}, {}),
                (keys, 'adapt', edit, {}),
                (keys, 'pairs', {**edit, 'guarantee_evidence': EVIDENCE}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'assertion': SENTINEL}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'subject_line': 'subject.txt:0'}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'test_path': ''}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': None}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'subject_line': 'subject.txt:3 x'}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'test_path': 5}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': SENTINEL}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'extra': 'x'}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'assertion': 'a.py:12 x'}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {**EVIDENCE, 'subject_line': 'tests/test_x.py:5'}}, {}),
                (evidence, 'adapt', {**edit, 'guarantee_evidence': {'subject_line': 'subject.txt:3'}}, {}),
                ('edit file holds an invalid value', 'adapt', {**proven, 'new': edit['old']}, {}),
                ('edit file holds an invalid value', 'adapt', {**proven, 'expect': True}, {}),
                ('base and head must be full 40-hex commit SHAs', 'plain', None, {'base': 'HEAD'}),
                ('base and head must be full 40-hex commit SHAs', 'plain', None, {'head': self.head.upper()}),
                ('base and head must be full 40-hex commit SHAs', 'plain', None, {'head': self.head[:39]}),
                ('pr must be a GitHub pull request URL', 'plain', None, {'pr': PR.replace('/pull/', '/issues/')}),
                ('pr must be a GitHub pull request URL', 'plain', None, {'pr': PR + '/files'}),
                ('--worktree must be absolute and canonical', 'plain', None, {'worktree': 'repo'}),
                ('--rows-path must be absolute and canonical', 'plain', None, {'rows-path': 'tests/mutation/rows.toml'}),
                ('--edit must be absolute and canonical', 'pairs', None, {'edit': 'edit.json'}),
                ('--out ' + PLACES, 'plain', None, {'out': 'out'}),
                ('--out ' + PLACES, 'plain', None, {'out': str(self.root / 'a/../out')}),
                ('row file must be inside the worktree', 'plain', None, {'worktree': str(self.root / 'other')}),
                ('subject must be repository-relative', 'plain', None, {'subject': '../subject.txt'}),
                ('an argument holds a character the row re-anchor gate refuses', 'plain', None, {'entry': 'a b'}),
                ('invalid arguments', 'plain', None, {'row-file': str(self.row)}),
                ('invalid arguments', 'restore', None, {})):
            with self.subTest(reason=reason, kind=kind, overrides=overrides):
                self.generate(kind, given, 2, reason, **overrides)
                self.assertFalse(self.out.exists())
        self.out.mkdir()
        (self.out / 'handoff.txt').write_text('prior')
        self.generate('pairs', edit, 2, 'output file exists')
        self.assertEqual([path.name for path in self.out.iterdir()], ['handoff.txt'])


if __name__ == '__main__':
    unittest.main()

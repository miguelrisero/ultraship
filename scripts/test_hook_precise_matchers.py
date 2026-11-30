"""Regression cases: precise hook matchers deny protected actions and let harmless commands through."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ultraship_precise', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)
PLUGIN = ROOT / 'plugins/ship'


class PreciseMatcherTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(temporary).resolve()
        self.cwd = self.home / 'ws'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home)}))
        os.environ.pop('XDG_STATE_HOME', None)
        os.environ.pop('CDPATH', None)
        # The cases name these variables; a value exported by the runner must not change them.
        for name in ('TMPFILE', 'LOG', 'f', 'dir', 'BR', 'D', 'p', 'P', 'ID', 'N', 'W', 'T', 'Q', 'PR', 'U',
                     'F', 'source_dir', 'pinned_script', 'snapshot'):
            os.environ.pop(name, None)
        self.enterContext(patch.object(pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home))))
        self.enterContext(patch.object(ultraship, 'STATE', self.home / '.local/state/ultraship'))

    def decide(self, command=None, agent_type='', tool='Bash', tool_input=None):
        output = io.StringIO()
        event = {'cwd': str(self.cwd), 'session_id': 'precise', 'agent_type': agent_type, 'tool_name': tool,
                 'tool_input': tool_input if tool_input is not None else {'command': command}}
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        text = output.getvalue()
        return json.loads(text)['hookSpecificOutput'] if text else {}

    def assert_allowed(self, command, agent_type='', advisory=False):
        result = self.decide(command, agent_type)
        self.assertNotIn('permissionDecision', result, (command, result))
        self.assertEqual('additionalContext' in result, advisory, (command, result))

    def assert_not_denied(self, command, agent_type=''):
        # Main admits these commands; an unresolved value may add the S2 advisory.
        result = self.decide(command, agent_type)
        self.assertNotEqual(result.get('permissionDecision'), 'deny', (command, result))

    def assert_denied(self, command, agent_type='', start=''):
        result = self.decide(command, agent_type)
        self.assertEqual(result.get('permissionDecision'), 'deny', (command, result))
        self.assertTrue(result['permissionDecisionReason'].startswith(start), result)

    def test_01_grep_names_helper(self):
        self.assert_allowed(f'grep -rn "thread_reply" {PLUGIN}/skills/')

    def test_02_build_then_node_test(self):
        self.assert_allowed('npm run build && node --test scripts/test-service-examples.mjs')

    def test_04_grep_then_gh_read(self):
        self.assert_allowed('grep -n "shell runner names gh" notes.md; '
                            'gh pr view 214 --repo miguelrisero/ultraship --json state')

    def test_09_graphql_thread_read(self):
        self.assert_allowed("gh api graphql -f query='query{repository(owner:\"o\",name:\"r\"){pullRequest(number:1)"
                            "{reviewThreads(first:50){nodes{id}}}}}'", agent_type='ship:driver')

    def test_09_graphql_reads_with_variables(self):
        for command in ('gh api graphql -f query=\'query($id:ID!){node(id:$id){id}}\' -f id="$THREAD"',
                        "gh api graphql --paginate -f query='query($endCursor:String){viewer{repositories"
                        "(first:10,after:$endCursor){nodes{name}}}}'"):
            with self.subTest(command=command):
                self.assertNotEqual(self.decide(command, 'ship:driver').get('permissionDecision'), 'deny')

    def test_11_graphql_thread_mutation_denies(self):
        for agent_type in ('', 'ship:driver'):
            with self.subTest(agent_type=agent_type):
                self.assert_denied("gh api graphql -f query='mutation{resolveReviewThread(input:{threadId:\"x\"})"
                                   "{thread{isResolved}}}'", agent_type, 'Ship replies to and resolves review threads')

    def test_mutation_name_as_search_data(self):
        self.assert_allowed(r"rg -n 'resolveReviewThread\|gh.*api' thread_reply.py")

    def test_unparsed_shape_with_api_write_denies(self):
        self.assert_denied('gh pr view 1 | sed -n 1p; gh api -X POST repos/o/r/issues/1/comments -f body=$B',
                           start='Ship replies to and resolves review threads')

    def test_fail_closed_1_unreadable_text_that_can_build_gh(self):
        self.assert_denied("bash -c 'gh pr view 7'", start='Ship replies to and resolves review threads')

    def test_fail_closed_2_graphql_extra_query_or_mutation_field(self):
        for command in ("gh api graphql -f query='query{viewer{login}}' -f query='mutation{x}'",
                        "gh api graphql -f query='query($m:String){viewer{login}}' -f m='mutation{x}'"):
            with self.subTest(command=command):
                self.assert_denied(command, 'ship:driver', 'Ship replies to and resolves review threads')

    def test_fail_closed_5_program_running_reader_options(self):
        for command in ("sed 's/x/resolveReviewThread/e' notes.txt", 'rg --pre=sh resolveReviewThread notes.txt',
                        'sort --compress-program=sh resolveReviewThread', 'sort --compress-prog=sh resolveReviewThread',
                        'git grep --open-f resolveReviewThread', 'git grep -nO resolveReviewThread',
                        'rg -e -- --pre=sh resolveReviewThread notes.txt', 'git grep -e -- --open-f resolveReviewThread',
                        'rg --hostname-bin=sh resolveReviewThread notes.txt'):
            with self.subTest(command=command):
                self.assert_denied(command, start='Ship replies to and resolves review threads')

    def test_fail_closed_review_round_two(self):
        self.assert_denied("gh api graphql -f query='query($id:ID!){node(id:$id){id}}' -F id=@notes.txt",
                           'ship:driver', 'Ship replies to and resolves review threads')

    def test_harmless_commands_main_allows_still_pass(self):
        for command in ('gh pr view "$(git branch --show-current)" --json state',
                        'git diff "$(git merge-base HEAD origin/main)"',
                        'git -C "$(git rev-parse --show-toplevel)" status --short',
                        'GIT_SEQUENCE_EDITOR=: git rebase -i HEAD~3', 'GIT_TRACE=1 git fetch origin',
                        'export EDITOR=vim', "grep -rn 'GIT_DIR=' src", 'grep -n "cd" Makefile',
                        'env -i HOME=/tmp/h PATH="/usr/bin:/bin" make lint'):
            with self.subTest(command=command):
                self.assert_allowed(command)
        # Values main admits: run-time operands, editors, pagers, names-only finds and xargs.
        for command in ('git diff --no-index "$(cat name.txt)" /dev/null', 'export EDITOR=code', 'export EDITOR=nvim',
                        'PAGER=less git log', 'GIT_DIR=.git git status', 'cat "$(ls -t *.log | head -1)"',
                        'for f in $(git diff --name-only); do wc -l "$f"; done', 'git checkout -b "$BR"',
                        'git restore "$f"', 'git add "$f"', 'rm -f "$TMPFILE"', 'head -n 20 "$LOG"', 'jq . "$f"',
                        'ls "$dir"', 'cat "$PWD/README.md"', "find . -name '*.pyc' | xargs rm",
                        'while read -r f; do cat "$f"; done < list.txt', 'mkdir -p "${TMPDIR:-/tmp}/x"',
                        'touch "/tmp/x$RANDOM"', 'echo ultraship',
                        'printf -v ts "%(%F)T" -1; echo x > "log-$ts.txt"', 'cd sub && echo x > "$PWD/o"',
                        'out=a.log; out=b.log; make > "$out"', 'out=a; out+=.log; make > "$out"',
                        'log=build.log make > "$log"', 'cd build && make > "$OLDPWD/build.log"',
                        'cd sub && cat "$PWD/o"', 'printf -v out %s.log; make > "$out"'):
            with self.subTest(command=command):
                self.assert_not_denied(command)

    def test_html_report_uses_bundled_reader_and_keeps_inline_refusal(self):
        report = self.cwd / '.scratch/refactor/voice-b-teammate-review.html'
        helper = PLUGIN / 'skills/ship/scripts/read-scratch-report.py'
        python = Path(ultraship.sys.executable).resolve()
        command = f'{python} -I -S {helper} refactor/{report.name}'
        for agent_type in ('ship:writer--sol',):
            with self.subTest(agent_type=agent_type):
                self.assert_not_denied(command, agent_type)
                for interpreter in ('python3', f'{python} -I -S'):
                    inline = (f'F={report}; {interpreter} -c '
                              '''"import re,sys,html; t=open('$F').read(); t=re.sub(r'data:image/[^\\\"]+','IMG',t); s=html.unescape(t); print(s[:5000])"''')
                    self.assert_denied(inline, agent_type)

    def test_gate_snapshot_commands_are_not_denied(self):
        command = (
            'set -eu\n'
            'source_dir="$PWD/../better-plugin-mutation-gate/plugins/chief-of-chiefs"\n'
            'pinned_script="$PWD/../better-plugin-mutation-gate/scripts/pin-helper-sha.py"\n'
            'python3 -B "$pinned_script" --check\n'
            'snapshot=$(mktemp -d "$PWD/../.scratch/b28-retest.XXXXXXXX")\n'
            'mkdir -p "$snapshot/plugin/skills/run/scripts" "$snapshot/plugin/skills/run/references" '
            '"$snapshot/plugin/tests" "$snapshot/tmp" "$snapshot/home"\n'
            'cp -- "$source_dir/skills/run/scripts/gate-b28.sh" "$source_dir/skills/run/scripts/gate_child.py" '
            '"$source_dir/skills/run/scripts/slot_gate.sh" "$snapshot/plugin/skills/run/scripts/"\n'
            'cp -- "$source_dir/skills/run/references/launcher-step1.md" "$snapshot/plugin/skills/run/references/"\n'
            'cp -- "$source_dir/tests/test_gate_child_identity.py" "$source_dir/tests/test_launcher_step1.py" '
            '"$source_dir/tests/test_mutation_gate.py" "$source_dir/tests/test_slot_gate.py" "$snapshot/plugin/tests/"\n'
            'git -C ../better-plugin-mutation-gate rev-parse HEAD > "$snapshot/base"\n'
            'sha256sum "$snapshot/plugin/skills/run/scripts/gate-b28.sh" "$snapshot/plugin/skills/run/scripts/gate_child.py" '
            '"$snapshot/plugin/skills/run/scripts/slot_gate.sh" "$snapshot/plugin/tests/test_mutation_gate.py" '
            '"$snapshot/plugin/tests/test_slot_gate.py" | tee "$snapshot/checksums"\n'
            'printf \'%s\\n\' "$snapshot"'
        )
        for agent_type in ('', 'ship:driver'):
            with self.subTest(agent_type=agent_type):
                self.assert_not_denied(command, agent_type)

    def test_reviewer_globs_split_on_any_whitespace(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        self.assertEqual(ultraship.glob_pieces(['a\tb,c\nd']), ['a', 'b', 'c', 'd'])
        for glob in ('*.toml\t*.py', '!**/tests/mutation/**\n*.py', '*.toml\x0b../x'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')

    def test_reviewer_brace_and_unusual_character_globs_deny(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        for glob in ('{!**/tests/mutation/**,x}', '!**/tests/mutation/** !}x,*.py', 'x{', '*.{ts,tsx}',
                     'foo﻿*.py', '!**/tests/mutation/**\x1f!x', '!**/tests/mutation/**\x85!x'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')

    def test_reviewer_row_globs_that_can_reach_rows_deny(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        for glob in ('!tests/mutation', 'rows\\.py', '[^x]*', '/backend/**', '/rows.py',
                     'a/**,backend/tests/mutation/**', '*.toml,*.py', '!**/tests/mutation/**,*.py',
                     '{!**/tests/mutation/**,x}', '{x,!**/tests/mutation/**}'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')

    def test_grant_refusal_after_checks_prints_one_document(self):
        output = io.StringIO()
        event = {'cwd': str(self.cwd), 'session_id': 'precise', 'agent_type': '', 'tool_name': 'Bash',
                 'tool_input': {'command': 'ls ~/.local/state/ultraship/'}}
        with (patch.object(ultraship, 'pre_output', return_value={'hookEventName': 'PreToolUse',
                                                                  'additionalContext': 'S2: x'}),
              patch.object(ultraship, 'issue_' + 'account_grant', side_effect=lambda _: ultraship.deny('refused')),
              redirect_stdout(output), redirect_stderr(io.StringIO())):
            with self.assertRaises(SystemExit):
                ultraship.guarded_pre(event)
        self.assertEqual(json.loads(output.getvalue())['hookSpecificOutput']['permissionDecision'], 'deny')

    def reviewer_grep(self, **fields):
        return self.decide(agent_type='ship:reviewer--sol', tool='Grep',
                           tool_input={'pattern': 'needle', 'path': str(self.cwd / 'repo'), **fields})

    def test_reviewer_search_above_rows_excludes_them(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        result = self.reviewer_grep()
        self.assertEqual(result.get('permissionDecision'), 'allow', result)
        self.assertEqual(result['updatedInput']['glob'], ultraship.ROW_EXCLUSION)
        self.assertEqual(result['updatedInput']['path'], str(self.cwd / 'repo'))
        self.assertNotIn('permissionDecision', self.reviewer_grep(glob=ultraship.ROW_EXCLUSION))
        self.assertNotIn('permissionDecision', self.reviewer_grep(glob='*.toml'))
        self.assertEqual(self.reviewer_grep(glob='*.py').get('permissionDecision'), 'deny')
        self.assertEqual(self.decide(agent_type='ship:reviewer--sol', tool='Read', tool_input={
            'file_path': str(rows / 'rows.py')}).get('permissionDecision'), 'deny')


if __name__ == '__main__':
    unittest.main()

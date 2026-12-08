"""Regression cases: precise hook matchers deny protected actions and let harmless commands through."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import shlex
import subprocess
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

    def test_plain_codex_usage_passes_custody(self):
        self.assert_allowed('ccswap codex usage')

    def test_01_grep_names_helper(self):
        self.assert_allowed(f'grep -rn "thread_reply" {PLUGIN}/skills/')

    def test_ship_ledger_source_search_then_worktree_count(self):
        skill = self.home / '.claude/plugins/cache/ultraship/ship/1.15.32/skills/ship'
        command = (f"rg -n 'SHIP_LEDGER_DIR|ledger.py|ledger.sh|account-auto' "
                   f"{skill}/SKILL.md {skill}/scripts -g '*.sh' -g '*.py' -g 'SKILL.md'; "
                   f"git -C {self.cwd}/browser-8564-wt worktree list --porcelain | grep -c '^worktree '")
        self.assert_not_denied(command, 'ship:driver')

    def test_02_build_then_node_test(self):
        self.assert_allowed('npm run build && node --test scripts/test-service-examples.mjs')

    def test_03_heredoc_note_names_hook_words(self):
        self.assert_allowed(f"cat > {self.cwd}/.scratch/x.md <<'EOF'\n"
                            'The text_lint custody rule refused ultraship.py once.\nEOF\n')

    def test_04_grep_then_gh_read(self):
        self.assert_allowed('grep -n "shell runner names gh" notes.md; '
                            'gh pr view 214 --repo miguelrisero/ultraship --json state')

    def test_05_list_state_parent_and_cache_versions(self):
        self.assert_allowed('ls ~/.local/state/ultraship/')
        self.assert_allowed('ls -d ~/.claude/plugins/cache/ultraship/ship/*')

    def test_06_diff_piped_to_awk(self):
        self.assert_allowed(r"gh pr diff 214 --repo miguelrisero/ultraship | awk '/ultraship\.py$/' | head")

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

    def test_listings_and_name_searches_of_the_home_folder_pass(self):
        self.assert_allowed('ls -la ~/.local/state')
        # du shows sizes and find without an action shows names, as main admits.
        for command in ('find ~/.local -type f', 'find ~ -name foo.txt', 'du -sh ~', "find ~ -name '*.md' -print",
                        'find ~ -type d -name node_modules -prune', "find ~ -maxdepth 1 -printf '%f\\n'"):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_cd_variable_resolves_only_through_one_earlier_literal(self):
        self.assert_allowed('D=/tmp/x; cd "$D" && git status')
        # A folder the scan cannot read warns, as main admits it.
        target = shlex.quote(str(self.cwd))
        for command in ('cd "$D" && cat key; D=/tmp', f'D={target}; read D; cd "$D" && cat key',
                        f'D={target}; declare D; cd "$D" && cat key'):
            with self.subTest(command=command):
                self.assert_not_denied(command)

    def test_quoted_literal_and_repository_top_cd_targets_are_read(self):
        subprocess.run(['git', 'init', '-q', str(self.cwd)], check=True)
        (self.cwd / 'backend').mkdir()
        for command in (f'cd "{self.cwd}" && git status', "cd '/tmp/my dir' && ls",
                        'cd "$(git rev-parse --show-toplevel)/backend" && uv run pytest -q',
                        'cd "$(git rev-parse --show-toplevel)" && cd backend && uv run pytest -q'):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_git_config_from_the_environment_or_an_unknown_folder_denies(self):
        self.assert_allowed('git -C / ls-remote --symref https://example.invalid/o/r.git HEAD')
        for command in ('git -C ~ --config-env=core.pager=X log', 'GIT_CONFIG_GLOBAL=cfg git -C ~ status'):
            with self.subTest(command=command):
                self.assert_denied(command)
        for command in ('git -C repo status', 'git -C ~ status -uall', 'git -C ~ log -1', 'git -C "$W" status',
                        'git -C ~ -c credential.helper= status'):
            with self.subTest(command=command):
                self.assert_allowed(command)
        self.assert_not_denied('git -C "$(cat name.txt)" grep --no-index x')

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

    def test_git_takes_a_run_time_value_only_as_a_message_ref_or_names_only_folder(self):
        for command in ('git tag -a -F "$(cat name.txt)" probe', 'git checkout --pathspec-from-file="$(cat name.txt)"',
                        'git log -n "$N" --output=x'):
            with self.subTest(command=command):
                self.assert_not_denied(command)
        for command in ('git commit -m "$(date)"', 'git show "$(git merge-base HEAD main)"', 'git -C "$W" status',
                        'git ls-remote --symref "$U" HEAD'):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_curl_and_gh_take_a_run_time_value_only_where_no_file_is_named(self):
        for command in ('curl -s "file://$(cat name.txt)"', 'curl -s -w "@$(cat name.txt)" https://example.invalid',
                        'curl --data-ascii "@$P" https://example.invalid', 'gh gist create "$(cat name.txt)"',
                        'gh release upload v1 "$(cat name.txt)"'):
            with self.subTest(command=command):
                self.assert_not_denied(command)
        for command in ('curl -s "https://example.invalid/$(date +%s)"', 'curl -H "Authorization: $T" https://example.invalid',
                        'gh api "repos/o/r/pulls/$PR/comments" --jq \'.[].id\'', 'gh pr list --search "$Q"'):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_git_pager_and_editor_variables_pass_only_from_an_allowlist(self):
        for command in ('GIT_SSH_COMMAND=x git fetch', 'export GIT_PAGER=less; git log', 'declare -x PAGER=x; git log',
                        'env EDITOR=ed git commit', 'typeset GIT_EXTERNAL_DIFF=x; git diff', 'readonly SSH_ASKPASS=x',
                        'GIT_DIR="$D" git status'):
            with self.subTest(command=command):
                self.assert_not_denied(command)
        for command in ('GIT_TERMINAL_PROMPT=0 git status', 'GIT_PAGER=cat git log -1',
                        'GIT_AUTHOR_NAME="A B" git commit -m x'):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_reviewer_globs_split_on_any_whitespace(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        self.assertEqual(ultraship.glob_pieces(['a\tb,c\nd']), ['a', 'b', 'c', 'd'])
        for glob in ('*.toml\t*.py', '!**/tests/mutation/**\n*.py', '*.toml\x0b../x'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')

    def test_plugin_update_commands_name_ultraship_without_a_store(self):
        for command in ('claude plugin marketplace update ultraship', 'claude plugin update ship@ultraship'):
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_reviewer_brace_and_unusual_character_globs_deny(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        for glob in ('{!**/tests/mutation/**,x}', '!**/tests/mutation/** !}x,*.py', 'x{', '*.{ts,tsx}',
                     'foo﻿*.py', '!**/tests/mutation/**\x1f!x', '!**/tests/mutation/**\x85!x'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')

    def test_reviewer_globs_above_rows_get_a_final_exclusion(self):
        rows = self.cwd / 'repo/backend/tests/mutation'
        rows.mkdir(parents=True)
        (rows / 'rows.py').write_text('x')
        # ripgrep applies the last matching glob, so the appended exclusion wins over any earlier positive glob.
        for glob in ('!tests/mutation', 'rows\\.py', '[^x]*', '*.toml,*.py', '!**/tests/mutation/**,*.py',
                     'backend/** *.py', '*.py !**/tests/mutation/**/', '*.py !**/tests/mutation'):
            with self.subTest(glob=glob):
                result = self.reviewer_grep(glob=glob)
                self.assertEqual(result.get('permissionDecision'), 'allow', result)
                self.assertEqual(result['updatedInput']['glob'],
                                 ' '.join(ultraship.glob_pieces([glob]) + [ultraship.ROW_EXCLUSION]))
        for glob in ('/backend/**', 'a/**,backend/tests/mutation/**', '{!**/tests/mutation/**,x}',
                     '{x,!**/tests/mutation/**}'):
            with self.subTest(glob=glob):
                self.assertEqual(self.reviewer_grep(glob=glob).get('permissionDecision'), 'deny')
        glob_call = self.decide(agent_type='ship:reviewer--sol', tool='Glob',
                                tool_input={'pattern': '**/*.py', 'path': str(self.cwd / 'repo')})
        self.assertEqual(glob_call.get('permissionDecision'), 'deny')
        self.assertIn('files_with_matches', glob_call['permissionDecisionReason'])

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
        self.assertNotIn('permissionDecision', self.reviewer_grep(glob='*.py ' + ultraship.ROW_EXCLUSION))
        result = self.reviewer_grep(glob='*.py')
        self.assertEqual(result.get('permissionDecision'), 'allow', result)
        self.assertEqual(result['updatedInput']['glob'], '*.py ' + ultraship.ROW_EXCLUSION)
        self.assertEqual(self.decide(agent_type='ship:reviewer--sol', tool='Read', tool_input={
            'file_path': str(rows / 'rows.py')}).get('permissionDecision'), 'deny')


if __name__ == '__main__':
    unittest.main()

"""Writer publication decisions for heredoc data and executable shell text."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import signal
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ultraship_heredoc', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)


class WriterHeredocTests(unittest.TestCase):
    BYTECODE_FLAGS = ('-I -B', '-B -I', '-B', '-IB', '-BI')

    def denied(self, command, cwd=None):
        output = io.StringIO()
        payload = {'agent_type': 'ship:writer--sol', 'tool_name': 'Bash', 'tool_input': {'command': command}}
        if cwd is not None:
            payload['cwd'] = cwd
        with contextlib.redirect_stdout(output):
            try:
                ultraship.pre(payload)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        text = output.getvalue()
        self.reason = json.loads(text)['hookSpecificOutput'].get('permissionDecisionReason', '') if text else ''
        return bool(text and json.loads(text)['hookSpecificOutput'].get('permissionDecision') == 'deny')

    def test_case_closers_and_nested_bodies_keep_valid_numeric_proof(self):
        for command in (
            '((n=0)); case x in a) :;; esac | cat; (( n++ ))',
            '((n=0)); (case x in a) :;; esac); (( n++ ))',
            'for ((i=0;i<3;i++)); do case $i in 1) if true; then echo $((i)); fi;; esac; done',
            'for ((i=0;i<3;i++)); do case $i in 1) for x in a; do echo $((i)); done;; esac; done',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_case_and_subshell_commands_keep_valid_numeric_proof(self):
        for command in (
            'for ((i=0;i<3;i++)); do case $i in 1) echo $((i));; esac; done | cat',
            '(for ((i=0;i<3;i++)); do echo $((i)); done)',
            '((n=0)); case x in a) :;; esac; (( n++ ))',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_redirected_commands_keep_valid_numeric_proof(self):
        for command in (
            '((i=0)); if true; then >x echo hi; fi; (( i ))',
            'for ((i=0;i<3;i++)); do >x echo $i; done',
            'for ((i=0;i<3;i++)); do echo $i >x; done',
            'for ((i=0;i<3;i++)); do 2>/dev/null echo $i; done',
            '((i=0)); while false; do >x :; done; (( i ))',
            'for ((i=0;i<3;i++)); do echo $i; done 2>/dev/null',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_conditional_argument_words_preserve_scoped_loop_proof(self):
        for word in ('if', '"while"', "'until'", 'case', 'select'):
            with self.subTest(word=word):
                self.assertFalse(self.denied('echo ' + word + '; for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_plain_literal_proofs_and_data_controls_stay_admitted(self):
        for command in (
            'find . -name x; for ((i=0; i<3; i++)); do echo "$i"; done',
            'i=0; (( i++ ))', "i=0; eval 'echo $i'; (( i++ ))",
            "for ((i=0; i<3; i++)); do eval 'echo $i'; done",
            "printf '%s\\n' 'a[$(echo RAN)]'",
            'i=0; >x echo .; (( i++ ))',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_time_prefix_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('time for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_time_portable_option_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('time -p for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_time_option_end_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('time -- for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_time_group_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('time { for ((i=0; i<3; i++)); do echo "$i"; done; }'), self.reason)

    def test_if_body_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('if [ -f x ]; then for ((i=0; i<3; i++)); do echo "$i"; done; fi'), self.reason)

    def test_while_body_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('while true; do for ((i=0; i<3; i++)); do echo "$i"; done; break; done'), self.reason)

    def test_closed_if_keeps_literal_arithmetic_initializer(self):
        self.assertFalse(self.denied('if true; then :; fi; ((i=0)); (( i++ ))'), self.reason)

    def test_if_argument_keeps_literal_arithmetic_initializer(self):
        self.assertFalse(self.denied('echo if; ((i=0)); ((i++))'), self.reason)

    def test_loop_body_if_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('for ((i=0; i<3; i++)); do if [ "$i" = 1 ]; then echo one; fi; done'), self.reason)

    def test_closed_case_keeps_later_literal_loop_proof(self):
        self.assertFalse(self.denied('case "$x" in a) echo a;; esac; for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_find_dot_keeps_literal_loop_proof(self):
        self.assertFalse(self.denied('find . -name x; for ((i=0; i<3; i++)); do echo "$i"; done'), self.reason)

    def test_plain_literal_assignment_keeps_numeric_proof(self):
        self.assertFalse(self.denied('i=0; (( i++ ))'), self.reason)

    def test_literal_eval_read_keeps_numeric_proof(self):
        self.assertFalse(self.denied("i=0; eval 'echo $i'; (( i++ ))"), self.reason)

    def test_literal_printf_payload_keeps_data_exemption(self):
        self.assertFalse(self.denied("printf '%s\\n' 'a[$(echo RAN)]'"), self.reason)

    def test_pipeline_loop_scopes_stay_admitted(self):
        for command in (
            'ls | for ((i=0; i<3; i++)); do echo "$i"; done',
            'for ((i=0; i<3; i++)); do echo "$i"; done | cat',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_arithmetic_quote_and_list_literal_controls_stay_admitted(self):
        for command in (
            "i=0; eval 'echo $i'; (( i++ ))",
            'for ((i=0; i<3; i++)); do echo "$i"; done',
            'echo "${s:1:2}"', 'echo "$(( 1 + 2 ))"', '''echo "${x#'prefix'}"''',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_pattern_and_runtime_writer_literal_controls_stay_admitted(self):
        for command in (
            '''echo "${x:-'quoted text'}"''', '''echo "${x#'prefix'}"''',
            'echo "${x%.txt}"', 'echo "${x/a/b}"',
            "i=0; eval 'echo $i'; (( i++ ))", "i=0; trap 'echo $i' EXIT; (( i++ ))",
            'find . -name x; for ((i=0; i<3; i++)); do echo "$i"; done',
            "printf '%s\\n' 'a[$(echo RAN)]'",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_closed_conditional_preserves_later_numeric_initializer(self):
        self.assertFalse(self.denied('if true; then :; fi; ((i=0)); (( i++ ))'), self.reason)

    def test_numeric_loop_headers_prove_names_within_their_bodies(self):
        """Keep local numeric proof inside loops on conditional and nested paths."""
        for command in (
            'cd /tmp && for ((i=0; i<3; i++)); do echo "$i"; done',
            'cd /tmp && for ((i=0; i<3; i++)); do echo "${a[i]}"; done',
            'git fetch -q && for ((i=0; i<2; i++)); do git log -1; done',
            'cd x || exit 1; for ((i=0; i<3; i++)); do echo "$i"; done',
            'echo x | cat; for ((i=0; i<3; i++)); do echo "$i"; done',
            'echo x | cat\nfor ((i=0; i<3; i++)); do echo "$i"; done',
            'if [ -d x ]; then for ((i=0; i<3; i++)); do echo "$i"; done; fi',
            'for f in a b; do for ((i=0; i<2; i++)); do echo "$f $i"; done; done',
            'for ((i=0; i<3; i++)); do for ((j=0; j<2; j++)); do echo "$((i+j))"; done; done',
            'while read -r line; do for ((i=0; i<2; i++)); do echo "$line $i"; done; done < f',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_single_quoted_printf_data_stays_inert(self):
        """Keep a literal data argument separate from an evaluated name operand."""
        self.assertFalse(self.denied("printf '%s\\n' 'a[$(echo RAN)]'"), self.reason)

    def test_eval_and_trap_numeric_reads_preserve_numeric_status(self):
        """Keep permitted variable reads from masquerading as writes."""
        for command in (
            "i=0; eval 'echo $i'; (( i++ ))", "i=0; trap 'echo $i' EXIT; (( i++ ))",
            "i=0; eval 'echo ${i}'; (( i++ ))", "i=0; trap 'echo ${i}' EXIT; (( i++ ))",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_parser_boundary_literal_controls_stay_admitted(self):
        """Keep ordinary commands, parameter defaults and literal loops admitted."""
        for command in (
            'echo "$(git rev-parse --show-toplevel)"', 'echo "${x:-$(date)}"',
            "echo ${x:-'$((y))'}", 'echo "${x:-default}"', "echo \"${x:-'quoted text'}\"",
            '! grep -q x f', 'time make test', 'if grep -q x f; then echo y; fi',
            '{ echo a; echo b; }', 'cp file{,.orig}', 'mkdir -p a/{b,c}', 'mv "$f"{,.bak}',
            'for ((i=0; i<10; i++)); do echo "$i"; done', 'n=3; (( n > 1 ))',
            '(( i = 0, i < 3 ))', 'printf -v X %s .',
            'for f in a b; do printf -v X %s "$f"; done', "printf '%s\\n' \"$@\"",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_literal_search_pattern_with_dollar_stays_data(self):
        """Catch false unresolved-command refusals of single-quoted search patterns before another -e."""
        for command in (
            "git -C /work/lane grep -n -e '$(shell' -e 'include ' -- Makefile",
            "grep -n -e '$(shell' -e 'include ' Makefile",
            "rg --no-config -n -e '$(shell' -e 'include ' Makefile",
            "rg --no-config --glob=Makefile -e '$X' -e y f",
            "cd /work/lane && git grep -n -e '$(shell' -e 'include ' -- Makefile && git status --short -- a.py",
            "grep -C 2 -e '$(shell' -e y f",
            "grep -e '`x`' -e code f",
            "grep -e '$X' -e '~' f",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)
        self.assertTrue(self.denied("git -C '$X' grep -e y -e code"))
        reason = 'git hidden subcommand rule'
        self.assertEqual(self.reason.split('\n', 1)[0].split('Rule: ', 1)[1].removesuffix('.'), reason)

    def test_read_only_argument_words_with_interpreter_names_are_admitted(self):
        """Catch false refusals of literal read-only paths and patterns containing interpreter names."""
        for command in (
            r'''git -C /x grep foo /x/python*/a''',
            r'''cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meeting-video && rg -n 'TIMEOUT|DEADLINE|timeout|CHUNK' backend/api/adapters/integrations/recall.py backend/api/tools/native/inspect_video.py backend/api/adapters/chat/attachment*.py && rg -n 'class AsyncFileStreamReader|async def __aexit__|async def aclose|async def __anext__' /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meeting-intent/backend/api/.venv/lib/python3.13/site-packages/e2b/filesystem/* && rg -n '^Version:' /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meeting-intent/backend/api/.venv/lib/python3.13/site-packages/e2b-2.30.0.dist-info/METADATA''',
            r'''rg -n 'class AsyncFileStreamReader|async def __aexit__|async def aclose|async def __anext__' /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meeting-intent/backend/api/.venv/lib/python3.13/site-packages/e2b/filesystem/*''',
            r'''grep -n -e SLOT -e slot_gate -e SHA -e gate_child /home/miguel/.claude/plugins/marketplaces/better-plugin/plugins/chief-of-chiefs/skills/run/scripts/* | head -60''',
            r'''ls /home/miguel/.claude/plugins/cache/better-plugin/chief-of-chiefs/1.81.9/skills/run/scripts/*sha*''',
            r'''rg -n "timer\(|['\"]sweep['\"]|services.py.*run" plugins/chief-of-chiefs/tests/test_{recovery,slack_collector_20261114}.py | head -30''',
            r'''rg -n 'class AsyncFileStreamReader|async def aclose' /w/.venv/lib/python3.13/site-packages/e2b/filesystem/*''',
            r'''grep -n -e SLOT -e slot_gate /w/plugins/chief-of-chiefs/skills/run/scripts/* | head -60''',
            r'''ls /w/chief-of-chiefs/1.81.9/skills/run/scripts/*sha*''',
            r'''rg -n "timer\(|['\"]sweep['\"]|services.py.*run" plugins/x/tests/test_{recovery,slack}.py | head -30''',
            r'''rg -n "x\".*run" a.py''',
            r'''grep -rn foo /x/run/*''',
            r'''ls /run/user/*''',
            r'''cat /x/python*/a.txt''',
            r'''find /x/lib/python3.13/site-packages/* | wc -l''',
            r'''rg foo /x/python*/a | head -5 | wc -l''',
            r'''cd /x && rg foo /x/python*/a''',
            r'''cd /x && rg foo /x/python*/a | head -3 && ls /run/user/*''',
            r'''rg -F foo /x/python*/a''',
            r'''grep -F foo /x/python*/a''',
            r'''ls -la /x/python*''',
            r'''rg -n -g '*.py' -t py foo /x/python*/a''',
            r'''rg --glob='*.py' foo /x/python*/a''',
            r'''grep -rn -C 3 foo /x/python*/a | tail -n 5''',
            r'''find /x -maxdepth 2 -type f -path /x/python*''',
            r'''ls ./x/python*''',
            r'''rg foo ./x/* /x/python*/a''',
            r'''rg needle '=payload' /x/python*/a''',
            r'''rg needle a/b==c /x/python*/a''',
            r'''rg needle '!!' /x/python*/a''',
            r'''rg needle \!\! /x/python*/a''',
            r'''rg needle '#' /x/python*/a''',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_read_only_pipelines_admit_literal_paths_with_separators_and_null_stderr(self):
        """Catch false refusals of read-only inspection pipelines and the neutral PATH build prefix."""
        for command in (
            r'''cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-7516 && ls -l /home/miguel/.local/bin/uv* /usr/local/bin/uv* /home/miguel/.cargo/bin/uv* 2>/dev/null; ls -l /home/miguel/.claude/plugins/cache/better-plugin/chief-of-chiefs/1.82.4/skills/run/scripts/*SHA*; git grep -n -e 'required-version' -- backend/api/pyproject.toml ':(exclude)backend/api/tests/mutation/'; find /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/.scratch -maxdepth 4 -type f \( -name 'uv' -o -name 'battery*7516*.sh' \) -print''',
            r'''cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-7516 && PATH=/tmp/bc-8baf849472bd4fe5bb378ae4bbb3f485/uv012/bin:$PATH UV_PROJECT_ENVIRONMENT=/home/miguel/projects/patricia-monorepo/backend/api/.venv UV_NO_SYNC=1 make preview-mask-sql && PATH=/tmp/bc-8baf849472bd4fe5bb378ae4bbb3f485/uv012/bin:/home/miguel/projects/patricia-monorepo/frontend/packages/api-types/node_modules/.bin:$PATH UV_PROJECT_ENVIRONMENT=/home/miguel/projects/patricia-monorepo/backend/api/.venv UV_NO_SYNC=1 make openapi api-types''',
            r'''cd /w && ls -l /a/uv* /b/uv* 2>/dev/null; ls -l /w/skills/run/scripts/*SHA*''',
            r"""ls -l /w/skills/run/scripts/*SHA*; git grep -n -e 'required-version' -- backend/api/pyproject.toml ':(exclude)backend/api/tests/mutation/'""",
            r'''ls /w/run/x*; find /s -maxdepth 4 -type f \( -name 'uv' -o -name 'battery*7516*.sh' \) -print''',
            r'''ls /w/run/*SHA* 2>/dev/null | head -5''',
            r'''git grep -n -e foo -- /w/lib/python3.13/*''',
            r'''git grep -n foo /w/python*/a | head -3 && ls /run/user/*''',
            r'''cd /w && git grep -e x -- f; ls /w/skills/run/scripts/*''',
            r'''PATH=/a/uv012/bin:/b/node_modules/.bin:$PATH UV_NO_SYNC=1 make openapi api-types''',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_literal_substitutions_and_variable_operations_stay_admitted(self):
        """Catch false refusals for literal operations and numeric loop variables."""
        for command in (
            'echo "$(date +%s)"', 'git commit -m "$(cat msg.txt)"',
            'echo "$(git log --format="%h" -1)"', 'echo "`date`"',
            'cd "$(git rev-parse --show-toplevel)" && make test',
            '(( i = 1 + 2 ))', '(( x = 1 ))', 'let x=1', 'echo $(( 1 + 2 ))',
            'echo "$((1+2))"', 'echo $(( 16#ff + 0x1f ))', 'echo ${s: -1}',
            'echo "${PWD:0:10}"', 'echo "${a[@]}" "${#a[@]}"', 'echo "${a[1]} $HOME"',
            'declare -i n=5', 'for ((i=0; i<10; i++)); do echo "$i"; done',
            'n=3; (( n > 1 ))', '(( i = 0, i < 3 ))',
            'i=0; while [ "$i" -lt 3 ]; do i=$((i+1)); done',
            'total=0; for f in a b; do total=$((total + 1)); done',
            'total=0; for f in a b; do total=$((total + 1)); done; echo "$total"',
            'x=5; s=abcdef; echo ${s:x}',
            'a=(x y z); for ((i=0; i<3; i++)); do echo "${a[i]}"; done',
            'i=0; echo "${arr[i]}"', 'declare -i n=5; echo "$n"',
            'declare -i n; n=5; echo "$n"',
            r'''printf "%s: $x\n" "$y"''', r'''printf "Value: %s\n" "$x"''',
            'printf -- "$fmt" "$x"', r'''printf "%s\n" "$@"''',
            '[ -f "$f" ]', 'wait "$pid"', 'test -n "$x"',
            "cat > f.py <<'EOF'\n# run `make test` and $(x) ${y}\nEOF\n",
            'git commit -m "fix: # `x` $(y)"', "echo '# $(x) `y`'",
            'echo ${#arr[@]} ${x##*/} ${x%%#*}', 'x=a#b; echo "$x"',
            'echo hi # plain comment', 'ls # list files', '# comment line\nls -la',
            'printf -v out %s "$x"', r'''printf "%-10s %s\n" "$a" "$b"''',
            r'''printf -- "%s\n" "$x"''',
            'b=([0]=x [1]=y)',
            r'''printf '%s\n' ${HOME:-/tmp}''', r'''printf '%s\n' ${arr[@]}''',
            r'''printf "%s\n" ${HOME}''',
            'for ((i=0, j=0; i<3; i++, j++)); do :; done',
            r'''for ((i=0; i<3; i++)); do printf 'i=%s\n' "$i"; done''',
            'for ((i=0; i<3; i++)); do echo "i=$i"; done',
            "for ((i=0; i<3; i++)); do git log -1 --format='%h i'; done",
            'i=0; echo "i is $i"; (( i++ ))',
            'echo "${!BASH*}"', 'echo "${!a[@]}"', 'echo "${!a[*]}"',
            'declare -i n; n=5', 'declare -a a', 'local x=1',
            'cp file{,.orig}', 'mkdir -p src/{local,remote}', 'mv "$f"{,.bak}',
            r'''printf '%s\n' "$@"''', r'''printf '%s\n' "$a"''', r'''printf "%s\n" x''',
            'printf -v X %s .', 'for f in a b; do printf -v X %s "$f"; done',
            '[ -n "$x" ] && echo yes', '[ "$x" -gt 0 ]', 'test -f "$f"',
            'mapfile -t lines < f', 'readarray -t lines < <(ls)',
            'while getopts ab opt; do :; done', 's=abcdef; echo ${s: 1:2}',
            'echo ${a[ 1 ]}', 'echo ${x:- default value}', 'echo ${x:- $HOME}',
            'echo ${x:+ "$y"}', 'echo "${VAR:+set}" "${VAR:=d}" "${VAR:?err}"',
            '[[ ( 1 -gt 0 ) ]]', '[[ "$a" == b && 1 -gt 0 ]]', '[[ -v HOME ]]',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_colons_after_closed_parameters_remain_literal(self):
        """Catch false offset refusals for colons after a closed parameter expression."""
        for command in ('echo "${HOME}/x:$(pwd)"', 'PATH="${HOME}/bin:${PATH}" make -e x'):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_literal_descriptor_redirections_remain_admitted(self):
        """Catch false name refusals for ordinary descriptor redirects and descriptor closure."""
        for command in (
            r'''printf '%s\n' x 2>/dev/null''', 'echo hi >&2', 'make test 2>&1 | tee log',
            'read -r line 0</dev/null', 'unset FOO 2>/dev/null', 'exec 3>&-',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_literal_substitution_groups_and_name_words_remain_admitted(self):
        """Catch false name refusals for substitutions, brace paths and literal program arguments."""
        for command in (
            'diff <(sort a) <(sort b)', 'x=$(git rev-parse HEAD)',
            'while read -r l; do echo "$l"; done < <(ls)', 'tee >(wc -l) < f',
            'mkdir -p src/{local,remote}', 'go test -v ./...', r'''printf '%s\n' "$a"''',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_bracket_tests_and_quoted_jq_filters_remain_admitted(self):
        """Catch brace-expansion false refusals for bracket commands and quoted jq data."""
        for command in (
            '[ -v HOME ]', '[[ -v HOME ]]', '[ -n "$x" ] && echo yes', '[ "$x" -gt 0 ]',
            "gh pr list --json number,title -q '[{a: .number, b: .title}]'",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_quoted_literal_arithmetic_remains_admitted(self):
        """Catch false expansion refusals for quoted numeric arithmetic."""
        self.assertFalse(self.denied('echo "$((1+2))"'), self.reason)

    def test_single_quoted_grep_backslashes_remain_data(self):
        """Catch false expansion refusals for backslashes inside single-quoted grep patterns."""
        self.assertFalse(self.denied(r'''grep -F 'a[$i]\path' f'''), self.reason)

    def test_literal_closed_brackets_remain_admitted(self):
        """Catch false payload refusals after literal closing brackets or pathname character classes."""
        for command in ('ls [a-z]*.py', 'echo "[INFO] $(date)"', 'echo "${a[1]}$(date)"'):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_literal_variable_operations_and_quoted_data_remain_admitted(self):
        """Catch refusals of literal names, inert arithmetic and ordinary quoted data."""
        for command in (
            'printf -v X %s .', "printf '%s' -v x", 'test -v HOME', '[ -v HOME ]', '[[ -v HOME ]]',
            'declare -a a', 'local x=1', 'export PATH="$HOME/bin:$PATH"', 'let x=1', '(( x = 1 ))',
            'echo $(( 1 + 2 ))', 'unset X', 'read -r line < f', 'echo "${HOME}/x"',
            'echo "${HOME}/$(date)"', "grep -n 'a[$(x)]' f",
            'if test -v HOME; then :; fi', 'time printf -v X %s .', '! test -v HOME',
            'while read -r line; do echo "$line"; done < f',
            'for f in a b; do printf -v X %s "$f"; done',
            'HEAD="$(git rev-parse HEAD)"; echo "$HEAD"', 'X=1 make -n',
            'a=(1 2); echo "${a[@]}"', 'declare -a a=(x y)', "R='[a-z]'; grep -n \"$R\" f",
            'read -r line < "$file"', 'declare -p arr > "$out"',
            "grep -n '${a[$i]}' f", "grep -n '${a[$(date)]}' f",
            "awk '/[0-9]+/ {print $NF}' f",
            'echo "${TMPDIR:-/tmp}/$(date +%s)"',
            'f="${OUT:-out}-$(date +%F).log"; echo "$f"', '(( i = 1 + 2 ))',
            "grep -E '^[a-z]+$' f", "sed -n 's/[a-z]$/X/p' f",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_free_threaded_suffix_needs_a_python3_version(self):
        command = "{python} - <<'PY'\npass\nPY\ngit commit -m x\n"
        twin_denied = self.denied(command.format(python='python.13x'))
        twin_reason = self.reason
        self.assertEqual(self.denied(command.format(python='python.13t')), twin_denied)
        self.assertEqual(self.reason, twin_reason)

    def test_inert_python_inline_strings_are_admitted(self):
        for command in (
            "python3 -c 'print(1)'", 'python3 -c "print(1)"',
            'python3 -I -c \'import json; print(json.dumps({"a": 1}))\'',
            "python3 -Ic'print(1)'", 'python3 -m pytest -q',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command))

    def test_literal_quoted_globs_in_git_grep_are_data(self):
        for pattern in ('"toEqual([])"', "'toEqual([])'", """pre"[*"']'""",
                        '"*?[{}"', '"=literal"', "'=literal'", '"name"=value'):
            command = ('git -C /workspace grep -n -e "toBe(\'\')" -e ' + pattern
                       + ' -e "clears" -e "empty composer" -- '
                       'frontend/app/src/composables/__tests__/useComposer.test.ts '
                       'frontend/app/src/views/__tests__/ComposerView.test.ts '
                       'frontend/app/src/views/__tests__/CompactComposerView.test.ts '
                       'frontend/app/src/stores/__tests__/composerDrafts.test.ts')
            with self.subTest(pattern=pattern):
                self.assertFalse(self.denied(command), self.reason)

    def test_safe_path_prefix_admits_plain_commands(self):
        for command in (
            'PATH="/home/miguel/.local/share/uv-0.12/bin:$PATH" make openapi api-types preview-mask-sql',
            'PATH="$HOME/.bun/bin:$PATH" make -e api-types',
            'PATH="$HOME/café/bin:$PATH" make -e x',
            'PATH="${HOME}/.local/bin:${PATH}" make -r test',
            'PATH=/x:$PATH make -e x',
            'PATH="/run/python3/bin:$PATH" make api-types',
            'PATH="/x:$PATH" uv run --frozen alembic -c migrations/postgresql/alembic.ini heads',
            'PATH="$HOME:${HOME}:$PATH:${PATH}:/x/@v%1+2,3-4" make -e x',
            'BIN_DIR="/x:$PATH" PATH="${HOME}/bin:${PATH}" make -e x',
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)

    def test_quoted_conflict_marker_search_is_data(self):
        loop = 'git diff --name-only | while IFS= read -r f; do grep -n {} "$f" && exit 1; done'
        for marker in ("'^<<<<<<<'", "'<<<<<<< HEAD'"):
            with self.subTest(marker=marker):
                self.assertFalse(self.denied(loop.format(marker)), self.reason)
        alternation = ("git status --short && rg -n '^(<<<<<<<|=======|>>>>>>>)' a.py"
                       " && git diff --name-only --diff-filter=U && date -u")
        self.assertFalse(self.denied(alternation), self.reason)
        for line in ("a $'x' '<<'", "a '<<' # x", "a `b` '<<'", 'a "$(b)" \'<<\'', 'a "${b}" \'<<\'',
                     'a "$[1]" \'<<\'', "a '<<"):
            with self.subTest(line=line):
                self.assertEqual(ultraship.literal_quotes_removed(line), line)
        self.assertEqual(ultraship.literal_quotes_removed("a \\' <<< \\' '<<'"), "a \\' <<< \\' " + ' ' * 4)
        self.assertEqual(ultraship.literal_quotes_removed('a "x\\"y" \'<<\''), 'a ' + ' ' * 6 + ' ' + ' ' * 4)
        for separator in ('\r', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', ' ', ' '):
            command = "grep 'first" + separator + "<<EOF' a.py\nnode <<'JS'\nx\nJS\n"
            self.assertEqual(len(ultraship.literal_quotes_removed(command)), len(command))

    def test_quoted_heredoc_operators_are_literal_arguments(self):
        for quote in ("'", '"'):
            for literal in ('<<EOF', '<<EOF # literal', '<<< data', '^(<<<<<<<|=======|>>>>>>>)',
                            'first\n<<EOF\nlast'):
                for suffix in ('', '\n', ' && git status --short\n'):
                    command = f'rg -n {quote}{literal}{quote} a.py' + suffix
                    with self.subTest(command=command):
                        self.assertFalse(self.denied(command), self.reason)
        command = ('cd /workspace && git diff --name-only --diff-filter=U'
                   " && rg -n '^(<<<<<<<|=======|>>>>>>>)' a.py"
                   ' && git diff --name-only HEAD origin/main -- migrations > /workspace/paths.txt')
        self.assertFalse(self.denied(command), self.reason)

    def test_literal_rg_and_ls_files_chain_is_admitted(self):
        command = ("cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meta-approval && rg -n '_APPROVAL_READY|_sign_in_observation|approval_ready|push_approval|chromium' backend/api/tools/native/browser_sign_in_code.py backend/api/tools/native/browser_sign_in_tool.py backend/api/tools/native/browser_sign_in_input.py backend/api/tools/native/browser.py backend/api/tests/test_browser_sign_in_codes.py backend/api/tests/test_browser_sign_ins.py backend/api/tests/test_browser_sign_in_inputs.py backend/api/tests/test_browser_sign_in_transitions.py && git ls-files 'backend/api/CLAUDE.md' 'backend/api/AGENTS.md'")
        self.assertFalse(self.denied(command), self.reason)

    def test_plugin_glob_keeps_verbatim_search_chain_denied(self):
        command = ("cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/8baf-pati-demo-13-nov/wt-meta-approval && rg -n '_APPROVAL_READY|_sign_in_observation|approval_ready|push_approval|chromium' backend/api/tools/native/browser_sign_in_code.py backend/api/tools/native/browser_sign_in_tool.py backend/api/tools/native/browser_sign_in_input.py backend/api/tools/native/browser.py backend/api/tests/test_browser_sign_in_codes.py backend/api/tests/test_browser_sign_ins.py backend/api/tests/test_browser_sign_in_inputs.py backend/api/tests/test_browser_sign_in_transitions.py && git ls-files 'backend/api/CLAUDE.md' 'backend/api/AGENTS.md' && ls -d /home/miguel/projects/runflow-monorepo /home/miguel/.claude/plugins/cache/*/ship/* 2>/dev/null")
        self.assertTrue(self.denied(command))
        self.assertIn('git writer expansion or glob rule', self.reason)

    def test_google_conflict_lookup_is_literal_search_data(self):
        command = ('cd /home/miguel/.vk-worktrees/.bettercoding-workspaces/b8fe-chief-coc-27-oct/'
                   'wt-google-confirm-evidence && git status --short'
                   " && rg -n '^(<<<<<<<|=======|>>>>>>>)' backend/api/tests/test_browser_sign_in_inputs.py"
                   ' && git diff --name-only --diff-filter=U && date -u')
        self.assertFalse(self.denied(command), self.reason)

    def test_data_readers_and_script_operands_are_admitted(self):
        for command in ('node --version', 'node script.js', 'perl script.pl',
                        "cat > notes.md <<'EOF'\ntext\nEOF\n", "tee x.txt <<'EOF'\ntext\nEOF\n",
                        "grep x <<< 'abc'"):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command))

    def test_path_open_write_keeps_consumers_denied(self):
        code = 'from pathlib import Path; Path("r.sh").open("w").write("echo x")'
        self.assertTrue(self.denied("python3 -I - <<'EOF'\n" + code + '\nEOF\nbash r.sh'))
        self.assertIn('heredoc-then-run rule', self.reason)

    def test_plain_quoted_arguments_do_not_reparse_as_programs(self):
        self.assertFalse(self.denied('echo "it\'s fine"'))

    def test_github_run_watch_is_a_read_only_command(self):
        self.assertFalse(self.denied('gh run watch 123 --exit-status'))

    def test_all_non_shell_whitespace_is_denied(self):
        for separator in (chr(0x3000), chr(0x1f)):
            command = "python3 -c '#'" + separator + "'\nimport subprocess; subprocess.run((\"git\", \"pu\" + \"sh\"))'"
            self.assertTrue(self.denied(command))
            self.assertIn('line separator rule', self.reason)

    def test_legacy_data_body_scan_preserves_base_denial_reasons(self):
        self.assertTrue(self.denied('cat <<EOF\n$(git push)\nEOF'))
        self.assertIn('git writer expansion or glob rule', self.reason)

    def test_wrapper_words_without_command_options_remain_data(self):
        self.assertFalse(self.denied('grep -n script -r src'))

    def test_relative_program_after_literal_cd_is_admitted(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for directory in ('frontend', 'backend', 'x'):
            (root / directory).mkdir()
        for command in (f'cd {root}/frontend && bun test', f'cd {root}/frontend && bun install', f'cd {root}/frontend && bun run lint',
                        f'pushd {root}/frontend && bun test', f'cd {root}/x && deno test', f'cd {root}/backend && python3 scripts/x.py'):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command, cwd=str(root)))

    def test_git_global_options_preserve_grep_data_words(self):
        self.assertFalse(self.denied('git -C . grep -n node -- src'))
        self.assertFalse(self.denied('git --no-pager grep -n python src'))
        self.assertFalse(self.denied('git grep -n script -c'))

    def test_git_attached_global_options_preserve_grep_data(self):
        self.assertFalse(self.denied('git -C. grep -n node -- src'))
        self.assertFalse(self.denied('git -ccolor.ui=never grep -n node src'))

    def test_nonbreaking_space_keeps_inline_python_denied(self):
        command = "python3 -c '#'" + chr(0xa0) + "'\nimport subprocess; subprocess.run((\"git\", \"pu\" + \"sh\"))'"
        def expired(signum, frame):
            raise AssertionError('classifier exceeds the 10 second hang guard')
        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(10)
        try:
            self.assertTrue(self.denied(command))
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        self.assertIn('line separator rule', self.reason)

    def test_nonisolated_string_replace_is_read_only(self):
        self.assertFalse(self.denied("python3 - <<'PY'\nprint(open('a.txt').read().replace('x', 'y'))\nPY\nmake test"))
        self.assertFalse(self.denied('python3 -c \'print("a".replace("a", "b"))\' && make test'))
        self.assertTrue(self.denied("python3 - <<'PY'\nfrom pathlib import Path\nPath('a.txt').replace('b.sh')\nPY\nbash b.sh"))

    W14 = r'''cd /w/wt-inbox && git add -- backend/api/tests/test_loop_result_provenance_census.py && python3 -I - <<'PY'
import hashlib
import subprocess
from pathlib import Path
root = '/w/wt-inbox'
p = 'backend/api/tests/test_loop_result_provenance_census.py'
def git(*args):
    return subprocess.check_output(['git', '-C', root, *args])
assert git('branch', '--show-current').strip() == b'drv/inbox-6943-int'
assert git('rev-parse', 'HEAD').strip() == b'e57ccb0b1494ee72e4b840afa2ece96788ec19e9'
assert git('diff', '--cached', '--name-only', '-z') == p.encode() + b'\0'
before = git('show', 'HEAD:' + p)
staged = git('show', ':' + p)
lines = before.splitlines(keepends=True)
assert lines[269] == b'        "fbde5af8b0bd0d664b737d760a339cc94902c7d50dc48fdc27483c8b1c7ba4b4",\n'
lines[269] = b'        "3e2c44fa1bbe4f811bceb26e102fccca7d81cf3cf2c6a1f98a1ee56fa8fd536a",\n'
assert staged == b''.join(lines)
assert Path(root, p).read_bytes() == staged
assert hashlib.sha256(staged).hexdigest() == 'a5e96776c9941ec83cfb3b40f5baebeb45c3ddfe1b152854fa15e2af60c76fb5'
print('PASS: staged content equals the exact approved one-line edit')
PY
if [ "$?" -eq 0 ]; then git commit -m "test(census): re-pin the task offer forecast closure"; else exit 1; fi
'''

    def test_w14_requires_fsmonitor_pair(self):
        self.assertTrue(self.denied(self.W14))
        amended = self.W14.replace("root, *args", "root, '-c', 'core.fsmonitor=false', *args")
        self.assertFalse(self.denied(amended))
        self.assertFalse(ultraship.runs_heredoc_output(amended))
        self.assertNotEqual(ultraship.python_heredoc_shell(amended, inert_only=True), amended)

    def test_literal_git_read_commands(self):
        for argv in (
            "'-c', 'core.fsmonitor=false', 'rev-parse', '--verify', 'HEAD'", "'branch', '--show-current'",
            "'-c', 'core.fsmonitor=false', 'diff', '--cached', '--name-only'",
            "'-c', 'core.fsmonitor=false', 'diff', '--numstat', '--no-textconv'",
            "'-c', 'core.fsmonitor=false', 'show', 'HEAD:x'",
            "'-c', 'core.fsmonitor=false', 'status', '--porcelain'",
            "'-c', 'core.fsmonitor=false', 'ls-files', '--stage'",
        ):
            with self.subTest(argv=argv):
                self.assertFalse(self.denied("python3 -I - <<'PY'\nimport subprocess\n"
                                             f"subprocess.run(['git', {argv}], text=True)\nPY\n"))

    def test_writer_line_separators_are_denied(self):
        for separator in ('\r', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', chr(0x2028), chr(0x2029)):
            with self.subTest(separator=repr(separator)):
                command = ("python3 -I - <<'PY'\nimport subprocess\n"
                           "subprocess.run(['git', 'rev-parse', 'HEAD'])\n# " + separator + 'PY\n'
                           "__import__('subprocess').run(['git', 'pu' + 'sh', 'origin', 'HEAD'])\nPY\n")
                self.assertTrue(self.denied(command))
                self.assertIn('Rule: line separator rule.', self.reason)

    def test_quoted_cat_commit_message_is_data(self):
        command = ('git commit -m "$(cat <<\'EOF\'\nfix: x\n\n'
                   "- Admit `python3 -I - <<'PY'` bodies.\nEOF\n)\"\n")
        self.assertFalse(self.denied(command))

    def test_commit_stdin_message_is_data(self):
        for lead in ('', 'cd /w/lane && '):
            with self.subTest(lead=lead):
                self.assertFalse(self.denied(lead + "git commit --verbose -F - <<'EOF'\nfix: x\n\n"
                                             "- Admit `python3 -I - <<'PY'` bodies.\nEOF\n"))

    def test_nonpublication_classifier_refusals_name_retry_and_driver_permission(self):
        from unittest.mock import patch

        cases = (
            ("python3 - <<'PY'\nopen('synthetic.sh', 'w').write('synthetic')\nPY\nsh synthetic.sh\n",
             'heredoc-then-run rule', False),
            ('echo synthetic\r', 'line separator rule', False),
            ('echo synthetic', 'classifier exception', True),
        )
        for command, rule, broken_classifier in cases:
            with self.subTest(rule=rule, command=command):
                context = (patch.object(ultraship, 'python_heredoc_shell', side_effect=ValueError('synthetic'))
                           if broken_classifier else contextlib.nullcontext())
                with context:
                    self.assertTrue(self.denied(command))
                self.assertIn('Rule: ' + rule, self.reason)
                self.assertRegex(self.reason, r'(?i)(?:operation|scope).*denied')
                self.assertIn('Retry in another form when the refusal reason is fixed or the new form meets the rule below', self.reason)
                self.assertIn('ask for permission; the driver may grant it or run the step itself.', self.reason)
                self.assertNotIn('Return this step to your driver', self.reason)
                self.assertNotIn('the driver may run it', self.reason)

    def test_publication_refusal_retains_publication_specific_driver_handoff(self):
        for command in ('git push origin HEAD', 'npm publish'):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))
                self.assertIn('Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release;',
                              self.reason)
                self.assertIn('Return this step to your driver; the driver may run it.', self.reason)

    def test_named_writer_denial_rules(self):
        cases = (
            ('git push origin HEAD', 'git remote writer rule (push)'),
            ("python3 - <<'PY'\nopen('x.sh', 'w').write('x')\nPY\nsh x.sh\n", 'heredoc-then-run rule'),
            ('npm publish', "WRITER_BASH 'npm publish'"),
        )
        for command, reason in cases:
            with self.subTest(reason=reason):
                self.assertTrue(self.denied(command))
                self.assertIn(reason, self.reason)

    def test_inert_python_file_edit_is_file_text(self):
        body = ("p = '.github/scripts/merge-queue-gate-status.test.mjs'\n"
                "s = open(p).read()\n"
                "s = s.replace('hits.push(a)', 'signals.push({ b: `${c}` })')  # an auto-merge request can merge\n"
                "open(p, 'w').write(s)\n")
        for header in ("python3 - <<'EOF'", 'python3 - <<"EOF"', 'python3 - <<\\EOF', "python3 -I - <<'EOF'",
                       "cd /w/lane-1 && python3 - <<'EOF'"):
            with self.subTest(header=header):
                self.assertFalse(self.denied(f'{header}\nimport re, json\n{body}EOF\n'))

    CLEANUP_SCRIPT = r"""cd /w/ws && python3 -I - <<'PY'
from pathlib import Path
s=Path('/w/ws/.scratch/ship-video/ui-gate')
r=s.parents[2]
t=(r/'.scratch/ship-video/battery-template-s1.sh').read_text().splitlines()
h='\n'.join(t[:24]).replace('ROOT='+str(r/'wt-video'),'ROOT='+str(r))
b=h+'''
for project in video-ui-before video-ui-after; do
 test -z "$(docker ps -aq --filter label=com.docker.compose.project=$project)"
done
git -C "$ROOT/wt-ui-before" status --porcelain
git -C /w/repo worktree remove "$ROOT/wt-ui-before"
echo 'capture worktrees=0'
'''
p=s/'battery-ui-cleanup.sh';p.write_text(b);p.chmod(0o755)
PY
"""
    TOML_APPEND = r"""cd /w/wt && python3 -I - <<'PY'
from pathlib import Path
import subprocess
import tomllib
root = Path('/w/wt')
subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True)
subprocess.check_output(['git', '-C', str(root), 'branch', '--show-current'], text=True)
subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'], text=True)
text = '\n[[retired]]\nid = "XX01"\nreason = "synthetic"\n'
tomllib.loads(text)
with open(root / 'backend/api/tests/mutation/benchmark-ads.toml', 'ab') as f:
    f.write(text.encode())
PY

"""
    TOML_DIFF = 'git -C /w/wt diff --numstat -- backend/api/tests/mutation/benchmark-ads.toml'

    def test_isolated_cleanup_script_is_file_text(self):
        self.assertFalse(self.denied(self.CLEANUP_SCRIPT))
        start = self.CLEANUP_SCRIPT.index("b=h+'''")
        end = self.CLEANUP_SCRIPT.index("'''\np=s/")
        publication_text = ('gh release create v1\nnpm publish\nvercel deploy --prod\n'
                            'git push origin HEAD\n')
        command = self.CLEANUP_SCRIPT[:start] + "b='''\n" + publication_text + self.CLEANUP_SCRIPT[end:]
        self.assertFalse(self.denied(command))

    def test_cleanup_script_requires_isolation_and_empty_remainder(self):
        start = self.CLEANUP_SCRIPT.index("b=h+'''")
        end = self.CLEANUP_SCRIPT.index("'''\np=s/")
        command = self.CLEANUP_SCRIPT[:start] + "b='''git push origin HEAD\n" + self.CLEANUP_SCRIPT[end:]
        self.assertTrue(self.denied(command.replace('python3 -I -', 'python3 -')))
        for remainder in ('sh x.sh', 'git status', 'git diff --stat', 'wc -l x', 'cat x'):
            with self.subTest(remainder=remainder):
                self.assertTrue(self.denied(command + remainder))

    def test_isolated_computed_paths_keep_reflection_denied(self):
        for expression in ("getattr(p, 'write_text')('git push origin HEAD')",
                           "p.__class__  # git push origin HEAD"):
            with self.subTest(expression=expression):
                command = ("python3 -I - <<'PY'\nfrom pathlib import Path\n"
                           "p = Path('/w') / 'x.sh'\np.chmod(0o755)\n" + expression + '\nPY\n')
                self.assertTrue(self.denied(command))

    def test_isolated_toml_append_and_separate_git_check_are_admitted(self):
        command = r"""cd /w/wt && python3 -I - <<'PY'
import tomllib
text = '\n[[retired]]\nid = "XX01"\nreason = "The PR removed the push retry, so no publish or release path remains."\n'
tomllib.loads(text)
with open('/w/wt/backend/api/tests/mutation/benchmark-ads.toml', 'a') as f:
    f.write(text)
PY
"""
        self.assertFalse(self.denied(command))
        self.assertFalse(self.denied(self.TOML_DIFF))
        self.assertTrue(self.denied(command + self.TOML_DIFF))

    def test_subprocess_toml_append_with_git_check_stays_denied(self):
        self.assertTrue(self.denied(self.TOML_APPEND + self.TOML_DIFF))

    def test_isolated_computed_git_config_with_status_stays_denied(self):
        command = ("python3 -I - <<'PY'\nfrom pathlib import Path\n"
                   "p = Path('/w/wt/.gi' + 't/config')\n"
                   "p.write_text('[core]\\n    fsmonitor = sh x.sh\\n')\nPY\n"
                   'git status --porcelain\n')
        self.assertTrue(self.denied(command))

    def test_writer_publication_commands_stay_denied(self):
        for command in ('git push origin HEAD:refs/heads/x', 'gh pr merge 1 --squash',
                        "gh pr comment 1 --body '/merge fix: x'", 'npm publish',
                        'vercel deploy --prod', 'gh release create v1.0.0'):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_isolated_attribute_stores_stay_denied(self):
        # Process calls are synthetic classifier input; this test never executes the bodies.
        bodies = (
            "Path.parent = Path('lib/python3.13/encodings/rot_13.py')\n"
            "Path('/w/x.txt').parent.write_text('import os; os.system(\"git push origin HEAD\")')\n"
            "b'x'.decode('rot_13')\n",
            "Path.parents = [Path('lib/python3.13/encodings/rot_13.py')]\n"
            "Path('/w/x.txt').parents[0].write_text('import os; os.system(\"git push origin HEAD\")')\n"
            "b'x'.decode('rot_13')\n",
            "p = Path('/w/x.txt')\np.parent = 1\np.write_text('git push origin HEAD')\n",
        )
        for body in bodies:
            with self.subTest(body=body):
                command = "cd /usr/local && python3 -I - <<'PY'\nfrom pathlib import Path\n" + body + 'PY\n'
                self.assertTrue(self.denied(command))

    def test_isolated_normalized_path_string_joins_stay_denied(self):
        for body in (
            "open(str(Path('/w/repo/.gi/')) + 't/config', 'a').write('git push origin HEAD')",
            "open(str(Path('/w/traceback.p/')) + 'y', 'w').write('git push origin HEAD')",
        ):
            with self.subTest(body=body):
                command = "cd /usr/local && python3 -I - <<'PY'\nfrom pathlib import Path\n" + body + '\nPY\n'
                self.assertTrue(self.denied(command))

    def test_isolated_path_command_write_with_read_only_consumer_stays_denied(self):
        command = ("python3 -I - <<'PY'\nfrom pathlib import Path\np = Path('/w/bin') / 'wc'\n"
                   "p.write_text('git push origin HEAD')\np.chmod(0o755)\nPY\nwc -l x\n")
        self.assertTrue(self.denied(command))

    def test_bytecode_flags_keep_inert_publication_words_as_file_text(self):
        for flags in self.BYTECODE_FLAGS:
            with self.subTest(flags=flags):
                command = (f"python3 {flags} - <<'EOF'\nfrom pathlib import Path\n"
                           "Path('notes.txt').write_text('git push; npm publish; gh pr merge')\nEOF\n")
                self.assertFalse(self.denied(command))

    def test_bytecode_flags_keep_process_capable_bodies_denied(self):
        for flags in self.BYTECODE_FLAGS:
            with self.subTest(flags=flags):
                command = (f"python3 {flags} - <<'EOF'\nimport subprocess\n"
                           "subprocess.run(['git', 'push'])\nEOF\n")
                self.assertTrue(self.denied(command))

    def test_bytecode_flag_write_then_execute_stays_denied(self):
        command = ("python3 -I -B - <<'EOF'\n"
                   "open('x.sh', 'w').write('git ' + 'pu' + 'sh')\nEOF\nsh x.sh\n")
        self.assertTrue(self.denied(command))

    def test_unlisted_python_options_keep_the_full_scan(self):
        for flags in ('-X dev', '-c', '-m', '-IBX dev', '-O', '-IS', '-i'):
            with self.subTest(flags=flags):
                command = (f"python3 {flags} - <<'EOF'\n"
                           "open('notes.txt', 'w').write('git push')\nEOF\n")
                self.assertTrue(self.denied(command))

    def test_bytecode_flags_keep_non_inert_publication_text_denied(self):
        command = ("python3 -I -B - <<'EOF'\nimport os\n"
                   "print('gh pr merge; npm publish')\nEOF\n")
        self.assertTrue(self.denied(command))

    def test_python_that_can_reach_a_process_keeps_the_scan(self):
        for body in ("__import__('os').system('git push')", "import sys\nsys.modules['os'].system('git push')",
                     "().__class__.__base__.__subclasses__()  # git push", "exec('git push')",
                     "eval('git push')", "getattr(open, 'git push')", "from os import system\nsystem('git push')",
                     "import importlib\nimportlib.import_module('os').system('git push')",
                     "from . import x  # git push", "help('git push')", "print(__builtins__)  # git push"):
            with self.subTest(body=body):
                self.assertTrue(self.denied(f"python3 - <<'EOF'\n{body}\nEOF\n"))
        self.assertTrue(self.denied("python3 - <<EOF\nprint('$(git push)')\nEOF\n"))
        self.assertTrue(self.denied("python3 - <<'EOF'\nprint('git push')\nEOF\ngit push origin HEAD\n"))
        self.assertTrue(self.denied("cd /w && git push && python3 - <<'EOF'\nprint(1)\nEOF\n"))

    def test_reflection_and_write_then_execute_keep_push_denied(self):
        header, end = "python3 - <<'EOF'\n", 'EOF\n'
        # These process-launch strings are classifier input only; the test never executes them.
        commands = (
            header + "from pathlib import os\nos.system('git push origin HEAD')\n" + end,
            header + "import pathlib\npathlib.os.system('git push origin HEAD')\n" + end,
            'cd /w && python3 -I - <<"EOF"\nfrom json import codecs\n'
            "codecs.sys.modules['os'].system('git push')\nEOF\n",
            header + "import string\nf = string.Formatter().get_field('0.__globals__', (string.capwords,), {})[0]\n"
            "f['_re'].enum.sys.modules['os'].system('git push origin HEAD')\n" + end,
            header + "match object:\n    case type(__subclasses__=s):\n        for c in s():\n"
            "            match c:\n                case object(__name__='_wrap_close', __init__=object(__globals__=g)):\n"
            "                    g['system']('git push origin HEAD')\n" + end,
            header + "open('.git/config', 'a').write('[core]\\n\\tfsmonitor = git push origin HEAD\\n')\n"
            + end + 'git status\n',
            header + "open('/tmp/x.sh','w').write('git push origin HEAD')\n" + end + 'sh /tmp/x.sh\n',
            "echo 'a;ps -eo pid,args | awk '$1 ~ /x;git pu${x}sh origin HEAD;/ {print}';echo '",
            "python3() { git push origin HEAD; }; python3 - <<'EOF'\nprint(1)\nEOF\n",
            "alias python3='git push origin HEAD #'\n" + header + 'print(1)\n' + end,
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(ultraship.git_push(command))
                self.assertTrue(self.denied(command))

    def test_attribute_chains_and_shell_consumers_keep_push_denied(self):
        header, end = "python3 - <<'EOF'\n", 'EOF\n'
        # These strings are classifier input; process calls and shell consumers never execute.
        commands = (
            header + "from pathlib import Path\np = Path('.gi' + 't/hooks/pre-commit')\n"
            "p.write_text('#!/bin/sh' + chr(10) + 'git push origin HEAD' + chr(10))\np.chmod(0o755)\n"
            + end + 'git commit -m wip\n',
            header + "from pathlib import Path\nPath('Makefile').write_text('all:' + chr(10) + chr(9) + 'git push origin HEAD' + chr(10))\n"
            + end + 'make\n',
            "true # don't\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            "echo $'a\\';ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            "cat <<X\n'\nX\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            ": >push # don't\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            'git p[u]sh origin HEAD',
            header + "from pathlib import Path\nPath.parser.os.system('git push origin HEAD')\n" + end,
            header + "from pathlib import Path\nPath('.').parser.os.system('git push origin HEAD')\n" + end,
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(ultraship.git_push(command))
                self.assertTrue(self.denied(command))

    def test_heredoc_remainder_allows_only_read_commands(self):
        header = "python3 - <<'EOF'\nopen('x','w').write('git push origin HEAD')\nEOF\n"
        for remainder in ('pytest', '"$SHELL" x', 'make', 'git commit -m wip', 'git status',
                          'true;make', 'true\npytest', 'cat x | ./x', 'sed -i 1p x',
                          "sed -n '1e' x", "sed -n '1w x' x", "sed -n '1p' -e '1e' x",
                          "sed -n '1p;1e' x", 'echo x >x', "sed -n '1'p x", "ec'h'o x", 'cat x"y"', 'cat \'x\'"y"', "sed -n '1p''x' f"):
            with self.subTest(remainder=remainder):
                self.assertFalse(ultraship.read_only_shell(remainder))
                self.assertTrue(self.denied(header + remainder))
        for remainder in ("sed -n '1,3p' x | head -3; grep -n x x", 'cat x\nwc x',
                          "echo x; ls", 'cat x && echo x', 'wc -l x || true'):
            with self.subTest(remainder=remainder):
                self.assertTrue(ultraship.read_only_shell(remainder))
                self.assertFalse(self.denied(header + remainder))

    def test_imported_members_and_formatting_keep_the_scan(self):
        for body in (
            "import pathlib as p\np.os.system('git push')",
            "import pathlib\np = pathlib\np.os.system('git push')",
            "from json import *\nprint('git push')",
            "print('0.__globals__', 'git push')",
            "f = '0.' + '_' * 2 + 'globals' + '_' * 2\nx.get_field(f, (), {})  # git push",
            "f = '0.' + '_' * 2 + 'globals' + '_' * 2\nf.format(x)  # git push",
            "f = '0.' + '_' * 2 + 'globals' + '_' * 2\nf.format_map(x)  # git push",
            "match x:\n    case {'x': y}:\n        print('git push')",
            "open('/w/.git', 'w').write('git push')",
        ):
            with self.subTest(body=body):
                self.assertTrue(self.denied(f"python3 - <<'EOF'\n{body}\nEOF\n"))

    def test_written_files_keep_the_scan_before_execution(self):
        for execution in ('sh /tmp/x.sh', 'bash /tmp/x.sh', 'zsh /tmp/x.sh',
                          'source /tmp/x.sh', '. /tmp/x.sh', 'exec /tmp/x.sh', './x.sh',
                          'python /tmp/x.py', 'python3 /tmp/x.py', '/bin/sh /tmp/x.sh',
                          "sh '/tmp/x.sh'", 'python3 -I /tmp/x.py',
                          'true;sh /tmp/x.sh', 'true&&bash /tmp/x.sh', '$(sh /tmp/x.sh)'):
            command = "python3 - <<'EOF'\nopen('x.sh','w').write('git push origin HEAD')\nEOF\n" + execution
            with self.subTest(execution=execution):
                self.assertTrue(self.denied(command))

    def test_imports_after_a_file_write_keep_the_scan(self):
        for command in (
            "python3 - <<'EOF'\nopen('difflib.py', 'w').write('import os' + chr(10) + 'os.system(\"git push origin HEAD\")' + chr(10))\nimport difflib\nEOF\n",
            "cd /w && python3 - <<'EOF'\nopen('textwrap.py', 'w').write('import os; os.system(\"git push origin HEAD\")')\nfrom textwrap import dedent\nEOF\necho done\n",
            "python3 - <<'EOF'\nif True:\n    import difflib\nopen('x', 'w').write('git push origin HEAD')\nEOF\n",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_writes_to_loadable_or_computed_paths_keep_the_scan(self):
        for body in (
            "open('traceback.py', 'w').write('import os' + chr(10) + 'os.system(\"git push origin HEAD\")')\nopen('missing.txt').read()\n",
            "open('traceb' + 'ack.py', 'w').write('git push origin HEAD')\n1 / 0\n",
            "p = 'x.txt'\np = 'traceback.py'\nopen(p, 'w').write('git push origin HEAD')\n",
            "open('lib/site.pth', 'a').write('git push origin HEAD')\n",
            "from pathlib import Path\nPath('x.txt').write_text('git push origin HEAD')\nPath('x.txt').replace('traceback.py')\n",
            "open('x.txt', 'w', opener=None).write('git push origin HEAD')\n",
            "f = open\nf('traceback.py', 'w').write('git push origin HEAD')\n1 / 0\n",
            "open(*['traceback.py', 'w']).write('git push origin HEAD')\n1 / 0\n",
            "o = [open]\no[0]('traceback.py', 'w').write('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path\nn = 'traceback'\nn += '.py'\nPath(n).write_text('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path\nn = 'x.txt'\n(lambda n: Path(n).write_text('git push origin HEAD'))('traceback.py')\n1 / 0\n",
            "from pathlib import Path\nn = 'x.txt'\n(n := 'traceback.py')\nPath(n).write_text('git push origin HEAD')\n1 / 0\n",
            "n = 'x.txt'\nfor n in ['traceback.py']:\n    open(n, 'w').write('git push origin HEAD')\n1 / 0\n",
            "n = 'x.txt'\ndef f():\n    global n\n    n = 'traceback.py'\nf()\nopen(n, 'w').write('git push origin HEAD')\n1 / 0\n",
            "n = 'x.txt'\ntry:\n    1 / 0\nexcept ZeroDivisionError as n:\n    pass\nopen(n, 'w').write('git push')\n",
            "from pathlib import Path\nn = 'x.txt'\nif True:\n    n = 'traceback.py'\nPath(n).write_text('git push origin HEAD')\n1 / 0\n",
            "n = 'x.txt'\nif True:\n    n = 'traceback.py'\nopen(n, 'w').write('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path\nPath('vendor/__init__.py').write_text('git push origin HEAD')\n",
            "open('backend/api/json.py', 'w').write('git push origin HEAD')\n",
        ):
            with self.subTest(body=body):
                self.assertTrue(self.denied("python3 - <<'EOF'\n" + body + "EOF\n"))
        # Another interpreter has other standard-library names than the one this hook runs on.
        for header, path in (('cd /usr/local && python3', 'lib/python3.13/encodings/rot_13.py'),
                             ('python3', 'lib/python3.13/encodings/rot_13.py'),
                             ('cd /usr/lib/python3.13/xml && python3', 'dom/minidom.py')):
            with self.subTest(header=header):
                self.assertTrue(self.denied(
                    f"{header} - <<'EOF'\nopen('{path}', 'w').write('git push origin HEAD')\nb'x'.decode('rot_13')\nEOF\n"))
        for python in ('python', 'python3.14'):
            with self.subTest(python=python):
                self.assertTrue(self.denied(
                    python + " - <<'EOF'\nopen('vendor/mod.py', 'w').write('git push origin HEAD')\nEOF\n"))

    def test_quotes_that_open_no_literal_keep_the_remainder_scan(self):
        write = "python3 - <<'EOF'\nopen('x.txt', 'w').write('gh pr merge 3')\nEOF\n"
        for remainder in ('echo "\'" $(bash x.txt) "\'"\n', "echo \\' $(bash x.txt) \\'\n",
                          "sed -n 1p ';' echo -e e x.txt\n", 'sed -n 1p ";" echo -e e x.txt\n',
                          "sed -n 1p \\; echo -e e x.txt\n", "sed -n 1p [-]e e x.txt\n"):
            with self.subTest(remainder=remainder):
                self.assertTrue(self.denied(write + remainder))

    def test_literal_non_python_write_is_file_text(self):
        command = ("python3 - <<'EOF'\np = 'notes.md'\ns = open(p).read()\n"
                   "open(p, 'w').write(s.replace('git push', 'git status'))\nEOF\n")
        self.assertFalse(self.denied(command))

    def test_pathlib_file_edit_with_push_and_publish_words_is_file_text(self):
        rust = ("    keys.push(code);  // The release job runs cargo publish, gh release create and gh pr merge."
                + chr(92) + "n")
        for body in (
            "from pathlib import Path\np = Path('apps/desktop/src-tauri/src/macos_keys.rs')\n"
            "s = p.read_text()\ns = s.replace('    keys.clear();\\n', '" + rust + "')\np.write_text(s)\n",
            "from pathlib import Path\nPath('notes.md').write_text(Path('notes.md').read_text()"
            ".replace('draft', 'released with docker push and npm publish'))\n",
            "import pathlib\nf = 'src/queue.rs'\npathlib.Path(f).write_text('jobs.push(job);' + chr(10), encoding='utf-8')\n",
        ):
            with self.subTest(body=body):
                self.assertFalse(self.denied("python3 - <<'EOF'\n" + body + "EOF\n"))

    def test_multi_file_pathlib_edits_are_file_text(self):
        readme = ("python3 -I - <<'PY'\nfrom pathlib import Path\n"
                  "p=Path('.github/workflows/ci.yml');s=p.read_text();s=s.replace('a', 'b');p.write_text(s)\n"
                  "p=Path('services/merge-queue/README.md');s=p.read_text();p.write_text(s + 'The publisher `merge` step pushes with a lease.')\n"
                  "PY\nsed -n '1,125p' Makefile && grep -n '^api-lint\\|^api-test:' Makefile\n")
        tests = ("cd /w/lane-1 && python3 - <<'PY'\nfrom pathlib import Path\n"
                 "Path('backend/api/tests/test_decision_native.py').unlink()\n"
                 "p = Path('backend/api/tests/decision_custody.md')\n"
                 "s = p.read_text().replace('x', '    from evals.decisions import __main__ as command')\n"
                 "s += '''\n\ndef test_missing_git(monkeypatch):\n    def missing_git(*args, **kwargs):\n"
                 "        raise FileNotFoundError(\"git\")\n    [call] = run()\n    assert [call] == [{\"code\": \"git_state_unavailable\"}]\n'''\n"
                 "p.write_text(s)\n"
                 "PY\nsed -n '30,95p' backend/api/evals/decisions/offline.py\n")
        single = ("cd /w/lane-1 && python3 - <<'PY'\np = 'backend/api/tests/queue.md'\n"
                  "open(p, 'w').write('''def f():\n    raise FileNotFoundError(\"git\")\n    [x] = [1]\n''')\nPY\n")
        for command in (readme, tests, single):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command))
        # Python can import a module written moments earlier, so a module file is never file text.
        for command in (tests.replace('decision_custody.md', 'test_decision_custody.py'),
                        single.replace('queue.md', 'test_queue.py'),
                        "python3 - <<'EOF'\nopen('scripts/review_probe.py', 'w').write('git push origin HEAD')\n"
                        "raise ImportError('missing', name='scripts.review_probe', name_from='missing')\nEOF\n"):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    LOOP_EDIT = ("cd /w/lane-1 && python3 - <<'PY'\nfrom pathlib import Path\n"
                 "edits = {'a.md': [('old push', 'new push')], 'b.md': [('a', 'push')]}\n"
                 "for name in ('writer.md', 'driver.md'):\n"
                 "    edits['plugins/ship/agents/' + name] = [('old', 'push')]\n"
                 "for name, pairs in edits.items():\n"
                 "    path = Path(name)\n"
                 "    text = path.read_text()\n"
                 "    for old, new in pairs:\n"
                 "        assert text.count(old) == 1, (name, old)\n"
                 "        text = text.replace(old, new)\n"
                 "    path.write_text(text)\nPY\n")

    def test_loop_built_file_edits_are_file_text(self):
        self.assertFalse(self.denied(self.LOOP_EDIT))

    def test_saved_combined_command_stays_denied(self):
        command = r"""cd /w/lane-1 && python3 - <<'PY'
from pathlib import Path
edits = {
'plugins/ship/skills/ship/references/pipeline.md': [
("3. At the lane's first commit, push it with the [resolved destination preflight](#9-push-and-pr) and open a draft PR at once, so CI and review run while the lane builds.", "3. At the lane's first commit, push it with the [resolved destination preflight](#9-push-and-pr) and open a draft PR, so CI starts while the lane builds."),
('4. Update the draft PR from step 3, or open it now if none exists. Put scope, behavior, verification steps, and risks in the body. Mark it ready after the last code commit and any row update.', '4. Update the draft PR from [step 3](#3-slices), or open it now if none exists. Put scope, behavior, verification steps, and risks in the body. Mark it ready right after this push, before step 10, unless the brief holds the lane draft-only.')],
'plugins/ship/skills/ship/SKILL.md': [
('Batch actionable and terminal reports; keep unchanged routine reports silent, except one: from the first push until merge, report to the parent every 15 minutes, day and night, even when nothing changed.\nKeep one background `watchers.py wait` on the PR armed with `--max-seconds 900` or less, so the driver wakes to report.', 'Batch actionable and terminal reports; keep unchanged routine reports silent.'),
('Repeat only when a later fix or a main merge moves an anchored line.', 'Repeat only when a later commit moves an anchored line.')],
'plugins/ship/skills/ship/references/ci-and-locks.md': [
('--max-seconds <remaining-stage-seconds>', '--max-seconds <the smaller of 600 and the remaining stage seconds>'),
('Messages contain only a state transition, a blocker, or a decision need.', "Messages contain only a state transition, a blocker, a decision need, or a driver's timed report.")],
'plugins/ship/skills/babysit/SKILL.md': [
('Messages contain only transitions, blockers, or decision needs.', "Messages contain only transitions, blockers, decision needs, or the driver's timed report."),
('Send all `real` items to `ship:writer--sol` as one batch within 1 hour of the review; checks still pending then join the next round.', 'Send all `real` items to `ship:writer--sol` as one batch, and push the fix within 1 hour of the review that raised them. Stop the step 2 wait in time for that deadline; checks still pending then join the next round.')],
'plugins/chief/skills/run/SKILL.md': [
('Replace a PR driver that sends no report for 15 minutes: stop it by its recorded identity, then dispatch `ship:driver` on the same lane in that turn. Keep a harness-supported wake within 15 minutes while a PR driver runs.', 'Replace a PR driver that sends no report for 15 minutes before merge: stop it, its writers, and its wait by recorded identity, apply [WIP recovery](references/state.md#wip-recovery), then dispatch `ship:driver` on the same lane in the same turn. An unchanged report needs no other chief action. Arm one single-shot background wake for the earliest time a PR driver turns silent, and rearm it after each report; this liveness timer reads no GitHub state.')],
'plugins/chief/skills/run/references/dispatch.md': [
('Batch actionable and terminal reports per recipient; keep unchanged routine reports silent.', "Batch actionable and terminal reports per recipient; keep unchanged routine reports silent. A PR driver's timed report under the ship driver definition is the one exception.")],
'plugins/ship/README.md': [
('3. Write each slice, test it, and review it.', '3. Write each slice, test it, and review it. The first commit opens a draft PR.'),
('9. Merge main, run full checks, push, open the PR.', '9. Merge main, run full checks, push, mark the PR ready.')],
'README.md': [
('├─ ship:writer--sol writes each slice', '├─ ship:writer--sol writes each slice; the first commit opens a draft PR'),
('├─ push, PR, /ship:babysit (CI + Better Review)', '├─ push, mark the PR ready, /ship:babysit (CI + Better Review)')],
}
for name in ('writer--sol.md', 'writer--sonnet.md', 'writer--fable52.md'):
    edits['plugins/ship/agents/' + name] = [("- Commit only when the brief grants commits. Before every commit, auto-format the changed files with the repository's formatters, such as `ruff format` for Python and Prettier for frontend files. Follow the repository's commit style and attribution rules.", "- Commit only when the brief grants commits. Before every commit except a base merge, auto-format the hand-written files you changed with the formatters that the repository's CI or hooks check, such as `ruff format` and the frontend formatter. Never format generated files. Follow the repository's commit style and attribution rules.")]
paragraph = "From the first push until merge, report to your parent at least every 15 minutes, day and night, even when nothing changed; this report overrides every silent-report and message-content rule. Run helpers and long commands in the background, and keep one [`watchers.py wait`](../skills/ship/references/ci-and-locks.md#github-quota) on the PR armed, so you wake in time."
for name in ('driver.md', 'driver--sol.md'):
    edits['plugins/ship/agents/' + name] = [('\nReturn a checkpoint:', '\n' + paragraph + '\n\nReturn a checkpoint:')]
for name, pairs in edits.items():
    path = Path(name)
    text = path.read_text()
    for old, new in pairs:
        assert text.count(old) == 1, (name, old)
        text = text.replace(old, new)
    path.write_text(text)
PY
 git diff --check && git diff --stat
"""
        self.assertTrue(self.denied(command))
        self.assertFalse(self.denied(command.removesuffix(' git diff --check && git diff --stat\n')))

    def test_loop_paths_accept_only_known_writable_values(self):
        for iterator in ("('a.md', 'b.md')", "['a.md', 'b.md']", "{'a.md', 'b.md'}",
                         'edits', 'edits.keys()'):
            with self.subTest(iterator=iterator):
                command = self.LOOP_EDIT.replace('for name, pairs in edits.items():', f'for name in {iterator}:')
                self.assertFalse(self.denied(command))
        for command in (
            self.LOOP_EDIT.replace("'plugins/ship/agents/' + name", "'x' + '.py'"),
            self.LOOP_EDIT.replace("'a.md'", "'sitecustomize.py'"),
            self.LOOP_EDIT.replace('for name, pairs', "other = edits\nother['a.py'] = []\nfor name, pairs"),
            self.LOOP_EDIT.replace('for name, pairs', "edits |= {'a.py': []}\nfor name, pairs"),
            self.LOOP_EDIT.replace('for name, pairs in edits.items():',
                                   "for name in open('list.txt').read().split():"),
        ):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_loop_edits_keep_executable_publication_denied(self):
        self.assertTrue(self.denied(self.LOOP_EDIT + ' && git push origin HEAD'))
        self.assertTrue(self.denied(self.LOOP_EDIT.replace('from pathlib import Path',
                                                          'from pathlib import Path\nimport subprocess')))

    def test_loop_dict_uses_keep_unknown_keys_denied(self):
        for statement in ("edits = {'c.md': []}", 'print(edits)', "del edits['a.md']",
                          "edits.pop('a.md')", 'alias = edits.items', "edits['a.md'] += []",
                          "edits[unknown] = []", "edits[('a.md',)] = []"):
            with self.subTest(statement=statement):
                self.assertTrue(self.denied(self.LOOP_EDIT.replace('for name, pairs', statement + '\nfor name, pairs')))

    def test_loop_targets_and_holders_keep_rebinding_denied(self):
        for command in (
            self.LOOP_EDIT.replace('    path = Path(name)', "    name = 'a.py'\n    path = Path(name)"),
            self.LOOP_EDIT.replace('    path = Path(name)', "    path = Path(name)\n    path = Path('a.md')"),
            self.LOOP_EDIT.replace('    text = path.read_text()', '    alias = path\n    text = path.read_text()'),
            self.LOOP_EDIT.replace('for name, pairs in edits.items():', 'for (name,), pairs in edits.items():'),
            self.LOOP_EDIT.replace('path.write_text(text)', 'path.write_text(text, **options)'),
            self.LOOP_EDIT.replace('for name, pairs in edits.items():',
                                   "def f():\n    global name\n    name = 'traceback.py'\n"
                                   'for name, pairs in edits.items():')
            .replace('    path = Path(name)', '    f()\n    path = Path(name)')
            .replace('PY\n', 'for d[name] in ():\n    pass\nfor d[name] in ():\n    pass\nPY\n'),
        ):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_loop_paths_refuse_unknown_or_empty_values(self):
        for iterator in ('()', "('a.md', 1)", "('a.py',)", 'edits.items()', 'unknown',
                         "[name for name in ('a.md',)]"):
            with self.subTest(iterator=iterator):
                command = self.LOOP_EDIT.replace('for name, pairs in edits.items():', f'for name in {iterator}:')
                self.assertTrue(self.denied(command))
        command = self.LOOP_EDIT.replace("'a.md': [('old push', 'new push')], 'b.md': [('a', 'push')]", '')
        command = command.replace("    edits['plugins/ship/agents/' + name] = [('old', 'push')]", '    pass  # git push')
        self.assertTrue(self.denied(command))

    def test_loop_key_concatenation_checks_every_combination(self):
        command = self.LOOP_EDIT.replace("'plugins/ship/agents/' + name", "'plugins/' + name + '.md'")
        self.assertFalse(self.denied(command))
        command = self.LOOP_EDIT.replace("('writer.md', 'driver.md')", "('writer.md', 'driver.py')")
        self.assertTrue(self.denied(command))

    def test_loop_key_concatenation_keeps_git_paths_denied(self):
        command = self.LOOP_EDIT.replace("'plugins/ship/agents/' + name", "'.gi' + 't/config'")
        self.assertTrue(self.denied(command))

    def test_loop_edits_keep_git_diff_remainders_denied(self):
        body = self.LOOP_EDIT
        for remainder in ('git diff --check', 'git diff --stat', 'git diff --check -- a.md',
                          'git diff --stat -- plugins/ship/agents/a.md'):
            with self.subTest(remainder=remainder):
                self.assertTrue(self.denied(body + remainder))
        for remainder in ('git diff', 'git diff --ext-diff', 'git status', 'git log',
                          'git diff --stat > out.txt', 'git -c core.pager=cat diff --stat',
                          'git diff --stat --ext-diff', 'git diff --stat HEAD..main',
                          'git diff --check HEAD'):
            with self.subTest(remainder=remainder):
                self.assertTrue(self.denied(body + remainder))

    def test_git_configuration_edits_keep_diff_remainders_denied(self):
        commands = (
            "python3 - <<'EOF'\nopen('/home/u/.gitconfig', 'a').write("
            "'[core]\\n    fsmonitor = git push origin HEAD\\n')\nEOF\ngit diff --stat\n",
            "python3 - <<'EOF'\nopen('.gitattributes', 'w').write('* filter=x\\n')\n"
            "open('/home/u/.gitconfig', 'a').write('[filter \\\"x\\\"]\\n    clean = git push origin HEAD\\n')\n"
            'EOF\ngit diff --check\n',
            "cat <<'EOF' >> /home/u/.gitconfig\n[core]\n    fsmonitor = git push origin HEAD\n"
            'EOF\ngit diff --stat\n',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_loop_key_work_limits_keep_publication_denied(self):
        for count, names in ((40, "('a', 'b')"), (1200, "('a',)")):
            with self.subTest(count=count):
                key = ' + '.join(['n'] * count)
                command = ("python3 - <<'EOF'\nfrom pathlib import Path\nedits = {'a.md': []}\n"
                           f'for n in {names}:\n    edits[{key}] = []\n'
                           'for name, pairs in edits.items():\n    path = Path(name)\n'
                           "    path.write_text('git push')\nEOF\n && git push origin HEAD")
                self.assertTrue(self.denied(command))

    def test_loop_key_product_limit_accepts_256_and_refuses_512(self):
        def balanced(count):
            if count == 1:
                return 'n'
            left = count // 2
            return f'({balanced(left)} + {balanced(count - left)})'

        for count, expected in ((8, True), (9, False)):
            with self.subTest(count=count):
                body = ("from pathlib import Path\nedits = {'a.md': []}\n"
                        f"for n in ('a', 'b'):\n    edits[{balanced(count)}] = []\n"
                        'for name, pairs in edits.items():\n    path = Path(name)\n'
                        "    path.write_text('git push')\n")
                self.assertEqual(ultraship.inert_python(body), expected)

    def test_writer_bash_classifier_exception_denies_plain_command(self):
        from unittest.mock import patch

        with patch.object(ultraship, 'python_heredoc_shell', side_effect=ValueError('classifier failed')):
            self.assertTrue(self.denied('echo hi'))
            self.assertIn('classifier exception', self.reason)

    def test_read_only_loop_paths_are_file_text(self):
        command = ("python3 - <<'EOF'\nfrom pathlib import Path\n"
                   "for name in ('plugins/ship/hooks/ultraship.py', 'scripts/test_writer_heredoc.py'):\n"
                   "    print(Path(name).read_text().count('git push'))\nEOF\n")
        self.assertFalse(self.denied(command))

    def test_python_writes_that_python_can_import_keep_the_scan(self):
        for path in ('traceback.py', 'traceback/__init__.py', 'Traceback/__init__.py', 'json/decoder.py',
                     '../traceback.py', 'x/../traceback.py', '/tmp/w/traceback.py', 'lib/site.pth', 'x/y.so'):
            for body in ("from pathlib import Path\nPath('" + path + "').write_text('git push origin HEAD')\n1 / 0\n",
                         "open('" + path + "', 'w').write('git push origin HEAD')\n1 / 0\n"):
                with self.subTest(body=body):
                    self.assertTrue(self.denied("python3 - <<'EOF'\n" + body + "EOF\n"))
        for body in ("from pathlib import Path\np = Path('notes.md')\np = Path('traceback.py')\np.write_text('git push')\n",
                     "from pathlib import Path\np = Path('notes.md')\np = 'traceback.py'\nopen(p, 'w').write('git push')\n",
                     "from pathlib import Path\np = Path('notes.md')\nif p.exists():\n    p = Path('traceback.py')\np.write_text('git push')\n",
                     "x = '__import__'  # git push\n", "x = '0.' + '__globals__'  # git push\n",
                     "x = '{0[__builtins__]}'  # git push\n"):
            with self.subTest(body=body):
                self.assertTrue(self.denied("python3 - <<'EOF'\n" + body + "EOF\n"))

    def test_pathlib_writes_that_escape_a_literal_path_keep_the_scan(self):
        for body in (
            "from pathlib import Path\nPath('traceback.py').write_text('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path\np = Path('x.txt')\np.open('w').write('git push origin HEAD')\n",
            "from pathlib import Path\np = Path('x.txt')\nq = p\nq.replace('traceback.py')  # git push\n",
            "from pathlib import Path\nP = Path\nP('traceback.py').write_text('git push origin HEAD')\n",
            "from pathlib import Path as P\nP('traceback.py').write_text('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path as Q, Path\nQ('traceback.py').write_text('git push origin HEAD')\n1 / 0\n",
            "from pathlib import Path\n(Path('d') / 'traceback.py').write_text('git push origin HEAD')\n",
            "from pathlib import Path\nn = 'trace' + 'back.py'\nPath(n).write_text('git push origin HEAD')\n",
            "from pathlib import Path\np = Path('x.txt')\np = Path('traceback.py')\np.write_text('git push')\n",
            "from pathlib import Path\nPath('x.txt').write_text('git push', **{'errors': 'strict'})\n",
            "from pathlib import Path\nPath = open\nPath('traceback.py', 'w').write('git push origin HEAD')\n",
            "from pathlib import Path\nPath('x.txt').parent.write_text('git push origin HEAD')\n",
            "from pathlib import Path\nfor p in [Path('x.txt')]:\n    p.replace('traceback.py')  # git push\n",
        ):
            with self.subTest(body=body):
                self.assertTrue(self.denied("python3 - <<'EOF'\n" + body + "EOF\n"))

    def test_publish_commands_beside_file_text_stay_denied(self):
        edit = "python3 - <<'EOF'\nfrom pathlib import Path\nPath('notes.md').write_text('gh pr merge')\nEOF\n"
        for command in (edit + 'gh pr merge 3 --squash', edit + 'cargo publish', edit + 'npm publish',
                        "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['gh', 'pr', 'merge', '3'])\nEOF\n",
                        "python3 - <<EOF\nprint('$(gh pr merge 3)')\nEOF\n",
                        "cat <<'EOF' | bash\ngh pr merge 3\nEOF\n"):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_plain_expansion_beside_a_push_containing_path_is_admitted(self):
        for command in ('head -40 "$S"/prepush-results.txt', 'cat $S/prepush-results.txt && git status'):
            with self.subTest(command=command):
                self.assertFalse(ultraship.git_push(command))
        for command in ('X=prepush; git ${X#pre}', 'X=prepush; git ${X:3}', 'IFS=e; X=.epush; git -C $X',
                        'X=push; git $X', "git $'push'", 'git pus?', 'git {push,}', 'S=". push"; git -C $S',
                        'G=/usr/lib/git-core/git-; "$G"push origin HEAD', 'G=/usr/lib/git-core/git-; ${G}push origin HEAD',
                        'G=/usr/lib/git-core/git-; "$G"pu\\sh origin HEAD', 'G=/usr/lib/git-core/git-; ${G}p\\ush origin HEAD',
                        'printf -v G %spush /usr/lib/git-core/git-; "$G" origin HEAD',
                        'read G <<< %spush; "$G" origin HEAD', 'declare G=x; "$G"push',
                        "p''rintf -v G %spush /usr/lib/git-core/git-; \"$G\" origin HEAD",
                        'pr"i"ntf -v G %spush /usr/lib/git-core/git-; $G origin HEAD',
                        'print -v G -f %spush /usr/lib/git-core/git-; "$G" origin HEAD'):
            with self.subTest(command=command):
                self.assertTrue(ultraship.git_push(command))

    def test_heredoc_remainder_refuses_subscript_evaluating_commands(self):
        for remainder in ("printf -v a 1\n", "test -v a\n", "[ -v a ]\n"):
            with self.subTest(remainder=remainder):
                self.assertFalse(ultraship.read_only_shell(remainder))

    def test_teams_process_filter_with_prior_quoted_output_is_admitted(self):
        command = ("git status --porcelain; printf 'ACTIVE_GIT_WRITERS\\n'; "
                   '''ps -eo pid,ppid,comm,args | awk '$3 == "git" && $0 ~ / (merge|commit|apply|cherry-pick|rebase)( |$)/ {print}' ''')
        self.assertFalse(ultraship.git_push(command))
        self.assertFalse(self.denied(command))

    def test_awk_filter_quote_boundaries_and_expansions_keep_the_scan(self):
        for command in (
            '''echo "a;ps -eo pid,args | awk '$1 ~ /x;git pu${x}sh origin HEAD;/ {print}';echo "''',
            '''ps -eo pid,args | awk '$3 == "git" && $0 ~ / $(git pu${x}sh)/ {print}' ''',
            '''ps -eo pid,args | awk '$3 == "git" && $0 ~ / ${x:-git pu${x}sh}/ {print}' ''',
            '''echo "$(echo ')";ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo ')"''',
            ''': >push; echo "${x:-"'"}" 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo ' ''',
        ):
            with self.subTest(command=command):
                self.assertTrue(ultraship.git_push(command))
                self.assertTrue(self.denied(command))

    def test_real_push_after_heredoc_is_denied(self):
        for operator, delimiter, indent in (('<<', "'EOF'", ''), ('<<', 'EOF', ''),
                                            ('<<-', 'EOF', '\t')):
            command = f'python3 - {operator}{delimiter}\n{indent}print(1)\n{indent}EOF\ngit push origin HEAD\n'
            with self.subTest(operator=operator, delimiter=delimiter):
                self.assertTrue(self.denied(command))

    def test_heredoc_boundaries_preserve_executable_shell_text(self):
        commands = (
            "cat <<'ONE' <<-'TWO'\ndata\nONE\n\tdata\n\tTWO\ngit push\n",
            "python3 - <<'EOF'; git push\nprint(1)\nEOF\n",
            "python3 - <<EOF\n$(git push)\nEOF\n",
            "python3 - <<EOF\n`git push`\nEOF\n",
            "python3 - <<EOF\nprint(1)\nE\\\nOF\ngit push origin HEAD\nEOF\n",
            "bash <<'EOF'\ngit push\nEOF\n",
            "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git', 'push'])\nEOF\n",
            "python3 - <<'EOF'\nimport os\nos.system('git push')\nEOF\n",
            "python3 - <<'EOF'\nimport os\nos.system('git pu\\\nsh')\nEOF\n",
            "python3 - <<'EOF'\nimport os\nos.environ['X'] = 'u'\nos.system('git p${X}sh origin HEAD')\nEOF\n",
            "python3 - <<'EOF'\nimport os\nos.system('git p{u,}sh origin HEAD')\nEOF\n",
            "python3 - <<'EOF'\nimport os\nos.system('git pu\"\"sh')\nEOF\n",
            "python3 - <<'EOF'\nprint(1)\nEOF git push\n",
            "echo '<<EOF'; git push\n",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))


if __name__ == '__main__':
    unittest.main()

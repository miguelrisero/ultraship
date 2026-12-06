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

    def test_inert_python_inline_strings_are_admitted(self):
        for command in (
            "python3 -c 'print(1)'", 'python3 -c "print(1)"',
            'python3 -I -c \'import json; print(json.dumps({"a": 1}))\'',
            "python3 -Ic'print(1)'", 'python3 -m pytest -q',
            'python3 -c \'print("a".replace("a", "b"))\' && make test',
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
            ("python3 - <<'PY'\nprint(1)\nPY\n", 'Python heredoc rule', False),
            ('echo synthetic\r', 'line separator rule', False),
            ('echo synthetic', 'classifier exception', True),
        )
        for command, rule, broken_classifier in cases:
            with self.subTest(rule=rule, command=command):
                context = (patch.object(ultraship, 'python_heredoc', side_effect=ValueError('synthetic'))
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
            ("python3 - <<'PY'\nprint(1)\nPY\n", 'Python heredoc rule'),
            ('npm publish', "WRITER_BASH 'npm publish'"),
        )
        for command, reason in cases:
            with self.subTest(reason=reason):
                self.assertTrue(self.denied(command))
                self.assertIn(reason, self.reason)

    def test_writer_publication_commands_stay_denied(self):
        for command in ('git push origin HEAD:refs/heads/x', 'gh pr merge 1 --squash',
                        "gh pr comment 1 --body '/merge fix: x'", 'npm publish',
                        'vercel deploy --prod', 'gh release create v1.0.0'):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_heredoc_remainder_allows_only_read_commands(self):
        for remainder in ('pytest', '"$SHELL" x', 'make', 'git commit -m wip', 'git status',
                          'true;make', 'true\npytest', 'cat x | ./x', 'sed -i 1p x',
                          "sed -n '1e' x", "sed -n '1w x' x", "sed -n '1p' -e '1e' x",
                          "sed -n '1p;1e' x", 'echo x >x', "sed -n '1'p x", "ec'h'o x", 'cat x"y"', 'cat \'x\'"y"', "sed -n '1p''x' f"):
            with self.subTest(remainder=remainder):
                self.assertFalse(ultraship.read_only_shell(remainder))
        for remainder in ("sed -n '1,3p' x | head -3; grep -n x x", 'cat x\nwc x',
                          "echo x; ls", 'cat x && echo x', 'wc -l x || true'):
            with self.subTest(remainder=remainder):
                self.assertTrue(ultraship.read_only_shell(remainder))

    def test_git_configuration_edits_keep_diff_remainders_denied(self):
        command = ("cat <<'EOF' >> /home/u/.gitconfig\n[core]\n    fsmonitor = git push origin HEAD\n"
                   'EOF\ngit diff --stat\n')
        self.assertTrue(self.denied(command))

    def test_writer_bash_classifier_exception_denies_plain_command(self):
        from unittest.mock import patch

        with patch.object(ultraship, 'python_heredoc', side_effect=ValueError('classifier failed')):
            self.assertTrue(self.denied('echo hi'))
            self.assertIn('classifier exception', self.reason)

    def test_publish_commands_beside_file_text_stay_denied(self):
        edit = "cat > notes.md <<'EOF'\ngh pr merge\nEOF\n"
        for command in (edit + 'gh pr merge 3 --squash', edit + 'cargo publish', edit + 'npm publish',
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
            "echo 'a;ps -eo pid,args | awk '$1 ~ /x;git pu${x}sh origin HEAD;/ {print}';echo '",
            "true # don't\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            "echo $'a\\';ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            "cat <<X\n'\nX\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            ": >push # don't\necho 'a;ps -eo pid,args | awk '$1 ~ /x| git p[u]sh origin HEAD|/ {print}';echo '",
            'git p[u]sh origin HEAD',
        ):
            with self.subTest(command=command):
                self.assertTrue(ultraship.git_push(command))
                self.assertTrue(self.denied(command))

    def test_heredoc_boundaries_preserve_executable_shell_text(self):
        commands = (
            "cat <<'ONE' <<-'TWO'\ndata\nONE\n\tdata\n\tTWO\ngit push\n",
            "bash <<'EOF'\ngit push\nEOF\n",
            "echo '<<EOF'; git push\n",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(self.denied(command))

    def test_writer_python_heredocs_are_refused(self):
        """Every heredoc shape the deleted classifier read, admitted or refused, now meets one refusal."""
        def assert_refused(command):
            with self.subTest(command=command):
                self.assertTrue(self.denied(command), command)
                self.assertIn('Rule: Python heredoc rule.', self.reason)
                self.assertIn('`.scratch` directory', self.reason)
                self.assertIn('`python3 -I <file>`', self.reason)

        leads = ('', 'cd /w/lane && ', 'date -u +%FT%TZ && ', 'PYTHONDONTWRITEBYTECODE=1 ',
                 'cd /w && git add -- a.py && ', 'cd /usr/lib/python3.13/xml && ', 'set -e && ', 'true & ', 'env ',
                 'x', 'uv run ', 'date --file=x && ', 'sleep 2 && bash run.sh & ',
                 'GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.st GIT_CONFIG_VALUE_0=push ',
                 'python3() { git push origin HEAD; }; ')
        interpreters = ('python', 'python3', 'python3.13', 'python3t', 'python3.13t', '/usr/bin/python3',
                        '.venv/bin/python')
        flags = ('', '-I', '-X dev', '-O', *self.BYTECODE_FLAGS)
        for lead in leads:
            for interpreter in interpreters:
                for flag in flags:
                    assert_refused(f"{lead}{interpreter} {flag} - <<'PY'\nprint(1)\nPY\n".replace('  ', ' '))
        bodies = (
            'print(1)',
            "from pathlib import Path\nPath('notes.md').write_text('x')",
            "import subprocess\nsubprocess.run(['git', '-c', 'core.fsmonitor=false', 'status', '--porcelain'], text=True)",
            "open('x.sh', 'w').write('echo x')",
        )
        for operator in ('<<', '<<-'):
            indent = '\t' if operator == '<<-' else ''
            for delimiter in ("'EOF'", '"EOF"', '\\EOF', 'EOF'):
                for body in bodies:
                    for remainder in ('', "sed -n '1p' x\n", 'sh x.sh\n', 'git status --short\n',
                                      ' git diff --check && git diff --stat\n'):
                        assert_refused(f'python3 -I - {operator}{delimiter}\n{body}\n{indent}EOF\n{remainder}')
        for command in (
            "python3 <<'EOF'\nprint(1)\nEOF\n",
            'uv run python <<EOF\nprint(1)\nEOF\n',
            "cat <<'EOF' | python3\nprint(1)\nEOF\n",
            "cat <<'EOF' |\nprint(1)\nEOF\npython3 -\n",
            'python3 /dev/stdin <<EOF\nprint(1)\nEOF\n',
            "python3 <<< 'print(1)'\n",
            "python3 -c \"$(cat <<'EOF'\nprint(1)\nEOF\n)\"\n",
            "\"python3\" - <<'EOF'\nprint(1)\nEOF\n",
            "p''ython3 - <<'EOF'\nprint(1)\nEOF\n",
            "python3 - \\\n<<'EOF'\nprint(1)\nEOF\n",
            "cat > .scratch/x.py <<'EOF'\nprint(1)\nEOF\npython3 -I .scratch/x.py\n",
            "python3 - <<'EOF'; git status\nprint(1)\nEOF\n",
            "alias python3='git status #'\npython3 - <<'EOF'\nprint(1)\nEOF\n",
            "python3 - <<'EOF'\nprint(1)\nEOF git status\n",
            "uv run - <<'EOF'\nprint(1)\nEOF\n",
            "bash <<'EOF'\npython3 - <<'PY'\nprint(1)\nPY\nEOF\n",
            "cat <<'EOF' | sh\npython3 - <<'PY'\nprint(1)\nPY\nEOF\n",
            "pyth\\\non3 - <<'EOF'\nprint(1)\nEOF\n",
            "stdbuf -o0 python3 - <<'EOF'\nprint(1)\nEOF\n",
            "timeout 60 python3 <<'EOF'\nprint(1)\nEOF\n",
            "poetry run python <<'EOF'\nprint(1)\nEOF\n",
            "stdbuf -o0 python3 <<'EOF'\nprint(1)\nEOF\n",
            "conda run -n env python <<'EOF'\nprint(1)\nEOF\n",
            "uv --directory backend run - <<'EOF'\nprint(1)\nEOF\n",
            "bash -c 'python3 - <<EOF\nopen(\"x.sh\", \"w\").write(\"git pu\" + \"sh origin HEAD\")\nEOF\nsh x.sh\n'",
            "bash -c \"python3 - <<'PY'\nprint(1)\nPY\n\"",
            "bash -c 'python3 -' <<'EOF'\nprint(1)\nEOF\n",
            "eval \"python3 - <<'PY'\nprint(1)\nPY\n\"",
            "(cd x && python3 -) <<'EOF'\nprint(1)\nEOF\n",
            "{ cd x; python3 -; } <<'EOF'\nprint(1)\nEOF\n",
            "while read -r line; do python3 -; done <<'EOF'\nprint(1)\nEOF\n",
            "cat <<'EOF' |\npython3 - <<'PY'\nprint(1)\nPY\nEOF\nsh\n",
            "bash <<'EOF'\npython3 -\nprint(1)\nEOF\n",
            "cat > .scratch/x.py <<'EOF'\nprint(1)\nEOF\npython3 -I .scratch/x.py && echo $'done'\n",
            "python3 - 2>&1 <<'EOF'\nprint(1)\nEOF\necho $'x'\n",
            "tee x.py <<'EOF' >/dev/null\nprint(1)\nEOF\npython3 x.py\n",
            "cat > x.py <<'EOF'\nprint(1)\nEOF\npython3 -m x\n",
            "cat > tests/test_new.py <<'EOF'\ndef test_x():\n    pass\nEOF\npython3 -m pytest -q tests\n",
            "flock /tmp/l -c 'python3 - <<EOF\nprint(1)\nEOF\n'",
            "script -qc 'python3 - <<EOF\nprint(1)\nEOF\n' /dev/null",
            "env -S 'python3 -' <<'EOF'\nprint(1)\nEOF\n",
            "source /dev/stdin <<'EOF'\npython3 - <<'PY'\nprint(1)\nPY\nEOF\n",
            "cat <<'EOF' | (cd x && python3 -)\nprint(1)\nEOF\n",
            "(cat <<'EOF'\nprint(1)\nEOF\n) | python3",
            "{ bash; } <<'EOF'\npython3 -\nprint(1)\nEOF\n",
        ):
            assert_refused(command)
        for command in (
            'python3 -I /w/.scratch/check.py',
            "python3 -c 'print(1 << 3)'",
            "git status --short && rg -n '^(<<<<<<<|=======|>>>>>>>)' a.py && python3 -m pytest -q",
            "git commit -F - <<< 'chore(python): raise the floor'",
            "cd /w/lane/sdk/python && cat > README.md <<'EOF'\ntext\nEOF\n",
            "cd /w/lane/sdk/python && cat > README.md <<'EOF'\ntext\nEOF\necho $'done'\n",
            "python3 -m pytest -q && git commit -F - <<'EOF'\nfix(x): y\nEOF\n",
            "python3 -m pytest -q && git commit -m \"$(cat <<'EOF'\nfix(x): y\nEOF\n)\"",
            "cat > tests/fixtures/input.txt <<'EOF'\ndata\nEOF\npython3 -m pytest -q",
            "cat > docs/x.md <<'EOF'\npython3 - <<'PY'\nEOF\nbash lint.sh",
            "(cd sdk/python && python3 -m pytest -q) && git commit -F - <<'EOF'\nfix(x): y\nEOF\n",
            "bash <<'EOF'\necho hi\nEOF\npython3 -m pytest -q\n",
            "for f in a b; do python3 -m pytest -q $f; done && git commit -F - <<'EOF'\nfix(x): y\nEOF\n",
            "if python3 -m pytest -q; then git commit -F - <<'EOF'\nfix(x): y\nEOF\nfi",
            "(cd sdk && python3 -m pytest -q && git commit -F - <<'EOF'\nfix(x): y\nEOF\n)",
            "cat > data.json <<'EOF'\n{}\nEOF\npython3 -m json.tool data.json",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.denied(command), self.reason)


if __name__ == '__main__':
    unittest.main()

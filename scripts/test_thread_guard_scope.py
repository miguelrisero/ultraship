"""The review-thread guard refuses an unreadable command only when it names a thread write or can call the API."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ultraship_thread_scope', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)

THREAD_GUARD = 'Ship replies to and resolves review threads only through '
# Live commands the guard refused, kept byte for byte. They are test data and never run.
RUN_LOG_LOOP = r'''for j in 145261015240 145081003209; do echo "== $j"; gh run view --job $j -R bettergroupinc/patricia-monorepo --log-failed 2>/dev/null | grep -Ei 'refus|fail|error|row|anchor' | sed 's/^.*Z //' | grep -v '^$' | tail -12; done'''
SLACK_REPLY = r'''D=/tmp/bc-b8fed386cf1140feb14f425e6331ee41; mkdir -p $D; printf '%s\n' "good call! agree, ci and queue waits should be a gh script, not the llm polling. share yours here when it's ready and we fold it into the ship plugin so every lane uses it 🙌" > $D/khuong-ci-wait.txt; S=/home/miguel/.claude/plugins/cache/better-plugin/chief-of-chiefs/2.1.23/skills/run/scripts; COC_CONFIG=/home/miguel/.vk-worktrees/.bettercoding-workspaces/b8fe-chief-coc-27-oct/.scratch/coc/config.json python3 $S/slack_post.py --channel C0AJ7696W1F --thread-ts 1796441543.479069 --text-file $D/khuong-ci-wait.txt'''
PR_READY = r'''target=$(gh pr view https://github.com/bettergroupinc/patricia-monorepo/pull/10417 --json state,isDraft,headRefOid --jq '[.state,(.isDraft|tostring),.headRefOid]|@tsv') && test "$target" = $'OPEN\ttrue\t15efe4caaff9d00cce325af3086b18b283e9dcf9' && gh pr ready https://github.com/bettergroupinc/patricia-monorepo/pull/10417 && gh pr view https://github.com/bettergroupinc/patricia-monorepo/pull/10417 --json url,state,isDraft,headRefOid'''

CHECKS_LOOP = r'''S=/home/miguel/.claude/plugins/cache/ultraship/ship/1.21.11/skills; for n in 704 705 706; do bash $S/ship/scripts/watch-checks.sh https://github.com/bettergroupinc/better-plugin/pull/$n 0 0 > /dev/null 2>&1; c=$?; t=$(bash $S/babysit/scripts/threads.sh https://github.com/bettergroupinc/better-plugin/pull/$n | wc -l); echo "$n checks_exit=$c threads=$t $(gh pr view $n -R bettergroupinc/better-plugin --json headRefOid,mergeStateStatus --jq '"\(.headRefOid[0:8]) \(.mergeStateStatus)"')"; done; date -u +%H:%MZ'''

def heredoc_then_run(body, delimiter="'EOF'"):
    return f'cat > ../.scratch/tmp-bg/fix.py <<{delimiter}\n{body}\nEOF\npython3 -I ../.scratch/tmp-bg/fix.py'


SCRIPT_BODIES = (
    "text = open(path).read()\ntext = text.replace(\"gh pr view \\\"$n\\\"\", 'it\\'s')",
    "text = text.replace(\"run `gh pr view`\", 'x')",
    'text = "gh pr view 7 --json x --jq .[].a"',
)
SAMPLES = (RUN_LOG_LOOP, SLACK_REPLY, PR_READY, CHECKS_LOOP, *(heredoc_then_run(body) for body in SCRIPT_BODIES))


class ThreadGuardScopeTests(unittest.TestCase):
    def decision(self, command, agent_type):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            try:
                ultraship.pre({'agent_type': agent_type, 'tool_name': 'Bash', 'tool_input': {'command': command}})
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        text = output.getvalue()
        return json.loads(text)['hookSpecificOutput'] if text else {}

    def assert_thread_refusal(self, command, agent_type):
        result = self.decision(command, agent_type)
        self.assertEqual(result.get('permissionDecision'), 'deny', result)
        self.assertTrue(result['permissionDecisionReason'].startswith(THREAD_GUARD), result)

    def test_live_samples_proceed_for_main_and_driver(self):
        for command in SAMPLES:
            for caller in ('', 'ship:driver', 'ship:driver--sol'):
                with self.subTest(command=command, caller=caller):
                    self.assertNotEqual(self.decision(command, caller).get('permissionDecision'), 'deny')

    def test_obfuscation_check_reads_a_command_substitution_as_one_word(self):
        for command in ('t=$(bash $S/x.sh); echo $t', 'echo "$(gh pr view 7 --json url)"', 'n=$(wc -l < $F) && echo $n'):
            with self.subTest(command=command):
                self.assertFalse(ultraship.obfuscated_shell(command))
        for command in ("a='(' $X", 'a=\\( $X', 'a="(" $X', 'A=$(foo) $CMD', 'x=$($CMD args)', 'y=$(a $($CMD))',
                        '$(printf gh) api graphql', 'X=1 $CMD', 'G=gh; $G api graphql', "$'\\x67\\x68' api",
                        'echo $( $CMD )', "echo $(A=')' $CMD)", 'echo $(A=\\) $CMD)', 'echo $( "$Y" )', 'x=${X:-$( $Y )}'):
            with self.subTest(command=command):
                self.assertTrue(ultraship.obfuscated_shell(command))

    def test_live_samples_never_hit_the_thread_guard_for_a_writer(self):
        # The writer read-only and publication rules are separate and may still refuse a sample.
        for command in SAMPLES:
            with self.subTest(command=command):
                result = self.decision(command, 'ship:writer--sol')
                self.assertNotIn(THREAD_GUARD, result.get('permissionDecisionReason', ''))

    def test_unquoted_heredoc_bodies_keep_the_scan(self):
        for body in SCRIPT_BODIES[1:]:
            for caller in ('', 'ship:driver'):
                with self.subTest(body=body, caller=caller):
                    self.assert_thread_refusal(heredoc_then_run(body, 'EOF'), caller)

    def test_unreadable_thread_operations_stay_refused(self):
        unparsed = '; printf "%s" "unterminated gh'
        commands = (
            "gh api graphql -f query='mutation{resolveReviewThread(input:{threadId:\"PRRT_x\"}){thread{id}}}'" + unparsed,
            "gh api graphql -f query='mutation{addPullRequestReviewThreadReply(input:{body:\"x\"}){comment{id}}}'"
            + unparsed,
            'gh api -X POST repos/o/r/pulls/7/comments/123/replies -f body=x' + unparsed,
            "bash -c 'gh api graphql -f query=\"mutation{resolveReviewThread(input:{threadId:1}){thread{id}}}\"'"
            + unparsed,
            heredoc_then_run('import subprocess\nsubprocess.run(["gh","api","graphql","-f",'
                             '"query=mutation{resolveReviewThread}"])'),
            heredoc_then_run('import subprocess\nsubprocess.run(["gh","api","graphql","--input","b.json"])'),
            "printf \"it's gh\"; gh api graphql --input body.json",
            'printf "it\'s gh"; curl -X PATCH "$U/repos/o/r/pulls/comments/5" -d @b.json',
            r"$'\x67\x68' api graphql -f query=@q.graphql" + unparsed,
            'G=gh; $G api graphql --input b.json' + unparsed,
            "printf \"it's gh\"; gh \"$subcommand\" graphql --input b.json",
            r"""printf "it's"; $'\x72esolveReviewThread'""",
        )
        self.assert_refused_for_every_caller(commands)

    def assert_refused_for_every_caller(self, commands):
        for command in commands:
            for caller in ('', 'ship:driver'):
                with self.subTest(command=command, caller=caller):
                    self.assert_thread_refusal(command, caller)
            with self.subTest(command=command, caller='writer'):
                self.assertEqual(self.decision(command, 'ship:writer--sol').get('permissionDecision'), 'deny')

    def test_gh_subcommand_must_be_one_literal_word(self):
        calls = (
            'gh $(printf api) graphql --input b.json',
            'gh "$sub" graphql --input b.json',
            'gh ${X} graphql --input b.json',
            'gh -R o/r $(printf api) graphql --input b.json',
            'gh --repo o/r "$X" graphql --input b.json',
            'gh ""api graphql --input b.json',
            "gh a''pi graphql --input b.json",
        )
        self.assert_refused_for_every_caller(
            (*(call + '; printf "%s" "unterminated gh' for call in calls), *calls[3:6]))

    def test_dot_runner_after_a_command_prefix_stays_refused(self):
        # A `.sh` file name keeps the existing script exemption that `bash ./x.sh` also gets.
        self.assert_refused_for_every_caller((
            '2>/dev/null . ./x && gh pr view 1',
            'time -p . ./x; gh pr view 1',
            'FOO=1 . ./x; gh pr view 1',
            'if true; then . ./x; fi; gh pr view 1',
        ))

    def test_quoted_heredoc_that_a_shell_runs_keeps_the_scan(self):
        body = 'echo "`gh pr view 7 --json title`"'
        self.assert_refused_for_every_caller((
            f"bash <<'EOF'\n{body}\nEOF",
            ". /dev/stdin <<'EOF'\ngh pr view 7\nEOF",
            *(f"cat > ../.scratch/tmp-bg/fix.sh <<'EOF'\n{body}\nEOF\n{run} ../.scratch/tmp-bg/fix.sh"
              for run in ('bash', 'sh', 'zsh', '.', 'source')),
            f"cat <<'EOF' > fix.sh\n{body}\nEOF\nchmod +x fix.sh && ./fix.sh",
        ))


if __name__ == '__main__':
    unittest.main()

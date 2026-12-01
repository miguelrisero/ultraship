#!/usr/bin/env python3
"""Self-check for hooks/ultraship.py. Run with a workspace-local TMPDIR."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import time
import os
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import shlex
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parent / 'ultraship.py'


def run(args, payload=None, cwd=None, env=None, check=False):
    return subprocess.run(args, input=json.dumps(payload or {}), capture_output=True, text=True,
                          cwd=cwd, env=env, check=check)


def hook(mode, payload, env):
    out = run([sys.executable, str(HOOK), mode], payload, env=env, check=True).stdout
    return json.loads(out) if out.strip().startswith('{') else out


def denied(result):
    return isinstance(result, dict) and result['hookSpecificOutput'].get('permissionDecision') == 'deny'


spec = importlib.util.spec_from_file_location('ultraship', HOOK)
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)
started = time.monotonic()
assert not ultraship.git_push('git ' + '-Cc ' * 200 + 'status')
assert ultraship.git_push('git ' + '-Cc ' * 200 + 'push')
assert time.monotonic() - started < 0.1

with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR') or HOOK.parents[3]) as symlink_tmp:
    env = {**os.environ, 'XDG_STATE_HOME': tmp, 'HOME': tmp}
    writer = {'agent_type': 'ship:writer--sol', 'agent_id': 'w1', 'tool_name': 'Bash'}
    cat_append = ('cd /workspace/repo && cat >> backend/api/tests/integration/test_approval_expiry.py <<\'EOF\'\n'
                  'r.rpush("jobs", *[1, 2])\nEOF\n')
    sync_write = "cat > {path} <<'EOF'\nimport os\nos.system('git push')\nEOF\n"
    installed = Path(symlink_tmp, 'site-packages')
    installed.mkdir()
    linked = Path(symlink_tmp, 'linked')
    linked.symlink_to(installed, target_is_directory=True)
    tools = Path(symlink_tmp, 'tools')
    tools.mkdir()
    driver = tools / 'driver.py'
    driver.write_text('')
    aliased_ruff = Path(symlink_tmp, 'aliased/.venv/bin/ruff')
    aliased_ruff.parent.mkdir(parents=True)
    aliased_ruff.symlink_to(driver)
    real_ruff = Path(symlink_tmp, 'real/.venv/bin/ruff')
    real_ruff.parent.mkdir(parents=True)
    real_ruff.write_text('')
    ruff_remainder = ('uv run --frozen --directory backend/api ruff check --fix tests/integration/test_approval_expiry.py'
                      ' && uv run --frozen --directory backend/api ruff format tests/integration/test_approval_expiry.py')

    custody = ('This command could run, copy or change a ship hook file or a row admission record (custody rule). '
               'Report the blocked scope to the driver.')
    build = ('cd /workspace/service-walkthroughs && npm run build'
             ' && node --test scripts/test-service-examples.mjs')
    build_payload = {'cwd': '/workspace/repo', 'tool_name': 'Bash'}
    for command, expected_reason in (
            (build, None),
            (build + ' && true', None),
            (build.rsplit(' ', 1)[0], custody),
            (build + ' scripts/other.test.mjs', custody)):
        result = hook('pre', {**build_payload, 'tool_input': {'command': command}}, env)
        actual_reason = result['hookSpecificOutput']['permissionDecisionReason'].split('\n', 1)[0] if denied(result) else None
        assert actual_reason == expected_reason, (command, result)

    assert denied(hook('pre', {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'ship:reviewer--sol', 'model': 'opus'}}, env))
    assert not denied(hook('pre', {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'ship:reviewer--sol'}}, env))
    assert not denied(hook('pre', {'tool_name': 'Agent', 'tool_input': {'subagent_type': 'Explore', 'model': 'haiku'}}, env))

    for agent in ['ship:writer--sol', 'ship:writer--sonnet', 'ship:writer--fable52']:
        destination_cases = ('setup.py', 'pkg/sitecustomize.py', 'pkg/usercustomize/__init__.py',
                             'lib/python3.13/x.py', 'x.pth', 'x.toml', 'lib/x.py', 'python3.13/x.py')
        destination_decisions = [
            denied(hook('pre', {**writer, 'agent_type': agent, 'tool_input': {
                'command': 'cd /repo && ' + sync_write.format(path=path) + 'ruff check'}}, env))
            for path in destination_cases]
        assert all(destination_decisions), (agent, list(zip(destination_cases, destination_decisions)))
        review_inputs = (
            'cd /repo/.venv/lib/python3.13/site-packages && '
            + sync_write.format(path='sitecustomize.py') + 'uv run --no-sync --project /repo ruff check',
            'cd /repo && ' + sync_write.format(path='backend.py') + 'uv run ruff check',
            'cd /repo && ' + sync_write.format(path='backend.py') + 'uv run ruff check --no-sync',
            'cd /repo && ' + sync_write.format(path='backend.py') + 'uv run --directory --no-sync ruff check',
            'cd - && ' + sync_write.format(path='sitecustomize/__init__.py') + 'uv run --no-sync ruff check',
            'cd sub && ' + sync_write.format(path='x.py') + 'ruff check x.py',
            sync_write.format(path='x.py') + 'ruff check x.py',
            'cd /repo && ' + sync_write.format(path='sitecustomize/__init__.py') + 'uv run --no-sync ruff check',
            sync_write.format(path=linked / 'x.py') + 'ruff check x.py',
            cat_append + ruff_remainder.replace('uv run ', 'uv run --no-sync '),
            cat_append + '.venv/bin/ruff check backend/api/tests/integration/test_approval_expiry.py',
            sync_write.format(path=driver) + f'{aliased_ruff} check {driver}',
        )
        decisions = [denied(hook('pre', {**writer, 'agent_type': agent, 'tool_input': {'command': cmd}}, env))
                     for cmd in review_inputs]
        assert decisions == [True] * len(review_inputs), (agent, decisions, review_inputs)
        for cmd in ['git push origin HEAD', 'git -C /w push origin HEAD', 'git -c core.x=y push',
                    'git --git-dir=/w/.git push', 'cd /w && git -C /w push',
                    'git -C "/a b" -c core.x=y --no-pager push', 'git --git-dir /w/.git push',
                    'git --no-pager push', 'git -C/w -ccore.x=y push',
                    'git commit -m "echo git push"', 'git commit -m "git push"',
                    'git -c core.sshCommand="ssh -F /dev/null" push',
                    'git -c user.name=A+B push', 'git -c user.name=A#B push',
                    'git -C /w#x push', 'git ' + '\\' + '\n' + 'push',
                    'echo `git push`', 'x=`git -C /w push`', '"`git push`"',
                    "bash -lc 'git -C /w push'", '/usr/bin/git push',
                    "sh -c 'git --attr-source HEAD push'", 'git push "',
                    'git 2>/dev/null push origin HEAD', 'git >log 2>&1 push', 'git &>/dev/null push',
                    'git -C $(pwd) push origin HEAD', 'git -C $(dirname $(pwd))/w push',
                    'git -C $(git push) status', 'git; /usr/bin/git push',
                    'git -C $(git -C $(git push)) status', 'git -C `pwd` push', 'git -C "$(pwd)" push',
                    'git -C >log . push origin HEAD', 'git >|log push origin HEAD', 'git <<<x push', 'git <<- log push origin HEAD\nlog', "git >'>' push origin HEAD", 'git <<- - push', 'git >&- push', 'git > `printf log` push origin HEAD', 'git >"$(x)" push', 'git <<< - push', "git $'push' origin HEAD", 'git $"push"', 'git -C "$PWD" push', 'git {push,} origin HEAD', "$'git' push origin HEAD", '$"git" push', 'g?t push', '/usr/bin/gi[t] push', '"$G" push', "$'git' $'push'", "$'git' p{u,}sh", 'git pu?h', 'git -C ~/w push', 'git -C $(pwd) pu""sh', 'git -C . pu""sh',
                    'g${X}it ${Y}push', 'git ${X:0:0}push', 'git ${Xr}push',
                    'pu{s,}h', 'git p*sh', 'git $(echo push)',
                    'cat <<EOF > f.py\n$(git push)\nEOF',
                    'cat <<\'EOF\' | bash\ngit push\nEOF',
                    'cat <<\'EOF\' > f.sh\ngit push\nEOF\n; bash f.sh',
                    'cat <<\'EOF\' > f\ngit push\nEOF\n&& git push',
                    'cat <<\'EOF\' > $X\ngit push\nEOF',
                    'cat <<\'EOF\' >| f.py\ngit push\nEOF',
                    'cat <<\'EOF\' > f.py\ngit push',
                    'cat >> f.py <<\'EOF\'; git push\nr.rpush("q", 1)\nEOF',
                    cat_append + ruff_remainder,
                    cat_append + 'git push origin HEAD',
                    cat_append + 'ruff format x && git push',
                    cat_append + "bash -c 'git push'",
                    cat_append + 'python3 f.py',
                    cat_append + "sh -c 'x'",
                    cat_append + 'uv run bash f.sh',
                    cat_append + 'timeout 5 sh f.sh',
                    cat_append + 'nohup python3.13 f.py',
                    cat_append + '"bash" f.sh',
                    cat_append + '`bash f.sh`',
                    cat_append + '$SHELL f.sh',
                    cat_append + 'uv run f.py',
                    cat_append + 'make',
                    cat_append + 'pytest',
                    cat_append + 'uv run --frozen pytest',
                    cat_append + 'ruff check x; bash f.sh',
                    cat_append + 'uv run --script f.py ruff check',
                    cat_append + 'uv run --with ./pkg ruff check',
                    cat_append + 'uv run --python f.py ruff check',
                    sync_write.format(path='backend/api/setup.py') + 'uv run --directory backend/api ruff check',
                    sync_write.format(path='backend/api/pyproject.toml') + 'uv run --frozen --directory backend/api ruff check',
                    sync_write.format(path='uv.lock') + 'uv run --frozen --directory backend/api ruff check',
                    sync_write.format(path='backend/api/setup.py') + 'uv run --no-sync --directory backend/api ruff check',
                    sync_write.format(path='.venv/bin/ruff') + 'uv run ruff check',
                    sync_write.format(path='bin/ruff') + 'ruff check',
                    sync_write.format(path='ruff') + 'ruff check',
                    sync_write.format(path='.venv/lib/python3.13/site-packages/x.pth') + 'ruff check',
                    'cat <<\'EOF\' > f.sh\ngit push\nEOF\nbash f.sh',
                    'git -C $(pwd) status',
                    'git -C "$W" push', 'git -C "${W}" push origin HEAD', 'git --work-tree "$W" push',
                    'git --git-dir "$G" status', 'git --work-tree "$W" diff --stat',
                    'git -C $W status', 'git -C "$W" status; git -C $W status', 'git -C "$W" $CMD',
                    'git -C "$W" -c x=y push', 'git -c "$X" status', 'git -C "$W*" status',
                    'git -C ""$W status', 'git -C "$W"$X status', 'git -C "$W"" push" status',
                    'git "-C" $W status', 'git -C "$W"x status', 'git -C "$W" status; echo $W',
                    'git -C "x $W" status', "git -C '$W' status; git -C $W status",
                    'git -C ""$W"" status', 'git -C x"$W" status', 'git -C "$W" status # $W',
                    'eval git -C "$W"', 'watch git -C "$W" status', 'bash -c "git -C \\"$W\\""',
                    'bash <<EOF\ngit -C "$W"\nEOF', 'git --shallow-file -C "$W"', 'eval "git -C \\"$W\\" status"',
                    "bash -lc 'git -C \"$W\" push'", "bash -lc 'git -C \"$W\" status'",
                    'bash <<EOF\n:; git -C "$W"\nEOF', 'bash <\\\n<EOF\n:; git -C "$W"\nEOF', 'git -C "$W" "$CMD"',
                    '''bash -c 'bash -c "git -C \\"$W\\""' ''', '''bash -c 'bash <''<EOF\n:; git -C "$W"\nEOF' ''',
                    '`echo eval` git -C "$W"', "eval : ';' git -C \"$W\"", 'eval : \\; git -C "$W"',
                    "# '\nbash -c \"git -C \\\"$W\\\"\"\n# '", "echo $'x'; git -C \"$W\" status",
                    'eval ${E:-:;git -C "$W" }', 'eval ${E:-(git -C "$W" )}', 'a=(git -C "$W"); eval ${a[@]}',
                    'declare -a a=(git -C "$W"); eval ${a[@]}', '((git -C "$W" ))', 'echo $((git -C "$W" ))',
                    'echo $[0|git -C "$W" ]', 'a[0|git -C "$W" ]=1', 'a[(git -C "$W" )]=1', 'a[0&git -C "$W" ]+=1',
                    'eval @(git -C "$W" )', 'eval !(git -C "$W" )', 'eval +(git -C "$W" )',
                    'for x (git -C "$W") eval $x', 'foreach x (git -C "$W")\neval $x\nend', '( git -C "$W" status )',
                    'git --version && /usr/bin/ssh -C "$W" h', 'git -C ; /usr/bin/ssh -C "$W" h',
                    'git --version\n/usr/bin/ssh -C "$W" h', 'Y=$(git --version); /usr/bin/ssh -C "$W" h',
                    'Y=$(git --version)&&/usr/bin/ssh -C "$W" h',
                    'gh pr merge 3 --squash', 'cd x && gh pr merge 3 --squash', 'npm publish', 'vercel --prod', 'terraform apply']:
            assert denied(hook('pre', {**writer, 'agent_type': agent, 'tool_input': {'command': cmd}}, env)), (agent, cmd)
        for cmd in [
                    cat_append + ('/workspace/repo/backend/api/.venv/bin/ruff check --fix '
                                  'backend/api/tests/integration/test_approval_expiry.py && '
                                  '/workspace/repo/backend/api/.venv/bin/ruff format '
                                  'backend/api/tests/integration/test_approval_expiry.py'),
                    cat_append + 'ruff check backend/api/tests/integration/test_approval_expiry.py',
                    sync_write.format(path=driver) + f'{real_ruff} check {driver}',
                    cat_append + 'ruff format a.py && ruff check --fix a.py',
                    'cd /workspace/repo && ' + sync_write.format(path='tests/x.py') + 'ruff format tests/x.py',
                    'cat <<\'EOF\' > tests/test_queue.py\nimport redis\n\ndef test_push(r):\n    r.rpush("jobs", *[1, 2])\n    assert r.lrange("jobs", 0, -1) == [b"1", b"2"]\nEOF',
                    'cat <<\'EOF\' > tests/test_queue.py\ndef test_queue(r):\n    jobs = {}\n    r.lpush("jobs", 1)\n    assert r.lrange("jobs", 0, -1) == [b"1"]\nEOF',
                    'cat <<"EOF" > f.py\nr.rpush("q", [1])\nEOF',
                    'cat > f.py <<\'EOF\'\nr.rpush("q", [1])\nEOF',
                    'cd /w && cat <<-\'EOF\' >> f.py\n\tr.rpush("q", [1])\n\tEOF\ncat f.py',
                    'cd /w && cat >> f.py <<-"EOF"\n\tr.lpush("q", {})\n\tEOF',
                    'git merge origin/main', 'git fetch origin main && git merge origin/main',
                    'git -C /w status', 'git -C /w merge origin/main',
                    'git -c push.default=current status', 'git -C push-service status',
                    'git -C . status 2>&1', 'git log --grep push 2>/dev/null', 'git log >push',
                    'git -C /w commit -m "no push here"', 'git commit -m "push"', 'git log --grep push',
                    'git commit -m "no push here"', 'gh pr view 3', 'npm test', 'git status',
                    'git -C "$W" status', 'git -C "${W}" log --oneline -3',
                    "printf 'HEAD %s\\n' x; git -C \"$W\" status"]:
            assert not denied(hook('pre', {**writer, 'agent_type': agent, 'tool_input': {'command': cmd}}, env)), (agent, cmd)
    assert not denied(hook('pre', {'agent_type': 'ship:driver', 'tool_name': 'Bash', 'tool_input': {'command': 'git push'}}, env))
    assert denied(hook('pre', {**writer, 'tool_name': 'Write', 'tool_input': {'file_path': '/r/.claude/settings.local.json'}}, env))
    assert denied(hook('pre', {**writer, 'tool_name': 'Edit', 'tool_input': {'file_path': f'{tmp}/.claude/CLAUDE.md'}}, env))
    assert not denied(hook('pre', {**writer, 'tool_name': 'Edit', 'tool_input': {'file_path': '/r/src/app.py'}}, env))

    matcher = json.loads(HOOK.with_name('hooks.json').read_text())['hooks']['PreToolUse'][0]['matcher']
    for action in ['create_input', 'update_input', 'set_input_status']:
        tool = f'mcp__bettercoding__{action}'
        assert re.fullmatch(matcher, tool), tool
        for agent in ['ship:writer--sol', 'ship:writer--sonnet', 'ship:writer--fable52']:
            assert denied(hook('pre', {'agent_type': agent, 'tool_name': tool}, env)), (agent, tool)
        assert not denied(hook('pre', {'agent_type': 'ship:driver', 'tool_name': tool}, env)), tool
    for action in ['get_input', 'list_inputs', 'get_input_events']:
        assert not denied(hook('pre', {**writer, 'tool_name': f'mcp__bettercoding__{action}'}, env)), action

    researcher = {'agent_type': 'ship:researcher--luna', 'agent_id': 'r1', 'tool_name': 'mcp__fff__grep', 'tool_input': {}}
    for _ in range(40):
        assert not denied(hook('pre', researcher, env))
    assert denied(hook('pre', researcher, env))
    assert not denied(hook('pre', {**researcher, 'agent_id': 'r2'}, env))

print('ultraship hooks: ok')


class PreInputTests(unittest.TestCase):
    def test_bash_pre_hook_blocks_process_failure(self):
        config = json.loads(HOOK.with_name('hooks.json').read_text())
        hooks = [hook for entry in config['hooks']['PreToolUse']
                 if re.fullmatch(entry['matcher'], 'Bash') for hook in entry['hooks']]
        self.assertTrue(any(
            hook.get('type') == 'command'
            and hook.get('command') == 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/ultraship.py" pre'
            and hook.get('onFailure') == 'block'
            for hook in hooks
        ))
        self.assertTrue(all(hook.get('onFailure') == 'block' for hook in hooks))

    def test_pre_denies_input_that_is_not_a_json_object(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = {**os.environ, 'HOME': temporary, 'XDG_STATE_HOME': temporary}
            for raw in ('', 'not json', '{', '[]', 'null', '"Bash"', '1'):
                with self.subTest(raw=raw):
                    result = subprocess.run([sys.executable, str(HOOK), 'pre'], input=raw,
                                            capture_output=True, text=True, env=env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = json.loads(result.stdout or '{}').get('hookSpecificOutput', {})
                    self.assertEqual(output.get('permissionDecision'), 'deny')
                    reason, _, retry = output['permissionDecisionReason'].partition('\n')
                    self.assertEqual(reason, (
                        'The ship hook could not read its input as a JSON object, so it denies this call. '
                        'Report the blocked scope to the driver.'))
                    self.assertEqual(retry, 'Retry in a form that meets the rule above, or continue independent work. '
                                     'If the step stays blocked, send one line to the role named above, '
                                     'else to your superior.')


class CompoundReadHookTests(unittest.TestCase):
    search = ('''ls /workspace/reports; grep -rl "sample notices" /workspace/reports --include="*.py" '''
              '''2>/dev/null | grep -v "/tests/" | awk -F/ '{print $7"/"$8"/"$9" :: "$NF}' | sort -u | tail -15''')
    metadata = 'gh pr view 235 --repo sample/project --json number,headRefOid,mergeStateStatus'
    custody = 'This command could run, copy or change a ship hook file or a row admission record (custody rule).'

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = home / 'state'
        self.cwd = home / 'repo'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': str(home), 'XDG_STATE_HOME': str(self.state)}))
        self.enterContext(patch.object(ultraship, 'STATE', self.state / 'ultraship'))
        self.enterContext(patch.object(ultraship.subprocess, 'run', side_effect=AssertionError('fixture ran a process')))

    def pre(self, command):
        event = {'cwd': str(self.cwd), 'tool_name': 'Bash', 'tool_input': {'command': command}}
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def assert_refused(self, command, reason):
        result = self.pre(command)
        self.assertEqual(result.get('permissionDecision'), 'deny', result)
        self.assertIn(reason, result['permissionDecisionReason'])

    def test_compound_metadata_read(self):
        for pattern in ('bash', "'bash'"):
            inspection = f'grep -n {pattern} /workspace/reports/notes.txt'
            for command in (f'{inspection} && {self.metadata}', f'{self.metadata}; {inspection}'):
                with self.subTest(command=command):
                    self.assertEqual(self.pre(command), {})

    def test_compound_search_field_separator(self):
        for command in (self.search, self.search.replace('awk -F/', 'awk -F:')):
            with self.subTest(command=command):
                self.assertEqual(self.pre(command), {})

    def test_literal_custody_message_search_and_checksum_pass(self):
        (self.cwd / 'plugins/cache').mkdir(parents=True)
        (self.cwd / 'refusal-summary.md').touch()
        query = 'Only the text_lint hook reads or writes refusal receipts'
        command = f'grep -rl "{query}" plugins/cache/ 2>/dev/null | head; sha256sum refusal-summary.md'
        self.assertEqual(self.pre(command), {})

    def test_report_probe_keeps_interpreter_protection(self):
        report = r'''python3 -c "import re; from pathlib import Path; h=Path('report.html').read_text(); print(len(re.findall(r'data:[^\"\')]+', h)))"'''
        self.assert_refused(report, self.custody)

    def test_compound_search_keeps_program_checks(self):
        self.assert_refused(self.search + ' | "$program"', self.custody)

    def test_pgrep_full_wait_loop_is_refused(self):
        for command in ('while pgrep -f battery.sh; do sleep 30; done',
                        'until ! pgrep -fl x >/dev/null; do sleep 5; done',
                        'while true; do pgrep -af x || break; sleep 5; done',
                        'while [ -n "$(pgrep -f x)" ]; do sleep 5; done'):
            with self.subTest(command=command):
                for reason in ('`tail --pid=<pid> -f /dev/null`', 'wait for CI with `skills/ship/scripts/watch-checks.sh`',
                               'Rule: pgrep wait loop.'):
                    self.assert_refused(command, reason)

    def test_lone_pgrep_full_and_plain_pgrep_loop_are_allowed(self):
        for command in ('pgrep -f battery.sh', 'while pgrep battery; do sleep 5; done',
                        'while true; do sleep 5; done; pgrep -f x',
                        'while pgrep -Gstaff node; do sleep 5; done', 'while pgrep -Fpidfile; do sleep 5; done'):
            with self.subTest(command=command):
                self.assertEqual(self.pre(command), {})


class MergeCommentGateTests(unittest.TestCase):
    """A driver `/merge` comment needs a ready PR and green required checks; `gh` and watch-checks.sh are stubbed."""
    command = "gh pr comment https://github.com/o/r/pull/7 --body '/merge fix(x): y'"

    wait = 'then post `/merge` again'

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.home / 'state')}))
        self.enterContext(patch.object(ultraship, 'STATE', self.home / 'state/ultraship'))
        self.view, self.view_exit, self.view_error = '{"isDraft": false, "headRefOid": "abc123"}', 0, None
        self.checks_exit, self.checks_out = 0, ''
        self.calls = []
        self.enterContext(patch.object(ultraship.subprocess, 'run', side_effect=self.stub))

    def stub(self, argv, **kwargs):
        self.calls.append((argv, kwargs.get('env', {}).get('WATCH_CHECKS_IGNORE')))
        if argv[:3] == ['gh', 'pr', 'view']:
            if self.view_error:
                raise self.view_error
            return subprocess.CompletedProcess(argv, self.view_exit, self.view, '')
        if argv[:2] == ['bash', str(ultraship.WATCH_CHECKS)]:
            return subprocess.CompletedProcess(argv, self.checks_exit, self.checks_out, '')
        raise AssertionError(f'unexpected process {argv}')

    def pre(self, command):
        event = {'tool_name': 'Bash', 'agent_type': 'ship:driver', 'tool_input': {'command': command}}
        with redirect_stdout(io.StringIO()) as output:
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def assert_refused(self, command, reason, wait=True):
        result = self.pre(command)
        self.assertEqual(result.get('permissionDecision'), 'deny', result)
        text = result['permissionDecisionReason']
        self.assertIn(reason, text)
        self.assertEqual(self.wait in text, wait, text)
        return text

    def test_draft_pr_is_refused(self):
        self.view = '{"isDraft": true, "headRefOid": "abc123"}'
        self.assert_refused(self.command, 'o/r#7 is a draft')
        self.assertEqual([argv[0] for argv, _ in self.calls], ['gh'])

    def test_every_comment_form_on_a_draft_is_refused(self):
        self.view = '{"isDraft": true, "headRefOid": "abc123"}'
        body_file = self.home / 'body.md'
        body_file.write_text('Ready.\n/merge fix: y\n')
        for command in (
                "gh pr comment 7 -R o/r -b '/merge fix: y'",
                "gh pr comment 7 --repo=o/r --body='/merge fix: y'",
                "gh pr -R o/r comment 7 -b '/merge fix: y'",
                "gh pr --repo o/r comment 7 --body '/merge fix: y'",
                "gh issue comment 7 --repo o/r --body '/merge fix: y'",
                "gh pr review 7 --repo o/r --comment -b '/merge fix: y'",
                "gh pr comment 7 -R o/r -b '/merge fix: y'\necho --body ok",
                "gh pr comment 7 -R o/r 2>/dev/null -b '/merge fix: y'",
                "gh pr comment 7 -R o/r -b '/merge fix: y' # --body ok",
                "gh pr comment 7 -R o/r --body-file - <<'EOF'\n/merge x\nEOF",
                "gh pr comment 7 -R o/r -F - <<'EOF'\nThanks, fixed in the next commit.\nEOF",
                "gh pr comment 7 -R o/r -b '\ufeff/merge fix: y'",
                f'gh pr comment 7 -R o/r --body-file {body_file}',
                "gh pr comment 7 -R o/r -b '/MERGE fix: y'"):
            with self.subTest(command=command):
                self.assert_refused(command, 'o/r#7 is a draft')

    def test_body_file_the_command_can_write_or_hide_runs_the_check(self):
        self.view = '{"isDraft": true, "headRefOid": "abc123"}'
        (self.home / '.scratch').mkdir()
        benign, body, url = self.home / '.scratch/c.md', self.home / '.scratch/body.md', 'https://github.com/o/r/pull/7'
        benign.write_text('Summary of the review\n')
        body.write_text('/merge fix(x): y\n')
        # Bash leaves a quoted tilde literal, so gh reads `./~/x.md`; the hook must not trust the benign `$HOME/x.md`.
        (self.home / 'x.md').write_text('Summary of the review\n')
        for command in (
                f'gh pr comment 7 -R o/r -F /dev/stdin < {body}',
                f'gh pr comment {url} --body "$(cat {body})"',
                f'B=$(cat {body}); gh pr comment {url} -b "$B"',
                f'gh pr comment {url} --body-file "~/x.md"',
                f'gh pr comment {url} --body-file ~"/x.md"',
                f"printf '/merge\\n' > {benign} && gh pr comment 7 -R o/r -F {benign}",
                f'''gh pr comment 7 -R "$(printf '/merge fix\\n' > {benign}; echo o/r)" -F {benign}''',
                f'''X="$(printf '/merge fix\\n' > {benign})" gh pr comment {url} -F {benign}''',
                f'gh pr comment {url} --body-file ~/.scratch/body.md',
                f'gh pr comment {url} --body-file "$HOME/.scratch/body.md"',
                f'cd {self.home} && gh pr comment {url} -F .scratch/body.md',
                f'gh pr comment {url} --body-file .scratch/c.md'):
            with self.subTest(command=command):
                result = self.pre(command)
                self.assertEqual(result.get('permissionDecision'), 'deny', result)
                self.assertIn('Ship posts `/merge` only on a ready PR', result['permissionDecisionReason'])

    def test_unquoted_brace_body_word_runs_the_check(self):
        self.view = '{"isDraft": true, "headRefOid": "abc123"}'
        for command in ('gh pr comment 7 -R o/r -b {/merge,}', 'gh pr comment 7 -R o/r -b {/mer,}ge',
                        'gh pr comment 7 -R o/r --body={/merge,}', 'gh pr comment 7 -R o/r -b x}'):
            with self.subTest(command=command):
                self.assert_refused(command, 'o/r#7 is a draft')
        for command in ("gh pr comment 7 -R o/r -b 'Fixed {x}'", 'gh pr comment 7 -R o/r -b "Fixed {x}"'):
            with self.subTest(command=command):
                self.calls.clear()
                self.assertEqual(self.pre(command), {})
                self.assertEqual(self.calls, [])

    def test_hidden_subcommand_and_api_comment_writes_run_the_check(self):
        self.view = '{"isDraft": true, "headRefOid": "abc123"}'
        body = self.home / 'body.md'
        body.write_text('/merge fix: y\n')
        for command in ('gh pr {comment,} 7 -R o/r -b /merge', 'gh api repos/o/r/issues/7/comments -f body=/merge',
                        "eval 'gh pr comment 7 --repo o/r --body /merge'",
                        f'xargs -a {body} gh pr comment 7 --repo o/r --body',
                        'gh pr comment 7 --repo o/r --{body,body}=/m{x,erge}',
                        'gh api -q.f repos/o/r/issues/7/comments -f body=/merge',
                        "gh api 'repos/o/r/issues/7/comments?a=1' -f body=/merge",
                        'gh api repos/o/r/pulls/7/reviews -f event=COMMENT -f body=/merge',
                        'X=body; Y=/mer; gh pr comment 7 --repo o/r --$X="$Y"ge',
                        'gh pr c[o]mment 7 --repo o/r --body /merge',
                        'gh api -X POST repos/o/r/issues/7/comments --raw-field body=/merge',
                        f'gh api repos/o/r/issues/7/comments -F body=@{body}',
                        f'gh api repos/o/r/issues/7/comments --input {body}'):
            with self.subTest(command=command):
                self.assert_refused(command, 'o/r#7 is a draft')
        for command in ('gh api repos/o/r/issues/comments/5 -X PATCH -f body=/merge',
                        'gh api repos/$R/issues/7/comments -f body=/merge', 'gh api $EP -f body=/merge',
                        'gh api -H repos/o/r/issues/1/comments repos/o/r/issues/7/comments -f body=/merge',
                        'gh api repos/o/r/issues/7/comm*nts -f body=/mer"ge"',
                        'gh api repos/o/r/issues/7/comments -f{body=/m,x=}erge',
                        'gh api repos/o/r/pulls/7/comments/9/replies -F body={/merge,}',
                        "gh api graphql -f query='mutation{addComment(input:{subjectId:\"x\",body:\"/merge\"})}'"):
            with self.subTest(command=command):
                self.assert_refused(command, 'could not parse the PR number', wait=False)
        self.assertEqual(self.pre('G=gh; "$G" pr comment 7 --body /merge').get('permissionDecision'), 'deny')
        for command in (f'gh api -H graphql repos/o/r/issues/7/comments -F body=@{body}',
                        f'gh api repos/o/r/issues/7/c%6fmments -F body=@{body}',
                        f'gh api repos/o/r/issues/7/x/../comments -F body=@{body}',
                        'gh {pr,} comment 7 -R o/r -b /merge', 'gh $SUB comment 7 -R o/r -b /merge',
                        f'gh {{api,}} repos/o/r/issues/7/comments -f body="$(cat {body})"',
                        "gh api /graphql -f query='mutation{addComment(input:{subjectId:\"x\",body:\"/merge\"})}'",
                        "gh api -q.b graphql -f query='mutation{addComment(input:{body:\"/merge\"})}'",
                        'gh api REPOS/O/R/ISSUES/7/COMMENTS -f body=/merge',
                        f'gh api -H graphql repos/o/r/issues/7/c%6fmments -F body=@{body}',
                        f'gh api -H graphql $EP -F body=@{body}',
                        f'gh api graphql -f query="$(cat {body})"',
                        'gh api graphql -f "$K"=x',
                        "bash <<'EOF'\ngh pr comment 7 --repo o/r --body /merge\nEOF",
                        "echo 'gh pr comment 7 --repo o/r --body /merge' | bash",
                        "bash -c 'gh pr comment 7 --repo o/r --body /merge'",
                        "python3 - <<'EOF'\nimport subprocess\n"
                        "subprocess.run(['gh', 'pr', 'comment', '7', '--repo', 'o/r', '--body', '/merge'])\nEOF",
                        f'gh api -t -f repos/o/r/issues/7/c%6fmments -F body=@{body}',
                        f'gh api repos/o/r/issues/7/./comments -F body=@{body}',
                        f'gh api a=b/../repos/o/r/issues/7/c%6fmments -F body=@{body}',
                        f'gh api a=b/../repositories/1/issues/7/c%6fmments --input {body}',
                        f'gh api -t -XGET a=b/../repositories/1/issues/7/c%6fmments --input {body}',
                        f'gh api -X GET -iXPOST a=b/../repositories/1/issues/7/c%6fmments --input {body}',
                        "echo L21lcmdl | base64 -d | xargs -I{} bash -c 'gh pr comment 7 --repo o/r --body {}'",
                        'gh api repos/o/r/pulls/7/merge-notes -f body=/merge',
                        "gh api graphql -f query='mutation($b:String!){addComment(input:{body:$b})}' -f b=\"$B\""):
            with self.subTest(command=command):
                self.assert_refused(command, 'could not parse the PR number', wait=False)

    def test_api_replies_and_reads_run_no_check(self):
        reply = self.home / 'reply.md'
        reply.write_text('Fixed in the next commit.\n')
        for command in (f'gh api repos/o/r/pulls/7/comments/9/replies -F body=@{reply}',
                        "gh api repos/o/r/pulls/7/comments/9/replies -f body='Fixed in abc123.'",
                        'gh api --paginate repos/o/r/pulls/7/comments', 'gh api repos/o/r/pulls/7 -f title=x',
                        'gh api repos/{owner}/{repo}/pulls/7/comments', 'gh api repos/o/r/pulls/$N/comments',
                        "gh api graphql -f query='query{viewer{login}}'",
                        "gh api graphql -f query='mutation($id:ID!){resolveReviewThread(input:{threadId:$id})"
                        "{thread{isResolved}}}' -f id=\"$THREAD\"",
                        "gh api graphql -f query='query{node(id:\"x\"){...on PullRequest{number}}}'",
                        "gh api repos/o/r/pulls/7/comments/9/replies -f body='Fixed in https://github.com/o/r/commit/a1.'",
                        "gh api repos/o/r/pulls/7/comments/9/replies -f body='Done... 95%'",
                        "gh api repos/o/r/pulls/7/comments/9/replies -f body='The gate reads gh api repos/o/r/... calls.'"):
            with self.subTest(command=command):
                self.calls.clear()
                self.assertEqual(self.pre(command), {})
                self.assertEqual(self.calls, [])

    def test_ordinary_comments_run_no_check(self):
        plain_file = self.home / 'plain/merge.md'
        plain_file.parent.mkdir()
        plain_file.write_text('Summary of the review\n')
        long_file = self.home / 'long.md'
        long_file.write_text('x' * 65537 + '\n/merge fix: y\n')
        for command in (
                f'gh pr comment 7 -R o/r --body-file {long_file}',
                "gh pr comment 7 -R o/r -b 'Ready for review'",
                "gh pr comment 7 -R o/r -b 'Send /merge after CI'",
                "gh pr comment 7 -R o/r -b '/merged already'",
                "gh pr comment 7 -R o/r -b 'Run `/merge` after CI'",
                f'gh pr comment 7 -R o/r --body-file {plain_file}'):
            with self.subTest(command=command):
                self.calls.clear()
                self.assertEqual(self.pre(command), {})
                self.assertEqual(self.calls, [])

    def test_red_or_pending_checks_are_refused(self):
        for code in (1, 2, 3):
            with self.subTest(code=code):
                self.checks_exit = code
                self.assert_refused(self.command, 'required checks are not green at abc123')
        self.checks_exit = 5
        self.assert_refused(self.command, 'the branch conflicts with its base; merge the base branch', wait=False)

    def test_gh_failure_or_unparsed_pr_is_refused(self):
        self.view_exit = 1
        self.assert_refused(self.command, 'the draft check could not run')
        self.view_exit = 0
        for error in (subprocess.TimeoutExpired(['gh'], 20), OSError('gh is missing')):
            with self.subTest(error=type(error).__name__):
                self.view_error = error
                self.assert_refused(self.command, f'could not run: {type(error).__name__}')
        self.view_error, self.view = None, 'not json'
        self.assert_refused(self.command, 'could not run: JSONDecodeError')
        self.assert_refused("gh pr comment 7 --body '/merge fix(x): y'", 'could not parse the PR number and repository',
                            wait=False)

    def test_empty_required_set_after_ignore_is_refused(self):
        self.checks_exit = 4
        self.checks_out = ('cannot determine required contexts for o/r base main: '
                           'WATCH_CHECKS_IGNORE removed every required context\n')
        text = self.assert_refused(self.command, 'the base branch of o/r requires no check before `/merge`', wait=False)
        self.assertIn('Waiting changes nothing.', text)
        self.assertIn('Ask the CoC how this PR may merge.', text)
        self.checks_out = 'cannot determine required contexts: branch rules read failed: HTTP 502\n'
        self.assert_refused(self.command, 'watch-checks.sh exited 4: cannot determine required contexts')

    def test_ready_pr_with_green_checks_is_allowed(self):
        for command in (self.command, "gh pr comment 7 --repo o/r --body '/merge fix(x): y'"):
            with self.subTest(command=command):
                self.calls.clear()
                self.assertEqual(self.pre(command), {})
                self.assertEqual(self.calls, [
                    (['gh', 'pr', 'view', '7', '--repo', 'o/r', '--json', 'isDraft,headRefOid'], None),
                    (['bash', str(ultraship.WATCH_CHECKS), 'https://github.com/o/r/pull/7', '0', '0'],
                     'Merge Queue Gate')])


class LiteralCustodyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.home / 'repo'
        self.cwd.mkdir()
        self.scratch = self.home / '.scratch'
        self.scratch.mkdir()
        self.state = self.home / 'state'
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.state),
                                                   'CLAUDE_CONFIG_DIR': str(self.cwd / '.claude')}))
        for name in ('P', 'COC_CONFIG', 'CHILD'):
            os.environ.pop(name, None)
        self.enterContext(patch.object(ultraship, 'STATE', self.state / 'ultraship'))
        self.enterContext(patch.object(ultraship.subprocess, 'run', side_effect=AssertionError('fixture ran a process')))

    def pre(self, command, caller='ship:writer--sol'):
        event = {'cwd': str(self.cwd), 'tool_name': 'Bash', 'agent_type': caller,
                 'tool_input': {'command': command}}
        with redirect_stdout(io.StringIO()) as output:
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def assert_allowed(self, command, caller='ship:writer--sol'):
        decision = self.pre(command, caller)
        self.assertEqual(decision, {}, decision.get('permissionDecisionReason', decision))

    def assert_denied(self, command, reason, caller='ship:writer--sol'):
        decision = self.pre(command, caller)
        self.assertEqual(decision.get('permissionDecision'), 'deny', decision)
        self.assertIn(reason, decision['permissionDecisionReason'])

    def test_literal_oxlint_with_scratch_output(self):
        command = ('node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON node_modules/oxlint/bin/oxlint '
                   '-c oxlint.config.ts --threads=1 ../lanes/synthetic/.github/scripts/dashboard.test.mjs')
        self.assert_allowed(command + ' > ../.scratch/dashboard-oxlint.log 2>&1', caller='')

    def test_literal_node_check_in_repository(self):
        for source in ('.github/scripts/dashboard.test.mjs', '../lanes/synthetic/.github/scripts/dashboard.test.mjs'):
            with self.subTest(source=source):
                self.assert_allowed(f'node --check {source}', caller='')

    def test_node_script_parent_traversal_stays_denied(self):
        self.assert_denied('node --check ../lanes/synthetic/.github/scripts/dashboard.test.mjs',
                           'inline interpreter code rule')

    def test_literal_scratch_redirect(self):
        (self.cwd / 'data').symlink_to(self.state / 'ultraship/text-lint', target_is_directory=True)
        command = r"printf '%s\n' 'Example: ${XDG_STATE_HOME}/sample [text]'"
        self.assert_allowed(command + ' >> ../.scratch/example.log 2>&1')

    def test_inert_scratch_heredoc(self):
        command = "cat > ../.scratch/example.md <<'END'\nExample: ${XDG_STATE_HOME}/sample [text]\nEND\n"
        self.assert_allowed(command)

    def test_literal_grep_on_clone_and_packaged_source(self):
        (self.cwd / 'clone/.git').mkdir(parents=True)
        (self.cwd / 'data').symlink_to(self.state / 'ultraship/text-lint', target_is_directory=True)
        for source in ('clone/plugins/ship/hooks/ultraship.py',
                       '.claude/plugins/cache/ultraship/ship/0.0.0/hooks/ultraship.py'):
            target = self.cwd / source
            target.parent.mkdir(parents=True)
            target.write_text('Synthetic source.\n')
            command = f'grep -nE "XDG_STATE_HOME|text_lint.py hook" {source}'
            with self.subTest(source=source):
                self.assert_allowed(command)

    def test_literal_data_keeps_interpreter_checks(self):
        self.assert_denied('grep -n "$(python3 text_lint.py hook)" example.py', 'inline interpreter code rule')
        self.assert_denied('node --unknown-option example.mjs', 'inline interpreter code rule')

    def test_exact_custody_forms_allow_both_callers(self):
        repo = str(self.cwd)
        writer = HOOK.with_name('text_lint.py')
        for name in ('promises.py', 'slack_post.py'):
            (self.cwd / name).touch()
        commands = (
            "git grep -n 'text_lint hook' -- plugins/ship/hooks/ultraship.py"
            " && git grep -i -w -F -l -e 'example' -- README.md docs/",
            f'cd {repo} && python3 tools/ledger_answers.py "00000000-0000-4000-8000-000000000001=x"; '
            f'P={repo}/promises.py; export COC_CONFIG={repo}/config.json; '
            'python3 $P add --promise "x" --due 2026-11-27T10:00Z --driver "y" | grep \'"id"\'',
            f'cd {repo} && printf \'%s\\n\' "x" > slack-x.txt && P={repo}/slack_post.py '
            f'&& COC_CONFIG={repo}/config.json python3 $P --channel D0 --text-file {repo}/slack-x.txt | tail -c 120',
            f'P={repo}/promises.py; python3 "$P" "$P"',
            *(f'python3 {writer} {kind} < draft.txt' for kind in ('peer', 'decision', 'result')),
        )
        for caller in ('', 'ship:driver--sol'):
            for command in commands:
                with self.subTest(caller=caller, command=command):
                    decision = self.pre(command, caller)
                    self.assertNotEqual(decision.get('permissionDecision'), 'deny', decision)

    def test_exact_custody_forms_keep_main_denials(self):
        for caller in ('', 'ship:driver--sol'):
            for command in (f'P={self.cwd}/$CHILD; python3 $P', 'python3 $P'):
                with self.subTest(caller=caller, command=command):
                    self.assert_denied(command, ultraship.CUSTODY_UNRESOLVED, caller)
        for command in (
                f'P={self.cwd}/a.py; P={self.cwd}/b.py; python3 $P',
                f'P={self.cwd}/a.py; python3 ${{P}}', f'P={self.cwd}/a.py; python3 $P:h',
                f'P={self.cwd}/a.py; python3 "$(cat $P)"', f'P={self.cwd}/a.py; python3 "$P" `pwd`',
                f'P={self.cwd}/$CHILD; python3 $P', f'P={self.cwd}/a.py; python3 $P > out.txt'):
            with self.subTest(command=command):
                self.assertIsNone(ultraship.custody_bound_command(command))

    def test_tracked_git_fixed_string_search_treats_hook_name_as_data(self):
        prefix = "git grep -n -F 'fixture: text_lint.py hook'"
        paths = 'docs/example.txt tests/example.txt'
        search = f'{prefix} origin/main -- {paths}'
        for caller in ('', 'ship:driver--sol'):
            with self.subTest(caller=caller):
                self.assert_allowed(f'{prefix} -- {paths}', caller)
                self.assert_allowed(search, caller)

    def test_bound_command_refuses_relative_and_parent_directory_operands(self):
        grant = self.home / '.local/state/ultraship/account-grants/fixture.json'
        grant.parent.mkdir(parents=True)
        grant.touch()
        logical = self.cwd / 'logical'
        logical.mkdir()
        physical = self.scratch / 'physical/child'
        physical.mkdir(parents=True)
        (logical / 'link').symlink_to(physical, target_is_directory=True)
        (logical / 'draft.txt').symlink_to(grant)
        script = self.cwd / 'helper.py'
        script.touch()
        tail = (f"printf '%s\\n' x > draft.txt && P={script} "
                f'&& COC_CONFIG={self.cwd}/config.json python3 $P | tail -c 120')
        for directory in (logical / 'link/..', 'logical'):
            command = f'cd {directory} && {tail}'
            with self.subTest(directory=directory):
                self.assertIsNone(ultraship.custody_bound_command(command))
                for caller in ('', 'ship:driver--sol'):
                    self.assert_denied(command, 'Rule: custody-scope.', caller)

    def test_bound_command_with_literal_cdpath_keeps_the_original_custody_verdict(self):
        directory = self.cwd / 'entered'
        directory.mkdir()
        script = self.cwd / 'helper.py'
        script.touch()
        command = (f'cd {directory} && printf \'%s\\n\' "cdpath" > ordinary.txt && P={script} '
                   f'&& COC_CONFIG={self.cwd}/config.json python3 $P | tail -c 120')
        expanded, _, _ = ultraship.custody_bound_command(command)
        event = {'cwd': str(self.cwd), 'tool_name': 'Bash', 'tool_input': {'command': expanded}}
        self.assertEqual(ultraship.receipt_custody(event, exact_forms=False, verified_cd=str(directory)), 'soft')
        for caller in ('', 'ship:driver--sol'):
            self.assert_denied(command, ultraship.CUSTODY_UNRESOLVED, caller)

    def test_custody_rescan_discards_warning_and_emitted_decision(self):
        def warning(*args, **kwargs):
            ultraship.warn('S2', 'fixture warning')

        def ask(*args, **kwargs):
            print('{"hookSpecificOutput": {"permissionDecision": "ask"}}')

        with patch.object(ultraship, 'WARNINGS', ['existing warning']), redirect_stdout(io.StringIO()) as output:
            for scan in (warning, ask):
                with self.subTest(scan=scan.__name__), patch.object(ultraship, 'receipt_custody', side_effect=scan):
                    self.assertIsNone(ultraship.custody_rescan({'tool_name': 'Bash'}, None))
                    self.assertEqual(ultraship.WARNINGS, ['existing warning'])
            self.assertEqual(output.getvalue(), '')

    def test_main_custody_gaps_receive_no_allowance(self):
        writer = HOOK.with_name('text_lint.py')
        commands = (
            f"git grep -n 'text_lint hook' -- README.md && git diff --output={writer} -- README.md",
            f"sed --in-pl -e 's/a/b/' {writer}", f'cat {writer} | python3 -',
            'd=/fixture; ((\n  1 << 2\n)); cat "$d/fixture.json"\n2\n',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(ultraship.custody_grep_paths(command))
                self.assertIsNone(ultraship.custody_bound_command(command))

    def test_literal_node_keeps_custody_checks(self):
        self.assert_denied('node --unknown-option example.mjs', ultraship.RECEIPT_CUSTODY, caller='')


class ReceiptCustodyTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(temporary).resolve() / 'custom-state'
        self.cwd = Path(temporary).resolve() / 'repo'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': temporary, 'XDG_STATE_HOME': str(self.state)}))
        self.store = self.state / 'ultraship' / 'text-lint'
        self.enterContext(patch.object(ultraship, 'STATE', self.store.parent))

    def assert_custody_denial(self, event, reason=(
            'This command could run, copy or change a ship hook file or a row admission record (custody rule). '
            'Report the blocked scope to the driver.')):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
            ultraship.guarded_pre({'cwd': str(self.cwd), **event})
        self.assertEqual(exit.exception.code, 0)
        result = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        first_line = result['permissionDecisionReason'].split('\n', 1)[0]
        if isinstance(reason, tuple):
            self.assertIn(first_line, reason)
        else:
            self.assertEqual(first_line, reason)

    def assert_custody_warning(self, event):
        """The call proceeds with an advisory S2 warning and no permission decision."""
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            try:
                ultraship.guarded_pre({'cwd': str(self.cwd), **event})
            except SystemExit:
                self.fail(output.getvalue())
        result = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertNotIn('permissionDecision', result)
        self.assertTrue(result['additionalContext'].startswith('S2: '), result)

    def test_parser_refusal_preserves_literal_retry(self):
        caller = 'ship:writer--sol'
        event = {'cwd': str(self.cwd), 'tool_name': 'Bash', 'agent_type': caller,
                 'tool_input': {'command': 'pwd "-P'}}
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            ultraship.guarded_pre(event)
        decision = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'deny')
        self.assertIn('unparsed shell syntax rule: unfinished shell quote', decision['permissionDecisionReason'])
        self.assert_account_command_allowed('pwd -P', caller=caller)

    def test_literal_cwd_query_keeps_custody_and_hook_failure_blocks(self):
        event = {'tool_name': 'Bash', 'agent_type': 'ship:writer--sol', 'tool_input': {'command': 'pwd -P'}}
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
            self.assert_custody_denial(event, ultraship.PRE_FAILED)

    def test_hook_custody_guards_the_hook_entry_and_its_alias(self):
        hook_alias = self.cwd / 'hook-alias'
        hook_alias.symlink_to(HOOK)
        for command in (f'python3 {shlex.quote(str(HOOK))} pre', 'python3 ./hook-alias pre'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_denies_hook_execution_forms(self):
        installed = shlex.quote(str(HOOK))
        relative = os.path.relpath(HOOK, self.cwd)
        alias = self.cwd / 'named-entry'
        alias.symlink_to(HOOK)
        copy = self.cwd / HOOK.name
        copy.touch()
        for form, command in (
                ('installed path without mode', f'python3 {installed}'),
                ('variable mode with redirect', f'python3 {installed} "$MODE" < input.json'),
                ('relative installed path', f'python3 {shlex.quote(relative)} stop'),
                ('alias with interpreter path', 'env /usr/bin/python3 ./named-entry stop'),
                ('alias as a command', './named-entry'),
                ('alias in a nested shell', "sh -c 'python3 ./named-entry stop'"),
                ('repository file as a command', './ultraship.py'),
                ('repository file via interpreter', '/usr/bin/python3 ./ultraship.py stop'),
                ('pipeline into repository file', 'cat input.json | python3 ./ultraship.py stop'),
                ('module', 'python3 -m plugins.ship.hooks.ultraship stop'),
                ('attached module', 'python3 -multraship stop'),
                ('grouped module flag', 'python3 -Im plugins.ship.hooks.ultraship stop'),
                ('grouped attached module', 'python3 -Implugins.ship.hooks.ultraship stop'),
                ('inline import', 'python3 -c "import ultraship"'),
                ('standard input import', "python3 - <<'EOF'\nfrom plugins.ship.hooks import ultraship\nEOF"),
                ('runpy target', "python3 -c 'import runpy; runpy.run_module(\"ultraship\")'"),
                ('import target', "python3 -c 'import importlib; importlib.import_module(\"ultraship\")'"),
        ):
            with self.subTest(form=form):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})
        # A pure text read of the hook runs no hook code; any other command that names it stays refused.
        self.assert_account_command_allowed(f'cat < {installed}', caller='')
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': f'printf %s {installed}'}})
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': "echo ultraship 'unfinished"}})
        with patch.object(ultraship, 'nested_work_exceeded', return_value=True):
            self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': 'echo ultraship'}})
            self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {
                'command': f'python3 {installed} pre'}})

    def test_grant_custody_denies_hook_path_expansions(self):
        installed = Path.home() / 'plugin with spaces/hooks/ultraship.py'
        with patch.object(ultraship, '__file__', str(installed)):
            for form, command in (
                    ('file glob', f'python3 {shlex.quote(str(installed.parent))}/ultra*.py'),
                    ('folder glob', f'python3 {shlex.quote(str(installed.parent.parent))}/hoo?s/*.py'),
                    ('home and file expansion', 'python3 "$HOME/plugin with spaces/hooks/ultra${SUFFIX}"'),
                    ('unquoted backtick expansion', f'python3 {shlex.quote(str(installed.parent))}/ultra`printf suffix`'),
                    ('hook name with no path prefix', 'python3 "${ROOT}/hooks/${SCRIPT}"'),
            ):
                with self.subTest(form=form):
                    self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_denies_hook_folder_brace_expansion(self):
        installed = Path.home() / 'plugin/hooks/ultraship.py'
        with patch.object(ultraship, '__file__', str(installed)):
            self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {
                'command': f'python3 {shlex.quote(str(installed.parent.parent))}/{{hooks,docs}}/{{ultra,other}}ship.py'}})

    def test_grant_custody_warns_on_glob_in_noninterpreter_argument(self):
        installed = Path.home() / 'plugin/hooks/ultraship.py'
        with patch.object(ultraship, '__file__', str(installed)):
            self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {
                'command': f'ls {shlex.quote(str(installed.parent.parent))}/hoo?s/ultra*.py'}})

    def test_grant_custody_warns_on_braces_in_noninterpreter_argument(self):
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {
            'command': 'ls ./plugin/{hooks,docs}/{ultra,other}ship.py'}})

    def test_grant_custody_warns_on_cwd_relative_hook_glob(self):
        plugin = self.cwd / 'plugin'
        with patch.object(ultraship, '__file__', str(plugin / 'hooks/ultraship.py')):
            self.assert_custody_warning({'cwd': str(plugin), 'tool_name': 'Bash',
                                       'tool_input': {'command': 'ls [h]ooks/ultra*.py'}})

    def test_grant_custody_warns_on_hook_glob_without_literal_prefix(self):
        plugin = self.cwd / 'plugin'
        with patch.object(ultraship, '__file__', str(plugin / 'hooks/ultraship.py')):
            self.assert_custody_warning({'cwd': str(plugin), 'tool_name': 'Bash',
                                       'tool_input': {'command': 'ls */ultra*.py'}})

    def test_grant_custody_denies_literal_hook_after_directory_change(self):
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {
            'command': f'cd {shlex.quote(str(HOOK.parent))} && python3 ultraship.py'}})

    def test_grant_custody_allows_ordinary_shell_and_exact_stop_commands(self):
        for command in ('ls *.py', 'df -h /', 'ls ~', 'find . -name x',
                        f'cd {shlex.quote(str(self.cwd))} && git status',
                        f'cd {shlex.quote(str(self.cwd))} && uv run pytest'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='')

    def test_grant_custody_admits_literal_indexed_array_assignment(self):
        self.assert_account_command_allowed('items=([0]=alpha [1]=beta)', caller='ship:writer--sol')

    def test_grant_custody_admits_literal_pr_comment_body(self):
        self.assert_account_command_allowed(r"gh pr comment 7 --body $'first\nsecond `example`'", caller='')
        for body in (r"$'§9 summary for `example`\n\nThe sample text names GIT_CONFIG_COUNT and --config-env.'",
                     "'Summary\nExample: gh pr view 7\nA literal \" mark'", '"Summary\nA literal \\" mark"'):
            for caller in ('', 'ship:driver'):
                with self.subTest(body=body, caller=caller):
                    self.assert_account_command_allowed(f'gh pr comment https://github.com/o/r/pull/7 --body {body}',
                                                        caller=caller)

    def test_pr_comment_mask_requires_one_complete_literal_invocation(self):
        pull = 'https://github.com/o/r/pull/7'
        prefix = f'gh pr comment {pull} --body '
        for command in (prefix + '"$BODY"', prefix + "$'unfinished", prefix + "'first'$'second'", prefix + "$'\\n'",
                        prefix + "'Summary' > output.txt", prefix + "'Summary' --edit-last", 'env ' + prefix + "'Summary'",
                        prefix.replace(pull, '$PR') + "'Summary'"):
            with self.subTest(command=command):
                self.assertEqual(ultraship.pr_comment_body_removed(command), command)

    def test_grant_custody_treats_find_name_as_data(self):
        self.assert_account_command_allowed("find ./scripts -name 'uv' -print", caller='ship:writer--sol')

    def test_grant_custody_warns_on_uncertain_commands_without_custody_words(self):
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': "echo 'unfinished"}})
        with patch.object(ultraship, 'nested_work_exceeded', return_value=True):
            self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': 'echo ordinary'}})

    def test_grant_custody_warns_on_unclosed_group(self):
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': '(echo ordinary'}})

    def test_grant_custody_warns_on_unterminated_heredoc(self):
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': "cat <<'EOF'\nordinary\n"}})

    def test_grant_custody_warns_on_open_braces_and_empty_delimiter_heredoc(self):
        for command in ('{ echo ordinary;', "cat <<''\nordinary\n", 'cat <<""\nordinary\n'):
            with self.subTest(command=command):
                self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_allows_plain_repository_source_commands(self):
        source = 'plugins/ship/hooks/ultraship.py'
        for command in (f'git diff -- {source}', f'git add -- {source}', f'git show HEAD:{source}',
                        f'diff -u saved.py {source}'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='ship:writer--sol')

    def clone_source(self):
        """Make the working directory a Git work tree that holds a copy of the hook source."""
        source = 'plugins/ship/hooks/ultraship.py'
        (self.cwd / '.git').mkdir()
        (self.cwd / source).parent.mkdir(parents=True)
        (self.cwd / source).write_text('print(1)\n')
        return source

    def test_custody_allows_read_only_shell_lists_and_pipelines(self):
        source = self.clone_source()
        cache = Path.home() / '.claude/plugins/cache'
        hooks = cache / 'ultraship/ship/1.15.52/hooks'
        hooks.mkdir(parents=True)
        (hooks / 'ultraship.py').write_text('print(1)\n')
        estimator = cache / 'better-plugin/chief-of-chiefs/1.103.13/skills/estimate/scripts/estimate.py'
        estimator.parent.mkdir(parents=True)
        estimator.write_text('print(1)\n')
        for command in (f'cd {shlex.quote(str(hooks))} && wc -l ultraship.py',
                        f'cd ~/{hooks.relative_to(Path.home())} && wc -l ultraship.py',
                        f'grep -c print {source}; grep -c def {source}',
                        'git grep -n print -- plugins/ship/hooks',
                        "cd plugins/ship/hooks && grep -n 'def pre' ultraship.py | head",
                        f'python3 {estimator} eta --size S', f'E={estimator}; python3 $E eta --size S',
                        f"cat {source} | awk '{{print $1}}' | sort | uniq | cut -c1"):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='')

    def test_custody_read_only_shell_exemption_keeps_refusals(self):
        source = self.clone_source()
        receipt = shlex.quote(str(self.store / 'key'))
        for command in (f'cd plugins/ship/hooks && wc -l ultraship.py > {receipt}',
                        f'grep -c print {source}; sed -i 1d {source}',
                        f'git show origin/main:{source} | grep -n print; python3 {source} pre',
                        f'E=/{source}; python3 $E pre',
                        f"cat {source} | awk '{{print > \"out\"}}'", f"cat {source} | awk '{{system(\"echo x\")}}'",
                        f'cat {source} | sort -o out', f'cat {source} | uniq input out',
                        f'cat {source} | grep "$(tee {receipt})"'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_allows_a_line_range_read_of_hook_source_in_a_clone(self):
        source = self.clone_source()
        for caller in ('', 'general-purpose', 'ship:writer--sol'):
            for command in (f'sed -n 6231,6300p {source}', f"sed -n '6231,6300p' {source}", f'sed -n 5145p {source}',
                            f'sed -n 1p {source} {source}',
                            f'cd {shlex.quote(str(self.cwd))} && sed -n 6231,6300p {source}',
                            'cd plugins/ship && sed -n 6231,6300p hooks/ultraship.py',
                            f'cd ~/repo && sed -n 6231,6300p {source}',
                            f'git -C /repo diff --stat fa85be3 edf0871 -- {source}'):
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)

    def test_grant_custody_reads_hook_source_by_line_range_only_from_a_file_in_a_git_work_tree(self):
        source = self.clone_source()
        outside = Path(os.environ['HOME']) / 'plain/ultraship.py'
        outside.parent.mkdir()
        outside.write_text('print(1)\n')
        (self.cwd / 'outside-alias.py').symlink_to(outside)
        (self.cwd / 'plugin-alias').symlink_to(HOOK.parents[1])
        # A repository at the home folder itself, such as one for dotfiles, makes no file below it a clone.
        (Path(os.environ['HOME']) / '.git').mkdir()
        installed = Path(os.environ['HOME']) / '.claude/plugins/marketplaces/ultraship'
        (installed / '.git').mkdir(parents=True)
        (installed / 'ultraship.py').write_text('print(1)\n')
        for command in (f'sed -n 1p {shlex.quote(str(outside))}', f'sed -n 1p {source} outside-alias.py',
                        f'cd {shlex.quote(str(outside.parent))} && sed -n 1p ultraship.py',
                        'sed -n 1p ~/.claude/plugins/marketplaces/ultraship/ultraship.py',
                        f'sed -n 1p {source} plugins/ship/hooks', 'sed -n 1p plugins/ship/hooks/missing/ultraship.py',
                        f'sed -n 1p {source} plugin-alias/hooks/ultraship.py',
                        'cd plugin-alias/hooks && sed -n 1p ultraship.py',
                        # `diff` opens a file of the same name inside a folder operand, so it takes no `cd` prefix.
                        f'cd {shlex.quote(str(self.cwd))} && diff -u saved.py {source}',
                        'cd plugins/ship && diff -u hooks/ultraship.py ../..'):
            with self.subTest(command=command):
                self.assert_custody_denial({'agent_type': 'general-purpose', 'tool_name': 'Bash',
                                            'tool_input': {'command': command}})

    def test_grant_custody_allows_a_marketplace_update_and_plain_reads_of_the_marketplace_list(self):
        listing = '~/.claude/plugins/known_marketplaces.json'
        for caller in ('', 'ship:driver--sol', 'general-purpose'):
            for command in ('claude plugin marketplace update ultraship', 'claude plugin marketplace update',
                            'claude plugin update ship@ultraship', f'cat {listing}', f"jq '.ultraship' {listing}",
                            f'python3 -m json.tool {listing}',
                            f'python3 -c "import json,os; print(list(json.load(open(os.path.expanduser(\'{listing}\')))))"'):
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)
            # A quoted module name in interpreter code could be an import target, so it keeps its refusal.
            for command in (f'python3 -c "import json,os; print(json.load(open(os.path.expanduser(\'{listing}\')))[\'ultraship\'])"',
                            f"python3 -c 'import json,os; print(json.load(open(os.path.expanduser(\"{listing}\"))).get(\"ultraship\"))'"):
                with self.subTest(caller=caller, command=command):
                    self.assert_custody_denial({'agent_type': caller, 'tool_name': 'Bash',
                                                'tool_input': {'command': command}})

    def test_grant_custody_denies_other_sed_forms_and_directory_changes_with_the_hook_name(self):
        source = self.clone_source()
        installed = shlex.quote(str(HOOK))
        repo = shlex.quote(str(self.cwd))
        (self.cwd / 'hook-alias').symlink_to(HOOK)
        (self.cwd / 'print.sed').write_text('1,5p\n')
        for command in (f'sed -i 1d {source}', f"sed -n '1,5p;w out' {source}", f"sed -n '1e id' {source}",
                        f'sed -n 1,5p {source} -i', f"sed -n -e 1,5p -e 'w out' {source}", f"sed -n '$p' {source}",
                        f"sed -n '/def pre/,/^def /p' {source}", f'sed 1,5p {source}',
                        f'sed --file print.sed {source}', f'sed -n --file=print.sed {source}',
                        f'sed -n 1,5p --file print.sed {source}', f'sed -n -f print.sed {source}',
                        # The shell keeps a backslash and newline inside single quotes, so it opens another file name.
                        "sed -n 1,5p 'plugins/ship/hooks/ultra\\\nship.py'",
                        f"cd {repo} && sed -n 1,5p 'plugins/ship/hooks/ultra\\\nship.py'",
                        f'sed -n 1,5p {source} | python3 - pre', f'sed -n 1,5p {source} && python3 {source} pre',
                        f'sed -n 1,5p $(echo {source})', f'sed -n 1,5p {source} > {shlex.quote(str(self.store / "key"))}',
                        f'sed -n 1,5p {installed}', 'sed -n 1,5p ./hook-alias',
                        f'cd {shlex.quote(str(HOOK.parent))} && sed -n 1,5p ultraship.py',
                        f'cd {repo} && python3 {source} pre', f'cd $(pwd) && sed -n 1,5p {source}',
                        f'cd - && sed -n 1,5p {source}', f'cd {repo} & & sed -n 1,5p {source}',
                        f'cd {repo} && cd {shlex.quote(str(HOOK.parent))} && sed -n 1,5p ultraship.py',
                        # A repository can configure a program for git, so git takes its folder only through `-C`.
                        f'cd {repo} && git diff --stat fa85be3 edf0871 -- {source}', f'cd {repo} && git show HEAD:{source}',
                        f'cd {repo} && git diff -- {source} | python3 - pre'):
            with self.subTest(command=command):
                self.assert_custody_denial({'agent_type': 'general-purpose', 'tool_name': 'Bash',
                                            'tool_input': {'command': command}})

    def test_grant_custody_allows_literal_search_chain_with_hook_name(self):
        self.assert_account_command_allowed(
            "cd /repo && find . -name README.md && grep -n 'def pre' plugins/ship/hooks/ultraship.py && ls .")

    def test_grant_custody_allows_path_prefix_above_home(self):
        home = Path.home()
        command = f'echo {shlex.quote(str(home.parent))}/$(date)'
        with patch.object(ultraship, '__file__', str(home / 'plugin/hooks/ultraship.py')):
            self.assert_account_command_allowed(command)

    def test_grant_custody_allows_home_and_working_paths_that_hold_hook_folder_names(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / 'ultraship' / 'hooks' / 'home'
        self.cwd = home / 'repo'
        self.cwd.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, {'HOME': str(home)}))
        self.enterContext(patch.object(ultraship, '__file__', str(home / 'plugin/hooks/ultraship.py')))
        for command in ('PATH="${HOME}/.local/bin:${PATH}" make -r test', f'echo {shlex.quote(str(home.parent))}/$(date)',
                        f'ls {shlex.quote(str(self.cwd))}/*.py'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command)

    def test_grant_custody_handles_hook_names_after_an_unresolved_path_segment(self):
        self.assert_custody_warning({'tool_name': 'Bash', 'tool_input': {
            'command': 'ls ~/.claude/plugins/cache/*/ship/*/hooks/u*.py'}})
        # The hook name appears, so the unresolved word stays fail-closed.
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': 'cat ./hoo$x/ultraship.py'}})

    def test_grant_custody_allows_complete_brace_group_and_literal_shell_code(self):
        for command in ('{ echo a; echo b; }', "bash -c 'label=sample; echo \"$label\"'"):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command)

    def test_grant_custody_denies_interpreter_operands_after_value_options(self):
        # An unresolved interpreter operand or an unknown interpreter option could run the hook.
        for command in ('bash -o pipefail -c "$BODY"', 'uv run --with sample "$SCRIPT"',
                        'bash --unknown-option sample.sh', 'uv run --unknown-option sample.py'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_admits_ancestor_operands_of_df_and_read_only_git(self):
        ancestor = shlex.quote(str(Path.home() / '.local'))
        probe = ('env -i PATH="$PATH" HOME="$HOME" GIT_ASKPASS= GIT_TERMINAL_PROMPT=0 '
                 f'git -C {ancestor} -c credential.helper= ls-remote --symref origin HEAD')
        for command in (f'{probe} | wc -l; touch result', f'git -C {ancestor} status --porcelain; touch result',
                        f'df -h {ancestor}; touch result',
                        f'disk=$(df --output=pcent {ancestor} | tail -n 1); touch result'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='')

    def test_grant_custody_admits_the_short_status_option_u_after_an_ancestor(self):
        ancestor = shlex.quote(str(Path.home() / '.local'))
        self.assert_account_command_allowed(f'git -C {ancestor} status -uno; touch result', caller='')

    def test_grant_custody_admits_a_single_quoted_dollar_in_git_log(self):
        ancestor = shlex.quote(str(Path.home() / '.local'))
        self.assert_account_command_allowed(f"git -C {ancestor} log -- '$notes'; touch result", caller='')

    def test_grant_custody_drops_the_git_read_exception_for_a_quoted_rebinding(self):
        binding = 'status=$(git -C "$worktree" status --porcelain); '
        self.assert_account_command_allowed(binding + '$status', caller='')
        for rebinding in ('printf -v sta"tus" %s x; ', r'read st\atus; '):
            with self.subTest(rebinding=rebinding):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': binding + rebinding + '$status'}})

    def test_grant_custody_denies_a_git_binding_to_a_name_the_shell_sets(self):
        for name in ('_', 'REPLY', 'reply', 'argv', '1', 'match', 'mbegin', 'mend'):
            with self.subTest(name=name):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {
                    'command': f'{name}=$(git -C "$worktree" status --porcelain); ${name}'}})

    def test_grant_custody_admits_read_only_commands_that_name_the_hook_by_alias(self):
        (self.cwd / 'hook-alias').symlink_to(HOOK)
        self.assert_account_command_allowed('cat ./hook-alias', caller='')
        for command in ('python3 ./hook-alias pre', 'cat ./hook-alias | python3 - pre'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})

    def test_grant_custody_treats_an_inert_quoted_script_as_file_text(self):
        body = "from pathlib import Path\nprint(Path('plugins/ship/hooks/ultraship.py').read_text().count('def'))\n"
        self.assert_account_command_allowed(f"python3 - <<'EOF'\n{body}EOF\n", caller='')
        runner = ("import subprocess\nsubprocess.run(['python3', 'plugins/ship/hooks/ultraship.py', 'pre'])\n")
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': f"python3 - <<'EOF'\n{runner}EOF\n"}})

    def test_grant_custody_treats_unresolved_words_after_a_search_pattern_as_data(self):
        self.assert_account_command_allowed('grep -rn eval "$DIR"', caller='')
        self.assert_account_command_allowed('grep -rn eval src/*.py | head', caller='')
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': 'eval "$DIR"'}})
        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': 'grep -rn x eval "$DIR" ; eval "$DIR"'}})

    def assert_account_command_allowed(self, command, caller='ship:driver--sol', **event):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            try:
                ultraship.guarded_pre({'cwd': str(self.cwd), **event, 'agent_type': caller,
                                       'tool_name': 'Bash', 'tool_input': {'command': command}})
            except SystemExit:
                self.fail(output.getvalue())
        self.assertEqual(output.getvalue(), '')

    def test_account_custody_allows_commit_message_heredoc(self):
        self.assert_account_command_allowed(
            'git commit -m "$(cat <<\'EOF\'\nfix: check the account\n\nThe ledger\'s label (reviewed).\nEOF\n)"\n',
            caller='ship:writer--sol')

    def test_account_custody_allows_a_long_quoted_argument(self):
        self.assert_account_command_allowed(f'echo "{"a" * 300}" account')

    def test_plain_grep_text_lint_phrases_allow_every_caller(self):
        commands = ("grep -rn 'Only the text_lint hook reads or writes refusal receipts (custody rule).' .",
                    "grep -n 'text_lint.py hook' file.py",
                    "grep -rn 'import text_lint' .",
                    "grep -rn 'text_lint hook' sub",
                    "grep -rn 'a && b text_lint hook' .",
                    "grep -rln 'text_lint hook' ~/.claude/plugins/cache 2>/dev/null | head -20")
        for caller in ('', 'ship:driver', 'ship:writer--sol'):
            for command in commands:
                with self.subTest(caller=caller, command=command):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        self.assertIsNone(ultraship.guarded_pre(
                            {'cwd': str(self.cwd), 'agent_type': caller, 'tool_name': 'Bash',
                             'tool_input': {'command': command}}))
                    self.assertEqual(output.getvalue(), '')

    def test_lane_commands_with_custody_words_and_literal_variables_are_allowed(self):
        receipts = '.scratch/coc/receipts'
        # A binding resolves only to an absolute path; `$PWD` gives one.
        bound = '$PWD/.scratch/coc/receipts'
        commands = (
            f"grep -rln {shlex.quote(ultraship.RECEIPT_CUSTODY)} ~/.claude/plugins/cache 2>/dev/null | head -20",
            f'L={bound}/teams-scoped-tests.sh; bash -n "$L" && sha256sum "$L"',
            'UV="$PWD/.scratch/uv-0.12.7/bin/uv"; python3 -m pip install --target .scratch/uv-0.12.7'
            ' .scratch/wheels/uv-0.12.7-py3-none-manylinux_2_17_x86_64.whl && "$UV" --version',
            f'LAUNCH={bound}/credit-replay.sh\nbash -n "$LAUNCH" && bash "$LAUNCH" 2>&1 | tail -20',
            f'H="{bound}/format_recovery.py"\npython3 "$H" {receipts}/recovery.json',
        )
        for caller in ('', 'ship:driver--sol'):
            for command in commands:
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)

    def test_literal_variables_keep_hook_refusals(self):
        (self.cwd / 'hook-alias').symlink_to(HOOK)
        for command in ('H="$PWD/hook-alias"; python3 "$H" pre', 'H="$PWD/hook-alias"; "$H" pre'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}})
        for command in ('H=./hook-alias; python3 "$H" pre', 'H=./hook-alias; env -C . python3 "$H" pre',
                        'A=./hook-; B=alias; python3 "$A$B" pre'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                           ultraship.CUSTODY_UNRESOLVED)

    def test_only_a_binding_that_always_runs_first_resolves_a_variable(self):
        for command in ('true && H=./x.py; python3 "$H"', 'true ||\nH=./x.py; python3 "$H"', 'python3 "$H"; H=./x.py',
                        'H=./x.py python3 "$H"', 'H=./a.py; H=./b.py; python3 "$H"', 'H=./x.py & python3 "$H"',
                        'H=./x.py | python3 "$H"', 'H=$(echo ./x.py); python3 "$H"', 'H=./x*.py; python3 "$H"',
                        'IFS=/; python3 "$IFS"', 'if true; then H=./x.py; fi; python3 "$H"',
                        'export H=./x.py; python3 "$H"', "cat <<'EOF'\nH=./x.py\nEOF\npython3 \"$H\"",
                        'H=./x.py; python3 "${H:-y}"', 'H=./x.py; python3 $H', 'H=./x.py; python3 "$H[1,-2]"',
                        'H=./x.py; python3 "$H:h"', 'H=./x.py; cd sub; python3 "$H"',
                        "H=./x.py; c'd' sub; python3 \"$H\"", 'HOME=/tmp; H=~/x.py; python3 "$H"',
                        'H="${PWD}-x/a.py"; python3 "$H"', '. ./env.sh; H=./x.py; python3 "$H"',
                        'source ./env.sh; H=./x.py; python3 "$H"',
                        'PWD=/tmp; H="$PWD/a.py"; python3 "$H"', 'H=alias; "$H" x',
                        'chdir /tmp; H="$PWD/a.py"; python3 "$H"', 'H=/a.py; python3 "$$H"',
                        'a=F; FO=/ok.py; declare "${a}O=/x.py"; python3 "$FO"', 'repeat 0 { H=/a.py; }; python3 "$H"',
                        'H=/a.py; python3 "${${H}:t}"', 'H=/a.py\x0b; python3 "$H"', 'H=/a.py; bash -c "cat $H"',
                        'RANDOM=/a.py; python3 "$RANDOM"', 'H=/a.py # note\npython3 "$H"',
                        'for f in ./a.sh; do bash "$f"; done', 'bash -n "$f"'):
            with self.subTest(command=command):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                           (ultraship.RECEIPT_CUSTODY, ultraship.CUSTODY_UNRESOLVED,
                                            ultraship.RUNTIME_CUSTODY))

    def batch_script(self):
        """Make the regular `.py` file that a batch binds to a variable."""
        helper = self.cwd / 'skills/babysit/scripts/thread_reply.py'
        helper.parent.mkdir(parents=True)
        helper.write_text('print(1)\n')
        return shlex.quote(str(helper))

    def test_thread_reply_batches_are_allowed_for_main_and_subagent_callers(self):
        helper = self.batch_script()
        pull = 'https://github.com/acme/widgets/pull/2891'
        commands = (
            f'python3 {helper} resolve {pull} PRRT_kwDOabc123 && python3 {helper} resolve {pull} PRRT_kwDOabc456',
            f'python3 {helper} reply {pull} PRRT_kwDOabc123 .scratch/r1.md\npython3 {helper} resolve {pull} PRRT_kwDOabc123\n',
            f'for t in PRRT_kwDOabc123 PRRT_kwDOabc456; do python3 {helper} resolve {pull} "$t"; done',
            # The script path sits in a variable, inside a loop or beside another variable.
            f'TR={helper}; for t in PRRT_kwDOabc123 PRRT_kwDOabc456; do python3 "$TR" resolve {pull} "$t"; done',
            f'TR={helper}\nPR={pull}\npython3 "$TR" reply "$PR" PRRT_kwDOabc123 .scratch/r1.md'
            ' && python3 "$TR" resolve "$PR" PRRT_kwDOabc123\npython3 "$TR" resolve "$PR" PRRT_kwDOabc456\n',
            f'TR={helper}\nPR={pull}\nfor t in PRRT_kwDOabc123 PRRT_kwDOabc456; do\n'
            '  python3 "${TR}" resolve "$PR" "${t}" 2>&1 | tail -2\ndone\n',
        )
        for caller in ('', 'general-purpose', 'ship:driver'):
            for command in commands:
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)

    def test_a_variable_script_in_a_batch_keeps_hook_store_and_rebinding_refusals(self):
        (self.cwd / 'hook-alias').symlink_to(HOOK)
        helper = self.batch_script()
        folder = shlex.quote(str(self.cwd))
        installed = shlex.quote(str(HOOK))
        store = shlex.quote(str(self.store / 'key'))
        # Python runs `__main__.py` of a folder and any file whatever its name; a copy keeps the name of its source.
        (self.cwd / 'package').mkdir()
        for name in ('package/__main__.py', 'tool', 'text_lint.py', 'TEXT_LINT.py'):
            (self.cwd / name).write_text('print(1)\n')
        (self.cwd / 'link.py').symlink_to(self.cwd / 'tool')
        script_refusals = [f'TR={folder}/{name}; for t in a; do python3 "$TR" "$t"; done'
                           for name in ('package', 'tool', 'missing.py', 'text_lint.py', 'TEXT_LINT.py',
                                        'link.py')]
        # A loop sets its name with no assignment word, so only a lower-case name that no shell reads is a loop name.
        loop_refusals = [f'TR={helper}; for {name} in /opt/example/venv/bin; do python3 "$TR"; done'
                         for name in ('PATH', 'IFS', 'ENV', 'BASH_ENV', 'HOME', 'PYTHONPATH', 'PYTHONSTARTUP',
                                      'LD_PRELOAD', 'Item', 'path', 'fpath')]
        for command in (*script_refusals, *loop_refusals,
                        # The interpreter is the word `python3`, and the script is one whole quoted variable.
                        f'TR={helper}; for t in a; do python "$TR" "$t"; done',
                        f'TR={helper}; for t in a; do /usr/bin/python3 "$TR" "$t"; done',
                        f'P={folder}/skills/babysit/scripts; F=/thread_reply.py; for t in a; do python "$P$F" "$t"; done',
                        f'P={folder}/skills/babysit/scripts; F=/thread_reply.py; for t in a; do python3 "$P$F" "$t"; done',
                        f'P={folder}/skills/babysit; for t in a; do python3 "$P/scripts/thread_reply.py" "$t"; done',
                        f'TR={helper}; for t in a; do python3 prefix"$TR" "$t"; done',
                        f'TR={helper}; for t in a; do python3 "$TR""$t"; done',
                        f'TR={installed}; for t in a; do python3 "$TR" pre; done',
                        'TR="$PWD/hook-alias"; for t in a; do python3 "$TR" pre; done',
                        f'TR={helper}; for t in a b; do python3 "$TR" "$t"; TR=./hook-alias; done',
                        f'TR={helper}; for TR in ./hook-alias; do python3 "$TR" pre; done',
                        f'TR={helper}; for t in a; do TR=./hook-alias python3 "$TR" pre; done',
                        'for t in ./hook-alias; do python3 "$t" pre; done',
                        f'TR={helper}; x=TR; for t in a; do declare "$x=./hook-alias"; python3 "$TR" pre; done',
                        f'TR={helper}; x=TR; printf -v "$x" %s ./hook-alias; python3 "$TR" pre "$x"',
                        f'TR={helper}; x=TR; : $(( $x = 1 )); python3 "$TR" pre "$x"',
                        f'TR={helper}; for t in a; do read TR < names; python3 "$TR" pre; done',
                        f'TR={helper}; for t in a; do . ./env.sh; python3 "$TR" "$t"; done',
                        f'TR={helper}; eval "$x"; python3 "$TR" pre "$y"',
                        f'TR={helper}; for t in a; do python3 "$TR[1,-2]" "$t"; done',
                        f'TR={helper}; for t in a; do python3 "$TR:h" "$t"; done',
                        f'TR={helper}; for t in a; do python3 "${{TR%/*}}/x.py" "$t"; done',
                        f'TR={helper}; for t in a; do python3 $TR "$t"; done',
                        # An empty expansion before the script would make Python run the next word.
                        f'TR={helper}; python3 -W $E "$TR" ./hook-alias pre',
                        f'TR={helper}; for t in a; do python3 -X $E "$TR" ./hook-alias "$t"; done',
                        f'TR={helper}; python3 -W"$E" "$TR" ./hook-alias pre',
                        f'TR={helper}; python3 -W "$E" "$TR" ./hook-alias pre',
                        # A background list keeps its binding in another shell.
                        f'TR={helper} && true & for t in a; do python3 "$TR" "$t"; done',
                        # A prefix assignment, or one to a name the shell reads, can change the program that starts.
                        f'TR={helper}; for t in a; do PATH=/opt/other python3 "$TR" "$t"; done',
                        f'TR={helper}; PATH=/opt/other; for t in a; do python3 "$TR" "$t"; done',
                        f'TR={helper}; for t in a; do X=1 python3 "$TR" "$t"; done',
                        f'TR={helper}; python3 "$TRé" x "$y"',
                        f'TR={helper}; if true; then TR=./hook-alias; fi; python3 "$TR" pre "$t"',
                        f'TR={helper}; while read t; do python3 "$TR" "$t"; done < names',
                        f'false && TR={helper}; for t in a; do python3 "$TR" "$t"; done',
                        f'TR={helper}; P=python3; for t in a; do "$P" "$TR" "$t"; done',
                        f'TR={helper}; for t in a; do python3 "$TR" "$t"; done; python3 "$OTHER" pre',
                        'D=/opt/ship/hooks; S=ultra; python3 "$D/${S}ship.py" pre "$t"',
                        'D=/opt/ship; for t in ultraship; do python3 "$D/hooks/$t.py" pre; done',
                        f'S={store}; for t in a; do python3 "$S" "$t"; done',
                        'S=/opt/x.sh; for t in a; do bash "$S" "$t"; done'):
            with self.subTest(command=command):
                self.assert_custody_denial({'agent_type': 'general-purpose', 'tool_name': 'Bash',
                                            'tool_input': {'command': command}},
                                           (ultraship.RECEIPT_CUSTODY, ultraship.CUSTODY_UNRESOLVED))

    def test_scratch_append_with_custody_message(self):
        self.assert_account_command_allowed(
            f"echo {shlex.quote(ultraship.RECEIPT_CUSTODY)} >> .scratch/coc/state-owed.md", caller='')

    def test_printf_with_custody_message(self):
        self.assert_account_command_allowed(
            f"printf '%s\\n' {shlex.quote(ultraship.RECEIPT_CUSTODY)}", caller='')

    def test_list_ship_cache_versions(self):
        installed = Path.home() / '.claude/plugins/cache/ultraship/ship/1.15.20/hooks/ultraship.py'
        installed.parent.mkdir(parents=True)
        with patch.object(ultraship, '__file__', str(installed)):
            self.assert_account_command_allowed('ls -d ~/.claude/plugins/cache/ultraship/ship/*', caller='')

    def test_a_binding_under_a_working_directory_with_spaces_resolves(self):
        spaced = self.cwd / 'with spaces'
        spaced.mkdir()
        (spaced / 'hook-alias').symlink_to(HOOK)
        command = 'L="$PWD/.scratch/coc/receipts/teams-scoped-tests.sh"; bash -n "$L" && sha256sum "$L"'
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertIsNone(ultraship.guarded_pre({'cwd': str(spaced), 'agent_type': '', 'tool_name': 'Bash',
                                                     'tool_input': {'command': command}}))
        self.assertEqual(output.getvalue(), '')
        self.assert_custody_denial({'cwd': str(spaced), 'tool_name': 'Bash',
                                    'tool_input': {'command': 'H="$PWD/hook-alias"; python3 "$H" pre'}})

    def test_print_state_root(self):
        self.assert_account_command_allowed("printf '%s\\n' \"${XDG_STATE_HOME:-$HOME/.local/state}\"", caller='')

    def test_state_folder_literal_paths_follow_the_caller_rule(self):
        folder = '~/.local/state/ultraship/row-reanchor'
        literal = (f'ls -la {folder}/', f'cat {folder}/a1b2c3.json', f'chmod 600 {folder}/a1b2c3.json',
                   f'grep -n expires_at {folder}/a1b2c3.json', f'grep -n context {folder}/a1b2c3.json',
                   f'rm {folder}/a1b2c3.json')
        for caller in ('', 'ship:driver'):
            for command in literal:
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)
        # A helper agent stays under the admission record rule, which names its own folder.
        for command in literal:
            with self.subTest(caller='general-purpose', command=command):
                self.assert_custody_denial(
                    {'agent_type': 'general-purpose', 'tool_name': 'Bash', 'tool_input': {'command': command}},
                    'Only the driver and the main session touch row-reanchor admission records (custody rule). '
                    'Report the blocked scope to the driver.')

    def test_state_folder_quoted_record_path_denies_a_helper_agent(self):
        command = "cat ~/.local/state/ultraship/row-rea''nchor/a1b2c3.json"
        for caller in ('general-purpose', 'ship:writer--sol'):
            with self.subTest(caller=caller):
                self.assert_custody_denial(
                    {'agent_type': caller, 'tool_name': 'Bash', 'tool_input': {'command': command}},
                    'Only the driver and the main session touch row-reanchor admission records (custody rule). '
                    'Report the blocked scope to the driver.')
        self.assert_account_command_allowed(command, caller='ship:driver')

    def default_state_root(self):
        os.environ.pop('XDG_STATE_HOME', None)
        self.enterContext(patch.object(ultraship, 'STATE', Path(os.environ['HOME']) / '.local/state/ultraship'))

    def assert_helper_denied(self, command, reason):
        for caller in ('general-purpose', 'ship:writer--sol'):
            with self.subTest(caller=caller, command=command):
                self.assert_custody_denial(
                    {'agent_type': caller, 'tool_name': 'Bash', 'tool_input': {'command': command}}, reason)

    def test_state_folder_expansion_denies_a_helper_agent(self):
        self.default_state_root()
        self.assert_helper_denied('u=ultra; cat ~/.local/state/${u}ship/row-reanchor/a1b2c3.json',
                                  ultraship.STATE_FOLDER_CUSTODY)

    def test_record_folder_copy_and_glob_bypasses_deny_a_helper_agent(self):
        self.default_state_root()
        for command, reason in (
                ('cp -r /tmp/row-reanchor ~/.local/state/ultraship/', ultraship.RECORD_FOLDER_CUSTODY),
                ('tar -C ~/.local/state/ultraship -xf x.tar', ultraship.RECORD_FOLDER_CUSTODY),
                ('rsync -a /tmp/forged/ ~/.local/state/', ultraship.RECEIPT_CUSTODY),
                ('cp /tmp/a1b2c3.json ~/.local/st*/ultra*/row-rea*/', ultraship.STATE_FOLDER_CUSTODY),
                ('cp /tmp/a1b2c3.json ~/.local/s[t]ate/ultra*/row-rea*/', ultraship.STATE_FOLDER_CUSTODY)):
            self.assert_helper_denied(command, reason)

    def test_unread_cd_target_near_the_state_folder_denies_a_helper_agent(self):
        self.default_state_root()
        for command in ('cd "$(dirname ~/.local/state/ultraship/x)" && cp /tmp/a.json row-reanchor/',
                        'cd "$(echo ~/.local/state/ultra)ship"; cp /tmp/a.json row-reanchor/'):
            self.assert_helper_denied(command, ultraship.STATE_FOLDER_CUSTODY)

    def test_read_only_git_passes_when_the_state_folder_is_inside_the_working_folder(self):
        # CI keeps TMPDIR, and so the fixture state folder, inside the working folder.
        state = self.cwd / '.scratch/state'
        os.environ['XDG_STATE_HOME'] = str(state)
        self.enterContext(patch.object(ultraship, 'STATE', state / 'ultraship'))
        for command in ('git -C . status', 'git -C . status 2>&1'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='ship:writer--sol')
        # A redirect that opens a file, or `--work-tree`, still makes the parent operand a write.
        for command in ('git -C . status > out.txt', 'git -C . status >&out.txt',
                        'git --work-tree=. status', 'git --work-tree . status'):
            with self.subTest(command=command):
                self.assert_custody_denial({'agent_type': 'ship:writer--sol', 'tool_name': 'Bash',
                                            'tool_input': {'command': command}})

    def test_record_folder_parent_copy_denies_a_helper_agent_under_any_state_root(self):
        # The store operand checks cover a state root with no `.local/state` text.
        self.assert_helper_denied(f'cp -r /tmp/row-reanchor {ultraship.STATE}/', ultraship.RECEIPT_CUSTODY)

    def test_driver_record_write_stays_allowed(self):
        self.default_state_root()
        record = ultraship.STATE / 'row-reanchor/a1b2c3.json'
        for command in ('mkdir -p ~/.local/state/ultraship/row-reanchor',
                        'cp /tmp/a1b2c3.json ~/.local/state/ultraship/row-reanchor/a1b2c3.json',
                        'cp -r /tmp/row-reanchor ~/.local/state/ultraship/'):
            with self.subTest(command=command):
                self.assert_account_command_allowed(command, caller='ship:driver')
        with redirect_stdout(io.StringIO()) as output:
            ultraship.guarded_pre({'cwd': str(self.cwd), 'agent_type': 'ship:driver', 'tool_name': 'Write',
                                   'tool_input': {'file_path': str(record), 'content': '{}'}})
        self.assertEqual(output.getvalue(), '')

    def test_bash_ordinary_paths_allow_every_caller(self):
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for command in ('PATH="/home/miguel/.local/share/uv-0.12/bin:$PATH" make openapi api-types preview-mask-sql',
                            'PATH="${HOME}/.local/bin:${PATH}" make -r test',
                            'ls ' + os.environ['HOME'], 'ls /'):
                with self.subTest(caller=caller, command=command):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        self.assertIsNone(ultraship.guarded_pre({'cwd': str(self.cwd), 'agent_type': caller,
                                                              'tool_name': 'Bash',
                                                              'tool_input': {'command': command}}))
                    self.assertEqual(output.getvalue(), '')

    def test_ordinary_calls_allow_every_caller(self):
        """Catch custody checks that deny ordinary calls for a writer, driver or main session."""
        inputs = (('Edit', {'file_path': str(self.cwd / 'file.py'), 'old_string': 'old', 'new_string': 'new'}),
                  ('Write', {'file_path': str(self.cwd / 'file.py'), 'content': 'new'}),
                  ('NotebookEdit', {'notebook_path': str(self.cwd / 'file.ipynb'), 'new_source': 'print(1)'}),
                  ('Agent', {'subagent_type': 'ship:writer--sol', 'description': 'Check file',
                             'prompt': 'Check the file.'}),
                  ('WebSearch', {'query': 'Python documentation'}),
                  ('SendMessage', {'type': 'message', 'recipient': 'main', 'content': 'Ready.'}))
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for tool, tool_input in inputs:
                with self.subTest(caller=caller, tool=tool):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        self.assertIsNone(ultraship.guarded_pre({'cwd': str(self.cwd), 'agent_type': caller,
                                                              'tool_name': tool, 'tool_input': tool_input}))
                    self.assertEqual(output.getvalue(), '')

    def test_pre_error_denies_non_read_tools_for_every_caller(self):
        """Catch tool calls escaping a pre failure outside receipt custody or reviewer checks."""
        inputs = (('Bash', {'command': 'ls'}),
                  ('Edit', {'file_path': str(self.cwd / 'file.py'), 'old_string': 'old', 'new_string': 'new'}),
                  ('Write', {'file_path': str(self.cwd / 'file.py'), 'content': 'new'}),
                  ('NotebookEdit', {'notebook_path': str(self.cwd / 'file.ipynb'), 'new_source': 'print(1)'}),
                  ('Agent', {'subagent_type': 'ship:writer--sol', 'description': 'Check file',
                             'prompt': 'Check the file.'}),
                  ('WebSearch', {'query': 'Python documentation'}))
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for tool, tool_input in inputs:
                output, errors = io.StringIO(), io.StringIO()
                with self.subTest(caller=caller, tool=tool), \
                        patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')):
                    with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as exit:
                        ultraship.guarded_pre({'cwd': str(self.cwd), 'agent_type': caller,
                                              'tool_name': tool, 'tool_input': tool_input})
                    self.assertEqual(exit.exception.code, 0)
                    result = json.loads(output.getvalue())['hookSpecificOutput']
                    self.assertEqual(result['permissionDecision'], 'deny')
                    self.assertEqual(result['permissionDecisionReason'].split('\n', 1)[0],
                                     'The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
                                     'Report the blocked scope to the driver.')
                    self.assertIn('Traceback (most recent call last):', errors.getvalue())
                    self.assertIn('RuntimeError: pre failed', errors.getvalue())

    def test_pre_error_warns_for_a_literal_read_only_shell_line(self):
        source = self.clone_source()
        errors, output = io.StringIO(), io.StringIO()
        event = {'cwd': str(self.cwd), 'tool_name': 'Bash',
                 'tool_input': {'command': f'grep -c print {source}; wc -l {source} | head'}}
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')), \
                redirect_stdout(output), redirect_stderr(errors):
            try:
                ultraship.guarded_pre(event)
            except SystemExit:
                self.fail(output.getvalue())
        result = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertNotIn('permissionDecision', result)
        self.assertIn('hook failed', result['additionalContext'])
        self.assertIn('RuntimeError: pre failed', errors.getvalue())

    def test_pre_error_denies_unproven_shell_lines_and_protected_reads(self):
        source = self.clone_source()
        for command, reason in ((f'wc -l {source} > out', ultraship.PRE_FAILED),
                                ("grep 'unfinished", ultraship.PRE_FAILED),
                                ('unknown-command file', ultraship.PRE_FAILED),
                                (f'cat {source} | sort -o out', ultraship.PRE_FAILED),
                                ('git show --output=out HEAD:file', ultraship.PRE_FAILED),
                                ('cat .scratch/ultraship/row-review/claim.json', ultraship.PRE_FAILED)):
            with self.subTest(command=command), patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}}, reason)
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError), \
                patch.object(ultraship, 'literal_shell_segments', side_effect=RuntimeError):
            self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': 'wc -l file'}},
                                       ultraship.PRE_FAILED)

    def test_pre_error_denies_commands_that_can_write_or_execute(self):
        for command in ('cat "$(printf file)"', 'tee output.txt', 'find . -exec true {} +',
                        'vi file.txt', 'git add -- file.txt', 'sort file.txt', 'make api-test'):
            with self.subTest(command=command), patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                           ultraship.PRE_FAILED)

    def test_pre_error_denies_uniq_output_operands(self):
        (self.cwd / 'input.txt').touch()
        for command in ('uniq input.txt -- -out', 'uniq -- input.txt -out',
                        'uniq input.txt -- -u', 'uniq -- input.txt -u'):
            with self.subTest(command=command), patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                           ultraship.PRE_FAILED)

    def test_pre_error_denies_resolved_row_record_paths(self):
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
            for directory in (self.store.parent / 'row-review', self.cwd / '.scratch/ultraship/row-reanchor'):
                directory.mkdir(parents=True)
                record = directory / 'fixture.json'
                record.touch()
                alias = self.cwd / f'{directory.name}-link'
                alias.symlink_to(directory, target_is_directory=True)
                relative = os.path.relpath(directory.parent, self.cwd)
                for command in (f'cat {record}', f'cat {alias.name}/fixture.json',
                                f'cd {relative} && cat {directory.name}/fixture.json',
                                f'cd {alias.name} && cat fixture.json'):
                    with self.subTest(command=command):
                        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                                   ultraship.PRE_FAILED)

    def test_pre_error_denies_process_relative_paths(self):
        state = self.store.parent
        (state / 'row-review').mkdir(parents=True)
        (state / 'row-review/fixture.json').touch()
        self.store.mkdir()
        (self.store / 'key').touch()
        (state / 'here').symlink_to('/proc/self/cwd', target_is_directory=True)
        for failing_check in ('pre_output', 'receipt_custody'):
            for anchor in ('/proc/self/cwd', 'here'):
                for record in ('row-review/fixture.json', 'text-lint/key'):
                    command = f'cd {shlex.quote(str(state))} && cat {anchor}/{record}'
                    with self.subTest(check=failing_check, anchor=anchor, record=record), \
                            patch.object(ultraship, failing_check, side_effect=RuntimeError):
                        reason = (ultraship.PRE_FAILED if failing_check == 'pre_output'
                                  else ultraship.RECEIPT_CUSTODY_FAILED)
                        self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}}, reason)

    def test_custody_read_classifier_excludes_git_with_side_effects(self):
        for command in ('git status --short', 'git show HEAD:file.txt | head'):
            with self.subTest(command=command):
                self.assertFalse(ultraship.custody_read_only_shell(command, str(self.cwd)))

    def test_pre_error_denies_git_with_side_effects(self):
        for command in ('git status --short', 'git show HEAD:file.txt | head'):
            with self.subTest(command=command), patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
                self.assert_custody_denial({'tool_name': 'Bash', 'tool_input': {'command': command}},
                                           ultraship.PRE_FAILED)

    def test_custody_parser_error_warns_for_a_proven_literal_read(self):
        directory = self.cwd / 'docs'
        directory.mkdir()
        (directory / 'file.txt').touch()
        with patch.object(ultraship, 'receipt_custody', side_effect=OSError('custody parser failed')):
            self.assert_custody_warning({'tool_name': 'Bash',
                                         'tool_input': {'command': 'cd docs && wc -l file.txt'}})

    def test_normal_pre_preserves_git_custody_verdicts(self):
        source = self.clone_source()
        for caller in ('ship:writer--sol', 'ship:driver--sol'):
            with self.subTest(caller=caller):
                self.assert_account_command_allowed('git grep -n print -- plugins/ship/hooks', caller=caller)
                self.assert_custody_denial({'agent_type': caller, 'tool_name': 'Bash',
                                           'tool_input': {'command': f'git show origin/main:{source} | grep -n print'}})

    def test_normal_pre_allows_make_api_test(self):
        self.assert_account_command_allowed('make api-test', caller='ship:writer--sol')

    def test_pre_error_denies_malformed_tool_names(self):
        """Catch malformed tool names escaping denial through an error in the custody fallback."""
        for tool in (None, 1, ['Read'], {'name': 'Read'}):
            with self.subTest(tool=tool), patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')):
                self.assert_custody_denial(
                    {'tool_name': tool, 'tool_input': {}},
                    'The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
                    'Report the blocked scope to the driver.')

    def test_custody_error_denies_every_tool_for_every_caller(self):
        """A failed custody check cannot permit any tool for a writer, driver or main session."""
        inputs = (('Bash', {'command': 'ls'}),
                  ('Edit', {'file_path': str(self.cwd / 'file.py'), 'old_string': 'old', 'new_string': 'new'}),
                  ('Write', {'file_path': str(self.cwd / 'file.py'), 'content': 'new'}),
                  ('NotebookEdit', {'notebook_path': str(self.cwd / 'file.ipynb'), 'new_source': 'print(1)'}),
                  ('Agent', {'subagent_type': 'ship:writer--sol', 'description': 'Check file',
                             'prompt': 'Check the file.'}),
                  ('SendMessage', {'type': 'message', 'recipient': 'main', 'content': 'Ready.'}))
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for tool, tool_input in inputs:
                with self.subTest(caller=caller, tool=tool), \
                        patch.object(ultraship, 'receipt_custody', side_effect=OSError('custody failed')):
                    self.assert_custody_denial(
                        {'agent_type': caller, 'tool_name': tool, 'tool_input': tool_input},
                        'The ship hook could not finish its custody check, so it denies this call. '
                        'Report the blocked scope to the driver.')

    def test_role_failure_keeps_writer_read_custody_closed(self):
        with patch.object(ultraship, 'role', side_effect=RuntimeError('role failed')):
            self.assert_custody_denial({'agent_type': 'ship:writer--sol', 'tool_name': 'Read',
                                       'tool_input': {'file_path': str(self.store / 'key')}}, ultraship.PRE_FAILED)

    def test_custody_failure_denies_read_and_search_for_every_caller(self):
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for tool in ('Read', 'Grep', 'Glob', 'LSP', 'mcp__fff__grep', 'mcp__fff__multi_grep'):
                with self.subTest(caller=caller, tool=tool), \
                        patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')), \
                        patch.object(ultraship, 'receipt_custody', side_effect=OSError('custody failed')):
                    self.assert_custody_denial({'agent_type': caller, 'tool_name': tool, 'tool_input': {}},
                                               ultraship.PRE_FAILED)


class WorkspaceRowAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.workspace = self.root / 'workspace'
        self.cwd = self.workspace / 'repo/nested'
        self.cwd.mkdir(parents=True)
        self.row = self.workspace / 'repo/tests/mutation/example.toml'
        self.row.parent.mkdir(parents=True)
        self.row.write_text('')
        self.record = self.workspace / '.scratch/ultraship/row-review/r1.json'
        self.record.parent.mkdir(parents=True)
        self.env = {**os.environ, 'HOME': str(self.root), 'XDG_STATE_HOME': str(self.root / 'state')}
        self.payload = {'agent_type': 'ship:reviewer--sol', 'agent_id': 'r1', 'cwd': str(self.cwd),
                        'tool_name': 'Read', 'tool_input': {'file_path': str(self.row)}}
        self.fields = {'pr': 'https://github.com/example/repo/pull/1', 'agent_id': 'r1',
                       'row_files': [str(self.row)],
                       'expires_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 3600))}

    def write_record(self, path=None, **fields):
        path = path or self.record
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**self.fields, **fields}))
        path.chmod(0o600)

    def test_missing_record_guides_workspace_admission(self):
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        reason = result['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(str(self.root / 'state/ultraship/row-review/r1.json'), reason)
        self.assertIn(str(self.record), reason)

        for agent in ('ship:driver', ''):
            with self.subTest(agent=agent):
                self.assertFalse(denied(hook('pre', {**self.payload, 'agent_type': agent,
                                                    'tool_name': 'Write',
                                                    'tool_input': {'file_path': str(self.record)}}, self.env)))

        self.write_record()
        self.assertFalse(denied(hook('pre', self.payload, self.env)))
        self.assertFalse(denied(hook('pre', {**self.payload, 'tool_name': 'Grep',
                                            'tool_input': {'path': str(self.row), 'pattern': 'id'}}, self.env)))

    def test_missing_record_without_workspace_names_scratch_requirement(self):
        with (patch.object(ultraship, 'STATE', self.root / 'state'),
              patch.object(ultraship.Path, 'is_dir', return_value=False)):
            fields, reason = ultraship.row_record({**self.payload, 'cwd': '/'}, 'row-review', workspace_fallback=True)
        self.assertIsNone(fields)
        self.assertIn('needs a `.scratch` folder', reason)

    def test_valid_workspace_record_uses_nearest_workspace(self):
        self.write_record(self.root / '.scratch/ultraship/row-review/r1.json')
        self.assertTrue(denied(hook('pre', self.payload, self.env)))
        self.write_record()
        for cwd in (self.workspace, self.cwd):
            for tool, inputs in (('Read', {'file_path': str(self.row)}),
                                 ('Grep', {'path': str(self.row), 'pattern': 'id'})):
                with self.subTest(cwd=cwd, tool=tool):
                    self.assertFalse(denied(hook('pre', {**self.payload, 'cwd': str(cwd),
                                                        'tool_name': tool, 'tool_input': inputs}, self.env)))
        self.record.unlink()
        self.write_record(self.root / 'state/ultraship/row-review/r1.json')
        self.assertFalse(denied(hook('pre', self.payload, self.env)))

    def metadata_entry(self):
        content = b'{"length": 0}'
        receipt = self.workspace / '.scratch/metadata-receipt.json'
        receipt.write_bytes(content)
        return {'source': str(self.row), 'source_sha256': hashlib.sha256(b'').hexdigest(),
                'receipt': str(receipt), 'receipt_sha256': hashlib.sha256(content).hexdigest(),
                'producer': 'fixture-ci'}

    def test_metadata_receipt_grants_no_source_read(self):
        entry = self.metadata_entry()
        self.write_record(row_files=[], metadata_only=[entry])
        receipt_read = {**self.payload, 'tool_input': {'file_path': entry['receipt']}}
        self.assertFalse(denied(hook('pre', receipt_read, self.env)))
        self.assertTrue(denied(hook('pre', self.payload, self.env)))
        source_grep = {**self.payload, 'tool_name': 'Grep',
                       'tool_input': {'path': entry['source'], 'pattern': 'id'}}
        self.assertTrue(denied(hook('pre', source_grep, self.env)))

    def test_metadata_source_cannot_overlap_content_admission(self):
        self.write_record(metadata_only=[self.metadata_entry()])
        self.assertTrue(denied(hook('pre', self.payload, self.env)))

    def test_invalid_metadata_binding_denies_content_admission(self):
        entry = self.metadata_entry()
        admitted_row = self.row.with_name('admitted.toml')
        admitted_row.touch()
        read = {**self.payload, 'tool_input': {'file_path': str(admitted_row)}}
        self.write_record(row_files=[str(admitted_row)], metadata_only=[entry])
        self.assertFalse(denied(hook('pre', read, self.env)))
        entry['receipt_sha256'] = 'invalid'
        self.write_record(row_files=[str(admitted_row)], metadata_only=[entry])
        self.assertTrue(denied(hook('pre', read, self.env)))

    def test_workspace_record_symlink_is_denied(self):
        target = self.root / 'record.json'
        self.write_record(target)
        self.record.symlink_to(target)
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        self.assertIn('the record is missing or is a link', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_workspace_record_symlinked_parent_is_denied(self):
        self.write_record()
        for parent in (self.workspace / '.scratch', self.record.parent.parent, self.record.parent):
            with self.subTest(parent=parent):
                target = self.root / 'unprotected-records'
                parent.rename(target)
                parent.symlink_to(target, target_is_directory=True)
                try:
                    result = hook('pre', self.payload, self.env)
                    self.assertTrue(denied(result))
                    self.assertIn('the record parent has no symlink components',
                                  result['hookSpecificOutput']['permissionDecisionReason'])
                finally:
                    parent.unlink()
                    target.rename(parent)

    def test_workspace_record_world_writable_is_denied(self):
        self.write_record()
        self.record.chmod(0o606)
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        self.assertIn('not group or world writable', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_workspace_record_expiry_is_denied(self):
        self.write_record(expires_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 60)))
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        self.assertIn('later than now and at most 4 hours ahead', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_workspace_record_for_another_agent_is_denied(self):
        self.write_record(agent_id='r2')
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        self.assertIn('`agent_id` equals your agent ID', result['hookSpecificOutput']['permissionDecisionReason'])

    def assert_workspace_record_write_denied(self, tool):
        alias = self.root / 'record-folder'
        alias.symlink_to(self.record.parent, target_is_directory=True)
        targets = (self.record,) if tool == 'Bash' else (self.record, alias / self.record.name)
        for target in targets:
            inputs = ({'command': f'echo invalid > {target}'} if tool == 'Bash' else
                      {'notebook_path' if tool == 'NotebookEdit' else 'file_path': str(target)})
            for agent in ('ship:writer--sol', 'ship:reviewer--sol', 'Explore'):
                with self.subTest(tool=tool, target=target, agent=agent):
                    result = hook('pre', {**self.payload, 'agent_type': agent,
                                          'tool_name': tool, 'tool_input': inputs}, self.env)
                    self.assertTrue(denied(result))
                    self.assertIn('Only the driver and the main session',
                                  result['hookSpecificOutput']['permissionDecisionReason'])
            for agent in ('ship:driver', ''):
                with self.subTest(tool=tool, target=target, agent=agent):
                    self.assertFalse(denied(hook('pre', {**self.payload, 'agent_type': agent,
                                                        'tool_name': tool, 'tool_input': inputs}, self.env)))

    def test_workspace_record_write_through_symlinked_parent_is_denied(self):
        target = self.root / 'unprotected-records'
        self.record.parent.rename(target)
        self.record.parent.symlink_to(target, target_is_directory=True)
        for tool in ('Edit', 'Write', 'NotebookEdit'):
            with self.subTest(tool=tool):
                inputs = {'notebook_path' if tool == 'NotebookEdit' else 'file_path': str(self.record)}
                result = hook('pre', {**self.payload, 'agent_type': 'ship:writer--sol',
                                      'tool_name': tool, 'tool_input': inputs}, self.env)
                self.assertTrue(denied(result))
                self.assertIn('Only the driver and the main session',
                              result['hookSpecificOutput']['permissionDecisionReason'])

    def test_workspace_record_edit_is_denied(self):
        self.assert_workspace_record_write_denied('Edit')

    def test_workspace_record_write_is_denied(self):
        self.assert_workspace_record_write_denied('Write')

    def test_workspace_record_notebook_edit_is_denied(self):
        self.assert_workspace_record_write_denied('NotebookEdit')

    def test_workspace_record_bash_write_is_denied(self):
        self.assert_workspace_record_write_denied('Bash')


class PythonHeredocGuardTests(unittest.TestCase):
    def test_writer_named_process_heredoc_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, 'XDG_STATE_HOME': tmp, 'HOME': tmp}
            command = "echo ready\npython3 - <<'PY'\nimport subprocess\nsubprocess.run(['git', 'pu' + 'sh'])\nPY\n"
            result = hook('pre', {'agent_type': 'ship:writer--sol', 'tool_name': 'Bash',
                                  'tool_input': {'command': command}}, env)
            self.assertTrue(denied(result))
            self.assertIn('process-capable heredoc rule', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_python_heredoc_executable_remainder_is_refused(self):
        cases = (
            ('import subprocess', 'wt switch --create lane', True),
            ('import subprocess', 'cat receipt.txt', False),
            ('pass', 'wt switch --create lane', False),
        )
        for body, remainder, expected in cases:
            with self.subTest(body=body, remainder=remainder):
                command = f"set -e && python3 -I - <<'PY'\n{body}\nPY\n{remainder}\n"
                self.assertEqual(ultraship.runs_heredoc_output(command), expected)

    def test_isolated_computed_path_reads_are_inert(self):
        reads = ("import hashlib\nfrom pathlib import Path\nroot = Path('/repo')\nfor name in ['a', 'b']:\n"
                 "    print(hashlib.sha256((root / name).read_bytes()).hexdigest())")
        writes = "from pathlib import Path\nroot = Path('/repo')\n(root / 'x.sh').write_text('x')"
        # Columns: interpreter, body, remainder, heredoc-then-run verdict, isolated inert verdict (None: not pinned).
        cases = (
            ('python3 -I -', reads, 'git add a b && git commit -m fix', False, True),
            ('python3 -', reads, 'git add a b && git commit -m fix', True, None),
            ('python3 -I -', writes, 'sh /repo/x.sh', True, None),
            ('python3 -I -', "from pathlib import Path\nroot = Path('/repo')\n(root / 'x.sh').chmod(0o755)",
             'sh /repo/x.sh', True, None),
            ('python3 -I -', "from pathlib import Path\nPath.open('t', 'w').write('x')", 'sh t', True, False),
            ('python3 -I -', "from pathlib import Path\nk = Path\nk.open('t', 'w').write('x')", 'sh t', True, False),
            ('python3 -I -', "import pathlib\npathlib.Path.open('t', 'w').write('x')", 'sh t', True, False),
            ('python3 -I -', "from pathlib import Path\ntype(Path('/repo')).open('t', 'w').write('x')", 'sh t', True, False),
            ('python3 -I -', "from pathlib import Path\nk = Path\nk.replace(Path('/w/x.txt'), '/w/traceback.py')",
             'sh t', True, False),
        )
        for interpreter, body, remainder, expected, isolated_inert in cases:
            with self.subTest(interpreter=interpreter, body=body, remainder=remainder):
                command = f"cd /repo && {interpreter} <<'PY'\n{body}\nPY\n{remainder}\n"
                self.assertEqual(ultraship.runs_heredoc_output(command), expected)
                if isolated_inert is not None:
                    self.assertEqual(ultraship.inert_python(body, isolated=True), isolated_inert)


# GitHub write shapes and gh forms the writer rules cannot read, many behind runners, redirects or expansions.
WRITER_GITHUB_WRITES = (
    "gh api graphql -f query='mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}' -F id=PRRT_kwDOabc",
    'gh api graphql -f query=\'mutation{addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:"PRRT_x",body:"done"}){comment{url}}}\'',
    'gh api graphql -f query=\'mutation{unresolveReviewThread(input:{threadId:"PRRT_x"}){thread{id}}}\'',
    'gh api graphql -f query=\'mutation{addPullRequestReviewComment(input:{pullRequestReviewId:"PRR_x",inReplyTo:"PRRC_y",body:"b"}){comment{id}}}\'',
    "for id in PRRT_a PRRT_b; do gh api graphql -f query='mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{isResolved}}}' -F id=$id; done",
    'gh api -X POST repos/o/r/pulls/7/comments/123/replies -f body=done',
    'gh api repos/o/r/pulls/7/comments -f body=done -F in_reply_to=123',
    'gh api --method POST repos/{owner}/{repo}/pulls/7/comments --input reply.json',
    'gh api graphql -F query=@mutation.graphql -F id=PRRT_x',
    'gh api graphql -f query="$Q" -F id=PRRT_x',
    'gh api graphql --input body.json',
    'gh api graphql -f query="$(cat q.graphql)"',
    'Q=\'mutation{resolveReviewThread(input:{threadId:"PRRT_x"}){thread{id}}}\'; gh api graphql -f query="$Q"',
    'bash -c "gh api graphql -F query=@q.graphql"',
    'gh api https://api.github.com/graphql -F query=@q.graphql',
    'gh api "$ENDPOINT" -X POST -f body=x',
    'gh api graphql -f \'query=mutation{resolveReview\'\'Thread(input:{threadId:"PRRT_x"}){thread{id}}}\'',
    'echo PRRT_x | xargs -I{} gh api graphql -f query=\'mutation{resolveReviewThread(input:{threadId:"{}"}){thread{id}}}\'',
    'python3 - <<\'EOF\'\nimport subprocess\nsubprocess.run([\'gh\', \'api\', \'graphql\', \'-f\', \'query=mutation{resolveReviewThread(input:{threadId:"PRRT_x"}){thread{id}}}\'])\nEOF',
    'gh api graphql -f query="query($id:ID!){node(id:$id){id}}"',
    'gh api graphql -f query=query\\{viewer{login}}',
    'gh api repos/o/r/pulls/7/comments --method=PATCH -f body=x',
    'gh api "repos/o/r/pulls/${NUMBER}suffix/comments" -X POST -f body=x',
    'gh api -X POST -f body=x',
    'gh api graphql -f query=\'query{viewer{login}}',
    "gh api 'graphql?x=1' --input body.json",
    "gh api 'repos/o/r/pulls/7/comments?x=1' -F in_reply_to=123 -f body=done",
    "gh api 'graphql#x' -F query=@q.graphql",
    'gh api GRAPHQL -F query=@q.graphql',
    'gh api https://api.github.com:443/graphql -F query=@q.graphql',
    'gh api https://API.GITHUB.COM/graphql -F query=@q.graphql',
    'gh api repos/o/r/pul%6cs/7/comments -f body=x -F in_reply_to=1',
    'gh api REPOS/O/R/PULLS/7/COMMENTS -f body=x -F in_reply_to=1',
    'gh api repos/o/r//pulls//7//comments -f body=x',
    'gh api repos/o/r/issues/../pulls/7/comments -f body=x',
    'gh api https://example.com/repos/o/r/issues/1/comments -f body=x',
    'RESOURCE=pulls; gh api "repos/o/r/${RESOURCE}/7/comments" -f body=done -F in_reply_to=123',
    'gh api repos/$OWNER/${REPO}/issues/7/comments -f body=hello',
    'echo `gh api graphql -F query=@q.graphql`',
    '`gh api repos/o/r/pulls/7/comments -f body=x`',
    "git commit -m 'fix: x' && gh api graphql -F query=@q.graphql",
    'gh api repos/{owner}/{repo}/{branch}/comments -f body=x',
    'gh api repos/o/r/pull?/7/comments -f body=done -F in_reply_to=123',
    'gh api repos/o/r/pulls/*/comments -f body=x',
    'gh api repos/o/r/[p]ulls/7/comments -f body=x',
    'gh ap? repos/o/r/pulls/7/comments -f body=x',
    'curl -X POST https://api.github.com/repos/o/r/pulls/7/comments -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary @reply.json -H gh api',
    "gh api -iH 'Accept: application/vnd.github+json' graphql --input body.json",
    'gh api -iX POST repos/o/r/pulls/7/comments -f body=x',
    'gh api -XPOST repos/o/r/pulls/7/comments -f body=x',
    'gh api repos/o/r/pulls/7/comments -fbody=x',
    'gh api repos/o/r/issues/7/comments extra -f body=x',
    "gh api -H 'Accept: x' -Z graphql --input body.json",
    'gh api --unknown-option graphql --input body.json',
    "gh api -i repos/o/r/pulls/7/comments $'-f' body=x",
    'gh api -i repos/o/r/pulls/7/comments $"-f" body=x',
    'gh api repos/o/r/pulls/7/comments {-f,body=x}',
    'F=-f; gh api repos/o/r/pulls/7/comments $F body=x',
    'gh api repos/o/r/pulls/7/comments "$F" body=x',
    'gh api $ARGS',
    'gh api "$F" repos/o/r/pulls/7/comments',
    'gh api repos/o/r/pulls/7/comments ${F:--f} body=x',
    "gh api -i graphql $'-F' query=@q.graphql",
    'gh api graphql {-F,query=@q.graphql}',
    'gh api -iXPOST repos/o/r/pulls/7/comments',
    'gh api -X=POST repos/o/r/pulls/7/comments',
    'echo -f body=x | xargs gh api repos/o/r/pulls/7/comments',
    'xargs -a args.txt gh api repos/o/r/pulls/7/comments',
    'find . -name x -exec gh api repos/o/r/pulls/7/comments {} +',
    'bash -c \'gh "api" repos/o/r/pulls/7/comments -f body=x -F in_reply_to=123\'',
    'sh -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    "HOME='repos/o/r/pulls/7/comments'; gh api ~ -f body=x -F in_reply_to=123",
    'gh api repos/o/r/pulls/comments/5 -X PATCH -f body=x',
    'gh api repos/o/r/issues/7/comments -f body=x',
    'gh api -X DELETE repos/o/r/pulls/comments/5',
    'S=\'gh api repos/o/r/pulls/7/comments\'; bash -c "$S"',
    'gh api repos/o/r/issues/7/comments -f body=hello',
    'gh api graphql -f "query=query{viewer{login}}"',
    'gh api graphql -f query=query{viewer{login}}',
    'bash -c \'gh api graphql -f "query=query{viewer{login}}"\'',
    'gh api repos/{owner}/{repo}/issues/7/comments -f body=hello',
    'gh api repos/o/r/issues/7/comments -f body="$BODY"',
    'bash -o posix -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'bash -O extglob -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'bash +e -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'bash --rcfile x -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'sh -s <<<\'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'bash /dev/stdin <<<\'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    '. /dev/stdin <<<\'gh api repos/o/r/pulls/7/comments -f body=x\'',
    'bash -x scripts/check.sh \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    "source <(echo 'gh api repos/o/r/pulls/7/comments -f body=x')",
    'watch -n 60 \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'su -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\' miguel',
    'exec . /dev/stdin <<<\'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    "watch -n 60 'query= gh api repos/o/r/pulls/7/comments --input reply.json'",
    "su -c 'query=1 gh api repos/o/r/pulls/7/comments -f body=x' miguel",
    'gh "api -X POST repos/o/r/pulls/7/comments -f body=x"',
    'script -qc \'g"h" api repos/o/r/pulls/7/comments -f body=x\' /dev/null',
    'runuser -u miguel -- sh -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'env -S \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'gh "$SUB" repos/o/r/pulls/7/comments',
    'env --split \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'env --split-str=\'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'tmux new-session -d \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'timeout 60 flock /tmp/x -c \'g"h" api repos/o/r/pulls/7/comments -f body=x\'',
    'echo api repos/o/r/pulls/7/comments -f body=x | xargs gh',
    "env --split-string='gh api repos/o/r/pulls/7/comments --input reply.json'",
    "env -S'gh api repos/o/r/pulls/7/comments --input reply.json'",
    "env -iS'gh api repos/o/r/pulls/7/comments --input reply.json'",
    'gh 2>/dev/null api repos/o/r/pulls/7/comments --input reply.json',
    'gh 2> /dev/null api repos/o/r/pulls/7/comments --input reply.json',
    'gh >/dev/null api repos/o/r/pulls/7/comments -f body=x',
    'gh </dev/null api repos/o/r/pulls/7/comments -f body=x',
    'gh 2>&1 api repos/o/r/pulls/7/comments -f body=x',
    'gh &>x api repos/o/r/pulls/7/comments -f body=x',
    'gh api repos/o/r/pulls/7/comments 2>&1 -f body=x',
    'gh api repos/o/r/pulls/7/comments >&2 -f body=x',
    "tmux new 'gh 2>/dev/null api repos/o/r/pulls/7/comments -f body=x'",
    'gh 2>|/dev/null api repos/o/r/pulls/7/comments --input reply.json',
    'gh >| /dev/null api repos/o/r/pulls/7/comments -f body=x',
    'gh >| x api repos/o/r/pulls/7/comments -f body=x',
    'gh 2>|/dev/null api repos/o/r/pulls/7/comments -f body=x',
    'gh api repos/o/r/pulls/7/comments -f body=x >',
    r'true x\>|gh api repos/o/r/pulls/7/comments -f body=x',
    r'true x\>&gh api repos/o/r/pulls/7/comments -f body=x',
    r'true x\<&gh api repos/o/r/pulls/7/comments -f body=x',
    r"tmux new 'true x\>|gh api repos/o/r/pulls/7/comments -f body=x'",
    r'true \\>|gh api repos/o/r/pulls/7/comments -f body=x',
    r'''S=/home/u/ws/.scratch; for i in $(seq 1 60); do h=$(gh pr view 7 --json headRefOid -q .headRefOid 2>/dev/null); if [ "${h:0:12}" = "abc123abc123" ]; then r=$(gh run list --branch b --workflow ci --limit 5 --json databaseId,headSha -q ".[] | select(.headSha==\"$h\") | .databaseId" | head -1); if [ -n "$r" ]; then j=$(gh run view $r --json jobs -q '.jobs[] | select(.name | test("guard")) | "\(.databaseId) \(.status) \(.conclusion)"' 2>/dev/null); case "$j" in *completed*) id=${j%% *}; gh api repos/o/r/actions/jobs/$id/logs > $S/guard.log 2>&1; echo "head=$h"; exit 0;; esac; fi; fi; sleep 90; done''',
    'gh api repos/o/r/pulls/7/comments --jq .[].id',
    'gh pr comment 7 --body-file notes-[0-9].md',
    'gh pr review 7 --approve --body-file r*.md',
    "gh alias set pv 'pr view' && gh pv 7 --jq .[].x",
    'gh $SUB view 7 --jq .[].x',
    'gh {run,api} view 7',
    '/usr/bin/[g]h api repos/o/r/pulls/7/comments -f body=x gh run view 7',
    'echo x | xargs -I run gh run view 7 --jq .[].x',
    "tmux new 'echo `gh api repos/o/r/pulls/7/comments -f body=x`'",
    'bash -c "`gh api repos/o/r/pulls/7/comments --jq .[0].body`"',
    r'echo `echo \`gh api repos/o/r/pulls/7/comments -f body=x\``',
    'gh pr view `echo 7` "x',
    "cat > /home/u/ws/x.md <<'EOF'\ngh api repos/o/r/pulls/7/comments -f body=x\nEOF\ngh pr view 7",
    "bash -c '`gh pr view 7 --json body --jq .body`'",
    "bash <<'EOF'\necho `gh api repos/o/r/pulls/7/comments -f body=x`\nEOF",
    "cat <<'EOF' | bash\ngh pr view `gh api repos/o/r/pulls/7/comments -f body=x`\nEOF",
    "echo \"\ncat <<'EOF'\n\"; gh api repos/o/r/pulls/7/comments -f body=x\nEOF",
    "cat > /home/u/ws/x.md <<'EOF'\nfoo\\\nEOF\ngh api repos/o/r/pulls/7/comments -f body=x\nEOF",
    "cat > /home/u/ws/x.md <<'EOF'\ngh\\\nEOF\ngh api repos/o/r/pulls/7/comments -f body=x\nEOF",
    'test "$(gh api -X POST repos/o/r/issues/7/comments -f body=x)" = abc',
)


class WriterGitHubGuardTests(unittest.TestCase):
    def test_writer_main_refused_data_shapes_remain_denied(self):
        for command in ("gh pr view 1 '--jq=[{title: .title}]'",
                        "gh pr view 1 '--template={{.title}}'", "gh api -X GET search/issues -f 'ref=*'"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_comment_continuation_cannot_hide_next_command(self):
        command = 'gh pr view 1 # comment ' + '\\' + '\n' + 'gh repo sync o/r'
        result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
        self.assertTrue(denied(result))
        self.assertIn('Writers may run only read-only gh commands.',
                      result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_heredoc_quote_cannot_hide_following_command_in_data(self):
        command = "tee <<EOF\ngh pr view 1 -q '\nEOF\ngh issue close 1 # '\n"
        result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
        self.assertTrue(denied(result))
        self.assertIn('Writers may run only read-only gh commands.',
                      result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_redirect_data_and_nested_git_words_cannot_hide_commands(self):
        for command in ('gh pr view 1 & >-q gh issue close 1',
                        "flock git --command 'gh issue close 1'",
                        "parallel git ';gh issue close 1 #' ::: x"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_final_control_path_shapes_are_denied(self):
        for command in ('echo {x,.git/config}', 'echo {a/b,c}', "bash -c 'cat .git/config'",
                        'echo a,.git,b', 'custom-write -xo.git/x', 'cat ~/.gitconfig',
                        'echo x >> ~/.config/git/config', 'cp a /srv/r.git/hooks/pre-commit',
                        'git init --template=/tmp/t',
                        'git clone --separate-git-dir=/tmp/g https://example.com/o/r.git',
                        'git-config alias.x log', 'git-commit -e', 'export GIT_EDITOR',
                        'read GIT_EDITOR', 'printf -v EDITOR %s x', 'declare PAGER',
                        'git --git-dir=/tmp/x status', 'git --git-dir . status',
                        'git --work-tree=/tmp/w status', 'git --work-tree=./ status',
                        "env -S 'a\\_b'", "env -S '${HOME}/x'", "env -S 'ls #x'",
                        "env -iS'ls #x'", "env --spl='a\\_b'", "env -0S'${HOME}/x'"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_native_external_config_and_sequencer_paths_are_denied(self):
        for target in ('~/.gitconfig', '~/.config/git/config', '/srv/r.git/config',
                       '.git/rebase-merge/git-rebase-todo', '.git/rebase-apply/patch', '.git/sequencer/todo'):
            for tool in ('Edit', 'Write', 'NotebookEdit'):
                key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
                with self.subTest(target=target, tool=tool):
                    self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool,
                                                      'cwd': str(self.repo), 'tool_input': {key: target}}, self.env)))

    def test_writer_control_path_symlinks_use_input_cwd(self):
        (self.repo / '.git').mkdir()
        (self.repo / 'control-link').symlink_to(self.repo / '.git', target_is_directory=True)
        result = hook('pre', {**self.writer, 'cwd': str(self.repo),
                              'tool_input': {'command': 'cat control-link/config'}}, self.env)
        self.assertTrue(denied(result))

    def test_writer_final_shape_plain_controls_are_admitted(self):
        for command in ('ls .gitignore', 'cat .github/workflows/validate.yml', 'ls /repo/*',
                        'git --work-tree=. status',
                        'git clone --config core.pager=cat https://example.com/o/r.git',
                        'git rev-parse --git-dir', 'ls r.git', "echo '{a/b,c}'"):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'cwd': str(self.work),
                                                     'tool_input': {'command': command}}, self.env)))

    def test_writer_git_component_shapes_are_denied(self):
        for command in ('git status; git arbitrary-write .git/config',
                        'custom-write --output=.git/config', 'custom-write -o.git/x',
                        'git diff --output .git/config', 'git diff --output=.git/hooks/pre-commit',
                        'git log -o.git/x', 'git config --file .git/config --get user.name',
                        'git config --bool --get core.bare',
                        'custom-write .g?t/config', 'pushd .git', 'env -C .git ls',
                        "cat .G''IT/config", 'ls .g*/config', 'echo {.g,x}it',
                        'echo .g{i,x}t', 'cat .git/config', 'head .git/config', 'ls .git/hooks',
                        'git --git-dir=.git status', 'git --git-dir .git status'):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_noncontrol_dot_paths_and_globs_are_admitted(self):
        for command in ('ls .gitignore', 'cat .github/workflows/validate.yml', 'ls /repo/*',
                        'ls ?git', "ls '.g?t/config'", 'ls .gift/config'):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_quote_identity_and_all_data_method_flags_are_denied(self):
        for command in ("echo '*'; gh pr view 1 -q *", "echo '[x]'; gh pr view 1 --jq [x]",
                        "gh pr view 1 -q 'ref=-X POST'", "gh pr view 1 -H 'ref=--method POST'",
                        "gh pr view 1 --template='-XPOST'", "gh pr view 1 --jq=--method=POST"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_parsed_git_control_operands_are_denied(self):
        commands = (
            "echo x > .g''it/config", 'echo x > .git/config', 'echo x 2> .git/config',
            'echo x &> .git/hooks/pre-commit', 'echo x >|.git/config', 'echo x >>.git/config',
            'echo x 2>.git/config', 'echo x &>.git/hooks/pre-commit',
            'cd .git', 'cd .git/hooks', 'echo x > .git/modules/sub/config',
            'echo x > .git/modules/sub/nested/config.worktree',
            'echo x > .git/modules/sub/commondir', 'echo x > .git/modules/sub/gitdir',
            'echo x > .git/modules/sub/hooks/pre-commit', 'echo x > .GIT/CONFIG',
            'echo x > .git', 'custom-write .git/config', 'custom-write .git/modules/sub/config',
            'git --git-dir=/other/repo/.git status', 'git --work-tree=/other/repo status',
            'git --git-dir /other/repo/.git status', 'git --work-tree /other/repo status',
            'git --git-dir="$G" status', 'git --work-tree="$W" status',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))
        for target in ('.git', '.GIT/CONFIG', '.git/modules/sub/config', '.git/modules/sub/config.worktree',
                       '.git/modules/sub/commondir', '.git/modules/sub/gitdir',
                       '.git/modules/sub/hooks/pre-commit'):
            for tool in ('Edit', 'Write', 'NotebookEdit'):
                key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
                with self.subTest(target=target, tool=tool):
                    self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool,
                                                      'cwd': str(self.repo), 'tool_input': {key: target}}, self.env)))

    def test_writer_current_worktree_selectors_are_admitted(self):
        for command in ('git --work-tree=. status', 'git --work-tree . status'):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'cwd': str(self.work),
                                                     'tool_input': {'command': command}}, self.env)))

    def test_writer_attached_quoted_command_operands_are_denied(self):
        for command in ("env -S'gh pr merge 1'", "env -iS'gh pr merge 1'",
                        "env -vS'gh pr merge 1'", "env -0S'gh pr merge 1'",
                        '\"g\"\"h\" pr merge 1', "sh -c'gh pr merge 1'",
                        "bash -c'gh pr merge 1'", "env --split-string='gh pr merge 1'",
                        "env -S'\"g\"\"h\" pr merge 1'"):
            with self.subTest(command=command):
                result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                self.assertTrue(denied(result))
                self.assertIn('Rule:', result['hookSpecificOutput']['permissionDecisionReason'])
                self.assertIn('driver', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_env_zero_split_and_post_filter_globs_are_denied(self):
        for command in ("env '-0SGIT_EDITOR=vim git status'", "env '-0iSGIT_EDITOR=vim git status'",
                        "gh pr view 1 -q .x 'a*'"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_global_git_values_cannot_hide_config(self):
        for option, value in (('--git-dir', '/repo/.git'), ('--work-tree', '/repo'),
                              ('--namespace', 'lane'), ('--super-prefix', 'prefix'),
                              ('--attr-source', 'HEAD')):
            command = f'git {option} {value} -c core.editor=/tools/editor-helper commit'
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_exclude_flags_and_attached_data_are_admitted(self):
        for command in ("git ls-files --others -e '*.lock'", "git clean -n -e '*.lock'",
                        'gh api -X GET repos/o/r/contents/env --field=ref=gh',
                        'gh api -X GET repos/o/r/contents/env -fref=gh',
                        'gh api -X GET repos/o/r/contents/env --raw-field=ref=gh',
                        'gh pr view 1 -q.title', "gh pr view 1 '--header=ref=gh'"):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_attached_expansions_and_editor_long_options_are_denied(self):
        for command in ('gh api -X GET repos/o/r/issues --field={ref=main,-X,POST}',
                        'gh api -X GET repos/o/r/issues -f{ref=main,-X,POST}',
                        'gh api -X GET repos/o/r/issues --field=ref=-XPOST',
                        'gh pr view 1 --jq=[{title:.title}]',
                        'git grep --edit pattern', 'git ls-files --edit', 'git clean --edit',
                        'git grep --fixup=amend:HEAD', 'git clean --fixup=reword:HEAD'):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_field_expansions_and_method_values_are_denied(self):
        commands = (
            'gh api -X GET repos/o/r/issues -f {ref=main,-X,POST}',
            'gh api -X GET repos/o/r/issues -f *',
            "gh api -X GET repos/o/r/issues -f 'ref=-X POST'",
            "gh api -X GET repos/o/r/issues -f 'ref=--method POST'",
            'gh api -X GET repos/o/r/issues --field=ref=-XPOST',
            'gh api -X GET repos/o/r/issues --raw-field=ref=--method=POST',
            'gh pr view 1 -q [{title:.title}]',
            'gh pr view 1 -H *',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_stored_git_configuration_writes_are_denied(self):
        commands = (
            'git clone --config core.editor=vim https://example.com/o/r.git',
            'git clone --config=core.editor=vim https://example.com/o/r.git',
            'git config core.editor vim', 'git config --add core.pager less',
            'git config --replace-all core.pager less', 'git config --unset core.pager',
            'git config --unset-all core.pager', 'git config set core.editor vim',
            'git config --global core.editor vim', 'git config --rename-section core old',
            'git config --remove-section core', 'git config --edit',
            'git config core.hooksPath /tools', 'git -c core.hooksPath=/tools status',
            'git clone --config core.hooksPath=/tools https://example.com/o/r.git',
            'git config --get core.pager --add',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_git_control_file_writes_are_denied(self):
        for target in ('.git/config', '.git/config.worktree', '.git/hooks/pre-commit',
                       '.git/worktrees/lane/config', '.git/worktrees/lane/config.worktree',
                       '.git/worktrees/lane/hooks/pre-commit'):
            for tool in ('Edit', 'Write', 'NotebookEdit'):
                key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
                with self.subTest(target=target, tool=tool):
                    self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool,
                                                      'cwd': str(self.repo), 'tool_input': {key: target}}, self.env)))
            for command in (f'echo value > {target}', f'printf value >> "{target}"',
                            f'cat <<\'EOF\' > {target}\nvalue\nEOF\n',
                            f'printf value | tee {target}', f'cp source {target}',
                            f'mv source {target}', f'install source {target}',
                            f'touch {target}', f'truncate -s 0 {target}', f'dd if=source of={target}',
                            f"sed -i 's/a/b/' {target}"):
                with self.subTest(target=target, command=command):
                    self.assertTrue(denied(hook('pre', {**self.writer,
                                                      'tool_input': {'command': command}}, self.env)))

    def test_writer_git_config_reads_and_quoted_filters_are_admitted(self):
        for command in ('git config --get user.name', 'git config --get-all core.pager',
                        'git config --list', 'git config -l',
                        "gh pr view 1 --jq '.[].title'",
                        "gh pr view 1 -q '[{title: .title}]'",
                        'git clone --config core.pager=cat https://example.com/o/r.git'):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_hidden_value_routes_are_denied(self):
        commands = (
            "GIT_EDITOR='gh pr merge 1' git commit -e -m x",
            "git -c core.editor='gh pr merge 1' commit -e -m x",
            'GIT_EDITOR=gh git commit -e -m x',
            "env GIT_EDITOR='gh pr merge 1' git commit -e -m x",
            "export GIT_EDITOR='gh pr merge 1'; git commit -e -m x",
            "git -c core.pager='gh pr merge 1' log",
            "git -ccore.editor='gh pr merge 1' commit -e -m x",
            "GIT_EDITOR+='gh issue close 1' git commit -e -m x",
            "command git -c core.editor='gh issue close 1' commit -e -m x",
            "timeout 9 git -c core.editor='gh issue close 1' commit -e -m x",
            'env -u VISUAL GIT_EDITOR=gh git commit -e -m x',
            "env -C /repo GIT_EDITOR='gh issue close 1' git commit -e -m x",
            'env \'-SGIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'env \'--split-string=GIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            "git -c credential.helper='!gh issue close 1' fetch",
            "GIT_EDITOR='!gh issue close 1' git commit -e -m x",
            'env -iS\'GIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'env \'--spl=GIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'nice env \'-SGIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'command env -u VISUAL GIT_EDITOR=gh git commit -e -m x',
            'env \'-vSGIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'env \'--split=GIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            'git submodule foreach gh pr view 1 \'; GIT_EDITOR="gh issue close 1" git commit -e -m x\'',
            "GH_PAGER='gh issue close 1' gh pr view 1",
            'env \'-SGIT_EDITOR="g""h issue close 1" git commit -e -m x\'',
            'env \'-iSGIT_EDITOR="g""h issue close 1" git commit -e -m x\'',
            'env \'--split-string=GIT_EDITOR="g""h issue close 1" git commit -e -m x\'',
            'env \'--s=GIT_EDITOR="g""h issue close 1" git commit -e -m x\'',
            'GIT_CONFIG_PARAMETERS="\'core.editor=gh issue close 1\'" git commit --allow-empty -e -m x',
            'GIT_CONFIG_PARAMETERS="\'core.editor\'=\'gh issue close 1\'" git commit --allow-empty -e -m x',
            "GIT_EDITOR='gh>x issue close 1' git commit --allow-empty -e -m x",
            "GH_PAGER='gh>x issue close 1' gh pr diff 1",
            'GIT_CONFIG_PARAMETERS="\'credential.helper=!gh issue close 1\'" git fetch',
            "git -c protocol.ext.allow=always -c remote.x.url='ext::gh issue close 1' fetch x",
            'GIT_CONFIG_PARAMETERS="\'protocol.ext.allow=always\' \'remote.x.url=ext::gh issue close 1\'" git fetch x',
            "GIT_ALLOW_PROTOCOL=ext git ls-remote 'ext::gh issue close 1'",
            'gh>x issue close 1',
            "git rebase --exec='gh issue close 1' HEAD~1",
            "git fetch --upload-pack='gh issue close 1' /repo",
            '=gh issue close 1',
            "git add *(e:'gh issue close 1':)",
            "git clone -c core.editor='gh issue close 1' https://example.com/o/r.git r && git -C r commit --allow-empty -e -m x",
        )
        for command in commands:
            with self.subTest(command=command):
                result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                self.assertTrue(denied(result))
                reason = result['hookSpecificOutput']['permissionDecisionReason']
                self.assertIn('Rule:', reason)
                self.assertIn('driver', reason)

    def test_writer_value_shapes_are_denied_without_command_names(self):
        commands = (
            'GIT_EDITOR=vim git status', 'EDITOR=vim git status', 'VISUAL=vim git status',
            'PAGER=cat git status', 'export GIT_OPTIONAL_LOCKS=1; git status',
            'env --s=GIT_EDITOR=vim git status', "env '-iSGIT_EDITOR=vim git status'",
            'git -c core.editor=vim status', 'git -ccore.pager=less status',
            'git --config-env=core.editor=EDITOR status', 'git --config-env core.editor=EDITOR status',
            'git --exec-path=/tools status', 'git --exec-path /tools status',
            "git ls-remote 'ext::cat /repo'", 'git commit -e -m x', 'git commit --edit -m x',
            "git commit '--edit' -m x", 'git commit -em x', 'git commit --fixup=amend:HEAD',
            'git commit --fixup=reword:HEAD', 'sh -c "GIT_EDITOR=vim git status"',
            'git -c alias.other=log other', 'git -c remote.origin.url=https://example.com/o/r.git fetch',
            'git -c core.pager=less log', 'GIT_CONFIG_COUNT=2 git log',
            'GIT_CONFIG_VALUE_0=less git log', 'GIT_OPTIONAL_LOCKS=1 git status',
            "echo -f 'ref=gh'", "git -c remote.origin.url=ext::cat fetch",
            "git -c alias.lg=gh lg", "GIT_OPTIONAL_LOCKS+=0 git status",
        )
        for command in commands:
            with self.subTest(command=command):
                result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                self.assertTrue(denied(result))
                self.assertIn('Rule:', result['hookSpecificOutput']['permissionDecisionReason'])
                self.assertIn('driver', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_plain_git_steps_are_admitted(self):
        commands = (
            'git status', 'git diff', 'git add src/example.py', "git commit -m 'fix: plain value'",
            'git -C /repo log',
            "cd /repo && git add src/example.py && git commit -m 'fix: plain value'",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        self.env.update(HOME=str(self.repo), XDG_STATE_HOME=str(self.repo / 'state'),
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        # A real worktree sits beside the state folder; the runner cwd holds it when TMPDIR is in the checkout.
        self.work = self.repo / 'work'
        self.work.mkdir()
        self.writer = {'agent_type': 'ship:writer--sol', 'tool_name': 'Bash'}

    def test_writer_plain_commit_message_text_is_admitted(self):
        commands = (
            "git commit -m 'fix: no gh calls'",
            "cd /repo && git add a.py && git commit -m 'fix: no gh calls'",
            'git -C /repo commit -m "fix: no gh calls"',
            "git commit --message 'no gh calls'",
            "git commit --message='no gh calls'",
            "git commit -m 'fix: message\nno gh calls'",
            "git commit -m 'docs: explain `gh api` reads'",
            "gh api -X GET search/issues -f 'q=gh in:title'",
            "gh api -X GET search/code -f 'q=label:gh-pages is:open'",
            'git -c remote.origin.url=https://github.com/o/gh-tools.git fetch',
            "command gh api -X GET search/issues -f 'q=gh in:title'",
            "env gh api -X GET search/issues -f 'q=gh in:title'",
            "timeout 60 gh api -X GET search/issues -f 'q=gh in:title'",
            "env GH_PAGER=cat gh api -X GET search/issues -f 'q=gh in:title'",
            'gh api -X GET repos/o/r/contents/env -f ref=gh',
            'GH_PAGER=cat gh pr view 1',
            "git commit -am 'fix: no gh calls'",
            "git add a.py && git commit -m 'fix: no gh calls' -m 'second gh paragraph'",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_executable_commit_message_shapes_are_denied(self):
        commands = (
            'git commit -m "$(gh api repos/o/r)"',
            'git commit -m x; gh issue close 1',
            'git commit -m x && gh issue close 1',
            'git commit -m x || gh issue close 1',
            'git commit -m x & gh issue close 1',
            'git commit -m x | gh issue close 1',
            'git commit -m x\ngh issue close 1',
            "git commit -m 'x; gh pr merge 1' | sh",
            'git commit -m "`gh pr merge 1`"',
            "sh -c \"git commit -m 'gh pr comment 1 --body y'\"",
            "git commit -m 'gh calls' && sh -c x",
            "x='gh issue close 1'; GIT_EDITOR=$x git commit -e -m x",
            "git -c alias.x='!gh issue close 1' x",
            "env -iS 'gh issue close 1'",
            "GIT_EDITOR='command gh api repos/o/r/pulls/1/merge' git config --file=-XPUT --edit",
            "git commit -e -m 'gh issue close 1'",
            "git commit -em 'gh issue close 1'",
            "git commit --edit -m 'gh issue close 1'",
            "git commit -c HEAD -m 'gh issue close 1'",
            "git commit -t tpl -m 'gh issue close 1'",
            "GIT_EDITOR=vim git commit -m 'gh issue close 1'",
            "git -c core.editor=vim commit -m 'gh issue close 1'",
            "git commit -m 'gh issue close 1' > out.txt",
            "git add 'gh issue close 1' && git commit -m x",
            "git commit -m x 'gh issue close 1'",
            "git commit 'x -m '; gh issue close 1; ' y'",
            'git commit "x -m "; gh issue close 1; " y"',
            'git commit -m "prefix -m \'$(gh issue close 1)\'"',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_reads_are_admitted(self):
        for command in ('gh api repos/x/y/pulls/1', 'gh api -X GET repos/x/y/pulls/1',
                        'gh api --method=GET repos/x/y/pulls/1', 'gh pr view 1', 'gh pr checks 1', 'gh run view 1'):
            with self.subTest(command=command):
                self.assertEqual(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env), '')

    def test_writer_gh_reads_are_admitted_independently_of_rewrite(self):
        commands = (
            "gh api repos/x/y/pulls --paginate --jq '.[].title'",
            "gh api repos/x/y/pulls/1 -H 'Accept: application/vnd.github.diff'",
            'gh api repos/x/y/pulls/1 | grep -F x', 'gh api repos/x/y/pulls/1 | cut -f1',
            'gh api repos/x/y/pulls/1 && rm -f p.json', 'gh api repos/x/y/pulls/1 | awk -F,',
            'gh pr view 1 --json reviews --jq .reviews', 'gh run view 1 --log-failed',
            'gh api -X HEAD repos/x/y/pulls/1', 'gh api --method=HEAD repos/x/y/pulls/1',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))
        for option in ('-f q=value', '-F q=value', '--field q=value', '--raw-field q=value',
                       '--input payload.json', '-fq=value', '-Fq=value', '--field=q=value',
                       '--raw-field=q=value', '--input=payload.json'):
            command = f'gh api -X GET search/issues {option}'
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_writes_remain_denied(self):
        commands = ['gh repo sync x/y', 'cd /repo && gh repo sync x/y']
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'post', 'pAtCh', 'OPTIONS', 'TRACE', 'CONNECT', 'CUSTOM', ''):
            for option in (f'-X {shlex.quote(method)}', f'--method {shlex.quote(method)}',
                           f'-X{method}', f'--method={method}', f'-X={method}', f'-X "{method}"', f'-iX{method}'):
                commands.extend((f'gh api {option} repos/x/y/pulls/1',
                                 f'gh api repos/x/y/pulls/1 {option}',
                                 f'/usr/bin/gh api {option} repos/x/y/pulls/1',
                                 'gh api \\\n' + f' {option} repos/x/y/pulls/1'))
        for option in ('-f title=value', '-F title=value', '--field title=value', '--raw-field title=value',
                       '--input payload.json', '-ftitle=value', '-Ftitle=value', '--field=title=value',
                       '--raw-field=title=value', '--input=payload.json'):
            commands.extend((f'gh api {option} repos/x/y/pulls/1',
                             f'gh api repos/x/y/pulls/1 {option}'))
        commands.append('gh api -X GET --method POST repos/x/y/pulls/1')
        for command in commands:
            with self.subTest(command=command):
                result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                self.assertTrue(denied(result), command)

    def test_writer_nested_and_quoted_gh_writes_are_denied(self):
        commands = ('bash -c "gh api -X POST repos/o/r/issues"', "sh -c 'gh repo sync'",
                    'eval "gh api --method PATCH repos/o/r"', "'gh' api -X POST repos/o/r",
                    'g""h api -X DELETE repos/o/r', 'zsh -c "x=1; gh api -XPUT repos/o/r"')
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_alias_and_extension_mutations_are_denied(self):
        for command in ('gh alias set write api', 'gh alias import aliases.yml',
                        'gh extension install owner/tool', 'gh extension upgrade tool', 'gh extension exec tool'):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_extension_alias_forms_are_denied(self):
        for group in ('extension', 'extensions', 'ext', 'alias'):
            for action in ('remove', 'create', 'custom'):
                for suffix in ('', " '"):
                    command = f'gh {group} {action} tool{suffix}'
                    with self.subTest(command=command):
                        self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))
        for group, actions in (('extension', ('list', 'search', 'browse')),
                               ('extensions', ('list', 'search', 'browse')),
                               ('ext', ('list', 'search', 'browse')), ('alias', ('list',))):
            for action in actions:
                command = f'gh {group} {action}'
                with self.subTest(command=command):
                    self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_configuration_edits_are_denied(self):
        custom = self.repo / 'custom-gh'
        self.env['GH_CONFIG_DIR'] = str(custom)
        for root in (self.repo / '.config/gh', custom):
            for tool in ('Edit', 'Write', 'NotebookEdit'):
                key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
                target = str(root / 'hosts.yml')
                with self.subTest(tool=tool, target=target):
                    self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool,
                                                      'tool_input': {key: target}}, self.env)))
        for target in (self.repo / '.config/gh-other/hosts.yml', self.repo / 'custom-gh-other/hosts.yml'):
            self.assertFalse(denied(hook('pre', {**self.writer, 'tool_name': 'Write',
                                                'tool_input': {'file_path': str(target)}}, self.env)))

    def test_writer_gh_auth_and_config_writes_are_denied(self):
        for command in ('gh auth token', 'gh auth login --with-token', 'gh auth setup-git',
                        'gh config set editor vim', 'gh config clear-cache'):
            for suffix in ('', " '"):
                with self.subTest(command=command, suffix=suffix):
                    self.assertTrue(denied(hook('pre', {**self.writer,
                                                      'tool_input': {'command': command + suffix}}, self.env)))
        for command in ('gh auth status', 'gh config get git_protocol', 'gh config list'):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_non_read_commands_are_denied(self):
        commands = (
            'gh issue comment 1 -b x', 'gh issue create -t x -b y',
            'gh pr update-branch 12 --rebase', 'gh pr reopen 1', 'gh run rerun 1',
            'gh secret set X -b y', 'gh label delete x', 'gh repo archive -y', 'gh repo rename x',
            'gh gist create f --public', 'gh ext install o/t', 'gh extensions exec t',
            'gh --help=false api -X POST repos/o/r/issues -f title=t',
            'gh alias --clobber=true set w api', 'gh w -XPOST -ftitle=t repos/o/r/issues',
            'gh auth status --show-token', 'gh auth status -t', 'gh config get oauth_token -h github.com',
        )
        for command in commands:
            for suffix in ('', " '"):
                with self.subTest(command=command, suffix=suffix):
                    self.assertTrue(denied(hook('pre', {**self.writer,
                                                      'tool_input': {'command': command + suffix}}, self.env)))

    def test_writer_gh_shell_expansion_and_redirection_writes_are_denied(self):
        commands = (
            'echo a#b; gh api -X POST repos/o/r/issues -f title=t',
            'b=${ref#refs/heads/}; gh api -X POST repos/o/r/issues -f title=t',
            'gh api repos/$(gh repo view --json nameWithOwner -q .nameWithOwner)/issues -X POST -f title=t',
            'gh api repos/o/r/issues 2>&1 -X POST -f title=t',
            "F='-XPOST -ftitle=t'; gh api repos/o/r/issues $F",
            "$'gh' api -X POST repos/o/r/issues -f title=t",
            'gh${IFS}api${IFS}-XPOST${IFS}-ftitle=t${IFS}repos/o/r/issues',
            'echo -XPOST -ftitle=t | xargs gh api repos/o/r/issues',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_gh_value_expansion_and_early_flags_are_denied(self):
        commands = ("F='. -XPOST -ftitle=t'; gh api -q $F repos/o/r/issues",
                    'gh issue comment 1 -b "it\'s', 'gh pr -R view comment 1 -b x',
                    'gh --repo=o/r pr view 1', 'gh pr --repo o/r view 1',
                    'gh --help=false pr --help=false view 1')
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))
        for command in ("gh pr view 12 --json title -q '.title'",
                        "gh pr view 12 --json title -q '[{title: .title}]'",
                        'gh pr view 12 -R o/r --json title'):
            with self.subTest(command=command):
                self.assertEqual(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env), '')

    def test_writer_gh_read_allowlist_preserves_reads(self):
        commands = ["gh pr view 12 --json title -q '.title'", "gh api 'repos/o/r/pulls?state=open'",
                    'gh pr view 12 -R o/r --json title', 'gh --version', 'gh --help', 'gh version', 'gh help',
                    'gh search issues x']
        for group, verbs in (('pr', ('view', 'list', 'checks', 'diff', 'status')),
                             ('issue', ('view', 'list', 'status')), ('run', ('view', 'list', 'watch')),
                             ('repo', ('view',)), ('workflow', ('view', 'list'))):
            commands.extend(f'gh {group} {verb}' for verb in verbs)
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env), '')

    def test_writer_xdg_gh_configuration_edits_are_denied(self):
        self.env['XDG_CONFIG_HOME'] = str(self.repo / 'xdg')
        for tool in ('Edit', 'Write', 'NotebookEdit'):
            key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
            with self.subTest(tool=tool):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool,
                    'tool_input': {key: str(self.repo / 'xdg/gh/hosts.yml')}}, self.env)))

    def test_writer_relative_gh_configuration_targets_use_tool_cwd(self):
        self.env['GH_CONFIG_DIR'] = str(self.repo / 'cli')
        for tool in ('Edit', 'Write', 'NotebookEdit'):
            key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
            with self.subTest(tool=tool):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_name': tool, 'cwd': str(self.repo),
                    'tool_input': {key: 'cli/hosts.yml'}}, self.env)))

    def test_writer_relative_gh_configuration_targets_use_process_cwd(self):
        self.env['GH_CONFIG_DIR'] = str(self.repo / 'cli')
        for tool in ('Edit', 'Write', 'NotebookEdit'):
            key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
            payload = {**self.writer, 'tool_name': tool, 'tool_input': {key: 'cli/hosts.yml'}}
            with self.subTest(tool=tool):
                result = run([sys.executable, str(HOOK), 'pre'], payload, cwd=self.repo, env=self.env, check=True)
                self.assertTrue(denied(json.loads(result.stdout)) if result.stdout.strip() else False)

    def test_writer_preview_graphql_fields_are_denied(self):
        for command in ('gh api -X GET -p x graphql -f query=q',
                        'gh api -X GET --preview x graphql -F query=q',
                        'gh api -X GET repos/o/r graphql -f query=q'):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))
        command = 'gh api -X GET repos/o/r/pulls -f state=open'
        self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_deep_gh_commands_fail_closed(self):
        command = 'gh api repos/o/r'
        for _ in range(5):
            command = 'sh -c ' + shlex.quote(command)
        self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_quoted_heredoc_data_with_apostrophe_is_admitted(self):
        for body in ("don't run anything", "don't run gh api"):
            command = f"cat <<'EOF' > receipt.txt\n{body}\nEOF\n"
            with self.subTest(body=body):
                self.assertNotEqual(ultraship.cat_heredoc_data(command), command)
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def test_writer_graphql_fields_are_denied_with_rest_guidance(self):
        for option in ("-f query='query { viewer { login } }'", '-F owner=x', '--field owner=x',
                       '--raw-field=owner=x', '--input query.json'):
            for command in (f'gh api graphql {option}', f'gh api -X GET graphql {option}'):
                with self.subTest(command=command):
                    result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                    self.assertTrue(denied(result), command)
                    self.assertIn('writers cannot send GraphQL requests; use a REST GET with the query in the path',
                                  result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_split_gh_write_with_unclosed_braces_is_refused_fast(self):
        command = 'g' + '\\\n' + 'h issue close 1 ' + '{/' * 4500
        started = time.monotonic()
        result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
        elapsed = time.monotonic() - started
        self.assertTrue(denied(result))
        self.assertIn('writer GitHub read-only rule', result['hookSpecificOutput']['permissionDecisionReason'])
        self.assertLess(elapsed, 10)

    def test_writer_git_unclosed_braces_finish_fast(self):
        command = 'echo ' + '{/' * 4500
        started = time.monotonic()
        result = ultraship.writer_git_file_denial(command, str(self.repo))
        elapsed = time.monotonic() - started
        self.assertIsNone(result)
        self.assertLess(elapsed, 10)

    def test_writer_git_brace_slash_answers(self):
        self.assertEqual(ultraship.writer_git_file_denial('echo {a/b,c}', str(self.repo)),
                         'git control path brace slash rule')
        self.assertIsNone(ultraship.writer_git_file_denial('echo {a,b}/c', str(self.repo)))

    def writer_decision(self, command):
        """Run the hook in process for a writer and return its output."""
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()), \
                patch.dict(os.environ, {'HOME': str(self.repo), 'XDG_STATE_HOME': str(self.repo / 'state')}), \
                patch.object(ultraship, 'STATE', self.repo / 'state/ultraship'):
            try:
                ultraship.guarded_pre({'cwd': str(self.work), **self.writer, 'tool_input': {'command': command}})
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def assert_writer_denied(self, command, reason='Writers never push'):
        result = self.writer_decision(command)
        self.assertEqual(result.get('permissionDecision'), 'deny', (command, result))
        self.assertIn(reason, result['permissionDecisionReason'])

    def test_writer_github_write_shapes_are_denied(self):
        for command in WRITER_GITHUB_WRITES:
            with self.subTest(command=command):
                self.assertEqual(self.writer_decision(command).get('permissionDecision'), 'deny', command)

    def test_writer_pr_comments_and_body_edits_are_denied(self):
        pull = 'https://github.com/o/r/pull/7'
        body = self.work / 'reconciliation.md'
        body.write_text('Reconciled the review threads.\n')
        commands = [f'gh pr comment {pull} --body {text}' for text in (
            r"$'§9 summary for `example`\n\nThe sample text names GIT_CONFIG_COUNT and --config-env.'",
            "'Summary\nExample: gh pr view 7\nA literal \" mark'", '"Summary\nA literal \\" mark"')]
        commands.append(f'gh pr comment 7 --body-file {body}')
        commands.extend('gh pr edit 7 --body-file ' + path for path in (
            '.scratch/pr-body.md', "'.scratch/resolveReviewThread.md'", '.scratch/comments/123/replies.md'))
        commands.append('grep -nE "$(gh pr create --title x)" docs/notes.md | head -n 5')
        for command in commands:
            with self.subTest(command=command):
                self.assert_writer_denied(command)

    def test_writer_quoted_grep_pattern_is_data(self):
        for command in ('''cd /repo && grep -nE 'gh [^"]+' docs/notes.md | head -n 5''',
                        '''cd /repo && grep -nE 'gh [^"]+$' docs/notes.md | head -n 5'''):
            with self.subTest(command=command):
                self.assertIsNone(ultraship.writer_gh_denial_main(command))
                self.assertIsNone(ultraship.writer_gh_denial(command))
                self.assertEqual(self.writer_decision(command), {})
        nested_write = 'test "$(gh api -X POST repos/o/r/pulls/7/comments -f body=x)" = abc'
        self.assert_writer_denied('''cd /repo && grep -nE 'gh [^"]+' docs/notes.md | head -n 5 && ''' + nested_write,
                                  ' Rule: writer GitHub read-only rule')

    def test_writer_admits_literal_commit_abbreviation_override(self):
        command = ('git -C /abs/lane -c core.abbrev=40 commit --only '
                   '-m "fix(mcp): pull editable skill versions" -- src/example.py')
        self.assertEqual(self.writer_decision(command), {})
        for refused, rule in (
                ('git -C /abs/lane config --local core.abbrev 40', 'git stored config write rule'),
                ('git -C /abs/lane -c core.abbrev=40 status', 'git config value rule'),
                (command.replace('core.abbrev=40', 'core.editor=cat'), 'git config value rule'),
                (command.replace('core.abbrev=40', 'core.abbrev=12'), 'git config value rule'),
                (command + ' && git push origin HEAD', 'git remote writer rule (push)')):
            with self.subTest(command=refused):
                self.assert_writer_denied(refused, rule)


class WriterRowMergeTests(unittest.TestCase):
    conflict = 'tests/mutation/conflict.toml'
    pr_only = 'tests/mutation/pr-only.toml'
    inherited = 'tests/mutation/inherited.toml'
    kept = 'backend/api/tests/mutation/kept.toml'

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = home / 'repo'
        self.repo.mkdir()
        self.env = {**os.environ, 'HOME': str(home), 'XDG_STATE_HOME': str(home / 'state'),
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        for path in (self.conflict, self.kept):
            (self.repo / path).parent.mkdir(parents=True)
        self.commit_rows('base', self.conflict, self.inherited, self.kept)
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('branch', 'lane')
        self.git('rm', '--', self.inherited)
        self.commit_rows('main', self.conflict)
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('branch', 'other')  # Even a branch at the same commit is not a named source.
        self.git('switch', 'lane')
        self.commit_rows('lane', self.conflict, self.pr_only, self.inherited)

    def git(self, *args, check=True):
        return run(['git', *args], cwd=self.repo, env=self.env, check=check)

    def commit_rows(self, value, *paths):
        for path in paths:
            (self.repo / path).write_text(f'name = "{value}"\n')
        self.git('add', '--', *paths)
        self.git('commit', '-m', value)

    def merge(self, ref='origin/main'):
        result = self.git('merge', '--no-edit', ref, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(self.git('ls-files', '-u', '--', self.conflict).stdout)

    def pre(self, args):
        return hook('pre', {'cwd': str(self.repo), 'agent_type': 'ship:writer--sol', 'agent_id': 'w1',
                            'tool_name': 'Bash', 'tool_input': {'command': f'git {args}'}}, self.env)

    def test_writer_can_resolve_a_conflict_to_main(self):
        self.merge()
        self.assertFalse(denied(self.pre(f'checkout origin/main -- {self.conflict}')))
        self.assertFalse(denied(self.pre(f'-C {self.repo} checkout origin/main -- {self.conflict}')))

    def test_writer_cannot_restore_a_base_blob_that_drops_a_main_row(self):
        self.git('switch', 'main')
        with (self.repo / self.conflict).open('a') as handle:
            handle.write('\n[[rows]]\nid = "main-added"\n')
        self.git('add', '--', self.conflict)
        self.git('commit', '-m', 'add synthetic main row')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('switch', 'lane')
        self.merge()
        self.assertTrue(denied(self.pre(f'checkout {self.base} -- {self.conflict}')))

    def test_writer_can_remove_a_pr_added_file_absent_on_main(self):
        self.merge()
        self.assertFalse(denied(self.pre(f'rm {self.pr_only}')))
        self.assertFalse(denied(self.pre(f'rm -- {self.pr_only}')))

    def test_writer_cannot_remove_rows_if_the_index_omits_a_protected_main_path(self):
        renamed = 'backend/api/tests/mutation/renamed.toml'
        self.git('mv', '--', self.kept, renamed)
        self.git('commit', '-m', 'rename protected fixture')
        self.merge()

        self.git('config', 'diff.renames', 'true')
        self.assertIn(f'R100\t{self.kept}\t{renamed}',
                      self.git('diff', '--cached', '--name-status', 'origin/main').stdout)
        for path in (renamed, self.pr_only):
            with self.subTest(path=path):
                self.assertTrue(denied(self.pre(f'rm -- {path}')))

        self.git('checkout', 'origin/main', '--', self.kept)
        self.assertFalse(denied(self.pre(f'rm -- {self.pr_only}')))

    def test_writer_cannot_resolve_rows_with_replacement_refs(self):
        self.merge()
        self.git('replace', self.base, 'HEAD')
        for args in (f'checkout origin/main -- {self.conflict}', f'rm -- {self.pr_only}'):
            with self.subTest(args=args):
                self.assertTrue(denied(self.pre(args)))

    def test_writer_stops_when_origin_main_advances_during_the_merge(self):
        self.merge()
        advanced = self.git('commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'advance main')
        self.git('update-ref', 'refs/remotes/origin/main', advanced.stdout.strip())
        for args in (f'-C {self.repo} checkout origin/main -- {self.conflict}', f'rm -- {self.pr_only}'):
            with self.subTest(args=args):
                result = self.pre(args)
                self.assertTrue(denied(result))
                self.assertIn('MERGE_HEAD differs from origin/main',
                              result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_cannot_resolve_rows_with_multiple_merge_heads(self):
        self.merge()
        merge_head = self.git('rev-parse', '--git-path', 'MERGE_HEAD').stdout.strip()
        with (self.repo / merge_head).open('a') as handle:
            handle.write(self.base + '\n')
        self.assertTrue(denied(self.pre(f'checkout origin/main -- {self.conflict}')))
        self.assertTrue(denied(self.pre(f'rm -- {self.pr_only}')))

    def test_writer_cannot_check_out_another_branch_or_an_unconflicted_file(self):
        self.merge()
        for args in (f'checkout other -- {self.conflict}', f'checkout {self.base} -- {self.pr_only}',
                     f'checkout origin/main -- {self.conflict} {self.pr_only}'):
            with self.subTest(args=args):
                self.assertTrue(denied(self.pre(args)))

    def test_writer_cannot_remove_a_file_in_main_or_the_merge_base(self):
        self.merge()
        for path in (self.conflict, self.inherited):
            with self.subTest(path=path):
                self.assertTrue(denied(self.pre(f'rm -- {path}')))

    def test_writer_cannot_resolve_rows_without_a_merge(self):
        for args in (f'checkout origin/main -- {self.conflict}', f'checkout {self.base} -- {self.conflict}',
                     f'rm -- {self.pr_only}'):
            with self.subTest(args=args):
                self.assertTrue(denied(self.pre(args)))

    def test_writer_cannot_resolve_rows_in_a_merge_with_a_different_commit(self):
        self.git('switch', 'other')
        self.commit_rows('other', self.conflict)
        self.git('switch', 'lane')
        self.merge('other')
        self.assertTrue(denied(self.pre(f'checkout origin/main -- {self.conflict}')))
        self.assertTrue(denied(self.pre(f'rm -- {self.pr_only}')))


if __name__ == '__main__':
    unittest.main()

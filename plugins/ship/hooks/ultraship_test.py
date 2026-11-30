#!/usr/bin/env python3
"""Self-check for hooks/ultraship.py and skills/ship/scripts/ledger.py. Run with a workspace-local TMPDIR."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import time
import os
import pwd
import re
import subprocess
import tempfile
import uuid
import unittest
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import patch
import shlex
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parent / 'ultraship.py'
LEDGER = HOOK.parents[1] / 'skills/ship/scripts/ledger.py'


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

with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=HOOK.parents[3]) as symlink_tmp:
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

    repo = Path(tmp, 'repo')
    repo.mkdir()
    git = lambda *a: subprocess.run(['git', '-C', str(repo), *a], check=True, capture_output=True)
    git('init', '-q', '-b', 'feat/x')
    git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init')
    head = git('rev-parse', 'HEAD').stdout.decode().strip()
    ledger = lambda *a: run([sys.executable, str(LEDGER), *a], cwd=repo)

    assert 'ship/ledger/feat__x.tsv' in ledger('path').stdout
    session = {'session_id': 's1', 'cwd': str(repo)}
    owed = Path(tmp, 'ultraship/owed/s1.tsv')
    hook('subagent-stop', {**session, 'agent_type': 'ship:reviewer--sol'}, env)
    assert not owed.exists() or owed.read_text() == ''
    assert hook('stop', session, env) == ''

    result = {'id': 'no-run', 'ledger': ledger('path').stdout.strip(), 'run': None}
    owed.parent.mkdir(parents=True, exist_ok=True)
    owed.write_text(f'{int(time.time())}\tship:reviewer--sol\t{repo}\t{json.dumps(result)}\n')
    assert hook('stop', session, env) == ''
    assert owed.read_text() == ''

    assert ledger('append', 'slices', 'a', 'sha', 'pass').returncode != 0
    assert ledger('run-start', 'light', 'run-1', '/b/board.md').returncode == 0
    assert ledger('run-start', 'light', 'run-2').returncode != 0
    assert ledger('gaps').returncode == 1
    assert 'refusing' in ledger('run-end').stderr

    assert 'Open ship run: run-1' in hook('compact', session, env)
    provenance = {'agent_id': 'reviewer-terminal-1',
                  'agent_transcript_path': str(Path(tmp, 'unopened-transcript.jsonl'))}
    hook('subagent-stop', {**session, 'agent_type': 'ship:reviewer--sol', **provenance}, env)
    result = json.loads(owed.read_text().split('\t')[3])
    assert {key: result.get(key) for key in provenance} == provenance
    assert uuid.UUID(result['id']).version == 4 and result['id'] != provenance['agent_id']
    assert result['run'] is not None and result['ledger'] == ledger('path').stdout.strip()
    assert set(result) == {'id', 'v', 'ledger', 'run', 'stopped_at_ns', *provenance}
    assert result['stopped_at_ns'] // 1_000_000_000 == int(owed.read_text().split('\t')[0])
    assert not Path(provenance['agent_transcript_path']).exists()
    hook('subagent-stop', {**session, 'agent_type': 'ship:writer--sol'}, env)
    blocked = hook('stop', session, env)
    assert blocked['decision'] == 'block' and 'reviewer--sol' in blocked['reason']
    assert 'ship:reviewer--sol@reviewer-terminal-1' in blocked['reason']
    assert hook('stop', session, env) == ''
    assert ledger('append', 'deep-review', 'ship:reviewer--sol@reviewer-terminal-1', head, 'pass').returncode == 0
    assert hook('stop', session, env) == ''

    metadata_cases = [({}, {}), *[({key: value}, {key: value}) for key, value in provenance.items()]]
    metadata_cases.extend(({'agent_id': value, 'agent_transcript_path': value}, {})
                          for value in (None, '', ' \t\n', 7, False, [], {}))
    for metadata, expected in metadata_cases:
        hook('subagent-stop', {**session, 'agent_type': 'ship:reviewer--sol', **metadata}, env)
        result = json.loads(owed.read_text().split('\t')[3])
        assert {key: result[key] for key in provenance if key in result} == expected, metadata
        assert set(result) == {'id', 'v', 'ledger', 'run', 'stopped_at_ns', *expected}, metadata
        assert result['run'] is not None
        assert hook('stop', session, env)['decision'] == 'block'
        named = 'ship:reviewer--sol' + (f"@{expected['agent_id']}" if 'agent_id' in expected else '')
        assert ledger('append', 'deep-review', named, head, 'pass').returncode == 0
        assert hook('stop', session, env) == ''

    hook('subagent-stop', {**session, 'agent_type': 'ship:reviewer--opus'}, env)
    for step in ['slices', 'simplify', 'deep-review', 'fix-read', 'pr', 'babysit', 'gate']:
        assert ledger('append', step, 'ship:reviewer--opus', head, 'pass').returncode == 0
    assert hook('stop', session, env) == ''
    assert ledger('gaps').returncode == 0
    assert ledger('run-end').returncode == 0
    assert 'no open run' in ledger('status').stdout
    assert 'Open ship run' not in hook('compact', session, env)
    hook('subagent-stop', {**session, 'agent_type': 'ship:reviewer--sol'}, env)
    assert owed.read_text() == ''
    assert hook('stop', session, env) == ''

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
                    self.assertIn('Keep the work pending.', retry)
                    self.assertIn('Retry only after you meet the rule above.', retry)
                    self.assertIn('report the blocked step, the rule, and the next permitted action', retry)


class CompoundReadHookTests(unittest.TestCase):
    search = ('''ls /workspace/reports; grep -rl "sample notices" /workspace/reports --include="*.py" '''
              '''2>/dev/null | grep -v "/tests/" | awk -F/ '{print $7"/"$8"/"$9" :: "$NF}' | sort -u | tail -15''')
    metadata = 'gh pr view 235 --repo sample/project --json number,headRefOid,mergeStateStatus'
    thread_guard = 'Ship replies to and resolves review threads only through'

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = home / 'state'
        self.cwd = home / 'repo'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': str(home), 'XDG_STATE_HOME': str(self.state)}))
        self.enterContext(patch.object(pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(home))))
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

    def test_compound_metadata_keeps_thread_guards(self):
        write = 'gh api repos/sample/project/pulls/235/comments -X POST -f body=sample'
        self.assert_refused(f'git diff -- . && {write}', 'gh api write outside the helper')
        self.assert_refused(f'sh -c {shlex.quote(self.metadata)}', 'shell runner names gh')
        self.assert_refused('git diff -- . && gh "$subcommand"', self.thread_guard)

    def test_compound_search_field_separator(self):
        for command in (self.search, self.search.replace('awk -F/', 'awk -F:')):
            with self.subTest(command=command):
                self.assertEqual(self.pre(command), {})


class WriterNodeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.home / 'repo'
        self.cwd.mkdir()
        self.state = self.home / 'state'
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.state),
                                                   'CLAUDE_CONFIG_DIR': str(self.cwd / '.claude')}))
        self.enterContext(patch.object(pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home))))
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

    def assert_denied(self, command, reason, caller='ship:writer--sol'):
        decision = self.pre(command, caller)
        self.assertEqual(decision.get('permissionDecision'), 'deny', decision)
        self.assertIn(reason, decision['permissionDecisionReason'])

    def test_node_script_parent_traversal_stays_denied(self):
        self.assert_denied('node --check ../lanes/synthetic/.github/scripts/dashboard.test.mjs',
                           'inline interpreter code rule')
        self.assert_denied('node --unknown-option example.mjs', 'inline interpreter code rule')


class AccountGrantTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(temporary).resolve() / 'custom-state'
        self.cwd = Path(temporary).resolve() / 'repo'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': temporary, 'XDG_STATE_HOME': str(self.state)}))
        self.enterContext(patch.object(ultraship, 'STATE', self.state / 'ultraship'))
        self.enterContext(patch.object(pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=temporary)))
        self.ledger = ultraship.load_ledger()
        self.enterContext(patch.object(ultraship, 'load_ledger', return_value=self.ledger))

    def assert_custody_denial(self, event, reason):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
            ultraship.guarded_pre({'cwd': str(self.cwd), **event})
        self.assertEqual(exit.exception.code, 0)
        result = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertEqual(result['permissionDecisionReason'].split('\n', 1)[0], reason)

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

    def prepare_owed(self, event):
        pending = ultraship.owed_file(event)
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.touch(exist_ok=True)
        return pending

    def consume(self, words):
        with self.ledger.consume_grant(words[1], words[2:]):
            pass

    def own_account_event(self):
        os.environ.pop('XDG_STATE_HOME', None)
        state = Path(os.environ['HOME']) / '.local/state/ultraship'
        self.enterContext(patch.object(ultraship, 'STATE', state))
        self.prepare_owed({'session_id': 'session-context'})
        self.account_words = ['python3', str(LEDGER), 'account', str(state / 'owed/session-context.tsv'),
                              '12345678-1234-1234-1234-123456789abc', 'slice-review',
                              'ship:reviewer--sol@reviewer-a', 'abcdef1', 'pass', 'reviewed context, [P2] nit']
        return {'session_id': 'session-context', 'agent_type': '', 'tool_name': 'Bash',
                'tool_input': {'command': shlex.join(self.account_words)}}

    def test_own_account_call_allows_main_and_driver(self):
        event = self.own_account_event()
        for caller in ('', 'ship:driver', 'driver', 'ship:driver--sol'):
            for ledger in (str(LEDGER), '"' + str(LEDGER) + '"'):
                command = shlex.join(self.account_words).replace(str(LEDGER), ledger, 1)
                with self.subTest(caller=caller, ledger=ledger):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        self.assertIsNone(ultraship.guarded_pre(
                            {'cwd': str(self.cwd), **event, 'agent_type': caller,
                             'tool_input': {'command': command}}))
                    self.assertEqual(output.getvalue(), '')
                    self.consume(shlex.split(command))

        for evidence in ('"reviewed context, [P2] nit"', r"'Reviewer'\''s [P2] context'"):
            command = shlex.join(self.account_words[:-1]) + ' ' + evidence
            with self.subTest(evidence=evidence):
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(io.StringIO()):
                    self.assertIsNone(ultraship.guarded_pre(
                        {'cwd': str(self.cwd), **event, 'tool_input': {'command': command}}))
                self.assertEqual(output.getvalue(), '')
                self.consume(shlex.split(command))

    def test_own_account_call_allows_literal_hook_name_in_evidence(self):
        event = self.own_account_event()
        words = [*self.account_words[:-1], "Reviewer's finding in ultraship.py: $HOME/hooks/*"]
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        self.consume(words)

    def test_missing_owed_file_has_no_stop_block(self):
        event = self.own_account_event()
        pending = Path(self.account_words[3])
        pending.unlink()
        with redirect_stdout(io.StringIO()) as output:
            ultraship.stop(event)
        self.assertEqual(output.getvalue(), '')
        pending.touch()
        with patch.object(Path, 'open', side_effect=FileNotFoundError), redirect_stdout(io.StringIO()) as output:
            ultraship.stop(event)
        self.assertEqual(output.getvalue(), '')

    def test_account_auto_reissues_an_exact_grant_for_a_replaced_owed_inode(self):
        event = self.own_account_event()
        words = [*self.account_words[:2], 'account-auto', self.account_words[3]]
        command = shlex.join(words)
        self.assert_account_command_allowed(command, session_id=event['session_id'])
        pending = Path(words[3])
        pending.rename(pending.with_suffix('.retained'))
        pending.touch()
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(words)
        self.assert_account_command_allowed(command, session_id=event['session_id'])
        self.consume(words)

    def test_account_auto_names_each_grant_issuance_failure(self):
        event = self.own_account_event()
        words = [*self.account_words[:2], 'account-auto', self.account_words[3]]
        event['tool_input']['command'] = shlex.join(words)
        pending = Path(words[3])
        for target, field, effect, reason in (
            (ultraship, 'load_ledger', ImportError, 'The ship hook could not load its ledger. Check the loaded Ship installation.'),
            (self.ledger, '__file__', None, 'The accounting command does not match the loaded ledger or session. Copy the exact Stop command.'),
            (self.ledger, 'evidence_root', PermissionError, 'The accounting state directory is unavailable or unsafe. Ask the driver to check its custody.'),
            (self.ledger, 'owed_status', FileNotFoundError, 'This session has no owed file. There is nothing to account.'),
            (self.ledger, 'owed_status', ValueError, 'The owed file is unavailable or unsafe. Ask the driver to check its custody.'),
            (self.ledger.pwd, 'getpwuid', KeyError, 'The accounting grant directory is unavailable or unsafe. Ask the driver to check its custody.'),
            (self.ledger, 'read_grant', ValueError, 'The retained accounting grant is unreadable or unsafe. Ask the driver to check its custody.'),
            (self.ledger, 'publish_at', OSError, 'The ship hook could not save the accounting grant. Ask the driver to check storage access.'),
        ):
            with self.subTest(reason=reason):
                change = (patch.object(target, field, side_effect=effect) if effect
                          else patch.object(target, field, str(self.cwd / 'different-ledger.py')))
                if effect is None:
                    Path(self.cwd / 'different-ledger.py').touch()
                with change:
                    self.assert_custody_denial(event, reason)
        pending.unlink()
        for _ in range(2):
            self.assert_custody_denial(event, 'This session has no owed file. There is nothing to account.')
        with patch.object(ultraship, 'STATE', self.state / 'ultraship'):
            missing = [*words[:3], str(ultraship.owed_file(event))]
            self.assert_custody_denial({**event, 'tool_input': {'command': shlex.join(missing)}},
                                     'This session has no owed file. There is nothing to account.')
        self.prepare_owed(event)
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        self.consume(words)

    def test_account_auto_names_a_conflicting_live_grant(self):
        event = self.own_account_event()
        words = [*self.account_words[:2], 'account-auto', self.account_words[3]]
        event['tool_input']['command'] = shlex.join(words)
        with patch.object(self.ledger.time, 'time_ns', return_value=10_000_000_000) as clock:
            self.assert_account_command_allowed(shlex.join(self.account_words), session_id=event['session_id'])
            clock.return_value += 10_000_000_000
            for _ in range(2):
                self.assert_custody_denial(event, 'A different accounting grant expires in 890 seconds. '
                                         'Wait for it to expire or finish its command.')
            self.consume(self.account_words)
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            self.consume(words)

    def test_account_auto_reuses_only_the_same_sessions_exact_grant(self):
        event = self.own_account_event()
        event['session_id'] = 'session/context'
        pending = self.prepare_owed(event)
        words = [*self.account_words[:2], 'account-auto', str(pending)]
        command = shlex.join(words)
        event['tool_input']['command'] = command
        with patch.object(self.ledger.time, 'time_ns', return_value=10_000_000_000) as clock:
            self.assert_account_command_allowed(command, session_id=event['session_id'])
            record, = self.ledger.grant_store().iterdir()
            original = record.read_bytes()
            clock.return_value += 30_000_000_000
            self.assert_account_command_allowed(command, session_id=event['session_id'])
            # Slash and underscore can sanitize to the same filename.
            self.assert_custody_denial({**event, 'session_id': 'session_context'},
                                     'A different accounting grant expires in 870 seconds. '
                                     'Wait for it to expire or finish its command.')
            self.assertEqual(record.read_bytes(), original)
            clock.return_value = 9_000_000_000
            self.assert_custody_denial(event, 'The accounting grant has a future issue time. Ask the driver to check the clock.')
            clock.return_value = 40_000_000_000
            self.consume(words)

    def test_grant_issuance_failure_removes_temporary_record(self):
        event = self.own_account_event()
        with patch.object(self.ledger.os, 'fsync', side_effect=OSError):
            self.assert_custody_denial(event, 'The ship hook could not save the accounting grant. '
                                     'Ask the driver to check storage access.')
        self.assertFalse(any(self.ledger.grant_store().iterdir()))
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(self.account_words)

    def test_grant_refuses_mismatch_expiry_replay_and_failed_consume(self):
        event = self.own_account_event()
        words = self.account_words
        with patch.object(self.ledger.time, 'time_ns', return_value=10_000_000_000) as clock:
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
                self.consume([*words[:-1], 'different evidence'])
            with patch.object(self.ledger.os, 'unlink', side_effect=PermissionError):
                with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
                    self.consume(words)
            clock.return_value += 899_999_999_999
            self.consume(words)
            with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
                self.consume(words)
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            clock.return_value += 900_000_000_000
            with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
                self.consume(words)
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            self.consume(words)

    def test_grant_refuses_replacement_and_second_claimant(self):
        event = self.own_account_event()
        words = self.account_words
        refusal = 'A different accounting grant expires in 1 second. Wait for it to expire or finish its command.'
        with patch.object(self.ledger.time, 'time_ns', return_value=10_000_000_000) as clock:
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            record, = self.ledger.grant_store().iterdir()
            issued = record.read_bytes()
            clock.return_value += 899_999_999_999
            self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
            self.assertEqual(record.read_bytes(), issued)
            self.assert_custody_denial({**event, 'tool_input': {'command': shlex.join(
                [*words[:-1], 'different evidence'])}}, refusal)
            barrier = Barrier(2, timeout=5)
            outcomes = []

            def claim():
                barrier.wait()
                try:
                    self.consume(words)
                    outcomes.append('consumed')
                except ValueError:
                    outcomes.append('refused')

            claimants = [Thread(target=claim) for _ in range(2)]
            for claimant in claimants:
                claimant.start()
            for claimant in claimants:
                claimant.join()
            self.assertEqual(sorted(outcomes), ['consumed', 'refused'])
            with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
                self.consume(words)

    def test_grant_refuses_malformed_and_linked_records(self):
        event = self.own_account_event()
        words = self.account_words
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        record, = self.ledger.grant_store().iterdir()
        retained = record.with_suffix('.retained')
        os.link(record, retained)
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(words)
        record.unlink()
        record.symlink_to(retained)
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(words)
        record.unlink()
        retained.rename(record)
        record.write_bytes(b'{broken')
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(words)

    def test_grant_refuses_a_symlinked_store_component(self):
        event = self.own_account_event()
        words = self.account_words
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        store = self.ledger.grant_store()
        retained = store.rename(store.with_name('retained'))
        store.symlink_to(retained, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(words)
        self.assert_custody_denial(event, 'The accounting grant directory is unavailable or unsafe. Ask the driver to check its custody.')

    def test_denied_hook_emits_no_grant(self):
        event = self.own_account_event()
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
            self.assert_custody_denial(event, ultraship.PRE_FAILED)
        with self.assertRaisesRegex(ValueError, 'requires a fresh grant'):
            self.consume(self.account_words)

    def test_stop_account_diagnostic_admits_quoted_paths(self):
        event = self.own_account_event()
        home = Path(os.environ['HOME']) / 'home with text'
        state = home / '.local/state/ultraship'
        script = self.cwd / 'plugin with space/ledger.py'
        script.parent.mkdir()
        script.touch()
        with patch.dict(os.environ, {'HOME': str(home)}), \
                patch.object(ultraship, 'STATE', state), \
                patch.object(ultraship, 'ledger_script', return_value=script), \
                patch.object(self.ledger, '__file__', str(script)), \
                patch.object(ultraship, 'account', side_effect=ValueError('synthetic missing review')):
            pending = self.prepare_owed(event)
            pending.write_text('100\tship:reviewer--sol\t' + str(self.cwd) + '\t' +
                               json.dumps({'id': self.account_words[4], 'v': 2}) + '\n')
            output = io.StringIO()
            with redirect_stdout(output):
                ultraship.stop(event)
            diagnostic = json.loads(output.getvalue())
            self.assertEqual(diagnostic['decision'], 'block')
            commands = re.findall(r'`([^`]* account [^`]*)`', diagnostic['reason'])
            self.assertEqual(len(commands), 1)
            command = commands[0]
            for placeholder, value in zip(('<result-id>', '<step>', '<agent>', '<sha>', '<verdict>', '<evidence>'),
                                          self.account_words[4:]):
                command = command.replace(placeholder, value)
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                self.assertIsNone(ultraship.guarded_pre(
                    {'cwd': str(self.cwd), **event, 'tool_input': {'command': command}}))
            self.assertEqual(output.getvalue(), '')

            self.consume(shlex.split(command))
            self.assertNotIn(' account-auto ', diagnostic['reason'])
            auto = shlex.join(['python3', str(script), 'account-auto', str(pending)])
            for caller in ('', 'ship:driver--sol'):
                with self.subTest(caller=caller):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        ultraship.guarded_pre({'cwd': str(self.cwd), **event, 'agent_type': caller,
                                               'tool_input': {'command': auto}})
                    self.assertEqual(output.getvalue(), '')
                    self.consume(shlex.split(auto))

    def test_stop_account_auto_line_passes(self):
        event = self.own_account_event()
        event['session_id'] = '67a62f05-978d-412a-97db-3073378bcd29'
        line = shlex.join(['python3', str(ultraship.ledger_script()), 'account-auto', str(self.prepare_owed(event))])
        for caller in ('', 'ship:driver', 'ship:driver--sol'):
            with self.subTest(caller=caller):
                self.assert_account_command_allowed(line, caller=caller, session_id=event['session_id'])
                self.consume(shlex.split(line))

    def test_fail_unparsed_own_driver_call_passes(self):
        event = self.own_account_event()
        driver = {**event, 'agent_type': 'ship:driver--sol'}
        prefix = [*self.account_words[:2], 'account-auto']
        owed = str(ultraship.owed_file(driver))
        words = [*prefix, '--fail-unparsed', owed]
        command = shlex.join(words)
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            self.assertIsNone(ultraship.guarded_pre(
                {'cwd': str(self.cwd), **driver, 'tool_input': {'command': command}}))
        self.assertEqual(output.getvalue(), '')

    def test_correct_binding_own_command_passes(self):
        event = {'session_id': 's1', 'tool_name': 'Bash'}
        self.enterContext(patch.object(ultraship, 'STATE', self.state / 'ultraship'))
        words = ['python3', str(LEDGER), 'correct-binding', str(self.prepare_owed(event)),
                 '12345678-1234-1234-1234-123456789abc', '12', 'review row']
        command = shlex.join(words)
        self.assert_account_command_allowed(command, session_id=event['session_id'])
        self.consume(words)

    def assert_account_command_allowed(self, command, caller='ship:driver--sol', **event):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            try:
                ultraship.guarded_pre({'cwd': str(self.cwd), **event, 'agent_type': caller,
                                       'tool_name': 'Bash', 'tool_input': {'command': command}})
            except SystemExit:
                self.fail(output.getvalue())
        self.assertEqual(output.getvalue(), '')

    def test_own_account_call_admits_its_void_result(self):
        event = self.own_account_event()
        words = [*self.account_words[:2], 'account-void', *self.account_words[3:5]]
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        self.consume(words)

    def test_own_account_call_admits_patch_accounting_with_an_absolute_patch(self):
        event = self.own_account_event()
        words = ['python3', str(LEDGER), 'account-patch', self.account_words[3], self.account_words[4],
                 str(self.cwd / 'frozen.patch')]
        self.assert_account_command_allowed(shlex.join(words), session_id=event['session_id'])
        self.consume(words)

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
        for caller in ('', 'general-purpose'):
            for command in ('ls ~/.local/state/ultraship/owed/', 'wc -l ~/.local/state/ultraship/owed/session-1.tsv'):
                with self.subTest(caller=caller, command=command):
                    self.assert_account_command_allowed(command, caller=caller)

    def test_bash_ordinary_paths_allow_every_caller(self):
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for command in ('PATH="/home/miguel/.local/share/uv-0.12/bin:$PATH" make openapi api-types preview-mask-sql',
                            'PATH="${HOME}/.local/bin:${PATH}" make -r test',
                            'ls ' + str(self.state / 'ultraship/owed/x.tsv'),
                            'ls ' + os.environ['HOME'], 'ls /'):
                with self.subTest(caller=caller, command=command):
                    output = io.StringIO()
                    with redirect_stdout(output), redirect_stderr(io.StringIO()):
                        self.assertIsNone(ultraship.guarded_pre({'cwd': str(self.cwd), 'agent_type': caller,
                                                              'tool_name': 'Bash',
                                                              'tool_input': {'command': command}}))
                    self.assertEqual(output.getvalue(), '')

    def test_ordinary_calls_allow_every_caller(self):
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

    def test_normal_pre_allows_make_api_test(self):
        self.assert_account_command_allowed('make api-test', caller='ship:writer--sol')

    def test_pre_error_denies_malformed_tool_names(self):
        for tool in (None, 1, ['Read'], {'name': 'Read'}):
            with self.subTest(tool=tool), patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')):
                self.assert_custody_denial(
                    {'tool_name': tool, 'tool_input': {}},
                    'The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
                    'Report the blocked scope to the driver.')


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
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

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
                self.assertFalse(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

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
        self.env.update(HOME=str(self.repo), XDG_STATE_HOME=str(self.repo),
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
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


class ReviewThreadReadTests(unittest.TestCase):
    def test_literal_graphql_reads_with_pagination_and_variables(self):
        # These shell commands are classifier inputs only.
        watcher = HOOK.parents[1] / 'skills/babysit/scripts/threads.sh'
        query = next(line.removeprefix('query=') for line in watcher.read_text().splitlines()
                     if line.startswith('query='))
        watcher_read = ("gh api graphql --paginate -F owner=example-org -F name=example-repo -F pr=456 "
                        f"-f query={query} --jq '.data.repository.pullRequest.reviewThreads.nodes[]'")
        reads = (
            'gh pr view https://github.com/example-org/example-repo/pull/123 '
            "--json headRefOid,statusCheckRollup,body --jq '{head:.headRefOid,body,checks:[.statusCheckRollup[]"
            '|select((.conclusion == "FAILURE") or (.name|test("[Ii]ntegration|Merge Queue|create-preview")))'
            "|{name,status,conclusion,detailsUrl}]}'; gh api graphql --paginate -f query='query($endCursor:String)"
            '{ repository(owner:"example-org",name:"example-repo"){ pullRequest(number:123)'
            '{ reviewThreads(first:50,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{id isResolved '
            "isOutdated path line comments(first:15){nodes{id databaseId body url author{login}}}}}}}}' "
            "--jq '.data.repository.pullRequest.reviewThreads.nodes[] | select(.isResolved|not)'",
            "gh api graphql --paginate -f query='query($endCursor:String)"
            '{repository(owner:"example-org",name:"example-repo"){pullRequest(number:456){headRefOid '
            'reviewThreads(first:100,after:$endCursor){pageInfo{hasNextPage endCursor} nodes{id isResolved '
            "isOutdated path comments(last:3){nodes{body url databaseId author{login}}}}}}}}' "
            "--jq '.data.repository.pullRequest | {headRefOid,total:(.reviewThreads.nodes|length),"
            "unresolved:[.reviewThreads.nodes[] | select(.isResolved|not)]}'",
            watcher_read,
        )
        self.assertIn('after:$endCursor', query)
        for command in reads:
            with self.subTest(command=command):
                self.assertIsNone(ultraship.review_thread_denial(command))
        for command in (
            watcher_read + ' -F owner=another-org',
            watcher_read + ' -F undeclared=x',
            watcher_read.replace(',$endCursor:String', ''),
            watcher_read.replace('pageInfo{hasNextPage endCursor}', ''),
            watcher_read.replace('pageInfo{hasNextPage endCursor}', 'pageInfo{hasNextPage}'),
            watcher_read.replace('pageInfo{hasNextPage endCursor}nodes{id',
                                 'nodes{id pageInfo{hasNextPage endCursor}'),
            watcher_read.replace('-f query=', '-f= query='),
        ):
            with self.subTest(command=command):
                self.assertEqual(ultraship.review_thread_denial(command), 'gh api write outside the helper')

    def test_paginated_graphql_read_refuses_two_cursor_bound_connections(self):
        threads = 'reviewThreads(first:20,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{id}}'
        command = ("gh api graphql --paginate -f query='query($endCursor:String)"
                   '{repository(owner:"example-org",name:"example-repo"){'
                   f'firstPr:pullRequest(number:1){{{threads}}}'
                   f'secondPr:pullRequest(number:2){{{threads}}}'
                   "}}'")
        self.assertEqual(ultraship.review_thread_denial(command), 'gh api write outside the helper')

    def test_paginated_graphql_read_refuses_connection_under_pull_request_list(self):
        command = ("gh api graphql --paginate -f query='query($endCursor:String)"
                   '{repository(owner:"example-org",name:"example-repo"){pullRequests(first:2){nodes{'
                   'reviewThreads(first:20,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{id}}'
                   "}}}}'")
        self.assertEqual(ultraship.review_thread_denial(command), 'gh api write outside the helper')

    def test_paginated_graphql_read_requires_one_page_info_response_key(self):
        query = ("gh api graphql --paginate -f query='query($endCursor:String)"
                 '{repository(owner:"example-org",name:"example-repo"){pullRequest(number:456){'
                 'reviewThreads(first:20,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{id}}'
                 'comments(first:5){%s}'
                 "}}}'")
        denied = 'gh api write outside the helper'
        for sibling, reason in (
            ('pageInfo{hasNextPage endCursor}', denied),
            ('pageInfo:nodes{id}', denied),
            ('metadata:pageInfo{hasNextPage endCursor}', None),
        ):
            with self.subTest(sibling=sibling):
                self.assertEqual(ultraship.review_thread_denial(query % sibling), reason)

    def test_graphql_read_exception_excludes_writes_and_unproven_fields(self):
        query = ("-f query='query($owner:String!,$endCursor:String)"
                 '{repository(owner:$owner,name:"example-repo"){pullRequest(number:456)'
                 '{reviewThreads(first:20,after:$endCursor){pageInfo{hasNextPage endCursor}nodes{id}}}}}\'')
        owner = '-F owner=example-org'
        read = f'gh api graphql --paginate {query} {owner}'
        self.assertIsNone(ultraship.review_thread_denial(read))
        write = 'gh api write outside the helper'
        for command, reason in (
            ("gh api graphql --paginate -f query='mutation { example { id } }'", write),
            ('gh api repos/o/r/issues -X POST -f title=example', write),
            (f'{read} {query}', write),
            (read.replace(owner, '-F owner=@example.txt'), write),
            (read.replace(owner, '-F owner="{owner}"'), write),
            (read.replace(owner, '-F owner="$OWNER"'), write),
            (f'{read} -X PATCH', write),
            (read.replace('api graphql', 'api graphql/'), write),
            (read.replace('-f query=', '-f= query='), write),
            (f'{read} --input example.json', 'opaque GraphQL query'),
            ('gh api graphql --paginate -f query="$QUERY"', 'opaque GraphQL query'),
        ):
            with self.subTest(command=command):
                self.assertEqual(ultraship.review_thread_denial(command), reason)


if __name__ == '__main__':
    unittest.main()

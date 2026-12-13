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
import shutil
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
REAL_MERGE_VERSION_DENIAL = ultraship.merge_version_denial


def setUpModule():
    # A direct merge reads plugin versions from GitHub; the version tests call the real check with a stubbed process.
    patcher = patch.object(ultraship, 'merge_version_denial', return_value=None)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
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


class ShipPackagingTests(unittest.TestCase):
    def test_ship_release_metadata_and_agent_caches(self):
        ship = HOOK.parents[1]
        manifest = json.loads((ship / '.claude-plugin/plugin.json').read_text())
        marketplace = json.loads((ship.parents[1] / '.claude-plugin/marketplace.json').read_text())
        entry, = [item for item in marketplace['plugins'] if item['name'] == 'ship']
        self.assertEqual(manifest['version'], entry['version'])
        self.assertEqual(manifest['version'], '1.23.17')
        self.assertEqual((marketplace['name'], manifest['name'], entry['source']),
                         ('ultraship', 'ship', './plugins/ship'))
        self.assertEqual(manifest['repository'], 'https://github.com/miguelrisero/ultraship')
        self.assertEqual(manifest['author'], marketplace['owner'])
        self.assertEqual(manifest['license'], 'MIT')
        caches = {}
        for agent in (ship / 'agents').glob('*.md'):
            header = agent.read_text().split('---', 2)[1]
            if 'cacheTtl' in header:
                self.assertIn('\nexperimental:\n  cacheTtl: 1h\n', header, agent.name)
                caches[agent.stem] = header.count('cacheTtl')
        self.assertEqual(caches, {'driver': 1, 'writer--fable52': 1})


class LoadedVersionRecordTests(unittest.TestCase):
    payload = {'session_id': 'abc-123_X', 'tool_name': 'Read', 'tool_input': {'file_path': '/r/src/app.py'}}

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {**os.environ, 'HOME': str(home), 'XDG_STATE_HOME': str(home / 'state')}
        self.sessions = home / 'state/ultraship/sessions'
        self.version = json.loads((HOOK.parents[1] / '.claude-plugin/plugin.json').read_text())['version']

    def pre(self, payload, env=None):
        return run([sys.executable, str(HOOK), 'pre'], payload, env=env or self.env)

    def test_pre_records_the_loaded_version(self):
        self.assertEqual(self.pre(self.payload).returncode, 0)
        self.assertEqual(json.loads((self.sessions / 'abc-123_X.json').read_text()),
                         {'session_id': 'abc-123_X', 'ship_version': self.version})
        self.assertEqual(self.sessions.stat().st_mode & 0o777, 0o700)

    def test_session_start_records_the_loaded_version_silently(self):
        loaded = run([sys.executable, str(HOOK), 'load'], {'session_id': 'abc-123_X', 'source': 'startup'}, env=self.env)
        self.assertEqual((loaded.returncode, loaded.stdout), (0, ''))
        self.assertEqual(json.loads((self.sessions / 'abc-123_X.json').read_text()),
                         {'session_id': 'abc-123_X', 'ship_version': self.version})
        home = Path(self.env['HOME'])
        run([sys.executable, str(HOOK), 'load'], {'session_id': 'empty-xdg'}, cwd=home,
            env={**self.env, 'XDG_STATE_HOME': ''})
        self.assertTrue((home / '.local/state/ultraship/sessions/empty-xdg.json').is_file())

    def test_registered_session_start_never_discovers_a_profile_or_runs_the_reader(self):
        config = json.loads(HOOK.with_name('hooks.json').read_text())
        entry, = config['hooks']['SessionStart']
        command, = entry['hooks']
        self.assertNotIn('matcher', entry)
        self.assertEqual(command['type'], 'command')
        self.assertEqual(command['command'], 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/ultraship.py" load')
        home = Path(self.env['HOME'])
        profile = home / 'profile.json'
        valid = {'org.allow': ['Example-1'], 'merge.method': 'ready', 'review.bot': '', 'tracker': ''}
        # Observe even failed lookups in the hook process. Never consult an installed profile or reader.
        (home / 'sitecustomize.py').write_text('''
import builtins, io, os, subprocess
from pathlib import Path

home = Path(os.environ['HOME'])
paths = {'/etc/patricia-coding/profile.json', '/opt/patricia-coding/profiles/read-profile',
         str(home / 'profile.json')}

def watch(function):
    def checked(path, *args, **kwargs):
        if str(path) in paths:
            (home / 'discovery').touch()
            raise FileNotFoundError(path)
        return function(path, *args, **kwargs)
    return checked

get_item = type(os.environ).__getitem__
def lookup(env, key):
    if key == 'PATRICIA_PROFILE':
        (home / 'discovery').touch()
    return get_item(env, key)

def reader(*args, **kwargs):
    (home / 'reader').touch()
    raise OSError('unexpected child process')

for module, name in ((os, 'stat'), (os, 'lstat'), (os, 'open'), (builtins, 'open'), (io, 'open')):
    setattr(module, name, watch(getattr(module, name)))
type(os.environ).__getitem__ = lookup
subprocess.Popen = reader
(home / 'watching').touch()
''')
        for case, content in (('absent', None), ('valid', json.dumps(valid)), ('invalid', '{')):
            with self.subTest(profile=case):
                env = {'HOME': str(home), 'XDG_STATE_HOME': self.env['XDG_STATE_HOME'], 'PYTHONPATH': str(home),
                       'PATH': os.environ['PATH'], 'CLAUDE_PLUGIN_ROOT': str(HOOK.parents[1])}
                if content is not None:
                    profile.write_text(content)
                    env['PATRICIA_PROFILE'] = str(profile)
                (home / 'watching').unlink(missing_ok=True)
                payload = {'session_id': case, 'source': 'startup', 'hook_event_name': 'SessionStart'}
                result = run(['/bin/sh', '-c', command['command']], payload, cwd=home, env=env)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
                self.assertTrue((home / 'watching').is_file())
                self.assertFalse((home / 'discovery').exists())
                self.assertFalse((home / 'reader').exists())
                self.assertEqual(json.loads((self.sessions / f'{case}.json').read_text()),
                                 {'session_id': case, 'ship_version': self.version})

    def test_reload_rewrites_a_stale_record(self):
        self.sessions.mkdir(parents=True)
        record = self.sessions / 'abc-123_X.json'
        record.write_text(json.dumps({'session_id': 'abc-123_X', 'ship_version': '1.18.36'}))
        self.pre(self.payload)
        self.assertEqual(json.loads(record.read_text())['ship_version'], self.version)

    def test_matching_record_is_not_rewritten(self):
        self.pre(self.payload)
        before = (self.sessions / 'abc-123_X.json').stat()
        self.pre(self.payload)
        after = (self.sessions / 'abc-123_X.json').stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertEqual(sorted(path.name for path in self.sessions.iterdir()), ['abc-123_X.json'])

    def test_pipe_at_the_record_path_is_replaced_without_hanging(self):
        self.sessions.mkdir(parents=True)
        record = self.sessions / 'abc-123_X.json'
        os.mkfifo(record)
        piped = subprocess.run([sys.executable, str(HOOK), 'pre'], input=json.dumps(self.payload),
                               capture_output=True, text=True, env=self.env, timeout=10)
        self.assertTrue(record.is_file())
        self.assertEqual(json.loads(record.read_text())['ship_version'], self.version)
        normal = self.pre(self.payload)
        self.assertEqual((piped.returncode, piped.stdout), (normal.returncode, normal.stdout))

    def test_failed_replace_leaves_no_temporary_file(self):
        (self.sessions / 'abc-123_X.json').mkdir(parents=True)
        self.assertEqual(self.pre(self.payload).returncode, 0)
        self.assertEqual([path.name for path in self.sessions.iterdir()], ['abc-123_X.json'])

    def test_unsafe_or_missing_session_id_writes_nothing(self):
        for session in ('../x', 'a/b', '..', '', 'abc\n', 'é', 7, None):
            with self.subTest(session=session):
                self.pre({**self.payload, 'session_id': session})
                self.assertFalse(self.sessions.parent.exists())
        self.pre({key: value for key, value in self.payload.items() if key != 'session_id'})
        self.assertFalse(self.sessions.parent.exists())

    def test_unwritable_state_keeps_the_hook_decision(self):
        blocked = Path(self.env['HOME']) / 'state-file'
        blocked.write_text('')
        for payload in (self.payload, {**self.payload, 'agent_type': 'ship:writer--sol', 'agent_id': 'w1',
                                       'tool_name': 'Bash', 'tool_input': {'command': 'git push origin HEAD'}}):
            with self.subTest(tool=payload['tool_name']):
                record = self.sessions / 'abc-123_X.json'
                record.unlink(missing_ok=True)
                writable = self.pre(payload)
                decision = json.loads(writable.stdout or '{}').get('hookSpecificOutput', {}).get('permissionDecision')
                self.assertEqual(decision == 'deny', payload['tool_name'] == 'Bash')
                self.assertEqual(json.loads(record.read_text())['ship_version'], self.version)
                unwritable = self.pre(payload, {**self.env, 'XDG_STATE_HOME': str(blocked)})
                self.assertEqual((unwritable.returncode, unwritable.stdout), (writable.returncode, writable.stdout))



class MergeLockRouteTests(unittest.TestCase):
    """A merge to a repository in the merge lock config runs only through merge_lock.py; others pass."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.home / 'merge-lock'
        self.config.write_text('# repositories with a busy main\nacme/app result\n')
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': str(self.home / 'state'),
                                                  'SHIP_MERGE_LOCK_CONFIG': str(self.config),
                                                  'CLAUDE_PLUGIN_ROOT': '/plugins/ship'}))
        self.enterContext(patch.object(ultraship, 'STATE', self.home / 'state/ultraship'))
        self.repos = {}
        for name, remotes in (('app', {'origin': 'git@github.com:acme/app.git'}),
                              ('other', {'origin': 'https://github.com/o/r.git'}),
                              ('fork', {'origin': 'https://github.com/me/app.git',
                                        'upstream': 'git@github.com-work:acme/app.git'})):
            self.repos[name] = self.home / name
            subprocess.run(['git', 'init', '-q', str(self.repos[name])], check=True)
            for remote, url in remotes.items():
                subprocess.run(['git', '-C', str(self.repos[name]), 'remote', 'add', remote, url], check=True)
        self.enterContext(patch.dict(os.environ)).pop('GH_REPO', None)

    def pre(self, command, cwd, agent_type=None):
        event = {'tool_name': 'Bash', 'cwd': str(self.repos[cwd]), 'tool_input': {'command': command}}
        if agent_type:
            event['agent_type'] = agent_type
        with redirect_stdout(io.StringIO()) as output:
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def test_direct_merges_to_a_locked_repository_are_refused(self):
        for command, cwd in (
                ('gh pr merge 66 -R acme/app --merge --admin', 'other'),
                ('gh pr merge https://github.com/acme/app/pull/66 --merge', 'other'),
                ('gh pr merge 66 --merge --admin', 'app'),
                ('gh pr merge 66 --merge', 'fork'),
                ('gh pr merge 66 --repo=acme/app --merge', 'other'),
                ('GH_REPO=acme/app gh pr merge 66 --merge', 'other'),
                ('git fetch -q && gh pr merge 66 -R acme/app --merge', 'other'),
                (f"cd {self.repos['app']} && gh pr merge 66 --merge", 'other'),
                ('gh api -X PUT repos/acme/app/pulls/66/merge -f merge_method=merge', 'other')):
            for agent_type in (None, 'ship:driver'):
                with self.subTest(command=command, agent_type=agent_type):
                    result = self.pre(command, cwd, agent_type)
                    self.assertEqual(result.get('permissionDecision'), 'deny', result)
                    text = result['permissionDecisionReason']
                    self.assertIn('Run `python3 /plugins/ship/scripts/merge_lock.py 66 --repo acme/app` in the '
                                  'background', text)
                    self.assertIn('Rule: merge lock rule.', text)

    def test_repositories_outside_the_config_and_merge_lock_runs_pass(self):
        for command, cwd in (
                ('gh pr merge 66 -R o/r --merge --admin', 'app'),
                ('gh pr merge 66 --merge', 'other'),
                ('python3 /plugins/ship/scripts/merge_lock.py 66 --repo acme/app', 'app'),
                ('python3 /plugins/ship/scripts/merge_lock.py 66 --repo acme/app -- --admin', 'app'),
                ("grep -n 'gh pr merge' README.md", 'app')):
            with self.subTest(command=command):
                self.assertEqual(self.pre(command, cwd, 'ship:driver'), {})
        with patch.dict(os.environ, {'GH_REPO': 'acme/app'}):
            self.assertEqual(self.pre('gh pr merge 66 -R o/r --merge', 'app', 'ship:driver'), {})
            self.assertEqual(self.pre('gh pr merge 66 --merge', 'other', 'ship:driver').get('permissionDecision'),
                             'deny')
        self.config.unlink()
        self.assertEqual(self.pre('gh pr merge 66 -R acme/app --merge', 'other', 'ship:driver'), {})

    def test_a_direct_merge_needs_plugin_versions_above_the_base(self):
        reason = ("o/r#7 ship plugin.json: version 1.21.5 is not above main's 1.21.6: merge main and bump again. "
                  'Rule: plugin version rule.')
        command = 'gh pr merge https://github.com/o/r/pull/7 --squash --admin --match-head-commit abc1234'
        with patch.object(ultraship, 'merge_version_denial', return_value=reason) as check:
            result = self.pre(command, 'app', 'ship:driver')
        self.assertEqual(result.get('permissionDecision'), 'deny', result)
        self.assertIn(reason, result['permissionDecisionReason'])
        check.assert_called_once_with('o/r', '7', 'abc1234')
        for command, cwd, expected in (
                ('gh pr merge --squash --admin 600', 'other', ('o/r', '600', None)),
                ('gh pr merge -R o/r --squash -t "fix: x (#600)" 600', 'app', ('o/r', '600', None)),
                ('gh api -X PUT repos/o/r/pulls/9/merge -f merge_method=squash', 'app', ('o/r', '9', None))):
            with self.subTest(command=command), patch.object(ultraship, 'merge_version_denial',
                                                             return_value=None) as check:
                # merge_lock_denial alone: the thread rule refuses every other API write later in the hook.
                self.assertIsNone(ultraship.merge_lock_denial(command, str(self.repos[cwd])))
                check.assert_called_once_with(*expected)
        # Without one PR number and one repository the check cannot read the PR, so the merge is refused.
        for command, cwd in (('gh pr merge --squash --admin', 'other'), ('gh pr merge my-branch -R o/r', 'app'),
                             ('gh pr merge 7 -R "$REPO"', 'app'), ('gh pr merge --squash --admin 2>&1', 'other'),
                             ('gh pr merge --squash 2>/dev/null', 'other')):
            with self.subTest(command=command), patch.object(ultraship, 'merge_version_denial') as check:
                result = self.pre(command, cwd, 'ship:driver')
                self.assertEqual(result.get('permissionDecision'), 'deny', result)
                self.assertIn('name one PR number or PR URL and one repository', result['permissionDecisionReason'])
                check.assert_not_called()
        # Turning auto-merge off merges nothing.
        with patch.object(ultraship, 'merge_version_denial') as check:
            self.assertEqual(self.pre('gh pr merge 7 -R o/r --disable-auto', 'app', 'ship:driver'), {})
        check.assert_not_called()
        # A locked repository keeps the merge lock route, and the lock runs the same check before its merge.
        with patch.object(ultraship, 'merge_version_denial') as check:
            self.pre('gh pr merge 66 -R acme/app --merge', 'other', 'ship:driver')
        check.assert_not_called()

    def test_the_version_check_runs_the_merge_lock_check_and_names_its_result(self):
        refusal = "o/r#7 ship plugin.json: version 1.21.5 is not above main's 1.21.6: merge main and bump again"
        for code, out, err, expected in (
                (0, 'version check: pass\n', '', None),
                (3, refusal + '\n', '', refusal + '. Rule: plugin version rule.'),
                (1, '', 'merge_lock: gh api graphql failed: HTTP 502\n',
                 'the plugin version check could not read GitHub: merge_lock: gh api graphql failed: HTTP 502. '
                 'Run the merge again.')):
            with self.subTest(code=code), patch.object(ultraship.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    [], code, out, err)) as run:
                self.assertEqual(REAL_MERGE_VERSION_DENIAL('o/r', '7', 'abc1234'), expected)
                self.assertEqual(run.call_args[0][0][1:], [str(ultraship.MERGE_LOCK), '7', '--repo', 'o/r',
                                                          '--check-version', '--head', 'abc1234'])
        with patch.object(ultraship.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['x'], 30)):
            self.assertEqual(REAL_MERGE_VERSION_DENIAL('o/r', '7', None),
                             'the plugin version check could not run: TimeoutExpired. Run the merge again.')

    def test_a_bad_config_line_refuses_the_merge(self):
        self.config.write_text("acme/app 'result\n")
        result = self.pre('gh pr merge 66 -R acme/app --merge', 'other', 'ship:driver')
        self.assertEqual(result.get('permissionDecision'), 'deny', result)
        self.assertIn('the merge lock config cannot be read', result['permissionDecisionReason'])


class PreGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(temporary).resolve() / 'custom-state'
        self.cwd = Path(temporary).resolve() / 'repo'
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {'HOME': temporary, 'XDG_STATE_HOME': str(self.state)}))
        self.store = self.state / 'ultraship' / 'text-lint'
        self.enterContext(patch.object(ultraship, 'STATE', self.store.parent))

    def assert_custody_denial(self, event, reason):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exit:
            ultraship.guarded_pre({'cwd': str(self.cwd), **event})
        self.assertEqual(exit.exception.code, 0)
        result = json.loads(output.getvalue())['hookSpecificOutput']
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertEqual(result['permissionDecisionReason'].split('\n', 1)[0], reason)

    def test_literal_cwd_query_keeps_custody_and_hook_failure_blocks(self):
        event = {'tool_name': 'Bash', 'agent_type': 'ship:writer--sol', 'tool_input': {'command': 'pwd -P'}}
        with patch.object(ultraship, 'pre_output', side_effect=RuntimeError):
            self.assert_custody_denial(event, ultraship.PRE_FAILED)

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
        """Catch checks that deny ordinary calls for a writer, driver or main session."""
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
        """Catch tool calls escaping a pre failure."""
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
        """Catch malformed tool names escaping denial through a hook error."""
        for tool in (None, 1, ['Read'], {'name': 'Read'}):
            with self.subTest(tool=tool), patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')):
                self.assert_custody_denial(
                    {'tool_name': tool, 'tool_input': {}},
                    'The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
                    'Report the blocked scope to the driver.')

    def test_role_failure_keeps_writer_read_custody_closed(self):
        with patch.object(ultraship, 'role', side_effect=RuntimeError('role failed')):
            self.assert_custody_denial({'agent_type': 'ship:writer--sol', 'tool_name': 'Read',
                                       'tool_input': {'file_path': str(self.store / 'key')}}, ultraship.PRE_FAILED)

    def test_pre_failure_denies_read_and_search_for_every_caller(self):
        for caller in ('ship:writer--sol', 'ship:driver', ''):
            for tool in ('Read', 'Grep', 'Glob', 'LSP', 'mcp__fff__grep', 'mcp__fff__multi_grep'):
                with self.subTest(caller=caller, tool=tool), \
                        patch.object(ultraship, 'pre_output', side_effect=RuntimeError('pre failed')):
                    self.assert_custody_denial({'agent_type': caller, 'tool_name': tool, 'tool_input': {}},
                                               ultraship.PRE_FAILED)


class ReviewerExclusionTests(unittest.TestCase):
    accepted = {
        None: '', '**/*': '**/*', '!*.toml,*.py': '!*.toml *.py', '*.py,*.toml': '*.py *.toml',
        '{*.py,*.toml}': '{*.py,*.toml}', '!*.toml,**/*': '!*.toml **/*',
        '!**/tests/mutation/**,**/*': '!**/tests/mutation/** **/*', '!mutation/**,**/*.toml': '!mutation/** **/*.toml',
    }

    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tests = self.cwd / 'repo/backend/tests'
        self.rows = self.tests / 'mutation'
        self.rows.mkdir(parents=True)
        for folder in (self.tests, self.rows):
            for name in ('x.toml', 'x.py'):
                (folder / name).write_text('review_sentinel\n')

    def roots(self):
        for root in (self.tests, self.tests.parent, self.tests.parent.parent):
            for path in (root, root.relative_to(self.cwd)):
                yield str(path), '!**/tests/mutation/**' + (' !mutation/**' if root == self.tests else '')

    def search(self, path, glob=None, tool='Grep'):
        fields = {'path': str(path), 'pattern': 'review_sentinel'}
        if glob is not None:
            fields['glob'] = glob
        if tool == 'Read':
            fields = {'file_path': str(path)}
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                ultraship.guarded_pre({'agent_type': 'ship:reviewer--sol', 'tool_name': tool,
                                       'tool_input': fields, 'cwd': str(self.cwd)})
            except SystemExit as exc:
                self.assertEqual(exc.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def rewrite(self, path, glob, expected):
        result = self.search(path, glob)
        self.assertEqual(result.get('permissionDecision'), 'allow', result)
        rewritten = result['updatedInput']['glob']
        self.assertEqual(rewritten, expected)
        self.assertEqual(self.search(path, rewritten), {})
        return rewritten

    def test_tests_root_exclusions(self):
        generic = '!**/tests/mutation/**'
        self.rewrite(self.tests, None, generic + ' !mutation/**')
        nested = self.tests / 'api/tests/mutation'
        nested.mkdir(parents=True)
        self.rewrite(self.tests, '*.py', '*.py ' + generic + ' !mutation/**')
        self.rows.rename(self.tests / 'ordinary')
        self.rewrite(self.tests, None, generic)

    def test_balanced_brace_exclusions(self):
        for path, suffix in self.roots():
            for glob, tokens in self.accepted.items():
                with self.subTest(path=path, glob=glob):
                    self.rewrite(path, glob, (tokens + ' ' + suffix).strip())
            self.rewrite(path, '{a,b}' * 6, '{a,b}' * 6 + ' ' + suffix)
            for glob in ('{src,tests/mutation}/**', '{src,../x}/**', '{*.py', 'a}', '{x,é}', '{x,,y}',
                         '{a,{b,c}}/**/*.py', '{a,{b,{c,d}}}', '{a,b}' * 7, 'te{sts,st}/Mu{tation,se}/**'):
                with self.subTest(path=path, glob=glob):
                    self.assertEqual(self.search(path, glob).get('permissionDecision'), 'deny')

    def test_explicit_rows_denied(self):
        for tool in ('Read', 'Grep', 'Glob'):
            with self.subTest(tool=tool):
                self.assertEqual(self.search(self.rows / 'x.toml', tool=tool)['permissionDecision'], 'deny')
        for spelling in ('Tests/Mutation', 'tests/MUTATION'):
            root = self.cwd / spelling.replace('/', '-')
            (root / spelling).mkdir(parents=True)
            for tool in ('Grep', 'Glob'):
                with self.subTest(tool=tool, spelling=spelling):
                    self.assertEqual(self.search(root, tool=tool)['permissionDecision'], 'deny')

    @unittest.skipUnless(shutil.which('rg'), 'ripgrep is absent')
    def test_rg_excludes_rows(self):
        def matches(cwd, path, globs):
            options = [arg for token in globs for arg in ('--glob', token)]
            result = run(['rg', '--files-with-matches', *options, 'review_sentinel', path], cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            return {cwd / line for line in result.stdout.splitlines()}

        for path, suffix in self.roots():
            root = self.cwd / path
            for glob, tokens in self.accepted.items():
                with self.subTest(path=path, glob=glob):
                    globs = self.rewrite(path, glob, (tokens + ' ' + suffix).strip()).split()
                    ordinary = {self.tests / 'x.py', self.tests / 'x.toml'}
                    if glob == '!*.toml,*.py':
                        ordinary.remove(self.tests / 'x.toml')
                    if glob == '!mutation/**,**/*.toml':
                        ordinary.remove(self.tests / 'x.py')
                    self.assertEqual(matches(self.cwd, path, globs), ordinary)
                    self.assertEqual(matches(root, '.', globs), ordinary)
                    if root == self.tests:
                        self.assertEqual(globs[-1], '!mutation/**')
                        rows = {self.rows / file.name for file in ordinary}
                        self.assertEqual(matches(root, '.', globs[:-1]), ordinary | rows)


class WorkspaceRowAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.managed_parent = self.root / '.vk-worktrees/.bettercoding-workspaces'
        self.env = {**os.environ, 'HOME': str(self.root), 'XDG_STATE_HOME': str(self.root / 'state')}
        self.configure_workspace(self.root / 'workspace')

    def configure_workspace(self, workspace):
        self.workspace = workspace
        self.cwd = self.workspace / 'repo/nested'
        self.cwd.mkdir(parents=True)
        self.row = self.workspace / 'repo/tests/mutation/example.toml'
        self.row.parent.mkdir(parents=True)
        self.row.write_text('')
        self.record = self.workspace / '.scratch/ultraship/row-review/r1.json'
        self.record.parent.mkdir(parents=True)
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

    def test_managed_workspace_uses_only_its_root_scratch(self):
        self.configure_workspace(self.managed_parent / 'lane')
        inner = self.cwd.parent / '.scratch/ultraship/row-review/r1.json'
        inner.parent.mkdir(parents=True)
        self.write_record()
        self.assertFalse(denied(hook('pre', self.payload, self.env)))
        other = self.row.with_name('other.toml')
        other.touch()
        result = hook('pre', {**self.payload, 'tool_input': {'file_path': str(other)}}, self.env)
        self.assertTrue(denied(result))
        self.assertIn('the path equals one `row_files` entry',
                      result['hookSpecificOutput']['permissionDecisionReason'])

    def test_managed_workspace_does_not_fall_through(self):
        self.configure_workspace(self.managed_parent / 'lane')
        self.write_record(self.cwd.parent / '.scratch/ultraship/row-review/r1.json')
        self.write_record(self.managed_parent / '.scratch/ultraship/row-review/r1.json')
        for path in self.record.parents[:3]:
            path.rmdir()
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        reason = result['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(str(self.record), reason)

    def test_managed_workspace_resolves_parent_and_cwd(self):
        self.configure_workspace(self.root / 'physical/lane')
        self.managed_parent.parent.mkdir()
        self.managed_parent.symlink_to(self.workspace.parent, target_is_directory=True)
        self.write_record()
        (self.cwd.parent / '.scratch').mkdir()
        alias_cwd = self.managed_parent / 'lane/repo/nested'
        self.assertFalse(denied(hook('pre', {**self.payload, 'cwd': str(alias_cwd)}, self.env)))

    def test_same_named_workspace_parent_elsewhere_preserves_nearest_scratch(self):
        self.configure_workspace(self.root / 'other/.vk-worktrees/.bettercoding-workspaces/lane')
        inner = self.cwd.parent / '.scratch/ultraship/row-review/r1.json'
        self.write_record()
        inner.parent.mkdir(parents=True)
        self.assertTrue(denied(hook('pre', self.payload, self.env)))
        self.write_record(inner)
        self.assertFalse(denied(hook('pre', self.payload, self.env)))

    def test_expired_shared_record_takes_precedence(self):
        self.configure_workspace(self.managed_parent / 'lane')
        self.write_record()
        shared = self.root / 'state/ultraship/row-review/r1.json'
        self.write_record(shared, expires_at='2000-01-01T00:00:00Z')
        result = hook('pre', self.payload, self.env)
        self.assertTrue(denied(result))
        reason = result['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn(str(shared), reason)
        self.assertIn('later than now and at most 4 hours ahead', reason)
        self.assertNotIn(str(self.record), reason)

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


class WriterGitHubGuardTests(unittest.TestCase):
    def test_writer_main_refused_data_shapes_remain_denied(self):
        for command in ("gh pr view 1 '--jq=[{title: .title}]'",
                        "gh pr view 1 '--template={{.title}}'", "gh api -X GET search/issues -f 'ref=*'"):
            with self.subTest(command=command):
                self.assertTrue(denied(hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)))

    def assert_writer_gh_denied(self, commands):
        for command in commands:
            with self.subTest(command=command):
                result = hook('pre', {**self.writer, 'tool_input': {'command': command}}, self.env)
                self.assertTrue(denied(result))
                self.assertIn('writer GitHub read-only rule', result['hookSpecificOutput']['permissionDecisionReason'])

    def test_writer_field_value_brace_is_denied_quoted_or_not(self):
        self.assert_writer_gh_denied(("gh api -X GET search/issues -f 'q={a}'", 'gh api -X GET search/issues -f q={a}'))

    def test_writer_gh_words_inside_option_values_are_denied(self):
        self.assert_writer_gh_denied(("gh pr view 1 --jq '.title | gh'",
                                      "gh api -X GET repos/o/r/issues -f 'q=x; gh issue close 1'"))

    def test_writer_gh_words_in_comments_are_denied(self):
        self.assert_writer_gh_denied(('ls # gh issue close 1', 'gh pr view 1 # see [docs]'))

    def test_writer_redirect_joined_to_gh_word_is_denied(self):
        self.assert_writer_gh_denied(('gh pr view>out', 'gh api repos/o/r -X GET>out'))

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
        for command in ('git init --template=/tmp/t',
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

    def test_writer_final_shape_plain_controls_are_admitted(self):
        for command in ('ls .gitignore', 'cat .github/workflows/validate.yml', 'ls /repo/*',
                        'git --work-tree=. status',
                        'git clone --config core.pager=cat https://example.com/o/r.git',
                        'git rev-parse --git-dir', 'ls r.git', "echo '{a/b,c}'"):
            with self.subTest(command=command):
                self.assertFalse(denied(hook('pre', {**self.writer, 'cwd': str(self.work),
                                                     'tool_input': {'command': command}}, self.env)))

    def test_writer_git_component_shapes_are_denied(self):
        for command in ('git config --bool --get core.bare',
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


class WriterGuardedWriteTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = home / 'repo'
        (self.repo / '.git/hooks').mkdir(parents=True)
        (self.repo / '.git/config').write_text('[core]\n')
        self.cached = home / '.claude/plugins/cache/m/ship/1.0.0/hooks/ultraship.py'
        self.cached.parent.mkdir(parents=True)
        self.cached.write_text('')
        self.env = {key: value for key, value in os.environ.items()
                    if key not in {'CLAUDE_PLUGIN_ROOT', 'XDG_CONFIG_HOME', 'GIT_DIR'}}
        self.env.update(HOME=str(home), XDG_STATE_HOME=str(home / 'state'),
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)

    def pre(self, command, agent_type='ship:writer--sol'):
        return hook('pre', {'cwd': str(self.repo), 'agent_type': agent_type, 'tool_name': 'Bash',
                            'tool_input': {'command': command}}, self.env)

    def assert_allowed(self, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(denied(self.pre(command)))

    def assert_denied(self, commands, rule):
        for command in commands:
            with self.subTest(command=command):
                result = self.pre(command)
                self.assertTrue(denied(result))
                reason = result['hookSpecificOutput']['permissionDecisionReason']
                self.assertIn(rule, reason)
                self.assertIn('driver', reason)

    def test_writer_cannot_write_ship_hook_files(self):
        running = HOOK.parent / 'ultraship.py'
        self.assert_denied((
            f'echo x > {self.cached}', 'echo x >> ~/.claude/plugins/cache/m/ship/1.0.0/hooks/ultraship.py',
            f'cp /tmp/x {running}', f'mv {self.cached} /tmp/x', f'rm -f {self.cached}', f'chmod -x {running}',
            f'truncate -s 0 {self.cached}', f'ln -sf /tmp/x {self.cached}', f'install -t {HOOK.parent} /tmp/x',
            f'sed -i s/a/b/ {running}', f'perl -pi -e s/a/b/ {self.cached}', f'sudo tee {self.cached}',
            f"bash -c 'cp /tmp/x {running}'", f'rm -rf {HOOK.parent.parent}',
            'cp /tmp/x "$CLAUDE_PLUGIN_ROOT/hooks/ultraship.py"',
            'tee ~/.claude/plugins/cache/*/ship/*/hooks/{ultraship.py,x}'), 'ship hook file write rule')

    def test_writer_cannot_write_git_config_or_hooks(self):
        self.assert_denied((
            'echo x > .git/config', 'printf x >> .git/hooks/pre-commit', 'echo x &> .git/config',
            'cp /tmp/x .git/hooks/pre-commit', 'mv /tmp/x .git/config', 'ln -s /tmp/h .git/hooks',
            'sed -i s/a/b/ .git/config', 'perl -pi -e s/a/b/ .git/config', 'chmod +x .git/hooks/pre-commit',
            'cp /tmp/x "$D/.git/hooks/x"', 'D=.git; cp /tmp/x "$D/config"', 'cp x .g*/config',
            'echo .git/config | xargs truncate -s 0', 'true && \\\n  cp /tmp/x .git/hooks/pre-commit'),
                           'git control file write rule')
        self.assert_denied(('git config core.hooksPath /tmp/h', 'git config --file .git/config a.b c'),
                           'git stored config write rule')

    def test_writer_reads_and_other_writes_stay_allowed(self):
        for command in ('cat .git/config', 'grep -n core .git/config', 'cat .git/hooks/pre-commit',
                        f'cat {self.cached}', f'grep -n deny {HOOK}', f'cp {self.cached} /tmp/copy.py',
                        f'python3 {HOOK.parent / "ultraship_test.py"}', 'git config --get core.bare',
                        'rm -f .git/index.lock', 'echo x > "$out"', 'rm -rf build/*', 'sed s/a/b/ .git/config'):
            with self.subTest(command=command):
                self.assertFalse(denied(self.pre(command)))

    def test_writer_git_path_queries_and_pwd_globs_fail_closed(self):
        self.assert_denied(('cp s "$(git rev-parse --git-path hooks)/pre-commit"',
                            'echo x >> "$(git rev-parse --git-common-dir)/config"', 'echo x > "$GIT_DIR/config"',
                            'cp x "$PWD"/.g*/config', 'cp x "$(git rev-parse --absolute-git-dir)/hooks/pre-commit"'),
                           'git control file write rule')
        self.assert_allowed(('echo x > "$(git rev-parse --show-toplevel)/notes.txt"', 'git rev-parse --git-path hooks',
                             'cp x "$PWD"/build/'))

    def test_writer_bundled_target_folder_options_name_the_target(self):
        self.assert_denied(('cp -rt .git/hooks x', 'ln -st .git/hooks /tmp/h', 'cp -vt.git/hooks x',
                            'mv --target=.git/hooks x', 'install --ta .git/hooks x', 'cp -Stmp x .git/config',
                            'install -gstaff h .git/hooks/x', 'cp x .git/config -vS .bak', 'sudo -nD .git tee config'),
                           'git control file write rule')
        self.assert_allowed(('cp -rt /tmp/out .git/hooks', 'cp -v .git/config /tmp/x', 'ln -st /tmp/out .git/config',
                             'sudo -uD.git tee config'))

    def test_writer_cannot_write_nested_or_user_git_config(self):
        self.assert_denied(('echo x > .git/modules/sub/config', 'cp x .git/modules/sub/hooks/pre-commit',
                            'cp x .git/worktrees/wt/config.worktree', 'echo x >> ~/.gitconfig',
                            'cp x ~/.config/git/config'), 'git control file write rule')
        self.assert_allowed(('echo x > .git/worktrees/wt/notes', 'cat ~/.gitconfig', 'cp ~/.config/git/config /tmp/x'))

    def test_writer_quoted_text_heredoc_bodies_and_exclusions_are_not_targets(self):
        self.assert_allowed((
            "grep -rl old --exclude-dir=.git . | xargs sed -i 's/old/new/g'", "sed -i '/\\.git$/d' .dockerignore",
            "sed -i 's#${CLAUDE_PLUGIN_ROOT}/a#${CLAUDE_PLUGIN_ROOT}/b#' plugins/ship/skills/ship/SKILL.md",
            "cat > \"$out\" <<'EOF'\nsee .git/hooks/ and .git/config\nEOF\n",
            "find . -name '*.py' -not -path './.git/*' | xargs sed -i 's/a/b/g'",
            "find . -path ./.git -prune -o -type f -print | xargs sed -i 's/a/b/'"))
        self.assert_denied(("sed -i 's/$/x/' .git/config", 'echo .git/config | xargs sed -i s/a/b/',
                            'find . -path ./.git | xargs sed -i s/a/b/',
                            "out=.git/config; cat > \"$out\" <<'EOF'\nx\nEOF\n"), 'git control file write rule')

    def test_writer_wrapper_folder_change_reaches_relative_targets(self):
        self.assert_denied(('env -C .git tee config', 'env --chdir=.git/hooks cp /tmp/x pre-commit',
                            'env -C.git cp /tmp/x config', 'sudo -D .git tee config', 'env -C "$D" tee .git/config'),
                           'git control file write rule')
        self.assert_allowed(('env -C /tmp/w cp x y', 'env -C .git cat config', 'env -C .git cp config /tmp/x'))

    def test_writer_brace_sequence_targets_fail_closed(self):
        self.assert_denied(('tee .gi{s..u}/hooks/pre-commit', 'cp x .g{h..j}t/config'), 'git control file write rule')
        self.assert_denied(('tee ~/.claude/plugins/cache/m/s{g..i}p/1.0.0/hooks/x',), 'ship hook file write rule')
        self.assert_allowed(('rm -f log.{1..9}', 'rm -rf tmp/{1..3}', 'tee out/{a..c}.txt'))

    def test_driver_and_main_writes_stay_allowed(self):
        for agent_type in ('ship:driver--sol', ''):
            for command in ('echo x > .git/config', f'cp /tmp/x {self.cached}', 'cp x .g*/config'):
                with self.subTest(agent_type=agent_type, command=command):
                    self.assertFalse(denied(self.pre(command, agent_type)))


class OwnerDataGuardTests(unittest.TestCase):
    """Bash never deletes, moves or overwrites session transcripts and tool results, for any caller."""
    rule = ('Files under ~/.claude/projects are owner data: never delete, move or overwrite them, '
            'also after a remote copy. Read them, or copy them out. If a refused write target lies outside '
            'that folder and the hook cannot resolve it, resolve its folder in an earlier command and write '
            'the target as a literal absolute path.')
    callers = ('', 'ship:driver', 'ship:writer--sol', 'general-purpose')
    forms = ('rm {p}', 'rm -f -- {p}', 'unlink {p}', "sh -c 'unlink {p}'", 'shred -u {p}', 'truncate -s 0 {p}',
             'find {p} -delete', 'find -L {p} -delete', 'find {p} -name x -exec rm -f {{}} \\;', 'mv {p} {repo}/moved',
             'cp new.txt {p}', 'install -m 644 new.txt {p}', 'ln -sf new.txt {p}', 'chmod 000 {p}',
             'echo x | tee -a {p}', 'sed -i s/x/y/ {p}', 'perl -pi -e s/x/y/ {p}', 'echo x > {p}', 'printf x >> {p}')

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.results = self.home / '.claude/projects/-repo/session/tool-results'
        self.results.mkdir(parents=True)
        self.output = self.results / 'out.txt'
        self.output.write_text('x')
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.link = self.home / 'outside'
        self.link.symlink_to(self.results, target_is_directory=True)
        env = {key: value for key, value in os.environ.items() if key != 'CLAUDE_CONFIG_DIR'}
        self.enterContext(patch.dict(os.environ, {**env, 'HOME': str(self.home)}, clear=True))

    def decision(self, command, cwd=None, caller='', tool='Bash'):
        output = io.StringIO()
        tool_input = {'command': command} if tool == 'Bash' else command
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            try:
                ultraship.guarded_pre({'cwd': str(cwd or self.repo), 'agent_type': caller, 'tool_name': tool,
                                       'tool_input': tool_input})
            except SystemExit:
                pass
        return json.loads(output.getvalue())['hookSpecificOutput'] if output.getvalue() else {}

    def assert_refused(self, commands, cwd=None):
        for command in commands:
            for caller in self.callers:
                with self.subTest(command=command, caller=caller):
                    result = self.decision(command, cwd, caller)
                    self.assertEqual(result.get('permissionDecision'), 'deny')
                    self.assertEqual(result['permissionDecisionReason'].split('\n'),
                                     [self.rule, 'Retry in a form that meets the rule above, or continue independent '
                                      'work. If the step stays blocked, send one line to the role named above, else '
                                      'to your superior.'])

    def assert_passed(self, commands, cwd=None):
        for command in commands:
            for caller in ('', 'ship:driver', 'general-purpose'):
                with self.subTest(command=command, caller=caller):
                    self.assertNotEqual(self.decision(command, cwd, caller).get('permissionDecision'), 'deny')

    broken_writes = ('echo x > {p}', 'truncate -s 0 {p}', 'mv {p} /tmp/x', 'mv a {p}', 'rm {p}')

    def assert_parse_failure(self, target, expected, cwd=None):
        for form in self.broken_writes:
            with self.subTest(target=target, form=form):
                command = form.format(p=target) + '; echo "'
                with self.assertRaises(ValueError):
                    ultraship.shell_raw_words(command)
                self.assertEqual(ultraship.owner_data_denial(command, str(cwd or self.repo)), expected)

    def test_cache_only_parse_failure(self):
        for home in ('~', '$HOME', '${HOME}', self.home):
            self.assert_parse_failure(f'{home}/.claude/plugins/cache/x', None)
        self.assert_parse_failure('.claude/plugins/cache/x', self.rule, self.home)
        self.assert_parse_failure(f'{self.home}/.claude/plugins/cache', None)
        self.assert_parse_failure(f'`{self.home}/.claude/plugins/cache/x`', self.rule)
        self.assert_parse_failure(f'`{self.home}/.claude/plugins/cache/x`.', self.rule)
        self.assert_parse_failure('~/.claude/plugins/cache/`echo x`', self.rule)
        self.assert_parse_failure('~/.claude/plugins/cache/x; cat "$HOME/.claude/plugins/cache/y"', None)

    def test_paths_derived_from_cache(self):
        (self.home / '.claude/plugins/cache/x').mkdir(parents=True)
        commands = (
            'cd ~/.claude/plugins/cache/x && rm -rf ../../../projects',
            'cd -- ~/.claude/plugins/cache/x && rm -rf ../../../projects',
            'cd -P ~/.claude/plugins/cache/x && rm -rf ../../../projects',
            'mkdir -p ~/.claude/plugins/cache/x/y && cd "$_" && rm -rf ../../../../projects',
            'A=( ~/.claude/plugins/cache/x ); rm -rf "${A[0]%%/plugins*}/projects"',
            'S=~/.claude/plugins/cache/x; declare -n R=S; rm -rf "${R%%/plugins/*}/projects"',
            'S=~/.claude/plugins/cache/x; rm -rf "${S%%/plugins/*}"',
            'rm -rf "$(dirname "$(dirname ~/.claude/plugins/cache/x)")/projects"',
            'echo ~/.claude/plugins/cache/x | sed s/plugins.*/projects/ | xargs rm -rf',
            '''sh -c 'rm -rf "$1"/../../projects' _ ~/.claude/plugins/cache/x''',
            'for d in ~/.claude/plugins/cache/x; do rm -rf "${d%%/plugins*}/projects"; done',
            r'find ~/.claude/plugins/cache/x -maxdepth 0 -exec rm -rf {}/../../../projects \;',
            'env -C ~/.claude/plugins/cache/x rm -rf ../../../projects',
        )
        self.assert_refused(commands)
        self.assert_refused([command + '; echo "' for command in commands])

    # Known gaps: CDPATH, same-command links and unmodeled git, make and tar writes below -C; a follow-up refuses -C into the cache with ..
    def test_directory_option_gap_into_cache(self):
        (self.home / '.claude/plugins/cache/x').mkdir(parents=True)
        commands = (
            'CDPATH=~/.claude/plugins/cache/ cd x && rm -rf ../../projects',
            'ln -s ../../projects ~/.claude/plugins/cache/p; rm -rf ~/.claude/plugins/cache/p/',
            'git -C ~/.claude/plugins/cache/x clean -fdx ../../../projects',
            'make -C ~/.claude/plugins/cache/x clean',
            'tar -C ~/.claude/plugins/cache/x -xf /tmp/a.tar',
        )
        self.assert_passed(commands)
        self.assert_refused([command + '; echo "' for command in commands])

    def test_targets_independent_of_cache(self):
        (self.home / '.claude/plugins/cache/x').mkdir(parents=True)
        script = 'python3 ~/.claude/plugins/cache/x/s.py'
        self.assert_passed((f'cd {self.repo} && {script} > out.txt',
                            f'cd /tmp/repo && {script} > out.txt',
                            f'pushd "/tmp/repo" && {script} > out.txt',
                            f'{script} > "$TMPDIR/out"', f'{script} > "$TMPDIR/out"; echo "',
                            f'OUT=/tmp/o; {script} > "$OUT"'))

    def test_parse_failure_from_inside_cache(self):
        cache = self.home / '.claude/plugins/cache'
        cwd = cache / 'work'
        cwd.mkdir(parents=True)
        project = self.home / '.claude/projects/x'
        for target in (f'--target-directory={project}', f'--output={project}', f'-o{project}',
                       '~root/.claude/projects/x', '~-/.claude/projects/x', '~+/.claude/projects/x',
                       '.claude/plugins/cache/x'):
            self.assert_parse_failure(target, self.rule, cwd)
        self.assert_parse_failure(f'--file={cache}/x', None, cwd)

    def test_other_config_parse_failure(self):
        cache = self.home / '.claude/plugins/cache'
        cache.mkdir(parents=True)
        (cache / 'link').symlink_to(self.results, target_is_directory=True)
        (cache / 'file').symlink_to(self.output)
        for target in ('~/.claude/projects/x', '~/.claude/settings.json', '~/.claude', '~/.claude/plugins/cache-evil',
                       '~/.claude/plugins/cache/../../projects/x', '~/.claude/plugins/cache/x; cat ~/.claude/projects/x',
                       '$X/.claude/plugins/cache/x', '$CLAUDE_CONFIG_DIR/plugins/cache/x', '~other/.claude/plugins/cache/x',
                       '~/.claude/plugins/cache/link/x', '~/.claude/plugins/cache/file', '~/.claude/plugins/cache/$X',
                       '~/.claude/plugins/cache/*', '.claude/plugins/cache/x'):
            self.assert_parse_failure(target, self.rule)
        for change in ('cd', 'pushd'):
            self.assert_parse_failure(f'.claude/plugins/cache/x; {change} /', self.rule, self.home)
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.home / 'other')):
            self.assert_parse_failure(f'{self.home}/other/plugins/cache/x', self.rule)
            self.assert_parse_failure('~/.claude/plugins/cache/x', None)

    def test_projects_writes_with_cache(self):
        cache_read = 'cat ~/.claude/plugins/cache/x; '
        self.assert_refused([cache_read + form.format(p=self.output, repo=self.repo) for form in self.forms])
        for home in ('~', '$HOME', '${HOME}', self.home):
            prefix = f'V={home}/.claude/projects/x; ' + cache_read
            self.assert_refused([prefix + write for write in ('echo x > "$V"', 'rm "$V"', 'mv a "$V"')])

    def test_unresolved_targets_with_cache(self):
        os.environ.pop('X', None)
        for write in ('echo x > "$X"', 'rm $X', 'mv a "$X"'):
            command = 'S=~/.claude/plugins/cache/x; ' + write
            with self.subTest(write=write):
                self.assert_passed([command])
                self.assert_refused([f'cat ~/.claude/{path}; ' + command
                                     for path in ('projects/x', 'settings.json', 'skills/x')])

    def test_a_literal_target_is_the_retry_for_a_derived_one(self):
        # The refusal names this retry: a council seat that writes through `$(realpath …)` beside a cache script is
        # refused, and the same seat with the resolved folder written as a literal absolute path passes.
        scratch = self.repo / '.scratch/slides-lab'
        scratch.mkdir(parents=True)
        seat = self.home / '.claude/plugins/cache/better-plugin/council/8.0.0/skills/council/scripts/agy-seat.sh'
        run = (f'w={seat}; p=\'Return only a JSON object.\'; AGY_SEAT_WRITE=0 bash "$w" "$r" "$r/blind" '
               'gemini-4-neon-xhigh "$p" > "$r/ballots/scorer-01.raw" 2> "$r/ballots/scorer-01.err"')
        self.assert_refused([f'r=$(realpath .scratch/slides-lab); {run}'])
        self.assert_passed([f'r={scratch}; {run}'])
        self.assert_refused([f'r={self.results}; {run}'])

    def test_every_form_is_refused_for_an_absolute_path(self):
        self.assert_refused([form.format(p=self.output, repo=self.repo) for form in self.forms])

    def test_every_form_is_refused_for_a_home_path(self):
        home_path = '~/.claude/projects/-repo/session/tool-results/out.txt'
        self.assert_refused([form.format(p=home_path, repo=self.repo) for form in self.forms])

    def test_every_form_is_refused_for_a_relative_path_from_a_cwd_inside_the_folder(self):
        self.assert_refused([form.format(p='out.txt', repo=self.repo) for form in self.forms], cwd=self.results)

    def test_every_form_is_refused_through_a_symlink_outside_the_folder(self):
        self.assert_refused([form.format(p=self.link / 'out.txt', repo=self.repo) for form in self.forms])

    def test_a_folder_that_holds_the_projects_folder_is_refused_for_deletes_and_moves(self):
        self.assert_refused(('rm -rf ~/.claude', f'rm -rf {self.home}/.claude/projects', 'mv ~/.claude /tmp/old',
                             "find ~ -name '*.txt' -delete", 'find ~/.claude -type f -exec rm {} +'))
        self.assert_refused(('find -delete', 'rm -r ../..'), cwd=self.results)

    def test_a_line_continuation_joins_the_command(self):
        self.assert_refused(('true && \\\n  rm -rf ~/.claude/projects/-x', 'rm -rf ~/.claude/pro\\\njects'))

    def test_find_runners_and_xargs_reach_the_starting_points(self):
        self.assert_refused(("find ~ -name '*.jsonl' -exec sh -c 'rm -f \"$1\"' _ {} \\;",
                             "find ~ -name '*.jsonl' -print0 | xargs -0 rm -f",
                             'find "$HOME" -name x | xargs rm -f'))
        self.assert_passed(("find . -name '*.pyc' -print0 | xargs -0 rm -f",
                            "find ~/.claude/projects -name '*.jsonl' -exec cp {} /tmp/out/ \\;"))

    def test_a_recursive_glob_reaches_every_folder_below_its_literal_folder(self):
        self.assert_refused(('rm -f ~/.claude/**/*.jsonl', 'D=~/.claude; rm -f $D/**/*.jsonl'))
        self.assert_passed(('rm -f /tmp/x/**/*.log',))

    def test_unresolved_words_that_could_reach_the_folder_are_refused(self):
        self.assert_refused((
            'rm -f ~/.claude/projects/*/session/tool-results/*', 'rm -rf ~/.c*', 'rm -rf ~/.claude/proj{a,e}cts',
            'rm -f "$HOME/.claude/projects/-repo/session/tool-results/out.txt"',
            'rm -f "${HOME}"/.claude/projects/-repo/session/tool-results/*',
            'rm -rf "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects/-repo"',
            'f=~/.claude/projects/-repo/session/tool-results/out.txt; rm -f "$f"',
            'rm -f $(ls -d ~/.claude/projects/*/session/tool-results/*)',
            'ls ~/.claude/projects/-repo/session/tool-results/* | xargs rm -f', 'rm -rf ~/.claude/$NAME',
            'cd ~/.claude/projects/-repo/session && rm -rf tool-results', 'echo x > ~/.claude/projects/$NAME',
            'D=~/.claude; rm -rf "$D"/projects', f'D={self.home}/.claude/; rm -rf "$D"*',
            'rm -rf "$D" "${CLAUDE_CONFIG_DIR}/projects"'))

    def test_a_config_folder_mention_beside_an_unresolved_target_fails_closed(self):
        # The hook resolves `D=...` through to the projects folder, or refuses the target it cannot resolve.
        suffixes = ('//projects', '/./projects', '/pro*', '/p?ojects', '/[p]rojects', '/{projects,x}', '/$X',
                    '/plugins/../projects', '', '/')
        for folder in ('~/.claude', '$HOME/.claude', f'{self.home}/.claude'):
            self.assert_refused([f'D={folder}{suffix}; rm -rf "$D"' for suffix in suffixes])
        self.assert_refused(('cd ~ && rm -rf .claude//projects', 'cd ~ && D=.claude//projects && rm -rf "$D"'))
        self.assert_refused(('D=~/.claude/plugins; rm -rf "$D/../projects"', 'rm -rf "$(echo ~/.claude)/projects"',
                             'rm -rf $(echo ~/.claude)/projects', 'for d in ~/.claude/*; do rm -rf "$d"; done',
                             'ls ~/.claude | while read -r d; do rm -rf "$d"; done',
                             'rm -rf ~/.claude/plugins/cache/m/ship/$VERSION', 'echo x > "$out"; ls ~/.claude',
                             'f() { :; }; rm -rf "$X"; ls ~/.claude', "echo $'x'; rm -rf \"$X\"; ls ~/.claude"))
        self.assert_passed(('f() { :; }; rm -rf "$X"', "echo $'x'; rm -rf \"$X\""))
        self.assert_passed(('cat ~/.claude/settings.json > /tmp/out', 'cp ~/.claude/settings.json /tmp/settings.json'))

    def test_every_value_a_name_may_hold_and_every_split_field_is_checked(self):
        self.assert_refused(('A=~/.claude/projects; ( A=/tmp/x ); rm -rf "$A"',
                             'A=/tmp/x; A=~/.claude/projects true; rm -rf "$A"',
                             f'A="/tmp/x {self.home}/.cla"; B="ude/projects"; rm -rf $A$B',
                             f'A="/tmp/x {self.home}/.claude/pro*"; rm -rf $A'))
        self.assert_passed(('D=/tmp/x; rm -rf "$D"', 'A="/tmp/x /tmp/y"; rm -rf $A'))
        self.assert_refused(('export D=$HOME; rm -rf "$D"',))

    def test_the_literal_start_uses_the_command_values(self):
        self.assert_refused((f'D={self.home}; rm -rf "$D/$X"',))
        self.assert_passed(('D=/tmp/x; rm -rf "$D/$X"',))

    def test_a_command_that_names_ifs_leaves_unquoted_expansions_unresolved(self):
        self.assert_refused((f'IFS=:; A="/tmp/x:{self.home}/.claude/projects"; rm -rf $A',))

    def test_names_resolve_until_their_values_stop_changing(self):
        # An unset name expands to nothing before its assignment runs.
        self.assert_refused(('rm -rf ~/.claude/projects/$X; X=foo', 'rm -rf ~/.claude/$X; X=plugins'))
        self.assert_refused(('X=/tmp; for i in 1 2; do D=$X; rm -rf "$D/projects"; X=~/.claude; done',
                             '; '.join(f'A=/tmp/{n}' for n in range(65)) + '; rm -rf "$A"',
                             '; '.join(f'A=/tmp/{n}; B={n}' for n in range(9)) + '; rm -rf "$A/$B"'))
        # An unset name assigned before its first use holds only the assigned values.
        self.assert_passed(('D=/tmp/x; for f in a b; do rm -rf "$D/$f"; done',
                            'OUT=.scratch/logs; pytest > "$OUT/$(date +%s).log"'))
        # A `VAR=x cmd` prefix leaves the environment value in cmd's own words.
        self.assert_refused(('HOME=/tmp rm -rf "$HOME/.claude/projects"', 'HOME=/tmp rm -rf "$HOME"',
                             'D=/tmp/x rm -rf "$D" "$HOME/.claude/projects"'))
        # An unset name stays empty unless a plain top-level assignment runs first, so `"$D"/*` can be `/*`.
        self.assert_refused(('D=/tmp/build rm -rf "$D"/*', 'D=/tmp/build make; rm -rf "$D"/*',
                             '[ -n "$CI" ] && D=/tmp/ci; rm -rf "$D"/*', '(D=/tmp/build; make); rm -rf "$D"/*',
                             'if [ -n "$CI" ]; then make; D=/tmp/ci; fi; rm -rf "$D"/*',
                             '`D=/tmp/build`; rm -rf "$D"/*', "if 'true'; then D=/tmp/x; fi; rm -rf \"$D\"/*",
                             "if true; then 'fi'; D=/tmp/x; fi; rm -rf \"$D\"/*",
                             'f() { local D=/tmp/x; }; rm -rf "$D"/*', 'f(){ local D=/tmp/x; }; rm -rf "$D"/*', "python3 - <<'EOF'\nmain()\nEOF\nrm -rf ~/.claude/projects/x", 'f( ) { D=/tmp/x; }; rm -rf "$D"/*', 'function f(){ D=/tmp/x; }; rm -rf "$D"/*', 'function f { :; D=/tmp/x; }; rm -rf "$D"/*',
                             'local D=/tmp/x; rm -rf "$D"/*'))

    def test_claude_config_dir_names_the_folder(self):
        config = self.home / 'config'
        (config / 'projects/-repo').mkdir(parents=True)
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(config)}):
            self.assert_refused((f'rm -rf {config}/projects/-repo', 'rm -rf "$CLAUDE_CONFIG_DIR/projects/-repo"',
                                 f'find {config} -name x -delete'))

    def test_reads_and_copies_out_pass(self):
        reads = [command.format(p=self.output, projects=self.home / '.claude/projects', repo=self.repo) for command in (
            'cat {p}', 'head -n 5 {p}', 'tail -n 5 {p}', 'less {p}', 'grep -n x {p}', 'rg x {projects}',
            'ls -la {projects}', "find {projects} -name '*.txt'", 'find ~/.claude/projects -type f -print',
            'cp {p} {repo}/copy.txt', 'cp -r ~/.claude/projects/-repo {repo}/backup', 'cat {p} > {repo}/copy.txt',
            "python3 -c \"print(open('{p}').read())\"", 'python3 {repo}/read.py {p}', 'wc -l {p}',
            'find {projects} -exec cat {{}} \\;', 'ln -s {p} {repo}/link', 'mv {repo}/a {repo}/b')]
        self.assert_passed(reads)
        self.assert_passed(('cat out.txt', 'ls 2>&1', 'grep -r x . >&2'), cwd=self.results)

    def test_ordinary_writes_outside_the_folder_pass(self):
        self.assert_passed(('rm -rf build', 'rm -f "$out"', 'echo x > "$out"', 'make test 2>&1 | tail -5',
                            "find . -name '*.pyc' -delete", 'rm -rf "$TMPDIR/x"', 'cp x ~/', 'mv x ~/.claude/',
                            'cd /tmp && rm -rf build', 'D=/tmp/x; rm -rf "$D/y"', 'export D=/tmp/x && rm -rf "$D"/y',
                            'cd /tmp && D=/tmp/x && rm -rf "$D"', 'PATH="$HOME:$PATH:${PATH}:/x" make -e x > /tmp/log'))
        # A live Slack reply: an unresolved `$D` target beside a plugin cache path below the config folder.
        reply = ('D=/tmp/bc-b8fed386cf1140feb14f425e6331ee41; mkdir -p $D; printf \'%s\\n\' "good call!" '
                 '> $D/khuong-ci-wait.txt; S=/home/miguel/.claude/plugins/cache/better-plugin/chief-of-chiefs/2.1.23/'
                 'skills/run/scripts; COC_CONFIG=/home/miguel/.vk-worktrees/.bettercoding-workspaces/'
                 'b8fe-chief-coc-27-oct/.scratch/coc/config.json python3 $S/slack_post.py --channel C0AJ7696W1F '
                 '--thread-ts 1796441543.479069 --text-file $D/khuong-ci-wait.txt')
        self.assert_passed((reply, reply.replace('/home/miguel', str(self.home)), reply.replace('/home/miguel', '~')))

    def test_write_and_edit_tools_are_not_changed(self):
        memory = str(self.home / '.claude/projects/-repo/memory/MEMORY.md')
        for caller in ('', 'ship:driver'):
            with self.subTest(caller=caller):
                self.assertEqual(self.decision({'file_path': memory, 'content': 'x'}, caller=caller, tool='Write'), {})
                self.assertEqual(self.decision({'file_path': memory, 'old_string': 'x', 'new_string': 'y'},
                                               caller=caller, tool='Edit'), {})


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


class WriterRowLookupTests(unittest.TestCase):
    """The driver's row lookup names a Bash form that every writer seat runs and the hook admits."""

    def test_row_lookup_names_a_bash_form_every_writer_seat_runs(self):
        agents = HOOK.parents[1] / 'agents'
        retry_rule = HOOK.parents[1] / 'skills/ship/references/owner-decisions.md'
        # Some hosts expose no Grep or Glob tool; every writer seat has Bash.
        for path in (agents / 'driver.md', retry_rule):
            for line in path.read_text().splitlines():
                if re.search(r'(?i)\brows?\b', line):
                    with self.subTest(path=path.name, line=line[:60]):
                        self.assertNotRegex(line, r'\b(?:Grep|Glob)\b')
        self.assertIn('[row lookup](../../../agents/driver.md#lane-owned-row-route) `grep -n -F` form',
                      retry_rule.read_text())
        sentence = next(line for line in (agents / 'driver.md').read_text().splitlines()
                        if line.startswith('The writer finds a named row'))
        form = "grep -n -F -e 'id = \"<ID>\"' -- <row file>"
        self.assertIn(f'`{form}`', sentence)
        seats = sorted(agents.glob('writer--*.md'))
        self.assertTrue(seats)
        with tempfile.TemporaryDirectory() as temporary:
            row_file = Path(temporary).resolve() / 'tests/mutation/rows.toml'
            row_file.parent.mkdir(parents=True)
            row_file.write_text('[[row]]\nid = "R1"\nclaim = "a"\n\n[[row]]\nid = "R12"\nclaim = "b"\n')
            command = form.replace('<ID>', 'R1').replace('<row file>', str(row_file))
            env = {**os.environ, 'HOME': temporary, 'XDG_STATE_HOME': temporary + '/state'}
            for seat in seats:
                front = seat.read_text().split('---')[1]
                with self.subTest(seat=seat.name):
                    self.assertNotRegex(front, r'(?m)^disallowedTools:.*\bBash\b')
                    self.assertNotRegex(front, r'(?m)^tools:(?!.*\bBash\b)')
                    result = hook('pre', {'cwd': temporary, 'agent_type': 'ship:' + seat.stem, 'agent_id': 'w1',
                                          'tool_name': 'Bash', 'tool_input': {'command': command}}, env)
                    self.assertFalse(denied(result), result)
            # The output is the one `id` line and its number, with no other row text.
            output = subprocess.run(shlex.split(command), capture_output=True, text=True, check=True).stdout
            self.assertEqual(output, '2:id = "R1"\n')


class RowCustodyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.home / 'state')}))
        self.enterContext(patch.object(ultraship, 'STATE', self.home / 'state/ultraship'))
        self.record = ultraship.STATE / 'row-custody/w1.json'
        self.record.parent.mkdir(parents=True)
        self.row = self.home / 'repo/tests/mutation/rows.toml'
        self.row.parent.mkdir(parents=True)
        self.row.touch()
        self.decision = self.home / '.vk-worktrees/.bettercoding-workspaces/w/.scratch/coc/rows/decision.json'
        self.decision.parent.mkdir(parents=True)
        self.pr = 'https://github.com/o/r/pull/42'
        self.decision.write_text(json.dumps({'pr_url': self.pr}))
        self.decision.chmod(0o400)
        digest = hashlib.sha256(self.decision.read_bytes()).hexdigest()
        self.fields = {'pr': self.pr, 'agent_id': 'w1', 'row_file': str(self.row),
                       'decision': str(self.decision), 'decision_sha256': digest, 'expires_at': self.expiry(600)}
        tool = HOOK.parents[1] / 'skills/ship/scripts/row_conflict.py'
        self.command = (f'python3 -I {tool} custody {self.row} {"a" * 64} --pr {self.pr} '
                        f'--decision {self.decision} --decision-sha256 {digest}')

    def expiry(self, seconds):
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + seconds))

    def admit(self, **fields):
        self.record.write_text(json.dumps({**self.fields, **fields}))
        self.record.chmod(0o600)

    def refused(self, command=None, caller='ship:writer--opus', tool='Bash'):
        event = {'tool_name': tool, 'agent_type': caller, 'agent_id': 'w1', 'cwd': str(self.home),
                 'tool_input': {'command': command or self.command} if tool == 'Bash' else {'file_path': str(self.record)}}
        with redirect_stdout(io.StringIO()) as output:
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return denied(json.loads(output.getvalue() or 'null'))

    def test_only_the_admitted_writer_and_exact_command_pass(self):
        self.admit()
        self.assertFalse(self.refused())
        for caller in ('', 'ship:driver', 'ship:reviewer--opus', 'writer--opus'):
            with self.subTest(caller=caller):
                self.assertTrue(self.refused(caller=caller))
        for command in (self.command + ' && true', self.command + ' --hunk 1=both', self.command[:-1],
                        self.command.replace(' -I ', ' '), self.command.replace('--decision ', '--patch '),
                        self.command.replace(str(self.decision), 'decision.json'),
                        self.command.replace(' --decision ', '  --decision '),
                        self.command.replace('/rows/', '/rows/../rows/')):
            with self.subTest(command=command):
                self.assertTrue(self.refused(command))

    def test_custody_refuses_another_pr(self):
        other = 'https://github.com/o/r/pull/43'
        self.admit(pr=other)
        self.assertTrue(self.refused())
        self.assertTrue(self.refused(self.command.replace(self.pr, other)))
        self.admit()
        self.assertTrue(self.refused(self.command.replace(self.pr, other)))
        self.assertTrue(self.refused(self.command.replace(f' --pr {self.pr}', '')))

    def test_continued_resolver_name_requires_a_literal_command(self):
        command = self.command.replace('row_conflict.py', 'row_con\\\nflict.py')
        self.assertTrue(self.refused(command))
        self.admit()
        self.assertTrue(self.refused(command))

    def test_admission_record_is_private_current_and_matches(self):
        self.assertTrue(self.refused())
        for fields in ({'agent_id': 'other'}, {'expires_at': self.expiry(-1)}, {'expires_at': self.expiry(15000)},
                       {'decision_sha256': '0' * 64}, {'decision': str(self.row)}, {'row_file': str(self.decision)},
                       {'extra': True}):
            with self.subTest(field=next(iter(fields))):
                self.admit(**fields)
                self.assertTrue(self.refused())
        self.admit()
        for mode in (0o620, 0o604):
            self.record.chmod(mode)
            self.assertTrue(self.refused())
        for tool in ('Read', 'Write', 'Edit'):
            self.assertTrue(self.refused(tool=tool))
            self.assertFalse(self.refused(tool=tool, caller='ship:driver'))
        self.assertTrue(self.refused('cat ' + str(self.record)))


class PrStateReadTests(unittest.TestCase):
    """The shared PR reader and the waits built on it pass every Bash guard. For a writer, the GitHub read-only rule
    refuses `gh-wait` only in the variable-path form; the literal-path form passes."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.home / 'state')}))
        self.enterContext(patch.object(ultraship, 'STATE', self.home / 'state/ultraship'))

    def decision(self, command, agent_type):
        event = {'tool_name': 'Bash', 'agent_type': agent_type, 'tool_input': {'command': command},
                 'cwd': str(self.home)}
        with redirect_stdout(io.StringIO()) as output:
            try:
                ultraship.guarded_pre(event)
            except SystemExit as error:
                self.assertEqual(error.code, 0)
        return json.loads(output.getvalue() or '{}').get('hookSpecificOutput', {})

    def test_reader_and_waits_are_allowed(self):
        scripts = '"${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts'
        reads = (f'python3 {scripts}/pr_state.py" snapshot https://github.com/o/r/pull/7',
                 f'python3 {HOOK.parents[1]}/skills/ship/scripts/pr_state.py snapshot 7',
                 f'PR_STATE_SOURCE=github python3 {scripts}/pr_state.py" snapshot https://github.com/o/r/pull/7',
                 f'python3 {scripts}/pr_state.py" required o/r main',
                 'bash "${CLAUDE_SKILL_DIR}/scripts/threads.sh" 7')
        waits = (f'bash {scripts}/gh-wait" checks https://github.com/o/r/pull/7 600 5400',
                 f'GH_WAIT_TIMEOUT=1500 bash {scripts}/gh-wait" check 7 better-review/review '
                 '--after 2026-12-07T05:00:00Z',
                 f'bash {scripts}/gh-wait" merged https://github.com/o/r/pull/7',
                 f'bash {HOOK.parents[1]}/skills/ship/scripts/gh-wait merged https://github.com/o/r/pull/7',
                 f'bash {scripts}/watch-checks.sh" https://github.com/o/r/pull/7 0 0')
        for agent_type in ('', 'ship:driver', 'ship:writer--opus', 'ship:reviewer--opus', 'ship:triage--opus'):
            for command in reads + waits:
                with self.subTest(agent_type=agent_type, command=command):
                    result = self.decision(command, agent_type)
                    if agent_type.startswith('ship:writer') and '/gh-wait"' in command:
                        # The writer GitHub read-only rule refuses a command whose `gh-wait` word sits next to an
                        # unexpanded variable path; the same wait with a literal path passes the hook.
                        self.assertEqual(result.get('permissionDecision'), 'deny', result)
                    else:
                        self.assertEqual(result, {})



if __name__ == '__main__':
    unittest.main()

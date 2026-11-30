#!/usr/bin/env python3
"""Ultraship hooks. Usage: ultraship.py pre|subagent-stop|stop|compact < hook-input.json"""
import ast
import calendar
import errno
import fcntl
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import posixpath
import pwd
import re
import shlex
import stat
import subprocess
import sys
import time
import traceback
import unicodedata
import urllib.parse
import uuid
from collections import Counter, deque
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

STATE = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'ultraship'
RESEARCH_BUDGET = 40
ROW_REVIEW_PR = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/\d+', re.ASCII)
ROW_REVIEW_MAX_AHEAD = 4 * 3600
PROTECTED_ROW = r'(?<![\w.-])tests/mutation(/|$)'
ROW_RECORD_FOLDERS = ('row-review', 'row-reanchor')
DISCOVERY = re.compile(r'^(Read|Grep|Glob|LSP|WebFetch|WebSearch|mcp__fff__\w+)$')
# ponytail: a command-string match, so a writer can still reach these through a script it writes,
# an alias or function, `eval`, or encoded text such as `$'\x70ush'` or base64.
# Upgrade path: run writers in a sandbox without push credentials.
# Quoted commit messages containing `git push` are denied by the nested token scan.
WRITER_BASH = re.compile(r"""(^|[;&|(`\s])(
    gh\s+(pr\s+(create|merge|ready|close|edit|comment|review)|release|workflow\s+run|repo\s+(create|delete|edit)) |
    (npm|pnpm|yarn|bun)\s+publish | cargo\s+publish | twine\s+upload | gem\s+push |
    terraform\s+(apply|destroy) | kubectl\s+(apply|delete|rollout) | helm\s+(install|upgrade|uninstall) |
    vercel(\s+\S+)*\s+--prod | vercel\s+deploy | wrangler\s+(deploy|publish) | fly(ctl)?\s+deploy | docker\s+push
)\b""", re.X)
# Git subcommands and executables that write refs on a remote.
REMOTE_WRITERS = {'push', 'send-pack', 'http-push'}
REMOTE_WRITER_NAMES = {f'git-{name}' for name in REMOTE_WRITERS}
# Commands that run their first non-option, non-assignment argument, and the options that take a value.
WRAPPERS = {'env': {'-u', '--unset', '-C', '--chdir', '-S', '--split-string'}, 'command': set(),
            'exec': {'-a'}, 'nice': {'-n', '--adjustment'}, 'nohup': set(),
            'timeout': {'-s', '--signal', '-k', '--kill-after'},
            'xargs': {'-a', '--arg-file', '-d', '--delimiter', '-E', '-e', '-I', '-i', '-L', '-l', '-n',
                      '--max-args', '-P', '--max-procs', '-s', '--max-chars'},
            'sudo': {'-u', '--user', '-g', '--group', '-h', '--host', '-p', '--prompt', '-C', '--close-from',
                     '-U', '--other-user', '-r', '--role', '-t', '--type', '-D', '--chdir', '-R', '--chroot',
                     '-T', '--command-timeout'}}


def alias_runs_writer(setting):
    """Whether a `-c` setting defines an alias that runs a shell command or names a remote writer."""
    key, _, value = setting.partition('=')
    return key.lower().startswith('alias.') and (
        value.lstrip().startswith('!') or any(word in value for word in REMOTE_WRITERS))
GH_METHOD = re.compile(r'^(?:--method(?:=(.*))?|-[ip]*X(.*))$')
GH_FIELD = re.compile(r'^(?:--(?:field|raw-field|input)(?:=.*)?|-[ip]*[fF].*)$')
HARNESS_PATH = re.compile(r'(^|/)\.claude/settings[^/]*\.json$')
# The shape names only plain git calls, so it never runs a file a denied script wrote.
GIT_COMMIT_SHAPE = (' Resend with this shape: check state with separate plain `git rev-parse HEAD` and '
                    '`git status --porcelain` calls, then run the plain `git add -- <paths> && git commit -m <message>` '
                    'call alone, with no interpreter heredoc in it.')
LEDGER_ROLES = re.compile(r'^(ship:)?(reviewer|triage|verifier)--')


# Only these public entry points qualify as file-editing data; modules also expose executable internals.
INERT_MEMBERS = {
    're': {'sub', 'compile', 'search', 'fullmatch', 'findall', 'escape'},
    'json': {'loads', 'dumps', 'load', 'dump'},
    'tomllib': {'loads'},
    'textwrap': {'dedent'},
    'difflib': {'unified_diff', 'SequenceMatcher'},
    'hashlib': {'sha256'},
    'collections': {'Counter', 'defaultdict', 'deque'},
    'itertools': {'chain', 'islice', 'product', 'permutations', 'combinations'},
    'string': {'ascii_letters', 'ascii_lowercase', 'ascii_uppercase', 'digits', 'hexdigits', 'punctuation'},
    'math': {'ceil', 'floor', 'sqrt', 'isfinite', 'isclose'},
    'pathlib': {'Path'},
}
# A `Path` may only read, test, delete or write its own literal path; its other methods rename, link or open files.
PATH_METHODS = {'read_text', 'read_bytes', 'exists', 'write_text', 'unlink'}
LOADABLE = re.compile(r'\.(?:py[cdiow]?|pth|so)(?:$|[^A-Za-z0-9])', re.I)
INERT_ATTRIBUTES = {
    'Path', 'read_text', 'read_bytes', 'write_text', 'exists', 'open', 'read', 'write', 'close', 'name', 'parent', 'with_suffix',
    'replace', 'split', 'rsplit', 'join', 'strip', 'lstrip', 'rstrip', 'splitlines', 'startswith', 'endswith',
    'find', 'index', 'count', 'lower', 'upper', 'encode', 'decode', 'append', 'extend', 'insert', 'pop', 'get',
    'items', 'keys', 'values', 'group', 'groups', 'sub', 'compile', 'search', 'fullmatch', 'findall', 'escape',
    'loads', 'dumps', 'load', 'dump', 'dedent', 'sha256', 'hexdigest', 'unlink',
}
ISOLATED_ATTRIBUTES = INERT_ATTRIBUTES | {'parents', 'chmod', 'mkdir'}
READ_ONLY_COMMANDS = {'sed', 'grep', 'head', 'tail', 'cat', 'wc', 'diff', 'echo', 'ls', 'true', 'date'}
READ_ONLY_STARTS = {'cat', 'grep', 'head', 'tail', 'ls', 'wc', 'diff', 'cd', 'git'}
REFLECTION = {'eval', 'exec', 'compile', 'getattr', 'setattr', 'delattr', 'globals', 'locals', 'vars', 'breakpoint',
              'help', 'input'}


def inert_python(body, isolated=False):
    """Whether Python only computes and edits files: literal paths normally, resolved paths in isolated mode."""
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return False
    # Imports run before any statement can write a file, so the script never imports a module it wrote itself.
    leading = set()
    for statement in tree.body:
        if not isinstance(statement, (ast.Import, ast.ImportFrom)):
            break
        leading.add(statement)
    modules = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node not in leading:
            return False
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in INERT_MEMBERS:
                    return False
                modules[alias.asname or alias.name] = alias.name
        if isinstance(node, ast.ImportFrom) and (
                node.level or node.module not in INERT_MEMBERS
                or any(alias.name not in INERT_MEMBERS[node.module] for alias in node.names)
                # `inert_paths` finds a `Path` by its name, so it must keep that name.
                or node.module == 'pathlib' and any(alias.asname not in (None, 'Path') for alias in node.names)):
            return False
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            if (isinstance(child, ast.Name) and child.id in modules
                    and not (isinstance(parent, ast.Attribute) and parent.value is child)):
                return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and (node.id in REFLECTION or node.id.startswith('__')):
            return False
        if isinstance(node, ast.Attribute):
            if node.attr not in (ISOLATED_ATTRIBUTES if isolated else INERT_ATTRIBUTES):
                return False
            if (isinstance(node.value, ast.Name) and node.value.id in modules
                    and node.attr not in INERT_MEMBERS[modules[node.value.id]]):
                return False
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            # A dunder attribute path (`0.__globals__`, `[__x`) or a bare dunder name can reach reflection through
            # format fields; other text that mentions a dunder, such as `import __main__`, is file text.
            if protected_text(node.value):
                return False
        if isinstance(node, ast.Match):
            return False
    # The interpreter imports modules from the current folder (Python 3.13 imports `traceback` on any uncaught
    # error), so a write must name a literal path that Python cannot load.
    # A name keeps its literal only when nothing else in the script binds it.
    bound = [node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)]
    bound += [node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)]
    bound += [name for node in ast.walk(tree) if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names]
    bound += [node.name for node in ast.walk(tree) if isinstance(
        node, (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name]
    bound += [(alias.asname or alias.name).split('.')[0] for node in ast.walk(tree)
              if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
    if isolated:
        return isolated_writes(tree, bound)
    literals, assigned = {}, {}
    for statement in tree.body:
        if (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)):
            name = statement.targets[0].id
            value = statement.value
            text = value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None
            assigned.setdefault(name, []).append(text)
            literals[name] = text if bound.count(name) == 1 else None
    calls = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == 'open' and id(node) not in calls:
            return False
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'open':
            if (any(isinstance(argument, ast.Starred) for argument in node.args)
                    or any(keyword.arg not in {'mode', 'encoding', 'newline', 'errors'} for keyword in node.keywords)):
                return False
            modes = [*node.args[1:2], *(keyword.value for keyword in node.keywords if keyword.arg == 'mode')]
            if not modes:
                continue
            if all(isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) <= set('rbt')
                   for mode in modes):
                continue
            target = node.args[0] if node.args else None
            # A name may hold several literal paths in turn, so a write through it needs every one to be writable.
            paths = ([target.value] if isinstance(target, ast.Constant) else
                     assigned.get(target.id) if isinstance(target, ast.Name)
                     and bound.count(target.id) == len(assigned.get(target.id, ())) else None)
            if not paths or not all(writable(path) for path in paths):
                return False
    return inert_paths(tree, literals, bound)


def git_read_argv(argv):
    """Return the refusal rule for a literal Git argv, or an empty string for a safe read."""
    if not argv or argv[0] != 'git':
        return 'literal git read argv'
    words, fsmonitor = argv[1:], False
    while words and words[0].startswith('-'):
        if len(words) < 2:
            return 'literal git read global options'
        option, value = words[:2]
        if option == '-c' and value == 'core.fsmonitor=false':
            fsmonitor = True
        elif option != '-C' or value.startswith('-'):
            return 'literal git read global options'
        words = words[2:]
    if not words:
        return 'literal git read subcommand'
    subcommand, arguments = words[0], words[1:]
    options = {
        'rev-parse': {'--verify', '--short', '--abbrev-ref', '--symbolic-full-name', '--show-toplevel', '--git-dir', '-q'},
        'branch': {'--show-current'},
        'diff': {'--cached', '--staged', '--name-only', '--name-status', '--numstat', '--stat', '-z',
                 '--no-ext-diff', '--no-textconv'},
        'show': set(),
        'status': {'--porcelain', '--short', '-s', '-z', '-b', '--branch'},
        'ls-files': {'-z', '-s', '--stage', '--cached'},
    }
    if subcommand not in options:
        return 'literal git read subcommand'
    if subcommand in {'rev-parse', 'diff', 'show', 'status', 'ls-files'} and not fsmonitor:
        return 'git read requires -c core.fsmonitor=false (fsmonitor rule)'
    separator = arguments.index('--') if '--' in arguments else len(arguments)
    option_words = arguments[:separator]
    positional = [word for word in option_words if not word.startswith('-')] + arguments[separator + 1:]
    if (any(word.startswith('-') and word not in options[subcommand] for word in option_words)
            or any(word.startswith('-') for word in positional)):
        return 'literal git read options: ' + next((
            word for word in arguments if word.startswith('-') and word != '--'
            and (word not in options[subcommand] or word in positional)), '--')
    if subcommand == 'branch' and arguments != ['--show-current']:
        return 'literal git read branch options'
    if subcommand == 'diff' and not (
            {'--name-only', '--name-status'} & set(option_words)
            or {'--numstat', '--stat'} & set(option_words) and '--no-textconv' in option_words):
        return 'literal git read diff output'
    if subcommand == 'show' and ('--' in arguments or not positional
                                 or any(':' not in word or word.startswith(':/') for word in positional)):
        return 'literal git read show object'
    return ''


def literal_git_read_python(body, reasons=None):
    """Whether a body uses subprocess only for checked literal Git reads and writes no file."""
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return False
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    bound = [node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)]
    bound += [node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)]
    bound += [name for node in ast.walk(tree) if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names]
    bound += [node.name for node in ast.walk(tree) if isinstance(
        node, (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name]
    bound += [(alias.asname or alias.name).split('.')[0] for node in ast.walk(tree)
              if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
    literals = {node.targets[0].id: node.value.value for node in tree.body
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and bound.count(node.targets[0].id) == 1 and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)}

    def word(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return literals.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = word(node.left), word(node.right)
            if left is not None and right is not None:
                return left + right
        return None

    imports, calls, helpers = [], set(), {}
    for statement in tree.body:
        if not isinstance(statement, (ast.Import, ast.ImportFrom)):
            break
        if isinstance(statement, ast.Import) and any(alias.name == 'subprocess' for alias in statement.names):
            if len(statement.names) != 1 or statement.names[0].asname:
                return False
            imports.append(statement)
    if len(imports) != 1 or bound.count('subprocess') != 1:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Name) or node.id != 'subprocess':
            continue
        attribute = parents.get(node)
        call = parents.get(attribute)
        if not (isinstance(attribute, ast.Attribute) and attribute.value is node
                and attribute.attr in {'check_output', 'run'} and isinstance(call, ast.Call) and call.func is attribute
                and len(call.args) == 1 and isinstance(call.args[0], ast.List)
                and all(k.arg == 'text' and isinstance(k.value, ast.Constant) and type(k.value.value) is bool
                        for k in call.keywords) and len(call.keywords) <= 1):
            return False
        calls.add(call)
    if not calls:
        return False
    for call in calls:
        elements = call.args[0].elts
        if not elements or not isinstance(elements[0], ast.Constant) or elements[0].value != 'git':
            return False
        owner = parents.get(call)
        helper = parents.get(owner)
        if isinstance(owner, ast.Return):
            if not (isinstance(helper, ast.FunctionDef) and helper in tree.body and helper.body == [owner]
                    and not helper.decorator_list and not helper.returns and not getattr(helper, 'type_params', [])
                    and not helper.args.posonlyargs and not helper.args.args and not helper.args.kwonlyargs
                    and not helper.args.defaults and not helper.args.kw_defaults and not helper.args.kwarg
                    and helper.args.vararg and not helper.args.vararg.annotation and bound.count(helper.name) == 1):
                return False
            helpers[helper.name] = helper
        else:
            helper = None
        starred = [node for node in elements if isinstance(node, ast.Starred)]
        if (helper or starred) and not (helper and len(starred) == 1 and elements[-1] is starred[0]
                            and isinstance(starred[0].value, ast.Name)
                            and starred[0].value.id == helper.args.vararg.arg):
            return False
        prefix = elements[:-1] if starred else elements
        # Global options and the subcommand remain literal; only -C may reference a fixed module string.
        cursor = 1
        while cursor < len(prefix) and isinstance(prefix[cursor], ast.Constant) and prefix[cursor].value in {'-C', '-c'}:
            if cursor + 1 >= len(prefix):
                return False
            value = prefix[cursor + 1]
            if not (isinstance(value, ast.Constant) or prefix[cursor].value == '-C' and isinstance(value, ast.Name)):
                return False
            cursor += 2
        if cursor < len(prefix) and not isinstance(prefix[cursor], ast.Constant):
            return False
        uses = []
        if helper:
            for node in ast.walk(tree):
                if not isinstance(node, ast.Name) or node.id != helper.name:
                    continue
                use = parents.get(node)
                if not (isinstance(use, ast.Call) and use.func is node and not use.keywords
                        and not any(isinstance(arg, ast.Starred) for arg in use.args)):
                    return False
                uses.append(use)
        else:
            uses = [None]
        for use in uses:
            effective = prefix + (use.args if use is not None else [])
            if len(effective) <= cursor or not isinstance(effective[cursor], ast.Constant):
                return False
            argv = [word(node) for node in effective]
            if any(value is None for value in argv):
                return False
            index = 1
            while index < len(argv) and argv[index].startswith('-'):
                if (index + 1 >= len(argv) or not isinstance(effective[index], ast.Constant)
                        or not (isinstance(effective[index + 1], ast.Constant)
                                or argv[index] == '-C' and isinstance(effective[index + 1], ast.Name))):
                    return False
                index += 2
            if index >= len(effective) or not isinstance(effective[index], ast.Constant):
                return False
            reason = git_read_argv(argv)
            if reason:
                if reasons is not None:
                    reasons.append(reason)
                return False
        if helper and not uses:
            return False
    # Remove only the proved calls and helpers, then apply the existing inert checks to all remaining code.
    class RemoveReads(ast.NodeTransformer):
        def visit_Call(self, node):
            return ast.copy_location(ast.Constant(value=''), node) if node in calls or (
                isinstance(node.func, ast.Name) and node.func.id in helpers) else self.generic_visit(node)

    tree.body = [node for node in tree.body if node not in imports and node not in helpers.values()]
    tree = RemoveReads().visit(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (node.attr in {'write', 'write_text', 'unlink', 'replace', 'chmod', 'mkdir'}
                                               or isinstance(node.ctx, (ast.Store, ast.Del))):
            return False
        if isinstance(node, ast.Call) and (getattr(node.func, 'id', None) == 'open'
                                          or getattr(node.func, 'attr', None) == 'open'):
            offset = 1 if isinstance(node.func, ast.Name) else 0
            modes = [*node.args[offset:offset + 1], *(k.value for k in node.keywords if k.arg == 'mode')]
            if any(not isinstance(mode, ast.Constant) or not isinstance(mode.value, str)
                   or not set(mode.value) <= set('rbt') for mode in modes):
                return False
    return inert_python(ast.unparse(tree))


def resolved_path(node, assigned, depth=0):
    if depth >= 16:
        return None
    resolve = lambda value: resolved_path(value, assigned, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in assigned:
        return resolve(assigned[node.id])
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {'Path', 'str'}
            and len(node.args) == 1 and not node.keywords):
        path = resolve(node.args[0])
        return str(PurePosixPath(path)) if path is not None and node.func.id == 'Path' else path
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = resolve(node.left), resolve(node.right)
        if left is not None and right is not None:
            return str(PurePosixPath(left) / right)
    if isinstance(node, ast.Attribute) and node.attr == 'parent':
        path = resolve(node.value)
        if path is not None:
            return str(PurePosixPath(path).parent)
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute)
            and node.value.attr == 'parents' and isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is int):
        path = resolve(node.value.value)
        if path is not None:
            try:
                return str(PurePosixPath(path).parents[node.slice.value])
            except IndexError:
                return None
    return None


def isolated_writes(tree, bound):
    path_imports = sum(alias.name == 'Path' and alias.asname in (None, 'Path')
                       for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == 'pathlib'
                       for alias in node.names)
    if bound.count('Path') != path_imports or 'str' in bound or 'open' in bound:
        return False
    assigned = {node.targets[0].id: node.value for node in tree.body
                if isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and bound.count(node.targets[0].id) == 1}
    calls = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    targets = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            return False
        if isinstance(node, ast.Name) and node.id == 'open' and id(node) not in calls:
            return False
        # A method read off the class (`Path.open('t', 'w')`, `c.replace(src, dst)`) takes the path as its first
        # argument, so the class is usable only as the callee that builds a path.
        if ((isinstance(node, ast.Name) and node.id == 'Path' or isinstance(node, ast.Attribute) and node.attr == 'Path')
                and id(node) not in calls or isinstance(node, ast.Name) and node.id == 'type'):
            return False
        if isinstance(node, ast.Attribute) and node.attr in {
                'write_text', 'chmod', 'mkdir', 'unlink', 'open', 'replace'} and id(node) not in calls:
            return False
        if not isinstance(node, ast.Call):
            continue
        builtin_open = isinstance(node.func, ast.Name) and node.func.id == 'open'
        method = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if builtin_open or method == 'open':
            if (any(isinstance(argument, ast.Starred) for argument in node.args)
                    or any(keyword.arg not in {'mode', 'encoding', 'newline', 'errors'} for keyword in node.keywords)):
                return False
            # Called on the class (`Path.open`, an alias, `type(...)`), the first argument is the path, not the mode.
            if not builtin_open and len(node.args) > 1:
                return False
            offset = 1 if builtin_open else 0
            modes = [*node.args[offset:offset + 1],
                     *(keyword.value for keyword in node.keywords if keyword.arg == 'mode')]
            if all(isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) <= set('rbt')
                   for mode in modes):
                continue
            target = (node.args[0] if node.args else None) if builtin_open else node.func.value
            targets.append(target)
        elif method in {'write_text', 'chmod', 'mkdir', 'unlink'}:
            targets.append(node.func.value)
        elif method == 'replace':
            if node.keywords or any(isinstance(argument, ast.Starred) for argument in node.args):
                return False
            if len(node.args) == 1:
                targets.extend((node.func.value, node.args[0]))
    return all(writable(path := resolved_path(target, assigned)) and not protected_text(path) for target in targets)


def writable(path):
    """Whether an inert script may write `path`: a literal that Python cannot import.

    Python can import a module written moments earlier, also while it formats an exception, so no module file
    qualifies; writers edit those with the Edit tool."""
    return isinstance(path, str) and not LOADABLE.search(path)


def protected_text(text):
    return bool(re.search(r'^__|[.\[]__', text) or '.git/' in text or '.git\\' in text or text.endswith('.git'))


def inert_paths(tree, literals, bound):
    """Whether every `Path` is built from one literal and used only as the receiver of `PATH_METHODS`.

    A write needs a `writable` path, the same rule as `open`. A name may hold several paths in turn; a write through
    it needs every one of them to be writable."""
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def used(node, paths):
        attribute = parents.get(node)
        call = parents.get(attribute)
        if not (isinstance(attribute, ast.Attribute) and attribute.value is node and attribute.attr in PATH_METHODS
                and isinstance(call, ast.Call) and call.func is attribute):
            return False
        if attribute.attr != 'write_text':
            return True
        return (len(call.args) == 1 and not isinstance(call.args[0], ast.Starred)
                and all(keyword.arg in {'encoding', 'errors', 'newline'} for keyword in call.keywords)
                and all(writable(path) for path in paths))

    def literal_strings(node):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and all(
                isinstance(value, ast.Constant) and isinstance(value.value, str) for value in node.elts):
            return {value.value for value in node.elts}
        return None

    def loop_values(node, literal_only=False):
        loop = parents.get(node)
        while loop is not None and not isinstance(loop, ast.For):
            if isinstance(loop, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
                                 ast.comprehension, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                return None
            loop = parents.get(loop)
        if loop is None:
            return None
        child = node
        while parents.get(child) is not loop:
            child = parents.get(child)
        if child not in loop.body:
            return None
        target = loop.target
        iterator = loop.iter
        items = (isinstance(iterator, ast.Call) and isinstance(iterator.func, ast.Attribute)
                 and iterator.func.attr == 'items')
        if items:
            if not isinstance(target, ast.Tuple) or len(target.elts) != 2:
                return None
            target = target.elts[0]
        if not isinstance(target, ast.Name) or target.id != node.id:
            return None
        targets = [child for statement in ast.walk(tree) if isinstance(statement, ast.For)
                   for child in ast.walk(statement.target) if isinstance(child, ast.Name) and child.id == node.id]
        if bound.count(node.id) != len(targets) or any(isinstance(child.ctx, ast.Load) for child in targets):
            return None
        for child in ast.walk(loop):
            if (isinstance(child, ast.Name) and child.id == node.id and child is not target
                    and not isinstance(child.ctx, ast.Load)
                    or isinstance(child, ast.arg) and child.arg == node.id
                    or isinstance(child, (ast.Global, ast.Nonlocal)) and node.id in child.names
                    or isinstance(child, (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and child.name == node.id
                    or isinstance(child, (ast.Import, ast.ImportFrom)) and any(
                        (alias.asname or alias.name).split('.')[0] == node.id for alias in child.names)):
                return None
        values = literal_strings(iterator)
        if values is not None or literal_only:
            return values
        if isinstance(iterator, ast.Call):
            if (iterator.args or iterator.keywords or not isinstance(iterator.func, ast.Attribute)
                    or iterator.func.attr not in {'items', 'keys'}):
                return None
            iterator = iterator.func.value
        if not isinstance(iterator, ast.Name):
            return None
        return dict_keys(iterator.id)

    def key_values(node, depth=0):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            values = loop_values(node, literal_only=True)
            return values if values and len(values) <= 256 else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and depth < 8:
            left, right = key_values(node.left, depth + 1), key_values(node.right, depth + 1)
            if left and right:
                values = set()
                for a in left:
                    for b in right:
                        value = a + b
                        if value not in values and len(values) == 256:
                            return None
                        values.add(value)
                return values
        return None

    def dict_keys(name):
        assignments = [statement for statement in tree.body if isinstance(statement, ast.Assign)
                       and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name)
                       and statement.targets[0].id == name and isinstance(statement.value, ast.Dict)]
        if len(assignments) != 1 or bound.count(name) != 1:
            return None
        assignment = assignments[0]
        keys = list(assignment.value.keys)
        for use in ast.walk(tree):
            if not isinstance(use, ast.Name) or use.id != name or use is assignment.targets[0]:
                continue
            parent = parents.get(use)
            if isinstance(parent, ast.Subscript) and parent.value is use and isinstance(parent.ctx, ast.Store):
                if not isinstance(parents.get(parent), ast.Assign):
                    return None
                keys.append(parent.slice)
            elif isinstance(parent, ast.For) and parent.iter is use:
                continue
            elif (isinstance(parent, ast.Attribute) and parent.value is use and parent.attr in {'items', 'keys'}
                  and isinstance(parents.get(parent), ast.Call)):
                call = parents[parent]
                owner = parents.get(call)
                if call.func is not parent or call.args or call.keywords or not isinstance(owner, ast.For) or owner.iter is not call:
                    return None
            else:
                return None
        values = set()
        for key in keys:
            found = key_values(key)
            if not found:
                return None
            values.update(found)
        return values

    def constructed(node):
        argument = node.args[0] if len(node.args) == 1 and not node.keywords else None
        path = (argument.value if isinstance(argument, ast.Constant) and isinstance(argument.value, str) else
                literals.get(argument.id) if isinstance(argument, ast.Name) else None)
        if path is not None:
            return [path]
        # Loop paths need statically known writable values because Python can load a file the script writes.
        values = loop_values(argument) if isinstance(argument, ast.Name) else None
        return list(values) if values and all(
            writable(value) and not protected_text(value) for value in values) else [None]

    imported = sum(alias.name == 'Path' for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom) and node.module == 'pathlib' for alias in node.names)
    holders = {}
    for statement in ast.walk(tree):
        if (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name) and isinstance(statement.value, ast.Call)):
            if statement not in tree.body and not (
                    len(statement.value.args) == 1 and isinstance(statement.value.args[0], ast.Name)
                    and loop_values(statement.value.args[0])
                    and constructed(statement.value) != [None]
                    and bound.count(statement.targets[0].id) == 1):
                continue
            holders.setdefault(statement.targets[0].id, []).append(statement)
    for node in ast.walk(tree):
        named = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None)
        if named != 'Path':
            continue
        call = parents.get(node)
        if not (isinstance(call, ast.Call) and call.func is node) or bound.count('Path') != imported:
            return False
        owner = parents.get(call)
        if (not call.keywords and call.args and isinstance(owner, ast.Attribute) and owner.attr == 'read_bytes'
                and all(isinstance(part, ast.Constant) and isinstance(part.value, str)
                        or isinstance(part, ast.Name) and isinstance(literals.get(part.id), str)
                        for part in call.args)):
            if not used(call, [None]):
                return False
            continue
        if call.keywords or len(call.args) != 1:
            return False
        if isinstance(owner, ast.Attribute):
            if not used(call, constructed(call)):
                return False
            continue
        name = (owner.targets[0].id if isinstance(owner, ast.Assign)
                and owner in holders.get(getattr(owner.targets[0], 'id', None), []) else None)
        # Every binding must construct a checked Path, so each load holds one of those paths.
        assignments = holders.get(name, [])
        if (not name or bound.count(name) != len(assignments)
                or not all(isinstance(assignment.value.func, (ast.Name, ast.Attribute))
                           and getattr(assignment.value.func, 'id', getattr(assignment.value.func, 'attr', None)) == 'Path'
                           for assignment in assignments)):
            return False
        paths = [path for assignment in assignments for path in constructed(assignment.value)]
        if not all(used(load, paths) for load in ast.walk(tree)
                   if isinstance(load, ast.Name) and load.id == name and isinstance(load.ctx, ast.Load)):
            return False
    return True


def outside_single_quotes(command):
    """The shell text outside single quotes, which are literal in every shell.

    A quote inside double quotes or after a backslash opens nothing, so its text stays."""
    kept, single, double, escaped = [], False, False, False
    for char in command:
        if single:
            single = char != "'"
            continue
        if escaped:
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == '"':
            double = not double
        elif char == "'" and not double:
            single = True
            continue
        kept.append(char)
    return ''.join(kept)


def literal_shell_segments(command, *, strict=False):
    """Return literal argv lists and their separators, or None for out-of-scope syntax."""
    # Expansions and redirections can execute or create another program.
    # A backslash, a glob bracket or a quoted operator outside single quotes changes the words the shell runs.
    if (strict and '\x00' in command) or re.search(r"[^\w \t\n./,:=@%+\-'\";&|]", outside_single_quotes(command)):
        return None
    # A quote may only wrap a whole word: the shell joins a quoted span with the text or span beside it, and the
    # non-POSIX lexer below does not. Without backslashes, each span ends at the next matching quote.
    for span in re.finditer(r"'[^']*'|\"[^\"]*\"", command):
        if (span.start() and command[span.start() - 1] not in ' \t\n;&|'
                or span.end() < len(command) and command[span.end()] not in ' \t\n;&|'):
            return None
    try:
        # Non-POSIX tokens keep their quotes, so only an unquoted operator separates commands.
        lexer = shlex.shlex(command.strip(' \t\n') if strict else command,
                            posix=False, punctuation_chars=';&|\n')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        lexer.commenters = ''
        parts, current = [], []
        for token in lexer:
            if token and all(char in ';&|\n' for char in token):
                if (strict and not current) or token not in {';', '&&', '||', '|', '\n'}:
                    return None
                if current:
                    parts.append((current, token))
                    current = []
            else:
                word = shlex.split(token)
                if len(word) != 1 or strict and token.startswith('='):
                    return None
                current.append(word[0])
        if current:
            parts.append((current, ''))
        return parts if not strict or not parts or parts[-1][1] in {'', ';'} else None
    except ValueError:
        return None


def read_only_shell(command):
    parts = literal_shell_segments(command)
    if parts is None:
        return False
    for words, _ in parts:
        if words[0] not in READ_ONLY_COMMANDS:
            return False
        if words[0] == 'sed' and not (
                len(words) >= 3 and words[1] == '-n'
                and re.fullmatch(r'[0-9]+(?:,[0-9]+)?p', words[2])
                and all(not word.startswith('-') for word in words[3:])):
            return False
    return True


# Literal `cd` and `date` steps run no file, so they may lead a Python heredoc; the scan still reads them.
PYTHON_LEAD = r'(?:(?:cd +[\w./-]+|date(?: +[-+\w%:]+)*) +&& +)*'
# A writer may already run `git add` alone, so this lead adds no capability.
GIT_READ_LEAD = r'[ \t]*(?:(?:cd +[\w./-]+|date(?: +[-+\w%:]+)*|git +add +--(?: +[\w./-]+)+) +&& +)*'


def check_only_shell(command):
    """Whether every command only reads or syntax-checks files, so none runs a file the heredoc wrote.

    A script can build a push at run time, so a command that runs code (a test runner, `bash f.sh`) never follows."""
    segments = [part.strip() for part in re.split(r'&&|;|\n', command) if part.strip()]
    return read_only_shell(command) or all(
        read_only_shell(segment) or re.fullmatch(r'(?:ba|z)?sh +-n +[\w./][\w./-]*', segment) for segment in segments)


def python_writes(body, isolated=False):
    """Count write methods only in the modes that admit them."""
    methods = {'write_text', 'unlink'} | ({'chmod', 'mkdir', 'replace'} if isolated else set())
    return any(isinstance(node, ast.Attribute) and node.attr in methods
               or isinstance(node, ast.Call) and (
                   getattr(node.func, 'id', None) == 'open' or getattr(node.func, 'attr', None) == 'open') and not all(
                   isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) <= set('rbt')
                   for mode in [*node.args[(1 if isinstance(node.func, ast.Name) else 0):
                                          (2 if isinstance(node.func, ast.Name) else 1)],
                                *(k.value for k in node.keywords if k.arg == 'mode')])
               for node in ast.walk(ast.parse(body)))


def runs_heredoc_output(command):
    """Whether a Python heredoc that can write files is followed by a command that can run one.

    A script can build a push at run time (`'pu' + 'sh'`), so its text proves nothing about the files it writes."""
    lines = command.splitlines(keepends=True)
    match = ANY_PYTHON_HEREDOC.fullmatch(lines[0]) if lines else None
    if not match:
        return False
    delimiter = shlex.split(match['delimiter'])[0]
    for end in range(1, len(lines)):
        if (lines[end].lstrip('\t') if match['tabs'] else lines[end]).removesuffix('\n') == delimiter:
            body = ''.join(line.lstrip('\t') if match['tabs'] else line for line in lines[1:end])
            if literal_git_read_python(body):
                return False
            # The written files exist only after the script, so only a later or a background command can run them.
            if check_only_shell(''.join(lines[end + 1:])) and not re.search(r'(?<!&)&(?![&>])', match['lead']):
                return False
            literal = inert_python(body)
            # `-I` keeps the working folder off `sys.path`, so computed paths are inert there.
            if not literal and not ('I' in match['flags'] and inert_python(body, isolated=True)):
                return True
            # An inert script writes only through `open` with a write mode or a `Path` write method.
            return python_writes(body, isolated='I' in match['flags'] and not literal)
    return False


PYTHON_NAME = r'python(?:3(?:\.\d+)?t?)?'
PYTHON_STDIN = (PYTHON_NAME + r"(?P<flags>(?: +-[IB]+)*) +- +<<(?P<tabs>-?)[ \t]*"
                r"(?P<delimiter>'[_a-zA-Z0-9]+'|\"[_a-zA-Z0-9]+\"|\\[_a-zA-Z0-9]+|[_a-zA-Z0-9]+)[ \t]*\n$")
# Only literal `cd` and `date` steps and literal `PYTHON*` assignments (`PYTHONDONTWRITEBYTECODE=1`) may lead the
# interpreter; a `GIT_CONFIG_*` lead could alias a git read to a push.
PYTHON_HEREDOC = re.compile(rf"^(?P<lead>[ \t]*{PYTHON_LEAD}(?:PYTHON[A-Z0-9_]*=[\w./-]* +)*)" + PYTHON_STDIN)
# Any command may lead it here; the files it writes exist only after it runs.
ANY_PYTHON_HEREDOC = re.compile(r"^(?P<lead>.*?)" + PYTHON_STDIN)


def python_heredoc_shell(command, inert_only=False):
    # Only a literal Python stdin command establishes a non-shell script body.
    # Shell interpreters, ambiguous headers, and expandable bodies keep the full scan.
    # `inert_only` keeps every body that can run a process, because its strings can reach a publish command.
    lines = command.splitlines(keepends=True)
    match = ANY_PYTHON_HEREDOC.fullmatch(lines[0]) if lines else None
    if not match:
        return command
    delimiter = shlex.split(match['delimiter'])[0]
    for end in range(1, len(lines)):
        candidate = lines[end].lstrip('\t') if match['tabs'] else lines[end]
        if candidate.removesuffix('\n') == delimiter:
            remainder = ''.join(lines[end + 1:])
            body = ''.join(line.lstrip('\t') if match['tabs'] else line for line in lines[1:end])
            if (match['delimiter'][0] in '\'"\\' and 'I' in match['flags']
                    and re.fullmatch(GIT_READ_LEAD, match['lead']) and literal_git_read_python(body)):
                return lines[0] + remainder
            if not PYTHON_HEREDOC.fullmatch(lines[0]):
                return command
            # A quoted delimiter keeps the body away from the shell, so an inert script is only file text.
            # Only a `cd` or `date` may lead it and only a read-only remainder may follow it, because another command
            # could run the file it writes.
            # Resolved writes in isolated mode require an empty remainder, which cannot run a planted command.
            if (re.fullmatch(rf'[ \t]*{PYTHON_LEAD}', match['lead']) and match['delimiter'][0] in '\'"\\'
                    and (read_only_shell(remainder) and inert_python(body)
                         or not remainder.strip() and 'I' in match['flags'] and inert_python(body, isolated=True))):
                return lines[0] + remainder
            if inert_only:
                return command
            if 'push' in body or '\\\n' in body:
                return command
            # An unquoted delimiter lets the shell expand the body; a quoted one keeps f-strings and dicts as text.
            if match['delimiter'][0] not in '\'"\\' and any(c in body for c in '$`{}'):
                return command
            try:
                tree = ast.parse(body)
            except (SyntaxError, ValueError):
                return command
            body_lines = body.splitlines(keepends=True)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == 'git':
                    line = body_lines[node.lineno - 1]
                    body_lines[node.lineno - 1] = re.sub(r'^(\s*def )git(?=\s*\()',
                                                       r'\1_git_helper', line, count=1)
            if shell_git_push(''.join(body_lines)):
                return command
            # The remainder stays in the result, so the push scan reads it as shell.
            return lines[0] + remainder
    return command


def literal_ps_awk_filter(command):
    # Only a complete process-list filter with a bare print action supplies inert awk data. It may stand in a
    # command chain, but nothing may follow it in the same pipeline or as an awk argument.
    regex_literal = r'/(?:[^/\'"\\\r\n;&`$\{\}]|\$(?=[/)| ]))*/'
    comparison = (r'\$[0-9]+[ \t]*(?:==|!=|!~|~|>=|<=|>|<)[ \t]*'
                  rf'(?:"[\w ./-]*"|{regex_literal}|[0-9]+)')
    expression = rf'[() \t]*{comparison}(?:[() \t]*(?:&&|\|\|)[() \t]*{comparison})*[() \t]*\{{[ \t]*print[ \t]*\}}[ \t]*'

    def data(pipeline):
        prefix = command[:pipeline.start()]
        # Only plain words, quotes and quote-free `$(...)` may precede the filter; other shell grammar (nested
        # quotes in `${...}`, `case` patterns, comments, heredocs) changes where quotes open.
        plain = re.sub(r'\$\([^\'"()$`#<\\\n]*\)', '_', prefix)
        if re.search(r"#|<<|\$'|`|\$\{|[()]|\bcase\b", plain):
            return pipeline[0]
        quote, escaped = '', False
        for char in plain:
            if escaped:
                escaped = False
            elif char == '\\' and quote != "'":
                escaped = True
            elif char == quote:
                quote = ''
            elif not quote and char in '\'"':
                quote = char
        if quote or escaped or 'push' in pipeline[2] or not re.fullmatch(expression, pipeline[2]):
            return pipeline[0]
        return pipeline[1] + 'awk_filter_data'

    return re.sub(r"(?:^|(?<=[;&|(]))([ \t]*ps[ \t]+-eo[ \t]+[a-z]+(?:,[a-z]+)*[ \t]*\|[ \t]*awk[ \t]+)"
                  r"'([^'\r\n]*)'(?=[ \t]*(?:$|;|&&|\|\||\)))", data, command)


def cat_heredoc_data(command):
    # ponytail: PATH or link aliases can reach the written file; sandbox execution to enforce filesystem identity.
    delimiter = r'''('[A-Za-z_0-9]+'|"[A-Za-z_0-9]+")'''
    path = r'[\w./-]+'
    header = (rf'^[ \t]*(?:cd +{path} +&& +)?cat[ \t]+'
              rf'(?:<<(-?)[ \t]*{delimiter}[ \t]+>>?[ \t]*{path}'
              rf'|>>?[ \t]*{path}[ \t]+<<(-?)[ \t]*{delimiter})[ \t]*\n$')
    lines = command.splitlines(keepends=True)
    match = re.fullmatch(header, lines[0]) if lines else None
    if not match:
        return command
    end_marker = shlex.split(match[2] or match[4])[0]
    strip_tabs = match[1] or match[3]
    for end in range(1, len(lines)):
        candidate = lines[end].lstrip('\t') if strip_tabs else lines[end]
        if candidate.removesuffix('\n') == end_marker:
            remainder = ''.join(lines[end + 1:])
            ruff = (r'(?:ruff|/[\w./-]+/\.venv/bin/ruff)[ \t]+'
                    r'(?:check|format)(?:[ \t]+[A-Za-z0-9./_=\-]+)*')
            segments = [part.strip() for part in re.split(r'&&|;|\n', remainder) if part.strip()]
            if not read_only_shell(remainder) and not all(
                    read_only_shell(segment) or re.fullmatch(ruff, segment) for segment in segments):
                return command
            ruff_segments = [segment for segment in segments if re.fullmatch(ruff, segment)]
            for segment in ruff_segments:
                executable = Path(segment.split()[0])
                if executable.is_absolute() and (
                        Path(os.path.realpath(executable)).parent != Path(os.path.realpath(executable.parent))):
                    return command
            written = Path(re.search(r'>>?[ \t]*([\w./-]+)', lines[0])[1])
            folder = re.match(rf'^[ \t]*cd +({path}) +&& +', lines[0])
            if folder:
                written = Path(folder[1]) / written
            if ruff_segments:
                if not written.is_absolute():
                    return command
                for destination in (written, Path(os.path.realpath(written))):
                    if (destination.suffix not in {'.py', '.pyi'} or destination.name == 'setup.py'
                            or set(destination.parts) & {'..', '.venv', 'venv', 'env', 'site-packages', 'bin', 'Scripts',
                                                         '.git', 'node_modules', 'lib', 'lib64', 'Lib', 'dist-packages'}
                            or any(part.startswith('python') or Path(part).stem in {'sitecustomize', 'usercustomize'}
                                   for part in destination.parts)):
                        return command
            return re.sub(rf'<<-?[ \t]*{delimiter}', '', lines[0], count=1) + remainder
    return command


HEREDOC_READERS = {'cat', 'tee', 'grep', 'head', 'tail', 'wc'}


def data_reader_header(line):
    """Admit only literal data readers, their words, and literal output paths."""
    word = r'[\w./:@%+,=-]+'
    path = r'[\w./:@%+,-]+'
    argument = rf'(?:{word}|>>?[ \t]*{path})'
    delimiter = r"(?:'[A-Za-z0-9_]+'|\"[A-Za-z0-9_]+\"|\\?[A-Za-z0-9_]+)"
    operator = rf"(?:<<<[ \t]*(?:'[^'\n<]*'|{word})|<<-?[ \t]*{delimiter})"
    return re.fullmatch(rf'[ \t]*(?:cd +{path} +&& +)*(?:' + '|'.join(sorted(HEREDOC_READERS))
                        + rf')(?:[ \t]+{argument})*[ \t]*{operator}(?:[ \t]+{argument})*[ \t]*\n?', line) is not None


def literal_quotes_removed(line):
    """Mask literal quotes at their offsets; keep ambiguous shell text on the strict check."""
    kept, index = [], 0
    while index < len(line):
        char = line[index]
        if char == '\\':
            kept.append(line[index:index + 2])
            index += 2
        elif char in '#`' or (char == '$' and line[index + 1:index + 2] in ("'", '(', '[', '{')):
            return line
        elif char in '\'"':
            end = index + 1
            while end < len(line) and line[end] != char:
                end += 2 if char == '"' and line[end] == '\\' else 1
            if end >= len(line) or char == '"' and re.search(r"\$['(\[{]|`", line[index + 1:end]):
                return line
            kept.append(re.sub(r'[^\n\r\v\f\x1c-\x1e\x85  ]', ' ', line[index:end + 1]))
            index = end + 1
        else:
            kept.append(char)
            index += 1
    return ''.join(kept)


def process_heredoc_denial(command, readers=False):
    """Check Python stdin bodies and keep quoted commit messages as data."""
    lines = (command if readers else cat_heredoc_data(command)).splitlines(keepends=True)
    quoted_lines = literal_quotes_removed(''.join(lines)).splitlines(keepends=True)
    index = 0
    while index < len(lines):
        text = quoted_lines[index]
        operators = [match for match in re.finditer(r"(?<!<)<<(?P<tabs>-?)(?!<)[ \t]*"
                                                   r"(?P<delimiter>'[^'\n]+'|\"[^\"\n]+\"|\\?[^\s<>;&|()'\"`]+)",
                                                   lines[index]) if text[match.start():match.start() + 2] == '<<']
        if not operators:
            if readers and '<<' in text and not data_reader_header(lines[index]):
                return 'process-capable heredoc rule (heredoc reader not on the allowlist)'
            index += 1
            continue
        match = operators[0]
        prefix = lines[index][:match.start()]
        commit_lead = r'[ \t]*(?:cd +[\w./-]+ +&& +)?git +commit(?: +(?:-[a-zA-Z]|--[\w-]+))* +'
        message_data = index == 0 and re.match(commit_lead, prefix)
        if message_data and (len(operators) != 1
                             or not re.fullmatch(commit_lead + r'(?:-m +"\$\(cat[ \t]*|-F +- +)', prefix)
                             or lines[index][match.end():].strip()
                             or not re.fullmatch(r"'[A-Za-z0-9_]+'|\"[A-Za-z0-9_]+\"", match['delimiter'])):
            return 'process-capable heredoc rule (commit message heredoc must be the whole command)'
        interpreter = re.search(rf'(?<![\w.-])(?:[\w./-]*/)?{PYTHON_NAME}(?=[ \t<]|$)', lines[index])
        if message_data:
            pass
        elif interpreter or '$' in prefix or '`' in prefix:
            lead = lines[index][:interpreter.start()] if interpreter else prefix
            if index != 0 or not re.fullmatch(GIT_READ_LEAD, lead):
                return 'process-capable heredoc rule (interpreter heredoc must start the command)'
            header = re.fullmatch(re.escape(lead) + PYTHON_STDIN, lines[index])
            if len(operators) != 1 or not header:
                return 'process-capable heredoc rule (unsupported interpreter header)'
        else:
            if readers:
                if (len(operators) != 1 or not data_reader_header(lines[index])
                        or not data_reader_header(lines[index].replace('\\\n', ''))):
                    return 'process-capable heredoc rule (heredoc reader not on the allowlist)'
                delimiter = shlex.split(match['delimiter'])[0]
                end = index + 1
                while end < len(lines):
                    body_line = lines[end].lstrip('\t') if match['tabs'] else lines[end]
                    if body_line.removesuffix('\n') == delimiter:
                        break
                    if match['delimiter'][0] not in '\'"\\' and (
                            '$' in body_line or '`' in body_line or body_line.removesuffix('\n').endswith('\\')):
                        return 'process-capable heredoc rule (expandable data body)'
                    end += 1
                if end == len(lines):
                    return 'process-capable heredoc rule (unterminated body)'
                index = end + 1
                quoted_lines[index:] = literal_quotes_removed(''.join(lines[index:])).splitlines(keepends=True)
            else:
                index += 1
                # The legacy pass scans data bodies strictly; their quotes supply no shell-state evidence.
                quoted_lines = lines
            continue
        delimiter = shlex.split(match['delimiter'])[0]
        end = index + 1
        while end < len(lines) and (lines[end].lstrip('\t') if match['tabs'] else lines[end]).removesuffix('\n') != delimiter:
            end += 1
        if message_data:
            remainder = ''.join(lines[end + 1:])
            complete = remainder in (')"', ')"\n') if '-m' in prefix.split() else not remainder
            if end == len(lines) or not complete or any(
                    (line.lstrip('\t') if match['tabs'] else line).startswith(delimiter)
                    for line in lines[index + 1:end]):
                return 'process-capable heredoc rule (commit message heredoc must be the whole command)'
            return None
        if end == len(lines):
            return 'process-capable heredoc rule (unterminated body)'
        body = ''.join(line.lstrip('\t') if match['tabs'] else line for line in lines[index + 1:end])
        reasons = []
        literal_read = literal_git_read_python(body, reasons)
        if literal_read and not ('I' in header['flags'] and re.fullmatch(GIT_READ_LEAD, lead)
                                 and match['delimiter'][0] in '\'"\\'):
            return ('process-capable heredoc rule (literal git read needs -I, '
                    'a cd/date/git add lead and a quoted delimiter)')
        if not (inert_python(body) or literal_read or 'I' in header['flags'] and inert_python(body, isolated=True)):
            return 'process-capable heredoc rule' + (': ' + reasons[0] if reasons else '')
        if match['delimiter'][0] not in '\'"\\':
            return 'process-capable heredoc rule (Python heredoc needs a quoted delimiter)'
        index = end + 1
        quoted_lines[index:] = literal_quotes_removed(''.join(lines[index:])).splitlines(keepends=True)
    if readers and '\\\n' in command:
        return process_heredoc_denial(command.replace('\\\n', ''), readers=True)
    return None


def shell_raw_words(text, *, require_complete=False):
    """Keep raw shell words and offsets; quotes and escapes never lose their identity."""
    words, index, parentheses, backtick = [], 0, [], False
    while index < len(text):
        if text[index].isspace():
            if text[index] == '\n':
                words.append(('\n', '\n', index, index + 1))
            index += 1
            continue
        if (text[index] == '#' and (not index or text[index - 1].isspace()
                                     or text[index - 1] in ';&|(<>' or backtick)):
            if backtick or parentheses:
                raise ValueError('comment inside command substitution')
            end = text.find('\n', index)
            index = len(text) if end < 0 else end
            continue
        start, quote = index, ''
        if text[index] in ';&|()<>`':
            if text[index] == '`':
                backtick = not backtick
            if text[index] == '(':
                before = text[index - 1] if index else ''
                array = before == '=' and bool(re.search(r'(?:^|[\s;&|()<>])[A-Za-z_]\w*=$', text[:index]))
                if before and not before.isspace() and before not in ';&|()<>$' and not array:
                    raise ValueError('word-internal shell group')
                parentheses.append(before if before in '$<>=' and before else '')
            elif text[index] == ')' and parentheses:
                substitution = parentheses.pop()
                after = text[index + 1:index + 2]
                if not substitution and after and not after.isspace() and after not in ';&|()<>':
                    raise ValueError('word suffix after shell group')
            index += 1
            words.append((text[start:index], text[start:index], start, index))
            continue
        while index < len(text):
            char = text[index]
            if not quote and text[index:index + 2] == "$'":
                raise ValueError('ANSI-C shell quote')
            if char == '\\' and quote != "'":
                index += 2
                if index > len(text):
                    raise ValueError('unfinished shell escape')
                continue
            if char == quote:
                quote = ''
            elif not quote and char in "'\"":
                quote = char
            elif not quote and (char.isspace() or char in ';&|()<>`'):
                break
            index += 1
        if quote:
            raise ValueError('unfinished shell quote')
        raw = text[start:index]
        values = shlex.split(raw, comments=False)
        if len(values) != 1:
            raise ValueError('ambiguous shell word')
        words.append((raw, values[0], start, index))
    if require_complete:
        braces = 0
        positions = shell_command_positions(words)
        for raw, _, start, _ in words:
            if start in positions and raw in {'{', '}'}:
                braces += 1 if raw == '{' else -1
                if braces < 0:
                    raise ValueError('unexpected shell group end')
        if parentheses or backtick or braces:
            raise ValueError('unfinished shell group')
    return words


def shell_without_heredoc_bodies(command, *, require_complete=False):
    """Keep headers and following shell commands, without interpreting data as shell words."""
    lines, kept, pending = command.splitlines(keepends=True), [], []
    if (lines and re.fullmatch(r'[ \t]*(?:cd +[\w./-]+ +&& +)?git +commit(?: +(?:-[a-zA-Z]|--[\w-]+))* +'
                              r'(?:-m +"\$\(cat[ \t]*|-F +- +)<<-?[ \t]*(?:\'[A-Za-z0-9_]+\'|"[A-Za-z0-9_]+")\n', lines[0])
            and not process_heredoc_denial(command)):
        return ''
    quoted_lines = literal_quotes_removed(command).splitlines(keepends=True)
    width = '*' if require_complete else '+'
    operator = rf'''(?<!<)<<(?!<)(-?)[ \t]*('[^'\n]{width}'|"[^"\n]{width}"|\\?[^\s<>;&|()'"`]+)'''
    for index, line in enumerate(lines):
        if pending:
            delimiter, tabs, quoted = pending[0]
            if (line.lstrip('\t') if tabs else line).removesuffix('\n') == delimiter:
                pending.pop(0)
                if not pending:
                    quoted_lines[index + 1:] = literal_quotes_removed(''.join(lines[index + 1:])).splitlines(keepends=True)
            continue
        kept.append(line)
        for match in re.finditer(operator, line):
            if quoted_lines[index][match.start():match.start() + 2] == '<<':
                pending.append((shlex.split(match[2])[0], bool(match[1]), match[2][0] in '\'"\\'))
    if require_complete and pending:
        raise ValueError('unterminated heredoc')
    return ''.join(kept)


SHELL_INTERPRETERS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'fish', 'csh', 'tcsh', 'mksh', 'yash', 'rbash', 'ash'}
STRING_WRAPPERS = SHELL_INTERPRETERS | {'env', 'eval', 'watch', 'script', 'flock', 'su', 'trap'}
READ_ONLY_OPTIONS = {
    'grep': r'-(?:[nilrFEweCAB]|[nilrFEw]{2,})',
    'git': r'-(?:[nilrFEweCAB]|[nilrFEw]{2,})|--',
    'rg': r'-(?:[nilrFEweCABgt]|[nilFw]{2,})|--glob(?:=.*)?',
    'find': r'-(?:name|iname|type|path|maxdepth|mindepth|print|o)',
    'ls': r'-(?:[lah1]|[lah1]{2,})',
    'cat': r'(?!)',
    'head': r'-(?:n|[0-9]+)',
    'tail': r'-(?:n|[0-9]+)',
    'wc': r'-[lcwm]',
}


def read_only_argument_word(command, tokens, words, index, *, literal_grep_anchor=False):
    # These commands never run an argument word within read-only pipelines after a literal directory change.
    if not index:
        return False
    checked = command
    raw, _, _, end = words[index]
    if literal_grep_anchor and words[0][0] == 'grep' and re.fullmatch(r"'[^'\r\n]*\$'", raw):
        checked = command[:end - 2] + command[end - 1:]
    if any(char in checked for char in '$`<~'):
        return False
    try:
        original = shell_raw_words(command)
    except ValueError:
        return False
    if original != tokens or not original or any(token[0] in {'(', ')', '\n'} for token in original):
        return False
    null_redirects = set()
    for position, token in enumerate(original):
        if (token[0] == '>' and position and position + 1 < len(original)
                and original[position - 1][0] == '2' and original[position + 1][0] == '/dev/null'
                and original[position - 1][3] == token[2] and token[3] == original[position + 1][2]
                and (position == 1 or original[position - 2][3] < original[position - 1][2])):
            null_redirects.add(token[2])
    if command.count('>') != len(null_redirects):
        return False
    cursor = 0
    for token in original:
        if command[cursor:token[2]].strip():
            return False
        cursor = token[3]
    if command[cursor:].strip():
        return False
    cursor = 0
    if original[0][0] == 'cd':
        if (len(original) < 5 or original[2][0] != '&' or original[3][0] != '&'
                or original[2][3] != original[3][2]):
            return False
        path = original[1][0]
        if path.startswith('-') or any(char in path for char in "'\"\\$*?[{~^#"):
            return False
        cursor = 4
    pipelines = [[[]]]
    while cursor < len(original):
        token = original[cursor]
        if token[0] == '&':
            if (not pipelines[-1][-1] or cursor + 1 >= len(original)
                    or original[cursor + 1][0] != '&' or token[3] != original[cursor + 1][2]):
                return False
            pipelines.append([[]])
            cursor += 2
            continue
        if token[0] == ';':
            if not pipelines[-1][-1]:
                return False
            pipelines.append([[]])
        elif token[0] == '|':
            if not pipelines[-1][-1]:
                return False
            pipelines[-1].append([])
        else:
            pipelines[-1][-1].append(token)
        cursor += 1
    if not pipelines[-1][-1] or not any(pipeline[0] == words for pipeline in pipelines):
        return False
    for pipeline in pipelines:
        if (len(pipeline[0]) > 3 and pipeline[0][0][0] == 'git' and pipeline[0][1][0] == '-C'
                and pipeline[0][3][0] == 'grep'):
            path = pipeline[0][2][0]
            if not path or path.startswith('-') or any(char in path for char in "'\"\\$*?[{~^#"):
                return False
            pipeline = [[pipeline[0][0], *pipeline[0][3:]], *pipeline[1:]]
        git_grep = len(pipeline[0]) > 1 and pipeline[0][0][0] == 'git' and pipeline[0][1][0] == 'grep'
        if (pipeline[0][0][0] not in {'rg', 'grep', 'ls', 'cat', 'find'} and not git_grep
                or any(part[0][0] not in {'head', 'tail', 'wc'} for part in pipeline[1:])):
            return False
        for part in pipeline:
            if any(word[1].startswith('-') and not re.fullmatch(READ_ONLY_OPTIONS[part[0][0]], word[1]) for word in part):
                return False
    for raw, value, start, end in original:
        if raw in {'|', '&', ';'} or start in null_redirects:
            continue
        if raw.startswith('='):
            return False
        quote, cursor, prefix_end = '', 0, len(raw)
        while cursor < len(raw):
            char = raw[cursor]
            if char == '!' and quote == '"':
                return False
            if char == '\\' and quote != "'":
                cursor += 2
                continue
            if char == quote:
                quote = ''
            elif not quote:
                if char in "'\"":
                    quote = char
                elif not (char.isascii() and char.isalnum() or char in '_./-*?,{}='):
                    return False
                elif char in '*?{' and prefix_end == len(raw):
                    prefix_end = cursor
            cursor += 1
        if prefix_end == len(raw) and not unresolved_shell_word(raw):
            continue
        try:
            prefix = ''.join(shlex.split(raw[:prefix_end]))
        except ValueError:
            return False
        if not prefix or prefix.startswith('-'):
            return False
        if prefix_end < len(raw) and not (
                (raw[0].isascii() and raw[0].isalnum() or raw[0] in '_./') and '/' in prefix):
            return False
    return True


def literal_search_patterns(words):
    """Recognize literal search arguments and complete -e operands."""
    name, *args = (word[0] for word in words)
    plain = r'[\w./][\w./-]*'
    if name == 'git':
        if args[:1] == ['-C']:
            if len(args) < 2 or not re.fullmatch(plain, args[1]):
                return False
            args = args[2:]
        if args[:1] != ['grep']:
            return False
        args = args[1:]
    elif name == 'rg':
        if args[:1] != ['--no-config']:
            return False
        args = args[1:]
    elif name != 'grep':
        return False

    args = iter(args)
    for raw in args:
        if re.fullmatch(plain, raw) or raw == '--' and name == 'git':
            return all(re.fullmatch(plain, word) for word in args)
        if not re.fullmatch(READ_ONLY_OPTIONS[name], raw):
            return False
        if name == 'rg' and raw.startswith('--glob=') and not re.fullmatch(plain, raw.removeprefix('--glob=')):
            return False
        if raw == '-e':
            if not re.fullmatch(rf"{plain}|'(?!-)[^'\r\n]*'", next(args, '')):
                return False
        elif raw in {'-A', '-B', '-C'}:
            if not re.fullmatch(r'[0-9]+', next(args, '')):
                return False
        elif name == 'rg' and raw in {'-E', '-g', '-r', '-t', '--glob'}:
            if not re.fullmatch(plain, next(args, '')):
                return False
    return True


def grep_data_token(tokens, index):
    start = index
    while start and tokens[start - 1][0] not in {';', '&', '|', '(', ')', '`', '\n'}:
        start -= 1
    while start < index and re.match(r'[A-Za-z_]\w*=', tokens[start][1]):
        start += 1
    if tokens[start][0] in {'grep', 'egrep', 'fgrep'}:
        return index > start
    if tokens[start][0] == 'rg':
        end = start + 1
        while end < len(tokens) and tokens[end][0] not in {';', '&', '|', '(', ')', '`', '\n'}:
            end += 1
        return index > start and not any(word[1].startswith('--pre') for word in tokens[start:end])
    if tokens[start][0] != 'git':
        return False
    cursor = start + 1
    values = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path'}
    while cursor < index:
        option = tokens[cursor][1]
        if option in values:
            cursor += 2
        elif len(option) > 2 and option.startswith(('-C', '-c')):
            cursor += 1
        elif option.partition('=')[0] in values and '=' in option:
            cursor += 1
        elif option in {'--no-pager', '--paginate', '-p'}:
            cursor += 1
        else:
            break
    return cursor < index and tokens[cursor][0] == 'grep'


def nested_shell_strings(tokens, text=None, include_env=True, *, data_starts=()):
    """Keep the identity of each argument that a shell or string wrapper can execute."""
    if text is not None:
        for body in shell_substitution_bodies(text):
            yield ('', body, 0, len(text))
    for index, token in enumerate(tokens):
        if token[2] in data_starts:
            continue
        name = os.path.basename(token[1])
        if name not in STRING_WRAPPERS or name == 'env' and not include_env:
            continue
        grep_data = grep_data_token(tokens, index)
        if grep_data:
            start, end = index, index + 1
            separators = {';', '&', '|', '(', ')', '`', '\n'}
            while start and tokens[start - 1][0] not in separators:
                start -= 1
            while end < len(tokens) and tokens[end][0] not in separators:
                end += 1
            command = start
            while command < index and re.match(r'[A-Za-z_]\w*=', tokens[command][1]):
                command += 1
            resolved = True
            for position in range(start, end):
                raw = tokens[position][0]
                if position <= command or position == index:
                    resolved = resolved and not unresolved_shell_word(raw)
                else:
                    spans = single_quoted_spans(raw)
                    resolved = resolved and '$' not in raw and '`' not in raw and spans is not None and not any(
                        span.startswith('=') for span, single in (spans or []) if not single)
            if resolved:
                continue
        try:
            arguments = []
            for argument in tokens[index + 1:]:
                if argument[0] in {';', '&', '|', '(', ')', '`', '\n'}:
                    break
                arguments.append(argument)
            if name in {'script', 'flock', 'su'}:
                def command_candidate(option):
                    prefix = option.partition('=')[0]
                    return (option.startswith('-') and not option.startswith('--') and 'c' in option) or (
                        prefix.startswith('--') and len(prefix) > 2 and (
                            '--command'.startswith(prefix) or name == 'su' and '--session-command'.startswith(prefix)))
                if not any(command_candidate(word[1]) for word in arguments):
                    continue
                value_options = {'script': {'-O', '-I', '-B', '-T', '-m', '--log-out', '--log-in', '--log-io',
                                             '--log-timing', '--logging-format'},
                                 'flock': {'-w', '-E', '--wait', '--timeout', '--conflict-exit-code'},
                                 'su': {'-s', '-g', '-G', '-w', '--shell', '--group', '--supp-group', '--whitelist-environment'}}
                flags = {'script': {'-q', '-f', '-e', '-a', '--quiet', '--flush', '--return', '--append'},
                         'flock': {'-s', '-x', '-u', '-n', '-o', '-F', '--shared', '--exclusive', '--unlock', '--nonblock', '--close', '--no-fork'},
                         'su': {'-', '-l', '-m', '-p', '--login', '--preserve-environment'}}
                cursor = 0
                while cursor < len(arguments):
                    option = arguments[cursor][1]
                    if option.startswith('-') and not option.startswith('--') and option != '-':
                        flag_letters = {'script': 'qfea', 'flock': 'sxunoF', 'su': 'lmp'}[name]
                        value_letters = {'script': 'OIBTm', 'flock': 'wE', 'su': 'sgGw'}[name]
                        offset = 1
                        while offset < len(option):
                            letter = option[offset]
                            if letter == 'c' or letter in value_letters:
                                if offset + 1 < len(option):
                                    if letter == 'c':
                                        word = arguments[cursor]
                                        yield (word[0][offset + 1:], option[offset + 1:], word[2] + offset + 1, word[3])
                                else:
                                    cursor += 1
                                    if cursor >= len(arguments):
                                        raise ValueError('missing wrapper option value')
                                    if letter == 'c':
                                        yield arguments[cursor]
                                break
                            if letter not in flag_letters:
                                raise ValueError('ambiguous command wrapper option')
                            offset += 1
                        cursor += 1
                        continue
                    command_option, separator, attached = option.partition('=')
                    code_option = command_candidate(option)
                    if code_option and not separator:
                        if cursor + 1 >= len(arguments):
                            raise ValueError('missing wrapper program')
                        yield arguments[cursor + 1]
                        cursor += 2
                        continue
                    if code_option and separator:
                        yield (arguments[cursor][0], attached, arguments[cursor][2], arguments[cursor][3])
                        cursor += 1
                        continue
                    if option in value_options[name]:
                        cursor += 2
                    elif option in flags[name] or not option.startswith('-'):
                        cursor += 1
                    else:
                        raise ValueError('ambiguous command wrapper option')
                continue
            if name == 'trap':
                cursor = int(bool(arguments and arguments[0][1] == '--'))
                if cursor < len(arguments):
                    yield arguments[cursor]
                continue
            if name in {'eval', 'watch'}:
                yield from arguments
                if arguments:
                    yield ('', ' '.join(word[1] for word in arguments), arguments[0][2], arguments[-1][3])
                continue
            for cursor, argument in enumerate(arguments):
                option = argument[1]
                code = (option in {'-S', '--split-string'} if name == 'env'
                        else bool(re.fullmatch(r'-[a-zA-Z]*c[a-zA-Z]*', option)))
                if code:
                    if cursor + 1 >= len(arguments):
                        raise ValueError('missing wrapper program')
                    operand = arguments[cursor + 1]
                    if name == 'env':
                        value = operand[1] + ' ' + shlex.join(word[1] for word in arguments[cursor + 2:])
                        yield (operand[0], value, operand[2], arguments[-1][3])
                    else:
                        yield from arguments[cursor + 1:]
                elif name == 'env' and option.startswith(('-S', '--split-string=')):
                    value = option[2:] if option.startswith('-S') else option.split('=', 1)[1]
                    if not value:
                        raise ValueError('missing env split string')
                    value += ' ' + shlex.join(word[1] for word in arguments[cursor + 1:])
                    yield (argument[0], value, argument[2], arguments[-1][3])
        except ValueError:
            if not grep_data:
                raise


def shell_line_continuations(text):
    """Join shell continuations while preserving literal single-quoted code."""
    kept, quote, index, comment = [], '', 0, False
    while index < len(text):
        char = text[index]
        before = kept[-1][-1:] if kept else ''
        if not quote and char == '#' and (not before or before.isspace() or before in ';&|(<>' ):
            comment = True
        if comment:
            kept.append(char)
            index += 1
            comment = char != '\n'
            continue
        if char == '\\' and quote != "'":
            if text[index:index + 2] == '\\\n':
                index += 2
                continue
            kept.append(text[index:index + 2])
            index += 2
            continue
        if char == quote:
            quote = ''
        elif not quote and char in "'\"":
            quote = char
        kept.append(char)
        index += 1
    return ''.join(kept)


def unresolved_shell_word(raw):
    """Keep expansion markers unresolved; quotes protect glob characters and leading equals."""
    if '$' in raw or '`' in raw or single_quoted_spans(raw) is None:
        return True
    quote, start, index = '', 0, 0
    while index < len(raw):
        char = raw[index]
        if char == '\\' and quote != "'":
            if index + 1 == len(raw) or not quote and raw[index + 1] in '*?[{':
                return True
            index += 2
            continue
        if char == quote:
            if quote == "'":
                start = index + 1
            quote = ''
        elif not quote:
            if char in "'\"":
                quote = char
            elif char in '*?[{' or char == '=' and index == start:
                return True
        index += 1
    return bool(quote)


def nested_work_exceeded(tokens, seen):
    return len(seen) > 64 or len(tokens) * sum(
        os.path.basename(token[1]) in STRING_WRAPPERS for token in tokens) > 50000


def shell_input_state(tokens, text, inherited=(False, False, False)):
    redirected = inherited[2] or any(token[0] == '<' for token in tokens)
    output_input = any(token[0] == '(' and token[2] > 0 and text[token[2] - 1] == '>' for token in tokens)
    piped = inherited[0] or redirected or output_input or any(token[1] == 'coproc' for token in tokens) or any(
        token[0] == '|'
        and not (index and tokens[index - 1][0] == '|' and tokens[index - 1][3] == token[2])
        and not (index + 1 < len(tokens) and tokens[index + 1][0] == '|' and tokens[index + 1][2] == token[3])
        for index, token in enumerate(tokens))
    directory = inherited[1] or bool(shell_directory_positions(tokens))
    return piped, directory, redirected


def python_program(arguments):
    """Return the program kind, flags, word index, and attached operand offset."""
    flags, cursor = '', 0
    while cursor < len(arguments):
        option = arguments[cursor]
        if option == '--':
            return ('script' if cursor + 1 < len(arguments) else 'stdin', flags, cursor + 1, 0)
        if option == '-' or not option.startswith('-'):
            return ('stdin' if option == '-' else 'script', flags, cursor, 0)
        if option == '--check-hash-based-pycs':
            cursor += 2
            continue
        if option.startswith('--check-hash-based-pycs='):
            cursor += 1
            continue
        if option.startswith('--'):
            return 'unknown', flags, cursor, 0
        offset = 1
        while offset < len(option):
            flag = option[offset]
            if flag in 'cm':
                attached = offset + 1 < len(option)
                return flag, flags, cursor if attached else cursor + 1, offset + 1 if attached else 0
            if flag in 'WX':
                if offset + 1 == len(option):
                    cursor += 1
                break
            if flag not in 'bBdEhiIOPqRsSuvVx':
                return 'unknown', flags, cursor, 0
            flags += flag
            offset += 1
        cursor += 1
    return 'stdin', flags, cursor, 0


def python_inline_denial(command):
    """Check every Python -c word, including wrapper arguments and nested shell strings."""
    shell = shell_line_continuations(shell_without_heredoc_bodies(command))
    pending = [(shell, (False, False, False))]
    seen = set()
    while pending:
        text, inherited = pending.pop()
        text = shell_line_continuations(text)
        identity = (text, inherited)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            tokens = shell_raw_words(text)
        except ValueError as error:
            return 'unparsed shell syntax rule: ' + str(error)
        if nested_work_exceeded(tokens, seen):
            return 'process-capable python -c rule (nesting limit)'
        segments, current = [], []
        for token in tokens:
            if token[0] in {';', '&', '|', '(', ')', '`', '\n'}:
                segments.append(current)
                current = []
            else:
                current.append(token)
        segments.append(current)
        for words in segments:
            for index, (raw, value, start, end) in enumerate(words):
                if grep_data_token(words, index):
                    continue
                if not re.fullmatch(PYTHON_NAME, os.path.basename(value)):
                    continue
                arguments = words[index + 1:]
                kind, flags, operand, offset = python_program([word[1] for word in arguments])
                if any(unresolved_shell_word(word[0]) for word in arguments[:operand + (kind != 'c')]):
                    return 'process-capable python -c rule'
                if kind != 'c':
                    if any(re.match(r'^-[bBdEhiIOPqRsSuvVx]*c', word[1]) for word in arguments):
                        return 'process-capable python -c rule'
                    continue
                if operand >= len(arguments):
                    return 'process-capable python -c rule'
                for code_word in [arguments[operand]]:
                    code_raw = code_word[0][offset:]
                    code = code_raw[1:-1]
                    literal = (len(code_raw) >= 2 and (
                        code_raw[0] == code_raw[-1] == "'" and "'" not in code
                        or code_raw[0] == code_raw[-1] == '"' and not any(char in code for char in '$`\\"')))
                    reasons = []
                    admitted = literal and (inert_python(code) or 'I' in flags and (
                        inert_python(code, isolated=True) or literal_git_read_python(code, reasons)))
                    if raw != value or re.search(r'[$`*?\[\]{}]', raw) or not admitted:
                        return 'process-capable python -c rule' + (': ' + reasons[0] if reasons else '')
                    rest = text[:start] + text[code_word[3]:]
                    isolated = 'I' in flags and not inert_python(code)
                    if python_writes(code, isolated=isolated) and (not check_only_shell(rest) or text != shell):
                        return 'python -c then run rule'
                    break
        state = shell_input_state(tokens, text, inherited)
        pending.extend((token[1], state) for token in nested_shell_strings(tokens, text))
    return None


# Each interpreter lists short inline-code/module flags, long flags, and code subcommands.
INLINE_INTERPRETERS = {
    'node': ('ep', {'--eval', '--print'}, set()),
    'nodejs': ('ep', {'--eval', '--print'}, set()),
    'perl': ('eEpMm', set(), set()),
    'ruby': ('e', set(), set()),
    'php': ('r', set(), set()),
    'pypy': ('cm', set(), set()),
    'pypy3': ('cm', set(), set()),
    'lua': ('e', set(), set()),
    'luajit': ('e', set(), set()),
    'deno': ('', set(), {'eval'}),
    'bun': ('ep', {'--eval', '--print'}, set()),
    'Rscript': ('e', set(), set()),
    'osascript': ('e', set(), set()),
}


def interpreter_name(value):
    base = os.path.basename(value)
    for name in INLINE_INTERPRETERS:
        if re.fullmatch(re.escape(name) + r'(?:\d+(?:\.\d+)*|(?:\.\d+)+)?', base):
            return name
    return 'python' if re.fullmatch(PYTHON_NAME, base) else None


def code_option(value):
    return bool(re.match(r'--(?:eval|print)(?:=|$)|-[ceEpr]|-[a-zA-Z]*[ceE]', value))


def stdin_program_path(value):
    path = os.path.normpath(re.sub(r'/+', '/', value))
    resolved = os.path.normpath(os.path.join(os.getcwd(), path))
    return (value == '-' or '..' in value.split('/') or path in {'dev', 'proc'}
            or path.startswith(('dev/', 'proc/')) or resolved in {'/dev', '/proc'}
            or resolved.startswith(('/dev/', '/proc/')))


PROCESS_PATH_ROOTS = ('/proc', '/dev')


def unsafe_script_path(value, base):
    path = os.path.realpath(os.path.join(base, value))
    return path in PROCESS_PATH_ROOTS or path.startswith(tuple(root + '/' for root in PROCESS_PATH_ROOTS))


def chdir_wrapper_present(command, env_directories):
    shell = shell_line_continuations(shell_without_heredoc_bodies(command))
    pending, seen = [shell], set()
    targets = []
    directory_change = split_string = False
    while pending:
        first_segment = not seen
        text = shell_line_continuations(pending.pop())
        if text in seen:
            continue
        seen.add(text)
        try:
            tokens = shell_raw_words(text)
            if nested_work_exceeded(tokens, seen):
                return True
            directory_change = directory_change or bool(shell_directory_positions(tokens))
            for index, token in enumerate(tokens):
                if token[0] in {';', '&', '|', '(', ')', '`', '\n'}:
                    first_segment = False
                name = os.path.basename(token[1])
                if name in {'chroot', 'nsenter', 'unshare', 'setpriv', 'runuser', 'su', 'systemd-run', 'doas'}:
                    if index + 1 < len(tokens):
                        return True
                if name not in {'env', 'sudo'}:
                    continue
                flags = {'env': {'-i', '--ignore-environment', '-0', '--null', '-v', '--debug'},
                         'sudo': {'-n', '--non-interactive', '-E', '--preserve-env', '-H', '--set-home',
                                  '-k', '-K', '-S', '-b', '--background'}}[name]
                values = {'env': {'-u', '--unset', '-S', '--split-string'},
                          'sudo': {'-u', '--user', '-g', '--group', '-p', '--prompt', '-h', '--host'}}[name]
                cursor = index + 1
                while cursor < len(tokens):
                    option = tokens[cursor][1]
                    if not option.startswith('-'):
                        if re.match(r'[A-Za-z_]\w*=', option):
                            cursor += 1
                            continue
                        break
                    if option == '--':
                        break
                    if name == 'env' and (option == '--chdir' or option.startswith(('-C', '--chdir='))):
                        separate = option in {'-C', '--chdir'}
                        if separate:
                            if cursor + 1 >= len(tokens):
                                return True
                            raw, target = tokens[cursor + 1][:2]
                        else:
                            offset = 2 if option.startswith('-C') else len('--chdir=')
                            raw, target = tokens[cursor][0], option[offset:]
                        if (not first_segment or unresolved_shell_word(raw) or not os.path.isabs(target)
                                or '..' in target.split('/') or not re.fullmatch(r'[\w./-]+', target)
                                or not os.path.isdir(target)):
                            return True
                        targets.append(target)
                        cursor += 2 if separate else 1
                    elif option in flags:
                        cursor += 1
                    elif option in values:
                        if name == 'env' and option in {'-S', '--split-string'}:
                            split_string = True
                            if cursor + 1 >= len(tokens):
                                return True
                            payload = tokens[cursor + 1][1]
                            if '\\' in payload or '$' in payload:
                                return True
                            pending.append('env ' + payload)
                        cursor += 2
                    elif '=' in option and option.partition('=')[0] in values:
                        if name == 'env' and option.startswith('--split-string='):
                            split_string = True
                            payload = option.partition('=')[2]
                            if '\\' in payload or '$' in payload:
                                return True
                            pending.append('env ' + payload)
                        cursor += 1
                    elif name == 'env' and option.startswith('-S') and len(option) > 2:
                        split_string = True
                        payload = option[2:]
                        if '\\' in payload or '$' in payload:
                            return True
                        pending.append('env ' + payload)
                        cursor += 1
                    else:
                        return True
            pending.extend(token[1] for token in nested_shell_strings(tokens, text))
        except ValueError:
            return True
    if targets:
        if len(targets) != 1 or directory_change or split_string:
            return True
        env_directories.extend(targets)
    return False


def safe_directory_state(command, cwd=None):
    """Prove one literal directory step stays outside device and process filesystems."""
    pending, seen, targets = [shell_without_heredoc_bodies(command)], set(), []
    while pending:
        text = shell_line_continuations(pending.pop())
        if text in seen:
            continue
        seen.add(text)
        if 'CDPATH' in text or 'cdable_vars' in text:
            return False
        try:
            tokens = shell_raw_words(text)
            if nested_work_exceeded(tokens, seen):
                return False
            positions = shell_directory_positions(tokens)
            for index, token in enumerate(tokens):
                if token[2] not in positions:
                    continue
                cursor = index + 1
                while cursor < len(tokens) and tokens[cursor][1] in {'-L', '-P', '-e', '-@'}:
                    cursor += 1
                if cursor >= len(tokens):
                    return False
                raw, target = tokens[cursor][:2]
                if (unresolved_shell_word(raw) or not os.path.isabs(target)
                        or '..' in target.split('/') or not re.fullmatch(r'[\w./-]+', target)):
                    return False
                targets.append(target)
            pending.extend(token[1] for token in nested_shell_strings(tokens, text))
        except ValueError:
            return False
    if len(targets) != 1:
        return False
    base = os.path.realpath(cwd or os.getcwd())
    target = os.path.realpath(os.path.join(base, targets[0]))
    forbidden = lambda path: path in {'/proc', '/dev'} or path.startswith(('/proc/', '/dev/'))
    return target if not forbidden(base) and not forbidden(target) and os.path.isdir(target) else False


def shell_without_redirections(tokens):
    """Keep redirect targets and descriptor operators out of command and list positions."""
    cursor = 0
    while cursor < len(tokens):
        token = tokens[cursor]
        raw, _, _, end = token
        cursor += 1
        if (re.fullmatch(r'\d+|\{[A-Za-z_][A-Za-z0-9_]*}', raw)
                and cursor < len(tokens) and tokens[cursor][0] in {'<', '>'}
                and end == tokens[cursor][2]):
            continue
        if raw in {'<', '>'} or (raw == '&' and cursor < len(tokens)
                and tokens[cursor][0] == '>' and end == tokens[cursor][2]):
            while (cursor < len(tokens) and tokens[cursor][0] in {'<', '>', '&', '|'}
                   and tokens[cursor - 1][3] == tokens[cursor][2]):
                cursor += 1
            if cursor < len(tokens) and tokens[cursor][0] not in {';', '&', '|', '(', ')', '`', '\n'}:
                cursor += 1
            continue
        yield token


SHELL_ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\+?=')
# Programs that read only the operands they name and never a folder's contents.
NON_RECURSIVE = frozenset({
    'echo', 'printf', 'df', 'cat', 'head', 'tail', 'wc', 'stat', 'test', '[', '[[', 'cd', 'pushd', 'popd', 'date',
    'true', 'false', 'sleep', 'file', 'sed', 'awk', 'sort', 'uniq', 'cut', 'tr', 'touch', 'mkdir', 'read', 'exit',
    'which', 'type', 'basename', 'dirname', 'realpath', 'readlink', 'jq', 'tee', 'gh'})
# Prefix programs that run the next word as the program.
COMMAND_WRAPPERS = frozenset({'env', 'command', 'builtin', 'nice', 'nohup', 'time', 'timeout', 'stdbuf', 'exec'})
# Programs that recurse only with one of these short flag letters or long option prefixes.
RECURSION_FLAGS = {
    'git': ('', 'n'),
    'grep': ('rRd', 'rd'), 'egrep': ('rRd', 'rd'), 'fgrep': ('rRd', 'rd'), 'zgrep': ('rRd', 'rd'),
    'ls': ('R', 'r'), 'cp': ('rRa', 'ra'), 'scp': ('r', 'r'), 'rm': ('rR', 'r'), 'diff': ('r', 'r'),
    'chmod': ('R', 'r'), 'chown': ('R', 'r'), 'chgrp': ('R', 'r')}
# Programs that read no file an operand names, so a run-time operand cannot reach a store through them.
RUNTIME_SAFE = frozenset({
    'echo', 'printf', 'test', '[', '[[', 'true', 'false', 'sleep', 'exit', 'return',
    'read', 'export', 'local', 'basename', 'dirname', 'cd', 'pushd', 'popd', 'kill', 'wait', 'case', 'declare',
    'typeset', 'let', 'unset', 'set', 'shift', 'getopts'})
# git configuration values that run no program; any other `-c` value can run one under any subcommand.
SAFE_GIT_CONFIG = (r'http\.(?:[^=\s]*\.)?(?:sslVerify|followRedirects)=(?:true|false|initial)|credential\.helper='
                   r'|core\.fsmonitor=false|push\.default=\w+|color\.[\w.]+=\w+|user\.(?:name|email)=[^\s$`]*'
                   r'|remote\.[\w.-]+\.(?:push)?url=https://[^\s$`\\]*')
# Git and pager environment values that run no program.
SAFE_GIT_ENV = (r'GIT_CONFIG_NOSYSTEM=\w*|GIT_CONFIG_(?:GLOBAL|SYSTEM)=/dev/null|GIT_TERMINAL_PROMPT=0|GIT_ASKPASS='
                r'|SSH_ASKPASS=|GIT_ALLOW_PROTOCOL=[\w:]+|GIT_(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL|DATE)=[^$`;&|]*'
                r'|(?:GIT_)?PAGER=cat|(?:GIT_|GIT_SEQUENCE_)?EDITOR=(?:true|:)|(?:EDITOR|VISUAL)=(?:vim?|nano|emacs)'
                r'|GIT_TRACE\w*=(?:0|1|true|false)|GIT_OPTIONAL_LOCKS=0|GIT_LFS_SKIP_SMUDGE=1'
                r'|GIT_CONFIG_COUNT=\d+|GIT_CONFIG_KEY_\d+=core\.pager|GIT_CONFIG_VALUE_\d+=cat')
# Option values that name no local file, so they may hold a run-time value.
GH_RUNTIME_OPTIONS = frozenset({'--jq', '-q', '--json', '--repo', '-R', '-f', '--raw-field', '--title', '-t', '--body',
                                '-b', '--label', '-l', '--assignee', '-a', '--reviewer', '-r', '--search', '--head',
                                '-H', '--base', '-B', '--template'})
CURL_RUNTIME_OPTIONS = frozenset({'-H', '--header', '-X', '--request', '-A', '--user-agent', '-e', '--referer', '-u',
                                  '--user', '-m', '--max-time', '--connect-timeout'})
# git flags that take no value, so the next word is an operand.
GIT_NO_VALUE_FLAGS = frozenset({'--', '--symref', '--exit-code', '--verify', '-q', '--quiet', '--abbrev-ref',
                                '--symbolic-full-name', '--all', '--tags', '--heads', '--refs', '--get-url', '--porcelain',
                                '--push', '--short', '-a', '--annotate', '-s', '--sign', '-f', '--force', '--no-ff',
                                '--ff-only'})
# git subcommands whose bare operands are refs, never local files.
GIT_REF_SUBCOMMANDS = frozenset({'for-each-ref', 'show', 'cat-file', 'rev-list', 'update-ref', 'symbolic-ref', 'tag',
                                 'merge', 'checkout', 'reset', 'cherry-pick', 'worktree', 'diff'})
# gh command groups whose positional words are numbers, branches or names, never local files.
GH_NAME_GROUPS = frozenset({'pr', 'issue', 'run', 'workflow', 'label', 'search', 'browse'})
SHELL_COMMAND_PREFIXES = {'!', 'if', 'elif', 'while', 'until', 'then', 'do', 'else', '{'}


def shell_command_positions(tokens):
    """Resolve shell prefixes without treating ordinary argument words as commands."""
    positions, command_start, time_option = set(), True, False
    for raw, value, start, _ in shell_without_redirections(tokens):
        if raw in {';', '&', '|', '(', ')', '`', '\n'}:
            command_start, time_option = True, False
            continue
        if not command_start:
            continue
        if SHELL_ASSIGNMENT.match(raw):
            continue
        if time_option and value in {'-p', '--'}:
            time_option = False
            continue
        positions.add(start)
        command_start = raw in SHELL_COMMAND_PREFIXES or value in {'command', 'builtin', 'exec', 'time'}
        time_option = value in {'command', 'builtin', 'exec', 'time'}
    return positions


def shell_directory_positions(tokens):
    candidates = {start for _, value, start, _ in tokens if value in {'cd', 'pushd'}}
    return candidates and candidates & shell_command_positions(tokens)


def shell_defines_function(tokens, positions):
    return any(value == 'function' and start in positions or start in positions
               and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', value)
               and index + 2 < len(tokens) and tokens[index + 1][0] == '('
               and tokens[index + 2][0] == ')'
               for index, (_, value, start, _) in enumerate(tokens))


def array_subscript_denial(words, arithmetic, tokens, groups, names_only=False):
    spans = []
    for raw, _, _, _ in words:
        parts, start, cursor, double = [], 0, 0, False
        while cursor < len(raw):
            char = raw[cursor]
            if char == '\\':
                cursor += 2
                continue
            if char == '"':
                double = not double
            elif char == "'" and not double:
                end = raw.find("'", cursor + 1)
                if end < 0:
                    parts = None
                    break
                parts.extend(((raw[start:cursor], False), (raw[cursor:end + 1], True)))
                start = cursor = end + 1
                continue
            cursor += 1
        spans.append(None if parts is None or double else parts + [(raw[start:], False)])
    printf_safe = (not any(value in {'alias', 'enable', 'hash', 'shopt', 'eval', 'trap', 'source'}
                           for _, value, _, _ in tokens)
                   and not any(value == '.' and start in shell_command_positions(tokens)
                               for _, value, start, _ in tokens)
                   and not shell_defines_function(tokens, shell_command_positions(tokens)))
    checked_words = [] if names_only else words
    legacy = any(parts is None or any('$[' in span for span, single in parts if not single) for parts in spans)
    expanded = lambda value: '$' in value or '`' in value
    unsafe_name = lambda value: '[' in value or expanded(value)
    for index, (raw, value, start, _) in enumerate(checked_words):
        parts = spans[index]
        if (start in arithmetic or legacy) and expanded(value):
            return 'array subscript evaluation rule (arithmetic)'
        printf_data = (printf_safe and index > 1 and words[0][0] == 'printf'
                       and words[1][1] and not words[1][1].startswith(('-', '$', '`'))
                       and not unresolved_shell_word(words[1][0])
                       and raw.startswith("'") and raw.endswith("'") and "'" not in raw[1:-1])
        if ((grep_data_token(words, index) or printf_data) and parts is not None
                and not any(any(char in span for char in '$`\\') for span, single in parts if not single)):
            continue
        # Bash can evaluate a stored subscript payload long after shell quote removal.
        if re.search(r'\[[^]]*(?:\$[({\[A-Za-z_]|\x60|[<>]\()', value):
            return 'array subscript evaluation rule (subscript payload)'
        raw_brackets, offset = [], 0
        for span, single in parts or [(raw, False)]:
            if not single:
                raw_brackets.extend(offset + match.start() for match in re.finditer(r'\[', span))
            offset += len(span)
        for text, brackets in ((raw, raw_brackets), (value, [match.start() for match in re.finditer(r'\[', value)])):
            for bracket in brackets:
                cursor, quote, depth = bracket + 1, '', 1
                while cursor < len(text):
                    char = text[cursor]
                    if char == '\\' and quote != "'":
                        cursor += 2
                        continue
                    if char == quote:
                        quote = ''
                    elif not quote and char in "'\"":
                        quote = char
                    elif not quote and char == '[':
                        depth += 1
                    elif not quote and char == ']':
                        depth -= 1
                        if depth == 0:
                            break
                    cursor += 1
                if re.search(r'\$[({\[A-Za-z_]|\x60|[<>]\(', text[bracket + 1:cursor]):
                    return 'array subscript evaluation rule (subscript payload)'
        offset = 0
        for span, single in parts or []:
            if not single:
                for arithmetic_text in re.finditer(r'\$\(\(|\$\[', span):
                    if expanded(raw[offset + arithmetic_text.end():]):
                        return 'array subscript evaluation rule (arithmetic)'
                for parameter in re.finditer(r'\$\{', span):
                    tail = raw[offset + parameter.end():]
                    braced = tail.partition('}')[0]
                    if any(char in braced for char in "\\'\"") or braced.count('[') > braced.count(']'):
                        braced = tail
                    if re.search(r':(?![-=?+])', braced) and expanded(tail):
                        return 'array subscript evaluation rule (arithmetic)'
            offset += len(span)
    if not names_only:
        return None

    names = {'printf', 'test', '[', '[[', 'declare', 'typeset', 'local', 'export', 'readonly', 'unset', 'read', 'wait', 'let'}
    for position, (raw, name, start, end) in enumerate(words):
        parts = spans[position]
        if (grep_data_token(words, position) and parts is not None
                and not any(any(char in span for char in '$`\\') for span, single in parts if not single)):
            continue
        unquoted = re.sub(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''', '', raw)
        if (any(char in unquoted for char in '{,')
                and (unsafe_name(name) or any(token[2] == end for token in tokens))
                and any(piece in names for piece in re.split(r'[{,}]', name))):
            return 'array subscript evaluation rule (name)'
        if name not in names:
            continue
        operands = []
        arguments = words[position + 1:]
        if name == '[[':
            start = next(index for index, token in enumerate(tokens) if token[2] == start)
            end = start + 1
            while end < len(tokens):
                token = tokens[end]
                substitution = (token[0] == '`' or token[0] == '(' and end > 0
                                and tokens[end - 1][3] == token[2]
                                and (tokens[end - 1][0].endswith('$') or tokens[end - 1][0] in {'<', '>'}))
                if substitution and end in groups:
                    end = groups[end] + 1
                elif token[0] == ']]':
                    break
                else:
                    end += 1
            arguments = tokens[start + 1:end]
            for index, word in enumerate(arguments):
                if word[1] in {'-eq', '-ne', '-lt', '-le', '-gt', '-ge'}:
                    if any(expanded(token[1]) for token in arguments[max(0, index - 1):index] + arguments[index + 1:index + 2]):
                        return 'array subscript evaluation rule (arithmetic)'
        filtered, index = [], 0
        while index < len(arguments):
            if re.fullmatch(r'\d*[<>]+', arguments[index][0]):
                index += 2
            else:
                filtered.append(arguments[index][1])
                index += 1
        arguments = filtered
        if name == 'printf':
            index = 0
            while index < len(arguments):
                option = arguments[index]
                if option == '--' or not option.startswith('-'):
                    break
                if option == '-v':
                    index += 1
                    operands.extend(arguments[index:index + 1])
                elif option.startswith('-v'):
                    operands.append(option[2:])
                index += 1
        elif name in {'test', '[', '[['}:
            operands.extend(right for left, right in zip(arguments, arguments[1:]) if left == '-v')
        elif name in {'declare', 'typeset', 'local', 'export', 'readonly', 'unset'}:
            indirect, options = False, True
            for value in arguments:
                if options and value == '--':
                    options = False
                elif options and value.startswith(('-', '+')):
                    indirect = indirect or name in {'declare', 'typeset', 'local'} and any(char in value for char in 'in')
                else:
                    target, separator, assigned = value.partition('=')
                    operands.append(target.removesuffix('+'))
                    if indirect and separator:
                        operands.append(assigned)
        elif name in {'read', 'wait'}:
            index, options = 0, True
            while index < len(arguments):
                value = arguments[index]
                if options and value == '--':
                    options = False
                elif options and value.startswith('-'):
                    for offset, option in enumerate(value[1:], 2):
                        if option in ('adinNptu' if name == 'read' else 'p'):
                            operand = value[offset:]
                            if not operand:
                                index += 1
                                operand = arguments[index] if index < len(arguments) else ''
                            if option == ('a' if name == 'read' else 'p'):
                                operands.append(operand)
                            break
                elif name == 'read':
                    operands.append(value)
                index += 1
        elif name == 'let':
            if any(expanded(value) for value in arguments):
                return 'array subscript evaluation rule (arithmetic)'
            operands.extend(arguments)
        if any(unsafe_name(value) for value in operands):
            return 'array subscript evaluation rule (name)'
    return None


def arithmetic_end(text, start, closing):
    """Match arithmetic delimiters without ending at a nested parenthesis or bracket."""
    cursor, depth, quote = start, [], ''
    while cursor < len(text):
        char = text[cursor]
        if char == '\\' and quote != "'":
            cursor += 2
            continue
        if char == quote:
            quote = ''
        elif not quote and char in "'\"":
            quote = char
        elif not quote:
            if not depth and text.startswith(closing, cursor):
                return cursor
            if char in '([':
                depth.append(')' if char == '(' else ']')
            elif depth and char == depth[-1]:
                depth.pop()
        cursor += 1
    return len(text)


def parameter_quote_mode(text, start):
    parameter = re.match(r'[!#]?(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*?#$!_-])(?:\[[^]]*\])?', text[start:])
    tail = text[start + parameter.end():] if parameter else text[start:]
    if re.match(r':?[-+=?]', tail):
        return 'word'
    if tail.startswith(('#', '%')):
        return 'pattern'
    if not tail or tail.startswith('}') or re.match(r':(?![-+=?])', tail):
        return 'arithmetic'
    return 'other'


def shell_substitution_bodies(text, arithmetic_quotes=False):
    """Keep substitution quote state separate from the surrounding shell word."""
    frames, quote, cursor, word_start = [], '', 0, True
    while cursor < len(text):
        char = text[cursor]
        context = frames[-1][0] if frames else ''
        double_operand = context == '}' and frames[-1][2] == '"'
        operand_mode = parameter_quote_mode(text, frames[-1][1]) if double_operand else ''
        if double_operand and char == "'" and operand_mode == 'other':
            raise ValueError('shell substitution boundary')
        if arithmetic_quotes and char == "'" and (
                context in {'))', ']'} and frames[-1][2] == '"'
                or double_operand and (operand_mode == 'arithmetic' or re.fullmatch(
                    r'[!#]?(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*?#$!_-])\[[^]]*',
                    text[frames[-1][1]:cursor]))):
            raise ValueError('shell substitution boundary')
        if (not quote and context == ')' and word_start
                and re.match(r'case(?=$|[\s;&|()])', text[cursor:])):
            raise ValueError('shell substitution boundary')
        if not quote and context not in {'}', '))', ']'} and char == '#' and word_start:
            end = text.find('\n', cursor)
            comment = text[cursor:len(text) if end < 0 else end]
            if context == '`':
                comment = comment.partition('`')[0]
            if any(marker in comment for marker in ('$(', '`', '${')):
                raise ValueError('shell comment substitution')
            cursor = len(text) if end < 0 else end + 1
            word_start = True
            continue
        if char == '\\' and quote != "'":
            cursor += 2
            word_start = False
            continue
        if quote == "'":
            if char == quote:
                quote = ''
        elif char == '`' and context == '`':
            _, start, quote, _ = frames.pop()
            yield text[start:cursor]
        elif text.startswith(('$((', '${', '$['), cursor):
            opening = 3 if text.startswith('$((', cursor) else 2
            closing = '))' if opening == 3 else '}' if text.startswith('${', cursor) else ']'
            frames.append((closing, cursor + opening, quote, 1))
            quote = ''
            cursor += opening
            word_start = False
            continue
        elif text.startswith('$(', cursor):
            frames.append((')', cursor + 2, quote, 1))
            quote = ''
            cursor += 2
            word_start = True
            continue
        elif char == '`':
            frames.append(('`', cursor + 1, quote, 1))
            quote = ''
            cursor += 1
            word_start = True
            continue
        elif char == quote:
            quote = ''
        elif char in "'\"" and not quote and not (char == "'" and double_operand and operand_mode == 'word'):
            quote = char
        elif not quote and frames:
            closing, start, outer_quote, depth = frames[-1]
            if char == '(' and closing in {')', '))'}:
                frames[-1] = (closing, start, outer_quote, depth + 1)
            elif char == ')' and closing == '))' and depth > 1:
                frames[-1] = (closing, start, outer_quote, depth - 1)
            elif char == '[' and closing == ']':
                frames[-1] = (closing, start, outer_quote, depth + 1)
            elif text.startswith(closing, cursor):
                if depth == 1:
                    frames.pop()
                    if closing == ')':
                        yield text[start:cursor]
                    quote = outer_quote
                    cursor += len(closing)
                    word_start = closing == ')'
                    continue
                frames[-1] = (closing, start, outer_quote, depth - 1)
        word_start = not quote and char in ' \t\n;&|()'
        cursor += 1
    for closing, start, _, _ in frames:
        if closing in {')', '`'}:
            yield text[start:]


def shell_brace_text(raw):
    """Keep bare braces separate from parameter expansion braces."""
    while '${' in raw:
        reduced = re.sub(r'\$\{[^{}]*\}', '', raw)
        if reduced == raw:
            break
        raw = reduced
    return re.sub(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''', '', raw)


def runtime_name_denial(text, tokens, arithmetic, groups, commands):
    """Refuse unresolved values where Bash recursively evaluates names or arithmetic."""
    reason = 'array subscript evaluation rule ('
    identifier = r'[A-Za-z_][A-Za-z0-9_]*'
    regions = []
    for index, token in enumerate(tokens):
        if token[2] in arithmetic:
            regions.append((token[2], token[3]))
    merged = []
    for start, end in regions:
        if merged and not text[merged[-1][1]:start].strip():
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    regions = merged
    # Token gaps contain comments; preserve offsets while discarding their inert text.
    source = [' ' if char != '\n' else '\n' for char in text]
    for _, _, start, end in tokens:
        source[start:end] = text[start:end]
    text = ''.join(source)
    quote, cursor, parameters = '', 0, []
    while cursor < len(text):
        if parameters and cursor == parameters[-1][0]:
            _, quote, _ = parameters.pop()
            cursor += 1
            continue
        char = text[cursor]
        if char == '\\' and quote != "'":
            cursor += 2
            continue
        double_operand = bool(parameters and parameters[-1][1] == '"' and parameters[-1][2] == 'word')
        if char == quote:
            quote = ''
        elif char in "'\"" and not quote and not (char == "'" and double_operand):
            quote = char
        elif quote != "'" and text.startswith(('$((', '$['), cursor):
            opening = 3 if text.startswith('$((', cursor) else 2
            closing = '))' if opening == 3 else ']'
            end = arithmetic_end(text, cursor + opening, closing)
            regions.append((cursor + opening, end))
        elif quote != "'" and text.startswith('${', cursor):
            start, end, inner_quote, brackets, braces = cursor + 2, cursor + 2, '', 0, 1
            mode = parameter_quote_mode(text, start)
            literal_single = (quote == '"' or double_operand) and mode == 'word'
            while end < len(text):
                current = text[end]
                if current == '\\' and inner_quote != "'":
                    end += 2
                    continue
                if current == inner_quote:
                    inner_quote = ''
                elif (current in "'\"" and not inner_quote
                      and not (current == "'" and literal_single)):
                    inner_quote = current
                elif not inner_quote:
                    if current == '[':
                        brackets += 1
                    elif current == ']':
                        brackets -= 1
                    elif text.startswith('${', end):
                        braces += 1
                        end += 1
                    elif current == '}' and brackets == 0:
                        braces -= 1
                        if braces == 0:
                            break
                end += 1
            body = text[start:end]
            if body.startswith('!') and not re.fullmatch(rf'!{identifier}(?:[*@]|\[[*@]\])', body):
                return reason + 'indirect)'
            parameter = re.match(rf'[!#]?{identifier}', body)
            if parameter:
                offset = parameter.end()
                if body[offset:offset + 1] == '[':
                    close = body.rfind(']')
                    subscript = body[offset + 1:close if close >= 0 else len(body)]
                    if re.search(r'\$|`|[<>]\(', subscript):
                        return reason + 'subscript payload)'
                    if subscript.strip() not in {'@', '*'}:
                        regions.append((start + offset + 1, start + (close if close >= 0 else len(body))))
                    offset = close + 1 if close >= 0 else len(body)
                if body[offset:offset + 1] == ':' and body[offset + 1:offset + 2] not in {'-', '=', '?', '+'}:
                    regions.append((start + offset + 1, end))
            parameters.append((end, '"' if quote == '"' or double_operand else quote, mode))
            quote = ''
            cursor = start - 1
        cursor += 1
    for raw, _, start, _ in tokens:
        match = re.match(rf'{identifier}\[(.*?)\](?:\+?=)', raw)
        if match and match[1].strip() not in {'@', '*'}:
            regions.append((start + match.start(1), start + match.end(1)))
    for opening, closing in groups.items():
        if tokens[opening][0] != '(' or not opening:
            continue
        if not re.fullmatch(rf'{identifier}=', tokens[opening - 1][1]):
            continue
        for raw, _, start, _ in tokens[opening + 1:closing]:
            match = re.match(r'\[([^]]*)\]=', raw)
            if match:
                regions.append((start + match.start(1), start + match.end(1)))
    name_commands = {'printf', 'test', '[', '[[', 'declare', 'typeset', 'local', 'export',
                     'readonly', 'unset', 'read', 'wait', 'let', 'mapfile', 'readarray', 'getopts'}
    attributes = {}
    for words in commands:
        if words and words[0][1].startswith('-') and any(
                tokens[closing][3] <= words[0][2] and not text[tokens[closing][3]:words[0][2]].strip()
                and opening > 0 and tokens[opening - 1][0] == '$'
                for opening, closing in groups.items()):
            return reason + 'name)'
        for index, (raw, value, start, end) in enumerate(words):
            for name, (attribute, declared_end) in attributes.items():
                read_removed = re.sub(rf'\$(?:{name}(?![A-Za-z0-9_])|\{{{name}\}})', '', value)
                if start > declared_end and re.search(rf'(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])', read_removed):
                    literal = rf'{re.escape(name)}=' + (r'[0-9]+' if attribute == 'i' else identifier)
                    if not re.fullmatch(literal, value):
                        return reason + 'attribute)'
            unquoted = re.sub(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''', '', raw)
            if (shell_brace_text(raw).startswith('{') and re.search(r'[,]|\.\.', shell_brace_text(raw))
                    and all(re.fullmatch(rf'{identifier}=.*', word[1], re.S) for word in words[:index])
                    and not re.match(rf'{identifier}=', value)):
                return reason + 'name)'
            arguments = words[index + 1:]
            if start in arithmetic or any(left <= start < right for left, right in regions):
                continue
            if value not in name_commands:
                command_start = 0
                while command_start < index and re.fullmatch(rf'{identifier}=.*', words[command_start][1], re.S):
                    command_start += 1
                while command_start < index and words[command_start][1] in {
                        'command', 'builtin', '!', 'time', 'exec', 'if', 'elif', 'while',
                        'until', 'then', 'do', 'else', '{'}:
                    wrapper = words[command_start][1]
                    command_start += 1
                    if wrapper in {'command', 'time'} and command_start < index and words[command_start][1] == '-p':
                        command_start += 1
                    if command_start < index and words[command_start][1] == '--':
                        command_start += 1
                prefix = command_start == index
                if (prefix and not re.match(rf'{identifier}=', value)
                        and any(char in raw for char in '$`') and any(
                        word[1].startswith('-') or any(char in word[1] for char in '$`[') for word in arguments)):
                    return reason + 'name)'
                continue
            if any(re.search(r'\{[^}]*?(?:,|\.\.)', shell_brace_text(word[0]))
                   and any(char in word[1] for char in '-$`') for word in arguments):
                return reason + 'name)'
            if value in {'printf', 'test', '[', 'wait'}:
                candidates, first = arguments, 0
                if value == 'printf':
                    first, ended_options = 0, False
                    while first < len(arguments) and arguments[first][1].startswith('-'):
                        if any(char in arguments[first][1] for char in '$`'):
                            return reason + 'name)'
                        if arguments[first][1] == '--':
                            ended_options = True
                            first += 1
                            break
                        if arguments[first][1] == '-v':
                            first += 1
                        first += 1
                    candidates = [] if ended_options else arguments[first:first + 1]
                for position, argument in enumerate(candidates, first):
                    arg_raw, arg_value, _, _ = argument
                    outside_quotes = re.sub(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''', '', arg_raw)
                    if value == 'printf':
                        if arg_value.startswith(('$', '`')) or any(char in outside_quotes for char in '*?['):
                            return reason + 'name)'
                        continue
                    if (re.search(r'\$[@*]|\[[@*]\]', arg_raw)
                            or any(char in outside_quotes for char in '$`')
                            or any(char in arg_value for char in '$`') and position + 1 < len(arguments)
                            and any(char in arguments[position + 1][1] for char in '$`[')):
                        return reason + 'name)'
            if value == 'let':
                regions.extend((word[2], word[3]) for word in arguments)
            elif value in {'declare', 'typeset', 'local'}:
                attribute = ''
                for arg_raw, argument, arg_start, arg_end in arguments:
                    if argument.startswith('-'):
                        if any(char in argument for char in '$`'):
                            return reason + 'attribute)'
                        attribute = 'i' if 'i' in argument else 'n' if 'n' in argument else attribute
                    elif re.match(rf'{identifier}=\(', argument):
                        for subscript in re.finditer(r'\[([^]]*)\]=', arg_raw):
                            regions.append((arg_start + subscript.start(1), arg_start + subscript.end(1)))
                    elif attribute:
                        target = argument.partition('=')[0]
                        if re.fullmatch(identifier, target):
                            attributes[target] = (attribute, arg_end)
                        if attribute == 'i' and '=' in argument:
                            regions.append((arg_start + arg_raw.find('=') + 1, arg_end))
            elif value in {'mapfile', 'readarray'}:
                operand, options = 0, True
                while operand < len(arguments):
                    argument = arguments[operand][1]
                    if options and argument == '--':
                        options = False
                    elif options and argument.startswith('-'):
                        for offset, option in enumerate(argument[1:], 2):
                            if option == 'C':
                                return reason + 'name)'
                            if option in 'dnOsuc':
                                if offset == len(argument):
                                    operand += 1
                                break
                    elif any(char in argument for char in '$`['):
                        return reason + 'name)'
                    operand += 1
            elif value == 'getopts' and len(arguments) > 1 and any(char in arguments[1][1] for char in '$`['):
                return reason + 'name)'
            elif value == '[[':
                token_index = next(i for i, word in enumerate(tokens) if word[2] == start)
                end_index = token_index + 1
                while end_index < len(tokens):
                    token = tokens[end_index]
                    substitution = (token[0] == '`' or token[0] == '(' and end_index > 0
                                    and tokens[end_index - 1][3] == token[2]
                                    and tokens[end_index - 1][0].endswith('$'))
                    if substitution and end_index in groups:
                        end_index = groups[end_index] + 1
                    elif token[0] == ']]':
                        break
                    else:
                        end_index += 1
                for position in range(token_index + 1, end_index):
                    if tokens[position][1] in {'-eq', '-ne', '-lt', '-le', '-gt', '-ge'}:
                        for neighbor in (position - 1, position + 1):
                            if neighbor < len(tokens):
                                word = tokens[neighbor]
                                if word[0] in {')', '`'} or neighbor in groups:
                                    return reason + 'arithmetic)'
                                regions.append((word[2], word[3]))
    numeric, assignments, numeric_scopes = set(), {}, {}
    control_words = []
    false_closer = False
    for words in commands:
        if words:
            previous = next((token for token in reversed(tokens) if token[2] < words[0][2]), None)
            if previous is not None and previous[0] not in {';', '&', '|', '(', ')', '`', '\n'}:
                continue
        time_prefix = False
        for index, word in enumerate(words):
            if re.fullmatch(rf'{identifier}=.*', word[1], re.S):
                break
            if word[0] != word[1]:
                break
            if time_prefix and word[0] in {'-p', '--'}:
                continue
            time_prefix = word[0] == 'time'
            if (index and word[0] in {'fi', 'done', 'esac'}
                    and any(words[index - 1][3] <= token[2] < word[2] for token in tokens)):
                false_closer = True
            control_words.append(word)
            if word[0] not in {'then', 'do', 'else', '{', '!', 'if', 'elif', 'time'}:
                break
    open_kinds = []
    for raw, _, start, end in sorted(control_words, key=lambda word: word[2]):
        before = next((token for token in reversed(tokens) if token[2] < start), ('',))
        after = next((token for token in tokens if token[2] >= end), ('',))
        if (raw in {'if', 'while', 'until', 'case', 'for', 'select', 'fi', 'done', 'esac'}
                and 'case' in open_kinds and after[0] in {'|', ')'}
                and not (raw == 'esac' and open_kinds[-1] == 'case' and before[0] not in {'|', '('})):
            false_closer = True
        if raw in {'if', 'while', 'until', 'case', 'for', 'select'}:
            open_kinds.append(raw)
        elif raw in {'fi', 'done'} and open_kinds and open_kinds[-1] == 'case':
            false_closer = True
        elif open_kinds and raw == {'if': 'fi', 'case': 'esac'}.get(open_kinds[-1], 'done'):
            open_kinds.pop()
    loop_ends, loop_stack = {}, []
    for raw, _, start, end in sorted(control_words, key=lambda word: word[2]):
        if raw in {'for', 'while', 'until', 'select'}:
            loop_stack.append(start)
        elif raw == 'done' and loop_stack:
            loop_ends[loop_stack.pop()] = end
    loop_starts = {start for raw, _, start, _ in control_words if raw == 'for'}
    loop_headers = []

    list_tokens = list(shell_without_redirections(tokens))

    def conditional_before(position):
        stack = []
        for raw, _, start, _ in sorted(control_words, key=lambda word: word[2]):
            if start >= position:
                break
            if raw in {'if', 'while', 'until', 'case', 'for', 'select'}:
                stack.append(raw)
            elif stack and raw == {'if': 'fi', 'case': 'esac'}.get(stack[-1], 'done'):
                stack.pop()
        if any(kind in {'if', 'while', 'until', 'case'} for kind in stack):
            return True
        before = []
        for token in list_tokens:
            if token[2] >= position:
                break
            if token[0] == '\n' and before and before[-1][0] in {'&', '|'}:
                continue
            before.append(token)
        boundary = max((index for index, token in enumerate(before) if token[0] in {';', '\n'}), default=-1)
        return (any(token[0] == '|' for token in before[boundary + 1:])
                or any(left[0] == right[0] == '&' and left[3] == right[2]
                       for left, right in zip(before[boundary + 1:], before[boundary + 2:])))

    def parallel_after(position):
        following = next((token for token in list_tokens if token[2] >= position), None)
        return following is not None and following[0] in {'|', '&'}

    for loop in re.finditer(r'\bfor\s*\(\(([^;]*);', text):
        if loop.start() not in loop_starts:
            continue
        opening = next((index for index, token in enumerate(tokens)
                        if token[0] == '(' and loop.start() < token[2] < loop.start(1)), None)
        if opening not in groups:
            continue
        header_end = tokens[groups[opening]][3]
        loop_headers.append((loop.start(1), header_end))
        scope_end = loop_ends.get(loop.start(), header_end)
        terms = loop[1].split(',')
        if all(re.fullmatch(rf'\s*{identifier}\s*=\s*[0-9]+\s*', term) for term in terms):
            for term in re.finditer(rf'({identifier})\s*=', loop[1]):
                numeric_scopes.setdefault(term[1], []).append((loop.start(1), scope_end))
                before = text[:loop.start(1) + term.start()]
                if (scope_end > header_end and not conditional_before(loop.start())
                        and not parallel_after(scope_end)
                        and not re.search(r'\b(?:for|select|function)\b|[({]', text[:loop.start()])
                        and not re.search(rf'(?<![A-Za-z0-9_]){term[1]}(?![A-Za-z0-9_])', before)):
                    numeric.add(term[1])
    for start, end in regions:
        match = re.match(rf'\s*({identifier})\s*=\s*[0-9]+(?=\s*(?:[,;)]|$))', text[start:end])
        if match:
            position = start + match.start(1)
            before = text[:position]
            region_close = max((tokens[closing][3] for opening, closing in groups.items()
                                if tokens[opening][2] < start < tokens[closing][3]), default=end)
            if (conditional_before(position) or parallel_after(region_close)
                    or any(left <= position < right for left, right in loop_headers)):
                continue
            if not re.search(rf'(?<![A-Za-z0-9_]){match[1]}(?![A-Za-z0-9_])', before):
                if re.search(r'(?:^|[;\n])\s*(?:for\s*)?\(\(\s*$', before):
                    numeric.add(match[1])
    for match in re.finditer(rf'(?<![A-Za-z0-9_])({identifier})=(?:[0-9]+|"?\$\(\([\s\S]*?\)\)"?)(?=\s*(?:[;\n]|$))', text):
        name, start, end = match[1], match.start(), match.end()
        assignments[start] = name
        before = text[:start]
        if (not re.search(rf'(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])', before)
                and re.search(r'(?:^|[;\n])\s*$', before)
                and not conditional_before(start) and not parallel_after(end)
                and not re.search(r'&&|\|\||[|({]|\b(?:if|while|until|case|for|select|function)\b', before)):
            numeric.add(name)
    destination_operands = set()
    for words in commands:
        for index, word in enumerate(words):
            if word[1] not in {'printf', 'read'}:
                continue
            for raw, value, start, _ in words[index + 1:]:
                if not value.startswith('-'):
                    break
                if value == '--':
                    break
                if (word[1] == 'printf' and value.startswith('-v') and len(value) > 2
                        or word[1] == 'read' and re.match(r'-[^adinNptu]*a.+', value)):
                    destination_operands.add(start)
    declaration_operands = {word[2] for words in commands for index, word in enumerate(words)
                            if any(previous[1] in {'declare', 'typeset', 'local', 'export', 'readonly'}
                                   for previous in words[:index])}
    code_operands = {word[2] for words in commands for index, word in enumerate(words)
                     if any(previous[1] in {'eval', 'trap'} for previous in words[:index])}
    command_positions = shell_command_positions(tokens)
    function_definition = shell_defines_function(tokens, command_positions)
    plain_code = {word[2] for words in commands for index, word in enumerate(words)
                  if word[0] == word[1] and word[1] in {'eval', 'trap'}
                  and all(previous[0] in {'then', 'do', 'else', '{', '!', 'if', 'elif'}
                          or re.fullmatch(rf'{identifier}=.*', previous[1], re.S)
                          for previous in words[:index])}
    if (false_closer or function_definition or any(value == 'source' or value == '.' and start in command_positions
                                   or value in {'eval', 'trap'} and start not in plain_code
                                   for _, value, start, _ in tokens)):
        numeric.clear()
        numeric_scopes.clear()
    for words in commands:
        for index, word in enumerate(words):
            if word[2] not in command_positions or word[1] not in {'eval', 'trap'}:
                continue
            numeric_scopes.clear()
            arguments = words[index + 1:]
            if word[1] == 'trap':
                if arguments and arguments[0][1] == '--':
                    arguments = arguments[1:]
                arguments = arguments[:1]
            if any(not (raw.startswith("'") and raw.endswith("'") and "'" not in raw[1:-1])
                   for raw, _, _, _ in arguments):
                numeric.clear()
            else:
                for _, code, _, _ in arguments:
                    code_tokens = shell_raw_words(code)
                    code_positions = shell_command_positions(code_tokens)
                    if (re.search(r'\(\s*\)', code)
                            or shell_defines_function(code_tokens, code_positions)
                            or any(code_value in {'source', 'eval', 'trap', 'function', '.'}
                                   for _, code_value, _, _ in code_tokens)):
                        numeric.clear()
    for name in numeric | numeric_scopes.keys():
        for raw, value, start, end in tokens:
            if assignments.get(start) == name and name in numeric:
                continue
            chars = list(raw)
            for left, right in regions:
                for position in range(max(left, start), min(right, end)):
                    if name in numeric or any(a <= position < b for a, b in numeric_scopes[name]):
                        chars[position - start] = ' '
            remaining = re.sub(rf'\$(?:{name}(?![A-Za-z0-9_])|\{{{name}\}})', '', ''.join(chars))
            name_operand = (value == name or start in code_operands or start in destination_operands
                            or start in declaration_operands and value.startswith((name + '=', name + '+=', name + '[')))
            if name_operand and ''.join(chars).strip():
                remaining = re.sub(rf'\$(?:{name}(?![A-Za-z0-9_])|\{{{name}\}})', '', value)
                if start in destination_operands:
                    remaining = re.sub(r'^-(?:v|[^adinNptu]*a)', '', remaining)
            else:
                remaining = re.sub(r'''(?:'[^']*'|"(?:\\.|[^"\\])*")''', '', remaining)
            if (name in remaining if start in code_operands else
                    re.search(rf'(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])', remaining)):
                numeric.discard(name)
                numeric_scopes.pop(name, None)
                break
    for start, end in regions:
        expression = text[start:end]
        for match in re.finditer(rf'(?<![A-Za-z0-9_#]){identifier}', expression):
            if (match[0] in numeric or any(left <= start + match.start() < right
                    for left, right in numeric_scopes.get(match[0], []))
                    or re.match(r'\s*=(?!=)', text[start + match.end():end])):
                continue
            return reason + 'arithmetic)'
    return None


# Lowercase zsh 5.9 special parameters: `${(ko)parameters[(R)*special*]}` with every module loaded.
ZSH_SPECIAL_PARAMETERS = frozenset((
    '_ aliases argv builtins cdpath commands dirstack dis_aliases dis_builtins dis_functions '
    'dis_functions_source dis_galiases dis_patchars dis_reswords dis_saliases epochtime errnos fignore '
    'fpath funcfiletrace funcsourcetrace funcstack functions functions_source functrace galiases '
    'histchars history historywords jobdirs jobstates jobtexts keymaps langinfo mailpath manpath mapfile '
    'module_path modules nameddirs options parameters patchars path pipestatus prompt psvar reswords '
    'saliases status sysparams termcap terminfo userdirs usergroups watch widgets zcurses_attrs '
    'zcurses_colors zcurses_keycodes zcurses_windows zsh_eval_context zsh_scheduled_events').split())
TEST_SHAPE_COMMANDS = frozenset((
    '[', 'test', 'cd', 'chmod', 'date', 'df', 'cat', 'head', 'tail', 'tr', 'wc', 'read', 'printf', 'echo',
    'exit', 'true', 'false', 'set'))
TEST_SHAPE_PLAIN = re.compile(r'[A-Za-z0-9_./%:+=,@-]+')
TEST_SHAPE_DOLLAR = re.compile(
    r'''\$(?:[?#]|[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*(?:(?:%%?|##?)[^$`(){}'"\\]*)?\})''')
TEST_SHAPE_PATH = re.compile(r'/[A-Za-z0-9_./@%+,-]*')
TEST_SHAPE_ASSIGNMENT = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=')
TEST_SHAPE_SET = re.compile(r'[-+][euxo]+|pipefail|errexit|nounset|xtrace')
TEST_SHAPE_NAME_DENIED = re.compile(r'functions|aliases|builtins|reswords|commands|options|parameters|bash_|env', re.I)
TEST_SHAPE_REDEFINE = re.compile(r'alias|function|disable|enable|hash|builtin', re.I)
TEST_SHAPE_OPERATORS = frozenset({';', '&', '|', '(', ')', '`', '\n', '<', '>'})


def test_shape_name(name):
    return bool(re.fullmatch(r'[a-z_][a-z0-9_]*', name) and name not in ZSH_SPECIAL_PARAMETERS
                and not TEST_SHAPE_NAME_DENIED.search(name))


def test_shape_word(raw, group=False):
    """True when a raw word is plain text, quotes and allowed `$` forms; `group` lets a final `$` open `$(`."""
    index = 0
    while index < len(raw):
        match = TEST_SHAPE_PLAIN.match(raw, index)
        if match:
            index = match.end()
        elif raw[index] == "'":
            index = raw.find("'", index + 1) + 1
            if not index:
                return False
        elif raw[index] == '"':
            index += 1
            while index < len(raw) and raw[index] != '"':
                if raw[index] in '\\`':
                    return False
                if raw[index] != '$':
                    index += 1
                    continue
                match = TEST_SHAPE_DOLLAR.match(raw, index)
                if match:
                    index = match.end()
                    continue
                if not raw.startswith('$(', index) or raw.startswith('$((', index):
                    return False
                depth, index = 0, index + 1
                while index < len(raw) and raw[index] != '"':
                    depth += (raw[index] == '(') - (raw[index] == ')')
                    index += 1
                    if not depth:
                        break
                if depth:
                    return False
            if index >= len(raw):
                return False
            index += 1
        elif raw[index] == '$':
            match = TEST_SHAPE_DOLLAR.match(raw, index)
            if match:
                index = match.end()
            elif group and index == len(raw) - 1:
                index += 1
            else:
                return False
        else:
            return False
    return True


def test_operand_limit(tokens, groups):
    """End offset of the longest whole-segment prefix whose `[` and `test` operands count as data."""
    count, boundary = len(tokens), 0

    def touching(index):
        return index + 1 < count and tokens[index][3] == tokens[index + 1][2]

    def word_end(index):
        """Index after the word at `index` and its `$(...)` group; None when the word fails the shape."""
        group = tokens[index][0].endswith('$') and touching(index) and tokens[index + 1][0] == '('
        if not test_shape_word(tokens[index][0], group):
            return None
        if not group:
            return index + 1
        closing = groups.get(index + 1)
        if closing is None or touching(index + 1) and tokens[index + 2][0] == '(':
            return None
        if closing + 1 < count and touching(closing) and tokens[closing + 1][0] not in TEST_SHAPE_OPERATORS:
            return None
        return closing + 1

    def fresh():
        return {'command': None, 'args': [], 'assigned': False, 'position': True,
                'bracket': False, 'closed': False, 'fi': False}

    def complete(segment):
        args = segment['args']
        if segment['bracket'] and not segment['closed']:
            return False
        if segment['command'] == 'printf':
            return not args or args[0].lstrip('"\'')[:1] not in {'-', '$'}
        if segment['command'] == 'read':
            return all(word == '-r' or test_shape_name(word) for word in args)
        if segment['command'] == 'set':
            return all(TEST_SHAPE_SET.fullmatch(word) for word in args)
        return True

    segment, index, descriptor = fresh(), 0, False
    while index < count:
        raw = tokens[index][0]
        if raw in {';', '\n', '|', '&'}:
            separator = tokens[index][2]
            if raw == '&' or raw == '|' and touching(index) and tokens[index + 1][0] in {'|', '&'}:
                if not (touching(index) and tokens[index + 1][0] == raw):
                    return boundary
                index += 1
            if not complete(segment):
                return boundary
            boundary = separator
            segment, index = fresh(), index + 1
        elif raw in {'(', ')', '`'}:
            return boundary
        elif raw in {'<', '>'}:
            end = index + 1 + (raw == '>' and touching(index) and tokens[index + 1][0] == '>')
            follows = end < count and touching(end - 1)
            if descriptor and end == index + 1 and follows and tokens[end][0] == '&':
                if not (end + 1 < count and touching(end) and tokens[end + 1][0] == '1'):
                    return boundary
                index, descriptor = end + 2, False
                continue
            if end >= count or tokens[end][0] in TEST_SHAPE_OPERATORS:
                return boundary
            descriptor = False
            index = word_end(end)
            if index is None:
                return boundary
        elif raw == '2' and touching(index) and tokens[index + 1][0] == '>':
            descriptor, index = True, index + 1
        elif segment['fi'] or segment['closed']:
            return boundary
        elif segment['position']:
            assignment = TEST_SHAPE_ASSIGNMENT.match(raw)
            if not segment['assigned'] and raw in {'if', 'then', 'elif', 'else', '!'}:
                index += 1
            elif not segment['assigned'] and raw == 'fi':
                segment['fi'], segment['position'] = True, False
                index += 1
            elif assignment:
                if not test_shape_name(assignment.group(1)):
                    return boundary
                index = word_end(index)
                if index is None:
                    return boundary
                segment['assigned'] = True
            elif segment['assigned'] or raw not in TEST_SHAPE_COMMANDS and not TEST_SHAPE_PATH.fullmatch(raw):
                return boundary
            else:
                segment['command'], segment['position'] = raw, False
                segment['bracket'] = raw == '['
                index += 1
        elif raw == ']' and segment['bracket']:
            segment['closed'] = True
            index += 1
        else:
            segment['args'].append(raw)
            index = word_end(index)
            if index is None:
                return boundary
    return tokens[-1][3] if tokens and complete(segment) else boundary


UNPROVEN_DIRECTORY_LABEL = ('inline interpreter code rule (program from a pipe)'
                            ': relative script after an unproven directory change')


def shell_changes_paths(tokens):
    if not tokens:
        return False
    name = tokens[0][0]
    if name in {'cd', 'pushd'}:
        return (len(tokens) != 2 or unresolved_shell_word(tokens[1][0])
                or not re.fullmatch(r'[\w./-]+', tokens[1][1]))
    if name == 'set':
        return any(unresolved_shell_word(token[0]) or not re.fullmatch(r'[-+\w]+', token[0])
                   for token in tokens[1:])
    if name in {'echo', 'printf', 'cat', 'head', 'tail', 'wc', 'grep'}:
        return any(token[0] in {'<', '>'} for token in tokens)
    return name != 'true' or len(tokens) != 1


PIPE_WRAPPER_FLAGS = {
    'env': {'-i', '--ignore-environment', '-v', '--debug'},
    'command': {'-p'}, 'exec': {'-c', '-l'}, 'nice': set(), 'nohup': set(),
    'timeout': {'--foreground', '--preserve-status', '-v', '--verbose'},
    'stdbuf': set(), 'sudo': {'-n', '--non-interactive', '-E', '--preserve-env', '-H', '-S', '-b'},
    'doas': {'-n'}, 'builtin': set(), 'time': {'-p'},
}


def shell_segment_command(words, command_positions):
    """Return the child command and whether a wrapper needs proof."""
    cursor, wrapped = 0, False
    while cursor < len(words):
        raw, value, start, _ = words[cursor]
        if not wrapped:
            if SHELL_ASSIGNMENT.match(raw) or raw in SHELL_COMMAND_PREFIXES:
                cursor += 1
                continue
            if start not in command_positions:
                return None, False
        name = os.path.basename(value)
        if name not in PIPE_WRAPPER_FLAGS:
            return words[cursor], wrapped
        wrapped = True
        if '/' in value or unresolved_shell_word(raw):
            break
        values = {'stdbuf': {'-i', '-o', '-e', '--input', '--output', '--error'},
                  'doas': {'-u'}}.get(name, WRAPPERS.get(name, set()))
        cursor += 1
        while cursor < len(words) and words[cursor][1].startswith('-'):
            raw, option, _, _ = words[cursor]
            key, attached, _ = option.partition('=')
            if unresolved_shell_word(raw) or name == 'env' and option.startswith(('-S', '--split-string')):
                return None, wrapped
            cursor += 1
            if option == '--':
                break
            if option in PIPE_WRAPPER_FLAGS[name]:
                continue
            if key in values and (not attached or key.startswith('--')):
                if not attached:
                    if cursor == len(words) or unresolved_shell_word(words[cursor][0]):
                        return None, wrapped
                    cursor += 1
            elif name == 'stdbuf' and re.fullmatch(r'-[ioe].+', option):
                continue
            elif name == 'nice' and re.fullmatch(r'-(?:n[+-]?)?[0-9]+', option):
                continue
            else:
                return None, wrapped
        if name == 'timeout':
            if (cursor == len(words) or unresolved_shell_word(words[cursor][0])
                    or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[smhd]?', words[cursor][1])):
                return None, wrapped
            cursor += 1
        if name in {'env', 'sudo'}:
            while cursor < len(words) and '=' in words[cursor][1]:
                raw, value, _, _ = words[cursor]
                if not SHELL_ASSIGNMENT.match(value) or unresolved_shell_word(raw):
                    return None, wrapped
                cursor += 1
    return None, wrapped


def launcher_word(words, index):
    name = os.path.basename(words[index][1])
    return name in {'xargs', 'parallel'} or name == 'find' and any(
        word[1] in {'-exec', '-execdir', '-ok', '-okdir'} for word in words[index + 1:])


def shell_launches_commands(words, command, paths_changed):
    data_consumer = (not paths_changed and command and command[0] in {'tee', 'grep', 'cat'}
                     and not any(SHELL_ASSIGNMENT.match(value) for _, value, start, _ in words
                                 if start < command[2]))
    return any(launcher_word(words, index) and not (
        data_consumer and word[2] > command[2] and re.fullmatch(r"(['\"]?)[\w./-]+\1", word[0]))
        for index, word in enumerate(words))


def launcher_may_change_paths(words, command):
    # Keep interpreter path checks conservative when an opaque wrapper may run a launcher.
    if command and not unresolved_shell_word(command[0]) and interpreter_name(command[1]):
        return False
    return any(launcher_word(words, index) and not (command == words[0] and grep_data_token(words, index))
               for index in range(len(words)))


def inline_interpreter_denial(command, cwd=None):
    env_directories = []
    chdir_wrapper = chdir_wrapper_present(command, env_directories)
    safe_directory = not chdir_wrapper and safe_directory_state(command, cwd)
    bases = [os.path.realpath(cwd or os.getcwd())]
    if safe_directory:
        bases.append(safe_directory)
    bases.extend(os.path.realpath(target) for target in env_directories)
    safe_base = all(base not in {'/proc', '/dev'} and not base.startswith(('/proc/', '/dev/'))
                    for base in bases)
    shell = literal_variables(shell_without_heredoc_bodies(command))
    lines = command.splitlines(keepends=True)
    if lines and ANY_PYTHON_HEREDOC.fullmatch(lines[0]) and not process_heredoc_denial(command):
        shell = shell[len(lines[0]):]
    pending = [(shell, (False, False, False), False)]
    seen = set()
    subscript_reason = None
    runtime_reason = None
    path_reason = None
    substitutions = []
    while pending or substitutions:
        if not pending:
            if subscript_reason:
                return subscript_reason
            pending, substitutions = substitutions, []
        text, inherited, inherited_paths = pending.pop()
        top_level = not seen
        text = shell_line_continuations(text)
        identity = (text, inherited, inherited_paths)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            tokens = shell_raw_words(text)
        except ValueError as error:
            return 'unparsed shell syntax rule: ' + str(error)
        if nested_work_exceeded(tokens, seen):
            return 'inline interpreter code rule (nesting limit)'
        nested = list(nested_shell_strings(tokens))
        bodies = list(shell_substitution_bodies(text))
        shell_nested = list(nested_shell_strings(tokens, include_env=False))
        nested_paths = bool(shell_nested or bodies
                            or any(token[0] == '`' or token[1] in {'eval', 'trap', 'coproc'}
                            or (token[0] == '(' and index > 0 and tokens[index - 1][0] in {'<', '>'}
                                and tokens[index - 1][3] == token[2]) for index, token in enumerate(tokens)))
        input_tokens = shell_raw_words(shell_line_continuations(shell))
        state = shell_input_state(tokens, text, shell_input_state(input_tokens, shell_line_continuations(shell), inherited))
        piped_input, directory, redirected = state
        if re.search(r'(?:\$\([^\n]*\)|`[^`\n]*`)[ \t]+(?:-[ceEpr]\b|--(?:eval|print)\b|-[a-zA-Z]*[ce]\b)', text):
            return 'inline interpreter code rule (unresolved command word)'
        arithmetic, stack = set(), []
        for index, (raw, value, start, end) in enumerate(tokens):
            if raw == '(':
                adjacent = (index + 1 < len(tokens) and tokens[index + 1][0] == '('
                            and end == tokens[index + 1][2])
                substitution = (index > 0 and tokens[index - 1][0].endswith('$')
                                and tokens[index - 1][3] == start)
                stack.append(adjacent or bool(stack and stack[-1] and not substitution))
            elif raw == ')':
                if stack:
                    stack.pop()
            elif stack and stack[-1]:
                arithmetic.add(start)
        try:
            groups, openings, backtick = {}, [], None
            for index, token in enumerate(tokens):
                if token[0] == '`':
                    if backtick is None:
                        backtick = index
                    else:
                        groups[backtick] = index
                        backtick = None
                elif token[0] == '(':
                    openings.append(index)
                elif token[0] == ')' and openings:
                    groups[openings.pop()] = index
            commands, ranges = [], [(0, len(tokens))]
            while ranges:
                cursor, end = ranges.pop()
                command_words = []
                while cursor < end:
                    token = tokens[cursor]
                    raw = token[0]
                    substitution = (cursor + 1 < end and tokens[cursor + 1][0] == '('
                                    and token[3] == tokens[cursor + 1][2]
                                    and (raw.endswith('$') or raw in {'<', '>'}))
                    opening = cursor + 1 if substitution else cursor if raw == '`' else None
                    if opening is not None:
                        closing = groups[opening]
                        ranges.append((opening + 1, closing))
                        if substitution and raw.endswith('$') and raw != '$':
                            command_words.append(token)
                        cursor = closing + 1
                        continue
                    redirect = raw in {'<', '>'} or (raw == '&' and cursor + 1 < end
                                and tokens[cursor + 1][0] == '>' and token[3] == tokens[cursor + 1][2])
                    if redirect:
                        if (command_words and command_words[-1][3] == token[2]
                                and re.fullmatch(r'\d+|\{[A-Za-z_][A-Za-z0-9_]*}', command_words[-1][0])):
                            command_words.pop()
                        cursor += 1
                        while (cursor < end and tokens[cursor][0] in {'<', '>', '&', '|'}
                               and tokens[cursor - 1][3] == tokens[cursor][2]):
                            cursor += 1
                        target_group = (cursor < end and (tokens[cursor][0] == '`' or
                            cursor + 1 < end and tokens[cursor + 1][0] == '('
                            and tokens[cursor][3] == tokens[cursor + 1][2]
                            and (tokens[cursor][0].endswith('$') or tokens[cursor][0] in {'<', '>'})))
                        if (cursor < end and not target_group
                                and tokens[cursor][0] not in {';', '|', '&', '(', ')', '`', '\n'}):
                            cursor += 1
                        continue
                    if raw in {';', '|', '&', '(', ')', '`', '\n'}:
                        commands.append(command_words)
                        command_words = []
                    else:
                        command_words.append(token)
                    cursor += 1
                commands.append(command_words)
            for command_words in commands:
                if subscript_reason is None:
                    subscript_reason = array_subscript_denial(command_words, arithmetic, tokens, groups, names_only=True)
            if runtime_reason is None:
                runtime_reason = runtime_name_denial(text, tokens, arithmetic, groups, commands)
        except Exception:
            if subscript_reason is None:
                subscript_reason = 'array subscript evaluation rule (parse error)'
        command_positions = shell_command_positions(tokens)
        # A case pattern can end with a parenthesis that does not close a pipe group.
        has_case = any(raw == 'case' and start in command_positions for raw, _, start, _ in tokens)
        test_shape = top_level and not TEST_SHAPE_REDEFINE.search(command)
        limit = test_operand_limit(tokens, groups) if test_shape else 0
        literal_search_context = test_shape and not any(token[0] in {'<', '>'} for token in tokens)
        segments, words, piped, pipe_groups = [], [], False, []
        runtime_paths = inherited_paths or nested_paths or shell_defines_function(tokens, command_positions) or any(
            token[1] in {'while', 'until', 'for', 'select'} and token[2] in command_positions for token in tokens)
        for index, token in enumerate(tokens):
            raw = token[0]
            if raw == '{' and token[2] in command_positions:
                pipe_groups.append(piped or any(pipe_groups))
            elif raw == '}' and token[2] in command_positions and pipe_groups:
                pipe_groups.pop()
            previous = tokens[index - 1] if index else None
            following = tokens[index + 1] if index + 1 < len(tokens) else None
            before = previous is not None and previous[3] == token[2]
            after = following is not None and token[3] == following[2]
            if raw == '&':
                if before and previous[0] == '|':
                    continue
                if before and previous[0] in {'<', '>'} or after and following[0] == '>':
                    words.append(token)
                    continue
                if not (before and previous[0] == '&' or after and following[0] == '&'):
                    runtime_paths = True
            if raw in {';', '&', '|', '(', ')', '`', '\n'}:
                if words:
                    segments.append((words, piped or any(pipe_groups)))
                    words = []
                if raw == '(':
                    pipe_groups.append(piped or any(pipe_groups))
                elif raw == ')' and pipe_groups:
                    pipe_groups.pop()
                if raw != '\n':
                    piped = (raw == '|' and not (before and previous[0] == '|')
                             and not (after and following[0] == '|')
                             or raw == '(' and token[2] > 0 and text[token[2] - 1] == '>')
            else:
                words.append(token)
        segments.append((words, piped or any(pipe_groups)))
        changing_segments = [shell_changes_paths(words) for words, _ in segments]
        classified = []
        for index, (words, piped) in enumerate(segments):
            command_words = list(shell_without_redirections(words))
            consumer, wrapped = shell_segment_command(command_words, command_positions)
            paths_changed = runtime_paths or any(changing_segments[:index]) or any(changing_segments[index + 1:])
            launches = shell_launches_commands(command_words, consumer, paths_changed)
            paths_changed = paths_changed or launcher_may_change_paths(command_words, consumer)
            classified.append((words, piped, paths_changed, launches, consumer, wrapped))
        shell_programs = set()
        for index, token in enumerate(tokens):
            if os.path.basename(token[1]) not in SHELL_INTERPRETERS:
                continue
            cursor = index + 1
            while cursor < len(tokens):
                option = tokens[cursor][1]
                if option in {'-o', '+o', '-O', '+O'}:
                    cursor += 2
                    continue
                if re.fullmatch(r'-[a-zA-Z]*c[a-zA-Z]*', option):
                    if cursor + 1 < len(tokens):
                        shell_programs.add(tokens[cursor + 1][2])
                    break
                if option.startswith('-') and option != '--':
                    cursor += 1
                    continue
                break
        for words, piped, paths_changed, launches, consumer, wrapped in classified:
            if subscript_reason is None:
                try:
                    subscript_reason = (array_subscript_denial(words, arithmetic, tokens, groups)
                                        or array_subscript_denial(words, arithmetic, tokens, groups, names_only=True))
                except Exception:
                    subscript_reason = 'array subscript evaluation rule (parse error)'
            reads_pipe = inherited[0] or piped or any(word[0] == '<' for word in words)
            if reads_pipe and launches and path_reason is None:
                path_reason = 'inline interpreter code rule (program from a pipe)'
            if reads_pipe and wrapped and path_reason is None:
                if (consumer is None or unresolved_shell_word(consumer[0])
                        or not re.fullmatch(r'[\w./+-]+', consumer[1])):
                    path_reason = 'inline interpreter code rule (unresolved command word)'
                elif os.path.basename(consumer[1]) in SHELL_INTERPRETERS:
                    path_reason = 'inline interpreter code rule (program from a pipe)'
            unproven_directory = chdir_wrapper or directory and not safe_directory
            segment_relative_denied = redirected or not safe_base or unproven_directory or reads_pipe
            directory_only = unproven_directory and safe_base and not reads_pipe
            prefix_end = next((index for index, word in enumerate(words)
                               if not SHELL_ASSIGNMENT.match(word[0])), len(words))
            first = words[prefix_end] if prefix_end < len(words) else None
            neutral_prefix = prefix_end > 0 and not any(
                interpreter_name(word[1]) or os.path.basename(word[1]) in STRING_WRAPPERS for word in words)
            path_part = r'(?:\$(?:PATH|\{PATH\})|\$(?:HOME|\{HOME\})(?:/[\w./@%+,-]*)?|/[\w./@%+,-]*)'
            if (piped_input and first and first[0] != '[' and first[1] != '$?'
                    and unresolved_shell_word(first[0])):
                return 'inline interpreter code rule (unresolved command word)'
            test_operands, test_commands, closing = set(), set(), None
            literal_ready = (literal_search_context and bool(words) and prefix_end == 0
                             and literal_search_patterns(words)
                             and not any(limit <= token[2] < words[0][2] and token[0] not in {';', '&', '|', '\n'}
                                         for token in tokens))
            if words and words[-1][3] <= limit:
                reserved_prefix = True
                for _, value, start, _ in words:
                    if closing is not None:
                        if closing and value == closing:
                            closing = None
                        else:
                            test_operands.add(start)
                    elif (reserved_prefix and start in command_positions
                          and not any(tokens[left][2] < start < tokens[right][2]
                                      for left, right in groups.items())):
                        closing = {'[': ']', '[[': ']]', 'test': ''}.get(value)
                        if closing is not None:
                            test_commands.add(start)
                    reserved_prefix = reserved_prefix and value in {
                        'if', 'elif', 'while', 'until', 'then', 'do', 'else', '!', '{'}
            for index, (raw, value, start, end) in enumerate(words):
                arguments = [word[1] for word in words[index + 1:]]
                neutral = neutral_prefix and index < prefix_end and bool(re.fullmatch(
                    rf'[A-Za-z_][A-Za-z0-9_]*=("?){path_part}(?::{path_part})*\1', raw))
                unresolved = (not neutral and raw != '[' and value != '$?' and start not in shell_programs
                              and start not in test_commands
                              and unresolved_shell_word(raw))
                names = '|'.join(re.escape(name) for name in (*INLINE_INTERPRETERS, 'python'))
                joined_code = (not neutral and unresolved_shell_word(raw) and bool(re.search(
                    rf'{names}|--(?:eval|print)|(?:^|[^\w])(?:-[ceEpr]|eval|run|repl)(?:$|[^\w])', raw))
                               and not read_only_argument_word(command, tokens, words, index))
                data = grep_data_token(words, index)
                if start not in test_operands and (joined_code or unresolved and not (literal_ready and data) and (
                        any(code_option(argument) for argument in arguments)
                        or arguments[:1] and arguments[0] in {'eval', 'run', 'repl'})):
                    return 'inline interpreter code rule (unresolved command word)'
                if data or (words[0][0] == 'ls' and read_only_argument_word(command, tokens, words, index)):
                    continue
                name = interpreter_name(value)
                if not name:
                    continue
                segment_text = text[words[0][2]:words[-1][3]]
                if redirected or any(word[0] == '<' for word in words) or re.search(r'[<>][ \t]*\(|=\(', text[end:]):
                    return 'inline interpreter code rule (program from a pipe)'
                # An independent pipeline does not feed this segment.
                if (index == 0 and start in command_positions and not reads_pipe and not paths_changed
                        and not has_case and re.fullmatch(r'[\w./-]+[ \t]+--version', segment_text)):
                    continue
                if not arguments and not piped:
                    if piped_input or any(token[0] in {'<', '|', '('} or token[0] == '{'
                                          for token in input_tokens + tokens):
                        return 'inline interpreter code rule (program from a pipe)'
                    continue
                if name != 'python':
                    short, long, subcommands = INLINE_INTERPRETERS[name]
                    if (name == 'deno' and arguments[:1] and arguments[0] in {'eval', 'repl', 'run'}
                            or any(argument in subcommands or argument.split('=', 1)[0] in long
                                   or argument.startswith('-') and not argument.startswith('--')
                                   and bool(set(argument[1:]) & set(short)) for argument in arguments[:1])):
                        return f'inline interpreter code rule ({name})'
                    script = arguments[0] if arguments else ''
                    unsafe_script = any(unsafe_script_path(script, base) for base in bases)
                    if (not script or script.startswith('-') or stdin_program_path(script) or unsafe_script
                            or (segment_relative_denied or piped) and not os.path.isabs(script)
                            or not re.fullmatch(r'[\w./:@%+,-]+', words[index + 1][0])):
                        if (script and not script.startswith('-') and not os.path.isabs(script)
                                and directory_only and not unsafe_script and not stdin_program_path(script)
                                and re.fullmatch(r'[\w./:@%+,-]+', words[index + 1][0])):
                            return UNPROVEN_DIRECTORY_LABEL
                        return ('inline interpreter code rule (program from a pipe)' if piped_input or stdin_program_path(script) or unsafe_script
                                or (segment_relative_denied or piped) and script and not os.path.isabs(script)
                                else f'inline interpreter code rule ({name})')
                    if paths_changed and path_reason is None:
                        path_reason = 'inline interpreter code rule (program from a pipe)'
                elif not arguments or any(stdin_program_path(argument) for argument in arguments):
                    return 'inline interpreter code rule (program from a pipe)'
                else:
                    kind, flags, operand, offset = python_program(arguments)
                    if kind == 'script' and operand < len(arguments):
                        script = arguments[operand]
                        unsafe_script = any(unsafe_script_path(script, base) for base in bases)
                        if (segment_relative_denied or piped) and not os.path.isabs(script) or unsafe_script:
                            if not os.path.isabs(script) and directory_only and not unsafe_script:
                                return UNPROVEN_DIRECTORY_LABEL
                            return 'inline interpreter code rule (program from a pipe)'
                    if (piped_input or piped) and (kind not in {'c', 'm', 'script'} or operand >= len(arguments)
                                        or 'i' in flags or any(word[1].startswith('PYTHONINSPECT=') for word in words)):
                        return 'inline interpreter code rule (program from a pipe)'
                    if (paths_changed and kind == 'script' and operand < len(arguments)
                            and path_reason is None):
                        path_reason = 'inline interpreter code rule (program from a pipe)'
        for token in nested:
            preceding_paths = next((changed for words, _, changed, *_ in classified
                                    if words and words[0][2] <= token[2] < words[-1][3]), inherited_paths)
            pending.append((token[1], state, True if token in shell_nested else preceding_paths))
        substitutions.extend((body, state, True) for body in bodies)
    return subscript_reason or runtime_reason or path_reason


def git_push(command):
    reduced = literal_variables(literal_ps_awk_filter(python_heredoc_shell(cat_heredoc_data(command))))
    try:
        shlex.split(reduced.replace('\\\n', ''), comments=False, posix=True)
    except ValueError:
        # A reduction that leaves unbalanced quotes misread the shell, so the original command is scanned.
        reduced = command
    return ('heredoc-then-run rule' if runs_heredoc_output(command) else shell_git_push(reduced))


SAFE_VALUE = r'[\w./@%+:,-]+'
ASSIGNMENT = rf'([A-Za-z_]\w*)=(["\']?)({SAFE_VALUE})\2'
# Commands that cannot assign a shell variable, so a literal assignment keeps its value for the whole script.
# Only read-only commands qualify; `tar`, `zip`, `xargs`, `find -exec` and `sed e` can launch other code.
LITERAL_STARTS = {'git', 'ls', 'cat', 'grep', 'rg', 'head', 'tail', 'wc', 'test'}
SET_OPTIONS = r'(?:\s+(?:[-+][euxo]+|pipefail|errexit|nounset|xtrace))*'
# The shell itself sets these (`cd` sets `PWD`), so a literal assignment does not fix their value.
SHELL_SET = re.compile(r'(?:PWD|OLDPWD|DIRSTACK|REPLY|MAPFILE|OPTARG|OPTIND|FUNCNAME|COPROC|MATCH|MBEGIN|MEND'
                       r'|(?:BASH|ZSH|COMP_|READLINE_|HIST)\w*)')


def single_quoted_spans(text):
    """Split shell text into `(span, single_quoted)` pairs, or return None for an unbalanced quote."""
    spans, start, double, index = [], 0, False, 0
    while index < len(text):
        if text[index] == '"':
            double = not double
        elif text[index] == "'" and not double:
            end = text.find("'", index + 1)
            if end < 0:
                return None
            spans += [(text[start:index], False), (text[index:end + 1], True)]
            start = index = end + 1
            continue
        index += 1
    return None if double else spans + [(text[start:], False)]


def literal_variables(command):
    """Replace `$NAME` and `${NAME}` with the value of a leading literal assignment such as `W=/repo/wt;`.

    An unquoted variable word-splits (`W='. push'` turns `git -C $W status` into a push), so its value must be known.
    It is known when the script, or the single-quoted script of a whole-command `bash -c`, starts with
    `NAME=value` statements joined by `;` or `&&`, nothing later mentions NAME except as `$NAME` or `${NAME}`, and no later command can
    assign a variable. Single-quoted text keeps `$NAME`, because a nested shell reads it without the value.
    """
    wrapped = re.fullmatch(r"(\s*(?:\S*/)?(?:ba|z)?sh +-l?c +')([^']*)('\s*)", command)
    head, script, tail = wrapped.groups() if wrapped else ('', command, '')
    if re.search(r'\$[(\'"$]|[`\\#]|[<>]\(|<<|IFS|\b(?:eval|exec|source|alias)\b', script):
        return command
    values, start = {}, 0
    for statement in re.split(r'(?<=[;\n])|(?<=&&)', script):
        body = re.sub(r'(?:;|\n|&&)$', '', statement).strip()
        if body and not re.fullmatch(rf'set{SET_OPTIONS}|(?:export\s+)?{ASSIGNMENT}(?:\s+{ASSIGNMENT})*', body):
            break
        for name, _, value in re.findall(ASSIGNMENT, body):
            values.setdefault(name, set()).add(value)
        start += len(statement)
    # zsh sets many lowercase names itself (`argv`, `dirstack`, `jobtexts`), so only uppercase names qualify.
    names = {name for name, found in values.items() if re.fullmatch(r'[A-Z][A-Z0-9_]*', name)
             and not SHELL_SET.fullmatch(name) and len(found) == 1 and 'push' not in next(iter(found)).lower()}
    rest = script[start:]
    spans = single_quoted_spans(rest)
    if not names or spans is None:
        return command
    # Single-quoted spans are literal here, so only the text outside them names or assigns this shell's variables.
    outside = ''.join("''" if single else span for span, single in spans)
    for name in names:
        for found in re.finditer(rf'(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])', outside):
            before, after = outside[:found.start()], outside[found.end():]
            # zsh reads `$W[1]` and `$W:s/x/y/` as a subscript and a modifier, so only a whole value qualifies.
            if not (before.endswith('$') and not after.startswith(('[', ':'))
                    or before.endswith('${') and after.startswith('}') and not after[1:].startswith(('[', ':'))):
                return command
    checked = re.sub(r'\d*[<>]\|?&?\d*-?', ' ', re.sub(r'\$\{([A-Za-z_]\w*)\}', r'$\1', outside))
    for segment in re.split(r'[;&|\n(){}]+', checked):
        words = re.sub(rf'^\s*(?:{ASSIGNMENT}(?:\s+|$))*', '', segment).split()
        if not words:
            continue
        if os.path.basename(words[0]) not in LITERAL_STARTS:
            return command

    def expand(use):
        name = use[1] or use[2]
        return next(iter(values[name])) if name in names else use[0]

    expanded = ''.join(span if single else re.sub(r'\$(?:([A-Za-z_]\w*)(?!\w)|\{([A-Za-z_]\w*)\})', expand, span)
                       for span, single in spans)
    return head + script[:start] + expanded + tail


# One left-to-right scan: a single-quoted span, a standalone `"$NAME"` word, or another double-quoted span.
SHELL_QUOTES = re.compile(r'''(?<!\$)'[^']*'|(?<![^\s;&|()])"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})"(?![^\s;&|()])|"[^"]*"''')


def quoted_variable(command, token):
    """Whether `command` references the variable `token` names only as standalone `"$NAME"` words.

    Other quotes must be inert literals, and the command must hold no escape, comment, heredoc, backtick, `${`
    expansion, array assignment, subscript or arithmetic, so shlex
    and the shell split it the same way and no nested shell or `eval` can re-read the quoted value as code.
    """
    # A double-quoted variable cannot word-split, so it can name a folder (`git -C "$W" status`). Any other
    # reference (`$W`, `x"$W"`, `"x $W"`, `${W:-x}`, `'git -C "$W"'`) could split into `. push`, so it refuses.
    match = re.fullmatch(r'\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})', token)
    if not match:
        return False
    name = match.group(1) or match.group(2)
    found = []

    def plain(quoted):
        variable = quoted.group(1) or quoted.group(2)
        if variable:
            found.append(variable)
            return ' '
        # A literal is inert when it holds no expansion and nothing shlex would read as a separator or an
        # assignment once it drops the quotes (`';'`, `'X=1'`).
        text = quoted.group(0)
        unsafe = r'[$`";&|()=]' if text[0] == "'" else r'[$`\\\';&|()=]'
        return '"' if re.search(unsafe, text[1:-1]) else '_'

    rest = SHELL_QUOTES.sub(plain, command)
    # `${E:-:;git ...}` and `a=(git ...)` hold a `;` or `(` that shlex reads as a command start and the shell does not.
    # Arithmetic (`((...))`, `$[...]`, a `a[...]=` subscript) evaluates the quoted value as an expression, and an
    # array subscript there runs commands. Only the standalone `[` and `]` words of a test command stay.
    brackets = re.sub(r'(?<![^\s;&|()])[][](?![^\s;&|()])', ' ', rest)
    # Any `(` other than `$(` can open a word list (`@(...)`, `a=(...)`, zsh `for x (...)`) that keeps separators as
    # text, so only command substitution stays.
    return (name in found and re.search(r'[\\`\'"#[\]\n]|<<|\$\{|\(\(|(?<!\$)\(', brackets) is None
            and re.search(rf'\$(?:{name}\b|\{{{name}\b)', rest) is None)


def git_read_words(words, *, exact_grep=False):
    """Recognize Git search and listing argv with only literal options."""
    if exact_grep:
        # The exact form has a quoted pattern and explicit pathspecs. Only it takes these single-letter flags.
        options = r'-[niwFElc]|-e'
        commands = {'grep'}
    else:
        while words[:1] == ['-C'] and len(words) > 1 and re.fullmatch(r'[\w./-]+', words[1]):
            words = words[2:]
        options = r'-[nilwEFvz]+|-[ABC][0-9]*'
        commands = {'ls-files', 'ls-tree', 'grep'}
    return bool(words) and words[0] in commands and all(
        re.fullmatch(rf'{options}|--|(?!-).*', word, re.S) for word in words[1:])


SAFE_GREP_LETTERS = 'nilwEFvcoqhHsxrRL'


def literal_search_shell(command):
    """Recognize one literal cd/find/grep/ls chain without granting any process or write option."""
    text = command.removesuffix('\n')
    if not text or '\n' in text:
        return False
    spans = single_quoted_spans(text)
    if spans is None:
        return False
    outside = ''.join('_' if quoted else span for span, quoted in spans)
    if re.search(r'[$`\\"()<>;|!{}#~]', outside):
        return False
    tokens = list(re.finditer(r"'[^']*'|[^\s']+", text))
    segments, current, end = [], [], 0
    for token in tokens:
        if text[end:token.start()].strip() or end and token.start() == end:
            return False
        raw = token[0]
        if raw == '&&':
            if text[token.start() - 1:token.start()] != ' ' or text[token.end():token.end() + 1] != ' ' or not current:
                return False
            segments.append(current)
            current = []
        else:
            if '&' in raw and not raw.startswith("'"):
                return False
            current.append(raw)
        end = token.end()
    if not current:
        return False
    segments.append(current)
    plain = lambda word: re.fullmatch(r'[\w./:@%+,-]+', word) is not None
    path = lambda word: plain(word) and not word.startswith('-')
    value = lambda word: plain(word) or len(word) >= 2 and word[0] == word[-1] == "'"
    for words in segments:
        command, arguments = words[0], words[1:]
        if command == 'cd':
            if len(arguments) != 1 or not path(arguments[0]):
                return False
        elif command == 'find':
            cursor = 0
            while cursor < len(arguments) and path(arguments[cursor]):
                cursor += 1
            if not cursor:
                return False
            while cursor < len(arguments):
                if (arguments[cursor] not in {'-name', '-iname', '-path', '-ipath', '-type', '-maxdepth', '-mindepth'}
                        or cursor + 1 >= len(arguments) or not value(arguments[cursor + 1])):
                    return False
                cursor += 2
        elif command == 'grep':
            cursor = 0
            while cursor < len(arguments) and arguments[cursor].startswith('-'):
                option = arguments[cursor]
                if option in {'-A', '-B', '-C', '-m'}:
                    cursor += 1
                    if cursor == len(arguments) or not arguments[cursor].isdigit():
                        return False
                elif not re.fullmatch('-[' + SAFE_GREP_LETTERS + ']+', option):
                    return False
                cursor += 1
            if (cursor + 1 >= len(arguments) or not value(arguments[cursor])
                    or arguments[cursor].startswith("'-")
                    or not all(path(word) for word in arguments[cursor + 1:])):
                return False
        elif command == 'ls':
            cursor = 0
            while cursor < len(arguments) and arguments[cursor].startswith('-'):
                if not re.fullmatch(r'-[laAhdtrS1R]+', arguments[cursor]):
                    return False
                cursor += 1
            if cursor == len(arguments) or not all(
                    not word.startswith('-') and re.fullmatch(r'[\w./:@%+,*?-]+', word)
                    for word in arguments[cursor:]):
                return False
        else:
            return False
    return True


def shell_git_push(command):
    """Scan Git commands and shell-wrapper strings without regex backtracking."""
    values = {'-C', '-c', '--git-dir', '--work-tree', '--namespace',
              '--config-env', '--super-prefix', '--attr-source', '--shallow-file'}
    folders = {'-C', '--git-dir', '--work-tree'}
    pending = [command]
    seen = set()
    while pending:
        text = pending.pop().replace('\\' + '\n', '')
        if text in seen:
            continue
        seen.add(text)
        try:
            lexer = shlex.shlex(text, posix=True, punctuation_chars='();<>|&`')
            lexer.whitespace_split = True
            lexer.commenters = ''
            tokens = list(lexer)
        except ValueError as error:
            # The text cannot be split, so `git` with a writer word or any expansion or escape denies.
            if re.search(r'\bgit\b', text) and (
                    re.search(r'\b(?:push|send-pack|http-push)\b', text.translate(str.maketrans('', '', '$`*?[]{},')))
                    or re.search(r'[$`\\]', text)):
                return 'unparsed shell syntax rule: ' + str(error)
            continue
        # An expansion or glob can assemble the executable (`$'git' $'push'`), so with any
        # `push` spelling it denies. Exclude only the literal receipt keys `pushed:` and `pushes:` before
        # normalization; brace lists must retain the conservative substring check.
        # A rare false denial remains, for example `echo $X; git stash push`.
        # Plain `$NAME` expansions under the default IFS cannot slice or split a word, so only a whole `push`
        # word can become the subcommand; `$S/prepush-results.txt` is a path.
        plain = ('IFS' not in text
                 and not re.search(r'[`*?[{\\]|\$', re.sub(r'\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})', '', text)))
        expansion = str.maketrans('', '', '$`*?[]{},')
        # Delete each expansion and quote first, so `"$G"push` reads `push` while `$S/prepush` does not.
        words = re.sub(r'["\']', '', re.sub(r'\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})', '', text))
        # Many builtins assign a variable from their arguments (`printf -v`, zsh `print -v`), so the relaxation
        # holds only when every command starts with a command that cannot assign one.
        read_only_starts = all(part.split()[0] in READ_ONLY_STARTS
                               for part in re.split(r'[;&|\n]+', words) if part.strip())
        plain = plain and read_only_starts
        # Single quotes keep a glob literal, so a quoted pathspec (`git ls-files '*pre-push*'`) is file text when
        # every command is a plain read. Every quoted word must be a pathspec or plain text, and no newline, process
        # substitution, redirect, other quote, glob or expansion may remain. Commands are checked on the shell's own
        # words, so a quoted word never reads as a command or subcommand plus options. Git may take only `-C`, then
        # `ls-files`, `ls-tree` or `grep` with listed options, so no argument picks a pager or helper; configured
        # helpers apply to the same reads without a glob, so this exception adds none.
        unquoted = re.sub(r"(?<![^\s;&|])'(?:(?!-)[\w./:!*?@%+,^~-]*|(?![- ])[\w ./:@%+,^~-]*)'(?![^\s;&|])", '_', text)
        segments, current = [], []
        for token in tokens:
            if token and set(token) <= set(';&|'):
                segments.append(current)
                current = []
            else:
                current.append(token)
        segments.append(current)
        literal_globs = (read_only_starts and '\n' not in text and not re.search(r'[*?[\]{}$`\\()<>\'"]', unquoted)
                         and all(not segment or segment[0] in READ_ONLY_STARTS and (
                             segment[0] != 'git' or git_read_words(segment[1:])) for segment in segments))
        if plain:
            spelled = re.search(r'(?<![A-Za-z0-9_])(?:push|send-pack)(?![A-Za-z0-9_])',
                                re.sub(r'(?<!\w)push(?:ed|es)(?=\s*:)', '', words))
        else:
            spelled = any(word in re.sub(r'(?<!\w)push(?:ed|es)(?=\s*:)', '', token).translate(expansion)
                          for token in tokens for word in ('push', 'send-pack'))
        literal_search = literal_search_shell(text)
        if not (literal_globs or literal_search) and any(set(token) & set('$`*?[{') for token in tokens) and spelled:
            return 'git writer expansion or glob rule'
        expect_subcommand = skip_value = folder_value = False
        # Only a `git` that starts a command reads its own arguments; `eval git -C "$W"` or `watch git ...`
        # re-reads them, where a quoted value can split again.
        command_start = git_command = True
        wrapper, wrapper_value, value_option = None, False, None
        for token in tokens:
            # A wrapper (`env`, `nohup`, `xargs`, `sudo`) runs its first non-option argument as the command word.
            command_word = command_start
            if set(token) & set(';&|()'):
                wrapper = None
            elif wrapper and not command_start:
                if wrapper_value:
                    wrapper_value = False
                elif token.startswith('-'):
                    wrapper_value = token in WRAPPERS[wrapper]
                elif not (re.match(r'[A-Za-z_]\w*=', token)
                          or wrapper == 'timeout' and re.fullmatch(r'[\d.]+[smhd]?', token)):
                    command_word, wrapper = True, None
            if any(char.isspace() for char in token):
                pending.append(token)
                if re.match(r'[A-Za-z_]\w*=', token):
                    pending.append(token.split('=', 1)[1])
            # A separator ends the `git` command, so a later command's `-C "$X"` is never read as git's folder.
            # shlex glues `);` into one token, and a newline gives none, so the remainder check refuses newlines.
            if set(token) & set(';&|()'):
                git_command = False
            if folder_value and git_command and quoted_variable(command, token):
                skip_value = folder_value = False
                value_option = None
                continue
            # An expansion, glob, quoting form, or redirection before the subcommand can hide it,
            # so it denies. Writers write `git -C . status 2>&1`, never `git $'push'` or `git {push,}`.
            if expect_subcommand and set(token) & set('(`<>${*?['):
                return 'git hidden subcommand rule'
            # An alias that runs a shell command (`!sh`) or a remote writer turns any subcommand into a push.
            if expect_subcommand and (
                    value_option == '-c' and alias_runs_writer(token)
                    or token.startswith('-c') and token != '-c' and alias_runs_writer(token[2:])
                    or value_option == '--config-env' and token.lower().startswith('alias.')
                    or token.lower().startswith('--config-env=alias.')):
                return 'git configured alias writer rule'
            if skip_value:
                skip_value = folder_value = False
                value_option = None
                continue
            if expect_subcommand:
                if token in values:
                    skip_value = True
                    folder_value = token in folders
                    value_option = token
                    continue
                if token in REMOTE_WRITERS:
                    return f'git remote writer rule ({token})'
                # Options and other non-word tokens stay pending; a plain word is the subcommand.
                if re.fullmatch(r'[a-z][a-z0-9-]*', token):
                    expect_subcommand = False
            # `git-push` runs a push. A glob or an expansion in the command word (`git-pu*`, `$G-push`) can match it;
            # in an argument it is only a file name (`ls g*`).
            base = os.path.basename(re.sub(r'\$(?:[A-Za-z_]\w*|\{[^}]*\})', '*', token))
            if base in REMOTE_WRITER_NAMES or command_word and set(base) & set('*?[') and base.strip('*?') and any(
                    fnmatch.fnmatchcase(name, base) for name in REMOTE_WRITER_NAMES):
                return 'git remote writer executable rule'
            if command_word and base in WRAPPERS:
                wrapper, wrapper_value = base, False
            # Git reads `GIT_CONFIG_*` from the environment, so a value that spells a remote writer can alias one,
            # and a key or parameter list that defines an alias can, whatever the value.
            if re.match(r'GIT_\w*=', token) and any(word in token for word in REMOTE_WRITERS):
                return 'git writer environment rule'
            if (re.match(r'GIT_CONFIG_(?:KEY_\w*|PARAMETERS)=', token)
                    and (re.search(r'alias', token, re.I) or set(token) & set('$`\\'))):
                return 'git alias environment rule'
            if os.path.basename(token) == 'git':
                expect_subcommand = True
                git_command = command_start
            command_start = (not token.strip(';&|(') or command_start and re.match(r'[A-Za-z_]\w*=', token) is not None)
    return False


def role(data, name):
    return re.match(rf'^(ship:)?{name}--', data.get('agent_type') or '') is not None


def git_commit_step(command):
    """Whether the whole shell text after the first heredoc is one line of plain `git add` and `git commit` steps."""
    lines = command.splitlines(keepends=True)
    # Only a whole known header counts; a quoted delimiter keeps backslash-newline literal, so a physical line ends the body.
    match = re.fullmatch(rf"(?:cd(?: --)? [\w./-]+ && )?(?:/usr/bin/)?{PYTHON_NAME}(?: -[IB]+)* - "
                         r"<<(-?)(['\"])([_a-zA-Z0-9]+)\2[ \t]*\n?", lines[0]) if lines else None
    if not match:
        return False
    for end in range(1, len(lines)):
        line = lines[end].removesuffix('\n')
        if (line.lstrip('\t') if match[1] else line) == match[3]:
            tail = ''.join(lines[end + 1:]).strip()
            # Single-quoted text is inert, so only the shell outside it must be plain words joined by `&&`.
            bare = re.sub(r"'[^']*'", "''", tail)
            steps = bare.split('&&')
            return ('\n' not in tail and not re.search(r"""[;|&()<>$`\\"'#=]""", ''.join(steps).replace("''", ''))
                    and all(re.fullmatch(r'\s*git\s+(add|commit)(\s+\S+)*\s*', step) for step in steps))
    return False


def deny(reason):
    retry = ('Keep the work pending. Retry only after you meet the rule above. '
             'If blocked, report the blocked step, the rule, and the next permitted action to the role named above. '
             'If no role is named, report it to your superior or in this conversation.')
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason + '\n' + retry}}))
    sys.exit(0)


# Advisory warnings and input rewrites that `pre` prints when no rule denies the call.
WARNINGS, UPDATED_INPUT = [], {}


def warn(rule, text):
    if f'{rule}: {text}' not in WARNINGS:
        WARNINGS.append(f'{rule}: {text}')


def ledger_script():
    return Path(__file__).resolve().parents[1] / 'skills/ship/scripts/ledger.py'


def load_ledger():
    spec = importlib.util.spec_from_file_location('ledger', ledger_script())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ponytail: this text guard misses credential-backed writes via env clearing, direct ssh, token HTTP, existing gh aliases and extensions, Bash writes to gh configuration, command words built from variables or bracket globs, bare repository configuration via `-C`, writer-created file names, and files written then run; upgrade to an isolated read-only credential.
COMMIT_MESSAGE = re.compile(r"""((?:^|\s)(?:-[A-Za-z]*m|--message)(?:\s+|=))(?:'[^']*'|"[^$`\\"]*")+(?=\s|$)""")


def commit_message_removed(command):
    """Blank each quoted -m/--message value of a plain `git add`/`git commit` chain; return other commands unchanged."""
    bare = COMMIT_MESSAGE.sub(r"\1''", command)
    words = re.sub(r"'[^']*'|" r'"[^$`\\"]*"', "''", command)
    steps = words.split('&&')
    if re.fullmatch(r'\s*cd\s+\S+\s*', steps[0]):
        steps = steps[1:]
    if (not steps or re.search(r"""[\n;|&()<>$`\\"'#]""", words.replace('&&', '').replace("''", ''))
            or re.search(r'\s(?:-[A-Za-z]*[ect]|--[ert])', words)
            or not all(re.fullmatch(r'\s*git\s+(?:-C\s+\S+\s+)?(?:add|commit)(?:\s+\S+)*\s*', step)
                       for step in steps)):
        return command
    return bare


# Exact pairs preserve the existing admitted config and environment cases.
WRITER_VALUE_ALLOWLIST = {
    ('push.default', 'current'), ('core.pager', 'cat'), ('alias.lg', 'log'),
    ('color.ui', 'never'), ('core.fsmonitor', 'false'),
    ('remote.origin.url', 'https://github.com/o/gh-tools.git'),
    ('GIT_OPTIONAL_LOCKS', '0'), ('GIT_CONFIG_COUNT', '1'),
    ('GIT_CONFIG_KEY_0', 'core.pager'), ('GIT_CONFIG_VALUE_0', 'cat'),
}


def writer_git_control_path(path):
    """Whether a literal or resolved path reaches Git state or external configuration."""
    path = os.path.expanduser(path)
    for candidate in (os.path.abspath(path), os.path.realpath(path)):
        if re.search(r'/(?:\.git(?:/|$)|\.gitconfig(?:/|$)|\.config/git(?:/|$)|[^/]+\.git/(?:config(?:/|$)|hooks(?:/|$)))',
                     candidate, re.I):
            return True
    return False


WRITER_GIT_PATH_COMMAND_ALLOWLIST = set()


def writer_git_component_pattern(component):
    """Match brace alternatives without constructing expanded command words."""
    pattern, depth = '', 0
    for char in component:
        if char == '{':
            pattern += '(?:'
            depth += 1
        elif char == '}' and depth:
            pattern += ')'
            depth -= 1
        elif char == ',' and depth:
            pattern += '|'
        else:
            pattern += re.escape(char)
    return not depth and re.fullmatch(pattern, '.git') is not None


def writer_git_file_denial(command, cwd=None):
    """Refuse Git path pieces independently of the program that receives them."""
    if command in WRITER_GIT_PATH_COMMAND_ALLOWLIST:
        return None
    words = shell_raw_words(shell_without_heredoc_bodies(commit_message_removed(command)))
    for raw, value, _, _ in words:
        active = shell_brace_text(raw)
        if any('/' in piece.partition('{')[2] for piece in active.split('}')[:-1]):
            return 'git control path brace slash rule'
        for part in value.split('='):
            part = re.sub(r'^-[a-z]+', '', part, flags=re.I)
            if re.search(r'(?<![a-z0-9_-])\.git(?![a-z0-9_-])', part, re.I):
                return 'git control path component rule'
            for piece in re.split(r'''[\s,'"]+''', part):
                if piece and writer_git_control_path(os.path.join(cwd or os.getcwd(), os.path.expanduser(piece))):
                    return 'git control path resolved rule'
            for component in part.casefold().split('/'):
                if active and component.startswith('.') and fnmatch.fnmatchcase('.git', component):
                    return 'git control path glob rule'
                if '{' in active and ',' in active and writer_git_component_pattern(component):
                    return 'git control path brace rule'
    return None


def writer_git_config_read(words):
    """Admit only config read modes, location selectors and their literal operands."""
    modes = {'--get', '--get-all', '--get-regexp', '--get-urlmatch', '--list', '-l',
             '--get-color', '--get-colorbool', '--show-origin', '--show-scope', '--name-only', '-z', '--null',
             '--includes', '--no-includes', '--global', '--local', '--system', '--worktree'}
    values = {'--file', '-f', '--blob', '--type', '--default'}
    operands, read_mode, skip = [], False, False
    for word in words:
        if skip:
            skip = False
            continue
        if word in values:
            skip = True
        elif word in modes:
            read_mode = read_mode or word.startswith('--get') or word in {'--list', '-l'}
        elif word.startswith('-'):
            if not any(word.startswith(option + '=') for option in values):
                return False
        else:
            operands.append(word)
    return not skip and (read_mode or len(operands) == 1 or operands[:1] in (['get'], ['list'])) and not any(
        word in {'set', 'unset', 'rename-section', 'remove-section', 'edit'} for word in operands[:1])


def writer_trigger_text(command):
    """Keep shell quote joining and attached quoted operands visible to trigger checks."""
    return re.sub(r'''['"\\]''', '', command) + '\n' + re.sub(r'''['"\\]''', ' ', command)


def writer_repository_selector(option, value):
    return option == '--work-tree' and value == '.'


def writer_quoted_grep_data(command):
    if "'" not in command or '"' not in command:
        return command
    try:
        tokens = shell_raw_words(command)
    except ValueError:
        return command
    words, spans = [], []
    for token in [*tokens, (';', '', 0, 0)]:
        if token[0] not in {';', '&', '|', '(', ')', '`', '\n'}:
            words.append(token)
            continue
        if words and words[0][0] == 'grep' and literal_search_shell(' '.join(word[0] for word in words)):
            for index, (raw, value, start, end) in enumerate(words[1:], 1):
                if (raw.startswith("'") and '"' in value and re.search(r'\bgh\b', value)
                        and not hidden_gh_api_calls(value.replace('"', '').replace('\\', ''))
                        and read_only_argument_word(command, tokens, words, index, literal_grep_anchor=True)):
                    spans.append((start, end))
        words = []
    for start, end in reversed(spans):
        command = command[:start] + "'pattern'" + command[end:]
    return command


def writer_gh_denial_main(command, depth=0):
    if depth == 0:
        command = writer_quoted_grep_data(commit_message_removed(command))
    command = cat_heredoc_data(command).replace('\\\n', '')
    unquoted = re.sub(r'''['"\\]''', '', command)
    if not re.search(r'\bgh\b', unquoted):
        return None
    if depth >= 4:
        return 'Writers cannot run deeply nested GitHub commands.'
    reason = 'Writers may run only read-only gh commands.'
    reads = {'pr': ('view', 'list', 'checks', 'diff', 'status'),
             'issue': ('view', 'list', 'status'), 'run': ('view', 'list', 'watch'),
             'repo': ('view',), 'workflow': ('view', 'list')}
    if any(marker in command for marker in ('$(', '<(', '>(', '`')):
        return reason
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n()')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        lexer.commenters = ''
        tokens = list(lexer)
    except ValueError as error:
        return 'unparsed shell syntax rule: ' + str(error)
    for token in tokens:
        if any(char.isspace() or char in ';&|()' for char in token):
            nested = writer_gh_denial_main(token, depth + 1)
            if nested:
                return nested
    segments, segment = [], []
    for index, token in enumerate(tokens):
        redirect = (token == '&' and (segment and segment[-1].endswith(('<', '>'))
                    or index + 1 < len(tokens) and tokens[index + 1].startswith('>')))
        if token and all(char in ';&|\n()' for char in token) and not redirect:
            segments.append(segment)
            segment = []
        else:
            segment.append(token)
    segments.append(segment)
    for words in segments:
        if not any(re.search(r'\bgh\b', word) for word in words):
            continue
        if 'api' in words and any(word.strip('/') == 'graphql' for word in words) and any(
                GH_FIELD.fullmatch(word) for word in words):
            return 'writers cannot send GraphQL requests; use a REST GET with the query in the path'
        exempt = False
        for word in words:
            if any(char in word for char in '$`'):
                return reason
            if exempt:
                exempt = False
                continue
            if word in ('-q', '--jq', '-t', '--template', '-H', '--header'):
                exempt = True
                continue
            if any(char in word for char in '*[{'):
                return reason
        for index, word in enumerate(words):
            if os.path.basename(word) != 'gh':
                continue
            if any(os.path.basename(previous) in ('xargs', 'parallel') for previous in words[:index]):
                return reason
            arguments = words[index + 1:]
            cursor = 0
            if arguments in (['--version'], ['--help']):
                continue
            if not arguments or arguments[0].startswith('-'):
                return reason
            group = arguments[cursor]
            if group in ('search', 'version', 'help'):
                continue
            if group != 'api':
                cursor += 1
                if group not in reads or cursor == len(arguments) or arguments[cursor] not in reads[group]:
                    return reason
                continue
            arguments = arguments[cursor:]
            methods, fields, endpoints = [], False, []
            cursor = 1
            while cursor < len(arguments):
                argument = arguments[cursor]
                method = GH_METHOD.fullmatch(argument)
                if method:
                    value = method[1] if argument.startswith('--') else method[2]
                    if value is None or value == '':
                        cursor += 1
                        value = arguments[cursor] if cursor < len(arguments) else ''
                    methods.append(value.removeprefix('=').upper())
                elif GH_FIELD.fullmatch(argument):
                    fields = True
                    if argument in ('-f', '-F', '--field', '--raw-field', '--input'):
                        cursor += 1
                elif argument in ('-H', '--header', '-q', '--jq', '-t', '--template', '--hostname', '--cache',
                                  '-p', '--preview'):
                    cursor += 1
                elif not argument.startswith('-'):
                    endpoints.append(argument.strip('/'))
                cursor += 1
            if fields and 'graphql' in endpoints:
                return 'writers cannot send GraphQL requests; use a REST GET with the query in the path'
            if any(method not in ('GET', 'HEAD') for method in methods) or (
                    fields and (not methods or any(method != 'GET' for method in methods))):
                return 'Writers cannot send mutating GitHub API requests; use a REST GET.'
    return None


def writer_gh_denial(command, depth=0):
    if depth == 0:
        command = writer_quoted_grep_data(commit_message_removed(command))
    command = cat_heredoc_data(command).replace('\\\n', '')
    unquoted = writer_trigger_text(command)
    if not re.search(r'\bgh\b|GIT_|\b(?:EDITOR|VISUAL|PAGER)\b|\bgit\b|ext::|-[iv0]*S|--s', unquoted):
        return None
    if depth >= 4:
        return 'Writers cannot run deeply nested GitHub commands.'
    reason = 'Writers may run only read-only gh commands.'
    if re.search(r'\*\(e:', command):
        return 'zsh executable glob qualifier rule'
    reads = {'pr': ('view', 'list', 'checks', 'diff', 'status'),
             'issue': ('view', 'list', 'status'), 'run': ('view', 'list', 'watch'),
             'repo': ('view',), 'workflow': ('view', 'list')}
    if re.search(r'\bgh\b', unquoted) and any(marker in command for marker in ('$(', '<(', '>(', '`')):
        return reason
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n()')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        lexer.commenters = ''
        tokens = list(lexer)
    except ValueError as error:
        return 'unparsed shell syntax rule: ' + str(error)
    quoted_tokens = [False] * len(tokens)
    if re.search(r'\bgh\b', unquoted):
        try:
            raw_tokens = shell_raw_words(command)
        except ValueError:
            return reason
        tokens = [value for _, value, _, _ in raw_tokens]
        quoted_tokens = [bool(re.fullmatch(r"'[^']*'", raw, re.S)) for raw, _, _, _ in raw_tokens]
    segments, segment, quoted_segments, quoted_segment = [], [], [], []
    for index, token in enumerate(tokens):
        redirect = (token == '&' and (segment and segment[-1].endswith(('<', '>'))
                    or index + 1 < len(tokens) and tokens[index + 1].startswith('>')))
        if token and all(char in ';&|\n()' for char in token) and not redirect:
            segments.append(segment)
            quoted_segments.append(quoted_segment)
            segment, quoted_segment = [], []
        else:
            segment.append(token)
            quoted_segment.append(quoted_tokens[index])
    segments.append(segment)
    quoted_segments.append(quoted_segment)
    for words, quoted in zip(segments, quoted_segments):
        # Resolve only known wrappers; a command argument named gh grants no data exemption.
        command_index, wrapper, skip = None, None, False
        for index, word in enumerate(words):
            if skip:
                skip = False
                continue
            if re.match(r'[A-Za-z_]\w*\+?=', word):
                continue
            if wrapper and word.startswith('-'):
                skip = word in WRAPPERS[wrapper]
                continue
            if wrapper == 'timeout' and re.fullmatch(r'[\d.]+[smhd]?', word):
                continue
            base = os.path.basename(word)
            if base in WRAPPERS:
                wrapper = base
                continue
            command_index = index
            break
        if command_index is not None:
            direct_git = re.fullmatch(r'git-([a-z][a-z0-9-]*)', os.path.basename(words[command_index]))
            if direct_git:
                words = words[:command_index] + ['git', direct_git[1]] + words[command_index + 1:]
                quoted = quoted[:command_index] + [False, False] + quoted[command_index + 1:]
        gh_index = (command_index if command_index is not None
                    and os.path.basename(words[command_index]) == 'gh' else None)
        if 'api' in words and any(word.strip('/') == 'graphql' for word in words) and any(
                GH_FIELD.fullmatch(word) for word in words):
            return 'writers cannot send GraphQL requests; use a REST GET with the query in the path'
        data = set()
        if gh_index is not None:
            for index in range(gh_index + 1, len(words)):
                if index in data:
                    continue
                if words[index] in ('-f', '-F', '--field', '--raw-field', '-q', '--jq',
                                    '-t', '--template', '-H', '--header'):
                    data.add(index + 1)
                elif re.match(r'--(?:field|raw-field|jq|template|header)=|-[fFqtH].+', words[index]):
                    data.add(index)
        git_subcommand, git_value = None, None
        env_command = any(os.path.basename(word) == 'env' for word in words)
        for index, word in enumerate(words):
            if index in data and ('-X' in word or '--method' in word):
                return 'gh field method option rule'
            if index in data:
                if '\n' in word:
                    return 'gh multiline data value rule'
                if '$' in word or '`' in word or not quoted[index] and any(char in word for char in '*[{'):
                    return reason
                continue
            if any(char.isspace() or char in ';&|()' for char in word):
                nested = writer_gh_denial(word, depth + 1)
                if nested:
                    return nested
            if re.fullmatch(r'GIT_\w*|EDITOR|VISUAL|PAGER', word):
                return 'git guarded environment name rule'
            assignment = re.match(r'(GIT_\w*|EDITOR|VISUAL|PAGER)(\+?=)(.*)\Z', word, re.S)
            if assignment and (assignment[2] != '=' or (assignment[1], assignment[3]) not in WRITER_VALUE_ALLOWLIST):
                return 'git editor/config environment rule'
            if 'ext::' in word:
                return 'git external transport rule'
            if index != gh_index and any(os.path.basename(part.lstrip('!')) == 'gh'
                                         for part in re.split(r'[=<>]', word)):
                return 'hidden gh word-part rule'
            if git_value:
                if git_value == '-c' and tuple(word.split('=', 1)) not in WRITER_VALUE_ALLOWLIST:
                    commit_prefix = re.match(r'[ \t]*git[ \t]+(?:-C[ \t]+/[\w./-]+[ \t]+)?'
                                             r'-c[ \t]+core\.abbrev=40[ \t]+commit(?=[ \t]|$)', command)
                    if not (depth == 0 and words is segments[0] and commit_prefix
                            and words[:index + 2] == commit_prefix[0].split()):
                        return 'git config value rule'
                if git_value in {'--git-dir', '--work-tree'} and not writer_repository_selector(git_value, word):
                    return 'git repository selector rule'
                git_value = None
                continue
            if os.path.basename(word) == 'git':
                git_subcommand = ''
                continue
            if git_subcommand is not None:
                if word.startswith(('--template', '--separate-git-dir')):
                    return 'git template or separate directory rule'
                if git_subcommand == '' and word.startswith(('--git-dir=', '--work-tree=')):
                    option, _, value = word.partition('=')
                    if not writer_repository_selector(option, value):
                        return 'git repository selector rule'
                    continue
                if word.startswith(('--config-env', '--exec-path')):
                    return 'git config/exec path option rule'
                if git_subcommand in ('', 'clone') and (word.startswith('-c') or word == '--config'
                                                          or word.startswith('--config=')):
                    if word in ('-c', '--config'):
                        git_value = '-c'
                    else:
                        setting = word.partition('=')[2] if word.startswith('--') else word[2:]
                        if tuple(setting.split('=', 1)) not in WRITER_VALUE_ALLOWLIST:
                            return 'git config value rule'
                    continue
                if git_subcommand == '' and word == '--git-dir':
                    return 'git repository selector rule'
                if git_subcommand == '' and word in {'-C', '--work-tree', '--namespace',
                                                      '--super-prefix', '--attr-source', '--shallow-file'}:
                    git_value = word
                    continue
                if git_subcommand == '' and not word.startswith('-'):
                    git_subcommand = word
                    if word == 'config' and not writer_git_config_read(words[index + 1:]):
                        return 'git stored config write rule'
                    continue
                # Editor flags are defense in depth beside the config and environment rules.
                if git_subcommand and (
                        word == '--edit' or git_subcommand not in {'grep', 'ls-files', 'clean'}
                        and re.fullmatch(r'-[A-Za-z]*e[A-Za-z]*', word)
                        or word.startswith(('--fixup=amend:', '--fixup=reword:'))):
                    return 'git editor option rule'
            nested_word = word
            if env_command:
                split_option, separator, split_value = word.partition('=')
                split_short = re.match(r'-[iv0]*S(.*)\Z', word, re.S)
                split_long = len(split_option) > 2 and '--split-string'.startswith(split_option)
                if split_short or split_long:
                    split_text = (split_short[1] if split_short else split_value) if split_short or separator else ''
                    if not split_text and index + 1 < len(words):
                        split_text = words[index + 1]
                    if any(char in split_text for char in '\\$#'):
                        return 'env split string escape rule'
            if any(os.path.basename(previous) in SHELL_INTERPRETERS for previous in words[:index]):
                shell_code = re.match(r'-[a-zA-Z]*c(.+)\Z', word, re.S)
                if shell_code:
                    nested_word = shell_code[1]
            if env_command:
                split = re.match(r'-[iv0]*S(.*)\Z', word, re.S)
                option, separator, value = word.partition('=')
                if split:
                    nested_word = split[1]
                elif separator and len(option) > 2 and '--split-string'.startswith(option):
                    nested_word = value
            if nested_word != word or any(char.isspace() or char in ';&|()' for char in nested_word):
                nested = writer_gh_denial(nested_word, depth + 1)
                if nested:
                    return nested
        if not any(re.search(r'\bgh\b', word) for word in words):
            continue
        for index, word in enumerate(words):
            if any(char in word for char in '$`'):
                return reason
            if index not in data and any(char in word for char in '*[{'):
                return reason
        for index, word in enumerate(words):
            if os.path.basename(word) != 'gh':
                continue
            if any(os.path.basename(previous) in ('xargs', 'parallel') for previous in words[:index]):
                return reason
            arguments = words[index + 1:]
            cursor = 0
            if arguments in (['--version'], ['--help']):
                continue
            if not arguments or arguments[0].startswith('-'):
                return reason
            group = arguments[cursor]
            if group in ('search', 'version', 'help'):
                continue
            if group != 'api':
                cursor += 1
                if group not in reads or cursor == len(arguments) or arguments[cursor] not in reads[group]:
                    return reason
                continue
            arguments = arguments[cursor:]
            methods, fields, endpoints = [], False, []
            cursor = 1
            while cursor < len(arguments):
                argument = arguments[cursor]
                method = GH_METHOD.fullmatch(argument)
                if method:
                    value = method[1] if argument.startswith('--') else method[2]
                    if value is None or value == '':
                        cursor += 1
                        value = arguments[cursor] if cursor < len(arguments) else ''
                    methods.append(value.removeprefix('=').upper())
                elif GH_FIELD.fullmatch(argument):
                    fields = True
                    if argument in ('-f', '-F', '--field', '--raw-field', '--input'):
                        cursor += 1
                elif argument in ('-H', '--header', '-q', '--jq', '-t', '--template', '--hostname', '--cache',
                                  '-p', '--preview'):
                    cursor += 1
                elif not argument.startswith('-'):
                    endpoints.append(argument.strip('/'))
                cursor += 1
            if fields and 'graphql' in endpoints:
                return 'writers cannot send GraphQL requests; use a REST GET with the query in the path'
            if any(method not in ('GET', 'HEAD') for method in methods) or (
                    fields and (not methods or any(method != 'GET' for method in methods))):
                return 'Writers cannot send mutating GitHub API requests; use a REST GET.'
    return None


GRAPHQL_TOKEN = re.compile(r'''(?P<ignored>[ \t\r\n,''' + chr(0xFEFF) + r''']+|\#[^\x00-\x08\x0a-\x1f]*)|(?P<block>"""(?:\\"""|(?!"""|\\""")[^\x00-\x08\x0b\x0c\x0e-\x1f])*""")|(?P<string>(?!""")"(?:[^"\\\x00-\x08\x0a-\x1f]|\\(?:["\\/bfnrt]|u[0-9A-Fa-f]{4}))*")|(?P<name>[_A-Za-z][_0-9A-Za-z]*)|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?(?![._0-9A-Za-z]))|(?P<punct>\.\.\.|[!$&():=@\[\]{|}])''')


def graphql_read_document(document, required_variables=(), paginate=False):
    tokens, cursor = [], 0
    while cursor < len(document):
        match = GRAPHQL_TOKEN.match(document, cursor)
        if not match:
            return False
        if match.lastgroup != 'ignored':
            tokens.append((match.lastgroup, match[0]))
        cursor = match.end()

    def group(position, opening):
        if position >= len(tokens) or tokens[position] != ('punct', opening):
            return None
        stack = []
        for index in range(position, len(tokens)):
            kind, value = tokens[index]
            if kind != 'punct':
                continue
            if value in '([{':
                stack.append({'(': ')', '[': ']', '{': '}'}[value])
            elif value in ')]}':
                if not stack or stack.pop() != value:
                    return None
                if not stack:
                    return index + 1
        return None

    def optional_arguments(position):
        if position < len(tokens) and tokens[position] == ('punct', '('):
            return group(position, '(')
        return position

    cursor, declared = 0, set()
    if tokens and tokens[0] == ('name', 'query'):
        cursor = 1
        if cursor < len(tokens) and tokens[cursor][0] == 'name':
            cursor += 1
        position = cursor + 1
        cursor = optional_arguments(cursor)
        if cursor is None:
            return False
        while position < cursor - 1:
            kind, value = tokens[position]
            if kind == 'punct' and value in '([{':
                position = group(position, value)
                continue
            if (kind == 'punct' and value == '$' and position + 3 < cursor - 1
                    and tokens[position + 1][0] == 'name' and tokens[position + 2] == ('punct', ':')
                    and (tokens[position + 3][0] == 'name' or tokens[position + 3] == ('punct', '['))):
                declared.add(tokens[position + 1][1])
            position += 1
        while cursor < len(tokens) and tokens[cursor] == ('punct', '@'):
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor][0] != 'name':
                return False
            cursor = optional_arguments(cursor + 1)
            if cursor is None:
                return False
    end = group(cursor, '{')
    if end != len(tokens) or end <= cursor + 2 or not declared.issuperset(required_variables):
        return False
    if not paginate:
        return True

    # Skip nested groups so metadata must belong to the connection that uses the cursor.
    def direct_items(start, stop):
        position = start + 1
        while position < stop - 1:
            yield position
            kind, value = tokens[position]
            position = group(position, value) if kind == 'punct' and value in '([{' else position + 1

    def page_info_key(item):
        return (tokens[item] == ('name', 'pageInfo')
                and tokens[item - 1] not in (('punct', ':'), ('punct', '@'), ('punct', '...'))
                and tokens[item - 2:item] != [('punct', '...'), ('name', 'on')])

    cursor_argument = [('name', 'after'), ('punct', ':'), ('punct', '$'), ('name', 'endCursor')]
    singular_parents = ['repository', 'pullRequest']
    selection_names, parents = {}, []
    page_info, bound_page_info, position = None, None, cursor + 1
    while position < end - 1:
        # gh looks up the response key across the whole result.
        if page_info_key(position):
            if page_info is not None:
                return False
            page_info = position
        if tokens[position] == ('punct', '{'):
            parents.append(selection_names.get(position))
        elif tokens[position] == ('punct', '}'):
            parents.pop()
        if tokens[position] != ('punct', '('):
            position += 1
            continue
        arguments = position
        position = group(arguments, '(')
        kind, field = tokens[arguments - 1]
        if kind != 'name' or tokens[arguments - 2] == ('punct', '@'):
            continue
        cursor_count = sum(tokens[item:item + 4] == cursor_argument for item in direct_items(arguments, position))
        # A single selection under a list can return several cursors.
        if cursor_count and (cursor_count != 1 or bound_page_info is not None
                             or parents != singular_parents or field != 'reviewThreads'):
            return False
        if not cursor_count and field not in singular_parents:
            continue
        selection = position
        while tokens[selection] == ('punct', '@'):
            if tokens[selection + 1][0] != 'name':
                return False
            selection = optional_arguments(selection + 2)
        if not cursor_count:
            if tokens[selection] == ('punct', '{'):
                selection_names[selection] = field
            continue
        selection_end = group(selection, '{')
        if selection_end is None:
            return False
        for item in direct_items(selection, selection_end):
            if not page_info_key(item) or tokens[item + 1] != ('punct', '{'):
                continue
            fields = {tokens[field][1] for field in direct_items(item + 1, group(item + 1, '{'))
                      if tokens[field][0] == 'name' and tokens[field - 1] not in (
                          ('punct', ':'), ('punct', '@'), ('punct', '...'))
                      and (tokens[field + 1][0] == 'name' or tokens[field + 1] in (
                          ('punct', '}'), ('punct', '...')))}
            if {'hasNextPage', 'endCursor'} <= fields:
                bound_page_info = item
                break
        else:
            return False
    return bound_page_info is not None and page_info == bound_page_info


def review_data_segment(words):
    if not words or words[0] not in ('printf', 'echo', 'grep', 'ps'):
        return False
    if words[0] == 'printf':
        # printf -v assigns a variable.
        return (len(words) > 1 and not words[1].startswith('-')
                and not any(char in words[1] for char in '$`*?[{~'))
    if words[0] == 'grep':
        if any(char in word for word in words for char in '$`*?[{~'):
            return False
        # ugrep options such as --filter start programs.
        cursor = 1
        while cursor < len(words):
            word = words[cursor]
            if word in ('-e', '-A', '-B', '-C', '-m'):
                cursor += 1
                if cursor == len(words):
                    return False
            elif word.startswith('-') and not re.fullmatch('-[' + SAFE_GREP_LETTERS + ']+', word):
                return False
            cursor += 1
    return True


def clone_source_file(cwd, word):
    real = Path(os.path.realpath(os.path.join(cwd, os.path.expanduser(word))))
    home = Path.home().resolve()
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude')
    return (real.is_file() and not real.is_relative_to(Path(__file__).resolve().parents[1])
            and not real.is_relative_to((config / 'plugins').resolve())
            and any((parent / '.git').exists() for parent in real.parents if not home.is_relative_to(parent)))


def custody_read_only_shell(command, cwd, *, check_path=None):
    """Classify literal reads, and check each operand when the full custody scan fails."""
    fallback = check_path is not None
    home_cd = re.match(r'[ \t]*cd[ \t]+(~/[\w./-]+)(?=[ \t\n;&|]|$)', command, re.ASCII)
    if home_cd:
        start, end = home_cd.span(1)
        command = command[:start] + shlex.quote(os.path.expanduser(home_cd[1])) + command[end:]
    parts = literal_shell_segments(command, strict=True)
    if not parts:
        return False
    moved = False
    for index, (words, ending) in enumerate(parts):
        name, args = words[0], words[1:]
        if name == 'cd':
            if (index or len(args) != 1 or not args[0] or args[0].startswith(('-', '~'))
                    or ending not in {'&&', ''}
                    or (os.environ.get('CDPATH') or os.environ.get('cdpath')) and not os.path.isabs(args[0])):
                return False
            target = Path(cwd, args[0])
            if fallback:
                # A failed cd must skip the whole chain; logical cd can also differ from physical traversal.
                if ending != '&&' or any(sep in {';', '||', '\n'} for _, sep in parts[1:-1]):
                    return False
                physical = check_path(target, ancestors=False)
                if physical is None or physical != check_path(Path(os.path.normpath(target)), ancestors=False):
                    return False
                cwd = physical
            else:
                cwd = target
            if not os.path.isdir(cwd):
                return False
            moved = True
            continue
        # Git can run repository-configured programs or fetch missing objects.
        if name == 'git' or fallback and name in {'sort', 'file'}:
            return False
        if name == 'awk':
            # shortcut: admit literal field printing; use an awk parser for broader programs.
            if (not args or not re.fullmatch(r'\{[ \t]*print(?:[ \t]+\$(?:[0-9]+|NF))?[ \t]*\}', args[0])
                    or any(word.startswith('-') or SHELL_ASSIGNMENT.match(word) for word in args[1:])):
                return False
        elif name == 'sed':
            if not read_only_shell(shlex.join(words)) or not all(clone_source_file(cwd, word) for word in args[2:]):
                return False
        elif name == 'rg':
            # The configuration file can inject a program option. The fallback avoids implicit recursive reads.
            if fallback or args[:1] != ['--no-config'] or not reader_options_known('rg', args[1:]):
                return False
        elif name == 'grep':
            letters = SAFE_GREP_LETTERS.translate(str.maketrans('', '', 'rR')) if fallback else SAFE_GREP_LETTERS
            if not all(not word.startswith('-') or word == '--' or word in {'-A', '-B', '-C', '-e', '-m'}
                       or re.fullmatch(r'-[' + letters + r'0-9]+', word) for word in args):
                return False
        else:
            flags = {'cat': 'AbEnstTuv', 'head': 'cnqv', 'tail': 'cnqv', 'wc': 'clLmw', 'sort': 'bdfghiMnrsuV',
                     'uniq': 'cdiu', 'cut': 'bcdfnsz', 'ls': 'aAhdilnRStU', 'stat': 'cLf', 'file': 'bhiLN',
                     'diff': 'uU'}.get(name)
            if name == 'ls' and fallback:
                flags = flags.replace('R', '')
                if not any(not word.startswith('-') for word in args):
                    return False
            if (flags is None or name == 'diff' and (moved or fallback)
                    or any(word.startswith('-') and word not in {'-', '--'}
                           and not re.fullmatch(rf'-[{flags}0-9]+', word) for word in args)):
                return False
            if name == 'uniq':
                first = next((i for i, word in enumerate(args)
                              if word in {'-', '--'} or not word.startswith('-')), len(args))
                if first < len(args) and args[first] == '--':
                    first += 1
                if len(args) - first > 1:
                    return False
        if fallback and any(check_path(Path(cwd, word), ancestors=True) is None for word in args):
            return False
    return True


def literal_data_assignment(words):
    # shortcut: names use a deny list; upgrade to a fixed name allowlist when a new case needs more.
    denied = {'path', 'fpath', 'cdpath', 'module_path', 'ifs', 'env', 'bash_env', 'home', 'zdotdir',
              'nullcmd', 'readnullcmd', 'argv0', 'shellopts', 'bashopts', 'globignore', 'ps4', 'prompt_command'}
    prefixes = ('ld_', 'bash', 'zsh', 'git_', 'gh_', 'grep', 'ugrep', 'ps_')
    return bool(words) and all(
        re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*=[\w./:@%+,-]*', word)
        and word.split('=', 1)[0].casefold() not in denied
        and not word.split('=', 1)[0].casefold().startswith(prefixes) for word in words)


def gh_word(word):
    return re.sub(r'^-[A-Za-z]*S', '', re.split(r'[/=]', word)[-1]).lstrip('!').casefold() == 'gh'


def hidden_gh_api_calls(text):
    counts = []
    for pattern in (r'[0-9]*(?:&>>?|>\||[<>]+&?)[^\s;&|()]*|[^\s;&|()<>]+',
                    r'[0-9]*(?:&>>?|>\||[<>]+&?)[^\s;&|()`]*|[^\s;&|()<>`]+'):
        words, skip_target = [], False
        for word in re.findall(pattern, text):
            if skip_target:
                skip_target = False
                continue
            redirect = re.match(r'^[0-9]*(?:&>>?|>\||[<>]+&?)', word)
            if redirect:
                skip_target = redirect.end() == len(word)
                continue
            words.append(word)
        counts.append(sum(gh_word(word) and words[index + 1].casefold() == 'api'
                          for index, word in enumerate(words[:-1])))
    return max(counts)


# Each approved target binds the Git host, repository, exact queue URL, and PR number.
REVIEW_THREAD_PREFLIGHT_TARGETS: frozenset[tuple[str, str, str, int]] = frozenset()
REVIEW_THREAD_QUEUE_CHECK = (
    'import json,sys; '
    'unique=lambda pairs:dict(pairs) if len(dict(pairs))==len(pairs) else sys.exit(1); '
    'q=json.load(sys.stdin,object_pairs_hook=unique,parse_constant=lambda _:sys.exit(1)); '
    'uint=lambda n:type(n) is int and n>=0; '
    'ok=(type(q) is dict and q.get("truncated") is False and type(q.get("entries")) is list '
    'and uint(q.get("limit")) and q["limit"]==100 and uint(q.get("total")) and uint(q.get("returned")) '
    'and q["total"]==q["returned"]==len(q["entries"])<=q["limit"] '
    'and all(type(e) is dict and uint(e.get("pr_number")) and e["pr_number"]>0 '
    'and e["pr_number"]!=int(sys.argv[1]) for e in q["entries"])); sys.exit(0 if ok else 1)')

# shortcut: recognize one ordered preflight shape; use a shell parser for broader syntax.
REVIEW_THREAD_PREFLIGHT = re.compile(
    r'[ \t]*set -euo pipefail; w=/[A-Za-z0-9_./-]+; cd "\$w"; '
    r'root=\$\(git rev-parse --show-toplevel\); test "\$root" = "\$w"; '
    r'branch=\$\(git branch --show-current\); test "\$branch" = (?P<branch>[A-Za-z0-9_][A-Za-z0-9_./-]*); '
    r'commit=\$\(git rev-parse --verify HEAD\); test "\$commit" = [0-9a-f]{40}; '
    r'dirty=\$\(git --no-optional-locks -c core\.fsmonitor=false status --porcelain=v1 --untracked-files=all\); '
    r'test -z "\$dirty"; '
    r'''upstream=\$\(git rev-parse --symbolic-full-name --verify '@\{u\}'\); '''
    r'test "\$upstream" = "refs/remotes/origin/\$branch"; '
    r'''remote=\$\(git for-each-ref --format='%\(upstream:remotename\) %\(upstream:remoteref\)' "refs/heads/\$branch"\); '''
    r'test "\$remote" = "origin refs/heads/\$branch"; '
    r'''git remote get-url --push --all origin \| awk '\$0=="(?P<url>https://(?P<host>[A-Za-z0-9.-]+)/'''
    r'''(?P<repo>[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+)\.git)" \{n\+\+\} END\{exit !\(n==1 && NR==1\)\}'; '''
    r'url=\$\(GIT_ASKPASS= GIT_TERMINAL_PROMPT=0 git -c http\.(?P=url)\.followRedirects=false -c credential\.helper= '
    r"ls-remote --get-url '(?P=url)'\); test \"\$url\" = '(?P=url)'; "
    r'env -i PATH="\$PATH" HOME="\$HOME" '
    r'GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=https '
    r'GIT_ASKPASS= GIT_TERMINAL_PROMPT=0 git -C / -c http\.sslVerify=true '
    r'-c http\.(?P=url)\.followRedirects=false -c credential\.helper= '
    r"ls-remote --symref '(?P=url)' HEAD \| "
    r'''awk 'NR==1 && NF==3 && \$1=="ref:" && \$2=="refs/heads/(?P<default>[A-Za-z0-9_./-]+)" && \$3=="HEAD" \{n\+\+\} '''
    r'''NR==2 && NF==2 && \$1 ~ /\^\[0-9a-f\]\+\$/ && length\(\$1\)==40 && \$2=="HEAD" \{n\+\+\} '''
    r"END\{exit !\(n==2 && NR==2\)\}'; "
    r'repo="\$\(gh repo view (?P=host)/(?P=repo) '
    r'''--json nameWithOwner,defaultBranchRef --jq '(?P<filter>\.nameWithOwner\+" "\+\.defaultBranchRef\.name)'\)"; '''
    r"test \"\$repo\" = '(?P=repo) (?P=default)'; "
    r'test "\$upstream" != "refs/remotes/origin/(?P=default)"; '
    r"curl -q -fsS --proto '=https' --max-time 15 '(?P<queue>https://[A-Za-z0-9.-]+/mq/queue\?limit=100)' \| "
    rf"python3 -I -c '{re.escape(REVIEW_THREAD_QUEUE_CHECK)}' (?P<pr>[1-9][0-9]{{0,9}})")


def approved_review_thread_preflight(command):
    if not REVIEW_THREAD_PREFLIGHT_TARGETS or len(command) > 4096 or '"$(gh repo view ' not in command:
        return None
    match = REVIEW_THREAD_PREFLIGHT.match(command)
    if not match or match['branch'] in ('main', match['default']):
        return None
    if (match['host'], match['repo'], match['queue'], int(match['pr'])) not in REVIEW_THREAD_PREFLIGHT_TARGETS:
        return None
    return match


def review_thread_preflight_denial(command, normalized, data_mode, reason):
    match = approved_review_thread_preflight(command)
    if not match:
        return reason
    tail = command[match.end():].strip(' \t')
    if tail not in ('', ';'):
        # A literal API suffix can refine the denial only.
        api_tail = re.fullmatch(r';[ \t]*(gh api(?:[ \t]+[A-Za-z0-9_./:@=+,%\-]+)+)', tail)
        return (review_thread_denial(api_tail[1], outer=False) or reason) if api_tail else reason
    start, end = match.span('filter')
    # The outer shlex pass removes these escapes before the nested scan reads the jq argument.
    quoted = command[:start] + match['filter'].replace('"', r'\"') + command[end:]
    return review_thread_scan(quoted, normalized, data_mode)


def text_search_only(command):
    """True when every segment is a plain text reader with no substitution, heredoc or redirect."""
    if re.search(r'\$\(|`|<<|>|<\(', command):
        return False
    # sed, sort and uniq are absent: sed and sort options can run programs, and sed and uniq can write files.
    readers = {'grep', 'egrep', 'fgrep', 'rg', 'awk', 'head', 'tail', 'cat', 'wc', 'cut'}
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n()')
        lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t\r', True, ''
        segments, words = [], []
        for token in lexer:
            if token and all(char in ';&|\n' for char in token):
                segments.append(words)
                words = []
            else:
                words.append(token)
        segments.append(words)
    except ValueError:
        return False
    # An unquoted expansion could add an option such as `--pre`, so only single-quoted text may hold `$`.
    if '$' in outside_single_quotes(command):
        return False
    for words in filter(None, segments):
        if any(char in word for word in words for char in '()'):
            return False
        # Read-only Git and GitHub CLI views print text and start no other program.
        program = ('git grep' if words[:2] == ['git', 'grep']
                   else 'gh pr' if words[:3] in (['gh', 'pr', 'diff'], ['gh', 'pr', 'view']) else words[0])
        if (program not in readers | set(READER_OPTIONS)
                or program == 'awk' and any(token in word for word in words
                                            for token in ('system', 'getline', '|', '>'))
                or not reader_options_known(program, words[len(program.split()) + (program == 'gh pr'):])):
            return False
    return True


# Long options that start no program and write no file. An option outside the set, including any GNU
# abbreviation of a listed one, makes the command something other than a text search.
READER_OPTIONS = {
    'rg': ({'--line-number', '--ignore-case', '--smart-case', '--case-sensitive', '--files-with-matches',
            '--files-without-match', '--count', '--count-matches', '--word-regexp', '--fixed-strings', '--regexp',
            '--glob', '--iglob', '--type', '--type-not', '--hidden', '--no-ignore', '--context', '--after-context',
            '--before-context', '--invert-match', '--max-count', '--max-depth', '--no-heading', '--heading',
            '--with-filename', '--no-filename', '--multiline', '--only-matching', '--files', '--color', '--json',
            '--column', '--no-messages', '--vimgrep', '--null', '--trim', '--sort'}, 'z'),
    'git grep': ({'--line-number', '--ignore-case', '--word-regexp', '--fixed-strings', '--extended-regexp',
                  '--basic-regexp', '--perl-regexp', '--files-with-matches', '--files-without-match', '--name-only',
                  '--count', '--cached', '--untracked', '--no-index', '--invert-match', '--max-depth', '--context',
                  '--after-context', '--before-context', '--function-context', '--show-function', '--heading',
                  '--break', '--full-name', '--null', '--only-matching', '--quiet', '--all-match', '--and', '--or',
                  '--not', '--color', '--no-color', '--column', '--recurse-submodules'}, 'O'),
    'gh pr': ({'--repo', '--json', '--jq', '--template', '--comments', '--name-only', '--patch', '--color'}, 'w'),
}


def reader_options_known(program, words):
    """True when every option of a text reader is known to start no program and write no file."""
    if program not in READER_OPTIONS:
        return True
    long_options, unsafe_letters = READER_OPTIONS[program]
    # Every word is checked: `--` can be the value of an option such as `-e`, so it never ends the scan.
    # An operand that only looks like an option is denied too, which errs toward refusal.
    for word in words:
        if word == '--':
            continue
        if word.startswith('--') and word.split('=', 1)[0] not in long_options:
            return False
        if re.match(r'-[^-]', word) and any(letter in word for letter in unsafe_letters):
            return False
    return True


def could_build_api_call(command):
    """True when shell text could name gh, the GitHub API or a client, or build a command word it cannot show."""
    text = re.sub(r'''['"\\]''', '', command.replace('\\\n', '')).casefold()
    if re.search(r'(?<![a-z0-9_])gh\b|\bapi\b|github|graphql|curl|wget|https?:|http\.|python|\bnode|perl|ruby|\bphp|\blua'
                 r'|\bdeno|\bbun\b|osascript|\bsh\b|bash|zsh|\bdash\b|\bksh\b|busybox', text):
        return True
    return obfuscated_shell(command)


def obfuscated_shell(command):
    """True when the text could run a program it never names: escapes, eval, a shell pipe or a variable command word."""
    return bool(re.search(r"\$'|\\[0-7xu]|\b(?:eval|source|exec|alias|xargs|parallel|env\s+-s)\b|git_config"
                          r"|--config-env|\|\s*(?:\S*/)?(?:ba|z|da|k|mk)?sh\b"
                          r"|(?:^|[;&|(\n`]\s*|\bthen\s+|\bdo\s+)(?:\w+=\S*\s+)*[\"']?\$", command.casefold())
                or re.search(r'(?:^|[;&|(\n]\s*)\.\s', command))


OBFUSCATED_COMMAND = ('This command could run a program that it never names (an escape, eval, a shell pipe or a '
                      'variable command word), and the hooks cannot read it. Rewrite it with literal program names.')


THREAD_WRITE_REASONS = ('raw review-thread mutation', 'gh api write outside the helper',
                        'REST review-comment write or opaque endpoint')


def thread_write_hard(command):
    """Return a write reason when unparsed text still shows a GitHub API write."""
    text = re.sub(r'''['"\\]''', '', command.replace('\\\n', '')).casefold()
    if not re.search(r'gh[\s,\'"]+api\b', command.casefold()) and not hidden_gh_api_calls(text) \
            and 'api.github.com' not in text:
        return None
    if re.search(r'comments/\S*/replies', text):
        return 'raw review-thread mutation'
    if (re.search(r'\bmutation\b', text)
            or re.search(r'(?:^|\s)(?:-x|--method|--request)(?:\s*|=)(?:post|patch|put|delete)\b', text)
            or ('graphql' not in text and not re.search(r'(?:-x|--method)(?:\s*|=)(?:get|head)\b', text)
                and re.search(r'(?:^|\s)(?:-f|--field|--raw-field|--input)(?:\s|=)', text))):
        return 'gh api write outside the helper'
    return None


# shortcut: script files run by path, gh aliases and extensions, command words built from variables or globs, opaque non-gh URLs, files written by Write/Edit then run, interpreter scripts such as python3 -c or node -e that run gh, and shell runners that build gh from escapes or expansions escape this scan; upgrade to a GitHub token the driver cannot use for review-thread writes.
def review_thread_denial(command, data_mode=False, *, outer=True):
    if read_only_shell(command) or literal_search_shell(command):
        return None
    if '$' not in command and re.fullmatch(
            r"git commit(?: +-[A-Za-z]+| +--[a-z-]+)*(?: +-m +'[^']*'(?: +-[A-Za-z]+| +--[a-z-]+)*)+ *", command):
        return None
    original = command
    command = command.replace('\\\n', '')
    normalized = re.sub(r'''['"\\]''', '', command).casefold()
    if re.search(r'\bgh\b', normalized) and '`' in outside_single_quotes(command):
        return 'review-thread guard parse failure'
    # shortcut: mask only the first literal PR body path; use shell token offsets if later segments need it.
    body_file = re.match(r'[ \t]*gh[ \t]+pr[ \t]+edit[ \t]+[1-9][0-9]*[ \t]+--body-file[ \t]+'
                         r'''([\w./-]+|'[\w./-]+'|"[\w./-]+")(?=[ \t\n;&|]|$)''', command)
    mutation_text = normalized
    if body_file:
        masked = command[:body_file.start(1)] + '_' + command[body_file.end(1):]
        mutation_text = re.sub(r'''['"\\]''', '', masked).casefold()
    # Mutation names inside a pure text search are data; any other command keeps the refusal.
    if ((any(name in mutation_text for name in ('addpullrequestreviewthreadreply', 'addpullrequestreviewcomment',
                                                'resolvereviewthread'))
         or re.search(r'comments/\S*/replies', mutation_text))
            and not text_search_only(command)):
        return 'raw review-thread mutation'
    reason = review_thread_scan(cat_heredoc_data(command), normalized, data_mode)
    if outer and reason == 'unparsed shell syntax rule: No closing quotation':
        return review_thread_preflight_denial(original, normalized, data_mode, reason)
    return reason


PR_METADATA_READ = re.compile(
    r'gh[ \t]+pr[ \t]+view[ \t]+(?:https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/)?[1-9][0-9]*'
    r'(?:[ \t]+--repo[ \t]+[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?[ \t]+--json[ \t]+[A-Za-z]+(?:,[A-Za-z]+)*')


def literal_pr_metadata_inspection(command):
    # shortcut: plain metadata and grep lists only; use argv roles if other readers need this proof.
    if 'grep' not in command or re.search(r'[^A-Za-z0-9_./,:;& \t\n-]', outside_single_quotes(command)):
        return False
    text = command.strip(' \t\n')
    start, segments = 0, []
    for separator in re.finditer(r"'[^']*'|&&|[;&\n]", text):
        if separator[0].startswith("'"):
            continue
        if separator[0] == '&':
            return False
        segments.append(text[start:separator.start()].strip(' \t'))
        start = separator.end()
    segments.append(text[start:].strip(' \t'))
    reads = [PR_METADATA_READ.fullmatch(segment) is not None for segment in segments]
    return any(reads) and not all(reads) and all(
        read or re.match(r'grep[ \t]', segment) and literal_search_shell(segment)
        for read, segment in zip(reads, segments))


def review_thread_scan(command, normalized, data_mode):
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|\n()')
        lexer.whitespace = ' \t\r'
        lexer.whitespace_split = True
        lexer.commenters = ''
        tokens = list(lexer)
    except ValueError as error:
        return 'unparsed shell syntax rule: ' + str(error) if re.search(r'\bgh\b', normalized) else None
    names_gh = any(os.path.basename(re.sub(r'^[A-Za-z_]\w*=', '', word).lstrip('!')) == 'gh'
                   for word in re.split(r'[\s;&|()<>`]+', normalized))
    data_command, start = True, 0
    for end in range(len(tokens) + 1):
        if end == len(tokens) or tokens[end] and all(char in ';&|\n()' for char in tokens[end]):
            segment = tokens[start:end]
            data_command = data_command and (review_data_segment(segment) or literal_data_assignment(segment))
            start = end + 1
    if (names_gh and not ((data_command or data_mode) and re.search(r'\$\(|[<>]\(|`', command) is None)
            and not literal_pr_metadata_inspection(command)):
        seen_gh = False
        for index, token in enumerate(tokens):
            if token and all(char in ';&|\n()' for char in token):
                seen_gh = False
                continue
            if os.path.basename(token) == 'gh':
                seen_gh = True
            if seen_gh:
                continue
            shell = os.path.basename(token) in ('bash', 'sh', 'zsh', 'dash', 'ksh', 'ash', 'mksh', 'busybox')
            shell = shell or token in ('eval', 'source', '.')
            if os.path.basename(token) in ('watch', 'ssh', 'su', 'script', 'runuser'):
                return 'shell runner names gh'
            if os.path.basename(token) == 'env':
                for later in tokens[index + 1:]:
                    if later and all(char in ';&|\n()' for char in later):
                        break
                    split_option = later.split('=', 1)[0]
                    if (later.startswith(('-S', '--split-string'))
                            or len(split_option) >= 3 and '--split-string'.startswith(split_option)
                            or later.startswith('-') and not later.startswith('--') and 'S' in later):
                        return 'shell runner names gh'
            if shell and not (index + 1 < len(tokens) and tokens[index + 1].endswith('.sh')
                              and not tokens[index + 1].startswith(('/dev/', '/proc/'))):
                return 'shell runner names gh'
    # Keep quote boundaries: GraphQL variables are literal only inside a single-quoted query value.
    pattern = r'''(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?<=(?<!\\)[<>])&|&(?=>)|(?<=(?<!\\)>)\||[^\s'"\\;&|()])+|(?:[;\n()]|(?<!(?<!\\)>)\||(?<!(?<!\\)[<>])&(?!>))+'''
    segments, words = [], []
    for match in re.finditer(pattern, command):
        raw = match[0]
        if all(char in ';&|\n()' for char in raw):
            segments.append(words)
            words = []
            continue
        value = shlex.split(raw)[0]
        words.append((value, raw))
    segments.append(words)
    for words in segments:
        for position, (value, raw) in enumerate(words):
            if value == raw:
                continue
            text = re.sub(r'''['"\\]''', '', value)
            if any(gh_word(token) for token in re.split(r'[\s;&|()<>`]+', text)):
                api_calls = hidden_gh_api_calls(text)
                argument_data = data_command and position > 0 and not api_calls
                reason = review_thread_denial(text if argument_data else value, data_mode=argument_data, outer=False)
                if reason == 'unparsed shell syntax rule: No closing quotation' and (
                        position > 0 and words[0][1] == 'grep' and '"' in value and not api_calls
                        and re.fullmatch(r"'[^']*'", raw)
                        and literal_search_shell(' '.join(word for _, word in words))):
                    # A literal grep pattern can contain an unmatched quote as regex data.
                    continue
                if reason:
                    return reason
        command_words, skip_target = [], False
        for value, raw in words:
            if skip_target:
                skip_target = False
                continue
            redirect = re.match(r'^[0-9]*(?:&>>?|>\||[<>]+&?)', raw)
            if redirect:
                skip_target = redirect.end() == len(raw)
                continue
            command_words.append((value, raw))
        if skip_target and names_gh:
            return 'review-thread guard parse failure'
        words = command_words
        for index, (value, _) in enumerate(words[:-1]):
            if os.path.basename(value) == 'gh':
                subcommand, raw_subcommand = words[index + 1]
                if (any(char.isspace() for char in subcommand)
                        or re.search(r'[$`~*?\[{]', outside_single_quotes(raw_subcommand))):
                    return 'review-thread guard parse failure'
        if any(os.path.basename(value) == 'gh' for value, _ in words) and any(
                re.search(r'[*?\[]|\{[^}]*?(?:,|\.\.)[^}]*\}',
                          re.sub(r'''('([^']*)'|"(?:\\.|[^"\\])*")''', '', raw))
                or re.search(r'''\$['"]''', outside_single_quotes(raw))
                for _, raw in words):
            return 'review-thread guard parse failure'
        calls = [index for index, (value, _) in enumerate(words)
                 if os.path.basename(value) == 'gh' and index + 1 < len(words) and words[index + 1][0] == 'api']
        text = re.sub(r'''['"\\]''', '', ' '.join(raw for _, raw in words))
        # The recursive pass above already checked gh api calls inside quoted words.
        nested = sum(hidden_gh_api_calls(re.sub(r'''['"\\]''', '', value)) for value, raw in words if value != raw)
        if hidden_gh_api_calls(text) > len(calls) + nested:
            return 'review-thread guard parse failure'
        text = text.casefold()
        for index, (value, raw) in enumerate(words):
            if (os.path.basename(value) == 'gh' or os.path.basename(re.sub(r'''['"\\]''', '', raw)) == 'gh') and any(
                    os.path.basename(previous) in ('xargs', 'parallel')
                    or previous in ('-exec', '-execdir', '-ok', '-okdir') for previous, _ in words[:index]):
                return 'review-thread guard parse failure'
        if ('api.github.com' in normalized and any(marker in normalized for marker in ('graphql', 'pulls', '%'))
                and any(marker in text for marker in ('api.github.com', 'graphql', 'pulls', '%'))):
            first = 0
            while first < len(words) and re.match(r'[A-Za-z_]\w*=', words[first][0]):
                first += 1
            if first < len(words) and os.path.basename(words[first][0]) == 'env':
                first += 1
                while first < len(words) and re.match(r'[A-Za-z_]\w*=', words[first][0]):
                    first += 1
            if (first + 1 >= len(words) or os.path.basename(words[first][0]) != 'gh'
                    or words[first + 1][0] != 'api'):
                return 'GitHub API outside gh'
        for index in calls:
            if any(os.path.basename(value) in ('xargs', 'parallel') or value in ('-exec', '-execdir', '-ok', '-okdir')
                   for value, _ in words[:index]):
                return 'review-thread guard parse failure'
            endpoint, methods, query, inputs = None, [], None, False
            arguments = words[index + 2:]
            if any('$' in re.sub(r'''('([^']*)'|"(?:\\.|[^"\\])*")''', '', raw)
                   for _, raw in arguments):
                return 'review-thread guard parse failure'
            cursor, parsed, options = 0, True, True
            static_read, field_count, document = True, 0, None
            scalar_fields, paginate = set(), False
            query_fields, field_mutation = 0, False
            expanded_values = set()
            value_options = {'-H', '-X', '-f', '-F', '-q', '-t', '-p', '--method', '--field', '--raw-field',
                             '--input', '--header', '--jq', '--template', '--hostname', '--cache', '--preview'}
            switches = {'--include', '--paginate', '--slurp', '--silent', '--verbose'}
            while cursor < len(arguments):
                value, raw = arguments[cursor]
                option, attached = None, None
                if options and value == '--':
                    static_read = False
                    options = False
                    cursor += 1
                    continue
                if options and value.startswith('--'):
                    option = value.split('=', 1)[0]
                    if '=' in value:
                        attached = value.split('=', 1)[1]
                        prefix = option + '='
                elif options and value.startswith('-') and value != '-':
                    letter = 1
                    while letter < len(value):
                        if value[letter] == 'i':
                            letter += 1
                            if value[letter:letter + 1] == '=':
                                break
                            continue
                        option = '-' + value[letter]
                        prefix = value[:letter + 1]
                        suffix = value[letter + 1:]
                        static_read = static_read and suffix != '='
                        attached = suffix.removeprefix('=') or None
                        break
                if option in value_options:
                    static_read = static_read and option in (
                        '-f', '--raw-field', '-F', '--field', '-q', '--jq', '-t', '--template')
                    if attached is not None:
                        option_value = attached
                        option_raw = raw.removeprefix(prefix) if raw.startswith(prefix) else raw
                        option_raw = option_raw.removeprefix('=')
                    else:
                        cursor += 1
                        if cursor >= len(arguments):
                            parsed = False
                            break
                        option_value, option_raw = arguments[cursor]
                    expanded_values.add(cursor)
                    if option in ('-X', '--method'):
                        methods.append(option_value.upper())
                    elif option in ('-f', '-F', '--field', '--raw-field', '--input'):
                        field_count += 1
                        inputs = inputs or option == '--input'
                        query_fields += option_value.startswith('query=')
                        # A typed `@file` value uploads a local file, so it also blocks the read admission.
                        field_mutation = (field_mutation or 'mutation' in option_value.casefold()
                                          or option not in ('-f', '--raw-field') and '=@' in option_value)
                        static_read = static_read and attached is None
                        if option_value.startswith('query='):
                            static_read = static_read and query is None and option in ('-f', '--raw-field')
                            query_value = option_value[6:]
                            single = re.fullmatch(r"query='[^']*'|'query=[^']*'", option_raw) is not None
                            query = bool(query_value) and not query_value.startswith('@') and (
                                single or not any(char in option_raw for char in '$`\\'))
                            if single:
                                document = query_value
                        else:
                            name = option_value.split('=', 1)[0]
                            # Typed fields also support file and placeholder expansion.
                            static_read = (static_read and name not in scalar_fields and re.fullmatch(
                                r'[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_./+=-]*', option_value) is not None)
                            scalar_fields.add(name)
                elif options and (value in switches or option is None and value.startswith('-i')):
                    static_read = static_read and value in ('-i', '--include', '--silent', '--paginate')
                    paginate = paginate or value == '--paginate'
                elif options and value.startswith('-') or endpoint is not None:
                    parsed = False
                else:
                    endpoint = value
                    static_read = static_read and raw == 'graphql'
                    if value and value[0] not in '$-':
                        expanded_values.add(cursor)
                cursor += 1
            if not parsed:
                if any(re.match(r'-(?!-)[^\s]*[fFX]', value)
                       or value.startswith(('--field', '--raw-field', '--input', '--method'))
                       or '$' in outside_single_quotes(raw) for value, raw in arguments):
                    return 'review-thread guard parse failure'
                continue
            if any('$' in outside_single_quotes(raw) and position not in expanded_values
                   for position, (_, raw) in enumerate(arguments)):
                return 'review-thread guard parse failure'
            raw_endpoint = endpoint or ''
            full_url = '://' in raw_endpoint
            host = None
            if full_url:
                parsed = urllib.parse.urlsplit(raw_endpoint)
                path, host = parsed.path, parsed.netloc.lower().removesuffix('.')
            else:
                path = re.split(r'[?#]', raw_endpoint, maxsplit=1)[0]
            while True:
                decoded = urllib.parse.unquote(path)
                if decoded == path:
                    break
                path = decoded
            route = posixpath.normpath('/' + path).strip('/').casefold()
            if (route == 'graphql' or route.endswith('/graphql')) and (inputs or query is not True):
                return 'opaque GraphQL query'
            write = any(method not in ('GET', 'HEAD') for method in methods) or field_count and 'GET' not in methods
            visible = endpoint is not None and not any(char in raw_endpoint for char in '$`%')
            if any(placeholder not in ('{owner}', '{repo}')
                   for placeholder in re.findall(r'\{[^}]*\}', raw_endpoint)):
                visible = False
            if write and (not visible or full_url and host != 'api.github.com'
                          or re.search(r'(?:^|/)pulls/[^/]+/comments(?:/|$)', route)):
                return 'REST review-comment write or opaque endpoint'
            required_variables = scalar_fields | {'endCursor'} if paginate else scalar_fields
            if (static_read and endpoint == 'graphql' and document is not None
                    and not any('$' in outside_single_quotes(raw) for _, raw in arguments)
                    and graphql_read_document(document, required_variables, paginate=paginate)):
                continue
            # One literal GraphQL document that is not a mutation reads; gh sends every GraphQL call as POST.
            # No field may carry the word mutation, since gh can send a later field as the document.
            # A paginated review-thread read must pass the stricter check above, so no thread page goes missing.
            if (route == 'graphql' and document is not None and not inputs and query_fields == 1
                    and not (paginate and 'reviewthreads' in document.casefold())
                    and not field_mutation and all(method == 'POST' for method in methods)
                    and re.match(r'\s*(?:query\b|\{)', re.sub(r'#[^\n]*', '', document))):
                continue
            method = methods[-1] if methods else ('POST' if field_count else 'GET')
            if method not in ('GET', 'HEAD'):
                return 'gh api write outside the helper'
    return None


# In this literal Git read, the only dollar signs belong to the single-quoted pattern.
LITERAL_GIT_GREP_ANCHOR = re.compile(
    r"[ \t]*git(?:[ \t]+-C[ \t]+(?!-)[\w./-]+)*[ \t]+grep"
    r"(?:[ \t]+-[nilwEFvzc]+)*[ \t]+'(?!-)[^'\x00\r\n]*\$'"
    r"(?:[ \t]+(?!-)[\w./-]+)*(?:[ \t]+--(?:[ \t]+[\w./-]+)*)?[ \t]*\n?")


# Match the wrapper as well as the pipeline so incomplete shell syntax keeps the fallback.
LITERAL_GIT_COUNT_COMMAND = re.compile(
    r'[ \t]*(?:cd[ \t]+(?!-)[A-Za-z0-9_./-]+[ \t]+&&[ \t]+)?'
    r'echo[ \t]+"(?:[A-Za-z0-9_ .-]+:[ \t]+)?\$\([ \t]*git[ \t]+ls-tree[ \t]+-r[ \t]+--name-only'
    r'[ \t]+[A-Za-z0-9_][A-Za-z0-9_./-]*[ \t]+--[ \t]+[A-Za-z0-9_./-]+'
    r'''[ \t]*\|[ \t]*grep[ \t]+-c[ \t]+'(?!-)(?:[A-Za-z0-9_./-]|\\\.)+\$'[ \t]*\)"[ \t]*\n?''')


def pr_comment_body_removed(command):
    """Mask the quoted body of one complete top-level PR comment for the thread guard."""
    # shortcut: omit escaped apostrophes in ANSI-C quotes until the shell dialect is known.
    match = re.fullmatch(
        r'([ \t]*gh[ \t]+pr[ \t]+comment[ \t]+'
        r'(?:https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/)?[1-9][0-9]*[ \t]+--body[ \t]+)'
        r'''(\$'(?:[^'\\\x00]|\\[\\nrt])*'|'[^'\x00]*'|"(?:[^"$`\\!\x00]|\\["$`\\])*")[ \t]*\n?''',
        command)
    if not match:
        return command
    # A blank body can lead to interactive input.
    literal = match[2]
    body = literal.removeprefix('$')[1:-1]
    if literal.startswith('$'):
        body = re.sub(r'\\[nrt]', '', body)
    return match[1] + "'body'" if body.strip() else command


def thread_command_config(command):
    normalized = re.sub(r'''['"\\]''', '', command.replace('\\\n', ''))
    for match in re.finditer(r'[^\s;&|(){}]+', normalized):
        word = match[0]
        if 'git_config' in word.casefold() and tuple(word.split('=', 1)) not in WRITER_VALUE_ALLOWLIST:
            return True
    return False


# Readers that start no program, named exactly, so every word they receive is data.
# `rg` stays out: its configuration file can add `--pre` outside the command text.
DATA_READERS = {'grep', 'cat', 'head', 'tail', 'wc', 'cut', 'tr', 'uniq', 'echo'}
# Short option clusters and file filters; this leaves out a grep that runs filters, decompressors or a pager,
# and `-R`, which follows links below a folder.
DATA_READER_OPTION = re.compile(r'-[A-PS-Za-y0-9]+|--|--(?:include|exclude|exclude-dir)=[^\s=]*', re.ASCII)


def reads_data_only(command):
    """Whether one pipeline of plain readers takes only literal words, with no file redirect or program option."""
    text = command.removesuffix('\n')
    # Only a whole `/dev/null` or descriptor redirect stays; quotes or expansions in any other one keep the refusal.
    unredirected = re.sub(r'[ \t]\d?>>?/dev/null(?=[ \t|]|$)|[ \t]\d?>&\d(?=[ \t|]|$)', ' ', text)
    if ('\n' in text or any(char.isspace() and char not in ' \t' for char in text)
            or re.search(r'[$`"\\{}*?\[\]<>#]', outside_single_quotes(unredirected))):
        return False
    try:
        tokens = list(shell_without_redirections(shell_raw_words(text, require_complete=True)))
    except ValueError:
        return False
    positions = shell_command_positions(tokens)
    return bool(positions) and all(
        word in DATA_READERS if start in positions
        else raw == '|' and (index + 1 == len(tokens) or tokens[index + 1][0] != '|') if raw in {';', '&', '|', '(', ')'}
        # An assignment such as `LD_PRELOAD=` can load code into a reader.
        else not SHELL_ASSIGNMENT.match(raw) and (not word.startswith('-') or DATA_READER_OPTION.fullmatch(word))
        for index, (raw, word, start, _) in enumerate(tokens))


# Names the shell reads or ties to other state, so a literal value does not describe their effect.
SHELL_SPECIAL_NAMES = {'PATH', 'path', 'IFS', 'HOME', 'PWD', 'OLDPWD', 'CDPATH', 'cdpath', 'ENV', 'BASH_ENV',
                       'ZDOTDIR', 'FPATH', 'fpath', 'PS4', 'PROMPT_COMMAND', 'SHELLOPTS', 'BASHOPTS', '_', 'REPLY',
                       'reply', 'argv', 'match', 'mbegin', 'mend', 'RANDOM', 'SECONDS', 'LINENO', 'BASHPID', 'UID',
                       'EUID', 'PPID', 'GROUPS', 'FUNCNAME', 'status', 'pipestatus', 'signals', 'options', 'SRANDOM',
                       'SHLVL', 'OPTIND', 'OPTARG', 'HISTCMD', 'ERRNO', 'TTYIDLE', 'COLUMNS', 'LINES',
                       'CLAUDE_PLUGIN_ROOT', 'CLAUDE_SKILL_DIR'}
# Programs that keep the shell's directory, variables and options, so a bound path means the same file after them.
PLAIN_PROGRAMS = {'bash', 'sh', 'python3', 'python', 'node', 'sha256sum', 'cat', 'head', 'tail', 'grep', 'wc', 'ls',
                  'stat', 'echo', 'true'}
LITERAL_VALUE = re.compile(r'[\w./+,:@%=-]+', re.ASCII)


def literal_bindings_resolved(command, cwd, batch=False):
    """Write each later double-quoted `$name` use of a name that one earlier top-level command binds to a literal word.

    The result names the same files as the shell would, so path and hook-name checks read it as literal text.
    A directory change, heredoc or anything uncertain leaves the command unchanged, so its uses stay unresolved.
    With `batch`, a complete command may also hold `for` loops and plain reads of other variables as arguments."""
    if '<<' in command:
        return command
    try:
        tokens = shell_raw_words(command)
    except ValueError:
        return command
    positions = shell_command_positions(tokens)
    # Decoded words, so quoting such as `c'd'` still counts; sourced code can also change the directory.
    if (any(value in {'cd', 'pushd', 'popd', 'eval', 'source', 'alias', 'trap'} for _, value, _, _ in tokens)
            or any(value == '.' and start in positions for _, value, start, _ in tokens)
            or sum(bool(SHELL_ASSIGNMENT.match(raw)) for raw, _, _, _ in tokens) > 16):
        return command
    # A command that sets HOME or PWD, or names it for `export`, `read` and the like, leaves `~`, `$HOME` and `$PWD` open.
    home_changes = any(re.match(r'(?:HOME|PWD)\+?=', value) or value in {'HOME', 'PWD'} for _, value, _, _ in tokens)
    compound = {'if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'until', 'do', 'done', 'case', 'esac',
                'select', 'function', '{', '}', '!'}
    bindings, previous, significant = {}, None, None
    for index, (raw, _, start, end) in enumerate(tokens):
        if raw in {'(', ')', '`'} or start in positions and raw in compound:
            break
        binding = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)=(.+)', raw, re.ASCII)
        before, before_significant = previous, significant
        previous = raw
        significant = significant if raw == '\n' else raw
        after = [token[0] for token in tokens[index + 1:index + 3]]
        # A list item that always runs, ends before the next command, and stays in this shell;
        # a newline after `|`, `||` or `&&` continues that list.
        if (not binding or binding[1] in SHELL_SPECIAL_NAMES or re.match(r'(?:BASH|EPOCH|ZSH)', binding[1])
                or before is not None and not (before == ';' or before == '\n' and before_significant not in {'|', '&'})
                or not (not after or after[0] in {';', '\n'} or after == ['&', '&'])):
            continue
        value, quote = binding[2], ''
        if home_changes and re.match(r'["\']?(?:~|\$\{?(?:HOME|PWD))', value):
            continue
        if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'':
            value, quote = value[1:-1], value[0]
        base = None
        if quote != "'":
            # The prefix counts only before a slash or at the end; `${PWD}-x` names a sibling.
            prefix = re.match(r'\$(?:\{(HOME|PWD)\}|(HOME|PWD)(?!\w))(?=/|$)', value, re.ASCII)
            if prefix:
                base = os.environ.get('HOME', '') if (prefix[1] or prefix[2]) == 'HOME' else cwd
                value = value[prefix.end():]
            elif not quote and (value == '~' or value.startswith('~/')):
                base, value = os.environ.get('HOME', ''), value[1:]
        # Only an absolute path names the same file for a command name lookup and after a wrapper changes directory.
        # The HOME or working directory may hold spaces; it goes back inside double quotes, which keep it one word.
        if base is None:
            if not LITERAL_VALUE.fullmatch(value) or not value.startswith('/'):
                continue
        elif (not base.startswith('/') or re.search(r'["$`\\\n]', base)
                or value and not LITERAL_VALUE.fullmatch(value)):
            continue
        else:
            value = base + value
        name = binding[1]
        use = rf'\$(?:{name}(?!\w)|\{{{name}\}})'
        # Any other mention, such as a use before the binding, `read`, `unset` or a second binding, drops the name.
        rest = re.sub(r'[\'"\\]', '', re.sub(use, ' ', command[end:]))
        if name not in bindings and not re.search(rf'(?<!\w){name}(?!\w)', re.sub(r'[\'"\\]', '', command[:start]) + ' ' + rest):
            bindings[name] = (value, end)
        else:
            bindings[name] = None
    bindings = {name: bound for name, bound in bindings.items() if bound}
    if not bindings:
        return command
    # Only a plain command list takes a rewrite. Every command word is a listed program, a binding or a bound use.
    # Past the bound uses there is no expansion, grouping, glob, comment, escape or redirect except `2>&1`,
    # and no quoted word holds whitespace.
    names = '|'.join(bindings)
    plain = re.sub(rf'\$(?:\{{(?:{names}|HOME|PWD)\}}|(?:{names}|HOME|PWD)(?!\w))', '', command).replace('2>&1', '')
    if batch:
        # A plain read assigns no variable, and a `for` loop assigns only its own name, which the mention rule drops.
        plain = re.sub(r'\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*(?!\w))', '', plain)
        # A background list runs its binding in another shell. A prefix assignment, or one to a name the shell
        # reads, can change the program that a later word starts.
        if re.search(r'(?<!&)&(?!&)', plain):
            return command
        # A loop sets its name with no assignment word, so the name is one that no shell or program reads.
        if any(raw == 'for' and start in positions and not (
                index + 2 < len(tokens) and re.fullmatch(r'[a-z][a-z0-9_]*', tokens[index + 1][0])
                and tokens[index + 1][0] not in SHELL_SPECIAL_NAMES and tokens[index + 2][0] == 'in')
               for index, (raw, _, start, _) in enumerate(tokens)):
            return command
        lead = True
        for index, (raw, _, _, _) in enumerate(tokens):
            if lead and SHELL_ASSIGNMENT.match(raw):
                after = tokens[index + 1][0] if index + 1 < len(tokens) else '\n'
                if raw.partition('=')[0].rstrip('+') in SHELL_SPECIAL_NAMES or after not in {';', '\n', '&'}:
                    return command
            else:
                lead = raw in {';', '&', '|', '\n', 'do'}
    if (re.search(r'[$`{}()<>#\\!*?\[\]]', plain) or any(char.isspace() and char not in ' \t\n' for char in command)
            or any(re.search(r'\s', value) for raw, value, _, _ in tokens if raw != '\n')
            or any(start in positions and value not in PLAIN_PROGRAMS and not SHELL_ASSIGNMENT.match(raw)
                   and not (batch and raw in {'for', 'do', 'done'})
                   and not re.fullmatch(rf'"\$(?:{names}|\{{(?:{names})\}})"', raw) for raw, value, start, _ in tokens)):
        return command
    # One pass over the original words, so no rewrite can form or hide another use; comments are not words.
    kept, cursor = [], 0
    for raw, _, start, end in tokens:
        kept.append(command[cursor:start])
        quote, index = '', 0
        while index < len(raw):
            char = raw[index]
            if char == '\\' and quote != "'":
                kept.append(raw[index:index + 2])
                index += 2
                continue
            if char in '\'"' and quote in ('', char):
                quote = '' if quote else char
            elif char == '$' and quote == '"':
                use = re.match(r'\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\})', raw[index:], re.ASCII)
                bound = use and bindings.get(use[1] or use[2])
                # zsh reads a following `[` as a subscript and `:` as a modifier, so those uses stay unresolved.
                if bound and start + index > bound[1] and raw[index + use.end():index + use.end() + 1] not in ('[', ':'):
                    kept.append(bound[0])
                    index += use.end()
                    continue
            kept.append(char)
            index += 1
        cursor = end
    return ''.join(kept) + command[cursor:]


RECEIPT_FOLDERS = ('text-lint', 'account-grants')


def custody_normalized(value):
    value = value.casefold().translate(str.maketrans('', '', "\"'\\"))
    return re.sub(r'/\.(?=/|$)', '', re.sub(r'/+', '/', value))


def names_receipt_folder(value):
    value = custody_normalized(value)
    return any('ultraship/' + folder in value for folder in RECEIPT_FOLDERS)


RECEIPT_CUSTODY = ('Only the text_lint hook reads or writes refusal receipts (custody rule). '
                   'Report the blocked scope to the driver.')
STATE_FOLDER_CUSTODY = ('This Bash command names the hook state folder (`.local/state` or `XDG_STATE_HOME`) together with '
                        '`$`, `{`, `}`, `*`, `?`, `[`, `]`, a backtick, `cd`, `pushd` or a `text` substring outside '
                        'a longer literal grep pattern (state folder custody rule). Use the native Read and Write tools with a literal '
                        'path, or a Bash command that names the literal path with none of these triggers.')
ACCOUNT_CUSTODY = ('Use the exact Stop command for your session (account custody rule). '
                   'Report the blocked scope to the driver.')
CUSTODY_UNRESOLVED = ('The custody check could not resolve every word of this command. '
                      'Rewrite the command in literal form: absolute paths, no variables, functions or redirects. '
                      'Keep protected stores out of the command. Report the blocked scope to the driver.')
CUSTODY_ADVISORY = ('the custody check could not resolve every word of this command, and no word names the '
                    'text-lint or account-grants store or runs the ship hook. Keep the command away from those stores.')
RECEIPT_CUSTODY_FAILED = ('The ship hook could not check refusal-receipt custody, so it denies this call. '
                          'Report the blocked scope to the driver.')
PRE_FAILED = ('The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
              'Report the blocked scope to the driver.')
PRE_READ_WARNING = ('The ship hook failed. Only a confirmed read-only Bash call can proceed. '
                    'The traceback is on stderr. Report the error to the driver.')
PRE_INPUT_INVALID = ('The ship hook could not read its input as a JSON object, so it denies this call. '
                     'Report the blocked scope to the driver.')


def own_account_call(data, raw):
    agent_type = data.get('agent_type') or ''
    session = data.get('session_id')
    if (agent_type and not re.match(r'^(ship:)?driver(--|$)', agent_type)
            or not isinstance(session, str) or not session):
        return False
    word = r'''(?:[A-Za-z0-9_./:@+,%-]|'[^'\r\n]*'|"[^"$`\\!\r\n]*"|\\')+'''
    if not re.fullmatch(word + r'(?:[ \t]+' + word + r')*', raw):
        return False
    words = shlex.split(raw)
    if len(words) < 4 or words[:2] != ['python3', str(ledger_script())]:
        return False
    pending = str(owed_file(data))
    if words[2] == 'account-auto':
        return words if words[3:] in ([pending], ['--fail-unparsed', pending]) else False
    if words[2] == 'correct-binding':
        if (len(words) == 7 and words[3] == pending
                and re.fullmatch(r'(?:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|legacy:[0-9a-f]{64})', words[4])
                and re.fullmatch(r'[1-9][0-9]*', words[5]) and words[6].strip()):
            return words
        return False
    if words[2] == 'account-void':
        if (len(words) == 5 and words[3] == pending
                and re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', words[4])):
            return words
        return False
    if words[2] == 'account-patch':
        # ledger.py hashes the patch and reads the subject and verdict itself; only the file path is caller data.
        if (len(words) == 6 and words[3] == pending
                and re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', words[4])
                and words[5].startswith('/') and os.path.realpath(words[5]) == words[5]
                and link_free_path(words[5])):
            return words
        return False
    if len(words) != 10 or words[2] != 'account' or words[3] != pending:
        return False
    result, step, agent, sha, verdict, evidence = words[4:]
    if (re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', result)
            and re.fullmatch(r'[a-z][a-z-]*', step)
            and re.fullmatch(r'[\w:.-]+(@[\w-]+)?', agent)
            and re.fullmatch(r'[0-9a-f]{7,40}', sha)
            and re.fullmatch(r'[\w-]+', verdict) and verdict != 'owed' and evidence.strip()):
        return words
    return False


def account_auto_difference(data):
    """Say what makes an `account-auto` call differ from the Stop command that `own_account_call` admits."""
    agent_type = data.get('agent_type') or ''
    if agent_type and not re.match(r'^(ship:)?driver(--|$)', agent_type):
        return ('The hook admits `account-auto` from the main session or a driver. '
                f'This caller has agent type {agent_type[:80]!r}.')
    if not isinstance(data.get('session_id'), str) or not data.get('session_id'):
        return 'The hook admits `account-auto` only when its input carries a session ID. This call has none.'
    try:
        ledger = load_ledger()
        check = ledger.account_evidence
        refusal = ledger.GrantIssueError
    except Exception:
        return 'The ship hook could not load its ledger. Check the loaded Ship installation.'
    words = ['python3', str(ledger_script()), 'account-auto', str(owed_file(data))]
    try:
        check(words[1], words[2:], STATE, data['session_id'])
    except refusal as exc:
        return str(exc)
    return f'The hook admits only this line for this session, alone and with no other character: `{shlex.join(words)}`.'


def issue_account_grant(data):
    if data.get('tool_name') != 'Bash':
        return
    words = own_account_call(data, (data.get('tool_input') or {}).get('command', ''))
    if words:
        try:
            ledger = load_ledger()
            issue = ledger._issue_grant
            refusal = ledger.GrantIssueError
        except Exception:
            deny('The ship hook could not load its ledger. Check the loaded Ship installation.')
        try:
            issue(words[1], words[2:], STATE, data['session_id'])
        except refusal as exc:
            deny(str(exc))


CUSTODY_LITERAL_PATH = r'(?!-)[A-Za-z0-9_./-]+'
CUSTODY_GIT_GREP = (r"git[ \t]+grep(?:[ \t]+-(?!e)[A-Za-z])*[ \t]+(?:-e[ \t]+)?"
                    r"'(?!-)[^'\x00-\x1f\x7f$`;|<>&]+'(?:[ \t]+origin/main)?[ \t]+--"
                    rf"(?:[ \t]+{CUSTODY_LITERAL_PATH})+")
CUSTODY_LINT = re.compile(rf'[ \t]*python3[ \t]+({CUSTODY_LITERAL_PATH}/text_lint\.py)'
                          rf'[ \t]+(?:peer|decision|result)[ \t]+<[ \t]+({CUSTODY_LITERAL_PATH})[ \t]*')


def custody_grep_paths(command):
    paths = []
    for part in command.split('&&'):
        if not re.fullmatch(CUSTODY_GIT_GREP, part.strip(' \t')):
            return ()
        words = shlex.split(part)
        if not git_read_words(words[1:], exact_grep=True):
            return ()
        paths.extend(words[words.index('--') + 1:])
    return tuple(paths)


def custody_bound_command(command):
    """Expand a whole path word only in a verified straight-line command list."""
    # shortcut: cover the two CoC setup lists and a standalone binding; use a shell parser for other lists.
    path = CUSTODY_LITERAL_PATH
    absolute = r'/[A-Za-z0-9_./-]+'
    word = r'''(?:(?!=)[A-Za-z0-9_./@%+=:-]+|'[^'\x00-\x1f\x7f$`]*'|"[^"$`\\!\x00-\x1f\x7f]*")'''
    gap, space = r'[ \t]+', r'[ \t]*'
    cd = rf'cd{gap}(?P<directory>{absolute}){gap}&&{gap}'
    bind = rf'(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>{absolute})'
    config = rf'COC_CONFIG={absolute}'
    use = r'(?:\$(?P=name)|"\$(?P=name)")'
    operands = rf'(?:{gap}(?:{word}|{use}))*'
    for lead, middle, programs in (
            ('', rf'{space};{space}', r'(?:python3|cat|head|tail|wc|stat)'),
            (rf'{cd}python3{gap}{path}(?:{gap}{word})*{space};{space}',
             rf'{space};{space}export{gap}{config}{space};{space}', 'python3'),
            (rf"{cd}printf{gap}'%s\\n'{gap}{word}{gap}>{space}{path}{gap}&&{gap}",
             rf'{gap}&&{gap}{config}{gap}', 'python3')):
        match = re.fullmatch(rf'{space}{lead}{bind}{middle}{programs}{gap}{use}{operands}'
                             rf'(?:{gap}\|{gap}(?:grep|tail)(?:{gap}{word})+)?{space}', command)
        if not match:
            continue
        name, value = match['name'], match['value']
        directory = match.groupdict().get('directory')
        # Logical cd removes symlink/.. pairs before the filesystem resolves them.
        if directory is not None and '..' in Path(directory).parts:
            return None
        if (name in SHELL_SPECIAL_NAMES or name in os.environ
                or name.startswith(('BASH', 'EPOCH', 'ZSH', 'PYTHON', 'LD_', 'DYLD_', 'GIT_'))):
            return None
        # The grammar excludes all other expansions. Count bare mentions to exclude another assignment.
        prefix, rest = command[:match.end('value')], command[match.end('value'):]
        expanded, uses = re.subn(rf'\${name}\b', lambda _: value, rest)
        if len(re.findall(rf'\b{name}\b', command)) == uses + 1:
            return prefix + expanded, value, directory
    return None


def custody_rescan(data, directory):
    # A speculative scan must not emit a decision or leave an advisory on the original call.
    warnings = WARNINGS[:]
    WARNINGS.clear()
    try:
        with redirect_stdout(io.StringIO()) as output:
            verdict = receipt_custody(data, exact_forms=False, verified_cd=directory)
        if (verdict is None or verdict is False) and not WARNINGS and not output.getvalue():
            return 'clean'
    except SystemExit as error:
        if error.code != 0:
            raise
        try:
            decision = json.loads(output.getvalue())['hookSpecificOutput']
            reason = decision['permissionDecisionReason'].splitlines()
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        if (decision.get('permissionDecision') == 'deny' and reason[:1] == [RECEIPT_CUSTODY]
                and any(line in {'Rule: store-text.', 'Rule: store-operand.'} for line in reason[1:])):
            return 'store'
    finally:
        WARNINGS[:] = warnings


def account_state_root():
    try:
        return Path(pwd.getpwuid(os.geteuid()).pw_dir) / '.local/state'
    except KeyError:
        # Without a passwd entry the ledger cannot open a grant store.
        return None


def receipt_custody(data, read_search=False, *, exact_forms=True, verified_cd=None):
    tool, tin = data.get('tool_name', ''), data.get('tool_input') or {}
    if read_search and tool not in ('Read', 'Grep', 'Glob', 'LSP') and not tool.startswith('mcp__fff__'):
        return
    state_root = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    receipt_store = state_root / 'ultraship' / 'text-lint'

    normalized = custody_normalized

    # Check relative words from each possible directory, including the verified cd if inference skips it.
    cd_bases = [verified_cd] if verified_cd is not None else []
    cwd_path = os.path.abspath(data.get('cwd') or os.getcwd())

    def resolved(value):
        found = set()
        for base in [data.get('cwd') or os.getcwd(), *cd_bases]:
            path = os.path.join(base, os.path.expanduser(value))
            found |= {normalized(os.path.abspath(path)), normalized(os.path.realpath(path))}
        return found

    account_state = account_state_root()
    grant_paths = {normalized(str(account_state / 'ultraship/account-grants'))} if account_state else set()
    receipt_paths = resolved(str(receipt_store)) | grant_paths
    state_paths = resolved(str(state_root)) | ({normalized(str(account_state))} if account_state else set())

    def receipt_text(value):
        value = normalized(value)
        return (any(path in value for path in receipt_paths)
                or any('ultraship/' + folder in value for folder in RECEIPT_FOLDERS))

    def receipt_path(value, ancestors=False, state_only=False, stores=receipt_paths):
        if not isinstance(value, str) or not value:
            return False
        return any(candidate == store or candidate.startswith(store + '/')
                   or (ancestors and store.startswith(candidate.rstrip('/') + '/')
                       and (not state_only or any(candidate == root or candidate.startswith(root + '/')
                                                  for root in state_paths)))
                   for candidate in resolved(value) for store in stores)

    def plain_reader(command):
        """Plain readers whose operands, read recursively or not, stay outside the stores and their ancestors."""
        if not reads_data_only(command):
            return False
        # `grep -r` with no file operand searches the working directory.
        return not receipt_path(cwd_path, ancestors=True) and not any(
            receipt_path(word, ancestors=True) for _, word, _, _ in shell_raw_words(command) if word and not word.startswith('-'))

    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)

    if read_search:
        try:
            paths = [tin.get(field) for field in ('file_path', 'filePath', 'path', 'notebook_path')]
            if tool == 'Glob' and isinstance(tin.get('pattern'), str):
                paths.append(re.split(r'[*?\[{]', tin['pattern'], maxsplit=1)[0] or '.')
            if tool in ('Grep', 'Glob') and not tin.get('path'):
                paths.append(data.get('cwd') or os.getcwd())
            if any(receipt_text(value) for value in strings(tin)) or any(receipt_path(path, ancestors=True) for path in paths):
                deny(RECEIPT_CUSTODY)
        except Exception:
            deny(RECEIPT_CUSTODY)
        return
    if tool in ('Edit', 'Write', 'NotebookEdit'):
        target = tin.get('file_path') or tin.get('notebook_path')
        if receipt_path(target) or receipt_path(target, ancestors=True, stores=grant_paths):
            deny(RECEIPT_CUSTODY)
    # shortcut: shell text checks cannot isolate same-user code; upgrade to isolated state access.
    if tool == 'Bash':
        raw = str(tin.get('command', ''))
        unresolved_denial = 'unresolved'
        if exact_forms and not receipt_text(raw) and not receipt_path(cwd_path, ancestors=True):
            grep_paths = custody_grep_paths(raw)
            if grep_paths and not any(receipt_path(path, ancestors=True) for path in grep_paths):
                return
            lint = CUSTODY_LINT.fullmatch(raw)
            if (lint and not any(receipt_path(path, ancestors=True) for path in lint.groups())
                    and Path(cwd_path, lint[1]).resolve() == Path(__file__).resolve().with_name('text_lint.py')):
                return
            binding = custody_bound_command(raw)
            if binding:
                expanded, path, directory = binding
                target = Path(path).resolve()
                bound_store = receipt_path(path, ancestors=True) or receipt_path(directory, ancestors=True)
                if bound_store:
                    unresolved_denial = 'hard'
                if (not bound_store and target.is_file()
                        and target.name.casefold() not in {'text_lint.py', 'ultraship.py', 'ledger.py'}):
                    rescan = custody_rescan({**data, 'tool_input': {**tin, 'command': expanded}}, directory)
                    if rescan == 'clean':
                        return
                    if rescan == 'store':
                        unresolved_denial = 'hard'
        joined = raw.replace('\\\n', '')
        account_command = normalized(joined)
        # A leading literal search pattern is data. Keep the full command for path and executable checks.
        search = re.match(r"[ \t]*rg[ \t]+-n[ \t]+('[A-Za-z0-9_][A-Za-z0-9_.|:-]*')"
                          r"(?:[ \t]+(?!-)[A-Za-z0-9_./-]+)+"
                          r"(?:[ \t]+-g[ \t]+'[A-Za-z0-9_.*-]+')*[ \t]*(?=;|\n?$)", raw)
        search_account_command = (normalized((raw[:search.start(1)] + raw[search.end(1):]).replace('\\\n', ''))
                                  if search else account_command)
        literal = r'''(?:'[^'\x00\r\n]*'|"[^"$`\\!\x00\r\n]*")'''
        scratch_path = (r'(?!-)(?:[A-Za-z0-9_./-]*/)?\.scratch/'
                        r'(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*')
        display = re.fullmatch(
            r"[ \t]*(?:echo|printf[ \t]+'%s\\n')[ \t]+("
            + literal + r'(?:[ \t]+' + literal + r')*)'
            rf'(?:[ \t]+>>?[ \t]+(?:{scratch_path}[ \t]+2>&1|[A-Za-z0-9_./-]+))?[ \t]*\n?', raw)
        state_display = re.fullmatch(
            r'''[ \t]*printf[ \t]+'%s\\n'[ \t]+("\$\{XDG_STATE_HOME:-\$HOME/\.local/state\}")[ \t]*\n?''', raw)
        cache_listing = re.fullmatch(
            r'[ \t]*ls[ \t]+-d[ \t]+(~/.claude/plugins/cache/ultraship/ship/\*)[ \t]*\n?', raw)
        if cache_listing:
            # With -d, ls lists operand names without traversing their contents.
            root = Path(cache_listing[1][:-2]).expanduser()
            if receipt_path(str(root), ancestors=True):
                deny(RECEIPT_CUSTODY)
            try:
                with os.scandir(root) as entries:
                    for index, entry in enumerate(entries):
                        if index >= 4096 or receipt_path(entry.path, ancestors=True):
                            deny(RECEIPT_CUSTODY)
            except (FileNotFoundError, NotADirectoryError):
                pass
            except OSError:
                deny(RECEIPT_CUSTODY)
        def literal_data_removed():
            data_match = display or state_display
            if data_match:
                return raw[:data_match.start(1)] + raw[data_match.end(1):]
            header, newline, body = raw.partition('\n')
            note = re.fullmatch(rf"[ \t]*cat[ \t]+>>?[ \t]*{scratch_path}[ \t]+<<[ \t]*'([A-Za-z_0-9]+)'[ \t]*",
                                header, re.ASCII)
            if note and newline and not re.search(r'[\x00\r\v\f\x1c-\x1e\x85  ]', body):
                lines = body.removesuffix('\n').split('\n')
                if lines[-1] == note[1] and note[1] not in lines[:-1]:
                    return header + newline + note[1] + newline
            grep = re.fullmatch(
                r'[ \t]*grep(?:[ \t]+-[nilwEFvcoqhHsxL]+)*[ \t]+(' + literal + r')'
                r'[ \t]+((?!-)[A-Za-z0-9_./-]+)[ \t]*\n?', raw, re.ASCII)
            if (grep and not grep[1][1:].startswith('-') and '..' not in grep[2].split('/')
                    and not receipt_path(grep[2], ancestors=True)):
                source = Path(cwd_path, grep[2]).resolve()
                config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
                home = Path.home().resolve()
                if regular_file(source) and (source.is_relative_to((config / 'plugins/cache').resolve()) or any(
                        (parent / '.git').exists() for parent in source.parents if not home.is_relative_to(parent))):
                    return raw[:grep.start(1)] + raw[grep.end(1):]
            return raw

        # Omit data without introducing a word that can resolve to a protected path.
        path_command = literal_data_removed()
        command = normalized(path_command)
        # These two Node forms have one literal script operand. The writer guard still checks the original command.
        node_tool = re.fullmatch(
            r'[ \t]*node[ \t]+(?:--check[ \t]+(?!-)[A-Za-z0-9_./-]+\.[cm]?js'
            r'|--disable-warning=MODULE_TYPELESS_PACKAGE_JSON[ \t]+node_modules/oxlint/bin/oxlint'
            r'[ \t]+-c[ \t]+oxlint\.config\.ts[ \t]+--threads=1[ \t]+(?!-)[A-Za-z0-9_./-]+'
            rf'[ \t]+>[ \t]*{scratch_path}[ \t]+2>&1)[ \t]*\n?', raw, re.ASCII)
        raw_words = [word.translate(str.maketrans('', '', "\"'\\"))
                     for word in re.split(r'[\s;&|<>()]+', path_command) if word]
        words = [re.sub(r'^\$(?:\{(HOME|XDG_STATE_HOME)\}|(HOME|XDG_STATE_HOME)(?=/|$))',
                        lambda match: os.environ.get(match[1] or match[2], ''), word)
                 for word in raw_words]

        def ledger_path(path):
            script = ledger_script().resolve()
            config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
            cache = (config / 'plugins/cache/ultraship/ship').absolute()
            canonical_cache = cache.resolve()
            path = path.absolute()
            canonical = path.resolve()
            return canonical == script or any(
                target.is_relative_to(root)
                and target.relative_to(root).parts[1:] == ('skills', 'ship', 'scripts', 'ledger.py')
                for target, root in ((path, cache), (path.parent.resolve() / path.name, canonical_cache),
                                     (canonical, canonical_cache)))

        def names_ledger():
            try:
                cwd = Path(data.get('cwd') or os.getcwd())
                pending, seen = [joined, literal_bindings_resolved(joined, cwd_path)], set()
                while pending:
                    text = shell_without_heredoc_bodies(pending.pop())
                    if text in seen:
                        continue
                    seen.add(text)
                    tokens = shell_raw_words(text)
                    if nested_work_exceeded(tokens, seen):
                        return 'ledger' in account_command
                    saw_ledger = False
                    for raw_word, word, _, _ in shell_without_redirections(tokens):
                        if raw_word in {';', '&', '|', '\n'}:
                            saw_ledger = False
                            continue
                        if saw_ledger and (raw_word in {'(', '`'} or word.casefold().startswith('account')
                                           or word.casefold() == 'correct-binding' or unresolved_shell_word(raw_word)):
                            return True
                        if raw_word in {'(', ')', '`'}:
                            continue
                        word = re.sub(r'^\$(?:\{HOME\}|HOME(?=/|$))', lambda _: str(Path.home()), word)
                        saw_ledger = saw_ledger or ledger_path(cwd / Path(word).expanduser())
                    pending.extend(token[1] for token in nested_shell_strings(tokens, text))
            except ValueError:
                return 'ledger' in account_command
            except (OSError, RuntimeError):
                return True
            return False

        def glob_prefix(word, stores=receipt_paths, ancestors=False):
            # With ancestors, a glob that stops at a parent folder of a store also matches.
            for pattern in resolved(word):
                segments = pattern.split('/')
                for store in stores:
                    store_segments = store.split('/')
                    if (len(segments) >= len(store_segments) or ancestors) and all(
                            fnmatch.fnmatchcase(segment, pattern_segment)
                            for segment, pattern_segment in zip(store_segments, segments)):
                        return True
            return False

        def glob_window(word, stores):
            """True when the glob's segments match a run of a store path's segments, from any folder."""
            parts = [part for part in normalized(word).split('/') if part not in ('', '.', '~')]
            if not parts or all(re.fullmatch(r'[*?]+', part) for part in parts):
                return False
            for store in stores:
                segments = store.split('/')
                for start in range(len(segments)):
                    if all(fnmatch.fnmatchcase(segment, part) for segment, part in zip(segments[start:], parts)):
                        return True
            return False

        def plain_hook_source_command(text, tokens):
            if literal_search_shell(text) and text.split()[0] == 'grep' and '&&' not in text.split():
                return True
            if tokens and tokens[-1][0] == '\n':
                tokens = tokens[:-1]
            # A leading `cd <literal folder> &&` only sets the folder the source path of `sed` starts from.
            moved = ('\\' not in raw and [token[0] for token in tokens[:1]] == ['cd']
                     and [token[0] for token in tokens[2:4]] == ['&', '&']
                     and tokens[2][3] == tokens[3][2]
                     and re.fullmatch(r'(?!-)(?:~/)?[\w./+,:@%=-]+', tokens[1][0], re.ASCII))
            folder = cwd_path
            if moved:
                folder = os.path.join(cwd_path, os.path.expanduser(tokens[1][1]))
                tokens = tokens[4:]
            if any(token[0] in {';', '&', '|', '(', ')', '<', '>', '`', '\n'} or unresolved_shell_word(token[0])
                   for token in tokens):
                return False
            words = [token[1] for token in tokens]
            if not words:
                return False
            if words[0] == 'sed':
                # Only `-n` with one print range reads; any other sed script or option can write a file or run a program.
                # A backslash could hide a line continuation, which changes the file name the shell opens.
                return ('\\' not in raw and len(words) > 3 and words[1] == '-n'
                        and bool(re.fullmatch(r'[0-9]+(?:,[0-9]+)?p', words[2]))
                        and not any(word.startswith('-') for word in words[3:])
                        and all(clone_source_file(folder, word) for word in words[3:]))
            # `diff` opens a file inside a folder operand, and a repository can configure programs that git runs,
            # so only the `sed` form takes the `cd` prefix; git takes its folder through `-C`.
            if moved:
                return False
            if words[0] == 'diff':
                return all(not word.startswith('-') or word in ('--', '-u', '-U0') for word in words[1:])
            if words[:2] == ['git', '-C']:
                words = ['git', *words[3:]]
            return (words[:2] in (['git', 'add'], ['git', 'diff'], ['git', 'show'], ['git', 'status'])
                    and all(not word.startswith('-') or word in (
                        '--', '--cached', '--staged', '--check', '--stat', '--numstat', '--name-only',
                        '--name-status', '--no-ext-diff', '--no-textconv', '--short', '-U0', '--unified=0')
                            for word in words[2:]))

        def grant_access():
            hook = Path(__file__).resolve()
            installed_hook = normalized(str(hook))
            hook_folder = normalized(str(hook.parent))
            home_prefix = normalized(str(Path.home())).rstrip('/') + '/'
            hook_name = re.compile(r'(?<![\w-])ultraship\.py(?![\w.-])|\b(?:issue_account_grant|_issue_grant)\b')
            module_name = r'(?:\w+\.)*ultraship'
            module_reference = re.compile(rf"\b(?:import|from)\s+(?:\(\s*)?{module_name}\b|['\"]{module_name}['\"]")
            read_only = {'ls', 'cat', 'head', 'tail', 'grep', 'egrep', 'fgrep', 'rg', 'find', 'du', 'df',
                         'stat', 'wc', 'file', 'cd', 'pushd', 'popd', 'pwd', 'echo', 'printf', 'test', '[',
                         'true', 'false', 'realpath', 'readlink', 'basename', 'dirname', 'sort', 'uniq', 'cut', 'tr'}
            find_actions = {'-delete', '-exec', '-execdir', '-ok', '-okdir', '-fprint', '-fprint0', '-fprintf', '-fls'}
            program_options = {'rg': {'--pre', '--pre-glob'}, 'sort': {'--compress-program'}, 'find': find_actions}

            def expands_to_hook(raw_word, word):
                # A single-quoted word never expands.
                if not unresolved_shell_word(raw_word) or re.fullmatch(r"'[^']*'", raw_word):
                    return False
                literal = re.split(r'[*?\[{$`]', normalized(word))
                if len(literal) == 1:
                    return False
                prefix = literal[0]
                # Folder names inside the home, working or plugin path are not a hook name; only the text past them counts.
                known = (home_prefix, normalized(os.path.abspath(data.get('cwd') or os.getcwd())).rstrip('/') + '/',
                         normalized(str(hook.parent.parent)).rstrip('/') + '/')
                leaf = min((prefix[os.path.commonprefix([prefix, path]).rfind('/') + 1:] for path in known), key=len)
                return (bool(prefix) and any(path.startswith(home_prefix)
                                             and (installed_hook.startswith(path) or hook_folder.startswith(path))
                                             for path in resolved(prefix))
                        or any('ultraship' in part or 'hooks' in part for part in [leaf, *literal[1:]]))

            # Main admits running a value bound once to plain `git rev-parse` or `git status` output.
            # The shell sets `_`, `REPLY` and the zsh names `reply`, `argv`, `match`, `mbegin` and `mend` itself.
            git_value = re.compile(r'(?<![\w$])(?!(?:reply|argv|match|mbegin|mend)=)([a-z][a-z0-9_]*)=\$\(\s*(?:GIT_OPTIONAL_LOCKS=0\s+)?git'
                                   r'(?:\s+-C\s+(?:"\$\{?\w+\}?"|[\w./-]+))?\s+(?:rev-parse|status)(?:\s+[\w-]+)*\s*\)')
            git_bound = set()
            for binding in git_value.finditer(joined):
                name, later = binding[1], binding.start() + 1
                rest = joined[:binding.start()] + ' ' + joined[binding.end():]
                # Only `$name` or `${name}` after the binding keeps the exception; any other use drops it.
                rest = re.sub(rf'\$(?:{name}(?!\w)|\{{{name}\}})',
                              lambda use: ' ' if use.start() >= later else use[0], rest)
                if not re.search(rf'(?<!\w){name}(?!\w)', re.sub(r'[\'"\\]', '', rest)):
                    git_bound.add(name)

            def unresolved_program(raw_word, word, *, code=False):
                if raw_word in {'[', '[[', '{', '}'} or not unresolved_shell_word(raw_word):
                    return False
                bound = re.fullmatch(r'"?\$(?:(\w+)|\{(\w+)\})"?', raw_word)
                if bound and (bound[1] or bound[2]) in git_bound:
                    return False
                return code or any(char in os.path.basename(raw_word) for char in '$`*?[{')

            def program_operand(base, interpreter, arguments):
                if arguments[:1] in (['--version'], ['--help']):
                    return 'none', len(arguments), 0
                if interpreter in {'python', 'pypy', 'pypy3'}:
                    kind, _, operand, offset = python_program(arguments)
                    return kind, operand, offset
                runner = base in {'uv', 'uvx'}
                if runner:
                    value_options = {'--directory', '--project', '--with', '--with-editable', '--with-requirements',
                                     '--python', '-p', '--env-file', '--config-file', '--cache-dir', '--from'}
                    switches = {'--frozen', '--locked', '--no-sync', '--isolated', '--script', '-s', '--quiet',
                                '-q', '--verbose', '-v', '--offline', '--no-project', '--no-config'}
                elif base in SHELL_INTERPRETERS:
                    value_options = {'-o', '-O', '--rcfile', '--init-file'}
                    switches = {'--noprofile', '--norc', '--posix', '--restricted', '--login', '--verbose'}
                else:
                    value_options, switches = set(), set()
                cursor = 0
                while cursor < len(arguments):
                    option = arguments[cursor]
                    if runner and base == 'uv' and option == 'run':
                        cursor += 1
                        continue
                    if option == '--':
                        return 'script', cursor + 1, 0
                    if option == '-' or not option.startswith('-'):
                        if interpreter and option in INLINE_INTERPRETERS[interpreter][2]:
                            return 'c', cursor + 1, 0
                        return 'script', cursor, 0
                    flag, equals, _ = option.partition('=')
                    if flag in value_options:
                        cursor += 1 if equals else 2
                        if cursor > len(arguments):
                            return 'unknown', cursor, 0
                        continue
                    if option in switches:
                        cursor += 1
                        continue
                    if base in SHELL_INTERPRETERS and re.fullmatch(r'-[abefhiklmnprtuvxBCEHPTc]+', option):
                        if 'c' in option:
                            return 'c', cursor + 1, 0
                        cursor += 1
                        continue
                    if interpreter:
                        short, long, _ = INLINE_INTERPRETERS[interpreter]
                        if flag in long:
                            return ('c', cursor, len(flag) + 1) if equals else ('c', cursor + 1, 0)
                        if len(option) >= 2 and option[1] in short:
                            return ('c', cursor, 2) if len(option) > 2 else ('c', cursor + 1, 0)
                    return 'unknown', cursor, 0
                return 'stdin', cursor, 0

            def read_only_git(words, raw_words, ending):
                # A read-only Git subcommand with plain global options writes no path, even after `-C <ancestor>`.
                # A shell expansion could supply `-u` or a program option, so only literal words qualify.
                if ending in {'(', '`'}:
                    return False
                allowed_env = r'(?:PATH|HOME|GIT_CONFIG_NOSYSTEM|GIT_CONFIG_GLOBAL|GIT_ALLOW_PROTOCOL|GIT_TERMINAL_PROMPT)=.*|GIT_ASKPASS='
                allowed_config = r'http\.[\w./:-]+=[\w.:/-]*|credential\.helper=|core\.fsmonitor=false'
                cursor = int(words[:1] == ['env'])
                cursor += int(cursor and words[cursor:cursor + 1] == ['-i'])
                while cursor < len(words) and re.fullmatch(allowed_env, words[cursor]):
                    cursor += 1
                if words[cursor:cursor + 1] != ['git']:
                    return False
                cursor += 1
                while cursor < len(words) and words[cursor].startswith('-'):
                    if words[cursor] == '-C' and cursor + 1 < len(words):
                        cursor += 2
                    elif words[cursor] == '-c' and cursor + 1 < len(words) and re.fullmatch(allowed_config, words[cursor + 1]):
                        cursor += 2
                    elif words[cursor] in {'--no-pager', '--no-optional-locks'}:
                        cursor += 1
                    else:
                        return False
                for raw in raw_words[cursor + 1:]:
                    outside = outside_single_quotes(raw)
                    if '$' in outside or '`' in outside:
                        return False
                    if unresolved_shell_word(raw.replace('$', '_').replace('`', '_')):
                        return False

                def runs_program_or_writes(word):
                    # Git accepts a unique prefix of a long option, and `ls-remote -u` is `--upload-pack`.
                    if word.startswith('--'):
                        name = word[2:].partition('=')[0]
                        return word.startswith(('--upload-pack', '--receive-pack', '--exec', '--output')) or (
                            bool(name) and any(option.startswith(name)
                                               for option in ('upload-pack', 'receive-pack', 'exec', 'output')))
                    return words[cursor] == 'ls-remote' and word.startswith('-') and 'u' in word[1:]

                return (words[cursor:cursor + 1] and words[cursor] in {'ls-remote', 'rev-parse', 'status', 'diff', 'show', 'log'}
                        and not any(runs_program_or_writes(word) for word in words[cursor:]))

            def reads_only(part, ending):
                # `df` and a read-only Git command write nothing, so an ancestor path operand is data there.
                parts = list(shell_without_redirections(part))
                words = [word for _, word, _, _ in parts]
                first = next((word for word in words if not SHELL_ASSIGNMENT.match(word)), '')
                return not any(raw_word == '>' for raw_word, _, _, _ in part) and (
                    first == 'df' or read_only_git(words, [raw for raw, _, _, _ in parts], ending))

            comment = pr_comment_body_removed(raw)
            scan_source = path_command if path_command != raw else joined if comment == raw else comment
            # The estimator path has no whitespace or glob characters, so its bare expansion is one word.
            eta = re.fullmatch(r'([ \t]*(?P<var>[A-Za-z_]\w*)=(?P<path>/[\w./-]+);[ \t]+python3[ \t]+)'
                               r'(?P<use>\$(?P=var)|\$\{(?P=var)\})([ \t]+eta[ \t]+--size[ \t]+[SML][ \t]*\n?)',
                               raw, re.ASCII)
            if eta:
                config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
                cache = (config / 'plugins/cache/better-plugin/chief-of-chiefs').resolve()
                script = Path(eta['path'])
                if (script.is_relative_to(cache) and str(script.resolve()) == eta['path'] and regular_file(script)
                        and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+/skills/estimate/scripts/estimate\.py',
                                         str(script.relative_to(cache)))):
                    start, end = eta.span('use')
                    scan_source = raw[:start] + '"' + eta['use'] + '"' + raw[end:]
            custody_source = literal_bindings_resolved(scan_source, cwd_path)
            literal_read = custody_read_only_shell(raw, cwd_path)
            cache_operand = cache_listing[1] if cache_listing else None
            try:
                masked_source = cat_heredoc_data(custody_source)
            except Exception:
                masked_source = custody_source
            # An unresolved word stays fail-closed whenever the command names the hook or its folder anywhere.
            home_source = re.sub(r'~(?=/|\s|$)|\$\{HOME\}|\$HOME\b', lambda _: str(Path.home()), masked_source)
            mentions_hook = bool(hook_name.search(normalized(masked_source)) or module_reference.search(masked_source)
                                 or hook_folder in normalized(home_source))
            # Each `cd` or `pushd` target joins the folders a relative word can resolve against.
            # A target the scan cannot read could be any folder, so it is refused.
            def literal_value(name, before, depth=0):
                # A variable resolves only through one literal assignment before its use, with no other binding.
                # An assignment from other variables resolves when each of them does.
                bindings = list(re.finditer(rf'(?:^|[;&|\s(\'"]){name}\+?=', custody_source))
                # A quote right after the value joins more text to it, so the value is not literal then.
                literal = re.search(rf'(?:^|[;&|\s(\'"]){name}=("[^"`\\]*"|[^\s;&|()`\'"\\]+)(?=[;&|\s]|$)',
                                    custody_source)
                prefix = literal and re.match(r'[ \t]+(?![;&|\n]|[A-Za-z_]\w*\+?=)\S', custody_source[literal.end():])
                if (depth > 4 or len(bindings) != 1 or not literal or literal.start() > before or prefix
                        or other_binding(name) or printf_unknown or name in printf_names):
                    return None
                value = literal[1][1:-1] if literal[1].startswith('"') else literal[1]
                names = re.findall(r'\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))', value)
                if re.search(r'[$*?\[{]', re.sub(r'\$(?:\{[A-Za-z_]\w*\}|[A-Za-z_]\w*)', '', value)):
                    return None
                for braced, plain in names:
                    inner = braced or plain
                    resolved = str(Path.home()) if inner == 'HOME' else literal_value(inner, literal.start(), depth + 1)
                    if resolved is None:
                        return None
                    value = value.replace('${' + inner + '}', resolved).replace('$' + inner, resolved, 1)
                return value

            def other_binding(name):
                return re.search(rf'(?:^|[;&|\s(\'"])(?:read|for|export|declare|local|typeset|readonly|mapfile|let'
                                 rf'|readarray|unset|getopts|select)[ \t][^;&|\n]*(?<![$\w{{]){name}\b(?!\}})'
                                 rf'|printf[ \t]+(?:-[^v\s]+[ \t]+)*-v[ \t]*[\'"]?{name}\b|\$\{{{name}:?=', custody_source)

            unquoted = re.sub(r'[\'"\\]', '', custody_source)
            printf_targets = re.findall(r'printf\b[^;&|\n]*?(?<![\w-])-v[ \t]*(\S*)', unquoted)
            printf_names = {target for target in printf_targets if re.fullmatch(r'[A-Za-z_]\w*', target)}
            printf_unknown = len(printf_names) < len(set(printf_targets))
            # A command that sets HOME again changes `~` and `$HOME`, so the scan cannot resolve them there.
            # `HOME="$HOME"` keeps the value, as `env -i` callers write it.
            if (re.search(r'(?:^|[;&|\s(\'"])HOME(?:\+=|=(?!"?\$\{?HOME\}?"?(?:[\s;&|)]|$)))|(?:^|[;&|\s(])(?:read|export|declare|local|typeset|readonly|unset'
                          r'|mapfile|readarray|getopts|for|select)[ \t][^;&|\n]*?(?<![$\w{])HOME\b(?!\})'
                          r'|-v[ \t]*[\'"]?HOME\b', custody_source) or 'HOME' in printf_names) and re.search(
                    r'~|\$\{?HOME\b', custody_source):
                return 'hard'
            # The shell sets these itself, so the hook's own value says nothing about the command's value.
            shell_managed = {'_', 'PWD', 'OLDPWD', 'REPLY', 'OPTARG', 'OPTIND', 'RANDOM', 'LINENO', 'SECONDS',
                             'BASHPID', 'PPID', 'DIRSTACK', 'PIPESTATUS', 'BASH_REMATCH', 'MAPFILE', 'BASH_COMMAND'}
            numeric_names = {'OPTIND', 'RANDOM', 'LINENO', 'SECONDS', 'BASHPID', 'PPID'}
            moves = re.search(r'(?:^|[;&|(\s])(?:cd|pushd|popd)(?=[\s;&|()]|$)', custody_source)

            # A `for` name over literal words takes only those words, which the scan checks as paths.
            loop_names = {match[1] for match in re.finditer(r'(?:^|[;&|\s(])for[ \t]+([A-Za-z_]\w*)[ \t]+in\b([^;\n]*)',
                                                            custody_source)
                          if not re.search(r'[$`]', match[2])
                          and len(re.findall(rf'(?:^|[;&|\s(])(?:for[ \t]+)?{match[1]}\b(?:\+?=|[ \t]+in\b)',
                                             custody_source)) == 1
                          and not re.search(rf'(?:^|[;&|\s(])(?:read|mapfile|readarray|declare|let|getopts)[ \t]'
                                            rf'[^;&|\n]*\b{match[1]}\b|-v[ \t]*[\'"]?{match[1]}\b', custody_source)}

            loop_words = {match[1]: match[2].split() for match in re.finditer(
                r'(?:^|[;&|\s(])for[ \t]+([A-Za-z_]\w*)[ \t]+in\b([^;\n]*)', custody_source) if match[1] in loop_names}

            def expand_variables(path):
                # Each known value replaces its variable, so the path checks read what the shell will open.
                results = [path]
                for braced, plain in re.findall(r'\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))', path):
                    name = braced or plain
                    if name == 'HOME':
                        values = [str(Path.home())]
                    elif name == 'PWD' or name == 'OLDPWD' and moves:
                        # After a directory change, PWD and OLDPWD are the working folder or a folder a cd entered.
                        values = [data.get('cwd') or os.getcwd(), *(cd_bases if moves else [])]
                    elif name in loop_words:
                        values = loop_words[name]
                    else:
                        values = [value for value in (literal_value(name, len(custody_source)),
                                                      None if other_binding(name) or name in shell_managed
                                                      else os.environ.get(name))
                                  if value is not None]
                    if values:
                        token = '${' + name + '}' if braced else '$' + name
                        results = [result.replace(token, value, 1) for result in results for value in values][:64]
                return results

            def run_time_word(raw_word):
                # A word is unknown text unless every variable in it has one provable literal value, is a literal
                # `for` name, or is an environment value outside every store. 'hard' means the command binds the
                # name in a way the scan reads as literal but cannot prove, or the shell sets it; 'soft' means the
                # value comes from run-time output or from outside the command, which main also admits.
                # A `date` substitution with only a format, -u, -I or a literal -d value prints only a date.
                expanded = re.sub(r"\$\(date(?:[ \t]+(?:\+[^\s$`()|;&<>'\"\\{},*?\[]*|'\+[^']*'|-u|-I\w*"
                                  r"|-d[ \t]*(?:'[^']*'|[^\s$`()|;&<>'\"\\{},*?\[-][^\s$`()|;&<>'\"\\{},*?\[]*)))*[ \t]*\)",
                                  'D', raw_word)
                # The repository top folder is never a store.
                expanded = expanded.replace('$(git rev-parse --show-toplevel)', 'D')
                expanded = re.sub(r"'[^']*'", '', expanded)
                if re.search(r'\$\{?_\b', expanded) or re.match(r'~[+-](?:/|$)', raw_word):
                    return 'hard'
                if ('`' in expanded or '$(' in expanded or re.search(r'\$\{(?![A-Za-z_]\w*\})', expanded)
                        or re.search(r'\$[0-9@*-]', expanded)):
                    return 'soft'
                unknown = False
                # An unprovable value matters where the word also holds a folder step or starts at HOME; a bare
                # variable or a file-name pattern such as "log-$ts.txt" warns, as main admits it.
                structure = re.search(r'/|^~', re.sub(r'\$\{?[A-Za-z_]\w*\}?', '', expanded.strip('"')))
                for name in re.findall(r'\$\{?([A-Za-z_]\w*)', expanded):
                    use = re.search(rf'\$\{{?{name}\b', custody_source)
                    # Claude Code sets the plugin folder names; a command that binds one makes it unknown.
                    trusted = name in {'HOME', 'CLAUDE_SKILL_DIR', 'CLAUDE_PLUGIN_ROOT', 'CLAUDE_PROJECT_DIR'} and not (
                        other_binding(name) or re.search(rf'(?:^|[;&|\s(]){name}\+?=', custody_source))
                    if (trusted or name in loop_names or name in numeric_names or name in git_bound
                            or name == 'PWD' or name == 'OLDPWD' and moves
                            or literal_value(name, use.start() if use else 0)):
                        continue
                    value = None if name in shell_managed else os.environ.get(name)
                    # A value with no expansion that the scan still could not prove, such as split quotes, a second
                    # assignment or a prefix assignment, may spell a store path; so may printf -v.
                    literal_binding = re.search(rf'(?:^|[;&|\s(\'"]){name}\+?=(?:"[^"$`]*"|\'[^\']*\'|[^\s;&|()$`\'"])*'
                                                r'(?=[\s;&|()]|$)', custody_source)
                    unproven = (printf_unknown or name in printf_names or literal_binding
                                or re.search(rf'\$\{{{name}:?=', custody_source))
                    if (structure and unproven
                            or value is not None and receipt_path(value, ancestors=True, stores=receipt_paths | grant_paths)):
                        return 'hard'
                    # A name the command never binds and the environment lacks is empty, as main treats it.
                    if unproven or other_binding(name) or re.search(rf'(?:^|[;&|\s(]){name}\+?=', custody_source):
                        unknown = 'soft'
                return unknown

            # A git, pager, editor or askpass variable can make a later program run a command, so only listed
            # values pass, set inline or through export, declare, typeset, readonly, local or env.
            advisory = False
            for name, value in re.findall(r'(?:^|[;&|\s(])(?:(?:export|declare|typeset|readonly|local|env)'
                                          r'(?:[ \t]+-\w+)*[ \t]+[\'"]?)?((?:GIT_\w+|PAGER|EDITOR|VISUAL|SSH_ASKPASS|LESSOPEN|LESSCLOSE))'
                                          r'\+?=("[^"]*"|\'[^\']*\'|[^\s;&|()]*)', custody_source):
                if not re.fullmatch(SAFE_GIT_ENV, name + '=' + value.strip('"\'')):
                    advisory = 'soft'
            # Each `cd` or `pushd` target joins the folders a relative word can resolve against.
            # A target the scan cannot read could be any folder, so it is refused.
            base = data.get('cwd') or os.getcwd()
            top_word = r'"?\$\(git rev-parse --show-toplevel\)(/[^\s;&|()"\'$`*?\[{\\]*)?"?'
            changes = list(re.finditer(r'(?:^|[;&|(\s])(?:cd|pushd)(?:[ \t]+(?:-[PLe@]+[ \t]+)*(?:--[ \t]+)?'
                                       rf'({top_word}|"[^"$`\\]*"|\'[^\']*\'|[^\s;&|()]+))?(?=[\s;&|()]|$)',
                                       custody_source))
            # CDPATH, or zsh's lowercase cdpath, makes a relative target name a folder the scan cannot know.
            if changes and re.search(r'\bcdpath\b', custody_source, re.I):
                advisory, changes = 'soft', []
            for match in changes:
                target = match[1]
                variable = re.fullmatch(r'"?\$\{?([A-Za-z_]\w*)\}?"?', target or '')
                if variable:
                    target = literal_value(variable[1], match.start())
                    if target is None:
                        advisory = 'soft'
                        continue
                top = re.fullmatch(top_word, target or '')
                if top:
                    # The scan asks git for the repository top folder the command will reach.
                    try:
                        found = subprocess.run(['git', '-C', base, 'rev-parse', '--show-toplevel'], text=True,
                                               capture_output=True, timeout=5, check=True).stdout.strip()
                    except (OSError, subprocess.SubprocessError):
                        found = ''
                    if not found:
                        advisory = 'soft'
                        continue
                    target = found + (top[1] or '')
                elif target and re.fullmatch(r'"[^"$`\\]*"|\'[^\']*\'', target):
                    target = target[1:-1]
                if target is None:
                    target = str(Path.home())
                elif re.search(r'[$`*?\[{\\\'"]', target) or target.startswith('-'):
                    advisory = 'soft'
                    continue
                relative = not target.startswith(('/', '~'))
                # With CDPATH set, a relative target has no single folder.
                if relative and os.environ.get('CDPATH'):
                    advisory = 'soft'
                    continue
                base = os.path.join(base, os.path.expanduser(target))
                cd_bases.append(base)
                cd_bases.append(os.path.join(data.get('cwd') or os.getcwd(), os.path.expanduser(target)))

            def unread():
                # Unreadable text proceeds only when it names no hook and holds no expansion or hidden program.
                # A directory change, glob, path or interpreter could still reach a store or the hook.
                if mentions_hook:
                    return 'hard'
                return (unresolved_denial if obfuscated_shell(custody_source)
                        or re.search(r'[$`*?\[/~]|(?:^|[;&|(\s{])(?:cd|pushd|popd|\.\.?)(?=[\s;&|()]|$)'
                                     r'|(?:^|\s)-\w*[rRd]|--(?:r|d|files)', custody_source)
                        or any(base_folder in [*Path(path).parents]
                               for base_folder in [Path(data.get('cwd') or os.getcwd())]
                               for path in receipt_paths | grant_paths)
                        or any(interpreter_name(word) or word in SHELL_INTERPRETERS | {'uv', 'uvx'}
                               for word in re.findall(r'[\w.+-]+', custody_source)) else 'soft')

            # 'hard' and 'unresolved' both deny. Keep literal-form guidance for a scan that cannot resolve the command.
            # 'soft' proceeds with an advisory warning.
            pending, seen, verdict = [custody_source], set(), advisory
            # `$(<file)` reads a file with no program word, so an unresolved file there is unknown text.
            if re.search(r'\$\(\s*<\s*["\']?[^\s)]*[$`]', custody_source):
                verdict = 'soft'
            module_word = hook_glob = writes = False
            try:
                while pending:
                    source = pending.pop()
                    if source in seen:
                        continue
                    seen.add(source)
                    text = shell_without_heredoc_bodies(source, require_complete=True)
                    tokens = shell_raw_words(text, require_complete=True)
                    if nested_work_exceeded(tokens, seen):
                        return unread()
                    literal_array = re.fullmatch(
                        r'[a-z][a-z0-9_]*=\(\[[0-9]+\]=[A-Za-z0-9_]+(?:[ \t]+\[[0-9]+\]=[A-Za-z0-9_]+)*\)[ \t\n]*',
                        text)
                    positions = set() if literal_array else shell_command_positions(tokens)
                    # A quoted or escaped directory change, or zsh's two-word `cd old new`, moves to a folder
                    # the scan does not follow.
                    plain = list(shell_without_redirections(tokens))
                    for index, (raw_word, word, word_start, _) in enumerate(plain):
                        if word in {'cd', 'pushd', 'popd'} and raw_word != word and word_start in positions:
                            verdict = 'soft'
                        if word in {'cd', 'pushd'} and word_start in positions:
                            operands = []
                            for after_raw, after, _, _ in plain[index + 1:]:
                                if after_raw in {';', '&', '|', '(', ')', '`', '\n', '&&', '||'}:
                                    break
                                if not re.fullmatch(r'-[PLe@]+|--', after):
                                    operands.append(after)
                            if len(operands) > 1:
                                verdict = 'soft'
                    executable = list(shell_without_redirections(tokens))
                    commands = {os.path.basename(word) for _, word, start, _ in executable if start in positions}
                    modifies_paths = (any(raw_word == '>' for raw_word, _, _, _ in tokens)
                                      or any(os.path.basename(word) not in read_only
                                             and not (os.path.basename(word) == 'gh' and index + 1 < len(executable)
                                                      and executable[index + 1][1] == 'api')
                                             for index, (_, word, start, _) in enumerate(executable) if start in positions)
                                      or any(word.partition('=')[0] in program_options.get(command, ())
                                             for command in commands for _, word, _, _ in tokens))
                    writes = writes or modifies_paths
                    changes_dir = re.search(r'(?:^|[;&|(\s])(?:cd|pushd)(?=\s|$)', text) is not None
                    # An attached slash is field data only for a literal print stage with no other awk operands.
                    plain_search = ('-F/' in text and source == text == raw
                                    and commands <= {'ls', 'grep', 'awk', 'sort', 'tail'}
                                    and not re.search(r'[$`\\<()#]', outside_single_quotes(text))
                                    and not any(SHELL_ASSIGNMENT.match(raw_word) or start in positions and raw_word != word
                                                for raw_word, word, start, _ in tokens))
                    data_segment, listing, recursive, opaque, reader, segment = [], [], [], [], [], []
                    git_values, file_values, slash_separators = set(), set(), set()
                    for token in [*tokens, ('\n', '\n', 0, 0)]:
                        if token[0] in {';', '&', '|', '(', ')', '`', '\n'}:
                            data_segment += [reads_only(segment, token[0])] * len(segment) + [False]
                            first, wrapped = '', False
                            for _, word, _, _ in shell_without_redirections(segment):
                                if SHELL_ASSIGNMENT.match(word) or word in SHELL_COMMAND_PREFIXES:
                                    continue
                                if os.path.basename(word) in COMMAND_WRAPPERS:
                                    wrapped = True
                                elif not (wrapped and re.match(r'-|\d+(?:\.\d+)?[smhd]?$', word)):
                                    first = word
                                    break
                            name = os.path.basename(first)
                            if (plain_search and len(segment) == 3 and segment[0][0] == 'awk'
                                    and segment[0][2] in positions and segment[1][0] == '-F/'
                                    and re.fullmatch(r'''\x27\{[ \t]*print[ \t]+\$(?:[0-9]+|NF)(?:"[/ :]+"\$(?:[0-9]+|NF))*[ \t]*\}\x27''',
                                                     segment[2][0])):
                                slash_separators.add(segment[1][2])
                            # A recursive reader or copier enters every folder below an operand. A table program
                            # recurses with any short flag letter or long option prefix it names.
                            letters, prefixes = RECURSION_FLAGS.get(name, ('', ''))
                            flags = r'-\w*[rR]\w*|--recursive|--dereference-recursive' + (
                                r'|-\w*a\w*|--archive' if name in {'cp', 'rsync', 'scp'} else '')
                            enters = (name in {'rg', 'tar', 'zip', '7z', 'rsync', 'tree', 'ag', 'ack', 'ugrep', 'fd'}
                                      or name == 'find' and any(word in find_actions for _, word, _, _ in segment)
                                      or name != 'find' and any(re.fullmatch(flags, word)
                                             or (letters and re.match(rf'-[^-]*[{letters}]', word))
                                             or (prefixes and re.match(rf'--[{prefixes}]', word))
                                             for _, word, _, _ in segment))
                            recursive += [bool(enters)] * len(segment) + [False]
                            # Any program outside both tables could enter a folder it is given.
                            # Git reads its working tree, so only a remote listing leaves a parent operand unread.
                            sub, value_next, started, values = None, False, False, set()
                            for _, word, word_start, _ in segment if name == 'git' else ():
                                if not started:
                                    started = word == first
                                elif value_next:
                                    values.add(word_start)
                                    value_next = False
                                elif word in ('-C', '-c', '--git-dir', '--work-tree', '--namespace'):
                                    value_next = True
                                elif word.startswith(('--git-dir=', '--work-tree=')):
                                    values.add(word_start)
                                elif not word.startswith('-'):
                                    sub = sub or word
                            # These subcommands show names, refs or committed history; any other one, or an
                            # upload-pack program, can read file text below a parent folder of a store.
                            # A configuration value can make git run a program under any subcommand.
                            configs = [word[2:] if word.startswith('-c') and word != '-c' else word
                                       for (_, before, _, _), (_, word, _, _) in zip([(None, '', 0, 0), *segment], segment)
                                       if before == '-c' or word.startswith('-c') and word != '-c']
                            git_opaque = name == 'git' and (any(
                                word.startswith('--config-env') or re.match(r'GIT_CONFIG', word)
                                and not re.fullmatch(r'GIT_CONFIG_NOSYSTEM=\w*|GIT_CONFIG_(?:GLOBAL|SYSTEM)=/dev/null', word)
                                for _, word, _, _ in segment)
                                or not all(re.fullmatch(SAFE_GIT_CONFIG, config, re.I) for config in configs)
                                or sub not in {
                                'status', 'rev-parse', 'branch', 'log', 'switch', 'ls-remote', 'describe',
                                'merge-base', 'show-ref', 'remote', 'fetch', 'push'} or any(
                                word.startswith(('--upload-pack', '--receive-pack', '--output'))
                                or sub == 'ls-remote' and word.startswith('-u') for _, word, _, _ in segment))
                            # An unknown folder for a reading subcommand could be a parent of a store.
                            git_values |= values if git_opaque else set()
                            opaque += [bool(first) and (git_opaque or name not in NON_RECURSIVE | {'du', 'find'}
                                                        and name not in RECURSION_FLAGS or enters)] * len(segment) + [False]
                            # A file list read from a file or input names files the scan cannot see.
                            if any(word.startswith(('--files0-from', '--files-from'))
                                   or name == 'tar' and re.match(r'-[^-]*T', word) for _, word, _, _ in segment):
                                verdict = 'soft'
                            # A run-time operand could name a store. Only a program that reads no named file may
                            # take one anywhere. git takes one as a message, as a bare ref of a ref subcommand, or
                            # as the folder of a names-only subcommand; gh as a listed option value or the api
                            # endpoint; curl as a listed option value with a literal start, or an https URL.
                            value_ok, positional, gh_sub = set(), 0, None
                            git_refs = (not git_opaque or sub in GIT_REF_SUBCOMMANDS) and not any(
                                word.startswith('--no-index') for _, word, _, _ in segment)
                            for (_, before, _, _), (raw_word, word, word_start, _) in zip(segment, segment[1:]):
                                option = word.split('=', 1)[0] if word.startswith('--') and '=' in word else before
                                value = raw_word.split('=', 1)[1] if word.startswith('--') and '=' in word else raw_word
                                literal_start = re.match(r'["\']?([^$`"\']*)', value)[1]
                                bare = not word.startswith('-') and (not before.startswith('-') or '=' in before
                                                                     or before in GIT_NO_VALUE_FLAGS)
                                if name == 'git' and (option in {'-m', '--message'} or bare and git_refs
                                                      or not git_opaque and option in {'-C', '--git-dir', '--work-tree'}):
                                    value_ok.add(word_start)
                                elif name == 'gh':
                                    if bare and gh_sub == 'api' and positional == 0 or bare and gh_sub in GH_NAME_GROUPS:
                                        value_ok.add(word_start)
                                    if option in GH_RUNTIME_OPTIONS:
                                        value_ok.add(word_start)
                                    if option in {'-F', '--field', '--input'}:
                                        file_values.add(word_start)
                                    if bare:
                                        positional += 1 if gh_sub else 0
                                        gh_sub = gh_sub or word
                                elif name == 'curl' and (
                                        option in CURL_RUNTIME_OPTIONS and literal_start and not literal_start.startswith('@')
                                        or bare and re.fullmatch(r'https?://[^/\s]+(?:/.*)?', literal_start or '-')):
                                    value_ok.add(word_start)
                            runtime_safe = name in RUNTIME_SAFE
                            seen_program = False
                            for _, word, word_start, _ in segment:
                                seen_program = seen_program or bool(first) and word == first
                                reader.append(seen_program and not runtime_safe and word_start not in value_ok)
                            reader.append(False)
                            # Listing or testing a parent folder of a store reads no store file.
                            listing += [name in {'ls', 'stat', 'test', '['} and not enters
                                        and not any(raw_word == '>' for raw_word, _, _, _ in segment)] * len(segment) + [False]
                            segment = []
                        else:
                            segment.append(token)
                    account_words = own_account_call(data, raw) if source == raw else False
                    # A program word the scan cannot read, or one with a glob, could name the hook or gh.
                    if not account_words and any((unresolved_program(raw_word, word)
                                                  or re.search(r'[*?]|[^\[]\[', word))
                                                 for raw_word, word, start, _ in executable if start in positions):
                        return 'hard'
                    if any(start in positions and (hook_name.search(os.path.basename(normalized(word)))
                                                   or installed_hook in resolved(word))
                           for _, word, start, _ in executable):
                        return 'hard'
                    evidence_index = len(tokens) - 1 if account_words and account_words[2] != 'account-auto' else -1
                    name_source = source[:tokens[evidence_index][2]] if evidence_index >= 0 else source
                    plain_source = source == text and (plain_hook_source_command(source, tokens)
                                                       or source == custody_source and literal_read)
                    if not plain_source:
                        # An inert quoted-delimiter script cannot run a process or import a module; its names are file text.
                        name_text = python_heredoc_shell(cat_heredoc_data(name_source), inert_only=True)
                        # Only a pure literal text search keeps a hook name as data.
                        if ((hook_name.search(normalized(name_text)) or module_reference.search(name_text))
                                and not literal_search_shell(source) and not text_search_only(source)):
                            return 'hard'
                        names = executable if evidence_index < 0 else executable[:evidence_index]
                        for index, (name_raw, name, _, _) in enumerate(names):
                            interpreter = interpreter_name(name)
                            base = os.path.basename(name)
                            if not interpreter and base not in SHELL_INTERPRETERS | {'uv', 'uvx'}:
                                continue
                            if grep_data_token(names, index):
                                continue
                            if index and names[index - 1][0] in {'-name', '-iname', '-path', '-ipath'}:
                                start = index - 1
                                while start and names[start - 1][0] not in {';', '&', '|', '`', '\n'}:
                                    start -= 1
                                if (names[start][0] == 'find'
                                        and re.fullmatch("'[^']*'", names[index][0])
                                        and not any(token[1] in find_actions for token in names[start:index])):
                                    continue
                            arguments = names[index + 1:]
                            if interpreter in {'node', 'nodejs'} and arguments and arguments[0][0] == '--test':
                                # Admit one literal test file, without Node discovery or shell expansion.
                                if (len(arguments) < 2
                                        or not re.fullmatch(r'(?!-)[A-Za-z0-9_./-]+\.[cm]?js', arguments[1][0])
                                        or (len(arguments) > 2 and arguments[2][0] not in {';', '&', '|', ')', '\n'})):
                                    return 'hard'
                                continue
                            if node_tool and source == raw and index == 0 and name_raw == 'node':
                                kind, operand, offset = 'script', 1, 0
                            else:
                                kind, operand, offset = program_operand(base, interpreter, [token[1] for token in arguments])
                            if kind == 'unknown':
                                return 'hard'
                            if operand >= len(arguments):
                                continue
                            arg_raw, arg, _, _ = arguments[operand]
                            if kind == 'm' and re.fullmatch(module_name, arg[offset:]):
                                return 'hard'
                            if (kind == 'script' and (installed_hook in resolved(arg)
                                                      or hook_name.search(os.path.basename(normalized(arg)))
                                                      or expands_to_hook(arg_raw, arg)
                                                      or (any(char in arg for char in '*?[{')
                                                          and glob_prefix(arg, stores={hook_folder}))) or
                                    kind == 'c' and (hook_name.search(normalized(arg))
                                                     or module_reference.search(arg))):
                                return 'hard'
                            if kind == 'c' and base in SHELL_INTERPRETERS and re.fullmatch("'[^']*'", arg_raw):
                                continue
                            if account_words:
                                continue
                            # An expansion in a directory can change the script just as an expanded filename can.
                            if kind == 'script' and interpreter == 'python' and unresolved_shell_word(arg_raw):
                                ledger_reads = {'path', 'status', 'gaps'}
                                sub = arguments[operand + 1:operand + 2]
                                read_ledger = bool(sub and sub[0][0] in ledger_reads)
                                harness_ledger = '"${CLAUDE_PLUGIN_ROOT}/skills/ship/scripts/ledger.py"'
                                batched = False
                                if arg_raw == harness_ledger:
                                    root = os.environ.get('CLAUDE_PLUGIN_ROOT', '')
                                    if (not read_ledger or not re.fullmatch(
                                            r'[ \t]*python3[ \t]+' + re.escape(harness_ledger)
                                            + r'[ \t]+(?:path|status|gaps)[ \t]*\n?', raw)
                                            or not os.path.isabs(root)
                                            or Path(root).resolve() != hook.parent.parent):
                                        return 'hard'
                                    script = str(Path(root) / 'skills/ship/scripts/ledger.py')
                                    if not ledger_path(Path(script)):
                                        return 'hard'
                                elif arg_raw == '"${CLAUDE_SKILL_DIR}/scripts/thread_reply.py"':
                                    skill = Path(os.environ.get('CLAUDE_SKILL_DIR', ''))
                                    expected = hook.parent.parent / 'skills/babysit'
                                    if not skill.is_absolute() or skill.resolve() != expected:
                                        return 'hard'
                                    target = skill / 'scripts/thread_reply.py'
                                    if target.resolve() != expected / 'scripts/thread_reply.py' or not regular_file(target):
                                        return 'hard'
                                    safe_word = r'''(?:[A-Za-z0-9_./@+=-]+|'[A-Za-z0-9_./@+= -]+'|"[A-Za-z0-9_./@+= -]+")'''
                                    # A bare leading `=` can expand in zsh.
                                    page_cursor = r'''(?:(?!=)[A-Za-z0-9_./@+=-]+|'[A-Za-z0-9_./@+=: -]+'|"[A-Za-z0-9_./@+=: -]+")'''
                                    pr_thread = (r'[ \t]+https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*'
                                                 r'[ \t]+PRRT_[A-Za-z0-9_-]+')
                                    action = (r'(?:(?:read|resolve)' + pr_thread + r'|reply' + pr_thread + r'[ \t]+' + safe_word
                                              + r'|page[ \t]+[1-9][0-9]{0,9}(?:[ \t]+' + page_cursor + r')?)')
                                    if not re.fullmatch(r'[ \t]*python3[ \t]+' + re.escape(arg_raw)
                                                        + r'[ \t]+' + action + r'[ \t]*\n?', raw):
                                        return 'hard'
                                    script = str(target)
                                else:
                                    _, _, name_start, _ = names[index]
                                    _, _, arg_start, arg_end = arguments[operand]
                                    prefix = text[:name_start].removeprefix('set -eu\n')
                                    head = prefix + text[name_start:arg_end]
                                    expanded = literal_bindings_resolved(head, cwd_path)
                                    script_raw, script, _, _ = shell_raw_words(expanded)[-1]
                                    batched = expanded == head
                                    if batched:
                                        # The complete command can prove the binding through a `for` loop or beside
                                        # plain reads of other variables; text after the use counts there.
                                        # The interpreter is the word `python3`, and the script is one whole quoted
                                        # variable. The words between them stay literal, so no empty expansion can
                                        # move the script to a later word.
                                        if (names[index][0] != 'python3' or not re.fullmatch(
                                                r'"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})"', arg_raw)
                                                or any(unresolved_shell_word(raw) for raw, _, _, _ in arguments[:operand])):
                                            return unresolved_denial
                                        whole = shell_raw_words(literal_bindings_resolved(text, cwd_path, batch=True))
                                        if len(whole) != len(tokens):
                                            return unresolved_denial
                                        script_raw, script, _, _ = whole[[token[2] for token in tokens].index(arg_start)]
                                    if unresolved_shell_word(script_raw):
                                        return unresolved_denial
                                if (not script.startswith('/') or receipt_path(script, ancestors=True)
                                        or installed_hook in resolved(script)
                                        or hook_name.search(os.path.basename(normalized(script)))):
                                    return 'hard'
                                if ledger_path(Path(script)) and not read_ledger:
                                    deny(ACCOUNT_CUSTODY)
                                # Python runs `__main__.py` of a folder, and a copy of the receipt hook or of the
                                # ledger keeps its file name, so a batch script is another regular `.py` file.
                                if batched and (not script.endswith('.py') or not regular_file(script)
                                                or os.path.basename(script).casefold() in {'text_lint.py', 'ledger.py'}):
                                    return 'hard'
                            elif unresolved_program(arg_raw, arg, code=kind == 'c'):
                                return 'hard'
                    ticks = 0
                    for index, (raw_word, word, word_start, end) in enumerate(tokens):
                        # A file operand filled by a command substitution could name a store.
                        if raw_word == '`':
                            if not ticks % 2 and index and reader[index - 1]:
                                verdict = 'soft'
                            ticks += 1
                        elif (reader[index] and word_start not in positions and not grep_data_token(tokens, index)
                              or word_start in git_values):
                            unknown = run_time_word(raw_word)
                            # gh uploads a `-F name=@file` field, so any expansion there could name a store file.
                            if unknown == 'hard' or word_start in file_values and re.search(r'[$`]', raw_word):
                                return 'hard'
                            verdict = verdict or unknown
                        if index and tokens[index - 1][0] in {'>', '<'} and run_time_word(raw_word) == 'hard':
                            return 'hard'
                        paths = [word]
                        attached = word.partition('=')[2]
                        if attached:
                            paths.append(attached)
                        if word.startswith('-') and not word.startswith('--') and word_start not in slash_separators:
                            paths.extend(word[offset:] for offset in range(2, len(word)))
                        # The tokenizer separates an unquoted backtick from the preceding literal text.
                        backtick = '`' if index + 1 < len(tokens) and tokens[index + 1][:3] == ('`', '`', end) else ''
                        for path in [expanded for path in paths for expanded in expand_variables(path)]:
                            module_word = module_word or bool(re.fullmatch(rf'(?:-m)?{module_name}', normalized(path)))
                            path = re.sub(r'^\$(?:\{HOME\}|HOME(?=/|$))', lambda _: str(Path.home()), path)
                            globbed = any(char in path for char in '*?[')
                            # A glob reaches a store or the hook folder unless the segment only lists it. After cd,
                            # the glob's own folder is unknown, so a match at any depth of a store path counts.
                            # A resolved word inside any store reads it, whichever store it is.
                            if (receipt_path(path, stores=receipt_paths)
                                    or receipt_path(path, ancestors=not listing[index] or recursive[index],
                                             state_only=(not modifies_paths or data_segment[index])
                                             and not recursive[index], stores=grant_paths)
                                    or recursive[index] and receipt_path(path, ancestors=True, stores=receipt_paths)
                                    or opaque[index] and any(store.startswith(candidate.rstrip('/') + '/')
                                                             for candidate in resolved(path)
                                                             for store in receipt_paths | grant_paths)
                                    or globbed and glob_prefix(path, receipt_paths | grant_paths,
                                                               ancestors=not listing[index])
                                    or globbed and changes_dir and not listing[index]
                                    and glob_window(path, receipt_paths | grant_paths)
                                    or globbed and not listing[index] and glob_prefix(path, stores={hook_folder})
                                    or (modifies_paths and not literal_read and installed_hook in resolved(path))):
                                return 'hard'
                            hook_glob = hook_glob or globbed and glob_prefix(path, stores={hook_folder})
                            if ((globbed and glob_prefix(path, stores={hook_folder}))
                                    or (index != evidence_index and (
                                        # The module name matters only where an interpreter could import it.
                                        (not plain_source and re.fullmatch(rf'(?:-m)?{module_name}', path)
                                         and any(interpreter_name(command) or command in SHELL_INTERPRETERS | {'uv', 'uvx'}
                                                 for command in commands))
                                        or (raw_word != cache_operand
                                            and expands_to_hook(raw_word + backtick, path + backtick))))):
                                verdict = 'soft'
                    # Only a complete probe through managed executables supplies browser data.
                    browser_data = set()
                    if (not any(char.isspace() and char not in ' \t\n' for char in text)
                            and not shell_defines_function(tokens, positions)
                            and not any(word in {'alias', 'source', '.', 'eval', 'function'} and start in positions
                                        for _, word, start, _ in tokens)):
                        segment = []
                        for token in [*tokens, ('\n', '\n', 0, 0)]:
                            if token[0] not in {';', '&', '|', '(', ')', '`', '\n'} or (
                                    token[0] == '&' and segment and segment[-1][0] == '>'
                                    and segment[-1][3] == token[2]):
                                segment.append(token)
                                continue
                            raw_args = [word[0] for word in segment]
                            browser = '/usr/local/bin/agent-browser'
                            if (len(raw_args) >= 5 and segment[0][2] in positions
                                    and raw_args[0] == '/usr/bin/timeout'
                                    and re.fullmatch(r'[1-9][0-9]*', raw_args[1])
                                    and raw_args[2:5] == [browser, 'eval',
                                        '"JSON.stringify([...document.images].map(i=>i.naturalWidth))"']
                                    and (raw_args[5:] == [] or raw_args[5:] == ['2', '>', '&', '1']
                                         and all(a[3] == b[2] for a, b in zip(segment[5:], segment[6:])))
                                    and trusted_executable(browser) and trusted_executable(raw_args[0])):
                                browser_data.add(segment[3][2])
                            segment = []
                    # An unresolved word after a search pattern is search data; resolved nested code keeps its scan.
                    search_data = {token[2] for index, token in enumerate(tokens) if grep_data_token(tokens, index)}
                    pending.extend(token[1] for token in nested_shell_strings(tokens, text, data_starts=browser_data)
                                   if not (token[2] in search_data and unresolved_shell_word(token[1])))
            except (OSError, RuntimeError, ValueError):
                return unread()
            # Main denies the bare module name anywhere; an unresolved command keeps that denial.
            return 'hard' if verdict and (mentions_hook or module_word or hook_glob and writes) else verdict

        # Only the fixed grep phrase is data. Keep every operand in the custody scans.
        literal_refusal_search = re.fullmatch(
            r'[ \t]*grep[ \t]+-rl[ \t]+("Only the text_lint hook reads or writes refusal receipts")'
            rf'[ \t]+{CUSTODY_LITERAL_PATH}[ \t]+2>/dev/null[ \t]+\|[ \t]+head[ \t]*;'
            rf'[ \t]+sha256sum[ \t]+{CUSTODY_LITERAL_PATH}[ \t]*\n?', raw)
        code_source = path_command
        if literal_refusal_search:
            start, end = literal_refusal_search.span(1)
            code_source = raw[:start] + '""' + raw[end:]
        try:
            code_text = normalized(cat_heredoc_data(code_source))
        except Exception:
            code_text = command

        def ancestor_operand():
            # Listing or testing a parent folder of a store reads no store file; any other program may.
            for segment in re.split(r'[;&|()\n`]+|\$\(', path_command):
                found = [re.sub(r'^\$(?:\{(HOME|XDG_STATE_HOME)\}|(HOME|XDG_STATE_HOME)(?=/|$))',
                                lambda match: os.environ.get(match[1] or match[2], ''),
                                word.translate(str.maketrans('', '', "\"'\\")))
                         for word in segment.split()]
                found = [word for word in found if word and not SHELL_ASSIGNMENT.match(word)]
                if (found and os.path.basename(found[0]) not in {'ls', 'stat', 'test', '['}
                        and any(receipt_path(word, ancestors=True, state_only=True) for word in found)):
                    return True
            return False

        if receipt_text(path_command):
            deny(RECEIPT_CUSTODY + '\nRule: store-text.')
        if ('ledger.py' in search_account_command and 'account-auto' in search_account_command
                and not own_account_call(data, raw) and not plain_reader(raw)):
            # The first line stays the receipt message; the next line names what differs from the Stop command.
            deny(RECEIPT_CUSTODY + '\n' + account_auto_difference(data) + '\nRule: account-auto.')
        if (any(receipt_path(word) for word in words)
                or ancestor_operand()
                or any(glob_prefix(word) for word in words if any(char in word for char in '*?['))):
            deny(RECEIPT_CUSTODY + '\nRule: store-operand.')
        # A longer search word is inert in a single literal grep call. Keep its path under every custody check.
        grep_word = re.fullmatch(r"[ \t]*grep[ \t]+-n[ \t]+([A-Za-z0-9]+|'[A-Za-z0-9]+')[ \t]+"
                                 r"(?:~/)?(?!-)[A-Za-z0-9_./-]+[ \t]*\n?", raw)
        state_words = command
        if grep_word and grep_word[1].strip("'").casefold() != 'text':
            state_words = normalized(raw[:grep_word.start(1)] + raw[grep_word.end(1):])
        # An expansion, glob or directory change near the state root could reach a store.
        if (('.local/state' in command or 'xdg_state_home' in command)
                and (re.search(r'\b(?:cd|pushd)\b', command) or 'text' in state_words
                     or any(char in raw for char in '*?[]{}$`'))
                and not own_account_call(data, raw)):
            # A command keeps the receipt message when it names a store, the text_lint hook or the ledger, names
            # the ship state folder with no literal child folder, or changes directory to the state folder.
            names_store = re.search(r'text[-_]lint|account-grants|ledger\.py'
                                    r'|(?:\.local/state\}?|xdg_state_home\S*?)/ultraship(?!/?[\w.-])'
                                    r'|\b(?:cd|pushd)\s+\S*?(?:\.local/state|xdg_state_home)\}?(?:\s|$)', command)
            deny(RECEIPT_CUSTODY if names_store else STATE_FOLDER_CUSTODY)
        if (any(any(char in word for char in '*?[{$`')
                    and (re.search(r'\.local/(s(?:t|[*?\[{$]|$)|[*?\[{$]|$)', word.casefold())
                         or 'xdg_state' in word.casefold() or 'text-lint' in word.casefold())
                    for word in raw_words)
                # A plain reader starts no program, and an inert note body is file text.
                or ('text_lint' in code_text and not plain_reader(raw)
                    and (re.search(r'text_lint(\.py)?\s+hook\b', code_text) or any(token in code_text for token in
                         ('import', 'run_path', 'import_module', '__import__', 'spec_from_file_location', 'exec('))))
                or receipt_path(data.get('cwd') or os.getcwd(), ancestors=True, state_only=True)):
            deny(RECEIPT_CUSTODY)
        if (('account' in account_command or 'correct-binding' in account_command)
                and not own_account_call(data, raw)
                and ('claude_code_session_id' in account_command or names_ledger())):
            deny(ACCOUNT_CUSTODY)
        # An unresolved PATH entry names no store; the call proceeds with an advisory warning.
        if re.search(r'(?:^|[\s;&|(])PATH=\S*\$\{?(?!(?:HOME|PATH)\b)\w', raw):
            warn('S2', CUSTODY_ADVISORY)
        return grant_access()


def canonical_row_path(value):
    if (not isinstance(value, str) or not value.startswith('/')
            or re.search(r'\A[\s\N{ZERO WIDTH NO-BREAK SPACE}]|[\s\N{ZERO WIDTH NO-BREAK SPACE}]\Z', value)
            or unicodedata.normalize('NFC', value) != value):
        return False
    parts = value[1:].split('/') if value != '/' else []
    return not {'', '.', '..'} & set(parts) and os.path.realpath(value) == value


def protected_row_path(value):
    return canonical_row_path(value) and bool(re.search(PROTECTED_ROW, value, re.I))


def link_free_path(value):
    """Check each part with lstat, because a non-strict realpath returns a symlink loop unchanged."""
    parts = value.split('/')[1:]
    for count in range(1, len(parts) + 1):
        try:
            if stat.S_ISLNK(os.lstat('/' + '/'.join(parts[:count])).st_mode):
                return False
        except FileNotFoundError:
            return count == len(parts)  # only the final part may be missing
        except OSError:
            return False
    return True


def regular_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def trusted_executable(name):
    """Check the executable and every directory that can replace it."""
    path = Path(name)
    if not path.is_absolute() or '..' in path.parts:
        return False
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111:
            return False
        for entry in (path, *path.parents):
            info = entry.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                return False
            if entry != path and not stat.S_ISDIR(info.st_mode):
                return False
        return True
    except OSError:
        return False


def unique_review_record_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError('duplicate reviewer admission field')
    return record


def valid_review_metadata(entries, row_files):
    if not isinstance(entries, list) or not isinstance(row_files, list):
        return False
    fields = {'source', 'source_sha256', 'receipt', 'receipt_sha256', 'producer'}
    content_paths = {path.casefold() for path in row_files if isinstance(path, str)}
    sources, receipts = set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != fields:
            return False
        for field in ('source', 'receipt'):
            path = entry[field]
            if (not isinstance(path, str) or re.search(r'[\x00-\x1f\x7f\ud800-\udfff\\]', path)
                    or not canonical_row_path(path) or not link_free_path(path)):
                return False
        for field in ('source_sha256', 'receipt_sha256'):
            digest = entry[field]
            if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
                return False
        producer = entry['producer']
        if not isinstance(producer, str) or not producer.strip() or re.search(r'[\x00-\x1f\x7f]', producer):
            return False
        source, receipt = entry['source'].casefold(), entry['receipt'].casefold()
        if (source in sources or source in content_paths or re.search(PROTECTED_ROW, receipt)
                or not regular_file(entry['receipt'])):
            return False
        sources.add(source)
        receipts.add(receipt)
    return not sources.intersection(receipts)


def row_record(data, folder, workspace_fallback=False):
    """Read the driver's bounded, private admission record for this agent."""
    agent_id = data.get('agent_id')
    if not isinstance(agent_id, str) or not agent_id:
        return None, 'No admission record can match because the hook payload has no agent_id.'
    record = STATE / folder / (re.sub(r'[^\w.-]', '_', agent_id) + '.json')
    workspace_record = False
    missing_hint = ''
    if workspace_fallback and not os.path.lexists(record):
        cwd = Path(os.path.realpath(data.get('cwd') or os.getcwd()))
        for workspace in (cwd, *cwd.parents):
            if (workspace / '.scratch').is_dir():
                candidate = workspace / '.scratch/ultraship' / folder / record.name
                if os.path.lexists(candidate):
                    record, workspace_record = candidate, True
                else:
                    missing_hint = f' The admission record can also live at {candidate}.'
                break
        else:
            missing_hint = " A workspace record needs a `.scratch` folder at or above the reviewer's working directory."
    unmet = f'Admission record {record} must exist and meet this condition: '
    if workspace_record:
        try:
            if (os.path.realpath(record.parent) != os.path.abspath(record.parent)
                    or os.stat(record.parent).st_uid != os.getuid()):
                return None, unmet + 'the record parent has no symlink components and belongs to your UID.'
        except OSError:
            return None, unmet + 'the record parent must exist and belong to your UID.'
    try:
        # O_NONBLOCK keeps a named pipe from hanging the hook.
        descriptor = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None, unmet + 'the record is missing or is a link.' + missing_hint
    with os.fdopen(descriptor, 'rb') as handle:
        status = os.fstat(descriptor)
        if (not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid()
                or status.st_mode & 0o022 or status.st_size > 65536):
            return None, unmet + 'it is a regular file that you own, not group or world writable, at most 64 KiB.'
        try:
            pairs = unique_review_record_fields if folder == 'row-review' else None
            fields = json.loads(handle.read(65537), object_pairs_hook=pairs)
        except Exception:
            fields = None
    if not isinstance(fields, dict):
        return None, unmet + 'it is a JSON object.'
    if not isinstance(fields.get('pr'), str) or not ROW_REVIEW_PR.fullmatch(fields['pr']):
        return None, unmet + '`pr` is a GitHub pull request URL.'
    if fields.get('agent_id') != agent_id:
        return None, unmet + '`agent_id` equals your agent ID.'
    expires = fields.get('expires_at')
    try:
        if not isinstance(expires, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', expires, re.ASCII):
            raise ValueError(expires)
        deadline = calendar.timegm(time.strptime(expires, '%Y-%m-%dT%H:%M:%SZ'))
    except ValueError:
        return None, unmet + '`expires_at` is a UTC time `YYYY-MM-DDTHH:MM:SSZ`.'
    now = time.time()
    if not now < deadline <= now + ROW_REVIEW_MAX_AHEAD:
        return None, unmet + '`expires_at` is later than now and at most 4 hours ahead.'
    if (folder == 'row-review' and 'metadata_only' in fields
            and not valid_review_metadata(fields['metadata_only'], fields.get('row_files'))):
        return None, unmet + '`metadata_only` entries are valid and separate from `row_files`.'
    return fields, unmet


def row_reanchor_gate(data, command):
    tool = str(Path(__file__).resolve().parents[1] / 'skills/ship/scripts/row_reanchor.py')
    form = ('python3 -I ' + tool
            + ' --row-file <abs> --row-id <id> --subject <rel> --base <ref> --head <ref> [--restoration <commit>]'
            + ' [--pairs <abs> --pairs-sha256 <hex>] [--receipt-dir <abs>]')
    reason = 'Row re-anchor gate requires exactly `' + form + '` and a matching driver-written row-reanchor admission record. '
    word = r'[A-Za-z0-9_./:@+,-]+'
    # A restoration commit never starts with `-`, so an option name cannot stand in for it.
    match = re.fullmatch(r'python3 -I (' + word + r') --row-file (' + word + r') --row-id (' + word
                         + r') --subject (' + word + r') --base (' + word + r') --head (' + word
                         + r')(?: --restoration (?!-)' + word + r')?(?: --pairs (' + word
                         + r') --pairs-sha256 ([0-9a-f]{64}))?(?: --receipt-dir (' + word + r'))?', command)
    if not role(data, 'writer') or not match or match[1] != tool:
        deny(reason)
    fields, unmet = row_record(data, 'row-reanchor')
    if fields is None:
        deny(reason + unmet)
    target = fields.get('row_file')
    if not protected_row_path(target) or target != match[2] or fields.get('row_id') != match[3]:
        deny(reason + unmet + '`row_file` and `row_id` match the canonical protected path and row ID.')
    if not regular_file(target) or match[4].startswith('/') or '..' in match[4].split('/'):
        deny(reason + unmet + 'the row file is regular and the subject is repository-relative.')
    pairs, receipt = match[7], match[9]
    if (('pairs' in fields) != (pairs is not None) or fields.get('pairs') != pairs
            or ('pairs_sha256' in fields) != (pairs is not None) or fields.get('pairs_sha256') != match[8]):
        deny(reason + unmet + "`pairs` and `pairs_sha256` equal the command's pair file and SHA-256, "
             'and are absent when the command has none.')
    if ('receipt_dir' in fields) != (receipt is not None) or fields.get('receipt_dir') != receipt:
        deny(reason + unmet + "`receipt_dir` equals the command's receipt directory, "
             'and is absent when the command has none.')
    # The driver names these paths; these folders stay closed even to a path the driver names.
    for name, path in (('pair file', pairs), ('receipt directory', receipt)):
        if path is not None and (
                not canonical_row_path(path) or not link_free_path(path)
                or re.search(PROTECTED_ROW, path, re.I)
                or any((path + '/').casefold().startswith(folder.casefold().rstrip('/') + '/')
                       for folder in (os.path.dirname(target), os.path.realpath(STATE)))):
            deny(reason + f"The {name} is a canonical absolute path outside the row file's folder, "
                 'every protected row path and the ship state folder.')


def writer_row_merge_denial(command, cwd):
    """Check Git metadata for a whole-file resolution without exposing row text."""
    # shortcut: the trigger sees literal paths in shell text; upgrade to argv enforcement for computed paths.
    trigger = writer_trigger_text(command.replace('\\\n', ''))
    if not re.search(PROTECTED_ROW, trigger, re.I) or not re.search(
            r'(?:^|[;&|(`\s])(?:[\w./-]+/)?git(?:-|[ \t]+(?:-[^\s;&|]+[ \t]+'
            r'(?:[^-\s;&|][^\s;&|]*[ \t]+)?)*)(?:checkout|rm)\b', trigger):
        return None
    reason = ('Protected rows checkout or removal requires the in-progress origin/main merge route. '
              'Use one literal `git checkout <source> -- <path>` or `git rm -- <path>` from the repository root. '
              'You may use `git -C <absolute-root>` in either form. Report the blocked scope to your driver.')
    match = re.fullmatch(
        r'git(?: -C (/[A-Za-z0-9_./-]+))? (?:checkout (origin/main|[0-9a-f]{40}|[0-9a-f]{64}) -- |rm (?:-- )?)'
        r'((?!-)[A-Za-z0-9_./-]+)', command.strip(' \t\n'))
    if not match:
        return reason
    folder, source, path = match.groups()
    cwd = folder or os.path.realpath(cwd or os.getcwd())
    target = os.path.join(cwd, path)
    if (path.startswith('/') or not re.search(PROTECTED_ROW, path, re.I) or not protected_row_path(target)
            or not link_free_path(target) or os.path.lexists(target) and not regular_file(target)):
        return reason

    def git(*args):
        return subprocess.run(['git', '--no-replace-objects', '--literal-pathspecs', '-c', 'core.fsmonitor=false',
                               *args], cwd=cwd, text=True, capture_output=True, timeout=5, check=True).stdout

    def tree_entry(ref):
        return git('ls-tree', '-z', ref, '--', path)

    def file_blob(entry):
        match = re.fullmatch(r'100(?:644|755) blob ([0-9a-f]{40}|[0-9a-f]{64})\t' + re.escape(path) + '\x00', entry)
        return match[1] if match else None

    try:
        if (git('rev-parse', '--show-toplevel').rstrip('\n') != cwd
                or git('symbolic-ref', 'HEAD').strip() == 'refs/heads/main'
                or git('rev-parse', '--symbolic-full-name', 'origin/main').strip() != 'refs/remotes/origin/main'):
            return reason
        if git('for-each-ref', '--count=1', '--format=%(refname)', 'refs/replace'):
            return 'Protected row merge resolution refuses Git replacement refs. Report the blocked scope to your driver.'
        main = git('rev-parse', '--verify', 'refs/remotes/origin/main^{commit}').strip()
        merge_head = git('rev-parse', '--path-format=absolute', '--git-path', 'MERGE_HEAD').rstrip('\n')
        if not regular_file(merge_head):
            return reason
        with open(merge_head, 'rb') as handle:
            if handle.read(66) != (main + '\n').encode():
                return 'MERGE_HEAD differs from origin/main or does not name a single commit. Stop and report the conflict to your driver.'
        base = git('merge-base', 'HEAD', main).strip()
        if source is None:
            if not tree_entry(main) and not tree_entry(base) and file_blob(tree_entry('HEAD')):
                deleted = git('diff', '--cached', '--no-renames', '--no-ext-diff', '--no-textconv',
                              '--diff-filter=D', '--name-only', '-z', '--ignore-submodules=none', main, '--')
                if any(re.search(PROTECTED_ROW, path, re.I) for path in deleted.split('\x00')):
                    return 'The index omits a protected path from origin/main. Stop and report the conflict to your driver.'
                return None
        elif source in ('origin/main', base):
            main_blob = file_blob(tree_entry(main))
            if (main_blob and (source == 'origin/main' or file_blob(tree_entry(base)) == main_blob)
                    and git('ls-files', '-u', '-z', '--', path)):
                return None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return reason


def pre_output(data):
    """Run the checks and return the hook output; a refusal exits inside the checks."""
    WARNINGS.clear()
    UPDATED_INPUT.clear()
    checks(data)
    output = {'hookEventName': 'PreToolUse'}
    if UPDATED_INPUT:
        output.update(permissionDecision='allow',
                      updatedInput={**(data.get('tool_input') or {}), **UPDATED_INPUT})
    if WARNINGS:
        output['additionalContext'] = ' '.join(WARNINGS)
    return output if len(output) > 1 else None


def pre(data):
    output = pre_output(data)
    if output:
        print(json.dumps({'hookSpecificOutput': output}))


def checks(data):
    tool, tin = data.get('tool_name', ''), data.get('tool_input') or {}
    try:
        grant_custody_denied = receipt_custody(data)
    except Exception:
        traceback.print_exc()
        if tool != 'Bash' or not custody_read_after_error(data):
            deny(RECEIPT_CUSTODY_FAILED)
        grant_custody_denied = False
        warn('S2', PRE_READ_WARNING)
    if tool in ('Agent', 'Task') and str(tin.get('subagent_type', '')).startswith('ship:') and tin.get('model'):
        deny('ship agents pin their own model. Remove the `model` field and call the scoped agent '
             'or the next agent in its fallback chain.')
    agent_type = data.get('agent_type') or ''
    if agent_type and not re.match(r'^(ship:)?driver(--|$)', agent_type):
        if tool in ('Edit', 'Write', 'NotebookEdit'):
            written = tin.get('file_path') or tin.get('notebook_path')
            if isinstance(written, str) and written:
                written = os.path.join(data.get('cwd') or os.getcwd(), os.path.expanduser(written))
                for folder in ROW_RECORD_FOLDERS:
                    records = os.path.realpath(STATE / folder).casefold()
                    for path in (os.path.abspath(written).casefold(), os.path.realpath(written).casefold()):
                        if (path == records or path.startswith(records + '/')
                                or re.search(r'/\.scratch/ultraship/' + folder + r'(?:/|$)', path)):
                            deny('Only the driver and the main session write ' + folder + ' admission records. '
                                 'Report the blocked scope to the driver.')
        # shortcut: Bash matches state and workspace paths as text, so a path built from pieces slips past it.
        # Upgrade path: record folders that non-driver agents cannot reach.
        if tool == 'Bash':
            folded_command = str(tin.get('command', '')).casefold()
            for folder in ROW_RECORD_FOLDERS:
                if 'ultraship/' + folder in folded_command:
                    deny('Only the driver and the main session touch ' + folder + ' admission records (custody rule). '
                         'Report the blocked scope to the driver.')
    if tool == 'Bash':
        command = str(tin.get('command', ''))
        # shortcut: substitutions or variables can build option names; upgrade to driver-only record folders and a tool-side record check.
        trigger = command.translate(str.maketrans('', '', "'\"\\")).casefold()
        if '--row-file' in trigger or '--row-id' in trigger or 'row_reanchor' in trigger and '--row-' in trigger:
            row_reanchor_gate(data, command)
    if role(data, 'writer'):
        if tool in ('mcp__bettercoding__create_input', 'mcp__bettercoding__update_input',
                    'mcp__bettercoding__set_input_status'):
            deny('Writers return owner decision needs to the driver. Only the driver maintains Inputs.')
        if tool == 'Bash':
            publication_reason = ('Writers never push, run `/merge` or `gh pr merge`, deploy, publish, or release; '
                                  'commit grants permit local base-branch merges into their own lane branch. '
                                  'Return this step to your driver; the driver may run it.')
            classifier_reason = ('This operation is denied. Retry in another form when the refusal reason is fixed or the new form meets the rule below, '
                                 'or report the rule and blocked scope to your driver and ask for permission; '
                                 'the driver may grant it or run the step itself.')
            try:
                command = tin.get('command', '')
                if any(char.isspace() and char not in ' \t\n' for char in command):
                    deny(classifier_reason + ' Rule: line separator rule.')
                reason = process_heredoc_denial(command)
                if reason:
                    deny(classifier_reason + ' Rule: ' + reason + '.'
                         + (GIT_COMMIT_SHAPE if git_commit_step(command) else ''))
                # Publish words inside an inert heredoc are file text; every executable part keeps the scan.
                file_text_removed = python_heredoc_shell(cat_heredoc_data(command), inert_only=True)
                reason = git_push(command)
                if reason:
                    denial_reason = classifier_reason if reason == 'heredoc-then-run rule' else publication_reason
                    deny(denial_reason + ' Rule: ' + reason + '.')
                match = WRITER_BASH.search(file_text_removed)
                if match:
                    deny(publication_reason + ' Rule: WRITER_BASH ' + repr(match[2].strip()) + '.')
                reason = writer_gh_denial_main(file_text_removed)
                if reason:
                    deny(publication_reason + ' Rule: writer GitHub read-only rule: ' + reason)
                names_gh = re.search(r'\bgh\b', writer_trigger_text(file_text_removed))
                github_reason = writer_gh_denial(file_text_removed)
                if names_gh and github_reason:
                    deny(publication_reason + ' Rule: writer GitHub read-only rule: ' + github_reason)
                reason = process_heredoc_denial(command, readers=True)
                if reason:
                    deny(classifier_reason + ' Rule: ' + reason + '.'
                         + (GIT_COMMIT_SHAPE if git_commit_step(command) else ''))
                try:
                    list(shell_substitution_bodies(shell_without_heredoc_bodies(command)))
                except ValueError as error:
                    if str(error) == 'shell comment substitution':
                        deny(classifier_reason + ' Rule: inline interpreter code rule (comment).')
                    if str(error) == 'shell substitution boundary':
                        deny(classifier_reason + ' Rule: inline interpreter code rule (substitution boundary).')
                    raise
                reason = python_inline_denial(command)
                if reason:
                    deny(classifier_reason + ' Rule: ' + reason + '.')
                reason = inline_interpreter_denial(command, data.get('cwd'))
                if reason:
                    deny(classifier_reason + ' Rule: ' + reason + '.')
                try:
                    list(shell_substitution_bodies(shell_without_heredoc_bodies(command), arithmetic_quotes=True))
                except ValueError as error:
                    if str(error) == 'shell substitution boundary':
                        deny(classifier_reason + ' Rule: inline interpreter code rule (substitution boundary).')
                    raise
                reason = writer_git_file_denial(command, data.get('cwd'))
                if reason:
                    deny(publication_reason + ' Rule: ' + reason)
                reason = writer_row_merge_denial(command, data.get('cwd'))
                if reason:
                    deny(reason)
                if not names_gh and github_reason:
                    deny(publication_reason + ' Rule: writer GitHub read-only rule: ' + github_reason)
            except Exception:
                deny(classifier_reason + ' Rule: classifier exception.')
        target = tin.get('file_path') or tin.get('notebook_path') or ''
        if tool in ('Edit', 'Write', 'NotebookEdit') and writer_git_control_path(
                os.path.join(data.get('cwd') or os.getcwd(), os.path.expanduser(target))):
            deny('Writers do not edit Git configuration or hooks. Return this step to your driver. Rule: git control file write rule.')
        if tool in ('Edit', 'Write', 'NotebookEdit') and (
                HARNESS_PATH.search(target) or target.startswith(str(Path.home() / '.claude') + '/')):
            deny('Writers do not edit harness configuration.')
        if tool in ('Edit', 'Write', 'NotebookEdit'):
            gh_paths = [Path.home() / '.config/gh']
            if os.environ.get('GH_CONFIG_DIR'):
                gh_paths.append(Path(os.environ['GH_CONFIG_DIR']))
            if os.environ.get('XDG_CONFIG_HOME'):
                gh_paths.append(Path(os.environ['XDG_CONFIG_HOME']) / 'gh')
            destination = Path(target).expanduser()
            if not destination.is_absolute():
                destination = Path(data.get('cwd') or Path.cwd()) / destination
            destination = destination.resolve()
            if any(destination.is_relative_to(path.expanduser().resolve()) for path in gh_paths):
                deny('Writers do not edit GitHub CLI configuration.')
    if tool == 'Bash':
        try:
            command = pr_comment_body_removed(tin.get('command', ''))
            reason = review_thread_denial(command)
            if reason is None:
                preflight = approved_review_thread_preflight(command)
                exact_preflight = preflight and command[preflight.end():].strip(' \t') in ('', ';')
                separated = re.sub(r'''['"\\]''', ' ', command).casefold()
                normalized = re.sub(r'''['"\\]''', '', command.replace('\\\n', '')).casefold()
                if re.search(r'\bgh\b', separated) and not re.search(r'\bgh\b', normalized):
                    reason = 'quote-joined gh word'
                elif (re.search(r'(?<!<)<<(?!<)', command) and '\\\n' in command
                      and (re.search(r'\bgh\b', separated) or re.search(r'\bgh\b', normalized))):
                    reason = 'heredoc with line continuation'
                elif not exact_preflight and thread_command_config(command):
                    reason = 'git configuration token'
                elif '--config-env' in command:
                    reason = 'git configuration environment option'
                elif ("$'" in command and (re.search(r'\b(?:gh|api)\b', separated)
                                          or re.search(r'\b(?:gh|api)\b', normalized))
                      and not LITERAL_GIT_GREP_ANCHOR.fullmatch(command)
                      and "$'" in writer_quoted_grep_data(command)
                      and not LITERAL_GIT_COUNT_COMMAND.fullmatch(command)):
                    reason = 'ambiguous shell quote pattern'
        except Exception as error:
            reason = 'review-thread guard exception: ' + type(error).__name__
        if reason and reason not in THREAD_WRITE_REASONS:
            # A shape the scan could not read proceeds with a warning only when its text cannot build a gh or API call.
            hard = thread_write_hard(command)
            if hard:
                reason = hard
            elif not could_build_api_call(command):
                warn('S1', f'the review-thread guard could not read this command. Rule: {reason}. Reply to and '
                           'resolve review threads only through `skills/babysit/scripts/thread_reply.py`.')
                reason = None
        if reason:
            agent_type = data.get('agent_type') or ''
            if role(data, 'writer'):
                superior = 'your driver'
            elif agent_type in ('driver', 'ship:driver') or role(data, 'driver'):
                superior = 'your chief'
            elif LEDGER_ROLES.match(agent_type):
                superior = 'your coordinator'
            else:
                superior = 'the superior named in your brief'
            deny("Ship replies to and resolves review threads only through `skills/babysit/scripts/thread_reply.py`, "
                 "which first checks that the thread belongs to the PR's own repository and number. Rule: " + reason + '.'
                 ' Keep the task. Report the blocked step and named rule to ' + superior + '.'
                 + (' If the brief names no superior, report it here.' if superior == 'the superior named in your brief' else '')
                 + ' Continue independent work within your authority.')
        if grant_custody_denied in ('hard', 'unresolved'):
            reason = CUSTODY_UNRESOLVED if grant_custody_denied == 'unresolved' else RECEIPT_CUSTODY
            deny(reason + '\nRule: custody-scope.')
        if grant_custody_denied:
            # An unresolved word proceeds with a warning only when no hidden program can hide behind it.
            if obfuscated_shell(str(tin.get('command', ''))):
                deny(OBFUSCATED_COMMAND + '\nRule: obfuscated-command.')
            warn('S2', CUSTODY_ADVISORY)
    if role(data, 'researcher') and DISCOVERY.match(tool):
        counter = STATE / 'budget' / re.sub(r'[^\w.-]', '_', data.get('agent_id') or 'unknown')
        counter.parent.mkdir(parents=True, exist_ok=True)
        used = int(counter.read_text() or 0) if counter.exists() else 0
        if used >= RESEARCH_BUDGET:
            deny(f'Research budget of {RESEARCH_BUDGET} discovery calls is spent. Return your answer '
                 'with the evidence you have and list what stays unconfirmed.')
        counter.write_text(str(used + 1))
    if LEDGER_ROLES.match(data.get('agent_type') or '') and (
            tool in ('Read', 'Grep', 'Glob', 'LSP', 'WebFetch') or tool.startswith('mcp__')):
        if tool.startswith('mcp__'):
            deny('Reviewers cannot use mcp__ tools. Use Grep or Glob with an explicit path.')
        try:
            protected = PROTECTED_ROW
            blocked = 'Reviewers cannot access explicit tests/mutation/ paths. Report the blocked scope to the coordinator.'
            if tool == 'WebFetch':
                url = tin.get('url')
                if not isinstance(url, str):
                    deny('Reviewers require a string url.')
                # A WHATWG parser trims C0 controls and spaces at both ends and drops tabs and newlines anywhere.
                url = re.sub(r'[\t\n\r]', '', url).strip(''.join(map(chr, range(33))))
                raw = url
                # A WHATWG parser finds a host after `https:`, `https:/` or `https:///`; urlsplit finds none.
                if not re.match(r'(?i)https?://[^/\\?#]', raw):
                    deny('Reviewers require an http(s) URL with exactly two slashes before its host.')
                while urllib.parse.unquote(url) != url:
                    url = urllib.parse.unquote(url)
                # A `.` segment decoded from `%2e` is removed by the URL parser, and servers read `\` as `/`.
                url = url.replace('\\', '/')
                # GitHub addresses blobs, commits and diffs by ID with no path, so no path rule can see a protected row.
                # Check every reading of the host a fetcher might take; IDNA maps fullwidth forms and `。` to ASCII.
                for text in (raw, raw.replace('\\', '/'), url):
                    host = urllib.parse.unquote(urllib.parse.urlsplit(text).hostname or '')
                    if not host:
                        deny('Reviewers require a URL with a host.')
                    host = unicodedata.normalize('NFKC', host).replace('\u3002', '.').lower().rstrip('.')
                    if not host.isascii():
                        deny('Reviewers cannot fetch a URL whose host is not plain ASCII.')
                    if re.search(r'(^|\.)(github\.com|githubusercontent\.com)$', host):
                        deny('Reviewers cannot fetch GitHub URLs. Read the local worktree at the frozen SHA.')
                if any(re.search(protected, text, re.IGNORECASE)
                       for text in (url, posixpath.normpath(urllib.parse.urlsplit(url).path))):
                    deny(blocked)
                return
            unscoped = ('Reviewers must scope searches to an explicit path. '
                        'Report failed or empty searches; never widen the scope.')
            private = ('Reviewers cannot read Claude Code data under the Claude config folder (~/.claude), such as '
                       'session transcripts and file history. Only CLAUDE.md, plugins/cache and plugins/marketplaces stay readable. '
                       'Report the blocked scope to the coordinator.')

            def normalize(value):
                return os.path.realpath(value)

            home = normalize(str(Path.home()))
            cwd = normalize(data.get('cwd') or str(Path.cwd()))
            claude_dirs = {normalize(str(Path.home() / '.claude'))}
            if os.environ.get('CLAUDE_CONFIG_DIR'):
                claude_dirs.add(normalize(os.environ['CLAUDE_CONFIG_DIR']))

            def claude_data(path):
                # Checkpoints, transcripts and saved results hold copies of protected rows under other names.
                for claude in claude_dirs:
                    lowered = claude.casefold()
                    if path.casefold() != lowered and not path.casefold().startswith(lowered + '/'):
                        continue
                    readable = path == claude + '/CLAUDE.md' or any(
                        path == f'{claude}/plugins/{kind}' or path.startswith(f'{claude}/plugins/{kind}/')
                        for kind in ('cache', 'marketplaces'))
                    if not readable:
                        return True
                return False

            paths, globs = [], []
            fields = {'file_path': paths, 'filePath': paths, 'path': paths, 'glob': globs}
            if tool == 'Glob':
                fields['pattern'] = globs
            for field, values in fields.items():
                if field in tin:
                    if not isinstance(tin[field], str):
                        deny('Reviewers require string paths and globs.')
                    values.append(tin[field])
            for path in paths:
                if not canonical_row_path(path):
                    deny('Reviewers must pass an exact absolute path: no `~`, `.` or `..` segment, repeated or '
                         'trailing `/`, symlink, surrounding whitespace, or Unicode that is not in NFC form. '
                         'Report the blocked scope to the coordinator.')
            if any('.git' in path.casefold().split('/') for path in paths):
                deny('Reviewers cannot access `.git` paths. Report the blocked scope to the coordinator.')
            if any(claude_data(path) for path in paths):
                deny(private)

            def row_admission():
                """Return the unmet condition, or None when the driver admitted this exact row-file read."""
                fields, unmet = row_record(data, 'row-review', workspace_fallback=True)
                if fields is None:
                    return unmet
                target = tin.get('file_path') if tool == 'Read' else tin.get('path') if tool == 'Grep' else None
                if paths != [target] or 'glob' in tin or 'type' in tin:
                    return unmet + ('only Read of a listed row file, or Grep with a listed row file as `path` '
                                    'and no `glob` or `type`, can be admitted.')
                files = fields.get('row_files')
                if (not isinstance(files, list) or not files
                        or any(not protected_row_path(item) for item in files)):
                    return unmet + '`row_files` lists canonical absolute paths that contain tests/mutation.'
                if target not in files:
                    return unmet + 'the path equals one `row_files` entry.'
                if not regular_file(target):
                    return unmet + 'the listed row file is a regular file.'
                return None

            admitted = False
            # The typed name counts: a case-insensitive file system can hide the protected directory.
            if any(re.search(protected, path, re.IGNORECASE) for path in paths):
                unmet = row_admission()
                if unmet:
                    deny(blocked + ' ' + unmet)
                admitted = True
            base = tin['path'] if tool in ('Grep', 'Glob') and 'path' in tin else cwd
            for glob in globs:
                # The Grep tool splits on whitespace this check cannot mirror, so only printable ASCII passes.
                if re.search(r'[^\x20-\x7e]', glob):
                    deny(blocked + ' Reviewer globs cannot hold characters outside printable ASCII.')
                for token in glob_pieces([glob]):
                    if re.search(r'(?:^|[{,!])[/~]|(?:^|[/{,!])\.\.(?:$|[/},])', token):
                        deny('Reviewers must pass globs relative to the search path: '
                             'no absolute or `~` glob and no `..` segment.')
                    # An exclusion glob such as `!**/tests/mutation/**` keeps rows out of the search.
                    if not token.startswith('!') and re.search(
                            protected, posixpath.normpath(posixpath.join(base, token)), re.IGNORECASE):
                        deny(blocked)
            if tool == 'LSP' and (tin.get('operation') not in ('hover', 'documentSymbol') or 'filePath' not in tin):
                deny('Reviewers may use LSP hover and documentSymbol on one explicit file only. '
                     'Use Grep or Glob with an explicit path for other lookups.')
            if tool in ('Grep', 'Glob'):
                def bounded(resolved):
                    return not any(posixpath.commonpath((resolved, target)) == resolved
                                   for target in ('/', home, cwd))

                if 'path' not in tin or not bounded(tin['path']):
                    deny(unscoped)
                roots = [tin['path']]

                deadline = time.monotonic() + 5
                seen, row_folders = set(), []
                while roots:
                    if time.monotonic() > deadline:
                        deny('Reviewers must narrow the search scope: directory walk exceeds 5 seconds.')
                    directory = roots.pop()
                    if not admitted and re.search(protected, directory, re.IGNORECASE):
                        row_folders.append(directory)
                        continue
                    if claude_data(directory):
                        deny(private)
                    try:
                        status = os.stat(directory)
                    except (FileNotFoundError, NotADirectoryError):
                        continue
                    identity = (status.st_dev, status.st_ino)
                    if not stat.S_ISDIR(status.st_mode) or identity in seen:
                        continue
                    seen.add(identity)
                    if len(seen) > 20000:
                        deny('Reviewers must narrow the search scope: directory walk exceeds 20000 directories.')
                    entries = []
                    try:
                        for entry in os.scandir(directory):
                            entries.append(entry)
                            if len(entries) % 256 == 0 and time.monotonic() > deadline:
                                deny('Reviewers must narrow the search scope: directory walk exceeds 5 seconds.')
                    except FileNotFoundError:
                        continue
                    for entry in entries:
                        if entry.name == '.git':
                            continue
                        if (not admitted and posixpath.basename(directory).casefold() == 'tests'
                                and entry.name.casefold() == 'mutation'):
                            # A case-insensitive file system can hide the folder under any letter case.
                            row_folders.append(entry.path)
                            continue
                        if entry.is_symlink():
                            target = os.path.realpath(entry.path)
                            if not bounded(target):
                                deny(unscoped)
                            roots.append(target)
                        elif entry.is_dir(follow_symlinks=False):
                            roots.append(entry.path)
                if row_folders:
                    reviewer_row_folders(tin, tool, globs, row_folders, blocked, deadline)
        except Exception:
            deny('Reviewers cannot proceed when search scope validation fails. Report the blocked scope to the coordinator.')
    receipt_custody(data, read_search=True)


ROW_EXCLUSION = '!**/tests/mutation/**'


def glob_pieces(globs):
    """Split reviewer globs on whitespace and commas; the caller refuses characters outside printable ASCII."""
    return [part for part in re.split(r'[\s,]+', ' '.join(globs)) if part]


def reviewer_row_folders(tin, tool, globs, row_folders, blocked, deadline):
    """Admit a search above row folders only when no row file can match it."""
    # The Grep tool splits braces and whitespace by rules this check cannot mirror exactly, so above row folders
    # any brace or character outside printable ASCII is refused before the split.
    if any(re.search(r'[{}]|[^\x20-\x7e]', glob) for glob in globs):
        deny(blocked + ' Above row folders, reviewer globs cannot hold braces or characters outside printable ASCII.')
    root = tin['path'].rstrip('/')
    # The exclusion glob is case-sensitive and relative to the search path, so it covers only plain, exact folders.
    exact = all(folder.startswith(root + '/') and os.path.realpath(folder) == folder
                and re.search(r'(?:^|/)tests/mutation$', folder[len(root):]) for folder in row_folders)
    tokens = glob_pieces(globs)
    # A leading `/` anchors a ripgrep glob to the search root; fnmatch compares the rest.
    positives = [token.lstrip('/') for token in tokens if not token.startswith('!')]
    if tool == 'Grep' and not positives and exact:
        if not tokens:
            UPDATED_INPUT['glob'] = ROW_EXCLUSION
            warn('S3', f'the search path holds protected mutation rows, so the hook added the glob `{ROW_EXCLUSION}`.')
            return
        # A glob with a slash anchors to the search root, so only the `**/` form excludes nested row folders.
        if any(re.fullmatch(r'!\*\*/tests/mutation(?:/\*\*)?/?', token) for token in tokens):
            return
        deny(blocked + f' Add `{ROW_EXCLUSION}` to the glob.')
    # fnmatch reads braces, backslashes and `[^` differently from ripgrep, so any of them counts as a match.
    if not positives or any(char in token for token in positives for char in '{\\['):
        deny(blocked)
    for folder in row_folders:
        # A glob whose folder part lines up with a row folder can reach rows created later, so it matches.
        parts = posixpath.relpath(folder, root).split('/')
        for token in positives:
            segments = token.split('/')
            prefix = segments[:segments.index('**')] if '**' in segments else segments
            reaches = '**' in segments or len(segments) > len(parts)
            if len(segments) > 1 and reaches and all(
                    fnmatch.fnmatchcase(part, segment) for part, segment in zip(parts, prefix)):
                deny(blocked)
    count = 0
    for folder in row_folders:
        names = [(posixpath.dirname(folder), [posixpath.basename(folder)])]
        names += [(current, folders + files) for current, folders, files in os.walk(folder)]
        for current, entries in names:
            for name in entries:
                count += 1
                if count > 5000 or time.monotonic() > deadline:
                    deny(blocked)
                relative = posixpath.relpath(posixpath.join(current, name), root)
                if any(fnmatch.fnmatch(name, token) or fnmatch.fnmatch(relative, token) for token in positives):
                    deny(blocked)


def owed_file(data):
    return STATE / 'owed' / (re.sub(r'[^\w.-]', '_', data.get('session_id') or 'unknown') + '.tsv')


def run_identity(index, row):
    return [index, hashlib.sha256(json.dumps(row).encode()).hexdigest()]


def subagent_stop(data):
    if LEDGER_ROLES.match(data.get('agent_type') or ''):
        path = owed_file(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        cwd = data.get('cwd') or os.getcwd()
        result = {'id': str(uuid.uuid4()), 'v': 2, 'stopped_at_ns': time.time_ns()}
        for key in ('agent_id', 'agent_transcript_path'):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                result[key] = value
        try:
            ledger = load_ledger()
            home = ledger.ledger_path(cwd).resolve()
            history = ledger.rows(home)
            # Read the ledger once, so the open-run check and the run identity share one snapshot.
            marks = [i for i, row in enumerate(history) if row[1] in ('run-start', 'run-end')]
            if not marks or history[marks[-1]][1] != 'run-start':
                return
            result.update(ledger=str(home), run=run_identity(marks[-1], history[marks[-1]]))
        except Exception:
            # Always retain the notification, including when ledger access fails.
            pass
        with path.open('a') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            epoch = result['stopped_at_ns'] // 1_000_000_000
            fh.write(f"{epoch}\t{data['agent_type']}\t{cwd}\t{json.dumps(result)}\n")


def owed_result(owed, session, occurrences):
    if len(owed) == 4:
        return json.loads(owed[3])
    line = '\t'.join(owed)
    ordinal = occurrences.get(line, 0)
    occurrences[line] = ordinal + 1
    return {'id': 'legacy:' + hashlib.sha256(json.dumps([session, line, ordinal]).encode()).hexdigest()}


class ReceiptIntegrityError(ValueError):
    pass


def account(ledger, notifications, receipts, session):
    histories, occurrences = {}, {}
    used = {json.dumps(value) for value in receipts.values()}
    failures = []
    for owed in notifications:
        result = {}
        try:
            result = owed_result(owed, session, occurrences)
            account_one(ledger, owed, result, receipts, session, histories, used)
        except ReceiptIntegrityError:
            raise
        except Exception as exc:
            failures.append((owed, result, exc))
    return failures


NON_GIT_LEDGER_FILES = 64
NON_GIT_DIR_ENTRIES = 128
NON_GIT_LEDGER_BYTES = 1024 * 1024


def non_git_ledger_files(workspace):
    def entries(directory):
        with os.scandir(directory) as scan:
            for index, entry in enumerate(scan):
                if index >= NON_GIT_DIR_ENTRIES:
                    raise ValueError(f'Too many entries in workspace directory: {directory}')
                yield Path(entry.path)

    def directory(path, *, linked_git=False):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return False
        if linked_git and stat.S_ISREG(mode):
            return False
        if not stat.S_ISDIR(mode):
            raise ValueError(f'Workspace ledger needs a real directory: {path}')
        return True

    def homes():
        scratch = workspace / '.scratch'
        root = scratch / 'ship-ledgers'
        if directory(scratch) and directory(root):
            for child in entries(root):
                if re.fullmatch('[0-9a-f]{64}', child.name):
                    if not stat.S_ISDIR(child.lstat().st_mode):
                        raise ValueError(f'Workspace ledger needs a real directory: {child}')
                    yield child
        for child in entries(workspace):
            mode = child.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f'Workspace ledger needs a real directory: {child}')
            if stat.S_ISDIR(mode):
                git = child / '.git'
                ship = git / 'ship'
                home = ship / 'ledger'
                if directory(git, linked_git=True) and directory(ship) and directory(home):
                    yield home

    count = 0
    for home in homes():
        for path in entries(home):
            if path.name.endswith('.tsv'):
                count += 1
                if count > NON_GIT_LEDGER_FILES:
                    raise ValueError('Too many workspace ledger files')
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise ValueError(f'Workspace ledger needs a regular file: {path}')
                yield path


def non_git_rows(path, ledger, result_id):
    def identity(value):
        return (isinstance(value, list) and len(value) == 2
                and type(value[0]) is int and isinstance(value[1], str))

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f'Workspace ledger needs a regular file: {path}')
        if info.st_nlink != 1:
            raise ValueError(f'Workspace ledger needs exactly one hard link: {path}')
        if info.st_size > NON_GIT_LEDGER_BYTES:
            raise ValueError(f'Workspace ledger exceeds its byte limit: {path}')
        data = source.read(NON_GIT_LEDGER_BYTES + 1)
    if len(data) > NON_GIT_LEDGER_BYTES:
        raise ValueError(f'Workspace ledger exceeds its byte limit: {path}')
    history = [line.split('\t') for line in data.decode('utf-8').splitlines() if line]
    explicit = False
    for row in history:
        if (len(row) != 6 or not row[0].isascii() or not row[0].isdigit() or not row[1] or not row[4]
                or (row[1] == 'run-start' and row[2] not in ledger.REQUIRED)):
            raise ValueError(f'Malformed workspace ledger: {path}')
        int(row[0])
        if row[1] in ('account-result', 'correct-binding'):
            marker = json.loads(row[5])
            accounting = row[1] == 'account-result'
            strings = ('result', 'step', 'evidence') if accounting else ('result', 'agent', 'reason')
            identities = ('run',) if accounting else ('from', 'to')
            if (not isinstance(marker, dict) or not all(isinstance(marker.get(field), str) for field in strings)
                    or not all(identity(marker.get(field)) for field in identities)
                    or (not accounting and ('swap' not in marker
                                            or not isinstance(marker['swap'], (str, type(None)))))):
                raise ValueError(f'Malformed workspace ledger marker: {path}')
            explicit |= marker['result'] == result_id
    return history, explicit


def non_git_ledger_home(ledger, cwd, epoch, owner, result_id, git_error):
    workspace = Path(cwd)
    try:
        canonical = workspace.is_absolute() and str(workspace) == cwd and workspace.resolve(strict=True) == workspace
        if canonical:
            try:
                (workspace / '.git').lstat()
            except FileNotFoundError:
                pass
            else:
                canonical = False
    except (OSError, RuntimeError, ValueError):
        canonical = False
    if not canonical:
        raise git_error

    # shortcut: lookup requires quiescent writers and has no I/O deadline; add a deadline for stalled filesystems.
    count = 0
    for path in non_git_ledger_files(workspace):
        rows, has_marker = non_git_rows(path, ledger, result_id)
        for i, row in enumerate(rows):
            if row[1] not in ledger.MARKS and ledger.agent_key(row[2]) == owner:
                count += 1
                home, history, index, explicit = path, rows, i, has_marker
    if count != 1:
        raise ValueError(f'Found {count} workspace ledger rows for {owner[0]}@{owner[1]}; expected exactly one')
    if explicit:
        raise ValueError('Workspace ledger has an explicit marker for this pending result')
    start = next((i for i in range(index - 1, -1, -1) if history[i][1] == 'run-start'), -1)
    following = next((i for i in range(index + 1, len(history)) if history[i][1] == 'run-start'), len(history))
    end = next((i for i in range(start + 1, following) if history[i][1] == 'run-end'), following)
    when = int(epoch)
    if (start < 0 or index >= end or when < int(history[start][0])
            or (following < len(history) and when >= int(history[following][0]))
            or (end < following and when > int(history[end][0]))):
        raise ValueError('Notification or matched row falls outside the bound ship run')
    return home, history, run_identity(start, history[start])


def account_one(ledger, owed, result, receipts, session, histories, used):
    epoch, agent, cwd = owed[:3]
    result_id = json.dumps([session, cwd, result['id']])
    if 'ledger' in result and result['run'] is None and result.get('v') != 2:
        return
    # Recorded results keep their ledger across branch changes.
    try:
        home = Path(result['ledger']) if 'ledger' in result else ledger.ledger_path(cwd).resolve()
    except subprocess.CalledProcessError as exc:
        ident = result.get('agent_id')
        if (result.get('v') != 2 or not isinstance(ident, str) or not ident.strip()
                or 'ledger' in result or 'run' in result or 'SHIP_LEDGER_DIR' in os.environ
                or exc.cmd != ['git', '-C', cwd, 'rev-parse', '--abbrev-ref', 'HEAD']
                or exc.returncode != 128 or not exc.stderr.startswith('fatal: not a git repository (or any ')):
            raise
        try:
            home, history, run = non_git_ledger_home(ledger, cwd, epoch, (agent, ident), result_id, exc)
        except (OSError, RuntimeError, RecursionError) as error:
            raise ValueError(f'Workspace ledger lookup failed: {error}') from error
        bound = {**result, 'ledger': str(home), 'run': run}
        try:
            return account_one(ledger, owed, bound, receipts, session, {home: history}, used)
        except ReceiptIntegrityError as error:
            # Main's non-git lookup failure leaves other receipts eligible for publication.
            raise ValueError(str(error)) from error
    if result.get('v') == 2 and 'run' in result and result['run'] is None:
        raise ValueError('Pending result has a null run binding')
    if not home.is_absolute() or home.resolve() != home:
        raise ValueError('Recorded ledger must be an absolute path without symlinks')
    if home not in histories:
        histories[home] = ledger.rows(home)
    history = histories[home]
    starts = [i for i, row in enumerate(history) if row[1] == 'run-start']
    if 'ledger' in result:
        candidates = [i for i in starts if run_identity(i, history[i]) == result['run']]
    else:
        # Legacy notifications have no run identity: accept only one time-containing run.
        candidates = []
        for pos, start in enumerate(starts):
            end = starts[pos + 1] if pos + 1 < len(starts) else len(history)
            closed = next((r for r in history[start + 1:end] if r[1] == 'run-end'), None)
            if int(history[start][0]) <= int(epoch) and (closed is None or int(epoch) <= int(closed[0])):
                candidates.append(start)
    if len(candidates) != 1:
        raise ValueError(f'No unambiguous ship run in {cwd} for pending result {result["id"]}; restore the intended run')
    start = candidates[0]
    run = run_identity(start, history[start])
    end = next((i for i in starts if i > start), len(history))
    end = next((i for i in range(start + 1, end) if history[i][1] == 'run-end'), end)
    if result_id in receipts:
        saved = receipts[result_id]
        if (not isinstance(saved, list) or len(saved) != 3
                or not isinstance(saved[2], list) or not saved[2] or type(saved[2][0]) is not int):
            raise ReceiptIntegrityError('Accounting receipt has an invalid shape')
        if saved[0] != str(home) or saved[1] != run:
            raise ReceiptIntegrityError('Accounting receipt names a different ledger or run')
        index = saved[2][0]
        if not 0 <= index < len(history) or saved[2] != run_identity(index, history[index]):
            raise ReceiptIntegrityError('Accounting receipt row is missing or differs; restore the ledger evidence')
        if not start < index < end and not ledger.accounting_row(history[index], result_id, run):
            raise ReceiptIntegrityError('Accounting receipt row belongs to another run')
        return
    # Reserve an exact-result record before consuming an interchangeable ordinary review row.
    candidates = sorted(range(start + 1, len(history)), key=lambda i:
                        not ledger.accounting_row(history[i], result_id, run))
    for i in candidates:
        row = history[i]
        explicit = ledger.accounting_row(row, result_id, run)
        regular = i < end and row[1] not in ledger.MARKS
        kind, ident = ledger.agent_key(row[2])
        # A row binds only to the result whose agent ID it names. Records written before
        # ID binding (no 'v') also accept a row without an ID, so in-flight runs still clear.
        owner = (kind, ident) == (agent, result.get('agent_id')) or (
            result.get('v') != 2 and kind == agent and ident is None)
        if ((explicit and kind == agent) or (regular and owner)) and row[4] != 'owed' and int(row[0]) >= int(epoch) - 5:
            identity = [str(home), run, run_identity(i, row)]
            token = json.dumps(identity)
            if token not in used:
                receipts[result_id] = identity
                used.add(token)
                return
    named = agent + (f'@{result["agent_id"]}' if result.get('agent_id') else '')
    raise MissingReviewRow(f'Review results have no unused ledger row for agent {named}; pending result {result["id"]}',
                           history[start][0])


class MissingReviewRow(ValueError):
    def __init__(self, message, start_epoch):
        super().__init__(message)
        self.start_epoch = start_epoch


def findings_commands(ledger, pending, owed, failures, data):
    # Emit guidance only. Stop never grants or executes these commands.
    root = pending.parent.parent
    with ledger.evidence_root(root.parent.resolve(strict=True) / root.name) as evidence_fd:
        owed_fd = os.open('owed', ledger.DIRECTORY_FLAGS, dir_fd=evidence_fd)
        try:
            ledger.owed_status(owed_fd, pending.name)
        finally:
            os.close(owed_fd)
    occurrences, transcripts = Counter(), Counter()
    transcript_ids = {}
    deadline = time.monotonic() + 5
    for row in owed:
        if time.monotonic() >= deadline:
            return
        if len(row) != 4:
            # A split row can hide a sibling that shares the candidate's transcript.
            return
        try:
            notice = json.loads(row[3])
            identifier = notice.get('id')
            source = notice.get('agent_transcript_path')
            if source:
                # A noncanonical sibling can still refer to the candidate's transcript.
                source_path = Path(source)
                if (not source_path.is_absolute() or source_path.parent.name != 'subagents'
                        or source_path.parent.parent.name != pending.stem):
                    return
                info = source_path.stat()
                if not stat.S_ISREG(info.st_mode):
                    return
                identity = (info.st_dev, info.st_ino)
                transcript_ids[source] = identity
                transcripts[identity] += 1
        except (ValueError, AttributeError, RecursionError, TypeError, OSError):
            return
        if isinstance(identifier, str):
            occurrences[identifier] += 1
    budgets = {}
    git_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    git_env.update(GIT_ALLOW_PROTOCOL='', GIT_NO_LAZY_FETCH='1')
    for row, result, error in failures[:20]:
        if time.monotonic() >= deadline:
            break
        if not isinstance(error, MissingReviewRow):
            continue
        try:
            epoch, agent, cwd = row[:3]
            identifier = result['id']
            if (occurrences[identifier] != 1 or not result.get('ledger') or not result.get('run')
                    or ledger.notification_precedes_run(epoch, error.start_epoch)):
                continue
            transcript = ledger.recorded_transcript(pending, result)
            identity = transcript_ids.get(str(transcript))
            if transcripts[identity] != 1:
                continue
            text = '\n'.join(ledger.final_turn_text(transcript, int(epoch), budgets, expected_identity=identity,
                                                    sole_turn=True).splitlines())
            if re.search(r'```|~~~|\b(?:patch|diff|uncommitted|unstaged|staged|working tree)\b|[0-9a-f]{64}',
                         text, re.I):
                continue
            subjects = re.findall(r'^[\s>*#_\-]*Reviewed commit[*_]*\s*:(.*)$', text, re.M | re.I)
            verdicts = [match[1] for line in text.splitlines() if (match := ledger.VERDICT_LABEL.match(line))]
            if len(subjects) != 1 or [value.strip().lower() for value in verdicts] != ['findings']:
                continue
            subject = re.search(r'^Reviewed commit:[ \t]+([0-9a-f]{40})[ \t]*$', text, re.M | re.I)
            if subject is None:
                continue
            sha = subject[1].lower()
            if set(match.lower() for match in re.findall(r'(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])', text, re.I)) != {sha}:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            check = subprocess.run(['git', '--no-replace-objects', '-C', cwd, 'rev-parse', '--verify',
                                    '--end-of-options', f'{sha}^{{commit}}'],
                                   env=git_env, stdin=subprocess.DEVNULL, capture_output=True, timeout=remaining)
            if check.returncode or check.stdout != (sha + '\n').encode('ascii'):
                continue
            command = shlex.join(['python3', str(ledger_script()), 'account', str(pending), identifier,
                                  'review', f'{agent}@{result["agent_id"]}', sha, 'findings',
                                  f'Findings for {identifier} at {datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()}'])
            words = own_account_call(data, command)
            # Custody refuses a command that names a receipt folder, so Stop never prints one.
            if words and not names_receipt_folder(command):
                ledger.grant_request(words[1], words[2:])
                yield command
        except (ValueError, OSError, KeyError, TypeError, OverflowError, subprocess.SubprocessError):
            continue


def pending_summary(failures, session):
    lines = []
    occurrences = {}
    for owed, result in failures[:20]:
        if result is None:
            try:
                result = owed_result(owed, session, occurrences)
            except ValueError:
                result = {}
        if not isinstance(result, dict):
            result = {}
        epoch, agent = (owed + ['unknown', 'unknown'])[:2]
        identifier = result.get('id') or 'unknown'
        if result.get('agent_id'):
            agent += f'@{result["agent_id"]}'
        try:
            when = datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            when = 'unknown time'
        lines.append(f'{identifier} {agent} {when}')
    if len(failures) > 20:
        lines.append(f'{len(failures) - 20} more results ({len(failures)} total pending)')
    return '\n'.join(lines)


def stop(data):
    path = owed_file(data)
    if data.get('stop_hook_active'):
        return
    listing = ''
    commands = ''
    pending_failures = []
    try:
        reminder = path.with_suffix('.stop-state')
        try:
            pending = path.open('r+')
        except FileNotFoundError:
            reminder.unlink(missing_ok=True)
            return
        with pending:
            fcntl.flock(pending, fcntl.LOCK_EX)
            owed = [line.split('\t') for line in pending.read().splitlines() if line]
            if not owed:
                reminder.unlink(missing_ok=True)
                return
            failures = [(row, None) for row in owed]
            try:
                ledger = load_ledger()
                receipt_path = STATE / 'accounted.json'
                # ponytail: one hook-state receipt lock serializes Stops; shard by ledger
                # if concurrent Stop throughput matters. This never locks a legacy home.
                with (STATE / 'accounted.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    receipts = ledger.load_receipts(receipt_path)
                    before = receipts.copy()
                    pending_failures = account(ledger, owed, receipts, str(path))
                    if not pending_failures or receipts != before:
                        ledger.publish(receipt_path, receipts)
                    if pending_failures:
                        failures = [(row, result) for row, result, _ in pending_failures]
                        raise pending_failures[0][2]
            except Exception as accounting_error:
                listing = '\n' + pending_summary(failures, str(path)) + '\n'
                if pending_failures:
                    # Scan while the pending lock still excludes a concurrent notice for the same transcript.
                    try:
                        commands = '\n'.join(findings_commands(ledger, path, owed, pending_failures, data))
                    except Exception:
                        # Optional guidance cannot suppress the Stop decision.
                        commands = ''
                rows = [row for row, _ in failures]
                try:
                    canonical = [row[:3] + [json.loads(row[3])] if len(row) == 4 else row for row in rows]
                except ValueError:
                    canonical = rows
                fingerprint = hashlib.sha256(json.dumps(sorted(
                    json.dumps(row, sort_keys=True) for row in canonical)).encode()).hexdigest()
                try:
                    try:
                        previous = reminder.read_text()
                    except FileNotFoundError:
                        previous = None
                    if previous == fingerprint:
                        return
                    reminder.write_text(fingerprint)
                except OSError as reminder_error:
                    raise ValueError(f'{accounting_error}; Stop reminder unavailable: {reminder_error}') from accounting_error
                raise
            # Clear only after every result has a successful accounting row.
            # Keep this inode so concurrent SubagentStop writers share the lock.
            reminder.unlink(missing_ok=True)
            pending.seek(0)
            pending.truncate()
    except Exception as exc:
        guidance = f'Run each verified findings command separately:\n{commands}\n' if commands else ''
        unbound = sum(1 for _, result, _ in pending_failures if isinstance(result, dict)
                      and result.get('v') == 2 and ('ledger' not in result or result.get('run') is None))
        if unbound:
            subject = '1 pending result lacks its' if unbound == 1 else f'{unbound} pending results lack their'
            guidance += (f'{subject} original ledger or run binding. '
                         'Restore the original bindings through an approved recovery route. '
                         'These results give zero review credit. '
                         'End this turn with a blocker report. Keep run completion on hold. ')
        reason = f'Pending review evidence retained at {path}: {exc}. {listing}{guidance}'
        if unbound and unbound == len(pending_failures):
            print(json.dumps({'decision': 'block', 'reason': reason}))
            return
        record_scope = ('Record only results with their original ledger and run binding' if unbound
                        else 'Record each result')
        print(json.dumps({'decision': 'block', 'reason': reason +
              'Resolve ledger access (set SHIP_LEDGER_DIR to an absolute permitted directory if needed). '
              f'{record_scope} with `ledger.py append <step> <agent> <sha> <verdict> [note]` in its open run. '
              'Use the exact agent identity, including @agent_id when present. '
              'For a recorded result in a closed or earlier-branch run, use '
              f'`python3 {shlex.quote(str(ledger_script()))} '
              f"account {shlex.quote(str(path))} <result-id> <step> <agent> <sha> <verdict> '<evidence>'`; "
              'this appends bookkeeping without reopening the run. '
              'Run this command alone on one line with the evidence in single quotes. Never invent review evidence. '
              'Use only the reviewed commit. A base SHA or patch digest gives zero review credit. '
              'For a result on a frozen, uncommitted patch, use '
              f'`python3 {shlex.quote(str(ledger_script()))} account-patch {shlex.quote(str(path))} '
              '<result-id> <absolute-patch-file>`. '
              'For a stopped agent with only a readiness prompt, one ready reply, zero tool calls and no review labels, use '
              f'`python3 {shlex.quote(str(ledger_script()))} account-void {shlex.quote(str(path))} <result-id>`. '
              'A void row gives zero review or completion credit. '
              'Keep other results without a verified reviewed commit pending. '
              'Link a later review on the run board. Keep the original subject and verdict. '
              'The link gives zero accounting or review credit.'}))


def compact(data):
    lines = ['Context was compacted. Re-establish state from disk before you continue: run git status and '
             'git diff --stat, re-read the active plan and run board, and never guess dropped state.']
    try:
        ledger = load_ledger()
        cwd = data.get('cwd') or '.'
        path = ledger.ledger_path(cwd)
        run = ledger.open_run(path)
        pending = owed_file(data)
        if pending.exists() and pending.stat().st_size:
            lines.append(f'Pending review evidence remains at {pending}. '
                         'Account each result with ledger.py before declaring the run complete.')
        if run:
            missing, notice = ledger.gaps(run, ledger.git(cwd, 'rev-parse', 'HEAD'), cwd)
            if notice:
                lines.append(notice)
            lines.append(f'Open ship run: {run[0][5]} (mode {run[0][2]}). Ledger: {path}. '
                         f'Gaps: {" ".join(missing) or "none"}. The run note names the board path.')
    except Exception as exc:
        lines.append(f'Ledger resolution failed: {exc}. Pending review evidence remains at {owed_file(data)}. '
                     'Restore ledger access or set SHIP_LEDGER_DIR to an absolute permitted directory before continuing.')
    print('\n'.join(lines))


def custody_read_after_error(data):
    """Prove a Bash read without calling the normal custody parser."""
    def canonical(path):
        path = path.absolute()
        pending = deque(path.parts[1:])
        resolved = Path('/')
        links = 0
        # Resolve each link before the kernel can interpret process-relative paths in the hook's context.
        while pending:
            part = pending.popleft()
            if part == '..':
                resolved = resolved.parent
                continue
            candidate = resolved / part
            if str(candidate).casefold() in PROCESS_PATH_ROOTS:
                raise ValueError('process-relative path')
            try:
                target = Path(os.readlink(candidate))
            except OSError as error:
                if error.errno not in {errno.EINVAL, errno.ENOENT}:
                    raise
                resolved = candidate
                continue
            links += 1
            if links > 40:
                raise ValueError('too many symbolic links')
            if target.is_absolute():
                resolved = Path('/')
                target = target.relative_to(target.anchor)
            pending.extendleft(reversed(target.parts))
        return resolved

    def overlaps(path, root, ancestors):
        path, root = PurePosixPath(str(path).casefold()), PurePosixPath(str(root).casefold())
        return path.is_relative_to(root) or ancestors and root.is_relative_to(path)

    try:
        command = (data.get('tool_input') or {}).get('command')
        cwd = Path(data.get('cwd') or os.getcwd())
        if not isinstance(command, str) or not cwd.is_absolute():
            return False
        trigger = custody_normalized(command)
        if any(option in trigger for option in ('--row-file', '--row-id')):
            return False
        real_cwd = canonical(cwd)
        if not real_cwd.is_dir():
            return False
        receipt = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'ultraship/text-lint'
        receipt_paths = [receipt]
        account_state = account_state_root()
        if account_state is not None:
            receipt_paths.append(account_state / 'ultraship/account-grants')
        row_paths = [STATE / folder for folder in ROW_RECORD_FOLDERS]
        for base in {cwd, real_cwd}:
            row_paths.extend(parent / '.scratch/ultraship' / folder
                             for parent in (base, *base.parents) for folder in ROW_RECORD_FOLDERS)
        receipts = [(path, canonical(path)) for path in receipt_paths]
        rows = [(path, canonical(path)) for path in row_paths]

        def public_path(path, *, ancestors):
            real = canonical(path)
            paths = (Path(os.path.abspath(path)), real)
            if any(overlaps(value, root, ancestors) for value in paths for pair in receipts for root in pair):
                deny(RECEIPT_CUSTODY)
            if any(overlaps(value, root, ancestors) for value in paths for pair in rows for root in pair) or any(
                    re.search(r'/ultraship/(?:' + '|'.join(ROW_RECORD_FOLDERS) + r')(?:/|$)', str(value), re.I)
                    for value in paths):
                return None
            return real

        return public_path(cwd, ancestors=False) is not None and custody_read_only_shell(
            command, cwd, check_path=public_path)
    except Exception:
        return False


def guarded_pre(data):
    """Keep unexpected errors closed unless a Bash read passes classification and custody."""
    try:
        output = pre_output(data)
        issue_account_grant(data)
        # Print once, after every step that can still refuse.
        if output:
            print(json.dumps({'hookSpecificOutput': output}))
    except Exception:
        traceback.print_exc()
        tool = data.get('tool_name') if isinstance(data, dict) else ''
        if tool == 'Bash' and custody_read_after_error(data):
            print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                                     'additionalContext': 'S2: ' + PRE_READ_WARNING}}))
            return
        if isinstance(tool, str) and (tool in ('Read', 'Grep', 'Glob', 'LSP') or tool.startswith('mcp__fff__')):
            try:
                receipt_custody(data, read_search=True)
            except Exception:
                deny(RECEIPT_CUSTODY)
        deny(PRE_FAILED)


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else ''
    handler = {'pre': guarded_pre, 'subagent-stop': subagent_stop, 'stop': stop, 'compact': compact}.get(mode)
    if not handler:
        sys.exit(__doc__)
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        if mode == 'pre':
            deny(PRE_INPUT_INVALID)
        payload = {}
    if mode == 'pre' and not isinstance(payload, dict):
        deny(PRE_INPUT_INVALID)
    handler(payload)

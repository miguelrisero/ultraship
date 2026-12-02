#!/usr/bin/env python3
"""Ultraship hooks. Usage: ultraship.py pre < hook-input.json"""
import ast
import calendar
import fnmatch
from glob import escape as glob_escape, glob as glob_paths
import json
import os
import posixpath
import re
import shlex
import stat
import subprocess
import sys
import time
import traceback
import unicodedata
import urllib.parse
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


def python_bound_names(tree):
    bound = [node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)]
    bound += [node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)]
    bound += [name for node in ast.walk(tree) if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names]
    bound += [node.name for node in ast.walk(tree) if isinstance(
        node, (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name]
    bound += [(alias.asname or alias.name).split('.')[0] for node in ast.walk(tree)
              if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names]
    return bound


def open_arguments_refused(node):
    return (any(isinstance(argument, ast.Starred) for argument in node.args)
            or any(keyword.arg not in {'mode', 'encoding', 'newline', 'errors'} for keyword in node.keywords))


def read_only_modes(modes):
    return all(isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) <= set('rbt')
               for mode in modes)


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
    bound = python_bound_names(tree)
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
            if open_arguments_refused(node):
                return False
            modes = [*node.args[1:2], *(keyword.value for keyword in node.keywords if keyword.arg == 'mode')]
            if not modes:
                continue
            if read_only_modes(modes):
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


def literal_git_read_python(body):
    """Whether a body uses subprocess only for checked literal Git reads and writes no file."""
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return False
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    bound = python_bound_names(tree)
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
            if git_read_argv(argv):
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
            if open_arguments_refused(node):
                return False
            # Called on the class (`Path.open`, an alias, `type(...)`), the first argument is the path, not the mode.
            if not builtin_open and len(node.args) > 1:
                return False
            offset = 1 if builtin_open else 0
            modes = [*node.args[offset:offset + 1],
                     *(keyword.value for keyword in node.keywords if keyword.arg == 'mode')]
            if read_only_modes(modes):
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


def heredoc_parts(command, *, require_complete=False):
    """Split shell text into the text outside heredoc bodies, each (header line, operator offset, body), and
    whether a body never closes."""
    lines, kept, bodies, pending = command.splitlines(keepends=True), [], [], []
    quoted_lines = literal_quotes_removed(command).splitlines(keepends=True)
    width = '*' if require_complete else '+'
    operator = rf'''(?<!<)<<(?!<)(-?)[ \t]*('[^'\n]{width}'|"[^"\n]{width}"|\\?[^\s<>;&|()'"`]+)'''
    for index, line in enumerate(lines):
        if pending:
            delimiter, tabs, body, header, offset = pending[0]
            if (line.lstrip('\t') if tabs else line).removesuffix('\n') == delimiter:
                bodies.append((header, offset, ''.join(pending.pop(0)[2])))
                if not pending:
                    quoted_lines[index + 1:] = literal_quotes_removed(''.join(lines[index + 1:])).splitlines(keepends=True)
            else:
                body.append(line)
            continue
        kept.append(line)
        for match in re.finditer(operator, line):
            if quoted_lines[index][match.start():match.start() + 2] == '<<':
                pending.append((shlex.split(match[2])[0], bool(match[1]), [], line, match.start()))
    bodies.extend((header, offset, ''.join(body)) for _, _, body, header, offset in pending)
    return ''.join(kept), bodies, bool(pending)


def shell_without_heredoc_bodies(command, *, require_complete=False):
    """Keep headers and following shell commands, without interpreting data as shell words."""
    kept, _, unclosed = heredoc_parts(command, require_complete=require_complete)
    if require_complete and unclosed:
        raise ValueError('unterminated heredoc')
    return kept


SHELL_INTERPRETERS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'fish', 'csh', 'tcsh', 'mksh', 'yash', 'rbash', 'ash'}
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


def deny(reason):
    retry = ('Retry in a form that meets the rule above, or continue independent work. '
             'If the step stays blocked, send one line to the role named above, else to your superior.')
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason + '\n' + retry}}))
    sys.exit(0)


# Advisory warnings and input rewrites that `pre` prints when no rule denies the call.
WARNINGS, UPDATED_INPUT = [], {}


def warn(rule, text):
    if f'{rule}: {text}' not in WARNINGS:
        WARNINGS.append(f'{rule}: {text}')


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


SHIP_HOOKS = os.path.dirname(os.path.realpath(__file__))
# File-writing programs and their options that take a separate value; `-t` names the folder for cp, mv, ln, install.
WRITE_PROGRAMS = {'cp': {'-S', '--suffix'}, 'mv': {'-S', '--suffix'}, 'ln': {'-S', '--suffix'}, 'rm': set(),
                  'install': {'-S', '--suffix', '-m', '--mode', '-o', '--owner', '-g', '--group'},
                  'chmod': set(), 'truncate': {'-s', '--size', '-r', '--reference'}, 'tee': set(),
                  'sed': set(), 'perl': set()}
GUARDED_WRITE_TEXT = re.compile(r'(CLAUDE_PLUGIN_ROOT|ship/[^\s/]+/hooks|plugins/cache/[^\s/]+/ship(?![\w-]))'
                                r'|(?<![\w-])\.git(?:config)?(?![\w-])|--(?:absolute-)?git-(?:dir|common-dir|path)\b'
                                r'|\bGIT_(?:COMMON_)?DIR\b', re.I)
XDG_GIT = os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'git')
USER_GIT_CONFIG = {os.path.expanduser('~/.gitconfig'), XDG_GIT, XDG_GIT + '/config'}
# Names a brace sequence could help form; a sequence yields letters, digits and signs, never `.` or `/`.
SEQUENCE_PROBES = ('.git', '.gitconfig', 'config', 'config.worktree', 'hooks', 'modules', 'worktrees', '.config',
                   'git', 'plugins', 'cache', 'ship')
# In a short group, the first letter that takes a value ends the group; sudo's value letters cannot precede -D.
CHDIR_OPTIONS = {'env': re.compile(r'-[0iv]*C(.*)|--chdir(=.*)?'),
                 'sudo': re.compile(r'-[^\W\d_ugChprtUTRD]*D(.*)|--chdir(=.*)?')}
VALUE_LETTERS = {'cp': 'S', 'mv': 'S', 'ln': 'S', 'install': 'Smog'}


def guarded_write_rule(path, cwd):
    """Name the rule when a write target reaches the running or a cached ship hooks folder (or an ancestor of the
    running one), a `.git` entry, its config file or its hooks."""
    path = os.path.join(cwd, os.path.expanduser(path))
    for candidate in (os.path.abspath(path), os.path.realpath(path)):
        if ((candidate + '/').startswith(SHIP_HOOKS + '/') or SHIP_HOOKS.startswith(candidate.rstrip('/') + '/')
                or re.search(r'/plugins/cache/[^/]+/ship/[^/]+/hooks(?:/|$)', candidate)):
            return 'ship hook file write rule'
        if candidate in USER_GIT_CONFIG or re.search(
                r'/(?:[^/]*\.git(?:/(?:modules|worktrees)/.+)?/(?:config(?:\.worktree)?|hooks(?:/.*)?)|\.git)$',
                candidate, re.I):
            return 'git control file write rule'
    return None


def guarded_text_rule(text):
    """Fail closed for an unresolved target when the text names a guarded location."""
    match = GUARDED_WRITE_TEXT.search(text)
    if match or SHIP_HOOKS in text:
        return ('git control' if match and not match[1] else 'ship hook') + ' file write rule (unresolved target)'
    return None


def glob_write_rule(value, cwd):
    """Expand braces, then match each word as the shell would; a word that could reach a guarded path fails closed."""
    words, expanded = [value], []
    while words:
        word = words.pop()
        group = re.search(r'\{([^{}]*)\}', word)
        if not group:
            expanded.append(word)
            continue
        # A group without a comma, such as the sequence {a..z}, becomes the marker \0.
        words.extend(word[:group.start()] + part + word[group.end():]
                     for part in (group[1].split(',') if ',' in group[1] else ['\0']))
        if len(words) + len(expanded) > 256:
            return 'write target brace limit rule'
    for word in expanded:
        pattern = os.path.join(glob_escape(cwd), os.path.expanduser(word.replace('\0', '*')))
        probes = ['']
        for part in os.path.expanduser(word).split('/') if '\0' in word else []:
            names = [name for name in SEQUENCE_PROBES if '\0' in part
                     and re.fullmatch('[^/.]*'.join(map(re.escape, part.split('\0'))), name)]
            probes = [probe + '/' + name for probe in probes for name in names or [part.replace('\0', '*')]]
            if len(probes) > 256:
                return 'write target brace limit rule'
        for path in (glob_paths(pattern) or [pattern]) + [probe[1:] for probe in probes if probe]:
            rule = guarded_text_rule(word) or guarded_write_rule(path, cwd)
            if rule:
                return rule
    return None


def writer_write_targets(command, depth=0):
    """Yield (raw, value) for redirection targets and the operands that file-writing programs write."""
    if depth > 3:
        raise ValueError('nested shell text')
    separators = {';', '&', '|', '(', ')', '`', '\n'}
    tokens = shell_raw_words(shell_without_heredoc_bodies(command))
    for index, token in enumerate(tokens):
        if token[0] == '>':
            cursor = index + 1
            while (cursor < len(tokens) and tokens[cursor][0] in {'>', '|', '&'}
                   and tokens[cursor - 1][3] == tokens[cursor][2]):
                cursor += 1
            if cursor < len(tokens) and tokens[cursor][0] not in separators:
                yield tokens[cursor][:2]
    words, positions = list(shell_without_redirections(tokens)), shell_command_positions(tokens)
    for index, word in enumerate(words):
        if word[2] in positions:
            args = []
            for raw, value, _, _ in words[index:]:
                if raw in separators:
                    break
                args.append((raw, value))
            yield from command_write_targets(args, depth)


def command_write_targets(args, depth):
    """Yield the operands one simple command writes after its wrappers; `sh -c` and `eval` text is parsed again."""
    stdin, chdir = False, None
    while args and os.path.basename(args[0][1]) in WRAPPERS:
        program, args = os.path.basename(args[0][1]), args[1:]
        stdin = stdin or program == 'xargs'
        while args and (args[0][1].startswith('-') or SHELL_ASSIGNMENT.match(args[0][0])
                        or program == 'timeout' and re.fullmatch(r'[\d.]+[smhd]?', args[0][1])):
            folder = program in CHDIR_OPTIONS and CHDIR_OPTIONS[program].fullmatch(args[0][1])
            attached = folder and (folder[1] or (folder[2] or '')[1:])
            if folder:  # env -C and sudo -D run the program in that folder
                raw, value = (args[0][0], attached) if attached else args[1] if len(args) > 1 else ('', '')
                chdir = (chdir[0] + '/' + raw, os.path.join(chdir[1], value)) if chdir else (raw, value)
            args = args[2:] if args[0][1] in WRAPPERS[program] or folder and not attached else args[1:]
    program, operands = (os.path.basename(args[0][1]) if args else ''), args[1:]
    if program == 'eval':
        yield from writer_write_targets(' '.join(value for _, value in operands), depth + 1)
    for option, (_, value) in zip(operands, operands[1:]):
        if program in SHELL_INTERPRETERS and re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', option[1]):
            yield from writer_write_targets(value, depth + 1)
    if program not in WRITE_PROGRAMS or program in {'sed', 'perl'} and not any(
            re.match(r'-[^-]*i|--in-place', value) for _, value in operands):
        return
    files, named, pending, options = [], [], None, True
    for raw, value in operands:
        name, equals, attached = value.partition('=')
        # A short group (`-rt DIR`, `-vtDIR`) ends at its first value letter, which takes the rest or the next
        # operand; `t` and a prefix of --target-directory name the target folder.
        group = program in VALUE_LETTERS and re.fullmatch(rf'-[A-Za-z]*?([{VALUE_LETTERS[program]}t])(.*)', value)
        long_target = program in VALUE_LETTERS and len(name) > 2 and '--target-directory'.startswith(name)
        if pending:
            if pending == '-t':
                named.append((raw, value))
            pending = None
        elif options and value == '--':
            options = False
        elif options and value.startswith('-') and value != '-':
            if long_target and equals or group and group[1] == 't' and group[2]:
                named.append((raw, attached if long_target else group[2]))
            elif long_target or group and not group[2]:
                pending = '-t' if long_target or group[1] == 't' else 'value'
            else:
                pending = value if value in WRITE_PROGRAMS[program] else None
        else:
            files.append((raw, value))
    # cp, install and ln write only their last operand or the `-t` folder; xargs adds operands from standard input.
    for raw, value in named + (([] if named else files[-1:]) if program in {'cp', 'install', 'ln'} and not stdin
                               else files):
        # A relative target sits in the wrapper's folder; an unresolved folder keeps the target unresolved.
        yield (chdir[0] + '/' + raw, os.path.join(chdir[1], value)) if chdir and not value.startswith(('/', '~')) \
            else (raw, value)
    if stdin:
        yield '$unresolved', '$unresolved'


def writer_write_denial(command, cwd):
    """Name the rule when a writer Bash command writes ship hook files or Git configuration and hooks.
    shortcut: matches these programs and redirections only, so an interpreter, find -delete, a symlink made in an
    earlier call, an unlisted wrapper or a `cd` inside the command can still write; upgrade with a sandbox that
    mounts these folders read-only for writers."""
    text = command
    try:
        # Heredoc bodies and exclusions (`--exclude-dir=.git`, `-not -path './.git/*'`, `-path ./.git -prune`)
        # name no write target.
        text = re.sub(r'--exclude(?:-dir)?(?:=|\s+)\S*|(?:-not|!)\s+-i?(?:path|wholename|name)\s+\S+'
                      r'|-i?(?:path|name)\s+\S+\s+-prune', '', shell_without_heredoc_bodies(command))
        targets = list(writer_write_targets(command))
    except ValueError:
        return guarded_text_rule(text)
    for raw, value in targets:
        spans = single_quoted_spans(raw)
        # `$` and backticks inside single quotes are text; an escaped quote outside them keeps the whole word.
        bare = raw if spans is None or any('\\' in span for span, quoted in spans if not quoted) else ''.join(
            "''" if quoted else span for span, quoted in spans)
        if '$' in bare or '`' in bare:
            value = os.path.expandvars(re.sub(r'\$\{?PWD\}?(?!\w)', lambda _: cwd, value))
            rule = glob_write_rule(value, cwd) or guarded_text_rule(text)
        elif unresolved_shell_word(bare):
            rule = glob_write_rule(value, cwd)
        else:
            rule = guarded_write_rule(value, cwd)
        if rule:
            return rule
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


WATCH_CHECKS = Path(__file__).resolve().parents[1] / 'skills/ship/scripts/watch-checks.sh'
MERGE_LINE = re.compile(r'(?im)^[\s\ufeff]*/merge(?:\s|$)')
MERGE_WAIT = (' Wait until the PR is ready and its required checks are green, then post `/merge` again.'
              ' Post an ordinary reply with `--body-file <absolute path>` while CI is pending.')
MERGE_UNPARSED = ('the hook could not parse the PR number and repository of a `/merge` comment. '
                  'Name the PR by URL, or add `--repo`, and post the comment again. '
                  'Post an ordinary reply with `--body-file <absolute path>`.')
COMMENT_WRITERS = (['pr', 'comment'], ['issue', 'comment'], ['pr', 'review'])
COMMENT_OPTIONS = {'--body': 'b', '--body-file': 'F', '--repo': 'R'}


# shortcut: a text scan, so an inline body from a variable set in an earlier call passes; a same-command
# substitution or assignment runs the check. A body file is read only in a lone command; a copy, `mv` or other
# step runs the check instead.
# Upgrade to a merge-bot check on GitHub. `gh api` comment writes are refused by the review-thread guard.
def merge_comment_targets(command, cwd=None):
    """Return the PR word and `--repo` value of each gh comment write whose body is or can be `/merge`."""
    folded = re.sub(r'''['"\\]''', '', command).casefold()
    if not re.search(r'\bgh\b', folded):
        return []
    # Whitespace that Bash does not split on (such as U+00A0) makes the word split and comment start differ from Bash's.
    # A hidden `#` can drop a `--body-file` that names a `/merge` body, so any such gh command is unparsed.
    if re.search(r'[^\S \t\n]', command):
        raise ValueError('unparsed /merge comment')
    try:
        raw_words = shell_raw_words(shell_without_heredoc_bodies(command.replace('\\\n', '')).rstrip())
    except (ValueError, IndexError):
        if '/merge' in folded:
            raise ValueError('unparsed /merge comment') from None
        return []
    # Join adjacent operator characters, so `2>&1`, `&>`, `>|` and `&&` each read as one operator.
    tokens = []
    for raw, value, start, end in raw_words:
        if (raw in ('<', '>', '&', '|') and tokens and tokens[-1][3] == start
                and set(tokens[-1][0]) <= set('<>&|')):
            previous = tokens.pop()
            raw = value = previous[0] + raw
            start = previous[2]
        tokens.append((raw, value, start, end))
    # With no separator, input redirect or substitution, nothing in the command can write or feed a body file.
    # A backslash-newline that Bash keeps (inside single quotes, or after an escaped backslash) names another file.
    alone = not re.search(r'\$\(|`', outside_single_quotes(command)) and '\\\n' not in command and not any(
        set(raw) <= set(';&|()`\n') and not set(raw) & set('<>') or set(raw) <= set('<>&|') and '<' in raw
        for raw, _, _, _ in tokens)
    targets = []
    for index, (_, word, _, _) in enumerate(tokens):
        if os.path.basename(word) != 'gh':
            continue
        path, values, repo, options, position = [], [], None, True, index + 1
        while position < len(tokens):
            raw, value, _, end = tokens[position]
            position += 1
            operator = set(raw) <= set(';&|()<>`\n')
            if operator and set(raw) & set('<>'):
                position += 1  # A redirect and its target.
                continue
            if operator:
                break
            if (raw.isdigit() and position < len(tokens) and tokens[position][2] == end
                    and set(tokens[position][0]) & set('<>')):
                continue  # A file descriptor number before a redirect.
            if options and value == '--':
                options = False
            elif options and value.startswith('--'):
                name, equals, argument = value.partition('=')
                if name in COMMENT_OPTIONS:
                    if not equals and position < len(tokens):
                        raw, argument = tokens[position][:2]
                        position += 1
                    values.append((COMMENT_OPTIONS[name], raw, argument))
            elif options and value.startswith('-') and value != '-':
                # Short options group like pflag reads them: `-cb x` sets `-c` and gives `-b` the value `x`.
                for offset in range(1, len(value)):
                    if value[offset] in 'bFR':
                        argument = value[offset + 1:].removeprefix('=')
                        if not argument and position < len(tokens):
                            raw, argument = tokens[position][:2]
                            position += 1
                        values.append((value[offset], raw, argument))
                        break
            else:
                path.append(value)
        if path[:2] not in COMMENT_WRITERS:
            continue
        texts = []  # Each body, or None when the hook cannot read it.
        for kind, raw, argument in values:
            visible = outside_single_quotes(raw)
            if kind == 'R':
                repo = argument
            elif kind == 'b':
                texts.append(argument if not re.search(r'[$`]', visible) else None if alone else '/merge')
            else:
                # Bash expands only an unquoted tilde prefix that ends at the first slash.
                file = os.path.expanduser(argument) if re.match(r'~[A-Za-z0-9_.-]*/', raw) else argument
                if cwd and '~' not in raw and not os.path.isabs(file):  # Bash also expands `~` after `=` in a word like `x=~/a`.
                    file = os.path.join(cwd, file)  # The Bash tool resolves a relative body file against the session cwd.
                text = '/merge'  # Fail closed: only a read of a regular file that nothing else can write replaces it.
                # Only a leading gh reads the file the hook reads; a launcher such as `env -C` or `chroot` may not.
                if (alone and index == 0 and [token[1] for token in tokens].count(argument) == 1
                        and not re.search(r'[$`*?[]', visible) and os.path.isabs(file) and os.path.isfile(file)
                        and not any(re.match(r'/(?:dev|proc)(?:/|$)', name)
                                    for name in (os.path.normpath(file), os.path.realpath(file)))):
                    try:
                        with open(file, errors='replace') as handle:
                            text = handle.read(65537)  # GitHub limits a comment body to 65,536 characters.
                    except OSError:
                        pass
                texts.append(text)
        if not texts and path[1] == 'review':
            continue  # A review without a body posts no comment.
        # An inline body with an expansion, an editor or a prompt is unknown; the command text then decides.
        if any(MERGE_LINE.search(text) if text is not None else '/merge' in folded for text in texts or [None]):
            targets.append((path[2] if len(path) > 2 else '', repo))
    return targets


def merge_comment_denial(command, cwd=None):
    """Return a refusal reason unless each `/merge` PR comment targets a ready PR with green required checks."""
    try:
        targets = merge_comment_targets(command, cwd)
    except ValueError:
        return MERGE_UNPARSED
    for pr, repo in targets:
        url = re.fullmatch(r'https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull|issues)/([1-9][0-9]*)', pr)
        if url:
            repo, number = url[1], url[2]
        elif re.fullmatch(r'[1-9][0-9]*', pr) and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo or ''):
            number = pr
        else:
            return MERGE_UNPARSED
        try:
            view = subprocess.run(['gh', 'pr', 'view', number, '--repo', repo, '--json', 'isDraft,headRefOid'],
                                  capture_output=True, text=True, timeout=20)
            if view.returncode:
                return f'the draft check could not run: `gh pr view` exited {view.returncode}.' + MERGE_WAIT
            state = json.loads(view.stdout)
            draft, head = state['isDraft'], state['headRefOid']
            if draft is True:
                return f'{repo}#{number} is a draft.' + MERGE_WAIT
            if draft is not False or not head:
                return 'the draft check could not run: `gh pr view` returned no draft state or head.' + MERGE_WAIT
            checks = subprocess.run(['bash', str(WATCH_CHECKS), f'https://github.com/{repo}/pull/{number}', '0', '0'],
                                    capture_output=True, text=True, timeout=30,
                                    env={**os.environ, 'WATCH_CHECKS_IGNORE': 'Merge Queue Gate'})
        except (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError) as error:
            return f'the draft and CI check could not run: {type(error).__name__}.' + MERGE_WAIT
        if checks.returncode in (1, 2, 3):
            # A draft-era run that skipped a job never turns green by waiting; pass on only the watcher's own remedy line.
            last = (checks.stdout.splitlines() or [''])[-1]
            remedy = (' ' + last + '.' if checks.returncode == 3 and re.fullmatch(
                r'run [0-9]+(?:,[0-9]+)* started while the PR was a draft and skipped a job; '
                r'start a run while the PR is ready', last) else '')
            return f'required checks are not green at {head}.' + remedy + MERGE_WAIT
        if checks.returncode == 4 and 'WATCH_CHECKS_IGNORE removed every required context' in checks.stdout:
            return (f'the base branch of {repo} requires no check before `/merge`: Merge Queue Gate is its only '
                    'required check, and it runs after `/merge`. Waiting changes nothing. '
                    'Do not post `/merge`. Ask the CoC how this PR may merge.')
        if checks.returncode == 5:
            return 'the branch conflicts with its base; merge the base branch, push, and post `/merge` after CI is green.'
        if checks.returncode:
            lines = checks.stdout.strip().splitlines()
            detail = ': ' + lines[-1] if lines else ''
            return f'the CI check could not run: watch-checks.sh exited {checks.returncode}{detail}.' + MERGE_WAIT
    return None


def pgrep_wait_loop(text, looping=False):
    """Whether a `while` or `until` loop runs `pgrep -f` in its condition, its body or a substitution there."""
    try:
        tokens = shell_raw_words(shell_without_heredoc_bodies(text))
        positions, loops = shell_command_positions(tokens), []
        for index, (raw, value, start, _) in enumerate(tokens):
            inside = looping or 'while' in loops or 'until' in loops
            if start in positions and value in ('while', 'until', 'for', 'select'):
                loops.append(value)
            elif start in positions and value == 'done' and loops:
                loops.pop()
            elif inside and start in positions and posixpath.basename(value) == 'pgrep':
                for option_raw, option, _, _ in tokens[index + 1:]:
                    if option_raw in {';', '&', '|', '(', ')', '`', '\n'}:
                        break
                    if re.fullmatch(r'-[acilnovwxAHLe]*f[A-Za-z]*|--full', option):
                        return True
            elif ('$(' in raw or '`' in raw) and any(
                    pgrep_wait_loop(body, inside) for body in shell_substitution_bodies(raw)):
                return True
    except ValueError:
        pass  # shortcut: a command the lexer cannot read passes this convenience rule; the other guards still run.
    return False


def thread_command_config(command):
    normalized = re.sub(r'''['"\\]''', '', command.replace('\\\n', ''))
    for match in re.finditer(r'[^\s;&|(){}]+', normalized):
        word = match[0]
        if 'git_config' in word.casefold() and tuple(word.split('=', 1)) not in WRITER_VALUE_ALLOWLIST:
            return True
    return False


def custody_normalized(value):
    value = value.casefold().translate(str.maketrans('', '', "\"'\\"))
    return re.sub(r'/\.(?=/|$)', '', re.sub(r'/+', '/', value))


PRE_FAILED = ('The ship hook failed, so it denies every tool call. Its traceback is on stderr. '
              'Report the blocked scope to the driver.')
PRE_INPUT_INVALID = ('The ship hook could not read its input as a JSON object, so it denies this call. '
                     'Report the blocked scope to the driver.')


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
            # Normalized text drops quotes, so `row-rea''nchor` still names the folder.
            folded_command = custody_normalized(str(tin.get('command', '')))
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
                reason = writer_write_denial(command, data.get('cwd') or os.getcwd())
                if reason:
                    deny('Writers do not change ship hook files, Git configuration or Git hooks. '
                         'Report the blocked step to your driver. Rule: ' + reason + '.')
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
        reason = merge_comment_denial(str(tin.get('command', '')), data.get('cwd'))
        if reason:
            deny('Ship posts `/merge` only on a ready PR whose required checks are green at the current head. '
                 'Rule: ' + reason)
        if pgrep_wait_loop(str(tin.get('command', ''))):
            deny("A `while` or `until` loop that runs `pgrep -f` matches its own command line and other sessions' "
                 'processes, so it can spin for hours. Wait for a known PID with `tail --pid=<pid> -f /dev/null` run '
                 'in the background, or wait for CI with `skills/ship/scripts/watch-checks.sh`. Rule: pgrep wait loop.')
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


def guarded_pre(data):
    """Keep unexpected errors closed."""
    try:
        output = pre_output(data)
        if output:
            print(json.dumps({'hookSpecificOutput': output}))
    except Exception:
        traceback.print_exc()
        deny(PRE_FAILED)


if __name__ == '__main__':
    handler = {'pre': guarded_pre}.get(sys.argv[1] if len(sys.argv) > 1 else '')
    if not handler:
        sys.exit(__doc__)
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        deny(PRE_INPUT_INVALID)
    if not isinstance(payload, dict):
        deny(PRE_INPUT_INVALID)
    handler(payload)

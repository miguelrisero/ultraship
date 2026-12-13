#!/usr/bin/env python3
"""Check a coordinator's push word: the commits main gained since the word void it when they touch a migration file, an
Alembic config or a PR file, or when main's Alembic heads change.

Usage:
  push_window.py record <worktree> <record-file>
  push_window.py check <worktree> <record-file>

`record` runs when the lane receives the push word. It fetches `origin main` and creates the record file with mode
0600: the worktree, the feature HEAD, the origin/main SHA, the Alembic heads at that SHA, the PR file list
(`git diff --name-only <merge-base(origin/main, HEAD)> HEAD`) and the UTC time. An existing record file refuses, so
each word needs a new record file.
`check` runs in the push minute. It fetches `origin main` again. When main is unchanged, the window is open. When main
moved, the word is void if main's history does not contain the recorded main. Otherwise main gained the commits
`<recorded main>..<main>`: each commit in main's history that is outside the recorded main's history, also a side
branch's commit from before the word that a merge brought to main after it. The touched paths are the paths that
each non-merge commit changes, the paths that each merge resolved differently from all its parents, the paths that
each merge changes against its first parent, and the paths that differ between the recorded and the current main. A
path that a commit changes and a later commit restores is touched. Each Git command that lists paths shows a
submodule's path too, whatever the repository's Git config says. The word is void when:
- a touched path is a migration file in a version folder of the recorded or the current main;
- a touched path is a file named `alembic.ini`;
- a touched path is in the recorded or the current PR file list;
- a configuration that both SHAs have has different heads at the two SHAs.
Each reason prints on its own line.

Alembic configurations (an `alembic.ini` section with a `script_location`) come from the commit's tree, without a
checkout. Each configuration names its version folders: `version_locations` split by `path_separator` (or
`version_path_separator`), else `<script_location>/versions`. `%(here)s` is the ini's folder, and a relative path
starts there. The `script_location` must resolve to a folder in the commit's tree in both cases. Each configuration's
migrations make their own graph from their module-level `revision` and `down_revision`; its heads are the revisions
that no `down_revision` in that graph names.

Exit 0: the window is open. Exit 1: the word is void; the reasons go to stdout.
Exit 2: a usage error, an unreadable record or another worktree's record, a record that cannot be written, a Git
failure, a commit without an `alembic.ini`, a script location that is not a folder, a version folder with zero
migration files, or an unparseable config or migration.
The reason goes to stderr. A Git failure prints only the subcommand and the exit code, because Git's output can quote
a remote URL with its credentials. A config or migration that cannot be parsed prints only its path, the commit, the
exception type and the line numbers the exception carries, because a parser's text can quote the file and the file can
hold credentials; a config refusal names an option, never its value, and a folder refusal names the ini, the section
and the option, never the folder that the value builds. Each other printed line shows `<url>` in place of each URL,
also an scp-like `user@host:path`. The run ignores every Python warning, because a parser warning can quote a
migration's source line, so stdout and stderr carry only the script's own lines. The script changes nothing in the
repository except what the fetch updates.
"""
import ast
from collections import namedtuple
import configparser
import contextlib
from datetime import datetime, timezone
import json
import os
import posixpath
import re
import subprocess
import sys
import warnings

USAGE = 'usage: push_window.py record|check <worktree> <record-file>'
FETCH_TIMEOUT = 180
GIT_TIMEOUT = 60
# Git reads these to choose the repository, index or objects; only `-C <worktree>` may choose them here.
REPOSITORY_ENV = frozenset((
    'GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY',
    'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE', 'GIT_PREFIX', 'GIT_IMPLICIT_WORK_TREE', 'GIT_GRAFT_FILE',
    'GIT_SHALLOW_FILE', 'GIT_REPLACE_REF_BASE', 'GIT_CEILING_DIRECTORIES', 'GIT_DISCOVERY_ACROSS_FILESYSTEM'))
# Alembic sets `%(here)s` to the ini's absolute folder. This stand-in root maps the repository root, so a path that
# resolves outside it is outside the repository.
ROOT = '/push-window-repository'
# Alembic accepts space, newline, os, `:` and `;`; a comma is accepted too.
SEPARATORS = {'space': ' ', 'newline': '\n', 'os': os.pathsep, ':': ':', ';': ';', ',': ','}
# With no separator option, Alembic splits `version_locations` on spaces and commas.
LEGACY_SPLIT = re.compile(r', *| +')
# Alembic loads each `.py` file in a version folder except `__init__*` and editor lock files (`.#*`).
MIGRATION_NAME = re.compile(r'(?!\.#|__init__).*\.py')
SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
FILE_MODES = ('100644', '100755')
# A URL in a repository path can carry credentials in its user information, path or query.
# Printed text drops the user information, then shows `<url>` in place of each URL and each scp-like `user@host:path`.
URL_USERINFO = re.compile(r'(://)[^/@\s]+@')
URL = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://\S+')
SCP_URL = re.compile(r'[^\s@]+@[^\s@:/]+:\S*')
# Git commands that list paths run with these options, so the repository's Git config cannot hide a submodule path or
# quote a path.
PATH_CONFIG = ('-c', 'diff.ignoreSubmodules=none', '-c', 'core.quotePath=false')
# One `alembic.ini` section: its script location, the option that names its version folders (`version_locations` or
# `script_location`), and its (folder, recursive) version folders.
Section = namedtuple('Section', 'script option folders')
# One Alembic configuration at one commit: its (folder, recursive) version folders and its sorted heads.
Config = namedtuple('Config', 'folders heads')


class Refusal(Exception):
    """A reason the window cannot be read; it exits 2."""


def run_git(worktree, args, options=(), data=None, timeout=GIT_TIMEOUT):
    env = {key: value for key, value in os.environ.items() if key not in REPOSITORY_ENV}
    env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0')
    feed = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
    try:
        return subprocess.run(['git', '-C', worktree, '--no-replace-objects', *options, *args], capture_output=True,
                              env=env, timeout=timeout, check=False, **feed)
    except subprocess.TimeoutExpired:
        raise Refusal(f'git {args[0]} timed out after {timeout} s') from None
    except OSError as error:
        raise Refusal(f'cannot run git: {error.strerror}') from None


def redact(message):
    """Return the message with `<url>` in place of each URL; each printed line passes through it."""
    return SCP_URL.sub('<url>', URL.sub('<url>', URL_USERINFO.sub(r'\1', message)))


def say(message, stream=None):
    """Print one message to stdout, or to the stream, with each URL redacted."""
    print(redact(message), file=stream or sys.stdout)


def failure(args, result):
    # Git's stderr and stdout can quote a remote URL with its credentials, so the reason holds neither.
    return Refusal(f'git {args[0]} failed (exit {result.returncode})')


def git(worktree, *args, options=(), data=None, timeout=GIT_TIMEOUT):
    result = run_git(worktree, args, options, data, timeout)
    if result.returncode:
        raise failure(args, result)
    return result.stdout


def text(output):
    return output.decode('utf-8', 'surrogateescape').strip()


def toplevel(worktree):
    return os.path.realpath(text(git(worktree, 'rev-parse', '--show-toplevel')))


def commit(top, revision):
    sha = text(git(top, 'rev-parse', '--verify', revision + '^{commit}'))
    if not SHA.fullmatch(sha):
        raise Refusal(f'cannot resolve {revision}')
    return sha


def fetch_main(top):
    # The fetch reads origin's main alone: no tags, and no submodule fetch, which could contact other repositories.
    git(top, 'fetch', '--quiet', '--no-tags', '--no-auto-gc', '--no-recurse-submodules', 'origin',
        '+refs/heads/main:refs/remotes/origin/main', options=('-c', 'submodule.recurse=false'), timeout=FETCH_TIMEOUT)
    return commit(top, 'refs/remotes/origin/main')


def contains(top, old, new):
    """Return whether the history of commit `new` contains commit `old`."""
    args = ('merge-base', '--is-ancestor', old, new)
    result = run_git(top, args)
    if result.returncode not in (0, 1):
        raise failure(args, result)
    return result.returncode == 0


def names(output):
    return {name for name in output.decode('utf-8', 'surrogateescape').split('\0') if name}


def changed_files(top, old, new):
    return names(git(top, 'diff', '--no-color', '--no-ext-diff', '--no-renames', '--ignore-submodules=none',
                     '--name-only', '-z', old, new, options=PATH_CONFIG))


def pr_files(top, main, head):
    return sorted(changed_files(top, text(git(top, 'merge-base', main, head)), head))


def main_paths(top, old, new):
    """Return every path that the commits main gained from `old` to `new` touch, also when a later commit restores it.

    Main gained the commits `old..new`: each commit in `new`'s history that is outside `old`'s history, on any parent
    line. A non-merge commit touches the paths it changes, and `--root` counts a root commit's paths too. A merge
    touches the paths it resolved differently from all its parents (`--diff-merges=dense-combined`) and the paths it
    changes against its first parent (`--diff-merges=first-parent`), so two merges that take a path from different
    parents and end at the recorded file touch it. The paths that differ between `old` and `new` count too, so a merge
    that takes a path from a commit older than the word, and differs from the recorded main there, touches that path.
    """
    log = ('log', '--no-color', '--no-ext-diff', '--no-renames', '--no-show-signature', '--ignore-submodules=none',
           '--root', '--format=', '--name-only', '-z')
    span = f'{old}..{new}'
    return (names(git(top, *log, '--no-merges', span, options=PATH_CONFIG))
            | names(git(top, *log, '--merges', '--diff-merges=dense-combined', span, options=PATH_CONFIG))
            | names(git(top, *log, '--merges', '--diff-merges=first-parent', span, options=PATH_CONFIG))
            | changed_files(top, old, new))


def tree_entries(top, sha):
    """Return the commit's tree: a map of each non-folder path to (mode, object ID), and the set of folder paths."""
    entries, directories = {}, set()
    for entry in git(top, 'ls-tree', '-r', '-t', '-z', '--full-tree', sha).split(b'\0'):
        if entry:
            metadata, _, path = entry.partition(b'\t')
            mode, kind, oid = metadata.decode('ascii').split()
            name = path.decode('utf-8', 'surrogateescape')
            if kind == 'tree':
                directories.add(name)
            else:
                entries[name] = (mode, oid)
    return entries, directories


def read_blobs(top, entries, paths, sha):
    """Read the paths' file contents from one `git cat-file --batch`."""
    oids = []
    for path in paths:
        mode, oid = entries[path]
        if mode not in FILE_MODES:
            raise Refusal(f'cannot read {path} at {sha}: mode {mode} is not a regular file')
        oids.append(oid)
    unique = list(dict.fromkeys(oids))
    if not unique:
        return {}
    output = git(top, 'cat-file', '--batch', data=''.join(oid + '\n' for oid in unique).encode('ascii'))
    blobs, cursor = {}, 0
    try:
        for oid in unique:
            end = output.index(b'\n', cursor)
            header = output[cursor:end].split()
            if len(header) != 3 or header[0].decode('ascii') != oid or header[1] != b'blob':
                raise ValueError(oid)
            size = int(header[2])
            blobs[oid] = output[end + 1:end + 1 + size]
            if len(blobs[oid]) != size:
                raise ValueError(oid)
            cursor = end + 2 + size
    except ValueError:
        raise Refusal(f'cannot read the Alembic files at {sha}') from None
    return {path: blobs[entries[path][1]] for path in paths}


def one_line(error):
    return ' '.join(str(error).split())


def parse_failure(error):
    """Name the exception type and the line numbers it carries, without its text.

    A parser's text can quote the file, and a file that a commit holds can carry credentials.
    """
    lineno = getattr(error, 'lineno', None)
    # A `configparser.ParsingError` lists each bad line as (line number, line).
    numbers = [lineno] if lineno else [entry[0] for entry in getattr(error, 'errors', None) or ()
                                       if isinstance(entry, tuple) and entry]
    lines = sorted({number for number in numbers if type(number) is int and number > 0})
    if not lines:
        return type(error).__name__
    return f'{type(error).__name__} at line{"s" if len(lines) > 1 else ""} {", ".join(map(str, lines))}'


def repository_path(ini, sha, option, value):
    """Resolve one folder that the option configures to a path relative to the repository root.

    A refusal names the option, never the value, which can carry credentials.
    """
    if not value.startswith('/') and ':' in value:
        raise Refusal(f'cannot parse {ini} at {sha}: {option} names a package resource')
    full = posixpath.normpath(posixpath.join(ROOT, posixpath.dirname(ini), value))
    if full == ROOT:
        return ''
    if not full.startswith(ROOT + '/'):
        raise Refusal(f'cannot parse {ini} at {sha}: {option} names a folder outside the repository')
    return full[len(ROOT) + 1:]


def version_folders(ini, content, sha):
    """Map each section of one alembic.ini that has a script location to its Section."""
    here = posixpath.normpath(posixpath.join(ROOT, posixpath.dirname(ini)))
    parser = configparser.ConfigParser(defaults={'here': here})
    sections = {}
    try:
        parser.read_string(content.decode('utf-8'), source=ini)
        # The main section is `[alembic]`, or another name through `alembic -n`; each section with a script
        # location counts.
        scripted = [section for section in parser.sections() if parser.has_option(section, 'script_location')]
        if not scripted:
            raise Refusal(f'cannot parse {ini} at {sha}: no script_location')
        for section in scripted:
            # Alembic loads the script location in every case, so it resolves and must stay in the repository even
            # when `version_locations` names the version folders.
            default = repository_path(ini, sha, 'script_location',
                                      posixpath.join(parser.get(section, 'script_location').strip(), 'versions'))
            locations = parser.get(section, 'version_locations', fallback='').strip()
            if locations:
                option = next((name for name in ('path_separator', 'version_path_separator')
                               if parser.has_option(section, name)), None)
                if option is None:
                    values = LEGACY_SPLIT.split(locations)
                else:
                    separator = parser.get(section, option).strip()
                    if separator not in SEPARATORS:
                        raise Refusal(f'cannot parse {ini} at {sha}: {option} names an unknown separator')
                    values = locations.split(SEPARATORS[separator])
                folders = [repository_path(ini, sha, 'version_locations', value.strip())
                           for value in values if value.strip()]
            else:
                folders = [default]
            if not folders:
                raise Refusal(f'cannot parse {ini} at {sha}: version_locations names no folder')
            recursive = parser.get(section, 'recursive_version_locations', fallback='false').strip() == 'true'
            sections[section] = Section(posixpath.dirname(default),
                                        'version_locations' if locations else 'script_location',
                                        [(folder, recursive) for folder in folders])
    except (UnicodeDecodeError, configparser.Error) as error:
        raise Refusal(f'cannot parse {ini} at {sha}: {parse_failure(error)}') from None
    return sections


def in_folder(path, folder, recursive):
    parent = posixpath.dirname(path)
    if not recursive:
        return parent == folder
    return ((not folder or parent == folder or parent.startswith(folder + '/'))
            and '__pycache__' not in parent.split('/'))


def migration_path(path, folders):
    """Return whether Alembic loads the path as a migration from one of the (folder, recursive) version folders."""
    return (MIGRATION_NAME.fullmatch(posixpath.basename(path)) is not None
            and any(in_folder(path, folder, recursive) for folder, recursive in folders))


def literal(path, sha, name, node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, RecursionError):
        raise Refusal(f'unparseable migration {path} at {sha}: {name} is not a literal') from None


def migration_entry(path, content, sha):
    """Return (revision, down revisions) from one migration's module-level assignments."""
    try:
        # A parser warning, such as one for an invalid escape, prints the source line when the path resolves from the
        # current folder, and the line can hold credentials.
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            tree = ast.parse(content, filename=path)
    except (SyntaxError, ValueError, RecursionError) as error:
        raise Refusal(f'unparseable migration {path} at {sha}: {parse_failure(error)}') from None
    nodes = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            targets, value = [statement.target], statement.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in ('revision', 'down_revision'):
                nodes[target.id] = value
    for name in ('revision', 'down_revision'):
        if name not in nodes:
            raise Refusal(f'unparseable migration {path} at {sha}: no module-level {name}')
    revision = literal(path, sha, 'revision', nodes['revision'])
    down = literal(path, sha, 'down_revision', nodes['down_revision'])
    if not isinstance(revision, str) or not revision:
        raise Refusal(f'unparseable migration {path} at {sha}: revision is not a string')
    if down is None or isinstance(down, str):
        downs = (down,) if down else ()
    elif isinstance(down, (tuple, list)) and all(isinstance(item, str) for item in down):
        downs = tuple(down)
    else:
        raise Refusal(f'unparseable migration {path} at {sha}: down_revision is not a string, a tuple or list of '
                      'strings, or None')
    return revision, downs


def alembic_configs(top, sha):
    """Map each Alembic configuration at the commit, `<ini> [<section>]`, to its Config, read without a checkout.

    Each configuration's migrations form a separate graph, so a revision ID that two configurations share joins
    nothing.
    """
    entries, directories = tree_entries(top, sha)
    inis = sorted(path for path in entries if posixpath.basename(path) == 'alembic.ini')
    if not inis:
        raise Refusal(f'no Alembic config at {sha}')
    texts = read_blobs(top, entries, inis, sha)
    found = {}
    for ini in inis:
        for section, (script, option, folders) in version_folders(ini, texts[ini], sha).items():
            # A folder refusal names the ini, the section and the option, never a folder built from the option's
            # value: an indented line continues the value, so the value can carry credentials.
            label = f'{ini} [{section}]'
            paths = set()
            for folder in folders:
                # A version folder that holds a migration file is a folder in the tree.
                files = {path for path in entries if migration_path(path, [folder])}
                if not files:
                    raise Refusal(f'zero migration files for {label} {option} at {sha}')
                paths |= files
            # Alembic loads the script location as a folder, also when `version_locations` names the version folders.
            # The empty path is the repository root.
            if script and script not in directories:
                raise Refusal(f'{label} script_location is not a directory at {sha}')
            found[label] = (tuple(folders), paths)
    every = sorted(set().union(*(paths for _, paths in found.values())))
    contents = read_blobs(top, entries, every, sha)
    parsed = {path: migration_entry(path, contents[path], sha) for path in every}
    configs = {}
    for label, (folders, paths) in found.items():
        revisions = {parsed[path][0] for path in paths}
        named = {down for path in paths for down in parsed[path][1]}
        configs[label] = Config(folders, sorted(revisions - named))
    return configs


def heads_text(heads):
    return ','.join(heads) or '(none)'


def record(worktree, path):
    if os.path.lexists(path):
        raise Refusal(f'record file exists: {path}')
    top = toplevel(worktree)
    main = fetch_main(top)
    head = commit(top, 'HEAD')
    heads = sorted({revision for config in alembic_configs(top, main).values() for revision in config.heads})
    files = pr_files(top, main, head)
    saved = {'version': 1, 'worktree': top, 'head': head, 'main': main, 'alembic_heads': heads, 'pr_files': files,
             'recorded_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise Refusal(f'record file exists: {path}') from None
    except OSError as error:
        raise Refusal(f'cannot write record {path}: {error.strerror or one_line(error)}') from None
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            os.fchmod(descriptor, 0o600)
            json.dump(saved, handle, indent=2, sort_keys=True)
            handle.write('\n')
            handle.flush()
            os.fsync(descriptor)
    except OSError as error:
        # The exclusive open above created the file, so the partial record is this invocation's to remove.
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise Refusal(f'cannot write record {path}: {error.strerror or one_line(error)}') from None
    say(f'push window: recorded main {main}, Alembic heads {heads_text(heads)} and {len(files)} PR files in {path}')
    return 0


def load(path):
    try:
        with open(path, encoding='utf-8') as handle:
            saved = json.load(handle)
    except (OSError, ValueError) as error:
        raise Refusal(f'unreadable record {path}: {one_line(error)}') from None
    strings = lambda value: isinstance(value, list) and all(isinstance(item, str) for item in value)
    if not (isinstance(saved, dict) and saved.get('version') == 1 and isinstance(saved.get('worktree'), str)
            and all(isinstance(saved.get(key), str) and SHA.fullmatch(saved[key]) for key in ('head', 'main'))
            and strings(saved.get('alembic_heads')) and strings(saved.get('pr_files'))
            and isinstance(saved.get('recorded_at'), str)):
        raise Refusal(f'unreadable record {path}: missing or invalid fields')
    return saved


def check(worktree, path):
    saved = load(path)
    top = toplevel(worktree)
    if saved['worktree'] != top:
        raise Refusal(f'record {path} belongs to worktree {saved["worktree"]}')
    old, new = saved['main'], fetch_main(top)
    if new == old:
        say(f'push window: main unchanged at {new}')
        return 0
    span = f'(main {old}..{new})'
    if not contains(top, old, new):
        say(f"push word void: main's history does not contain the recorded main {old} {span}")
        return 1
    before, after = alembic_configs(top, old), alembic_configs(top, new)
    changed = main_paths(top, old, new)
    reasons = []
    # An added, changed or removed migration file can move a head, also when a later commit restores it.
    folders = [folder for config in (*before.values(), *after.values()) for folder in config.folders]
    migrations = sorted(name for name in changed if migration_path(name, folders))
    if migrations:
        reasons.append(f'push word void: main changed migration files since the word: {", ".join(migrations)} {span}')
    # Each configuration and its version folders come from the `alembic.ini` files alone, so this rule covers every
    # added, removed or changed configuration, also one that a later commit restores.
    inis = sorted(name for name in changed if posixpath.basename(name) == 'alembic.ini')
    if inis:
        reasons.append(f'push word void: main changed Alembic configuration since the word: {", ".join(inis)} {span}')
    # With several configurations, each heads line names its configuration.
    several = len(before.keys() | after.keys()) > 1
    for label in sorted(before.keys() & after.keys()):
        if before[label].heads != after[label].heads:
            where = f' in {label}' if several else ''
            reasons.append(f"push word void: main's Alembic heads changed{where} from "
                           f'{heads_text(before[label].heads)} to {heads_text(after[label].heads)} {span}')
    # The word covered the PR files at the record, so a file the lane later dropped from the PR still counts.
    files = set(saved['pr_files']) | set(pr_files(top, new, commit(top, 'HEAD')))
    touched = sorted(changed & files)
    if touched:
        reasons.append(f'push word void: main changed PR files since the word: {", ".join(touched)} {span}')
    if not reasons:
        say(f'push window: main moved {old}..{new}; no Alembic head or PR file change')
        return 0
    say('\n'.join(reasons))
    return 1


def main(argv):
    # Python's warning printer writes past `say` and `redact` and can quote a source line, so the run ignores every
    # warning and prints only its own lines.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        if len(argv) != 3 or argv[0] not in ('record', 'check') or not all(argv[1:]):
            print(USAGE, file=sys.stderr)
            return 2
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(errors='backslashreplace')
        command, worktree, path = argv
        try:
            return (record if command == 'record' else check)(worktree, os.path.abspath(path))
        except Refusal as refusal:
            say('push window: ' + str(refusal).replace('\r', ' ').replace('\n', ' '), sys.stderr)
            return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

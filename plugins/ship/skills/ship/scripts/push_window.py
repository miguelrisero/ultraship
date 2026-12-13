#!/usr/bin/env python3
"""Check a coordinator's push word: main's new Alembic heads or main's changes to PR files void it.

Usage:
  push_window.py record <worktree> <record-file>
  push_window.py check <worktree> <record-file>

`record` runs when the lane receives the push word. It fetches `origin main` and creates the record file with mode
0600: the worktree, the feature HEAD, the origin/main SHA, the Alembic heads at that SHA, the PR file list
(`git diff --name-only <merge-base(origin/main, HEAD)> HEAD`) and the UTC time. An existing record file refuses.
`check` runs in the push minute. It fetches `origin main` again. When main is unchanged, the window is open. When main
moved, the word is void if main's Alembic heads changed, or if main changed a file in the PR's current file list;
each reason prints on its own line.

Alembic heads come from the commit's tree, without a checkout. Every `alembic.ini` names its version folders:
`version_locations` split by `path_separator` (or `version_path_separator`), else `<script_location>/versions`.
`%(here)s` is the ini's folder, and a relative path starts there. Each migration's module-level `revision` and
`down_revision` make the graph; the heads are the revisions that no `down_revision` names.

Exit 0: the window is open. Exit 1: the word is void; the reasons go to stdout.
Exit 2: a usage error, an unreadable record or another worktree's record, a Git failure, a commit without an
`alembic.ini`, a version folder with zero migration files, or an unparseable config or migration.
The reason goes to stderr. The script changes nothing in the repository except what the fetch updates.
"""
import ast
import configparser
from datetime import datetime, timezone
import json
import os
import posixpath
import re
import subprocess
import sys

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
# A URL in Git's error text can carry credentials; the reason keeps only the scheme and host.
URL_USERINFO = re.compile(r'(://)[^/@\s]+@')


class Refusal(Exception):
    """A reason the window cannot be read; it exits 2."""


def git(worktree, *args, data=None, timeout=GIT_TIMEOUT):
    env = {key: value for key, value in os.environ.items() if key not in REPOSITORY_ENV}
    env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0')
    feed = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
    try:
        result = subprocess.run(['git', '-C', worktree, '--no-replace-objects', *args], capture_output=True,
                                env=env, timeout=timeout, check=False, **feed)
    except subprocess.TimeoutExpired:
        raise Refusal(f'git {args[0]} timed out after {timeout} s') from None
    except OSError as error:
        raise Refusal(f'cannot run git: {error.strerror}') from None
    if result.returncode:
        lines = result.stderr.decode('utf-8', 'replace').strip().splitlines()
        detail = URL_USERINFO.sub(r'\1', lines[-1]) if lines else f'exit {result.returncode}'
        raise Refusal(f'git {args[0]} failed: {detail}')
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
    git(top, 'fetch', '--quiet', '--no-tags', '--no-auto-gc', 'origin', '+refs/heads/main:refs/remotes/origin/main',
        timeout=FETCH_TIMEOUT)
    return commit(top, 'refs/remotes/origin/main')


def changed_files(top, old, new):
    names = git(top, 'diff', '--no-color', '--no-ext-diff', '--no-renames', '--name-only', '-z', old, new)
    return sorted({name for name in names.decode('utf-8', 'surrogateescape').split('\0') if name})


def pr_files(top, main, head):
    return changed_files(top, text(git(top, 'merge-base', main, head)), head)


def tree_entries(top, sha):
    """Map each path in the commit's tree to (mode, object ID)."""
    entries = {}
    for entry in git(top, 'ls-tree', '-r', '-z', '--full-tree', sha).split(b'\0'):
        if entry:
            metadata, _, path = entry.partition(b'\t')
            mode, _, oid = metadata.decode('ascii').split()
            entries[path.decode('utf-8', 'surrogateescape')] = (mode, oid)
    return entries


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


def repository_path(ini, sha, value):
    """Resolve one configured folder to a path relative to the repository root."""
    if not value.startswith('/') and ':' in value:
        raise Refusal(f'cannot parse {ini} at {sha}: package resource {value!r}')
    full = posixpath.normpath(posixpath.join(ROOT, posixpath.dirname(ini), value))
    if full == ROOT:
        return ''
    if not full.startswith(ROOT + '/'):
        raise Refusal(f'cannot parse {ini} at {sha}: {value!r} is outside the repository')
    return full[len(ROOT) + 1:]


def version_folders(ini, content, sha):
    """Return (folder, recursive) for each version folder that one alembic.ini configures."""
    here = posixpath.normpath(posixpath.join(ROOT, posixpath.dirname(ini)))
    parser = configparser.ConfigParser(defaults={'here': here})
    folders = []
    try:
        parser.read_string(content.decode('utf-8'), source=ini)
        # The main section is `[alembic]`, or another name through `alembic -n`; each section with a script
        # location counts.
        sections = [section for section in parser.sections() if parser.has_option(section, 'script_location')]
        if not sections:
            raise Refusal(f'cannot parse {ini} at {sha}: no script_location')
        for section in sections:
            locations = parser.get(section, 'version_locations', fallback='').strip()
            if locations:
                option = next((name for name in ('path_separator', 'version_path_separator')
                               if parser.has_option(section, name)), None)
                if option is None:
                    values = LEGACY_SPLIT.split(locations)
                else:
                    separator = parser.get(section, option).strip()
                    if separator not in SEPARATORS:
                        raise Refusal(f'cannot parse {ini} at {sha}: unknown {option} {separator!r}')
                    values = locations.split(SEPARATORS[separator])
            else:
                values = [posixpath.join(parser.get(section, 'script_location').strip(), 'versions')]
            recursive = parser.get(section, 'recursive_version_locations', fallback='false').strip() == 'true'
            folders += [(repository_path(ini, sha, value.strip()), recursive) for value in values if value.strip()]
    except (UnicodeDecodeError, configparser.Error) as error:
        raise Refusal(f'cannot parse {ini} at {sha}: {one_line(error)}') from None
    if not folders:
        raise Refusal(f'cannot parse {ini} at {sha}: no version folder')
    return folders


def in_folder(path, folder, recursive):
    parent = posixpath.dirname(path)
    if not recursive:
        return parent == folder
    return ((not folder or parent == folder or parent.startswith(folder + '/'))
            and '__pycache__' not in parent.split('/'))


def literal(path, sha, name, node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, RecursionError):
        raise Refusal(f'unparseable migration {path} at {sha}: {name} is not a literal') from None


def migration_entry(path, content, sha):
    """Return (revision, down revisions) from one migration's module-level assignments."""
    try:
        tree = ast.parse(content, filename=path)
    except (SyntaxError, ValueError, RecursionError) as error:
        where = f' (line {error.lineno})' if getattr(error, 'lineno', None) else ''
        raise Refusal(f'unparseable migration {path} at {sha}: {one_line(getattr(error, "msg", error))}{where}') \
            from None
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


def alembic_heads(top, sha):
    """Return the sorted Alembic heads of the commit, read from its tree without a checkout."""
    entries = tree_entries(top, sha)
    inis = sorted(path for path in entries if posixpath.basename(path) == 'alembic.ini')
    if not inis:
        raise Refusal(f'no Alembic config at {sha}')
    configs = read_blobs(top, entries, inis, sha)
    folders = {}
    for ini in inis:
        for folder, recursive in version_folders(ini, configs[ini], sha):
            folders[folder] = folders.get(folder, False) or recursive
    migrations = set()
    for folder, recursive in sorted(folders.items()):
        found = {path for path in entries
                 if in_folder(path, folder, recursive) and MIGRATION_NAME.fullmatch(posixpath.basename(path))}
        if not found:
            raise Refusal(f'zero migration files in {folder or "."} at {sha}')
        migrations |= found
    paths = sorted(migrations)
    contents = read_blobs(top, entries, paths, sha)
    revisions, named = set(), set()
    for path in paths:
        revision, downs = migration_entry(path, contents[path], sha)
        revisions.add(revision)
        named.update(downs)
    return sorted(revisions - named)


def heads_text(heads):
    return ','.join(heads) or '(none)'


def record(worktree, path):
    if os.path.lexists(path):
        raise Refusal(f'record file exists: {path}')
    top = toplevel(worktree)
    main = fetch_main(top)
    head = commit(top, 'HEAD')
    heads = alembic_heads(top, main)
    files = pr_files(top, main, head)
    saved = {'version': 1, 'worktree': top, 'head': head, 'main': main, 'alembic_heads': heads, 'pr_files': files,
             'recorded_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise Refusal(f'record file exists: {path}') from None
    except OSError as error:
        raise Refusal(f'cannot create {path}: {error.strerror}') from None
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        json.dump(saved, handle, indent=2, sort_keys=True)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    print(f'push window: recorded main {main}, Alembic heads {heads_text(heads)} and {len(files)} PR files '
          f'in {path}')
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
        print(f'push window: main unchanged at {new}')
        return 0
    reasons = []
    before, heads = sorted(saved['alembic_heads']), alembic_heads(top, new)
    if heads != before:
        reasons.append(f"push word void: main's Alembic heads changed from {heads_text(before)} to {heads_text(heads)} "
                       f'(main {old}..{new})')
    touched = sorted(set(changed_files(top, old, new)) & set(pr_files(top, new, commit(top, 'HEAD'))))
    if touched:
        reasons.append(f'push word void: main changed PR files since the word: {", ".join(touched)} '
                       f'(main {old}..{new})')
    if not reasons:
        print(f'push window: main moved {old}..{new}; no Alembic head or PR file change')
        return 0
    print('\n'.join(reasons))
    return 1


def main(argv):
    if len(argv) != 3 or argv[0] not in ('record', 'check') or not all(argv[1:]):
        print(USAGE, file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors='backslashreplace')
    command, worktree, path = argv
    try:
        return (record if command == 'record' else check)(worktree, os.path.abspath(path))
    except Refusal as refusal:
        print('push window: ' + str(refusal).replace('\r', ' ').replace('\n', ' '), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""Check mutation claims and row IDs from the main merge base at the head; print row IDs and paths only."""
import argparse
import os
import re
import subprocess
import sys
import tomllib

ROWS_FILE = re.compile(r'(^|/)tests/mutation/[^/]+\.toml$')
# Refusals print a well-formed cell, so it admits no whitespace or control characters.
ROW_CELL = re.compile(r'`([^`#\s\x00-\x1f\x7f]+)#([^`#\s\x00-\x1f\x7f]+)`')
# Each claim state names the rows-file tables that may hold its row ID; [[row]] and [[hand_run]] share one namespace.
STATES = {'current': ('row', 'hand_run'), 'refuted': ('row', 'hand_run'), 'retired': ('retired',)}
FENCE = re.compile(r' {0,3}(`{3,}|~{3,})')
COMMENT = re.compile(r' {0,3}<!--')
# A table ends at a blank line or where another block starts: a heading, quote, list item or thematic break here,
# an HTML line below, or a fence.
BLOCK_START = re.compile(r' {0,3}(?:#{1,6}(?:[ \t]|$)|>|[-*+](?:\s|$)|\d+[.)](?:\s|$)|([-*_])(?:[ \t]*\1){2,}[ \t]*$)')
# An HTML line ends a table only without a pipe; GitHub renders an HTML line with a pipe as a table row.
# shortcut: an inline tag followed by text also ends the table; list the CommonMark HTML block types if that case appears.
HTML_START = re.compile(r' {0,3}<(?:[!?]|/?[A-Za-z][A-Za-z0-9-]*(?:[\s/>]|$))')


def cells(line):
    """Split a pipe-table line on unescaped pipes, as GitHub Markdown does, without the outer pipes."""
    text = line.strip()
    if text.startswith('|'):
        text = text[1:]
    if text.endswith('|') and not text.endswith('\\|'):
        text = text[:-1]
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', text)]


def fence_open(line):
    """Return the line's fence run; a backtick fence's info string holds no backtick, as in CommonMark."""
    match = FENCE.match(line)
    return match[1] if match and not (match[1][0] == '`' and '`' in line[match.end():]) else None


def inventory_tables(body, number):
    """Yield (location, lowercase header cells, [(location, cells)]) for each rendered claim inventory table.

    A location is `<number>:<line>`: the body file's position on the command line and the line, both from 1.
    """
    lines = body.splitlines()
    index, fence, comment = 0, None, False
    while index < len(lines):
        line = lines[index]
        index += 1
        if fence:
            close = FENCE.fullmatch(line.rstrip())
            if close and close[1][0] == fence[0] and len(close[1]) >= len(fence):
                fence = None
            continue
        # An HTML comment block hides its tables; it closes at the first `-->`, and `<!-->` or `<!--->` close at once.
        opener = COMMENT.match(line)
        if comment or opener:
            comment = '-->' not in line[0 if comment else opener.end() - 2:]
            continue
        fence = fence_open(line)
        header = [cell.lower() for cell in cells(line)]
        if fence or '|' not in line or header[0] != 'claim' or 'claim state' not in header:
            continue
        start = index
        if index < len(lines) and '-' in lines[index] and re.fullmatch(r'[\s|:-]+', lines[index]):
            index += 1
        entries = []
        while (index < len(lines) and lines[index].strip() and not BLOCK_START.match(lines[index])
               and not ('|' not in lines[index] and HTML_START.match(lines[index])) and not fence_open(lines[index])):
            entries.append((f'{number}:{index + 1}', cells(lines[index])))
            index += 1
        yield f'{number}:{start}', header, entries


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ('worktree', 'head'):
        parser.add_argument('--' + name, required=True)
    # The PR body and each overflow claim comment come as separate files, so no table or fence spans two of them.
    parser.add_argument('--body-file', action='append', required=True)
    args = parser.parse_args()
    if not (os.path.isabs(args.worktree) and all(map(os.path.isabs, args.body_file))
            and re.fullmatch(r'[0-9a-f]{40}', args.head)):
        print('usage: --worktree and each --body-file must be absolute paths and --head a full lowercase SHA',
              file=sys.stderr)
        return 2

    def git(*words):
        return subprocess.run(['git', '-C', args.worktree, *words], check=True, capture_output=True).stdout

    try:
        try:
            git('cat-file', '-e', args.head + '^{commit}')
        except subprocess.CalledProcessError:
            print('error: --head is not a commit in the worktree repository', file=sys.stderr)
            return 2

        def row_blobs(commit):
            listing = git('ls-tree', '-r', '-z', '--full-tree', commit)
            files = {}
            for entry in listing.decode('utf-8', 'surrogateescape').split('\0'):
                metadata, _, path = entry.partition('\t')
                if ROWS_FILE.search(path):
                    files[path] = metadata.split()[-1]
            return files

        rows_files = row_blobs(args.head)
        bodies = []
        for path in args.body_file:
            with open(path, encoding='utf-8') as handle:
                bodies.append(handle.read())
        parsed = {}

        def ids(blob, kinds):
            if blob not in parsed:
                parsed[blob] = tomllib.loads(git('cat-file', 'blob', blob).decode('utf-8'))
            tables = [parsed[blob].get(kind, []) for kind in kinds]
            return {entry['id'] for entries in tables if isinstance(entries, list)
                    for entry in entries if isinstance(entry, dict) and isinstance(entry.get('id'), (str, int))}

        def row_paths(files):
            return {row_id: path for path, blob in files.items()
                    for row_id in ids(blob, ('row', 'hand_run', 'retired'))}

        problems, named, claims, legacy = [], set(), 0, 0
        main_ref = 'refs/remotes/origin/main'
        try:
            git('show-ref', '--verify', '--quiet', main_ref)
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            print(f'error: {main_ref} is missing; run git fetch origin main', file=sys.stderr)
            return 2
        if git('rev-list', '--merges', args.head, '--not', main_ref):
            bases = git('merge-base', '--all', main_ref, args.head).decode().splitlines()
            paths = {}
            for base in bases:
                for row_id, path in row_paths(row_blobs(base)).items():
                    paths.setdefault(row_id, path)
            prefixes = ','.join(base[:12] for base in bases)
            head_paths = row_paths(rows_files)
            for row_id in sorted(paths.keys() - head_paths.keys(), key=str):
                problems.append(f'refused: {paths[row_id]}#{row_id} from the main merge base {prefixes} is missing at the head')

        tables = [table for number, body in enumerate(bodies, 1) for table in inventory_tables(body, number)]
        for table_line, header, entries in tables:
            if 'row' not in header:
                legacy += 1
                print(f'advisory: table at line {table_line} has no row column (legacy)')
                continue
            state_at, row_at = header.index('claim state'), header.index('row')
            for line, values in entries:
                claims += 1
                match = ROW_CELL.fullmatch(values[row_at]) if row_at < len(values) else None
                state = values[state_at].strip('`').strip().lower() if state_at < len(values) else ''
                # Name a claim by its row cell only; a malformed cell is untrusted text, so name its line instead.
                where = f'refused: table at line {table_line}: ' + (
                    f'{match[1]}#{match[2]}' if match else f'claim at line {line}') + ': '
                if not match:
                    problems.append(where + 'row cell must hold exactly one `<rows-file>#<row-id>` code span')
                if state not in STATES:
                    problems.append(where + 'unknown claim state')
                if not match or state not in STATES:
                    continue
                if match[1] not in rows_files:
                    problems.append(where + 'path is not a rows file at the head')
                    continue
                known = ids(rows_files[match[1]], STATES[state])
                if match[2] in known:
                    named.add(match[0])
                elif match[2][:1] == 'R' and match[2][1:] in known:
                    problems.append(where + 'drop the `R` prefix; the row cell names the TOML id as written')
                else:
                    problems.append(where + 'not a ' + ' or '.join(f'[[{kind}]]' for kind in STATES[state])
                                    + ' id in that file')
    except (OSError, UnicodeDecodeError, subprocess.CalledProcessError, tomllib.TOMLDecodeError) as error:
        print('error: ' + type(error).__name__, file=sys.stderr)
        return 2
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f'claims={claims} rows={len(named)} legacy={legacy} head={args.head}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

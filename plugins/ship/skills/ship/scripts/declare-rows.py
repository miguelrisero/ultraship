#!/usr/bin/env python3
"""Check that a row file only appends pending [[hand_run]] declarations to its base; print IDs, never row text."""
import os
import re
import subprocess
import sys
import tomllib

# The hand_run fields that claim_rows.py and its fixtures use: `id`, `claim` and `verdict`.
DESCRIPTION = 'claim'
# A claim inventory row cell names the ID (claim_rows.py ROW_CELL), so it prints as one plain token.
ID = re.compile(r'[^`#\s\x00-\x1f\x7f]+')


def ids(document, kind):
    entries = document.get(kind, [])
    return {str(entry.get('id')) for entry in entries if isinstance(entry, dict)} if isinstance(entries, list) else set()


def main(args):
    if len(args) != 2 or not re.fullmatch(r'[0-9a-f]{40}', args[1]):
        print('usage: declare-rows.py <row file> <full base SHA>', file=sys.stderr)
        return 2
    row_file = os.path.abspath(args[0])
    try:
        try:
            base = subprocess.run(['git', '-C', os.path.dirname(row_file), 'cat-file', 'blob',
                                   f'{args[1]}:./{os.path.basename(row_file)}'],
                                  capture_output=True, check=True).stdout
        except subprocess.CalledProcessError:
            raise ValueError('the row file is not in the base commit') from None
        with open(row_file, 'rb') as handle:
            head = handle.read()
        if not head.startswith(base):
            raise ValueError('the base bytes changed; a declaration only appends after them')
        try:
            old, new, whole = (tomllib.loads(text.decode('utf-8')) for text in (base, head[len(base):], head))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            raise ValueError('the row file or the appended text is not valid UTF-8 TOML') from None
        tables = new.get('hand_run')
        if set(new) != {'hand_run'} or not isinstance(tables, list):
            raise ValueError('the appended text must hold only [[hand_run]] tables')
        if not isinstance(old.get('hand_run', []), list) or whole != {**old, 'hand_run': old.get('hand_run', []) + tables}:
            raise ValueError('the appended tables change the existing tables')
        existing = ids(old, 'row') | ids(old, 'hand_run') | ids(old, 'retired')
        declared = []
        for table in tables:
            table_id = table.get('id')
            if not isinstance(table_id, str) or not ID.fullmatch(table_id):
                raise ValueError('each new [[hand_run]] needs an id without spaces, backticks, # or control characters')
            if table.get('verdict') != 'pending':
                raise ValueError(f'hand_run {table_id}: verdict must be "pending"')
            if not isinstance(table.get(DESCRIPTION), str) or not table[DESCRIPTION].strip():
                raise ValueError(f'hand_run {table_id}: {DESCRIPTION} must be a nonempty description')
            if table_id in existing or table_id in declared:
                raise ValueError(f'hand_run {table_id}: the id is already a [[row]], [[hand_run]] or [[retired]] id')
            declared.append(table_id)
    except (OSError, ValueError, RecursionError) as exc:
        print(f'REFUSE {exc}', file=sys.stderr)
        return 2
    print(f'declared {len(declared)} pending [[hand_run]] tables in {row_file}: ' + ', '.join(declared))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

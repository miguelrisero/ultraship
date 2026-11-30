#!/usr/bin/env python3
"""Append validated retirement records without reading the row file."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tomllib


def basic(value):
    return '"' + ''.join(
        '\\' + char if char in '\\"' else
        f'\\u{ord(char):04X}' if ord(char) < 0x20 or ord(char) == 0x7F else char
        for char in value
    ) + '"'


def canonical_regular_file(path):
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        return False
    metadata = os.lstat(path)
    return stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1


def outside_rows(path):
    parts = Path(path).parts
    return ('tests', 'mutation') not in zip(parts, parts[1:])


def exempt_rows(decision, row_file):
    """Return the row IDs that a frozen CoC decision retires without a replacement in row_file."""
    if (not isinstance(decision, dict) or set(decision) != {'path', 'sha256'}
            or not all(isinstance(value, str) for value in decision.values())):
        raise ValueError('decision must contain exactly path and sha256 strings')
    if not outside_rows(decision['path']) or not canonical_regular_file(decision['path']):
        raise ValueError('decision path must be a canonical single-link regular file outside tests/mutation')
    if os.lstat(decision['path']).st_mode & 0o222:
        raise ValueError('decision file must be frozen read-only')
    data = Path(decision['path']).read_bytes()
    if len(data) > 64 * 1024 or hashlib.sha256(data).hexdigest() != decision['sha256']:
        raise ValueError('decision sha256 does not match')
    content = json.loads(data)
    entries = content.get('retire_without_replacement') if isinstance(content, dict) else None
    if (not isinstance(entries, list) or not entries
            or any(not isinstance(entry, dict) or set(entry) != {'rows_file', 'id'}
                   or any(not isinstance(value, str) or not value for value in entry.values())
                   for entry in entries)):
        raise ValueError('decision must list retire_without_replacement entries with rows_file and id')
    return {entry['id'] for entry in entries
            if entry['rows_file'].startswith('tests/mutation/') and row_file.endswith('/' + entry['rows_file'])}


def main(args):
    if len(args) != 1:
        print('usage: retire-rows.py <record-file>', file=sys.stderr)
        return 2
    try:
        record_path = Path(args[0])
        if not outside_rows(record_path) or not canonical_regular_file(args[0]):
            raise ValueError('record_file must be a canonical single-link regular file outside tests/mutation')
        record = json.loads(record_path.read_text(encoding='utf-8'))
        if not isinstance(record, dict) or set(record) - {'decision'} != {'row_file', 'rows'}:
            raise ValueError('record must contain row_file and rows, and may contain decision')
        if not isinstance(record['row_file'], str):
            raise ValueError('row_file must be a string')
        path = Path(record['row_file'])
        if (not path.is_absolute() or path.suffix != '.toml'
                or outside_rows(path)):
            raise ValueError('row_file must be an absolute tests/mutation .toml path')
        if not canonical_regular_file(record['row_file']):
            raise ValueError('row_file must be an existing regular file, not a symlink')
        rows = record['rows']
        if not isinstance(rows, list) or not rows:
            raise ValueError('rows must be a nonempty list')
        exempt = exempt_rows(record['decision'], record['row_file']) if 'decision' in record else set()
        ids = set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) - {'replacement'} != {'id', 'reason'}
                    or any(not isinstance(value, str) or not value for value in row.values())):
                raise ValueError('each row must contain exactly nonempty id and reason strings and an optional nonempty replacement')
            if 'replacement' not in row and row['id'] not in exempt:
                raise ValueError(f'row {row["id"]} needs a replacement or a frozen CoC decision that retires it without one')
            if row.get('replacement') == row['id']:
                raise ValueError('replacement must differ from id')
            if row['id'] in ids:
                raise ValueError('row ids must be unique')
            ids.add(row['id'])
        text = ''.join('\n[[retired]]\nid = ' + basic(row['id'])
                       + '\nreason = ' + basic(row['reason'])
                       + ('\nreplacement = ' + basic(row['replacement']) if 'replacement' in row else '')
                       + '\n' for row in rows)
        if tomllib.loads(text) != {'retired': rows}:
            raise ValueError('appended text does not preserve retirement records')
        text.encode('utf-8')
        with path.open('a', encoding='utf-8') as output:
            output.write(text)
    except (OSError, ValueError) as exc:
        print(f'REFUSE {exc}', file=sys.stderr)
        return 2
    print(f'appended {len(rows)} [[retired]] tables to {record["row_file"]}: '
          + ', '.join(row['id'] for row in rows))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

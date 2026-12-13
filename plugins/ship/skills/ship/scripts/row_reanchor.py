#!/usr/bin/env python3
"""Derive a row's paired fields while preserving its whole-file mutant hunks, or write a CoC-approved new mutant."""
import argparse
from collections import Counter
from contextlib import contextmanager, nullcontext
import difflib
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tomllib
import uuid

PAIR_BYTES = 1024 * 1024
ADAPT_METADATA = {'test', 'test_name_pattern', 'vitest_suite', 'failure_contains', 'claim'}
ADAPT_KEYS = {'id', 'old', 'new', 'expect'} | ADAPT_METADATA
FULL_SHA = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
# Only these same-mutant refusals show that the PR removed, moved or rewrote the mutant site, or that main lacks one copy.
ADAPT_NEEDS = {'base old count must be 1', 'edit site missing at head', 'anchor does not map to its base equal block',
               'whole-file mutant hunks differ'}


class Refused(Exception):
    pass


class PreWriteRefused(Refused):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def lines(text):
    parts = text.split('\n')
    return [part + '\n' for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def basic(value):
    short = {'\b': '\\b', '\t': '\\t', '\n': '\\n', '\f': '\\f', '\r': '\\r',
             '\\': '\\\\', '"': '\\"'}
    encoded = '"' + ''.join(short.get(char, '\\u%04X' % ord(char) if ord(char) < 32 or ord(char) == 127
                                    else char) for char in value) + '"'
    require(tomllib.loads('value = ' + encoded)['value'] == value, 'string round-trip')
    return encoded


def toml_string(value):
    """Write a multi-line value as a ''' literal when it round-trips, so a reviewer reads its lines; else a basic string."""
    if '\n' in value:
        literal = "'''\n" + value + "'''"
        try:
            if tomllib.loads('value = ' + literal)['value'] == value:
                return literal
        except tomllib.TOMLDecodeError:
            pass
    return basic(value)


def scan_rows(text):
    """Scan complete statements so string contents never become table headers."""
    source = lines(text)
    rows, split_rows, standalone_blanks = [], set(), set()
    current, index, nested = None, 0, False
    while index < len(source):
        start = index
        if not source[index].strip() or source[index].lstrip().startswith('#'):
            if not source[index].strip(' \t\r\n'):
                standalone_blanks.add(index)
            index += 1
            continue
        while True:
            index += 1
            statement = ''.join(source[start:index])
            try:
                parsed = tomllib.loads(statement)
                break
            except tomllib.TOMLDecodeError:
                require(index < len(source), 'incomplete TOML statement')
        stripped = statement.lstrip()
        if stripped.startswith('['):
            if re.fullmatch(r'\[\[\s*row\s*\]\]\s*(?:#[^\n]*)?\n?', stripped):
                current, nested = [], False
                rows.append((start, current))
            elif parsed.get('row') == [{}]:
                current = None
                rows.append((start, []))
            elif isinstance(parsed.get('row'), dict) and parsed['row']:
                if current is not None:
                    nested = True
                    current.append((start, index, statement, {}))
                elif rows:
                    split_rows.add(rows[-1][0])
            else:
                current = None
        elif current is not None:
            current.append((start, index, statement, {} if nested else parsed))
    return rows, split_rows, standalone_blanks


def row_statements(text, row_id, any_expect=False):
    rows, split_rows, _ = scan_rows(text)
    matching = [(start, row) for start, row in rows if any(item[3].get('id') == row_id for item in row)]
    require(len(matching) == 1, 'row ID must match exactly once')
    first, selected = matching[0]
    require(first not in split_rows, 'row table is not contiguous')
    values, fields = {}, {}
    for start, end, statement, parsed in selected:
        if not parsed:
            fields['nested:' + str(start)] = (start, end, statement)
            continue
        require(len(parsed) == 1, 'one key per row statement')
        key = next(iter(parsed))
        require(key not in values, 'duplicate row key')
        values.update(parsed)
        fields[key] = (start, end, statement)
    require(all(key in values for key in ('id', 'claim', 'file', 'old', 'new', 'test')), 'required row keys')
    require(isinstance(values['old'], str) and isinstance(values['new'], str)
            and values['old'] and values['old'] != values['new'], 'invalid base pair')
    expect = values.get('expect', 1)
    require(type(expect) is int and (expect >= 1 if any_expect else expect == 1),
            'expect must be a positive integer' if any_expect else 'expect must be 1')
    return values, fields, (first + 1, selected[-1][1])


def scanned_extents(rows, split_rows):
    extents = {}
    for start, row in rows:
        for _, _, _, parsed in row:
            if 'id' in parsed:
                row_id = parsed['id']
                require(row_id not in extents, 'row ID must match exactly once')
                require(start not in split_rows, 'row table is not contiguous')
                extents[row_id] = (start, row[-1][1])
    return extents


def opcodes(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()


def separator_lines(rows, blanks):
    separators = blanks.copy()
    for start, row in rows:
        if row:
            separators.difference_update(range(start, row[-1][1]))
    return separators


def mask_rows(source, extents, restored_ids, separators):
    starts = {start: (key, end) for key, (start, end) in extents.items() if key in restored_ids}
    masked, index = [], 0
    while index < len(source):
        if index in starts:
            key, index = starts[index]
            masked.append(((key,), False))
        else:
            masked.append((source[index], index in separators))
            index += 1
    return masked


def is_row(item):
    return isinstance(item[0], tuple)


def restoration_items(base, head):
    def alignment(items):
        # Keep separators on the same side of a row when repeated blanks align.
        keys, following_row = [], None
        for item in reversed(items):
            keys.append((item, following_row if item[1] else None))
            if not item[1]:
                following_row = item[0] if is_row(item) else None
        return keys[::-1]

    for tag, i1, i2, j1, j2 in opcodes(alignment(base), alignment(head)):
        base_chunk, head_chunk = base[i1:i2], head[j1:j2]
        kept = [(item, not is_row(item)) for item in head_chunk]
        if tag != 'equal':
            require(not any(map(is_row, head_chunk)), 'restored row moved')
        if tag == 'equal' or not any(map(is_row, base_chunk)):
            yield from kept
            continue
        fixed = [index for index, item in enumerate(base_chunk) if not is_row(item) and not item[1]]
        added = [(item, False) for item in base_chunk]
        if fixed:
            first, last = fixed[0], fixed[-1]
            require(not any(map(is_row, base_chunk[first:last + 1])), 'restored row position is ambiguous')
            yield from added[:first] + kept + added[last + 1:]
        else:
            require(all(item[1] for item in head_chunk), 'restored row position is ambiguous')
            yield from added + kept


def restoration_position(expected_items, actual, row_id):
    expected = list(expected_items)
    if [item for item, _ in expected] != actual:
        return None
    head_count = 0
    for item, from_head in expected:
        if item[0] == (row_id,):
            return head_count
        head_count += from_head
    return None


def restoration_check(base_text, start_text, restored_text, row_id):
    b, h, f = map(lines, (base_text, start_text, restored_text))
    b_rows, b_split, b_blanks = scan_rows(base_text)
    h_rows, h_split, h_blanks = scan_rows(start_text)
    f_rows, f_split, f_blanks = scan_rows(restored_text)
    eb = scanned_extents(b_rows, b_split)
    eh, ef = scanned_extents(h_rows, h_split), scanned_extents(f_rows, f_split)
    for text, extents in ((base_text, eb), (start_text, eh), (restored_text, ef)):
        parsed_rows = tomllib.loads(text).get('row', [])
        require(isinstance(parsed_rows, list) and all(isinstance(row, dict) for row in parsed_rows)
                and Counter(row['id'] for row in parsed_rows if 'id' in row) == Counter(extents.keys()),
                'row ID must match exactly once')

    def row_lines(source, extents, key):
        return source[slice(*extents[key])] if key in extents else None

    require(row_id in eb, 'row missing at the merge base')
    require(row_id in ef, 'row missing at the restoration commit')
    restored = row_lines(f, ef, row_id)
    require(restored == row_lines(b, eb, row_id), 'restored row differs from the merge base')
    require(restored != row_lines(h, eh, row_id), 'restoration commit leaves the row unchanged')

    restored_ids = [key for key in ef if key in eb
                    and row_lines(f, ef, key) == row_lines(b, eb, key)
                    and row_lines(f, ef, key) != row_lines(h, eh, key)]

    def outside_rows(source, rows, extents, blanks):
        omitted = blanks.copy()
        # Only blank separators outside row tables may return with a row.
        for start, row in rows:
            if row:
                omitted.difference_update(range(start, row[-1][1]))
        for key in restored_ids:
            if key in extents:
                omitted.update(range(*extents[key]))
        return [line for index, line in enumerate(source) if index not in omitted]

    require(outside_rows(f, f_rows, ef, f_blanks) == outside_rows(h, h_rows, eh, h_blanks),
            'restoration changed bytes outside restored rows')

    base = mask_rows(b, eb, restored_ids, separator_lines(b_rows, b_blanks))
    head = mask_rows(h, eh, restored_ids, separator_lines(h_rows, h_blanks))
    final = mask_rows(f, ef, restored_ids, separator_lines(f_rows, f_blanks))
    insert_after = restoration_position(restoration_items(base, head), final, row_id)
    require(insert_after is not None, 'restoration changed bytes outside restored rows')

    def line_range(extents):
        if row_id in extents:
            start, end = extents[row_id]
            return [start + 1, end]
        return None

    return {'restoration_lines': line_range(ef), 'starting_lines': line_range(eh),
            'insert_after': insert_after,
            'restored_rows': len(restored_ids), 'restoration_base_equal': True,
            'restoration_outside_equal': True}


def hunks(before, after):
    a, b = lines(before), lines(after)
    return [(tag, a[i:j], b[k:l]) for tag, i, j, k, l in opcodes(a, b) if tag != 'equal']


def find_line(text, anchor, position, line_start):
    """With `line_start`, skip matches inside a line, so a short line never matches the tail of a longer one."""
    index = text.find(anchor, position)
    while line_start and index > 0 and text[index - 1] != '\n':
        index = text.find(anchor, index + 1)
    return index


def anchored(old, base, head, a, b, edits):
    offsets = [0]
    for line in a:
        offsets.append(offsets[-1] + len(line))
    anchors = []
    for number, (_, i, j, k, l) in enumerate(edits):
        start, end = i, j
        if i == j:
            require(a, 'insertion needs an adjacent equal line')
            start, end = (i - 1, j) if i else (i, i + 1)
        if number == 0:
            start = 0
        if number == len(edits) - 1:
            end = len(a)
        require(not anchors or offsets[start] >= anchors[-1][1], 'overlapping anchors')
        anchor = ''.join(a[start:end])
        require(anchor, 'empty anchor')
        replacement = ''.join(a[start:i] + b[k:l] + a[j:end])
        anchors.append((offsets[start], offsets[end], anchor, replacement))
    origin = base.index(old)
    previous = origin
    # Only the first anchor can start inside a line: every later one starts after a newline in `old`.
    for start, end, anchor, _ in anchors:
        require(find_line(base, anchor, previous, start > 0) == origin + start,
                'anchor is not the first occurrence on main')
        previous = origin + end
    if base.count(anchors[0][2]) != 1 or head.count(anchors[0][2]) != 1:
        raise PreWriteRefused('anchor 1 must be unique')
    base_lines, head_lines = lines(base), lines(head)
    equal_blocks = [op for op in opcodes(base_lines, head_lines) if op[0] == 'equal']
    base_offsets, head_offsets = [0], [0]
    for source, positions in ((base_lines, base_offsets), (head_lines, head_offsets)):
        for line in source:
            positions.append(positions[-1] + len(line))
    located, cursor = [], 0
    for left, right, anchor, replacement in anchors:
        start = find_line(head, anchor, cursor, left > 0)
        require(start >= 0, 'edit site missing at head')
        cursor = start + len(anchor)
        require(any(base_offsets[i] <= origin + left and origin + right <= base_offsets[j]
                    and start == head_offsets[k] + origin + left - base_offsets[i]
                    and cursor <= head_offsets[l] for _, i, j, k, l in equal_blocks),
                'anchor does not map to its base equal block')
        located.append((start, cursor, replacement))
    start, end = located[0][0], located[-1][1]
    head_old = head[start:end]
    head_new = head_old
    for left, right, replacement in reversed(located):
        head_new = head_new[:left - start] + replacement + head_new[right - start:]
    return head_old, head_new


def unique_keys(pairs, name='pair file'):
    """A repeated key would let a reader approve the first value while the parser keeps the last."""
    value = dict(pairs)
    require(len(value) == len(pairs), name + ' repeats a JSON key')
    return value


def site_kept(base, mutant, head, head_mutant):
    """Replay each base edit on the head lines it maps to through lines the PR left equal.

    Compare text, because difflib may assign an edit to either copy of two identical adjacent lines.
    """
    base_lines, head_lines, mutant_lines = lines(base), lines(head), lines(mutant)
    blocks = [op for op in opcodes(base_lines, head_lines) if op[0] == 'equal']
    edits = [op for op in opcodes(base_lines, mutant_lines) if op[0] != 'equal']
    # An insertion on a boundary between two equal blocks maps to both block edges.
    choices = [sorted({hk + i - bi for _, bi, bj, hk, _ in blocks if bi <= i <= j <= bj}) for _, i, j, _, _ in edits]
    for starts in itertools.product(*choices):
        replayed = head_lines[:]
        for start, (_, i, j, k, l) in sorted(zip(starts, edits), reverse=True):
            replayed[start:start + j - i] = mutant_lines[k:l]
        if ''.join(replayed) == head_mutant:
            return True
    return False


def repository_path(value):
    path = PurePosixPath(value)
    return not path.is_absolute() and value == path.as_posix() and '..' not in path.parts and bool(path.parts)


def frozen_bytes(path, digest, name):
    """Read a frozen file; the admission record binds a packet's path and digest, and the packet binds its decision."""
    require(isinstance(path, str) and os.path.isabs(path) and os.path.realpath(path) == path,
            name + ' must be absolute and canonical')
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
        info = os.fstat(handle.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o222,
                name + ' must be a regular read-only file with one link')
        data = handle.read(PAIR_BYTES + 1)
    require(len(data) <= PAIR_BYTES, name + ' exceeds 1 MiB')
    require(hashlib.sha256(data).hexdigest() == digest, name + ' SHA-256 differs')
    return data


def resolves_to(root, named, row_file):
    """Resolve a repository-relative path strictly; a path the system cannot resolve names no file.

    ValueError covers a NUL byte and a lone surrogate; RuntimeError covers a link loop before Python 3.13.
    """
    try:
        return (root / named).resolve(strict=True) == Path(row_file) and os.path.samefile(root / named, row_file)
    except (OSError, RuntimeError, ValueError):
        return False


def frozen_rows(path, digest, row_file, root, row_id, name):
    """The packet names the row file by the `--row-file` path or by a repository-relative path to the same real file."""
    value = json.loads(frozen_bytes(path, digest, name).decode('utf-8'),
                       object_pairs_hook=lambda pairs: unique_keys(pairs, name))
    named = value.get('row_file') if isinstance(value, dict) else None
    require(isinstance(value, dict) and isinstance(value.get('rows'), list)
            and (named == row_file or isinstance(named, str) and repository_path(named)
                 and resolves_to(root, named, row_file)),
            name + ' must name this row file')
    return value, [entry for entry in value['rows'] if isinstance(entry, dict) and entry.get('id') == row_id]


def exact_pair(path, digest, row_file, root, row_id):
    """Read the frozen head pair for one row."""
    _, entries = frozen_rows(path, digest, row_file, root, row_id, 'pair file')
    require(len(entries) == 1 and entries[0].keys() == {'id', 'old', 'new'}
            and isinstance(entries[0]['old'], str) and isinstance(entries[0]['new'], str),
            'pair file must hold one id, old and new entry for the row')
    return entries[0]['old'], entries[0]['new']


def adapt_packet(path, digest, row_file, root, row_id):
    """Read the CoC-approved fields for one row and verify the frozen decision and the optional frozen review.

    The optional `head` (the decided head) and `tests` (the designated test files) let the decision outlive main merges.
    """
    value, entries = frozen_rows(path, digest, row_file, root, row_id, 'adapt packet')
    decision, review = value.get('decision'), value.get('review')
    require(value.keys() - {'review', 'head', 'tests'} == {'row_file', 'decision', 'rows'}
            and ('head' in value) == ('tests' in value)
            and all(isinstance(item, dict) and item.keys() == {'path', 'sha256'}
                    for item in (decision, *(() if 'review' not in value else (review,))))
            and all(isinstance(entry, dict) and {'id', 'old', 'new'} <= entry.keys() <= ADAPT_KEYS
                    for entry in value['rows']), 'adapt packet has unknown or missing keys')
    require(len(entries) == 1, 'adapt packet must hold one entry for the row')
    fields = {key: entry for key, entry in entries[0].items() if key != 'id'}
    expect = fields.get('expect', 1)
    require(type(expect) is int and expect >= 1 and fields['old'] != fields['new']
            # An empty `new` carries a deletion mutant; the non-empty `old` keeps it a real change.
            and all(isinstance(fields[key], str) and (fields[key] or key == 'new') for key in fields.keys() - {'expect'}),
            'adapt packet holds an invalid value')
    carry = None
    if 'head' in value:
        head, tests = value['head'], value['tests']
        require(isinstance(head, str) and FULL_SHA.fullmatch(head) and isinstance(tests, list) and tests
                and all(isinstance(test, str) and repository_path(test) for test in tests)
                and len(set(tests)) == len(tests), 'adapt packet holds an invalid value')
        carry = head, tests
    frozen_bytes(decision['path'], decision['sha256'], 'decision file')
    if review is None:
        return fields, decision['sha256'], None, carry
    require(review['path'] != decision['path'] and review['sha256'] != decision['sha256'],
            'the review file must differ from the decision file')
    text = frozen_bytes(review['path'], review['sha256'], 'review file').decode('utf-8', 'replace')
    return fields, decision['sha256'], ' '.join(text.split()), carry


def adapt_need(row, fields, base, head):
    """Admit the adapt route for any packet that writes more than the plain re-anchor route would.

    The same-mutant derivation refuses because the site is gone, moved or rewritten; or the packet writes another
    mutant, for example a new `new` at an unchanged site; or it writes the same mutant and changes the designated test,
    failure text or claim. Return whether the mutant is unchanged. Compare with the base row, so a rerun after the committed
    write admits.
    """
    try:
        pair = derive(row['old'], row['new'], base, head)[:2]
    except PreWriteRefused:
        return False
    except Refused as error:
        if str(error) in ADAPT_NEEDS:
            return False
        raise
    # Compare the mutated head texts: a smaller pair can write the same mutant as the derived pair.
    if head.replace(fields['old'], fields['new'], 1) != head.replace(*pair, 1):
        return False
    require(any(fields[key] != row.get(key) for key in ADAPT_METADATA & fields.keys())
            and ('expect' not in fields or fields['expect'] == row.get('expect')),
            'the same mutant re-anchors at head; use the plain re-anchor route')
    return True


def derive(old, new, base, head, pair=None):
    """Use the frozen head pair when given; otherwise derive it from anchors that the PR left unchanged."""
    require(base.count(old) == 1, 'base old count must be 1')
    a, b = lines(old), lines(new)
    edits = [op for op in opcodes(a, b) if op[0] != 'equal']
    require(edits, 'missing mutant hunk')
    if pair is None:
        head_old, head_new = anchored(old, base, head, a, b, edits)
    else:
        head_old, head_new = pair
        if head.count(head_old) != 1:
            raise PreWriteRefused('pair old must be unique at head')
    require(head.count(head_old) == 1, 'head old count must be 1')
    mutant, head_mutant = base.replace(old, new, 1), head.replace(head_old, head_new, 1)
    require(hunks(base, mutant) == hunks(head, head_mutant), 'whole-file mutant hunks differ')
    # The anchor route maps its anchors through equal lines; a pair needs the same proof for its site.
    require(pair is None or site_kept(base, mutant, head, head_mutant), 'mutant site moved')
    return head_old, head_new, len(edits)


@contextmanager
def staged_bytes(path, data, mode, held=None):
    """Stage the bytes beside the path; `held` receives a descriptor that stays open until the stage ends."""
    staged = path.with_name('.row-reanchor-' + uuid.uuid4().hex)
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            if held is not None:
                held.append(os.dup(handle.fileno()))
        require(staged.read_bytes() == data, 'staged write read-back differs')
        yield staged
    finally:
        try:
            staged.unlink(missing_ok=True)
        finally:
            for kept in held or ():
                os.close(kept)


@contextmanager
def folder_lock(folder):
    # A replace gives the row file a new inode, so runs with separate record locks order on its folder.
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def receipt_directory(path):
    """Make the receipt directory the working directory through descriptors that follow no link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    search = flags | getattr(os, 'O_PATH', 0)  # a parent may grant search without read
    home = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    descriptors = [os.open('/', search)]
    try:
        for part in path.parts[1:-1]:
            descriptors.append(os.open(part, search, dir_fd=descriptors[-1]))
        try:
            os.mkdir(path.name, 0o700, dir_fd=descriptors[-1])
            created = True
        except FileExistsError:
            created = False
        descriptors.append(os.open(path.name, flags, dir_fd=descriptors[-1]))
        if created:
            os.fchmod(descriptors[-1], 0o700)
        os.fchdir(descriptors[-1])
        yield
    finally:
        os.fchdir(home)
        for descriptor in (home, *descriptors):
            os.close(descriptor)


@contextmanager
def record_lock(path):
    try:
        path.parent.mkdir(mode=0o700)
    except FileExistsError:
        require(path.parent.is_dir() and not path.parent.is_symlink(), 'invalid record directory')
    else:
        path.parent.chmod(0o700)

    # Keep a separate inode so replacing the record never replaces the lock.
    lock = path.with_suffix('.lock')
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(descriptor, 'r+b') as handle:
        metadata = os.fstat(handle.fileno())
        require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1, 'invalid authorization record lock')
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def merge_record(path, identity, entry, check_before_replace, named=None):
    rows = {}
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        pass
    else:
        require(stat.S_ISREG(metadata.st_mode), 'invalid authorization record file')
        prior = json.loads(path.read_bytes())
        require(isinstance(prior, dict), 'invalid authorization record')
        if all(prior.get(key) == value for key, value in identity.items()):
            require(prior.get('schema') == 1 and isinstance(prior.get('rows'), list),
                    'invalid authorization record')
            rows = {(row['row_file'], row['row_id']): row for row in prior['rows']}
    rows[entry['row_file'], entry['row_id']] = entry
    data = (json.dumps({'schema': 1, **identity, 'rows': list(rows.values())}) + '\n').encode('utf-8')
    held = []
    with staged_bytes(path, data, 0o600, *(() if named is None else (held,))) as record_stage:
        check_before_replace('staged write')
        os.replace(record_stage, path)
        # The open descriptor keeps the written inode, so a file or link put at the named path later is another file.
        require(named is None or os.path.samestat(os.fstat(held[0]), os.lstat(named)),
                'record path must name the written record')


def run(args):
    adapt_digest = getattr(args, 'adapt_sha256', None)
    require((getattr(args, 'adapt', None) is None) == (adapt_digest is None), 'adapt packet and its SHA-256 go together')
    require(adapt_digest is None or all(getattr(args, name, None) is None
                                        for name in ('pairs', 'pairs_sha256', 'restoration')),
            'adapt excludes pairs and restoration')
    row_file = Path(args.row_file)
    require(row_file.is_absolute() and stat.S_ISREG(row_file.lstat().st_mode)
            and row_file.resolve() == row_file, 'row file must be absolute, regular and canonical without links')

    receipt = getattr(args, 'receipt_dir', None)
    program = 'git'
    if receipt is not None:
        # The tool enters the receipt directory later, so a relative PATH entry resolves to the program here.
        program = shutil.which('git')
        require(program is not None, 'git executable not found')
        if not os.path.isabs(program):
            program = os.path.join(os.getcwd(), program)  # unnormalized: `link/..` keeps its meaning

    # Keep pre-write checks local and suppress trace files, including configured Trace2 targets.
    git_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_TRACE')}
    git_env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='',
                   GIT_TRACE2='0', GIT_TRACE2_EVENT='0', GIT_TRACE2_PERF='0')

    def git(operation, *words, not_ancestor=None):
        try:
            return subprocess.run([program, '--no-replace-objects', '-c', 'core.fsmonitor=false', '-C',
                                   str(row_file.parent), *words],
                                  check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env).stdout
        except subprocess.CalledProcessError as error:
            # `merge-base --is-ancestor` exits 1 for "no"; `merge-file` exits with its conflict count, below 128.
            if not_ancestor is not None and 0 < error.returncode < 128:
                raise Refused(not_ancestor) from None
            raise Refused(f'{operation} (Git exit {error.returncode})') from None

    def commit_sha(operation, ref):
        return git(operation, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()

    root = Path(git('find worktree root', 'rev-parse', '--show-toplevel').decode().strip()).resolve()
    relative = row_file.relative_to(root).as_posix()
    require(repository_path(args.subject), 'subject must be repository-relative')
    lane = git('read lane branch', 'branch', '--show-current').decode().rstrip('\n')
    require(lane, 'lane branch required')
    base_sha = commit_sha('resolve base commit', args.base)
    head_sha = commit_sha('resolve head commit', args.head)
    require(head_sha == git('read HEAD', 'rev-parse', 'HEAD').decode().strip(), 'head must equal HEAD')
    enter_receipts = nullcontext()
    if receipt is None:
        record = Path(git('find record path', 'rev-parse', '--path-format=absolute', '--git-path',
                          'ship/row-auth.json').decode().rstrip('\n'))
        stored = record
    else:
        # A lane that may write only inside its workspace keeps the record and its lock there.
        receipt_dir = Path(receipt)
        require(receipt_dir.is_absolute() and '..' not in receipt_dir.parts and receipt == receipt_dir.as_posix()
                and os.path.realpath(receipt) == receipt, 'receipt directory must be absolute and canonical')
        record = receipt_dir / 'row-auth.json'
        # Record I/O is relative to the entered directory, so a link that appears in the path later redirects nothing.
        enter_receipts, stored = receipt_directory(receipt_dir), Path(record.name)

    def blob(operation, sha, path):
        return git(operation, 'cat-file', 'blob', sha + ':' + path)

    original = row_file.read_bytes()
    require(original == blob('read head row blob', head_sha, relative), 'working row file differs from head')
    text = original.decode('utf-8')
    base_row = blob('read base row blob', base_sha, relative)
    base_text = base_row.decode('utf-8')
    restoration_fields = {}
    if args.restoration is not None:
        restoration = commit_sha('resolve restoration commit', args.restoration)
        git('check restoration ancestry', 'merge-base', '--is-ancestor', restoration, head_sha,
            not_ancestor='restoration must be HEAD or an ancestor of HEAD')
        parents = git('read restoration parents', 'rev-list', '--parents', '-n', '1', restoration).decode().split()
        require(len(parents) == 2, 'restoration must have exactly one parent')
        restoration_parent = parents[1]
        git('check base ancestry', 'merge-base', '--is-ancestor', base_sha, restoration_parent,
            not_ancestor='merge base must be an ancestor of the restoration parent')
        reason = 'restoration commit must change only the row file'
        changes = git('read restoration diff', 'diff-tree', '-r', '--raw', '--no-commit-id', '--no-renames', '-z',
                      restoration_parent, restoration).split(b'\0')
        path = relative.encode('utf-8')
        require(len(changes) == 3 and changes[1] == path and changes[2] == b'', reason)
        old_mode, mode, _, _, status = changes[0].split()
        base_entry = git('read base row entry', 'ls-tree', '--full-tree', '-z', base_sha, '--', ':(literal)' + relative)
        require(mode in (b'100644', b'100755') and base_entry.startswith(mode + b' blob ')
                and base_entry.endswith(b'\t' + path + b'\0')
                and (status, old_mode) in ((b'A', b':000000'), (b'M', b':' + mode)), reason)
        start_text = '' if status == b'A' else blob('read restoration parent row blob', restoration_parent,
                                                   relative).decode('utf-8')
        restored_text = blob('read restoration row blob', restoration, relative).decode('utf-8')
        restoration_fields = {'restoration': restoration, 'restoration_parent': restoration_parent,
                              **restoration_check(base_text, start_text, restored_text, args.row_id)}
    adapt = None if adapt_digest is None else adapt_packet(args.adapt, adapt_digest, args.row_file, root, args.row_id)
    written = ('old', 'new') if adapt is None else tuple(adapt[0])
    base_values, base_fields, base_extent = row_statements(base_text, args.row_id, adapt is not None)
    head_values, head_fields, _ = row_statements(text, args.row_id, adapt is not None)
    require(base_values['file'] == head_values['file'] == args.subject, 'subject mismatch')
    if adapt is not None and adapt[0].get('claim', base_values['claim']) != base_values['claim']:
        # The independent not-weaker review in the packet must name the claim delta: each claim at its own place.
        review = adapt[2] or ''
        claims = (' '.join(str(claim).split()) for claim in (base_values['claim'], adapt[0]['claim']))
        for claim in sorted(claims, key=len, reverse=True):
            require(adapt[2] is not None and claim in review, 'a claim change needs a review that names the old and new claim')
            review = review.replace(claim, '\0', 1)
    require([field[2] for key, field in base_fields.items() if key not in written]
            == [field[2] for key, field in head_fields.items() if key not in written], 'frozen row statements differ')

    def subject_text(operation, sha):
        return blob(operation, sha, args.subject).decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')

    base = subject_text('read base subject blob', base_sha)
    head = subject_text('read head subject blob', head_sha)
    digest = getattr(args, 'pairs_sha256', None)
    require((getattr(args, 'pairs', None) is None) == (digest is None), 'pair file and its SHA-256 go together')
    if adapt is None:
        pair = None if digest is None else exact_pair(args.pairs, digest, args.row_file, root, args.row_id)
        old, new, count = derive(base_values['old'], base_values['new'], base, head, pair)
        values, expect, unchanged = {'old': old, 'new': new}, head_values.get('expect', 1), True
    else:
        unchanged = adapt_need(base_values, adapt[0], base, head)
        values = adapt[0]
        old, new, expect = values['old'], values['new'], values.get('expect', head_values.get('expect', 1))
        require(head.count(old) == expect, 'head old count must equal expect')
        mutant = head.replace(old, new, 1)
        require(mutant != head, 'mutant leaves the head unchanged')
        count = len(hunks(head, mutant))
    source = lines(text)
    replacements, added = [], []
    for key, value in values.items():
        encoded = str(value) if key == 'expect' else basic(value) if adapt is None else toml_string(value)
        if key not in head_fields:
            added.append(key + ' = ' + encoded)
            continue
        start, end, statement = head_fields[key]
        prefix = re.match(r'''[ \t]*(?:KEY|"KEY"|'KEY')[ \t]*=[ \t]*'''.replace('KEY', key), statement)
        require(prefix is not None, 'unsupported key prefix')
        if head_values[key] == value:
            continue
        ending = '\r\n' if statement.endswith('\r\n') else '\n' if statement.endswith('\n') else ''
        replacements.append((start, end, prefix[0] + encoded + ending))
    changed = len(replacements) + len(added)
    if added:
        # A key after a child table header would belong to that child table, so add keys after the last row key.
        last = max(end for key, (_, end, _) in head_fields.items() if not key.startswith('nested:'))
        require(source[last - 1].endswith('\n'), 'row ends without a newline')
        ending = '\r\n' if source[last - 1].endswith('\r\n') else '\n'
        replacements.append((last, last, ''.join(line + ending for line in added)))
    edited = source[:]
    for start, end, statement in sorted(replacements, reverse=True):
        edited[start:end] = [statement]
    edited_text = ''.join(edited)
    before, after = tomllib.loads(text), tomllib.loads(edited_text)
    targets = [row for row in after['row'] if row.get('id') == args.row_id]
    require(len(targets) == 1 and all(key in targets[0] and targets[0][key] == value for key, value in values.items()),
            'edited row mismatch')
    for key in values:
        if key in head_values:
            targets[0][key] = head_values[key]
        else:
            del targets[0][key]
    require(before == after, 'other TOML values differ')
    _, edited_fields, edited_extent = row_statements(edited_text, args.row_id, adapt is not None)

    def without_written(value, fields):
        kept = lines(value)
        for start, end, _ in sorted((fields[key] for key in values if key in fields), reverse=True):
            del kept[start:end]
        return ''.join(kept)

    require(without_written(text, head_fields) == without_written(edited_text, edited_fields),
            'bytes outside written statements differ')

    def object_id(operation, revision, path):
        return git(operation, 'rev-parse', '--verify', '--end-of-options', revision + ':' + path).decode().strip()

    def carried(decided_head, tests):
        """Admit a decision frozen at an earlier head when every later first-parent commit merged a base commit with a
        clean merge of the subject or left the subject unchanged, and the row and designated tests match the decided head.
        """
        decided = commit_sha('resolve decision head', decided_head)
        git('check decision head ancestry', 'merge-base', '--is-ancestor', decided, head_sha,
            not_ancestor='decision head is not an ancestor of head')
        walk = [line.split() for line in git('list commits after the decision head', 'rev-list', '--first-parent',
                                             '--parents', decided + '..' + head_sha).decode().splitlines()]
        require(not walk or walk[-1][1] == decided, 'decision head is not on the first-parent chain of head')
        for commit, *parents in walk:
            require(len(parents) <= 2, 'a commit after the decision head has more than two parents')
            if len(parents) == 1:
                require(object_id('read later subject blob', commit, args.subject)
                        == object_id('read later subject blob', parents[0], args.subject),
                        'a commit after the decision head changes the subject')
                continue
            git('check merged base commit', 'merge-base', '--is-ancestor', parents[1], base_sha,
                not_ancestor='a merge after the decision head must merge a base commit')
            bases = git('find the merge base', 'merge-base', '--all', *parents).decode().split()
            require(len(bases) == 1, 'a merge after the decision head has more than one merge base')
            # Merge only the subject, so a conflict elsewhere or a configured merge driver changes nothing here.
            inputs = [object_id('read merge input subject blob', revision, args.subject)
                      for revision in (parents[0], bases[0], parents[1])]
            merged = git('merge the subject again', 'merge-file', '-p', '--object-id', *inputs,
                         not_ancestor='a merge after the decision head has a conflict in the subject')
            require(merged == blob('read merge subject blob', commit, args.subject),
                    'a merge after the decision head changes the subject beyond the clean merge')
        _, decided_fields, _ = row_statements(blob('read decision head row blob', decided, relative).decode('utf-8'),
                                              args.row_id, True)
        require([field[2] for key, field in decided_fields.items() if key not in written]
                == [field[2] for key, field in head_fields.items() if key not in written],
                'the row changed since the decision head')
        for test in tests:
            require(object_id('read decision head test blob', decided, test)
                    == object_id('read head test blob', head_sha, test),
                    'a designated test file changed since the decision head')
        return {'decision_head': decided, 'subject_blob_decided': object_id('read decision head subject blob', decided,
                                                                            args.subject),
                'subject_blob_head': object_id('read head subject blob', head_sha, args.subject)}

    result = edited_text.encode('utf-8')
    adapt_fields = {}
    if adapt is not None:
        object_format = git('read object format', 'rev-parse', '--show-object-format').decode().strip()

        def blob_id(data):
            return hashlib.new(object_format, b'blob %d\0' % len(data) + data).hexdigest()

        adapt_fields = {'adapt_sha256': adapt_digest, 'decision_sha256': adapt[1],
                        'row_blob_before': blob_id(base_row), 'row_blob_after': blob_id(result)}
        if adapt[3] is not None:
            adapt_fields.update(carried(*adapt[3]))
    entry = {'row_file': relative, 'row_id': args.row_id, 'subject': args.subject,
             **({} if adapt is None else {'kind': 'adapt'}),
             'expected_count': expect, 'head_old_count': head.count(old),
             'hunk_count': count, 'mutant_unchanged': unchanged, 'changed_statements': changed,
             'base_lines': base_extent, 'lines': edited_extent, **restoration_fields,
             **({} if digest is None else {'pairs_sha256': digest}), **adapt_fields}
    identity = {'lane': lane, 'base': base_sha, 'head': head_sha}

    def check_worktree(phase):
        require(git('recheck lane branch', 'branch', '--show-current').decode().rstrip('\n') == lane,
                'lane branch changed during ' + phase)
        require(git('recheck HEAD', 'rev-parse', 'HEAD').decode().strip() == head_sha,
                'HEAD changed during ' + phase)
        require(row_file.read_bytes() == original, 'row file changed during ' + phase)

    with folder_lock(row_file.parent), enter_receipts, record_lock(stored):
        check_worktree('derivation')
        if replacements:
            mode = stat.S_IMODE(row_file.stat().st_mode)
            with staged_bytes(row_file, result, mode) as stage:
                check_worktree('staged write')
                os.replace(stage, row_file)
            record_output = 'none'
        else:
            merge_record(stored, identity, entry, check_worktree, None if stored is record else record)
            record_output = str(record)
    print('PASS')
    for key, value in {'schema': 1, **identity, **entry, 'base_span_lines': len(lines(base_values['old'])),
                       'head_span_lines': len(lines(old)), 'tomllib': 'PASS', 'record': record_output}.items():
        print(key + '=' + (value if isinstance(value, str) and value.isprintable() else json.dumps(value)))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused('invalid arguments')


def main():
    try:
        parser = Parser(allow_abbrev=False, add_help=False)
        for name in ('row-file', 'row-id', 'subject', 'base', 'head'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--restoration')
        parser.add_argument('--pairs')
        parser.add_argument('--pairs-sha256')
        parser.add_argument('--adapt')
        parser.add_argument('--adapt-sha256')
        parser.add_argument('--receipt-dir')
        run(parser.parse_args())
        return 0
    except PreWriteRefused as error:
        print('REFUSED: ' + str(error))
        print('attempt=pre-write-refusal')
    except Refused as error:
        print('REFUSED: ' + str(error))
    except Exception as error:
        print('REFUSED: ' + type(error).__name__)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())

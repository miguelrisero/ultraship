#!/usr/bin/env python3
"""Resolve the conflict blocks of protected mutation row files in an origin/main merge, with one choice per block.

`list` prints each block's row IDs. `apply` writes one row file with `ours`, `theirs` or `both` per block; `both` keeps
the complete tables of both sides. Across the file, `apply` keeps every parent ID and merges only byte-identical copies.
It refuses differing copies, repeats within a parent, and IDs shared with a sibling row file unless origin/main's file
already shares them with origin/main's sibling of that name. A sibling row file that cannot be read refuses `apply`.
`custody` writes and stages one frozen CoC result for the verified merge parents.
Output holds counts, yes/no, choices, SHA-256 digests and the row IDs of the parent commits only, never row text.
Threat model: one writer per worktree, as the lane route requires; the folder lock serializes the row tools, and Git's
index lock keeps each index write whole. A second Git process writing the same index during a run is outside this
model: the re-checks narrow that window but do not close it, and step 7 reviews the result at the exact head.
"""
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys
import tomllib

try:  # `python3 -I` keeps this folder out of sys.path, so load the shared helpers by path.
    _spec = importlib.util.spec_from_file_location('row_reanchor', Path(__file__).resolve().with_name('row_reanchor.py'))
    reanchor = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(reanchor)
    lines, staged_bytes, folder_lock = reanchor.lines, reanchor.staged_bytes, reanchor.folder_lock
except Exception:  # main refuses with a fixed line
    reanchor = None

KINDS = ('row', 'hand_run', 'retired')
SAFE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@+-]*')
DIGEST = re.compile(r'[0-9a-f]{64}')
HUNK = re.compile(r'([1-9][0-9]*)=(ours|theirs|both)')
ROW_FILE = re.compile(r'/tests/mutation/[^/]+\.toml\Z')
MARKER_LINE = re.compile(rb'^(?:<{7,}|\|{7,}|={7,}|>{7,})', re.M)
STYLES = ('merge', 'diff3', 'zdiff3')
REASONS = frozenset((
    'invalid arguments', 'row file must be an absolute canonical tests/mutation TOML file', 'repeated row file',
    'git command failed', 'HEAD must be on a lane branch', 'replace refs present', 'origin/main missing',
    'MERGE_HEAD must name origin/main alone', 'merge base is not unique', 'row file is not unmerged',
    'index stages differ from the merge commits', 'parent holds marker-like lines', 'no conflict blocks',
    'working file differs from the Git conflict image', 'malformed conflict markers', 'row file is not UTF-8',
    'row file does not parse', 'unsupported table header', 'conflict outside row tables', 'row without id',
    'unsafe row id', 'unverified row id', 'row file digest differs', 'hunk choices do not match blocks',
    'repeated hunk', 'mixed choices in one table span', 'row id differs on both sides', 'row table ends without a newline',
    'result does not parse', 'table inventory differs from the parsed document', 'emitted table differs from its side',
    'duplicate row id', 'row id dropped', 'sibling row file unreadable', 'row file changed during apply', 'write failed',
    'custody decision invalid', 'custody parents differ', 'custody result invalid', 'internal error'))


class Refused(Exception):
    def __init__(self, reason, **fields):
        super().__init__(reason)
        self.fields = fields


def require(condition, reason, **fields):
    if not condition:
        raise Refused(reason, **fields)


def field(name, value):
    if isinstance(value, bool):
        value = 'yes' if value else 'no'
    elif isinstance(value, list):
        require(all(isinstance(item, str) and SAFE_ID.fullmatch(item) for item in value), 'unsafe row id')
        value = ','.join(value)
    return f'{name}={value}'


def units(text):
    """Split TOML text into [kind, id, start, end] units over its lines.

    A unit is a table header with its statements and the blank or comment lines before the header; lines after the
    last statement belong to the last unit. Kind None marks root keys and other tables. Statements are read whole,
    so string contents never become headers.
    """
    source = lines(text)
    found, pending, index = [[None, None, 0, 0]], None, 0
    while index < len(source):
        if not source[index].strip() or source[index].lstrip().startswith('#'):
            pending = index if pending is None else pending
            index += 1
            continue
        start = index
        while True:
            index += 1
            try:
                parsed = tomllib.loads(''.join(source[start:index]))
                break
            except tomllib.TOMLDecodeError:
                require(index < len(source), 'row file does not parse')
        boundary, pending = start if pending is None else pending, None
        if source[start].lstrip().startswith('['):
            kind = next((name for name in KINDS if parsed == {name: [{}]}), None)
            require(kind or not set(KINDS) & parsed.keys(), 'unsupported table header')
            found[-1][3] = boundary
            found.append([kind, None, boundary, 0])
        elif found[-1][0] and 'id' in parsed:
            found[-1][1] = parsed['id']
    found[-1][3] = len(source)
    return [unit for unit in found if unit[2] < unit[3]]


def inventory(text, strict=True):
    """Return the units after matching their kinds, IDs and order with tomllib's document."""
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        require(not strict, 'result does not parse')
        return units(text), None
    found = units(text)
    for kind in KINDS:
        tables = document.get(kind, [])
        require(isinstance(tables, list) and [table.get('id') if isinstance(table, dict) else table for table in tables]
                == [unit[1] for unit in found if unit[0] == kind], 'table inventory differs from the parsed document')
    return found, document


def verify(found, verified, advisory=False):
    """Require one safe string ID on every row table, and only IDs that a parent commit defines as a table ID.

    The advisory base rendering may hold a table without an ID, because zdiff3 hoists lines out of a base section.
    """
    for kind, key, _, _ in found:
        if kind and (key is not None or not advisory):
            require(key is not None, 'row without id')
            require(isinstance(key, str) and SAFE_ID.fullmatch(key), 'unsafe row id')
            require(key in verified, 'unverified row id')


def table_ids(document):
    """Count the string IDs of a parsed document's row, hand_run and retired tables."""
    return Counter(table['id'] for kind in KINDS if isinstance(document.get(kind), list)
                   for table in document[kind] if isinstance(table, dict) and isinstance(table.get('id'), str))


def table_text(source, unit):
    """Keep the complete UTF-8 slice, including blank lines, comments and line endings."""
    return ''.join(source[unit[2]:unit[3]])


def ids(found):
    return [unit[1] for unit in found if unit[1] is not None]


class Rendering:
    """The conflict image with every block set to one side, and the line maps between the two."""

    def __init__(self, source, blocks, side, advisory=False):
        self.lines, self.ranges, self.origin, self.at, self.blocks = [], [], [], {}, blocks
        cursor = 0
        for number, block in enumerate(blocks + [None]):
            stop = len(source) if block is None else block['start']
            for index in range(cursor, stop):
                self.at[index] = len(self.lines)
                self.lines.append(source[index])
                self.origin.append((index, None))
            if block is None:
                break
            self.at[block['start']] = start = len(self.lines)
            for line in block[side]:
                self.lines.append(line)
                self.origin.append((None, number))
            self.ranges.append((start, len(self.lines)))
            cursor = block['end']
        self.at[len(source)] = len(self.lines)
        self.size = len(source)
        try:
            self.units = inventory(''.join(self.lines), strict=False)[0]
        except Refused:
            if not advisory:
                raise
            self.units = []  # zdiff3 can hoist lines out of a base section, so base IDs are advisory

    def image_start(self, index):
        if index == len(self.lines):
            return self.size
        line, block = self.origin[index]
        return line if block is None else self.blocks[block]['start']

    def image_end(self, index):
        if index == 0:
            return 0
        line, block = self.origin[index - 1]
        return line + 1 if block is None else self.blocks[block]['end']

    def touched(self, start, end):
        return [unit for unit in self.units
                if (unit[2] < end and unit[3] > start if start < end else unit[2] < start < unit[3])]

    def within(self, start, end):
        return [unit for unit in self.units if self.at[start] <= unit[2] and unit[3] <= self.at[end]]


def enclosing(block, blocks, sides):
    """Widen a block to the image range of every table it touches on either side, and of every block in that range."""
    start, end = block['start'], block['end']
    while True:
        wide = [start, end]
        for side in sides:
            for unit in side.touched(side.at[start], side.at[end]):
                wide = [min(wide[0], side.image_start(unit[2])), max(wide[1], side.image_end(unit[3]))]
        for other in blocks:
            if other['start'] < wide[1] and other['end'] > wide[0]:
                wide = [min(wide[0], other['start']), max(wide[1], other['end'])]
        if wide == [start, end]:
            return start, end
        start, end = wide


def read_regular(path):
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
            return handle.read() if stat.S_ISREG(os.fstat(handle.fileno()).st_mode) else None
    except OSError:
        return None


def git_in(folder):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_TRACE')}
    env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_TRACE2='0', GIT_TRACE2_EVENT='0', GIT_TRACE2_PERF='0')

    def git(*words, codes=(0,), input=b'', failure='git command failed'):
        try:
            done = subprocess.run(['git', '--no-replace-objects', '--literal-pathspecs', '-c', 'core.fsmonitor=false',
                                   '-C', str(folder), *words], input=input, capture_output=True, env=env, timeout=120)
        except (OSError, subprocess.SubprocessError):
            raise Refused('git command failed') from None
        require(done.returncode in codes, failure)
        return done.stdout
    return git


def analyze(path, custody=False):
    """Prove that the file is Git's unedited conflict image of the origin/main merge, then map its blocks to tables."""
    root = os.fsdecode(git_in(path.parent)('rev-parse', '--show-toplevel').rstrip(b'\n'))
    require(path.is_relative_to(root), 'git command failed')
    git, relative = git_in(root), path.relative_to(root).as_posix()
    branch = git('symbolic-ref', '-q', 'HEAD', codes=(0, 1)).strip()
    require(branch and branch != b'refs/heads/main', 'HEAD must be on a lane branch')
    require(not git('for-each-ref', '--count=1', '--format=%(refname)', 'refs/replace'), 'replace refs present')
    main = git('rev-parse', '--verify', '-q', 'refs/remotes/origin/main^{commit}', codes=(0, 1)).strip()
    require(main, 'origin/main missing')
    merge_path = os.fsdecode(git('rev-parse', '--path-format=absolute', '--git-path', 'MERGE_HEAD').rstrip(b'\n'))
    head, merge_head = b'HEAD', main
    if custody:
        head = git('rev-parse', '--verify', 'HEAD').strip()
        merge_head = git('rev-parse', '--verify', '-q', 'MERGE_HEAD^{commit}', failure='custody parents differ').strip()
        require(read_regular(merge_path) == merge_head + b'\n', 'custody parents differ')
        git('merge-base', '--is-ancestor', merge_head, main, failure='custody parents differ')
    else:
        require(read_regular(merge_path) == main + b'\n', 'MERGE_HEAD must name origin/main alone')
    bases = git('merge-base', '--all', head, merge_head).split()
    require(len(bases) == 1, 'merge base is not unique')
    stages = {}
    unmerged = git('ls-files', '-u', '-z', '--', relative)
    for entry in filter(None, unmerged.split(b'\0')):
        info, _, name = entry.partition(b'\t')
        mode, oid, stage = info.split()
        require(name == relative.encode() and stage not in stages, 'row file is not unmerged')
        stages[stage] = mode, oid
    require(stages.keys() == {b'1', b'2', b'3'}, 'row file is not unmerged')
    for stage, commit in ((b'1', bases[0]), (b'2', head), (b'3', merge_head)):
        mode, oid = stages[stage]
        require(mode in (b'100644', b'100755') and git('ls-tree', '-z', commit, '--', relative)
                == b'%s blob %s\t%s\0' % (mode, oid, relative.encode()), 'index stages differ from the merge commits')
    parents = {}  # a printed ID must name a table of a parent; reconstruction can expose string contents
    for stage in stages:
        blob = git('cat-file', 'blob', stages[stage][1])
        require(not MARKER_LINE.search(blob), 'parent holds marker-like lines')
        try:
            text = blob.decode('utf-8')
            parents[stage] = table_ids(tomllib.loads(text))
            if custody and stage in (b'2', b'3'):
                verified_inventory(text, parents[stage])
        except UnicodeDecodeError:
            raise Refused('row file is not UTF-8') from None
        except tomllib.TOMLDecodeError:
            raise Refused('row file does not parse') from None
    verified = set().union(*parents.values())
    attribute = git('check-attr', '-z', 'conflict-marker-size', '--', relative).split(b'\0')
    require(len(attribute) == 4 and attribute[1] == b'conflict-marker-size', 'git command failed')
    # Git uses 7 when the attribute is unspecified, unset or not positive; a size over 999 refuses as a differing image.
    size = int(attribute[2]) if re.fullmatch(rb'[1-9][0-9]{0,2}', attribute[2]) else 7
    data = read_regular(path)
    require(data is not None, 'row file must be an absolute canonical tests/mutation TOML file')
    require(re.search(rb'^<{%d}' % size, data, re.M), 'no conflict blocks')
    labels = re.compile(rb'^(<{%d}|\|{%d}|>{%d}) [^\r\n]*' % (size, size, size), re.M)
    image = labels.sub(rb'\1', data)
    oids = [stages[stage][1].decode() for stage in (b'2', b'1', b'3')]

    def images():
        for style in STYLES:
            yield git('-c', 'merge.conflictStyle=' + style, 'merge-file', '-p', '--marker-size', str(size),
                      '--object-id', *oids, codes=range(128))
        # `git merge` runs merge-ort with a histogram diff, which `git merge-file` lacks before Git 2.44.
        for style in STYLES:
            tree = git('-c', 'merge.conflictStyle=' + style, 'merge-tree', '--write-tree', '--no-messages',
                       b'--merge-base=' + bases[0], head, merge_head, codes=(0, 1)).split(b'\n', 1)[0]
            yield git('cat-file', 'blob', tree + b':' + relative.encode(), codes=(0, 128))
    require(any(labels.sub(rb'\1', merged) == image for merged in images()),
            'working file differs from the Git conflict image')
    # Renderings include clean edits from both sides. Only stages 2 and 3 supply the parent IDs.
    found = {'path': path, 'data': data, 'digest': hashlib.sha256(data).hexdigest(),
             'mode': stat.S_IMODE(os.lstat(path).st_mode),
             'parent_ids': parents[b'2'].keys() | parents[b'3'].keys(),
             'shared': parents[b'2'].keys() & parents[b'3'].keys(),
             'repeats': {key for stage in (b'2', b'3') for key, count in parents[stage].items() if count > 1},
             'main_shared': {pair for pair in main_sibling_ids(git, merge_head, relative) if pair[1] in parents[b'3']}}
    if custody:  # A frozen whole file needs the conflict proof, but no per-block renderings.
        return dict(found, git=git, relative=relative, head=head.decode(), merge_head=merge_head.decode(),
                    merge_path=merge_path, unmerged=unmerged, main_tip=merge_head == main)
    try:
        source = lines(data.decode('utf-8'))
    except UnicodeDecodeError:
        raise Refused('row file is not UTF-8') from None
    blocks = parse_blocks(source, size)
    require(blocks, 'no conflict blocks')
    ours, theirs = Rendering(source, blocks, 'ours'), Rendering(source, blocks, 'theirs')
    base = Rendering(source, blocks, 'base', advisory=True) if all(block['base'] is not None for block in blocks) else None
    for side in filter(None, (ours, theirs, base)):
        verify(side.units, verified, advisory=side is base)
    spans = [enclosing(block, blocks, (ours, theirs)) for block in blocks]
    for start, end in spans:
        require(all(unit[0] for side in (ours, theirs) for unit in side.within(start, end)), 'conflict outside row tables')
    return dict(found, source=source, blocks=blocks, ours=ours, theirs=theirs, base=base, spans=spans)


def parse_blocks(source, size):
    """Split the conflict image into blocks that hold their ours, base and theirs lines."""
    blocks, block, side = [], None, None
    following = {None: '<', 'ours': '|=', 'base': '=', 'theirs': '>'}
    for index, line in enumerate(source):
        body = line.rstrip('\r\n')
        mark = next((char for char in '<|=>' if body == char * size or char != '=' and body.startswith(char * size + ' ')),
                    None)
        if mark is None:
            require(not MARKER_LINE.match(body.encode()), 'malformed conflict markers')
            if block:
                block[side].append(line)
            continue
        require(mark in following[side], 'malformed conflict markers')
        if mark == '<':
            block, side = {'start': index, 'ours': [], 'base': None, 'theirs': [], 'markers': 0}, 'ours'
        elif mark == '|':
            block['base'], side = [], 'base'
        elif mark == '=':
            side = 'theirs'
        block['markers'] += 1
        if mark == '>':
            block['end'] = index + 1
            blocks.append(block)
            block, side = None, None
    require(block is None, 'malformed conflict markers')
    return blocks


def list_file(found):
    out = [field('file_sha256', found['digest']), field('blocks', len(found['blocks']))]
    ours, theirs, base = found['ours'], found['theirs'], found['base']
    for number, (block, span) in enumerate(zip(found['blocks'], found['spans'])):
        mine, other = ours.touched(*ours.ranges[number]), theirs.touched(*theirs.ranges[number])
        mine_ids, other_ids = ids(mine), ids(other)
        texts = {unit[1]: table_text(ours.lines, unit) for unit in mine}
        shared = texts.keys() & other_ids
        differing = {unit[1] for unit in other if unit[1] in shared and texts[unit[1]] != table_text(theirs.lines, unit)}
        out += [field('block', number + 1), field('lines', block['start'] + 1), field('markers', block['markers']),
                field('split', span != (block['start'], block['end'])),
                field('ours_ids', mine_ids), field('theirs_ids', other_ids),
                field('base_ids', ids(base.touched(*base.ranges[number])) if base else []),
                field('shared_ids', [key for key in mine_ids if key in shared]),
                field('differing_ids', [key for key in mine_ids if key in differing])]
    return out


def splice(source, replaced):
    """Apply ordered line replacements and verify every gap byte for byte."""
    pieces, cursor = [], 0
    for start, end, text in replaced:
        pieces += [''.join(source[cursor:start]), text]
        cursor = end
    result = ''.join(pieces + [''.join(source[cursor:])])
    offset, cursor = 0, 0
    for start, end, text in replaced:
        gap = ''.join(source[cursor:start])
        require(result[offset:offset + len(gap)] == gap, 'internal error')
        offset, cursor = offset + len(gap) + len(text), end
    require(result[offset:] == ''.join(source[cursor:]), 'internal error')
    return result


def verified_inventory(text, parent_ids):
    tables, document = inventory(text)
    verify(tables, parent_ids)
    return tables, document


def unique_tables(found, tables, **context):
    """Keep the first copy only when each parent supplies the ID once and the table bytes match."""
    kept, repeats, differing = {}, set(), set()
    for (_, key, start, _), text in tables:
        if key not in kept:
            kept[key] = (start, text)
        elif key not in found['shared']:
            repeats.add(key)
        elif kept[key][1] != text:
            differing.add(key)
    require(not repeats, 'duplicate row id', ids=sorted(repeats))
    require(not differing, 'row id differs on both sides', **context, ids=sorted(differing))
    return kept


def resolve(found, choices):
    """Build the resolved text and its report lines; raise before any write on a failed check."""
    blocks, source, ours, theirs = found['blocks'], found['source'], found['ours'], found['theirs']
    require(choices.keys() == set(range(1, len(blocks) + 1)), 'hunk choices do not match blocks')
    groups = []
    for start, end in sorted(span for number, span in enumerate(found['spans'], 1) if choices[number] == 'both'):
        if groups and start <= groups[-1][1]:  # join spans that overlap or touch
            groups[-1][1] = max(groups[-1][1], end)
        else:
            groups.append([start, end])
    replaced, emitted_by_block = [], {}
    for start, end in groups:
        members = [number for number, block in enumerate(blocks, 1) if start <= block['start'] < end]
        for number in members:
            require(choices[number] == 'both', 'mixed choices in one table span', block=number)
        emitted = unique_tables(found, (
            (unit, table_text(side.lines, unit)) for side in (ours, theirs) for unit in side.within(start, end)
        ), block=members[0])
        for index, (_, text) in enumerate(emitted.values()):
            require(text.endswith('\n') or index == len(emitted) - 1 and end == len(source),
                    'row table ends without a newline')
        replaced.append((start, end, ''.join(text for _, text in emitted.values())))
        emitted_by_block.update((number, emitted) for number in members)
    for number, block in enumerate(blocks, 1):
        if choices[number] != 'both':
            replaced.append((block['start'], block['end'], ''.join(block[choices[number]])))
    replaced.sort()
    result = splice(source, replaced)
    require(not MARKER_LINE.search(result.encode()), 'malformed conflict markers')
    after, document = verified_inventory(result, found['parent_ids'])
    # Separate spans, single-side choices and clean Git additions meet only in the assembled file.
    keys = ids(after)
    if len(keys) != len(set(keys)):
        result_lines = lines(result)
        kept = unique_tables(found, ((unit, table_text(result_lines, unit)) for unit in after if unit[0]))
        redundant = [(start, end, '') for kind, key, start, end in after if kind and start != kept[key][0]]
        result = splice(result_lines, redundant)
        after, document = verified_inventory(result, found['parent_ids'])
        require(ids(after) == list(kept), 'table inventory differs from the parsed document')
    result_lines, by_id, counts = lines(result), {}, {kind: 0 for kind in KINDS}
    for unit in after:
        if unit[0]:
            text = table_text(result_lines, unit)
            isolated = tomllib.loads(text)[unit[0]][0]
            require(isolated == document[unit[0]][counts[unit[0]]], 'table inventory differs from the parsed document')
            counts[unit[0]] += 1
            by_id[unit[1]] = text
    for emitted in emitted_by_block.values():
        for key, (_, table) in emitted.items():
            require(by_id.get(key) == table, 'emitted table differs from its side')

    out = []
    for number, block in enumerate(blocks, 1):
        choice = choices[number]
        kept, dropped, changed = list(emitted_by_block.get(number, ())), [], []
        if choice != 'both':
            win, lose = (ours, theirs) if choice == 'ours' else (theirs, ours)
            kept = [key for key in ids(win.touched(*win.ranges[number - 1])) if key in by_id]
            for unit in lose.touched(*lose.ranges[number - 1]):
                if unit[1] is None:
                    continue
                if unit[1] not in by_id:
                    dropped.append(unit[1])
                elif by_id[unit[1]] != table_text(lose.lines, unit):
                    changed.append(unit[1])
        out += [field('block', number), field('choice', choice), field('kept_ids', kept),
                field('dropped_ids', dropped), field('changed_ids', changed)]
    return result.encode('utf-8'), set(by_id), out + [field('outside_equal', True), field('parse', True)]


def file_ids(data):
    """Row IDs of a sibling row file; a file that is not UTF-8 or does not parse as TOML has none.

    A file with conflict markers does not parse. Marker-like lines inside a valid document's strings keep its IDs.
    """
    try:
        return table_ids(tomllib.loads(data.decode('utf-8'))) if data else set()
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return set()


def sibling_ids(path):
    """(file name, row ID) pairs of the other row files in the working tree folder.

    A regular row file that cannot be opened or read refuses, because its row IDs are unknown.
    """
    found = set()
    for entry in sorted(os.scandir(path.parent), key=lambda item: item.name):
        if not entry.name.endswith('.toml') or entry.name == path.name or not entry.is_file(follow_symlinks=False):
            continue
        data = read_regular(entry.path)
        require(data is not None, 'sibling row file unreadable')
        found |= {(entry.name, key) for key in file_ids(data)}
    return found


def main_sibling_ids(git, main, relative):
    """(file name, row ID) pairs of the other regular row files in the merged main parent's folder."""
    folder, name = posixpath.split(relative)
    found = set()
    for entry in filter(None, git('ls-tree', '-z', main + b':' + os.fsencode(folder)).split(b'\0')):
        info, _, entry_name = entry.partition(b'\t')
        mode, kind, oid = info.split()
        if kind == b'blob' and mode in (b'100644', b'100755') and entry_name.endswith(b'.toml') \
                and entry_name != os.fsencode(name):
            found |= {(os.fsdecode(entry_name), key) for key in file_ids(git('cat-file', 'blob', oid))}
    return found


def custody_bytes(path, digest, reason):
    """Read only frozen inputs under a managed workspace's CoC rows folder."""
    managed = Path.home() / '.vk-worktrees/.bettercoding-workspaces'
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'ultraship'
    try:
        require(isinstance(path, str) and isinstance(digest, str) and DIGEST.fullmatch(digest), reason)
        parts = Path(path).relative_to(managed).parts
        require(len(parts) >= 5 and parts[1:4] == ('.scratch', 'coc', 'rows')
                and '/tests/mutation/' not in path.casefold() and not Path(path).is_relative_to(state.resolve()), reason)
        return reanchor.frozen_bytes(path, digest, 'custody')
    except (OSError, ValueError, RuntimeError, reanchor.Refused):
        raise Refused(reason) from None


def custody_result(item, pr, decision, digest):
    invalid = 'custody decision invalid'
    raw = custody_bytes(decision, digest, invalid)
    try:
        fields = json.loads(raw.decode('utf-8'), object_pairs_hook=reanchor.unique_keys)
    except (ValueError, RecursionError, reanchor.Refused):
        raise Refused(invalid) from None
    keys = {'schema', 'pr_url', 'row_file', 'head', 'merge_head', 'result', 'decided_by'}
    require(isinstance(fields, dict) and fields.keys() == keys
            and type(fields['schema']) is int and fields['schema'] == 1
            and fields['pr_url'] == pr and re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+/pull/\d+', pr, re.ASCII)
            and fields['row_file'] == item['relative']
            and isinstance(fields['decided_by'], str) and fields['decided_by'].strip()
            and isinstance(fields['result'], dict) and fields['result'].keys() == {'path', 'sha256'}, invalid)
    require(fields['head'] == item['head'] and fields['merge_head'] == item['merge_head'], 'custody parents differ')
    result = fields['result']
    data = custody_bytes(result['path'], result['sha256'], 'custody result invalid')
    require(not MARKER_LINE.search(data), 'custody result invalid')
    try:
        _, document = verified_inventory(data.decode('utf-8'), item['parent_ids'])
    except (Refused, ValueError, RecursionError):
        raise Refused('custody result invalid') from None
    counts = table_ids(document)
    require(all(count == 1 for count in counts.values()), 'duplicate row id')
    return data, set(counts), [field('file_sha256', result['sha256']), field('ids', sorted(counts))]


def stage_custody(item, data, stage):
    """Publish only the verified bytes. Undo only writes that custody still owns."""
    git, relative, path = item['git'], item['relative'], item['path']
    changed = 'row file changed during apply'
    oid = git('hash-object', '-w', '--stdin', input=data).strip()
    # Keep refusing clean filters or newline conversions that change the approved bytes.
    require(git('hash-object', '--path=' + relative, '--stdin', input=data).strip() == oid,
            'custody result invalid')
    mode = '100755' if item['mode'] & stat.S_IXUSR else '100644'
    entry = b'%s %s 0\t%s\0' % (mode.encode(), oid, relative.encode())

    try:
        current = analyze(path, custody=True)
    except Refused:
        raise Refused(changed) from None
    require(all(current[key] == item[key] for key in ('head', 'merge_head', 'unmerged'))
            and read_regular(path) == item['data'], changed)
    staged = False
    os.replace(stage, path)
    try:
        require(git('rev-parse', '--verify', '-q', 'HEAD', codes=(0, 1)).strip() == item['head'].encode()
                and read_regular(item['merge_path']) == item['merge_head'].encode() + b'\n'
                and git('ls-files', '-u', '-z', '--', relative) == item['unmerged'], changed)
        git('update-index', '--cacheinfo', mode, oid, relative)
        staged = True
        require(git('cat-file', 'blob', ':' + relative) == data and read_regular(path) == data,
                'custody result invalid')
        return current['main_tip']
    except BaseException:
        with staged_bytes(path, item['data'], item['mode']) as original:
            expected = entry if staged else item['unmerged']
            require(git('ls-files', '-s', '-z', '--', relative) == expected and read_regular(path) == data
                    and stat.S_IMODE(os.lstat(path).st_mode) == item['mode'], changed)
            if staged:
                # Clear stage zero and restore the three validated entries in one index transaction.
                remove = b'0 ' + b'0' * len(item['head']) + b'\t' + relative.encode() + b'\0'
                git('update-index', '-z', '--index-info', input=remove + item['unmerged'])
            os.replace(original, path)
        raise


def parse_arguments(argv):
    """`list` takes row files; each write takes one row file, its digest and choices or a frozen decision."""
    require(len(argv) > 1 and argv[0] in ('list', 'apply', 'custody'), 'invalid arguments')
    paths, digest, choices = argv[1:], None, {}
    if argv[0] == 'custody':
        require(len(argv) == 9 and DIGEST.fullmatch(argv[2]) and argv[3] == '--pr' and argv[5] == '--decision'
                and argv[7] == '--decision-sha256' and DIGEST.fullmatch(argv[8]), 'invalid arguments')
        paths, digest, choices = [argv[1]], argv[2], (argv[4], argv[6], argv[8])
    elif argv[0] == 'apply':
        require(len(argv) % 2 == 1 and DIGEST.fullmatch(argv[2]), 'invalid arguments')
        paths, digest = argv[1:2], argv[2]
        for flag, value in zip(argv[3::2], argv[4::2]):
            match = HUNK.fullmatch(value)
            require(flag == '--hunk' and match, 'invalid arguments')
            require(int(match[1]) not in choices, 'repeated hunk')
            choices[int(match[1])] = match[2]
    for path in paths:
        require(path.startswith('/'), 'invalid arguments')
        require(os.path.realpath(path) == path and ROW_FILE.search(path) and read_regular(path) is not None,
                'row file must be an absolute canonical tests/mutation TOML file')
    require(len(set(paths)) == len(paths), 'repeated row file')
    return argv[0], paths, digest, choices


def run(argv, out):
    step, paths, digest, choices = parse_arguments(argv)
    custody = step == 'custody'
    found = [analyze(Path(path), custody) for path in paths]
    if step == 'list':
        seen = set()
        for item in found:
            keys = set(ids(item['ours'].units) + ids(item['theirs'].units))
            require(not keys & seen, 'duplicate row id', ids=sorted(keys & seen))
            seen |= keys
        out += [line for item in found for line in list_file(item)]
        return
    item, = found
    require(item['digest'] == digest, 'row file digest differs')
    require(not item['repeats'], 'duplicate row id', ids=sorted(item['repeats']))
    data, result_ids, report = custody_result(item, *choices) if custody else resolve(item, choices)

    def unchanged():
        current = read_regular(item['path'])
        require(current is not None and hashlib.sha256(current).hexdigest() == digest, 'row file changed during apply')
    written = False
    try:
        with folder_lock(item['path'].parent):  # held from the sibling scan through the replace
            unchanged()
            new = sibling_ids(item['path']) - item['main_shared']  # (file name, row ID) pairs that main lacks
            sibling = sorted({key for _, key in new if key in result_ids})
            require(not sibling, 'duplicate row id', ids=sibling)
            require(result_ids == item['parent_ids'], 'row id dropped', ids=sorted(item['parent_ids'] - result_ids))
            with staged_bytes(item['path'], data, item['mode']) as stage:
                if custody:
                    main_tip = stage_custody(item, data, stage)
                    report.append(field('main_tip', main_tip))
                else:
                    unchanged()
                    os.replace(stage, item['path'])
                written = True
    except Refused:
        raise
    except Exception:
        require(written, 'write failed')  # a failed cleanup after the replace still reports the written file
    out += report + [field('written', True)]


def main(argv=None):
    out = []
    argv = sys.argv[1:] if argv is None else argv
    try:
        require(reanchor is not None, 'internal error')
        run(argv, out)
        print('\n'.join(out))
        return 0
    except Refused as error:
        reason = str(error) if str(error) in REASONS else 'internal error'
        try:
            context = [] if argv[:1] == ['custody'] else [field(name, value) for name, value in error.fields.items()]
        except Refused as unsafe:
            context, reason = [], str(unsafe)
    except Exception:
        context, reason = [], 'internal error'
    print('\n'.join(out + context + ['refused: ' + reason]))
    return 2


if __name__ == '__main__':
    raise SystemExit(main())

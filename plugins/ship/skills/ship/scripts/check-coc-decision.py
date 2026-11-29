#!/usr/bin/env python3
"""Compare a CoC Markdown draft with a separate offline reference."""
from datetime import datetime
import hashlib
import json
import os
import re
import stat
import sys


MAX_BYTES = 64 * 1024
OID = r'[0-9a-f]{40}'
SHA256 = r'[0-9a-f]{64}'
PR_URL = (r'https://github\.com/([A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/'
          r'(?!\.{1,2}/)[A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)')
TITLE = (r'# CoC decision: PR #([1-9][0-9]*) \| Scope: ([^|]+) \| Correction: ([1-9][0-9]*)'
         r' \| UTC: ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)')
SECTIONS = ('Ruling', 'Writer refusal', 'Past decisions', 'Corrected field', 'Bindings',
            'Frozen proposal', 'Unchanged conditions', 'Next action')
BINDINGS = ('pr_url', 'branch', 'writer', 'source_commit')
FIELDS = (*BINDINGS, 'refusal', 'conditions')
RESERVED_LABELS = {'path', 'sha256', 'field', 'value', 'pr_number'}


def require(condition, field, problem='invalid'):
    if not condition:
        raise ValueError(f'{field}: {problem}')


def read_file(filename, label):
    try:
        fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as file:
            require(stat.S_ISREG(os.fstat(file.fileno()).st_mode), label, 'regular file required')
            data = file.read(MAX_BYTES + 1)
    except OSError:
        raise ValueError(f'{label}: cannot read file') from None
    require(len(data) <= MAX_BYTES, label, 'exceeds 64 KiB')
    return data


def decode(data, label):
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError(f'{label}: invalid UTF-8') from None


def parse_json(content, label):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    def invalid_constant(_):
        raise ValueError

    try:
        return json.loads(content, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        raise ValueError(f'{label}: invalid JSON or duplicate key') from None


def record(value, field, keys):
    require(isinstance(value, dict), field, 'object required')
    for key in keys:
        require(key in value, key, 'missing')
    require(not value.keys() - set(keys), field, 'unknown key')
    return value


def text(value, field):
    require(isinstance(value, str) and value.strip() and not re.search(r'[\x00\ud800-\udfff]', value),
            field, 'nonblank Unicode text required')
    return value


def match(value, pattern, field):
    result = re.fullmatch(pattern, value) if isinstance(value, str) else None
    require(result is not None, field)
    return result


def validate_fields(fields):
    pr = match(fields['pr_url'], PR_URL, 'pr_url')
    match(text(fields['branch'], 'branch'), r'[^\s\x00-\x1f\x7f]+', 'branch')
    match(fields['writer'], r'writer--[a-z0-9]+(?:-[a-z0-9]+)*', 'writer')
    match(fields['source_commit'], OID, 'source_commit')
    text(fields['refusal'], 'refusal')
    require(isinstance(fields['conditions'], list), 'conditions', 'array required')
    for condition in fields['conditions']:
        text(condition, 'conditions')
    return pr.groups()


def citation(value, label, *, keys=('path', 'sha256')):
    data = record(value, label, keys)
    path = text(data['path'], 'path')
    require(path.isprintable() and path == path.strip() and path.startswith('/')
            and not {'', '.', '..'}.intersection(path[1:].split('/')), 'path')
    match(data['sha256'], SHA256, 'sha256')
    return path


def draft_fields(content):
    title, *sections = content.removesuffix('\n').split('\n\n## ')
    number, scope, ordinal, utc = match(title, TITLE, 'title').groups()
    require(scope.isprintable() and scope.strip() == scope and scope, 'title', 'invalid scope')
    try:
        datetime.fromisoformat(utc.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('title: invalid UTC timestamp') from None

    require(len(sections) == len(SECTIONS), 'draft', 'expected eight sections')
    parts = {}
    for name, section in zip(SECTIONS, sections):
        prefix = f'{name}\n\n```json\n'
        require(section.startswith(prefix), 'draft', 'missing or misplaced section')
        require(section.endswith('\n```'), name, 'invalid JSON fence')
        parts[name] = parse_json(section[len(prefix):-4], name)

    ruling = record(parts['Ruling'], 'Ruling', ('scope', 'grant', 'ordinal', 'field'))
    require(type(ruling['ordinal']) is int and str(ruling['ordinal']) == ordinal
            and ruling['scope'] == scope, 'title', 'differs from ruling')
    text(ruling['grant'], 'grant')
    field = ruling['field']
    require(isinstance(field, str), 'field', 'invalid correction label')
    correction = record(parts['Corrected field'], 'Corrected field', ('field', 'value'))
    require(correction['field'] == field, 'field', 'differs from ruling')

    past = parts['Past decisions']
    require(isinstance(past, list) and past, 'Past decisions', 'nonempty array required')
    require(len({citation(value, 'Past decisions') for value in past}) == len(past),
            'Past decisions', 'duplicate path')
    proposal = parts['Frozen proposal']
    citation(proposal, 'Frozen proposal', keys=('path', 'sha256', 'head'))
    match(proposal['head'], OID, 'head')
    text(parts['Next action'], 'Next action')

    bindings = record(parts['Bindings'], 'Bindings', ('repository', *BINDINGS))
    fields = {key: bindings[key] for key in BINDINGS}
    fields.update(refusal=parts['Writer refusal'], conditions=parts['Unchanged conditions'])
    repository, pull = validate_fields(fields)
    require(number == pull, 'title', 'PR number differs from PR URL')
    require(bindings['repository'] == repository, 'repository', 'differs from PR URL')
    canonical = {
        **fields, 'repository': repository, 'scope': scope, 'grant': ruling['grant'],
        'ordinal': ruling['ordinal'], 'utc': utc, 'past_decisions': past,
        'proposal_path': proposal['path'], 'proposal_sha256': proposal['sha256'],
        'head': proposal['head'], 'next_action': parts['Next action'],
    }
    value = correction['value']
    if field in canonical:
        require(type(value) is type(canonical[field]) and value == canonical[field],
                'value', 'differs from the named field')
    else:
        require(re.fullmatch(r'decision\.[a-z][a-z0-9]*(?:_[a-z0-9]+)*', field)
                and field.removeprefix('decision.') not in (canonical.keys() | RESERVED_LABELS),
                'field', 'invalid correction label')
        text(value, 'value')
    return fields, correction


def main():
    try:
        require(len(sys.argv) == 3, 'arguments', 'expected a draft and a reference')
        draft_bytes = read_file(sys.argv[1], 'draft')
        draft, correction = draft_fields(decode(draft_bytes, 'draft'))
        reference = decode(read_file(sys.argv[2], 'reference'), 'reference')
        expected = record(parse_json(reference, 'reference'), 'reference', (*FIELDS, 'correction'))
        expected_correction = record(expected['correction'], 'correction', ('field', 'value'))
        validate_fields(expected)
        for field in FIELDS:
            require(draft[field] == expected[field], field, 'differs from reference')
        require(correction['field'] == expected_correction['field'], 'field', 'differs from reference correction')
        value, expected_value = correction['value'], expected_correction['value']
        require(type(value) is type(expected_value) and value == expected_value,
                'value', 'differs from reference correction')
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    digest = hashlib.sha256(draft_bytes).hexdigest()
    print(f'preflight passed: draft_sha256={digest}; zero access or retry authority')
    return 0


if __name__ == '__main__':
    sys.exit(main())

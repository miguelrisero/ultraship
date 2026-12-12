"""Read the installed site once. Exit 0 with a binding or 1 with a sanitized Hold."""
import hashlib
import json
import os
import re
import subprocess
import sys

READER = '/opt/patricia-coding/profiles/read-profile'
FIXED_PROFILE = '/etc/patricia-coding/profile.json'
FIELDS = {'revision', 'source', 'org.allow', 'merge.method', 'review.bot', 'tracker'}
ABSENT_DIGEST = hashlib.sha256(b'{"source":"absent"}').hexdigest()


class Hold(Exception):
    """The operation lacks a consistent site record."""


def present(path):
    # A dangling link is present. Only ENOENT permits fallback.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        raise Hold('site lookup failed') from None
    return True


def source_kind(explicit):
    if explicit is not None:
        return 'explicit'
    if present(FIXED_PROFILE):
        return 'fixed'
    return 'environment' if os.environ.get('PATRICIA_PROFILE') else 'absent'


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Hold('duplicate site field')
    return obj


def valid_record(record):
    if not isinstance(record, dict) or record.keys() != FIELDS:
        return False
    orgs = record['org.allow']
    return (record['source'] in ('fixed', 'environment', 'explicit')
            and isinstance(record['revision'], str) and bool(re.fullmatch('[0-9a-f]{64}', record['revision']))
            and isinstance(orgs, list) and bool(orgs)
            and all(isinstance(org, str) and re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}', org)
                    for org in orgs)
            and record['merge.method'] in ('ready', 'queue')
            and all(isinstance(record[k], str) and re.fullmatch(r'(?!-)[A-Za-z0-9@._:/+=-]{0,512}', record[k])
                    and not re.search(r'://[^/]*@', record[k]) for k in ('review.bot', 'tracker')))


def require_binding(bound, candidate):
    """Compare a brief's two site fields or a fresh discovery with the frozen operation."""
    if not isinstance(bound, dict) or bound.keys() != {'site', 'site_sha256'}:
        raise Hold('missing site binding')
    record = bound['site']
    if record == {'source': 'absent'}:
        digest = ABSENT_DIGEST
    elif valid_record(record):
        digest = record['revision']
    else:
        raise Hold('invalid site binding')
    if bound['site_sha256'] != digest or candidate != bound:
        raise Hold('missing or changed site record or digest')


def discover(*, explicit=None):
    """Only reader fixtures supply an explicit profile. The command accepts no overrides."""
    source = source_kind(explicit)
    if present(READER):
        command = [READER, '--root-owned']
        if explicit is not None:
            command.extend(['--profile', explicit])
        try:
            result = subprocess.run([*command, 'site'], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            raise Hold('site reader failed') from None
        if result.returncode == 0:
            try:
                record = json.loads(result.stdout.decode('utf-8'), object_pairs_hook=unique_fields)
            except (ValueError, RecursionError):
                raise Hold('malformed site output') from None
            if not valid_record(record) or record['source'] != source or source_kind(explicit) != source:
                raise Hold('invalid or inconsistent site record')
            return {'site': record, 'site_sha256': record['revision']}
        if result.returncode != 3 or result.stdout or result.stderr:
            raise Hold('site reader did not confirm a profile or absence')
    if source != 'absent' or source_kind(explicit) != 'absent':
        raise Hold('missing reader or inconsistent profile absence')
    return {'site': {'source': 'absent'}, 'site_sha256': ABSENT_DIGEST}


def main(args):
    if args:
        print('Hold: site takes no arguments', file=sys.stderr)
        return 1
    try:
        binding = discover()
    except Hold as exc:
        print(f'Hold: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(binding, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

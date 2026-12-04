#!/usr/bin/env python3
"""Write the CoC decision, any pair file or adapt packet, and the writer handoff for one protected row."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

SCRIPTS = Path(__file__).resolve().parent
TOOL = SCRIPTS / 'row_reanchor.py'
DRIVER = SCRIPTS.parents[2] / 'agents/driver.md'
PR = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/\d+', re.ASCII)  # the hook's ROW_REVIEW_PR
WORD = re.compile(r'[A-Za-z0-9_./:@+,-]+')  # the characters `row_reanchor_gate` admits in each argument
BLOCK = re.compile(r'^```row-handoff\n(.*?)^```$', re.M | re.S)
EDIT_KEYS = {'pairs': {'old', 'new'}, 'adapt': {'old', 'new', 'test', 'expect', 'failure_contains'}}


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def unique_keys(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), 'edit file repeats a JSON key')
    return value


def load_edit(path, kind):
    """Read the edit; refusals name keys only, so no edit value reaches the output."""
    edit = json.loads(Path(path).read_bytes(), object_pairs_hook=unique_keys)
    require(isinstance(edit, dict) and {'old', 'new'} <= edit.keys() <= EDIT_KEYS[kind],
            'edit file has unknown or missing keys')
    require(edit['old'] != edit['new'] and all(
        type(value) is int and value >= 1 if key == 'expect' else isinstance(value, str) and value
        for key, value in edit.items()), 'edit file holds an invalid value')
    return edit


def write(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(descriptor, 'wb') as handle:
        os.fchmod(handle.fileno(), 0o444)
        handle.write(data)
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, indent=2) + '\n').encode('utf-8')


def run(args):
    require(PR.fullmatch(args.pr), 'pr must be a GitHub pull request URL')
    for name in ('worktree', 'row_file', 'out', 'edit', 'receipt_dir'):
        value = getattr(args, name)
        require(value is None or os.path.isabs(value) and os.path.realpath(value) == value,
                '--' + name.replace('_', '-') + ' must be absolute and canonical')
    require(args.row_file.startswith(args.worktree.rstrip('/') + '/'), 'row file must be inside the worktree')
    subject = PurePosixPath(args.subject)
    require(not subject.is_absolute() and args.subject == subject.as_posix()
            and '..' not in subject.parts and subject.parts, 'subject must be repository-relative')
    require(all(re.fullmatch(r'[0-9a-f]{40}', sha) for sha in (args.base, args.head)),
            'base and head must be full 40-hex commit SHAs')
    require((args.edit is None) == (args.kind == 'plain'), 'edit file goes with pairs and adapt only')
    blocks = BLOCK.findall(DRIVER.read_text(encoding='utf-8'))
    require(len(blocks) == 1, 'driver.md must hold one row-handoff block')
    edit = None if args.edit is None else load_edit(args.edit, args.kind)

    out = Path(args.out)
    decision_path, packet_path, handoff_path = out / 'decision.json', out / (args.kind + '.json'), out / 'handoff.txt'
    require(all(word is None or WORD.fullmatch(word) for word in (
        str(TOOL), args.row_file, args.row_id, args.subject, str(out), args.receipt_dir)),
            'an argument holds a character the row re-anchor gate refuses')
    command = (f'python3 -I {TOOL} --row-file {args.row_file} --row-id {args.row_id} --subject {args.subject}'
               f' --base {args.base} --head {args.head}')
    targets = [decision_path, handoff_path] + ([] if edit is None else [packet_path])
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    # shortcut: a write error after the first file leaves earlier files in place; use a fresh --out to retry.
    require(not any(os.path.lexists(target) for target in targets), 'output file exists')

    decision = {'pr_url': args.pr, 'row_file': args.row_file, 'row_id': args.row_id, 'subject': args.subject,
                'base': args.base, 'head': args.head, 'kind': args.kind,
                **({} if edit is None else {'packet': str(packet_path)})}
    decision_digest = write(decision_path, encode(decision))
    admission = {'pr': args.pr, 'row_file': args.row_file, 'row_id': args.row_id}
    if edit is not None:
        if args.kind == 'pairs':
            packet = {'pr_url': args.pr, 'head': args.head, 'row_file': args.row_file,
                      'rows': [{'id': args.row_id, 'old': edit['old'], 'new': edit['new']}]}
        else:
            packet = {'row_file': args.row_file, 'decision': {'path': str(decision_path), 'sha256': decision_digest},
                      'rows': [{'id': args.row_id, **edit}]}
        packet_digest = write(packet_path, encode(packet))
        command += f' --{args.kind} {packet_path} --{args.kind}-sha256 {packet_digest}'
        admission.update({args.kind: str(packet_path), args.kind + '_sha256': packet_digest})
    if args.receipt_dir is not None:
        command += ' --receipt-dir ' + args.receipt_dir
        admission['receipt_dir'] = args.receipt_dir
    handoff = (f'Row handoff for {args.pr}, row {args.row_id}, kind {args.kind}.\n\n{blocks[0]}\n'
               f'Worktree: {args.worktree}\nHead: {args.head}\nCommand:\n{command}\n')
    write(handoff_path, handoff.encode('utf-8'))
    print(handoff, end='')
    print('admission=' + json.dumps(admission))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused('invalid arguments')


def main():
    try:
        parser = Parser(allow_abbrev=False, add_help=False)
        for name in ('pr', 'worktree', 'row-file', 'row-id', 'subject', 'base', 'head', 'out'):
            parser.add_argument('--' + name, required=True)
        parser.add_argument('--kind', required=True, choices=('plain', 'pairs', 'adapt'))
        parser.add_argument('--edit')
        parser.add_argument('--receipt-dir')
        run(parser.parse_args())
        return 0
    except Refused as error:
        print('REFUSED: ' + str(error))
    except Exception as error:
        print('REFUSED: ' + type(error).__name__)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())

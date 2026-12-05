#!/usr/bin/env python3
"""Write the CoC decision, any pair file or adapt packet, and the writer handoff for one protected row."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

SCRIPTS = Path(__file__).resolve().parent
PLUGIN = SCRIPTS.parents[2]
TOOL = SCRIPTS / 'row_reanchor.py'
DRIVER = PLUGIN / 'agents/driver.md'
WORD = re.compile(r'[A-Za-z0-9_./:@+,-]+')  # the characters `row_reanchor_gate` admits in each argument
BLOCK = re.compile(r'^```row-handoff\n(.*?)^```$', re.M | re.S)
EDIT_KEYS = {'pairs': {'old', 'new'},
             'adapt': {'old', 'new', 'test', 'expect', 'failure_contains', 'guarantee_evidence'}}
# Why the new mutant fails the designated test: the mutated subject line, the test's path to it, and the failing assertion.
EVIDENCE_KEYS = {'subject_line', 'test_path', 'assertion'}
FILE_LINE = re.compile(r'[^\s:]+:[1-9][0-9]*')


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def unique_keys(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), 'edit file repeats a JSON key')
    return value


def load_edit(path, kind, subject):
    """Read the edit; refusals name keys only, so no edit value reaches the output."""
    edit = json.loads(Path(path).read_bytes(), object_pairs_hook=unique_keys)
    required = {'old', 'new'} | ({'guarantee_evidence'} if kind == 'adapt' else set())
    require(isinstance(edit, dict) and required <= edit.keys() <= EDIT_KEYS[kind],
            'edit file has unknown or missing keys')
    evidence = edit.pop('guarantee_evidence', None)
    require(kind == 'pairs' or isinstance(evidence, dict) and evidence.keys() == EVIDENCE_KEYS
            and all(isinstance(value, str) and value for value in evidence.values())
            and FILE_LINE.fullmatch(evidence['subject_line']) and FILE_LINE.fullmatch(evidence['assertion'])
            and evidence['subject_line'].rpartition(':')[0] == subject,
            'guarantee_evidence needs subject_line as subject:line, assertion as file:line, and a test_path')
    require(edit['old'] != edit['new'] and all(
        type(value) is int and value >= 1 if key == 'expect' else isinstance(value, str) and value
        for key, value in edit.items()), 'edit file holds an invalid value')
    return edit, evidence


def write(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(descriptor, 'wb') as handle:
        os.fchmod(handle.fileno(), 0o444)
        handle.write(data)
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, indent=2) + '\n').encode('utf-8')


def load_hook():
    """Use the installed hook's own path rules, so a generated handoff never names a path the gate refuses."""
    spec = importlib.util.spec_from_file_location('ultraship_hook', PLUGIN / 'hooks/ultraship.py')
    hook = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True  # keep the installed plugin folder free of a bytecode cache
    spec.loader.exec_module(hook)
    return hook


def run(args):
    # The options avoid the `--row-` names, because the hook sends any command with them to the writer-only gate.
    row_file, row_id = args.rows_path, args.entry
    hook = load_hook()
    require(hook.ROW_REVIEW_PR.fullmatch(args.pr), 'pr must be a GitHub pull request URL')
    for name in ('worktree', 'rows_path', 'edit'):
        value = getattr(args, name)
        require(value is None or os.path.isabs(value) and os.path.realpath(value) == value,
                '--' + name.replace('_', '-') + ' must be absolute and canonical')
    folders = (os.path.dirname(row_file), os.path.realpath(hook.STATE))
    for name in ('out', 'receipt_dir'):
        value = getattr(args, name)
        # The gate's rule for the pair file, the adapt packet and the receipt directory.
        require(value is None or hook.canonical_row_path(value) and hook.link_free_path(value)
                and not re.search(hook.PROTECTED_ROW, value, re.I)
                and not any((value + '/').casefold().startswith(folder.casefold().rstrip('/') + '/')
                            for folder in folders),
                '--' + name.replace('_', '-') + " must be canonical without links, with an existing parent, outside "
                "the row file's folder, every protected row path and the ship state folder")
    require(row_file.startswith(args.worktree.rstrip('/') + '/'), 'row file must be inside the worktree')
    subject = PurePosixPath(args.subject)
    require(not subject.is_absolute() and args.subject == subject.as_posix()
            and '..' not in subject.parts and subject.parts, 'subject must be repository-relative')
    require(all(re.fullmatch(r'[0-9a-f]{40}', sha) for sha in (args.base, args.head)),
            'base and head must be full 40-hex commit SHAs')
    require((args.edit is None) == (args.kind == 'plain'), 'edit file goes with pairs and adapt only')
    blocks = BLOCK.findall(DRIVER.read_text(encoding='utf-8'))
    require(len(blocks) == 1, 'driver.md must hold one row-handoff block')
    version = json.loads((PLUGIN / '.claude-plugin/plugin.json').read_bytes())['version']
    edit, evidence = (None, None) if args.edit is None else load_edit(args.edit, args.kind, args.subject)

    out = Path(args.out)
    decision_path, packet_path, handoff_path = out / 'decision.json', out / (args.kind + '.json'), out / 'handoff.txt'
    require(all(word is None or WORD.fullmatch(word) for word in (
        str(TOOL), row_file, row_id, args.subject, str(out), args.receipt_dir)),
            'an argument holds a character the row re-anchor gate refuses')
    targets = [decision_path, handoff_path] + ([] if edit is None else [packet_path])
    out.mkdir(mode=0o700, exist_ok=True)
    # shortcut: a write error after the first file leaves earlier files in place; use a fresh --out to retry.
    require(not any(os.path.lexists(target) for target in targets), 'output file exists')

    decision = {'pr_url': args.pr, 'row_file': row_file, 'row_id': row_id, 'subject': args.subject,
                'base': args.base, 'head': args.head, 'kind': args.kind,
                **({} if edit is None else {'packet': str(packet_path)}),
                **({} if evidence is None else {'guarantee_evidence': evidence})}
    decision_digest = write(decision_path, encode(decision))
    admission, suffix = {'pr': args.pr, 'row_file': row_file, 'row_id': row_id}, ''
    if edit is not None:
        if args.kind == 'pairs':
            packet = {'pr_url': args.pr, 'head': args.head, 'row_file': row_file,
                      'rows': [{'id': row_id, 'old': edit['old'], 'new': edit['new']}]}
        else:
            packet = {'row_file': row_file, 'decision': {'path': str(decision_path), 'sha256': decision_digest},
                      'rows': [{'id': row_id, **edit}]}
        packet_digest = write(packet_path, encode(packet))
        suffix += f' --{args.kind} {packet_path} --{args.kind}-sha256 {packet_digest}'
        admission.update({args.kind: str(packet_path), args.kind + '_sha256': packet_digest})
    if args.receipt_dir is not None:
        suffix += ' --receipt-dir ' + args.receipt_dir
        admission['receipt_dir'] = args.receipt_dir

    def command(head):
        return (f'python3 -I {TOOL} --row-file {row_file} --row-id {row_id} --subject {args.subject}'
                f' --base {args.base} --head {head}{suffix}')

    handoff = (f'Row handoff for {args.pr}, row {row_id}, kind {args.kind}.\n\n{blocks[0]}\n'
               f'Ship version: {version}. The writer session must load the ship version in the command path. '
               'On a mismatch, the writer stops and reports the version to the driver.\n'
               f'Worktree: {args.worktree}\nHead: {args.head}\nCommand:\n{command(args.head)}\n'
               f'Rerun command:\n{command("<new full head>")}\n')
    write(handoff_path, handoff.encode('utf-8'))
    print(handoff, end='')
    print('admission=' + json.dumps(admission))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused('invalid arguments')


def main():
    try:
        parser = Parser(allow_abbrev=False, add_help=False)
        for name in ('pr', 'worktree', 'rows-path', 'entry', 'subject', 'base', 'head', 'out'):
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

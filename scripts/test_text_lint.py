"""Outgoing prose lint: glued word-number shorthand and restated-hold walls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ship_text_lint', ROOT / 'plugins/ship/hooks/text_lint.py')
text_lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(text_lint)


class TextLintTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {'XDG_STATE_HOME': temporary, 'SHIP_LINT_OFF': ''}))
        self.state = Path(temporary) / 'ultraship' / 'text-lint'
        self.clock = datetime(2026, 11, 15, 12, tzinfo=timezone.utc)
        self.enterContext(patch.object(text_lint, 'now', return_value=self.clock))

    def test_self_test(self):
        text_lint.self_test()

    WARN = ' This call proceeds. Follow this guidance next time:\n'
    GLUED_TEXT = 'Send deadline2026 by8November00.'
    GLUED_FINDING = 'Separate glued words with spaces; remove compressed shorthand.'
    CLASSIFICATION_RETRY = (
        'Set exactly one output-kind meta tag to match the Input intent:\n'
        '<meta name="output-kind" content="decision"> or <meta name="output-kind" content="result">.\n'
        'Resend the same Input with its recipient, choices, and other fields unchanged.')
    UNICODE_RETRY = 'Replace surrogate code points with valid Unicode characters. Resend the same call.'
    NO_RESEND = (' This refusal is not formatting-only. Resend after the content meets the rule above,'
                 ' or ask your superior for permission.')

    def cli_output(self, kind, text):
        output = io.StringIO()
        with patch('sys.argv', ['text_lint.py', kind]), patch('sys.stdin', io.StringIO(text)), redirect_stderr(output):
            runpy.run_path(str(ROOT / 'plugins/ship/hooks/text_lint.py'), run_name='__main__')
        return output.getvalue()

    def hook_output(self, event):
        output = io.StringIO()
        with redirect_stdout(output):
            text_lint.hook(event)
        return json.loads(output.getvalue())['hookSpecificOutput'] if output.getvalue() else None

    def entrypoint_output(self, payload):
        clock = self.clock

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock

        output = io.StringIO()
        with patch('datetime.datetime', Clock), patch('sys.argv', ['text_lint.py', 'hook']), \
                patch('sys.stdin', io.StringIO(payload)), redirect_stdout(output):
            runpy.run_path(str(ROOT / 'plugins/ship/hooks/text_lint.py'), run_name='__main__')
        return json.loads(output.getvalue())['hookSpecificOutput']

    def hook_refusal(self, event):
        result = self.hook_output(event)
        self.assertEqual(result['hookEventName'], 'PreToolUse')
        self.assertEqual(result['permissionDecision'], 'deny')
        reason = result['permissionDecisionReason']
        match = re.search(r' Receipt: `([0-9a-f]{32})`\.', reason)
        self.assertIsNotNone(match)
        receipt_id = match[1]
        receipt = json.loads((self.state / 'receipts' / (receipt_id + '.json')).read_text())
        suffix = ' Receipt: `' + receipt_id + '`.'
        self.assertIn('Keep the work pending.', reason)
        self.assertTrue(any(remedy in reason for remedy in (
            self.NO_RESEND, self.CLASSIFICATION_RETRY, self.UNICODE_RETRY,
            'Remove the receipt marker and resend with the same action, recipient and scope.')), reason)
        self.assertTrue(reason.endswith(suffix), reason)
        self.last_receipt = receipt
        return reason[:-len(suffix)]

    def hook_warning(self, event):
        output = self.hook_output(event)
        self.assertNotIn('permissionDecision', output)
        return output['additionalContext']

    def seed(self, event=None):
        event = self.event() if event is None else event
        self.last_receipt = text_lint.write_receipt(event, ['Missing section: Facts'], True, None)
        return self.last_receipt['id']

    def event(self, message='The review passes.', **fields):
        return {'session_id': 'session-one', 'tool_use_id': 'tool-one', 'agent_id': 'agent-one',
                'tool_name': 'SendMessage', 'tool_input': {'to': 'chief', 'message': message, **fields}}

    def resend(self, receipt_id, message=None):
        message = message or 'The review passes.\nFacts: Checks pass.\nDecision: Continue.\nNext: Resume.'
        return self.event(message + '\n<!-- ultraship-receipt:' + receipt_id + ' -->')

    def test_peer_and_subagent_questions_skip_sentence_and_sections(self):
        question = 'Can ' + ' '.join(['word'] * 24) + ' wait?'
        for recipient in ('main', 'a' + '0' * 16, 'chief', 'peer'):
            with self.subTest(recipient=recipient):
                self.assertIsNone(self.hook_output(self.event(question, to=recipient)))
        self.assertEqual(self.cli_output('peer', question), '')

    def test_peer_warning_has_exact_glued_word_guidance(self):
        for recipient in ('main', 'a' + '0' * 16, 'chief', 'peer'):
            with self.subTest(recipient=recipient):
                self.assertEqual(self.hook_warning(self.event(self.GLUED_TEXT, to=recipient)),
                                 'Output contract warning: ' + self.GLUED_FINDING + self.WARN
                                 + 'Lead with the outcome and its meaning. Separate words with spaces.')
        self.assertFalse(self.state.exists())

    def test_peer_owner_helper_request_on_its_own_line_passes(self):
        message = ('Owner helper request:\n'
                   'I explicitly request that chiefs, drivers and lanes start helper agents '
                   '(writers, reviewers, verifiers, researchers, planners, council seats) '
                   'whenever their assigned topic needs one.\n'
                   'The source is the global CLAUDE.md under Helper agents (standing request).\n'
                   'The covered roles are the driver, writer and reviewers.\n'
                   'The assigned topic is text lint.\n'
                   'Retain host limits and every permission, denial and gate.\n'
                   'Facts: Checks pass.\nDecision: Continue.\nNext: Resume.')
        text_lint.check(message, 'peer')

    def test_peer_tag_like_text_needs_no_sections(self):
        for line in ("cat <<'PY'; x<y", 'cat <<EOF'):
            with self.subTest(line=line):
                text_lint.check('Facts: Checks pass.\n' + line + '\nNext: Resume.', 'peer')

    def test_peer_heredoc_needs_no_sentence_check(self):
        message = 'Sample:\ncat <<EOF\nOwner helper request: ' + ' '.join(['word'] * 26)
        self.assertIsNone(self.hook_output(self.event(message)))

    def test_peer_bold_glued_words_keep_token_check(self):
        message = ('Facts: <b>deadline2026</b> <b>by8November00</b>\n'
                   'Decision: Continue.\nNext: Resume.')
        with self.assertRaises(text_lint.FormatError) as refusal:
            text_lint.check(message, 'peer')
        self.assertEqual(refusal.exception.findings,
                         ['Separate glued words with spaces; remove compressed shorthand.'])

    def test_peer_entity_glued_words_keep_token_check(self):
        message = ('Facts: deadline2026 by8November0&#48;\n'
                   'Decision: Continue.\nNext: Resume.')
        event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'peer', 'message': message}}
        with self.assertRaises(text_lint.FormatError) as refusal:
            text_lint.outgoing(event)
        self.assertEqual(refusal.exception.findings,
                         ['Separate glued words with spaces; remove compressed shorthand.'])
        event['tool_input']['message'] = message.replace('&#48;', '&amp;#48;')
        text_lint.outgoing(event)

    def test_peer_hold_wall_decodes_entities_once(self):
        message = ('Facts: Preser&#118;e every ho&#108;d. Cus&#116;ody stays. '
                   'Admi&#115;sion waits. Preser&#118;e the refu&#115;al.\n'
                   'Decision: Wait.\nNext: Resume.')
        event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'chief', 'message': message}}
        with self.assertRaises(text_lint.FindingsError) as refusal:
            text_lint.outgoing(event)
        self.assertEqual(refusal.exception.findings,
                         ['Keep any new hold in one line, drop restated standing holds, '
                          'and send what changed and the next action.'])
        event['tool_input']['message'] = message.replace('&#', '&amp;#')
        text_lint.outgoing(event)

    def test_peer_hold_wall_reads_the_helper_label_raw(self):
        message = ('Facts: Owner helper requ&#101;st: retained. Preserve every hold. '
                   'Custody stays. Admission waits. Preserve the refusal.\n'
                   'Decision: Wait.\nNext: Resume.')
        event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'chief', 'message': message}}
        with self.assertRaises(text_lint.FindingsError) as refusal:
            text_lint.outgoing(event)
        self.assertEqual(refusal.exception.findings,
                         ['Keep any new hold in one line, drop restated standing holds, '
                          'and send what changed and the next action.'])
        event['tool_input']['message'] = message.replace('requ&#101;st', 'request')
        text_lint.outgoing(event)

    def test_peer_hold_wall_counts_words_inside_tags(self):
        message = ('Facts: <b>Preserve</b> every <b>hold</b>. <b>Custody</b> stays. '
                   '<b>Admission</b> waits. <b>Preserve</b> the <b>refusal</b>.\n'
                   'Decision: Wait.\nNext: Resume.')
        event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'chief', 'message': message}}
        with self.assertRaises(text_lint.FindingsError) as refusal:
            text_lint.outgoing(event)
        self.assertEqual(refusal.exception.findings,
                         ['Keep any new hold in one line, drop restated standing holds, '
                          'and send what changed and the next action.'])

    def test_peer_hold_wall_refuses_every_form_main_refuses(self):
        """Main's hold wall refuses every form; the driver's census checks each form against main."""
        labels = ('', 'Owner helper requ&#101;st: retained.\n',
                  'Owner helper request&#58; retained.\n', 'Owner <b>helper</b> request: retained.\n')
        wraps = (
            ('bold', lambda w: f'<b>{w}</b>'),
            ('span', lambda w: f'<span class="x">{w}</span>'),
            ('link', lambda w: f'<a href="/x">{w}</a>'),
            ('closed-break', lambda w: f'{w}<br/>'),
            ('break', lambda w: f'{w}<br>'),
            ('comment', lambda w: f'{w}<!-- c -->'),
            ('in-word-empty-tag', lambda w: w[:2] + '<b></b>' + w[2:]),
            ('in-word-tag', lambda w: w[:2] + '<b>' + w[2:] + '</b>'),
            ('in-word-comment', lambda w: w[:2] + '<!-- c -->' + w[2:]),
            ('decimal', lambda w: w[:2] + f'&#{ord(w[2])};' + w[3:]),
            ('hex', lambda w: w[:2] + f'&#x{ord(w[2]):x};' + w[3:]),
            ('bold-decimal', lambda w: '<b>' + w[:2] + f'&#{ord(w[2])};' + w[3:] + '</b>'),
            ('path', lambda w: f'{w} /tmp/x'),
            ('bold-path', lambda w: f'<b>{w}</b> /tmp/{w}'),
        )
        for label in labels:
            for name, wrap in wraps:
                with self.subTest(label=label, wrap=name):
                    body = ' '.join(wrap(word) + '.' for word in
                                    ('Preserve', 'hold', 'Custody', 'Admission', 'Preserve', 'refusal'))
                    message = 'Facts: ' + label + body + '\nDecision: Wait.\nNext: Resume.'
                    event = {'tool_name': 'SendMessage',
                             'tool_input': {'to': 'chief', 'message': message}}
                    with self.assertRaises(text_lint.FindingsError) as refusal:
                        text_lint.outgoing(event)
                    self.assertEqual(refusal.exception.findings,
                                     ['Keep any new hold in one line, drop restated standing holds, '
                                      'and send what changed and the next action.'])

    def test_peer_token_checks_keep_main_html_view(self):
        for message in (
                'Facts: deadline<b></b>2026 release<b></b>2027\nDecision: Continue.\nNext: Resume.',
                'Facts: abcdefghijklmnopqrstuv <b>one</b> <b>two</b> <b>three</b> <b>four</b>\n'
                'Decision: Continue.\nNext: Resume.'):
            with self.subTest(message=message):
                event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'peer', 'message': message}}
                with self.assertRaises(text_lint.FormatError) as refusal:
                    text_lint.outgoing(event)
                self.assertEqual(refusal.exception.findings,
                                 ['Separate glued words with spaces; remove compressed shorthand.'])

    def test_owner_sentence_limit_uses_visible_html(self):
        first = 'word ' * 12
        for kind in ('decision', 'result'):
            for count in (25, 26):
                with self.subTest(kind=kind, count=count):
                    body = '<p>' + first + '<!--\n--> ' + ' '.join(['word'] * (count - 12)) + '.</p>'
                    if kind == 'decision':
                        body += ('<h2>What is wrong</h2><h2>Why now</h2><h2>Options</h2>'
                                 '<h2>Recommendation</h2><h2>If no answer</h2>')
                    self.assertEqual(self.cli_output(kind, body), '' if count == 25 else
                                     'Output contract warning: Write at most 25 words per sentence.\n')

    def test_peer_hold_wall_reads_text_after_tag_like_text(self):
        message = ('Facts: Checks wait.\ncat <<EOF\n'
                   'Preserve every hold. Custody stays. Admission waits. Preserve the refusal.\n'
                   'Decision: Wait.\nNext: Resume.')
        with self.assertRaises(ValueError) as refusal:
            text_lint.hold_wall(message)
        self.assertEqual(str(refusal.exception),
                         'Keep any new hold in one line, drop restated standing holds, '
                         'and send what changed and the next action.')

    def test_peer_paths_stay_whole_tokens(self):
        message = ('Facts: Read /home/user/.scratch/deadline2026/by8November00.md\n'
                   'Decision: Continue.\nNext: Resume.')
        text_lint.check(message, 'peer')

    def test_decision_sections_use_visible_text_only(self):
        message = ('<h2>What is wrong</h2><h2>Why now</h2><h2>Options</h2>'
                   '<h2>If no answer</h2><script>\nRecommendation\n</script>')
        with self.assertRaises(text_lint.FormatError) as refusal:
            text_lint.check(message, 'decision')
        self.assertEqual(refusal.exception.findings, ['Missing section: Recommendation'])

    def test_input_format_warning_has_next_message_template(self):
        """Catch Input warnings that deny the call or omit the Input shape."""
        decision = ('<meta name="output-kind" content="decision">'
                    '<h2>What is wrong</h2><p>The release waits.</p>'
                    '<h2>Why now</h2><p>The deadline approaches.</p>'
                    '<h2>Options A to C</h2><p>A: Hold. B: Release. C: Defer.</p>'
                    '<h2>If no answer</h2><p>Keep the hold.</p>')
        for tool in ('create_input', 'update_input'):
            with self.subTest(tool=tool):
                event = {'session_id': tool, 'tool_name': 'mcp__bettercoding__' + tool,
                         'tool_input': {'content': {'html': decision}}}
                self.assertEqual(self.hook_warning(event),
                                 'Output contract warning: Missing section: Recommendation' + self.WARN
                                 + text_lint.INPUT_TEMPLATE)
        self.assertIn('<meta name="output-kind" content="decision">', text_lint.INPUT_TEMPLATE)
        self.assertIn('<meta name="output-kind" content="result">', text_lint.INPUT_TEMPLATE)
        headings = ('What is wrong', 'Why now', 'Options A to C with effects',
                    'Recommendation', 'If no answer')
        positions = [text_lint.INPUT_TEMPLATE.index('<h2>' + heading + '</h2>') for heading in headings]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('Write at most 25 words per sentence.', text_lint.INPUT_TEMPLATE)

    CLEAN_HTML = b'<meta name="output-kind" content="result"><p>The review passes.</p>'

    def html_file(self, name='body.html', body=CLEAN_HTML):
        path = self.state.parents[1].resolve() / name
        path.write_bytes(body)
        path.chmod(0o600)
        return {'path': str(path), 'sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body)}

    def input_with_file(self, tool, reference):
        event = self.input_event('input-one')
        event['tool_name'] = 'mcp__bettercoding__' + tool
        event['tool_input']['content'] = {'html_file': reference}
        return event

    def test_html_file_uses_inline_classification_and_prose_checks(self):
        for tool in ('create_input', 'update_input'):
            for body in (self.CLEAN_HTML + '<p>Café.</p>'.encode('utf-8'), b'<p>The review passes.</p>',
                         self.CLEAN_HTML + b'<p>' + self.GLUED_TEXT.encode() + b'</p>'):
                with self.subTest(tool=tool, body=body):
                    event = self.input_with_file(tool, self.html_file(body=body))
                    inline = self.input_event('input-one', body.decode('utf-8'))
                    inline['tool_name'] = event['tool_name']
                    expected = self.hook_output(inline)
                    if expected and expected.get('permissionDecision') == 'deny':
                        reason = self.hook_refusal(event)
                        self.assertEqual(reason, expected['permissionDecisionReason'].split(' Receipt:')[0])
                        self.assertFalse(self.last_receipt['resend_allowed'])
                        encoded = json.dumps(event['tool_input'], sort_keys=True, separators=(',', ':')).encode()
                        self.assertEqual(self.last_receipt['input_sha256'], hashlib.sha256(encoded).hexdigest())
                    else:
                        self.assertEqual(self.hook_output(event), expected)

    def test_invalid_html_file_references_are_denied_with_named_reasons(self):
        clean = self.html_file()
        root = Path(clean['path']).parent
        (root / 'nested').mkdir()
        (root / 'dir-link').symlink_to(root / 'nested', target_is_directory=True)
        nested = self.html_file('nested/body.html')
        (root / 'file-link').symlink_to(clean['path'])
        hard_linked = self.html_file('hard-linked.html')
        os.link(hard_linked['path'], root / 'second-link')
        group_writable = self.html_file('group-writable.html')
        Path(group_writable['path']).chmod(0o620)
        world_writable = self.html_file('world-writable.html')
        Path(world_writable['path']).chmod(0o602)
        cases = (
            ('digest mismatch', {**clean, 'sha256': '0' * 64}, 'SHA-256 mismatch'),
            ('invalid digest', {**clean, 'sha256': clean['sha256'].upper()}, '64 lowercase hex characters'),
            ('empty file', self.html_file('empty.html', b''), '1 to 2097152 bytes'),
            ('oversize', {**clean, 'bytes': 2097153}, '1 to 2097152 bytes'),
            ('boolean size', {**clean, 'bytes': True}, '1 to 2097152 bytes'),
            ('symlinked parent', {**nested, 'path': str(root / 'dir-link' / 'body.html')}, 'without following symlinks'),
            ('symlinked file', {**clean, 'path': str(root / 'file-link')}, 'without following symlinks'),
            ('hard link', hard_linked, 'exactly one hard link'),
            ('group-writable', group_writable, 'group or other users'),
            ('world-writable', world_writable, 'group or other users'),
            ('directory', {**clean, 'path': str(root / 'nested')}, 'regular file'),
            ('invalid UTF-8', self.html_file('invalid.html', b'\xff'), 'valid UTF-8'),
            ('relative path', {**clean, 'path': './body.html'}, 'absolute NFC path'),
            ('parent segment', {**clean, 'path': str(root) + '/nested/../body.html'}, 'absolute NFC path'),
            ('dot segment', {**clean, 'path': str(root) + '/./body.html'}, 'absolute NFC path'),
            ('repeated slash', {**clean, 'path': str(root) + '//body.html'}, 'absolute NFC path'),
            ('trailing slash', {**clean, 'path': clean['path'] + '/'}, 'absolute NFC path'),
            ('non-NFC path', {**clean, 'path': str(root / 'é.html')}, 'absolute NFC path'),
            ('missing file', {**clean, 'path': str(root / 'missing.html')}, 'without following symlinks'),
            ('null reference', None, 'html_file must be an object'),
        )
        for tool in ('create_input', 'update_input'):
            for case, reference, finding in cases:
                with self.subTest(tool=tool, case=case):
                    event = self.input_with_file(tool, reference)
                    self.assertIn(finding, self.hook_refusal(event))
                    self.assertFalse(self.last_receipt['resend_allowed'])

    @unittest.skipUnless(hasattr(os, 'O_PATH') and os.geteuid() != 0,
                         'Requires O_PATH and a non-root user.')
    def test_html_file_accepts_a_search_only_parent(self):
        directory = self.state.parents[1].resolve() / 'search-only'
        directory.mkdir()
        reference = self.html_file('search-only/body.html')
        directory.chmod(0o300)
        try:
            event = self.input_with_file('create_input', reference)
            self.assertIsNone(self.hook_output(event))
        finally:
            directory.chmod(0o700)

    @unittest.skipUnless(hasattr(os, 'O_PATH'), 'Requires O_PATH.')
    def test_html_file_denies_fifo_without_opening_it_for_reading(self):
        reference = self.html_file()
        fifo = Path(reference['path']).with_name('body.fifo')
        os.mkfifo(fifo)
        reference['path'] = str(fifo)
        real_open = os.open
        with patch.object(text_lint.os, 'open', wraps=real_open) as opened:
            with self.assertRaisesRegex(ValueError, 'content.html_file must be a regular file'):
                text_lint.read_html_file(reference)
        self.assertTrue(all(call.args[1] & os.O_PATH for call in opened.call_args_list))

    @unittest.skipUnless(hasattr(os, 'O_PATH'), 'Requires O_PATH.')
    def test_html_file_denies_a_reopened_descriptor_for_a_different_file(self):
        reference = self.html_file()
        other = self.html_file('other.html')
        real_open = os.open

        def open_other(path, flags, *args, **kwargs):
            if str(path).startswith('/proc/self/fd/'):
                path = other['path']
            return real_open(path, flags, *args, **kwargs)

        with patch.object(text_lint.os, 'open', side_effect=open_other):
            with self.assertRaisesRegex(ValueError, 'read descriptor does not match the pinned file'):
                text_lint.read_html_file(reference)

    def test_html_file_denies_declared_size_mismatch_before_reading(self):
        reference = self.html_file()
        reference['bytes'] += 1
        with patch.object(text_lint.os, 'fdopen', side_effect=AssertionError('The file must remain unread.')):
            with self.assertRaisesRegex(ValueError, 'size mismatch with the declared bytes'):
                text_lint.read_html_file(reference)

    def test_html_file_denies_a_short_read_after_matching_stat_size(self):
        reference = self.html_file(body=self.CLEAN_HTML + b'\n')
        reference['sha256'] = hashlib.sha256(self.CLEAN_HTML).hexdigest()
        real_fdopen = os.fdopen

        def truncate_before_read(fd, *args, **kwargs):
            Path(reference['path']).write_bytes(self.CLEAN_HTML)
            return real_fdopen(fd, *args, **kwargs)

        with patch.object(text_lint.os, 'fdopen', side_effect=truncate_before_read):
            with self.assertRaisesRegex(ValueError, 'read count mismatch with the declared bytes'):
                text_lint.read_html_file(reference)

    def test_html_file_conflicts_with_every_present_inline_html_value(self):
        reference = self.html_file()
        for tool in ('create_input', 'update_input'):
            for value in ('', None, self.CLEAN_HTML.decode('utf-8')):
                with self.subTest(tool=tool, html=value):
                    event = self.input_with_file(tool, reference)
                    event['tool_input']['content']['html'] = value
                    self.assertIn('Send exactly one of content.html and content.html_file.', self.hook_refusal(event))
                    self.assertFalse(self.last_receipt['resend_allowed'])

    def test_input_content_requires_an_html_source(self):
        for tool in ('create_input', 'update_input'):
            with self.subTest(tool=tool):
                event = self.input_event('input-one', content={'title': 'A result'})
                event['tool_name'] = 'mcp__bettercoding__' + tool
                self.assertIn('Send exactly one of content.html and content.html_file.', self.hook_refusal(event))

    def test_html_file_accepts_two_mib_and_json_encoded_content(self):
        body = self.CLEAN_HTML.ljust(2097152, b' ')
        event = self.input_with_file('create_input', self.html_file(body=body))
        event['tool_input']['content'] = json.dumps(event['tool_input']['content'])
        self.assertIsNone(self.hook_output(event))

    def test_html_file_receipt_marker_uses_the_inline_resend_path(self):
        self.seed(self.input_event('input-one'))
        receipt_id = self.last_receipt['id']
        marker = f'<!-- ultraship-receipt:{receipt_id} -->'.encode()
        reference = self.html_file(body=self.CLEAN_HTML + marker)
        event = self.input_with_file('create_input', reference)
        invalid = self.input_with_file('create_input', {**reference, 'sha256': '0' * 64})
        self.assertIn('SHA-256 mismatch', self.hook_refusal(invalid))
        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIsNone(self.hook_output(event))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIn('Receipt is consumed.', self.hook_refusal(event))

    def test_unclassified_input_requires_classification_before_retry(self):
        for tool in ('create_input', 'update_input'):
            with self.subTest(tool=tool):
                event = {'tool_name': 'mcp__bettercoding__' + tool,
                         'tool_input': {'content': {'html': '<p>The release waits.</p>'}}}
                reason = self.hook_refusal(event)
                self.assertEqual(reason, 'Output contract: Input HTML requires one explicit output-kind '
                                 'classification: decision or result. Keep the work pending. '
                                 + self.CLASSIFICATION_RETRY)
                self.assertFalse(self.last_receipt['resend_allowed'])
                event['tool_input']['content']['html'] = '<meta name="output-kind" content="result"><p>The release waits.</p>'
                self.assertIsNone(self.hook_output(event))

    def test_lint_off_keeps_input_classification_required(self):
        for setting in ('all', 'classification'):
            for tool in ('create_input', 'update_input'):
                with self.subTest(setting=setting, tool=tool), patch.dict(os.environ, {'SHIP_LINT_OFF': setting}):
                    event = self.input_event('input')
                    event['tool_name'] = 'mcp__bettercoding__' + tool
                    reason = self.hook_refusal(event)
                    self.assertEqual(reason, 'Output contract: Input HTML requires one explicit output-kind '
                                     'classification: decision or result. Keep the work pending. '
                                     + self.CLASSIFICATION_RETRY)
                    self.assertFalse(self.last_receipt['resend_allowed'])

    def test_each_lint_switch_skips_its_rule(self):
        long_result = '<meta name="output-kind" content="result"><p>' + 'word ' * 26 + '.</p>'
        decision = '<meta name="output-kind" content="decision"><p>Please decide.</p>'
        wall = 'Preserve every hold. Custody stays. Admission waits. Preserve the refusal.'
        cases = (
            ('glued', self.event(self.GLUED_TEXT), self.GLUED_FINDING),
            ('sentence', self.input_event('result', long_result), 'Write at most 25 words per sentence.'),
            ('sections', self.input_event('decision', decision), 'Missing section: Recommendation'),
            ('hold', self.event(wall), 'Keep any new hold in one line'),
            ('unicode', self.event(summary='\ud800'), 'Use valid Unicode in the message or Input.'),
        )
        for rule, event, finding in cases:
            with self.subTest(rule=rule):
                result = self.hook_output(event)
                self.assertIn(finding, result.get('additionalContext') or result['permissionDecisionReason'])
                for setting in (rule, 'all'):
                    with patch.dict(os.environ, {'SHIP_LINT_OFF': setting}):
                        self.assertIsNone(self.hook_output(event))

    def test_lint_switch_list_skips_only_named_rules(self):
        decision = ('<meta name="output-kind" content="decision"><p>' + self.GLUED_TEXT + ' '
                    + 'word ' * 26 + '.</p>')
        event = self.input_event('decision', decision)
        with patch.dict(os.environ, {'SHIP_LINT_OFF': ' glued, sentence , unknown '}):
            findings = self.hook_warning(event).split(self.WARN, 1)[0]
            self.assertNotIn(self.GLUED_FINDING, findings)
            self.assertNotIn('Write at most 25 words per sentence.', findings)
            self.assertIn('Missing section: Recommendation', findings)
            self.assertEqual(self.cli_output('result', decision), '')
            self.assertIn('Missing section: Recommendation', self.cli_output('decision', decision))

    def test_malformed_payload_remains_denied(self):
        reason = self.hook_refusal({'tool_name': 'SendMessage', 'tool_input': ['malformed']})
        self.assertIn("'list' object has no attribute 'get'", reason)
        self.assertFalse(self.last_receipt['resend_allowed'])

    def test_receipt_has_all_fields_and_valid_mac(self):
        event = self.event()
        findings = ['Missing section: Facts', 'Missing section: Decision', 'Missing section: Next']
        receipt = text_lint.write_receipt(event, findings, True, None)
        self.assertEqual(set(receipt), {'id', 'session_id', 'tool_use_id', 'agent_id', 'tool_name',
                         'recipient', 'input_sha256', 'fields_sha256', 'findings', 'formatting_only',
                         'resend_allowed', 'parent', 'created_at', 'mac'})
        self.assertEqual(len(list((self.state / 'receipts').glob('*.json'))), 1)
        for field in ('session_id', 'tool_use_id', 'agent_id', 'tool_name'):
            self.assertEqual(receipt[field], event[field])
        self.assertEqual(receipt['recipient'], 'chief')
        self.assertEqual(receipt['findings'], ['Missing section: Facts', 'Missing section: Decision', 'Missing section: Next'])
        self.assertTrue(receipt['formatting_only'])
        self.assertTrue(receipt['resend_allowed'])
        self.assertIsNone(receipt['parent'])
        self.assertEqual(receipt['created_at'], '2026-11-15T12:00:00Z')
        key = (self.state / 'key').read_bytes()
        self.assertEqual(len(key), 32)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / 'key').stat().st_mode), 0o600)
        body = {k: v for k, v in receipt.items() if k != 'mac'}
        encode = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        self.assertEqual(receipt['mac'], hmac.new(key, encode(body), hashlib.sha256).hexdigest())
        self.assertEqual(receipt['input_sha256'], hashlib.sha256(encode(event['tool_input'])).hexdigest())
        self.assertEqual(receipt['fields_sha256'], hashlib.sha256(encode({'to': 'chief'})).hexdigest())

    def test_mixed_format_findings_warn_in_one_response(self):
        wall = 'Preserve every hold. Custody stays. Admission waits. Preserve the refusal.'
        warning = self.hook_warning(self.event(self.GLUED_TEXT + ' ' + wall))
        self.assertIn(self.GLUED_FINDING, warning)
        self.assertIn('Keep any new hold in one line', warning)
        self.assertFalse(self.state.exists())

    def test_input_title_and_body_findings_are_collected(self):
        event = {'tool_name': 'mcp__bettercoding__create_input', 'tool_input': {'content': {
            'title': ' '.join(['word'] * 26),
            'html': '<meta name="output-kind" content="decision"><p>The release waits.</p>'}}}
        warning = self.hook_warning(event)
        self.assertIn('Write at most 25 words per sentence.', warning)
        self.assertIn('Missing section: Recommendation', warning)
        self.assertFalse(self.state.exists())

    def test_forged_and_edited_receipts_fail_mac(self):
        for edit in ('mac', 'recipient'):
            with self.subTest(edit=edit):
                receipt = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
                receipt[edit] = '0' * 64 if edit == 'mac' else 'another-chief'
                (self.state / 'receipts' / (receipt['id'] + '.json')).write_text(json.dumps(receipt))
                reason = self.hook_refusal(self.resend(receipt['id']))
                self.assertIn('Invalid receipt mac.', reason)
                self.assertFalse(self.last_receipt['resend_allowed'])

    def test_valid_resend_passes_once_and_comments_are_invisible(self):
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        event = self.resend(receipt_id)
        self.assertNotIn('ultraship-receipt', ''.join(text_lint.VisibleText(event['tool_input']['message']).parts))
        self.assertIsNone(self.hook_output(event))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIn('Receipt is consumed.', self.hook_refusal(event))
        self.assertFalse(self.last_receipt['resend_allowed'])

    def test_invalid_citation_leaves_every_matching_receipt_citable(self):
        """Catch an invalid citation that blocks a corrected resend."""
        self.seed(self.event())
        first_id = self.last_receipt['id']
        second = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
        invalid = self.resend(first_id)
        invalid['tool_input']['message'] += '\n<!-- ultraship-receipt:' + second['id'] + ' -->'

        reason = self.hook_refusal(invalid)

        self.assertIn('Invalid receipt citation: require exactly one well-formed marker.', reason)
        self.assertIn('Well-formed markers: 2. Marker names: 2.', reason)
        self.assertFalse(self.last_receipt['resend_allowed'])
        for receipt_id in (first_id, second['id']):
            with self.subTest(receipt_id=receipt_id):
                self.assertIsNone(self.hook_output(self.resend(receipt_id)))

    def test_invalid_citation_preserves_another_recipients_receipt(self):
        """Catch an invalid citation that spends another recipient's resend permission."""
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        self.seed(self.event(to='another-chief'))
        other_id = self.last_receipt['id']
        invalid = self.resend(receipt_id)
        invalid['tool_input']['message'] += '\n<!-- ultraship-receipt:' + receipt_id + ' -->'

        self.assertIn('Invalid receipt citation:', self.hook_refusal(invalid))
        other = self.resend(other_id)
        other['tool_input']['to'] = 'another-chief'
        self.assertIsNone(self.hook_output(other))
        self.assertTrue((self.state / 'receipts' / (other_id + '.consumed')).exists())

    def test_receipt_after_citation_refusal_remains_citable(self):
        """Catch a citation refusal that blocks a later receipt for the same identity."""
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        invalid = self.resend(receipt_id)
        invalid['tool_input']['message'] += '\n<!-- ultraship-receipt:' + receipt_id + ' -->'
        self.assertIn('Invalid receipt citation:', self.hook_refusal(invalid))
        with patch.object(text_lint, 'now', return_value=self.clock + timedelta(seconds=1)):
            later = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
            self.assertIsNone(self.hook_output(self.resend(later['id'])))
        self.assertTrue((self.state / 'receipts' / (later['id'] + '.consumed')).exists())

    def test_unknown_citation_leaves_the_real_receipt_citable(self):
        """Catch an unknown-ID citation denial that blocks the real receipt."""
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        self.assertIn('Invalid receipt citation:', self.hook_refusal(self.resend('0' * 32)))
        self.assertFalse(self.last_receipt['resend_allowed'])
        self.assertIsNone(self.hook_output(self.resend(receipt_id)))

    def test_citation_refusal_preserves_other_identity_receipts(self):
        """Catch refusal markers that also spend another session, agent, tool, or non-prose identity."""
        for field in ('session_id', 'agent_id', 'tool_name', 'scope'):
            with self.subTest(field=field):
                first = self.input_event(field) if field == 'tool_name' else self.event(to=field + '-chief')
                receipt = text_lint.write_receipt(first, ['Missing section: Facts'], True, None)
                other = self.input_event(field) if field == 'tool_name' else self.event(to=field + '-chief')
                if field == 'scope':
                    other['tool_input']['scope'] = 'another-scope'
                elif field == 'tool_name':
                    other['tool_name'] = 'mcp__bettercoding__update_input'
                else:
                    other[field] = 'another-identity'
                other_receipt = text_lint.write_receipt(other, ['Missing section: Facts'], True, None)
                marker = '<!-- ultraship-receipt:' + receipt['id'] + ' -->'
                if field == 'tool_name':
                    first['tool_input']['content']['html'] += marker + marker
                else:
                    first['tool_input']['message'] += marker + marker
                self.assertIn('Invalid receipt citation:', self.hook_refusal(first))
                if field == 'tool_name':
                    other['tool_input']['content']['html'] = (
                        '<meta name="output-kind" content="result"><p>The review passes.</p>'
                        '<!-- ultraship-receipt:' + other_receipt['id'] + ' -->')
                else:
                    other['tool_input']['message'] = self.resend(other_receipt['id'])['tool_input']['message']
                self.assertIsNone(self.hook_output(other))
                self.assertTrue((self.state / 'receipts' / (other_receipt['id'] + '.consumed')).exists())

    def test_warning_templates_require_no_receipt(self):
        for template in (text_lint.PEER_TEMPLATE, text_lint.INPUT_TEMPLATE):
            self.assertNotIn('receipt marker', template)

    def test_sendmessage_backfilled_preview_cites_canonical_body_once(self):
        """Catch a generated preview that duplicates a valid receipt marker in the canonical body."""
        fields = {'type': 'message', 'recipient': 'chief', 'recipient_kind': 'agent'}
        self.seed(self.event(content='The review passes.', **fields))
        receipt_id = self.last_receipt['id']
        message = ('<!-- ultraship-receipt:' + receipt_id + ' -->\n'
                   'The review passes.\nFacts: Checks pass.\nDecision: Continue.\nNext: Resume.')
        resend = self.event(message, content=message[:49] + '…', **fields)

        self.assertIsNone(self.hook_output(resend))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIn('Receipt is consumed.', self.hook_refusal(resend))

    def test_sendmessage_content_fallback_still_cites_receipt(self):
        """Catch receipt parsing that drops content when SendMessage has no message field."""
        first = self.event(content='The review passes.')
        first['tool_input'].pop('message')
        self.seed(first)
        receipt_id = self.last_receipt['id']
        resend = self.resend(receipt_id)
        resend['tool_input']['content'] = resend['tool_input'].pop('message')

        self.assertIsNone(self.hook_output(resend))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())

    def test_sendmessage_duplicate_body_and_summary_markers_stay_invalid(self):
        """Catch canonical body parsing that admits duplicate markers in message or summary."""
        for field in ('message', 'summary'):
            with self.subTest(field=field):
                first = self.event(to=field + '-chief')
                self.seed(first)
                receipt_id = self.last_receipt['id']
                resend = self.resend(receipt_id)
                resend['tool_input']['to'] = field + '-chief'
                marker = '<!-- ultraship-receipt:' + receipt_id + ' -->'
                resend['tool_input'][field] = resend['tool_input'].get(field, '') + '\n' + marker

                reason = self.hook_refusal(resend)

                self.assertIn('Invalid receipt citation: require exactly one well-formed marker.', reason)
                self.assertIn('Well-formed markers: 2. Marker names: 2.', reason)
                self.assertFalse(self.last_receipt['resend_allowed'])

    def test_receipt_binds_the_sending_agent(self):
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        self.assertTrue(self.last_receipt['formatting_only'])
        self.assertTrue(self.last_receipt['resend_allowed'])
        sibling = self.resend(receipt_id)
        sibling['agent_id'] = 'agent-two'
        self.assertIn('Receipt sender differs.', self.hook_refusal(sibling))
        self.assertFalse(self.last_receipt['resend_allowed'])
        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        valid = 'Facts: Checks pass.\nDecision: Continue.\nNext: Resume.'
        sibling = self.event(valid)
        sibling['agent_id'] = 'agent-two'
        self.assertIsNone(self.hook_output(sibling))
        self.assertIsNone(self.hook_output(self.resend(receipt_id)))
        self.assertEqual(list((self.state / 'pending').glob('*')), [])
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIn('Receipt is consumed.', self.hook_refusal(self.resend(receipt_id)))

    def assert_entrypoint_allows(self, event):
        with self.assertRaises(json.JSONDecodeError) as empty_output:
            self.entrypoint_output(json.dumps(event))
        self.assertEqual(empty_output.exception.doc, '')

    def test_relay_preserves_the_owners_single_resend(self):
        receipt_id = self.seed()
        path = self.state / 'receipts' / (receipt_id + '.json')
        receipt_bytes = path.read_bytes()
        relay = self.resend(receipt_id)
        relay['agent_id'] = None
        relay['tool_input']['to'] = 'agent-one'

        self.assert_entrypoint_allows(relay)

        self.assertEqual(path.read_bytes(), receipt_bytes)
        self.assertFalse(path.with_suffix('.consumed').exists())
        self.assert_entrypoint_allows(self.resend(receipt_id))
        self.assertTrue(path.with_suffix('.consumed').exists())
        result = self.entrypoint_output(json.dumps(self.resend(receipt_id)))
        self.assertIn('Receipt is consumed.', result['permissionDecisionReason'])

    def test_relay_refuses_a_different_recipient(self):
        receipt_id = self.seed()
        relay = self.resend(receipt_id)
        relay['agent_id'] = None
        relay['tool_input']['to'] = 'agent-one'
        self.assert_entrypoint_allows(relay)
        relay['tool_input']['to'] = 'agent-two'

        result = self.entrypoint_output(json.dumps(relay))

        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn('Receipt sender differs.', result['permissionDecisionReason'])
        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())

    def receipt_id(self, result):
        return re.search(r'Receipt: `([0-9a-f]{32})`', result['permissionDecisionReason'])[1]

    def test_null_receipt_owner_cannot_relay_to_an_absent_recipient(self):
        owner = self.event()
        owner['agent_id'] = None
        receipt_id = self.seed(owner)
        cited = self.resend(receipt_id)
        cited['tool_input'].pop('to')
        prompt = cited['tool_input']['message']
        agent = {**cited, 'tool_name': 'Agent', 'tool_input': {'prompt': prompt}}
        for event in (agent, cited):
            with self.subTest(tool=event['tool_name']):
                result = self.entrypoint_output(json.dumps(event))
                self.assertEqual(result['permissionDecision'], 'deny')
                self.assertIn('Receipt sender differs.', result['permissionDecisionReason'])
                self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())

    def test_self_addressed_citation_consumes_the_owners_resend(self):
        receipt_id = self.seed(self.event(to='agent-one'))
        resend = self.resend(receipt_id)
        resend['tool_input']['to'] = 'agent-one'

        self.assert_entrypoint_allows(resend)

        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        result = self.entrypoint_output(json.dumps(resend))
        self.assertIn('Receipt is consumed.', result['permissionDecisionReason'])

    def test_relay_with_format_finding_warns_without_consuming_receipt(self):
        receipt_id = self.seed()
        relay = self.resend(receipt_id, self.GLUED_TEXT)
        relay['agent_id'] = None
        relay['tool_input']['to'] = 'agent-one'
        self.assertIn(self.GLUED_FINDING, self.hook_warning(relay))
        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIsNone(self.hook_output(self.resend(receipt_id)))

    def test_session_recipient_tool_and_fields_are_bound(self):
        for field in ('session_id', 'recipient', 'tool_name', 'fields', 'null_session'):
            with self.subTest(field=field):
                receipt = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
                event = self.resend(receipt['id'])
                if field == 'session_id':
                    event[field] = 'session-two'
                elif field == 'null_session':
                    event['session_id'] = None
                elif field == 'recipient':
                    event['tool_input']['to'] = 'another-chief'
                elif field == 'fields':
                    event['tool_input']['scope'] = 'new-scope'
                else:
                    marker = event['tool_input']['message']
                    event['tool_name'] = 'mcp__bettercoding__create_input'
                    event['tool_input'] = {'content': {'html': marker}}
                self.assertIn('Invalid receipt citation:', self.hook_refusal(event))
                self.assertFalse(self.last_receipt['resend_allowed'])

    def test_input_resend_preserves_parsed_non_prose_fields(self):
        event = {'session_id': 'session-one', 'tool_name': 'mcp__bettercoding__create_input',
                 'tool_input': {'workspace_id': 'workspace-one', 'content': json.dumps({
                     'title': 'A result', 'html': '<p>The review passes.</p>',
                     'contract': {'allow_text': True}})}}
        self.seed(event)
        receipt_id = self.last_receipt['id']
        self.assertEqual(self.last_receipt['recipient'], 'workspace-one')
        content = json.loads(event['tool_input']['content'])
        content['html'] = ('<meta name="output-kind" content="result"><p>The review passes.</p>'
                           '<!-- ultraship-receipt:' + receipt_id + ' -->')
        event['tool_input']['content'] = content
        self.assertIsNone(self.hook_output(event))

    def input_event(self, key, html='<p>The review passes.</p>', **fields):
        return {'session_id': 'session-one', 'tool_use_id': 'tool-one', 'agent_id': 'agent-one',
                'tool_name': 'mcp__bettercoding__create_input',
                'tool_input': {'workspace_id': 'workspace-one', 'external_key': key,
                               'content': {'html': html}, **fields}}

    def test_unrelated_input_passes_and_keeps_the_first_receipt_open(self):
        self.seed(self.input_event('input-one'))
        receipt_id = self.last_receipt['id']
        self.assertTrue(self.last_receipt['formatting_only'])
        self.assertTrue(self.last_receipt['resend_allowed'])

        unrelated = self.input_event(
            'input-two', '<meta name="output-kind" content="result"><p>The checks pass.</p>')
        unrelated['tool_use_id'] = 'tool-two'
        self.assertIsNone(self.hook_output(unrelated))

        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        resend = self.input_event('input-one', '<meta name="output-kind" content="result">'
                                  '<p>The review passes.</p><!-- ultraship-receipt:' + receipt_id + ' -->')
        self.assertIsNone(self.hook_output(resend))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())

    def test_uncited_corrected_input_passes_and_keeps_its_receipt(self):
        """Catch a pending check that refuses an uncited corrected Input."""
        self.seed(self.input_event('input-one'))
        receipt_id = self.last_receipt['id']
        replay = self.input_event('input-one', '<meta name="output-kind" content="result">'
                                 '<p>The review passes.</p>')
        replay['tool_use_id'] = 'tool-two'

        self.assertIsNone(self.hook_output(replay))

        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertFalse((self.state / 'pending').exists())

    def test_input_cannot_cite_another_external_keys_receipt(self):
        self.seed(self.input_event('input-one'))
        receipt_id = self.last_receipt['id']
        copied = self.input_event('input-two', '<meta name="output-kind" content="result">'
                                 '<p>The review passes.</p><!-- ultraship-receipt:' + receipt_id + ' -->')

        reason = self.hook_refusal(copied)
        self.assertEqual(reason, 'Output contract: Invalid receipt citation: Receipt tool, recipient '
                         'or non-prose fields differ. Keep the work pending. Remove the receipt '
                         'marker and resend with the same action, recipient and scope.')
        self.assertFalse(self.last_receipt['resend_allowed'])
        self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())

    def test_input_key_matches_the_shared_hook_fixture(self):
        self.seed(self.input_event('input-one'))
        self.assertEqual(self.last_receipt['input_key'],
                         '4acd0ff543a7910ac07be012ae7398e564230fb519bce47a535abe0d24f56413')

    def test_expiry_uses_injected_clock(self):
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        with patch.object(text_lint, 'now', return_value=self.clock + timedelta(hours=24, microseconds=1)):
            self.assertIn('Receipt expires after 24 hours.', self.hook_refusal(self.resend(receipt_id)))
        self.assertFalse(self.last_receipt['resend_allowed'])

    def test_cited_resend_with_format_finding_warns_and_consumes(self):
        receipt_id = self.seed()
        self.assertIn(self.GLUED_FINDING, self.hook_warning(self.resend(receipt_id, self.GLUED_TEXT)))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIsNone(self.hook_output(self.event('Facts: Checks pass.\nDecision: Continue.\nNext: Resume.')))

    def test_write_failure_keeps_citation_denied_and_gives_retry(self):
        event = self.resend('0' * 32)
        with patch.object(text_lint, 'write_receipt', side_effect=OSError('disk full')):
            result = self.hook_output(event)
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn('Remove the receipt marker and resend', result['permissionDecisionReason'])
        self.assertFalse(self.state.exists())

    def test_bad_citations_and_unsafe_files_fail_closed(self):
        for case in ('missing', 'symlink', 'directory', 'oversized', 'json', 'malformed', 'multiple'):
            with self.subTest(case=case):
                receipt = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
                receipt_id = receipt['id']
                path = self.state / 'receipts' / (receipt_id + '.json')
                event = self.resend(receipt_id)
                if case in ('missing', 'symlink', 'directory'):
                    path.unlink()
                    if case == 'symlink':
                        path.symlink_to(self.state / 'key')
                    elif case == 'directory':
                        path.mkdir()
                elif case == 'oversized':
                    path.write_bytes(b'x' * (16 * 1024 + 1))
                elif case == 'json':
                    path.write_text('{')
                elif case == 'malformed':
                    event['tool_input']['message'] = event['tool_input']['message'].replace(receipt_id, 'BAD')
                else:
                    event['tool_input']['message'] += '\n<!-- ultraship-receipt:' + receipt_id + ' -->'
                self.assertIn('Invalid receipt citation:', self.hook_refusal(event))
                self.assertFalse(self.last_receipt['resend_allowed'])
                if case == 'directory':
                    path.rmdir()

    def test_pruning_removes_old_pairs_and_keeps_young_pairs(self):
        directory = self.state / 'receipts'
        directory.mkdir(parents=True)
        pending = self.state / 'pending'
        pending.mkdir()
        stale = pending / 'stale'
        stale.write_text('missing')
        old = self.clock.timestamp() - 8 * 24 * 3600
        os.utime(stale, (old, old))
        for index in range(2002):
            path = directory / (f'{index:032x}' + '.json')
            path.write_text('{}')
            marker = path.with_suffix('.consumed')
            marker.touch()
            modified = old if index == 0 else self.clock.timestamp() - (25 * 3600 if index == 1 else index)
            os.utime(path, (modified, modified))
            os.utime(marker, (modified, modified))
        text_lint.prune_receipts(directory)
        self.assertEqual(len(list(directory.glob('*.json'))), 2000)
        for index in (0, 1):
            self.assertFalse((directory / (f'{index:032x}' + '.json')).exists())
            self.assertFalse((directory / (f'{index:032x}' + '.consumed')).exists())
        for index in range(2, 2002):
            self.assertTrue((directory / (f'{index:032x}' + '.json')).exists())
            self.assertTrue((directory / (f'{index:032x}' + '.consumed')).exists())
        self.assertFalse(stale.exists())
        result = self.hook_output(self.resend('f' * 32))
        self.assertIn('Remove the receipt marker and resend', result['permissionDecisionReason'])
        self.assertEqual(len(list(directory.glob('*.json'))), 2000)
        self.assertEqual(len(list(directory.glob('*.consumed'))), 2000)

    def test_receipt_size_and_finding_bounds(self):
        receipt = text_lint.write_receipt(self.event(), ['x' * 501], False, None)
        self.assertEqual(receipt['findings'], ['x' * 500])
        with self.assertRaisesRegex(OSError, 'Receipt exceeds 16 KiB'):
            text_lint.write_receipt(self.event(), ['x' * 500] * 40, False, None)

    def test_hook_entrypoint_keeps_unreadable_event_denied(self):
        result = self.entrypoint_output('{')
        self.assertEqual(result['permissionDecision'], 'deny')
        receipt_id = self.receipt_id(result)
        receipt = json.loads((self.state / 'receipts' / (receipt_id + '.json')).read_text())
        self.assertFalse(receipt['resend_allowed'])
        for field in ('session_id', 'agent_id', 'tool_use_id'):
            self.assertIsNone(receipt[field])

    def test_invalid_unicode_remains_denied_with_or_without_headings(self):
        for suffix in ('', '\nFacts: Checks pass.\nDecision: Continue.\nNext: Resume.'):
            with self.subTest(headings=bool(suffix)):
                event = self.event('\ud800' + suffix)
                result = self.entrypoint_output(json.dumps(event))
                self.assertEqual(result.get('permissionDecision'), 'deny')
                self.assertIn('Use valid Unicode in the message or Input. Keep the work pending. '
                              + self.UNICODE_RETRY, result['permissionDecisionReason'])
                event['tool_input']['message'] = 'é' + suffix
                self.assertIsNone(self.hook_output(event))

    def test_invalid_unicode_in_message_summary_remains_denied(self):
        event = self.event('Facts: Checks pass.\nDecision: Continue.\nNext: Resume.', summary='\ud800')
        result = self.hook_output(event)
        self.assertIsNotNone(result)
        self.assertEqual(result.get('permissionDecision'), 'deny')
        self.assertIn('Use valid Unicode in the message or Input. Keep the work pending. '
                      + self.UNICODE_RETRY, result['permissionDecisionReason'])

    def test_invalid_unicode_finding_and_remedy_appear_once(self):
        reason = self.hook_refusal(self.event('\ud800', content='\ud801', summary='\ud802'))
        self.assertEqual(reason, 'Output contract: Use valid Unicode in the message or Input. '
                         'Keep the work pending. ' + self.UNICODE_RETRY)

    def test_conflicting_classification_attributes_keep_input_denied(self):
        for tool in ('create_input', 'update_input'):
            for tag in ('<meta name="output-kind" content="unknown" content="decision">',
                        '<meta name="other" name="output-kind" content="decision">',
                        '<meta name="output-kind" name="other" content="result">'
                        '<meta name="output-kind" content="decision">'):
                with self.subTest(tool=tool, tag=tag):
                    event = {'tool_name': 'mcp__bettercoding__' + tool,
                             'tool_input': {'content': {'html': tag + '<p>Please decide.</p>'}}}
                    result = self.hook_output(event)
                    self.assertEqual(result.get('permissionDecision'), 'deny')
                    self.assertIn('Input HTML requires one explicit output-kind classification: decision or result. '
                                  'Keep the work pending. ' + self.CLASSIFICATION_RETRY,
                                  result['permissionDecisionReason'])

    def test_format_warning_without_session_needs_no_receipt(self):
        for session in (None, '', 123):
            event = self.event(self.GLUED_TEXT)
            event['session_id'] = session
            self.assertIn(self.GLUED_FINDING, self.hook_warning(event))
            self.assertFalse(self.state.exists())

    def test_future_receipt_refused_at_one_microsecond(self):
        with patch.object(text_lint, 'now', return_value=self.clock + timedelta(microseconds=1)):
            receipt = text_lint.write_receipt(self.event(), ['Missing section: Facts'], True, None)
        self.assertIn('Receipt creation is in the future.', self.hook_refusal(self.resend(receipt['id'])))
        self.assertFalse(self.last_receipt['resend_allowed'])
        self.assertFalse((self.state / 'receipts' / (receipt['id'] + '.consumed')).exists())

    def test_uncited_corrected_message_passes_after_a_format_warning(self):
        self.assertIn(self.GLUED_FINDING, self.hook_warning(self.event(self.GLUED_TEXT)))
        self.assertIsNone(self.hook_output(self.event('Send the 2026 deadline by November 8.')))
        self.assertFalse(self.state.exists())

    def test_agent_citation_never_consumes_a_send_receipt(self):
        self.seed(self.event())
        receipt_id = self.last_receipt['id']
        self.assertTrue(self.last_receipt['formatting_only'])
        self.assertTrue(self.last_receipt['resend_allowed'])
        for tool in ('Agent', 'Task'):
            with self.subTest(tool=tool):
                event = {'session_id': 'session-one', 'agent_id': 'agent-one', 'tool_name': tool,
                         'tool_input': {'subagent_type': 'ship:writer--sol', 'prompt': 'word ' * 26}}
                before = list((self.state / 'receipts').glob('*.json'))
                self.assertIsNone(self.hook_output(event))
                self.assertEqual(list((self.state / 'receipts').glob('*.json')), before)
                event['tool_input']['prompt'] += '<!-- ultraship-receipt:' + receipt_id + ' -->'
                event['session_id'] = 'another-session'
                self.assertIn('Receipt session differs', self.hook_refusal(event))
                self.assertFalse(self.last_receipt['resend_allowed'])
                event['session_id'] = 'session-one'
                self.assertIn('Receipt tool, recipient or non-prose fields differ.', self.hook_refusal(event))
                self.assertFalse(self.last_receipt['resend_allowed'])
                self.assertFalse((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIsNone(self.hook_output(self.resend(receipt_id)))
        self.assertTrue((self.state / 'receipts' / (receipt_id + '.consumed')).exists())
        self.assertIn('Receipt is consumed', self.hook_refusal(self.resend(receipt_id)))
        self.assertFalse(self.last_receipt['resend_allowed'])

    def test_unexpected_lint_failure_remains_denied(self):
        with patch.object(text_lint, 'outgoing', side_effect=RuntimeError('unexpected')):
            result = self.hook_output(self.event())
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn('unexpected', result['permissionDecisionReason'])

    def test_receipt_unlocks_only_format_refusals(self):
        receipt_id = self.seed()
        receipt = json.loads((self.state / 'receipts' / (receipt_id + '.json')).read_bytes())
        self.assertTrue(receipt['resend_allowed'])
        marker = '<!-- ultraship-receipt:' + receipt_id + ' -->'
        credential_dir = self.state.parent / 'gh'
        env = {**os.environ, 'GH_CONFIG_DIR': str(credential_dir)}
        cases = (
            ('Agent', {'subagent_type': 'ship:writer--sol', 'model': 'opus', 'prompt': marker}, 'pin their own model'),
            ('Bash', {'command': 'git push origin HEAD # ' + marker}, 'Writers never push'),
            ('Write', {'file_path': str(credential_dir / 'hosts.yml'), 'content': marker},
             'Writers do not edit GitHub CLI configuration.'),
            ('Write', {'file_path': str(self.state.parent / '.claude/settings.json'), 'content': marker},
             'Writers do not edit harness configuration.'),
            ('Bash', {'command': 'gh repo delete owner/repo --yes # ' + marker}, 'Writers never push'),
            ('Bash', {'command': 'cat ' + str(self.state / 'key') + ' # ' + marker}, 'custody rule'),
        )
        for tool, inputs, reason in cases:
            with self.subTest(tool=tool, reason=reason):
                event = {'session_id': 'session-one', 'agent_type': 'ship:writer--sol',
                         'cwd': str(ROOT), 'tool_name': tool, 'tool_input': inputs}
                process = subprocess.run([sys.executable, str(ROOT / 'plugins/ship/hooks/ultraship.py'), 'pre'],
                                         input=json.dumps(event), text=True, capture_output=True, env=env, cwd=ROOT, check=True)
                denial = json.loads(process.stdout)['hookSpecificOutput']
                self.assertEqual(denial['permissionDecision'], 'deny')
                self.assertIn(reason, denial['permissionDecisionReason'])
        non_format_id = text_lint.write_receipt(self.event(), ['Content refusal'], False, None)['id']
        self.assertIn('This receipt cannot authorize this call. Fix the cause and retry, or ask your superior.',
                      self.hook_refusal(self.resend(non_format_id)))
        self.assertIsNone(self.hook_output(self.event('Facts: Checks pass.\nDecision: Continue.\nNext: Resume.')))

    def test_all_lint_off_preserves_safety_denials(self):
        env = {**os.environ, 'SHIP_LINT_OFF': 'all', 'GH_CONFIG_DIR': str(self.state.parent / 'gh')}
        cases = (
            ('Bash', {'command': 'git push origin HEAD'}, 'Writers never push'),
            ('Bash', {'command': 'gh pr merge 1'}, 'Writers never push'),
            ('Bash', {'command': 'gh workflow run deploy.yml'}, 'Writers never push'),
            ('Write', {'file_path': str(self.state.parent / 'gh/hosts.yml')},
             'Writers do not edit GitHub CLI configuration.'),
            ('Write', {'file_path': str(self.state.parent / '.claude/settings.json')},
             'Writers do not edit harness configuration.'),
            ('Read', {'file_path': str(self.state / 'key')}, 'custody rule'),
            ('Agent', {'subagent_type': 'ship:writer--sol', 'model': 'opus'}, 'pin their own model'),
            ('mcp__bettercoding__create_input', {}, 'Only the driver maintains Inputs.'),
        )
        for tool, inputs, reason in cases:
            with self.subTest(tool=tool, reason=reason):
                event = {'agent_type': 'ship:writer--sol', 'cwd': str(ROOT),
                         'tool_name': tool, 'tool_input': inputs}
                process = subprocess.run([sys.executable, str(ROOT / 'plugins/ship/hooks/ultraship.py'), 'pre'],
                                         input=json.dumps(event), text=True, capture_output=True, env=env, cwd=ROOT, check=True)
                denial = json.loads(process.stdout)['hookSpecificOutput']
                self.assertEqual(denial['permissionDecision'], 'deny')
                self.assertIn(reason, denial['permissionDecisionReason'])
        with patch.dict(os.environ, {'SHIP_LINT_OFF': 'all'}):
            self.assertIn('Invalid receipt citation:', self.hook_refusal(self.resend('0' * 32)))
            self.assertFalse(self.last_receipt['resend_allowed'])

    def test_failed_first_key_write_allows_next_refusal_receipt(self):
        event = self.resend('0' * 32)
        with patch.object(text_lint.os, 'urandom', side_effect=OSError('random source unavailable')):
            result = self.hook_output(event)
        self.assertEqual(result['permissionDecision'], 'deny')
        self.assertIn('Remove the receipt marker and resend', result['permissionDecisionReason'])
        self.assertFalse((self.state / 'key').exists())
        self.hook_refusal(event)
        self.assertFalse(self.last_receipt['resend_allowed'])
        self.assertEqual(len((self.state / 'key').read_bytes()), 32)

    def test_key_symlink_is_refused(self):
        self.state.mkdir(parents=True)
        target = self.state.parent / 'untrusted-key'
        target.write_bytes(b'k' * 32)
        (self.state / 'key').symlink_to(target)
        with self.assertRaises(OSError):
            text_lint.receipt_key()

    def test_expiry_allows_exactly_24_hours(self):
        self.seed(self.event())
        event = self.resend(self.last_receipt['id'])
        with patch.object(text_lint, 'now', return_value=self.clock + timedelta(hours=24)):
            self.assertIsNone(self.hook_output(event))

    def test_racing_first_writers_share_one_key(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            keys = list(pool.map(lambda _: text_lint.receipt_key(), range(2)))
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[0], (self.state / 'key').read_bytes())

    def test_self_test_and_lint_modes_write_nothing(self):
        for mode, prose in (('--self-test', ''), ('peer', 'Facts: Checks pass.\nDecision: Continue.\nNext: Resume.'),
                            ('decision', 'What is wrong\nWhy now\nOptions\nRecommendation\nIf no answer'),
                            ('result', 'The review passes.')):
            with self.subTest(mode=mode), patch('sys.argv', ['text_lint.py', mode]), \
                    patch('sys.stdin', io.StringIO(prose)):
                runpy.run_path(str(ROOT / 'plugins/ship/hooks/text_lint.py'), run_name='__main__')
            self.assertFalse(self.state.exists())


if __name__ == '__main__':
    unittest.main()

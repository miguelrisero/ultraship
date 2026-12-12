"""Offline site discovery, brief delivery and admission contracts. No installed profile reads."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import check_site_admission as admission

SHIP = admission.SHIP
site = admission.load('ship_site', SHIP / 'scripts/site.py')
POLICY = (SHIP / 'skills/ship/references/owner-decisions.md').read_text()
RECORD = {'revision': 'a' * 64, 'source': 'fixed', 'org.allow': ['Example-1'],
          'merge.method': 'ready', 'review.bot': '', 'tracker': ''}
BOUND = {'site': RECORD, 'site_sha256': RECORD['revision']}


class SiteTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.reader = root / 'read-profile'
        self.fixed = root / 'profile.json'
        self.calls = root / 'calls'
        self.enterContext(patch.object(site, 'READER', str(self.reader)))
        self.enterContext(patch.object(site, 'FIXED_PROFILE', str(self.fixed)))
        self.enterContext(patch.dict(os.environ, {'HOME': str(root)}, clear=True))

    def stub(self, code=0, record=RECORD, *, stdout=None, stderr=b''):
        if stdout is None:
            stdout = json.dumps(record).encode() if code == 0 else b''
        self.reader.write_text(
            f'#!{sys.executable} -I\nimport sys\n'
            f'with open({str(self.calls)!r}, "a") as log: print(*sys.argv[1:], file=log)\n'
            f'sys.stdout.buffer.write({stdout!r})\nsys.stderr.buffer.write({stderr!r})\n'
            f'sys.exit({code})\n')
        self.reader.chmod(0o700)

    def command(self, *args, hold=False):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            status = site.main(args)
        if hold:
            self.assertEqual((status, out.getvalue()), (1, ''))
            self.assertTrue(err.getvalue().startswith('Hold: '))
            self.assertNotIn('private diagnostic', err.getvalue())
        else:
            self.assertEqual((status, err.getvalue()), (0, ''))
            return json.loads(out.getvalue())

    def test_exact_installed_paths_and_cli(self):
        self.assertEqual(site.READER, str(self.reader))
        source = (SHIP / 'scripts/site.py').read_text()
        self.assertIn("READER = '/opt/patricia-coding/profiles/read-profile'", source)
        self.assertIn("FIXED_PROFILE = '/etc/patricia-coding/profile.json'", source)
        self.fixed.touch()
        self.stub()
        self.command('extra', hold=True)
        self.command('--profile', 'other', hold=True)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.command(), BOUND)
        self.assertEqual(self.calls.read_text(), '--root-owned site\n')

    def test_selection_is_exclusive(self):
        os.environ['PATRICIA_PROFILE'] = 'other'
        self.fixed.touch()
        self.stub(record=dict(RECORD, source='explicit'))
        self.assertEqual(site.discover(explicit='fixture')['site']['source'], 'explicit')
        self.assertEqual(self.calls.read_text(), '--root-owned --profile fixture site\n')
        self.command(hold=True)
        self.stub(record=dict(RECORD, source='environment', **{'merge.method': 'queue'}))
        self.command(hold=True)
        self.fixed.unlink()
        self.assertEqual(self.command()['site']['source'], 'environment')
        self.fixed.symlink_to('missing')
        self.command(hold=True)
        self.stub(1)
        self.command(hold=True)
        self.assertEqual(self.calls.read_text().splitlines(),
                         ['--root-owned --profile fixture site'] + ['--root-owned site'] * 5)

    def test_fleet_requires_confirmed_absence(self):
        os.environ['PATRICIA_PROFILE'] = ''
        absent = self.command()
        self.assertEqual(absent['site'], {'source': 'absent'})
        site.require_binding(absent, absent)
        self.stub(3)
        self.assertEqual(self.command(), absent)
        self.stub(record=dict(RECORD, source='absent'))
        self.command(hold=True)
        self.stub()
        self.command(hold=True)
        self.stub(3, stdout=b'noise')
        self.command(hold=True)
        self.stub(3, stderr=b'private diagnostic')
        self.command(hold=True)
        self.stub(3)
        os.environ['PATRICIA_PROFILE'] = 'missing'
        self.command(hold=True)
        self.reader.unlink()
        self.command(hold=True)
        del os.environ['PATRICIA_PROFILE']
        self.fixed.touch()
        self.command(hold=True)
        self.stub(3)
        self.command(hold=True)

    def test_lookup_and_execution_errors_hold(self):
        with patch.object(site.os, 'lstat', side_effect=PermissionError):
            self.command(hold=True)
        self.reader.symlink_to('missing')
        self.command(hold=True)
        self.reader.unlink()
        self.reader.touch()
        self.command(hold=True)
        with patch.object(site.subprocess, 'run', side_effect=subprocess.TimeoutExpired('reader', 10)):
            self.command(hold=True)
        for code in (1, 2, 4):
            self.stub(code, stderr=b'private diagnostic')
            self.command(hold=True)

    def test_reader_without_site_holds_even_on_absent_fleet(self):
        self.reader.write_text(f'#!{sys.executable} -I\nimport sys\n'
                               'if sys.argv[1:] == ["--root-owned", "site"]:\n'
                               '    print("unknown command: site", file=sys.stderr)\n'
                               '    sys.exit(2)\nsys.exit(3)\n')
        self.reader.chmod(0o700)
        self.command(hold=True)
        self.fixed.touch()
        self.command(hold=True)

    def test_malformed_and_ambiguous_reader_output_holds(self):
        self.fixed.touch()
        raw = json.dumps(RECORD).encode()
        for data in (b'', b'[]', b'null', b'\xff', raw + raw, b'{"tracker":"hidden",' + raw[1:]):
            self.stub(stdout=data)
            self.command(hold=True)
        for key in RECORD:
            self.stub(record={k: v for k, v in RECORD.items() if k != key})
            self.command(hold=True)
        for key, value in (('extra', 1), ('revision', 1), ('revision', 'B' * 64), ('revision', 'a' * 63),
                           ('source', []), ('org.allow', []), ('org.allow', 'org'), ('org.allow', [False]),
                           ('org.allow', ['org/*']), ('merge.method', 'unknown'), ('tracker', 4),
                           ('tracker', 'newline\n'), ('review.bot', None)):
            with self.subTest(field=key):
                self.stub(record={**RECORD, key: value})
                self.command(hold=True)

    def test_userinfo_in_a_service_authority_holds_but_path_and_handle_at_signs_pass(self):
        self.fixed.touch()
        for field in ('review.bot', 'tracker'):
            with self.subTest(field=field):
                for value in ('https://user@example.invalid/path', 'custom://@example.invalid',
                              '//user@example.invalid/path', '//@example.invalid',
                              'https://example.invalid/link/second://user@example.invalid'):
                    self.stub(record={**RECORD, field: value})
                    self.command(hold=True)
                for value in ('@bot', 'https://example.invalid/@bot', 'https://example.invalid'):
                    self.stub(record={**RECORD, field: value})
                    self.assertEqual(self.command()['site'][field], value)

    def test_source_disappearing_during_discovery_holds(self):
        self.fixed.touch()
        self.stub()
        with patch.object(site, 'source_kind', side_effect=['fixed', 'absent']):
            self.command(hold=True)
        self.stub(3)
        with patch.object(site, 'source_kind', side_effect=['absent', 'fixed']):
            self.command(hold=True)

    def test_replacement_at_each_boundary_reopens_dependent_checks(self):
        self.assertIn('before every publication and immediately before readiness', POLICY)
        for boundary in ('publication', 'readiness'):
            with self.subTest(boundary=boundary):
                self.fixed.touch()
                self.stub()
                bound = self.command()
                site.require_binding(bound, self.command())
                # Revision of a setting outside the four visible fields.
                self.stub(record=dict(RECORD, revision='b' * 64))
                with self.assertRaises(site.Hold):
                    site.require_binding(bound, self.command())
                self.fixed.unlink()
                os.environ['PATRICIA_PROFILE'] = 'other'
                self.stub(record=dict(RECORD, source='environment'))
                with self.assertRaises(site.Hold):
                    site.require_binding(bound, self.command())
                del os.environ['PATRICIA_PROFILE']
                self.stub(3)
                fleet = self.command()
                for old, new in ((fleet, bound), (bound, fleet)):
                    with self.assertRaises(site.Hold):
                        site.require_binding(old, new)

    def test_driver_refuses_incomplete_or_stale_customer_brief(self):
        self.assertIn('Copy the saved `site` and `site_sha256` fields verbatim into every brief.', POLICY)
        self.assertIn('Refuse dispatch if either field is missing or differs.', POLICY)
        self.assertIn('initial, verification, replacement and recovery brief', POLICY)
        self.assertIn('Helpers consume these fields as data and never run C.', POLICY)
        self.assertIn('require_binding(bound, candidate)', POLICY)
        site.require_binding(BOUND, json.loads(json.dumps(BOUND)))
        for brief in (None, {}, {'site': RECORD}, {'site_sha256': RECORD['revision']},
                      dict(BOUND, site_sha256='0' * 64), dict(BOUND, site=dict(RECORD, tracker='other'))):
            with self.assertRaises(site.Hold):
                site.require_binding(BOUND, brief)
            with self.assertRaises(site.Hold):
                site.require_binding(brief, BOUND)
        stale = dict(BOUND, site_sha256='0' * 64)
        with self.assertRaises(site.Hold):
            site.require_binding(stale, stale)


class RouteTests(unittest.TestCase):
    def test_site_contract_and_narrower_preflight(self):
        self.assertIn(f'```bash\n{admission.COMMAND}\n```', POLICY)
        self.assertIn('install/tests/fileset-customer.test.sh:234', POLICY)
        self.assertIn('install/check-customer-host.sh:96', POLICY)
        pipeline = (SHIP / 'skills/ship/references/pipeline.md').read_text()
        step = pipeline.split('## 9. Push and PR\n')[1].split('\n## ')[0]
        self.assertLess(step.index("exact owner of the brief's intended repository in `org.allow`"),
                        step.index('Require exactly one approved push URL'))
        self.assertIn("Match the dry-run's resolved push URL to the approved repository identity", step)

    def test_actual_delegation_chains_and_exact_grants(self):
        command = 'python3 -I -B "${CLAUDE_PLUGIN_ROOT}/scripts/site.py"'
        self.assertEqual(admission.COMMAND, command)
        grants = {
            'ship': None,
            'babysit': 'Read, Grep, Glob, LSP, Edit, Write, Agent, SendMessage, Bash',
            'panel': 'Read, Grep, Glob, LSP, WebFetch, WebSearch, Agent, SendMessage, Bash(git:*), Bash(gh:*)',
            'review': 'Read, Grep, Glob, LSP, Agent, SendMessage, Bash(git:*), Bash(gh:*), ReportFindings',
        }
        for skill, mode, agent, text in admission.routes():
            with self.subTest(skill=skill, mode=mode):
                fields = admission.frontmatter(text)
                self.assertEqual(fields['name'], skill)
                expected = grants[skill]
                if skill in ('review', 'panel'):
                    expected += f', Bash({command})'
                self.assertEqual(fields.get('allowed-tools'), expected)
                self.assertIn('owner-decisions.md#site-binding', text)
                if agent:
                    definition = (SHIP / 'agents' / (mode + '.md')).read_text()
                    fields = admission.frontmatter(definition)
                    self.assertEqual(fields['name'], mode)
                    for field in ('tools', 'disallowedTools', 'allowed-tools'):
                        self.assertNotIn(field, fields)
                    if mode != 'driver':
                        self.assertIn('${CLAUDE_PLUGIN_ROOT}/references/driver.md', definition)
                        definition = (SHIP / 'references/driver.md').read_text()
                    self.assertIn('ship:ship', definition)
                    self.assertIn('inline with the lane contract', definition)
                    if mode == 'driver':
                        self.assertIn('See [Run the lane](../references/driver.md#run-the-lane).', definition)
                        definition = (SHIP / 'references/driver.md').read_text()
                    lane = definition.split('## Run the lane\n', 1)[1].split('\n## ', 1)[0]
                    self.assertIn('Apply the [site binding](../skills/ship/references/owner-decisions.md#site-binding) '
                                  'through inline Ship.', lane)
                    self.assertIn('Refuse dispatch without the bound site record and digest.', lane)
                elif skill == 'ship':
                    self.assertIn('Skip discovery for help and goal printing.', text)
                elif skill == 'panel':
                    self.assertIn('Skip discovery for listing.', text)
                elif mode == 'delegated':
                    self.assertIn('Run `ship:babysit`', (SHIP / 'skills/ship/references/pipeline.md').read_text())

    def test_registered_pretooluse_defers_to_session_permissions(self):
        config = json.loads((SHIP / 'hooks/hooks.json').read_text())
        hooks = [hook for entry in config['hooks']['PreToolUse'] if re.fullmatch(entry['matcher'], 'Bash')
                 for hook in entry['hooks']]
        self.assertEqual([hook['command'] for hook in hooks], ['python3 "${CLAUDE_PLUGIN_ROOT}/hooks/ultraship.py" pre'])
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {
                'HOME': home, 'XDG_STATE_HOME': home, 'CLAUDE_PLUGIN_ROOT': str(SHIP)}, clear=True):
            hook = admission.load('ship_site_hook', SHIP / 'hooks/ultraship.py')
            for skill, mode, agent, _ in admission.routes():
                for command in admission.PROBES:
                    with self.subTest(skill=skill, mode=mode, command=command), redirect_stdout(io.StringIO()) as out:
                        hook.guarded_pre(admission.event(agent, command))
                        self.assertEqual(out.getvalue(), '')

    def rehearse(self, fault=None):
        calls = []

        def evaluate(event, *, plugin_root, session_grants, skill_grants):
            self.assertEqual(plugin_root, str(SHIP))
            command = event['tool_input']['command']
            self.assertEqual(event, admission.event(event['agent_type'], command))
            broad = 'Bash' in session_grants or 'Bash' in skill_grants
            calls.append((broad, command))
            if fault and (broad, command) == fault[:2]:
                return fault[2]
            return 'allow' if broad or f'Bash({command})' in skill_grants else 'ask'

        with redirect_stdout(io.StringIO()):
            code = admission.main(evaluate)
        self.assertCountEqual(calls, [(broad, command) for broad in [True] * 7 + [False] * 8
                                      for command in admission.PROBES])
        return code

    def test_rehearsal_permits_only_command_c_on_review_and_panel(self):
        self.assertEqual(self.rehearse(), 0)

    def test_rehearsal_fails_on_narrowed_or_widened_admission_and_unknown_decisions(self):
        for broad in (True, False):
            for command in admission.PROBES:
                mistakes = ('ask', 'deny') if broad or command == admission.COMMAND else ('allow',)
                for decision in (*mistakes, 'unknown'):
                    with self.subTest(broad=broad, command=command, decision=decision):
                        self.assertEqual(self.rehearse((broad, command, decision)), 1)

    def test_native_rehearsal_fails_closed_without_evaluator(self):
        with redirect_stderr(io.StringIO()) as err:
            self.assertNotEqual(admission.main(), 0)
        self.assertEqual(err.getvalue().strip(), 'native permission evaluator unavailable')

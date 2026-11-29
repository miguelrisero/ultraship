"""Exercise the offline CoC draft contract with synthetic files."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SHIP = Path(__file__).resolve().parents[1] / 'plugins/ship/skills/ship'
SCRIPT = SHIP / 'scripts/check-coc-decision.py'
GUIDE = SHIP / 'references/decision-recovery.md'
TITLE = '# CoC decision: PR #7 | Scope: fixture row | Correction: 2 | UTC: 2026-11-29T12:34:56Z'
SECTION = '\n\n## '


class DecisionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.draft = Path(directory.name) / 'draft.md'
        self.reference = Path(directory.name) / 'expected.json'
        self.expected = {
            'pr_url': 'https://github.com/bettergroupinc/fixture/pull/7',
            'branch': 'fix/fixture', 'writer': 'writer--sol', 'source_commit': 'a' * 40,
            'refusal': '  The `pr_url` field is missing.\r\n\n## Bindings\n```\n\t',
            'conditions': ['Keep the `test` field.  \n\tKeep its selector.', 'Keep publication blocked.'],
        }
        self.expected['correction'] = {'field': 'pr_url', 'value': self.expected['pr_url']}
        self.sections = {
            'Ruling': {'scope': 'fixture row', 'grant': 'CoC decisions (standing grant)',
                       'ordinal': 2, 'field': 'pr_url'},
            'Writer refusal': self.expected['refusal'],
            'Past decisions': [{'path': '/synthetic/absent/prior.md', 'sha256': 'b' * 64}],
            'Corrected field': {'field': 'pr_url', 'value': self.expected['pr_url']},
            'Bindings': {'repository': 'bettergroupinc/fixture', **{
                key: self.expected[key] for key in ('pr_url', 'branch', 'writer', 'source_commit')
            }},
            'Frozen proposal': {'path': '/synthetic/absent/proposal.md', 'sha256': 'c' * 64, 'head': 'd' * 40},
            'Unchanged conditions': self.expected['conditions'][:],
            'Next action': 'Verify the complete grant.',
        }

    def document(self):
        return TITLE + ''.join(
            f'{SECTION}{name}\n\n```json\n{json.dumps(value)}\n```' for name, value in self.sections.items()
        ) + '\n'

    def run_checker(self, *, draft=None, reference=None):
        if draft is not None:
            self.draft.write_text(draft, encoding='utf-8')
        if reference is not None:
            self.reference.write_text(reference, encoding='utf-8')
        return subprocess.run([sys.executable, '-I', str(SCRIPT), str(self.draft), str(self.reference)],
                              capture_output=True, text=True, timeout=5)

    def assert_refused(self, field, *, draft=None, reference=None):
        result = self.run_checker(draft=self.document() if draft is None else draft,
                                  reference=json.dumps(self.expected) if reference is None else reference)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertTrue(result.stderr.startswith(f'{field}: '), result.stderr)
        self.assertEqual(len(result.stderr.splitlines()), 1)
        for value in ('fixture', 'synthetic', str(self.draft), str(self.reference)):
            self.assertNotIn(value, result.stderr)

    def test_matching_document_preserves_text_and_accepts_inert_paths(self):
        result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')

    def test_success_reports_digest_of_exact_draft_bytes(self):
        self.sections['Next action'] = 'Verify the café fixture.'
        draft = self.document().replace(r'é', 'é')
        reference = json.dumps(self.expected)
        for content in (draft, draft.removesuffix('\n')):
            with self.subTest(final_lf=content.endswith('\n')):
                raw = content.encode('utf-8')
                self.draft.write_bytes(raw)
                result = self.run_checker(reference=reference)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, '')
                digest = hashlib.sha256(raw).hexdigest()
                self.assertEqual(result.stdout,
                                 f'preflight passed: draft_sha256={digest}; zero access or retry authority\n')

    def test_required_url_cannot_be_omitted(self):
        del self.sections['Bindings']['pr_url']
        self.assert_refused('pr_url')

    def test_binding_values_must_match_the_separate_reference(self):
        for key, value in {'branch': 'fix/elsewhere', 'writer': 'writer--sonnet',
                           'source_commit': 'e' * 40}.items():
            with self.subTest(key=key):
                self.sections['Bindings'][key] = value
                self.assert_refused(key)
                self.sections['Bindings'][key] = self.expected[key]
        self.expected['pr_url'] = 'https://github.com/bettergroupinc/fixture/pull/8'
        self.assert_refused('pr_url')

    def test_applying_writer_role_shape_and_exact_reference(self):
        self.expected['writer'] = 'writer--fixture-2'
        self.sections['Bindings']['writer'] = 'writer--fixture-2'
        result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.expected['writer'] = 'writer--fixture-3'
        self.assert_refused('writer')
        for role in ('writer--', 'writer--not a role', 'reviewer--fixture-2'):
            with self.subTest(role=role):
                self.expected['writer'] = role
                self.sections['Bindings']['writer'] = role
                self.assert_refused('writer')

    def test_condition_text_and_order_must_match(self):
        for conditions in (['Keep the `test` field.\n\tKeep its selector.', self.expected['conditions'][1]],
                           self.expected['conditions'][::-1]):
            with self.subTest(conditions=conditions):
                self.sections['Unchanged conditions'] = conditions
                self.assert_refused('conditions')

    def test_refusal_must_keep_backticks_and_newlines(self):
        for refusal in (self.expected['refusal'].replace('`', '', 1),
                        self.expected['refusal'].replace('\r\n', '\n')):
            with self.subTest(refusal=refusal):
                self.sections['Writer refusal'] = refusal
                self.assert_refused('refusal')

    def test_duplicate_keys_are_ambiguous(self):
        self.assert_refused('Bindings', draft=self.document().replace('"pr_url":', '"pr_url": "x", "pr_url":', 1))
        extra = json.dumps(self.expected).replace('"branch":', '"branch": "x", "branch":', 1)
        self.assert_refused('reference', reference=extra)

    def test_extra_missing_or_misplaced_sections_fail(self):
        original = self.document()
        end = original.index(SECTION + 'Next action')
        for case, draft in {'duplicate': original + original[end:], 'missing': original[:end],
                            'misplaced': original.replace(SECTION + 'Bindings', SECTION + 'Frozen proposal', 1)}.items():
            with self.subTest(case=case):
                self.assert_refused('draft', draft=draft)

    def test_title_repository_and_value_must_agree_with_full_url(self):
        self.assert_refused('title', draft=self.document().replace('PR #7', 'PR #17'))
        self.sections['Bindings']['repository'] = 'bettergroupinc/elsewhere'
        self.assert_refused('repository')
        self.sections['Bindings']['repository'] = 'bettergroupinc/fixture'
        self.sections['Corrected field']['value'] = 'https://github.com/bettergroupinc/elsewhere/pull/7'
        self.assert_refused('value')

    def test_ruling_names_the_only_corrected_field_and_matches_the_title(self):
        self.sections['Corrected field']['field'] = 'branch'
        self.assert_refused('field')
        self.sections['Corrected field']['field'] = 'pr_url'
        self.assert_refused('title', draft=self.document().replace('Correction: 2', 'Correction: 3'))
        self.assert_refused('title', draft=self.document().replace('Scope: fixture row', 'Scope: else'))

    def test_ambiguous_correction_labels_fail_without_echoing_input(self):
        for field in ('bindings.pr_url', 'pull_request_url', 'row_extent', 'decision.pr_url',
                      'decision..row_extent'):
            with self.subTest(field=field):
                self.sections['Ruling']['field'] = field
                self.sections['Corrected field'] = {'field': field, 'value': 'synthetic value'}
                result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, 'field: invalid correction label\n')

    def test_canonical_proposal_digest_correction_matches_its_section(self):
        field = 'proposal_sha256'
        self.sections['Ruling']['field'] = field
        self.sections['Corrected field'] = {'field': field, 'value': 'e' * 64}
        self.expected['correction'] = self.sections['Corrected field'].copy()
        self.assert_refused('value')
        digest = self.sections['Frozen proposal']['sha256']
        self.sections['Corrected field']['value'] = digest
        self.expected['correction']['value'] = digest
        result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
        self.assertEqual(result.returncode, 0, result.stderr)

    def set_custom_correction(self):
        self.sections['Ruling']['field'] = 'decision.row_extent'
        self.sections['Corrected field'] = {'field': 'decision.row_extent', 'value': 'lines 7–12'}
        self.expected['correction'] = {'field': 'decision.row_extent', 'value': 'lines 7–12'}

    def test_unverified_namespaced_label_fails(self):
        self.set_custom_correction()
        self.sections['Ruling']['field'] = 'decision.synthetic_alias'
        self.sections['Corrected field']['field'] = 'decision.synthetic_alias'
        self.assert_refused('field')

    def test_reference_cannot_authorize_reserved_namespaced_labels(self):
        self.set_custom_correction()
        for key in ('path', 'sha256', 'field', 'value', 'pr_number', 'pr_url'):
            with self.subTest(key=key):
                label = f'decision.{key}'
                self.sections['Ruling']['field'] = label
                self.sections['Corrected field']['field'] = label
                self.expected['correction']['field'] = label
                self.assert_refused('field')

    def test_changed_value_under_verified_label_fails(self):
        self.set_custom_correction()
        self.sections['Corrected field']['value'] = 'synthetic value'
        self.assert_refused('value')

    def test_matching_namespaced_decision_field_passes(self):
        self.set_custom_correction()
        result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')

    def test_reference_value_must_keep_its_type(self):
        self.sections['Ruling']['field'] = 'ordinal'
        self.sections['Corrected field'] = {'field': 'ordinal', 'value': 2}
        self.expected['correction'] = {'field': 'ordinal', 'value': 2.0}
        self.assert_refused('value')
        self.expected['correction']['value'] = 2
        result = self.run_checker(draft=self.document(), reference=json.dumps(self.expected))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_requires_one_complete_correction(self):
        del self.expected['correction']['value']
        self.assert_refused('value')
        self.expected['correction']['another'] = {'field': 'branch', 'value': 'fix/elsewhere'}
        self.expected['correction']['value'] = self.expected['pr_url']
        self.assert_refused('correction')
        del self.expected['correction']
        self.assert_refused('correction')

    def test_reference_rejects_extra_bindings_and_requires_refusal(self):
        self.expected['repository'] = 'bettergroupinc/fixture'
        self.assert_refused('reference')
        del self.expected['repository']
        del self.expected['refusal']
        self.assert_refused('refusal')

    def test_unknown_binding_and_text_outside_fences_fail(self):
        self.sections['Bindings']['url'] = 'https://github.com/bettergroupinc/another/pull/7'
        self.assert_refused('Bindings')
        del self.sections['Bindings']['url']
        self.assert_refused('Next action', draft=self.document() + 'Another instruction.\n')

    def test_noncanonical_url_and_invalid_text_fail(self):
        self.sections['Bindings']['pr_url'] += '?tab=files'
        self.assert_refused('pr_url')
        self.sections['Bindings']['pr_url'] = self.expected['pr_url']
        self.sections['Writer refusal'] = '\ud800'
        self.assert_refused('refusal')
        self.sections['Writer refusal'] = self.expected['refusal']
        self.assert_refused('reference', reference='[' * 2048 + ']' * 2048)

    def test_reads_are_bounded_and_reject_nonregular_inputs(self):
        self.assert_refused('draft', draft=' ' * (64 * 1024 + 1))
        self.assert_refused('reference', reference=' ' * (64 * 1024 + 1))
        self.draft.unlink()
        self.draft.symlink_to(self.reference)
        result = self.run_checker()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, 'draft: cannot read file\n')
        self.draft.unlink()
        os.mkfifo(self.draft)
        result = self.run_checker()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, 'draft: regular file required\n')

    def test_required_metadata_has_one_unambiguous_form(self):
        self.assert_refused('title', draft=self.document().replace('11-29T', '11-31T'))
        self.sections['Ruling']['grant'] = ''
        self.assert_refused('grant')
        self.sections['Ruling']['grant'] = 'CoC decisions (standing grant)'
        del self.sections['Frozen proposal']['head']
        self.assert_refused('head')
        self.sections['Frozen proposal']['head'] = 'd' * 40
        self.sections['Past decisions'] *= 2
        self.assert_refused('Past decisions')

    def test_documented_template_runs_and_custody_route_preserves_denial(self):
        self.assertTrue(GUIDE.is_file(), 'the recovery reference is missing')
        guide = GUIDE.read_text(encoding='utf-8')
        draft = guide.split('````markdown\n', 1)[1].split('\n````', 1)[0]
        reference = guide.split('\n````\n', 1)[1].split('\n```json\n', 1)[1].split('\n```', 1)[0]
        result = self.run_checker(draft=draft, reference=reference)
        self.assertEqual(result.returncode, 0, result.stderr)
        for rule in ('Keep the denied command unexecuted.', 'Send the record to the driver.',
                     'The driver routes the record to the hook maintainer.',
                     'Keep receipt state private.'):
            self.assertIn(rule, guide)


if __name__ == '__main__':
    unittest.main()

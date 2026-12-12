"""Static instruction contracts only; these checks do not execute agent behavior."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship'


def section(text, heading):
    marker = heading + '\n'
    if text.splitlines().count(heading) != 1:
        raise AssertionError(heading)
    return re.split(r'^#{1,6} ', text.split(marker, 1)[1], maxsplit=1, flags=re.M)[0]


class ApprovedTestAdaptationsTests(unittest.TestCase):
    def test_low_quota_driver_and_writer_use_the_lane_owned_row_route(self):
        for file in ('references/driver.md', 'references/writer.md'):
            with self.subTest(file=file):
                text = (SHIP / file).read_text()
                self.assertIn('](../agents/driver.md#lane-owned-row-route)', text)
                self.assertIn('standing grant', text)

    def test_exact_coc_adaptations_preserve_or_strengthen_the_same_guarantee(self):
        for name in (
            'plugins/ship/references/writer.md',
            'plugins/ship/agents/driver.md', 'plugins/ship/references/driver.md',
            'plugins/ship/skills/ship/SKILL.md',
        ):
            text = (ROOT / name).read_text()
            if name == 'plugins/ship/agents/driver.md':
                text = section(text, '### Adaptation routes and refusals')
            if name == 'plugins/ship/references/driver.md':
                self.assertIn('](../agents/driver.md#adaptation-routes-and-refusals)', text)
                continue
            policy = section((SHIP / 'skills/ship/SKILL.md').read_text(), '### Same-strength adaptations')
            if name != 'plugins/ship/skills/ship/SKILL.md':
                self.assertIn('Apply [Same-strength adaptations](../skills/ship/SKILL.md#same-strength-adaptations).', text)
            for phrase in (
                'The same-strength route requires exact written CoC approval citing an already applicable verified owner-authority route.',
                'Existing independent council/Chief same-guarantee routes and owner-event grants remain unchanged and independently usable.',
                'Owner provenance follows the applicable loaded route; a CoC message alone supplies zero owner consent.',
                'For the same-strength route, approval names the exact files, rows or entries, permitted fields, replacement bytes, reason, approver, approval time, and evidence identity.',
                'For the same-strength route, the CoC reviews evidence that the adaptation preserves or strengthens the same guarantee; missing or changed evidence blocks the edit.',
                'Preserve designated tests, pins, operators, and unrelated fields outside the exact approved permitted fields.',
                'Higher-priority instructions, owner provenance, effective refusals, protected holds, and tool denials remain binding; this rule overrides none of them.',
                'This rule grants zero protected reads, TOML search/parse, anchor extraction, execution, or writer publication authority.',
                'Dry-run proof and new-head CI remain under separate applicable admission.',
            ):
                with self.subTest(path=name, phrase=phrase):
                    self.assertIn(phrase, policy)
            if Path(name).name == 'writer.md':
                phrase = 'Verify the same-strength approval and evidence, then send the driver the quoted authority and exact scope before any permitted edit.'
            elif Path(name).name.startswith('driver'):
                phrase = 'Prepare the same-strength writer brief with the quoted authority, exact CoC approval, evidence identity, and permitted scope.'
            else:
                phrase = 'Drivers prepare same-strength evidence; writers verify it before any separately permitted exact edit.'
            with self.subTest(path=name, phrase=phrase):
                self.assertIn(phrase, text)

    def test_skill_cites_owner_rule(self):
        text = (ROOT / 'plugins/ship/skills/ship/SKILL.md').read_text()
        _, same_strength_heading, after_same_strength = text.partition('### Same-strength adaptations\n')
        _, general_heading, general = after_same_strength.partition('### General routes and boundaries\n')
        general = re.split(r'^ {0,3}#{1,6}(?:[ \t]+|$)|^.+\n {0,3}(?:=+|-+)[ \t]*$',
                           general, maxsplit=1, flags=re.MULTILINE)[0]
        with self.subTest(skill_contract='general_section_boundary'):
            self.assertTrue(same_strength_heading and general_heading)
        for phrase in (
            'Prepare evidence and exact scope under [Task-specific test adaptations]',
            'Apply [Loaded instructions and refusals]',
            'Preserve validation, authorization, tenant isolation, atomicity, and logging.',
        ):
            with self.subTest(skill_contract='general_scope', phrase=phrase):
                self.assertIn(phrase, general)
            with self.subTest(skill_contract='general_clause_count', phrase=phrase):
                self.assertEqual(text.count(phrase), 1)

    def test_writers_require_verified_authority_and_preserve_controls(self):
        text = (SHIP / 'references/writer.md').read_text()
        for phrase in (
            'A CoC decision never covers product, billing, security-policy, architecture, resource, host, or spend bounds;',
            'You may return a frozen source checkpoint to request a GO for a run that requires GO.',
            'Report the exact worktree, branch, base/HEAD SHAs, changed paths, file hashes, and complete diff digest.',
            'Include staged, unstaged, and relevant untracked content in the path inventory, file hashes, and complete scoped content fingerprint.',
            'A tracked Git diff alone omits untracked content.',
            'Require a new checkpoint and fresh applicable GO after any source change to a run that requires GO.',
            'List pending checks and identify every unexecuted proof.',
            'Make no final completion or pass claim in this intermediate request.',
            'Keep all applicable final test and check requirements binding.',
            'A checkpoint grants zero test execution authority; apply the execution admission rules above and the brief.',
            'An exact-path exception or register entry named in a Chief/CoC brief may use an already applicable same-guarantee authority route.',
            'Verify the owning predicate, exact path, entry, reason, and unchanged guarantees.',
            'Send the driver the quoted applicable existing authority clause and exact approved scope before applying the scoped edit.',
            'Internal reasoning alone does not satisfy this driver-visible requirement.',
            'Use an existing standing, council/Chief, or owner-event route; retain every applicable provenance and fixed-event check.',
            'Bare naming supplies zero authority.',
            'Preserve higher-priority prohibitions, effective denials, security/resource policy, and protected holds under every route.',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)


class ScopedDecisionRouteTests(unittest.TestCase):
    ship = ROOT / 'plugins/ship'
    reference = ship / 'skills/ship/references/owner-decisions.md'
    lanes = ('agents/driver.md', 'references/driver.md', 'references/writer.md')
    skill = ship / 'skills/ship/SKILL.md'

    def check_route(self, heading, clauses):
        marker = f'## {heading}\n'
        text = self.reference.read_text()
        self.assertEqual(text.count(marker), 1)
        section = text.split(marker, 1)[1].split('\n## ', 1)[0]
        for clause in clauses:
            with self.subTest(clause=clause):
                self.assertIn(clause, section)

    def test_ordinary_file_checkpoint_binds_literal_scope_and_unchanged_source(self):
        self.check_route('Future ordinary-file identity checkpoints', (
            'Require literal worktree paths and an exact permitted file allowlist; exclude protected files.',
            'Disable fsmonitor with `-c core.fsmonitor=false` on direct Git reads.',
            'Disable external diff helpers and text conversion with `--no-ext-diff --no-textconv` where applicable.',
            'Bind the revision, status, diff and hash results to one unchanged checkpoint.',
            'Invalidate an inconsistent checkpoint collection or any collection whose source changes during capture.',
        ))

    def test_scoped_owner_event_verification_preserves_all_other_input_bans(self):
        self.check_route('Scoped owner event verification', (
            'Confirm that your loaded role or skill implements this exception',
            "named lane's brief to select it and cite a CoC-frozen decision file by absolute path and SHA256",
            'Verify the digest and exact scope before any call',
            'exact lane, its repository and task or PR scope, and the owner events to verify',
            'the permitted tool for each exact Input and workspace UUID',
            'Permit only `get_input` or `get_input_events` for those exact IDs, solely to verify the named owner events',
            'supplies zero owner consent or action authority',
            "only to the named lane's brief-level ban on Input calls",
            'Keep every other Input call under the ban',
            'Preserve reviewer MCP denials, all independent hook and tool restrictions, and every effective refusal',
        ))
        for path in (self.skill, *(self.ship / name for name in self.lanes)):
            with self.subTest(path=path):
                expected = 'owner-decisions.md#scoped-owner-event-verification'
                text = path.read_text()
                if path == self.ship / 'agents/driver.md':
                    text = section(text, '### Adaptation routes and refusals')
                if path == self.ship / 'references/driver.md':
                    expected = '](../agents/driver.md#adaptation-routes-and-refusals)'
                self.assertIn(expected, text)
        for name in ('reviewer.md', 'panel-reviewer.md'):
            with self.subTest(reviewer=name):
                text = (self.ship / 'references' / name).read_text()
                self.assertNotIn('owner-decisions.md#scoped-owner-event-verification', text)
        for path in (self.ship / 'agents').glob('reviewer--*.md'):
            with self.subTest(reviewer=path.name):
                self.assertIn('tools: Read, Grep, Glob, LSP, WebFetch, WebSearch\n', path.read_text())


if __name__ == '__main__':
    unittest.main()

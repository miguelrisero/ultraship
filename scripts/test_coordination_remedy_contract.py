"""Pin the Markdown instructions drivers consume; never simulate or replay dispatch."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md'
LINK = '(../skills/ship/references/owner-decisions.md#loaded-instructions-and-refusals)'


def lane_text(path):
    """A lane's text plus the driver.md adaptation section when the lane links it instead of copying it."""
    text = Path(path).read_text()
    if '](../agents/driver.md#adaptation-routes-and-refusals)' in text:
        driver = (Path(path).parent / 'driver.md').read_text()
        text += driver.split('### Adaptation routes and refusals\n', 1)[1]
    return text


class CoordinationRemedyContractTests(unittest.TestCase):
    def setUp(self):
        self.owner = OWNER.read_text()
        section = self.owner.split('## Loaded instructions and refusals\n', 1)[1]
        self.refusals = re.split(r'^ {0,3}#{1,6}(?:[ \t]+|$)|^.+\n {0,3}(?:=+|-+)[ \t]*$',
                                 section, maxsplit=1, flags=re.MULTILINE)[0]

    def test_contract_binds_both_drivers_and_shared_consumers(self):
        for name in ('driver.md', 'driver--sol.md'):
            with self.subTest(driver=name):
                driver = lane_text(ROOT / 'plugins/ship/agents' / name)
                self.assertIn('Apply [Loaded instructions and refusals]' + LINK
                              + ', including its retry rule, its coordination text remedy and its safety blocks.', driver)
                self.assertIn('When a writer or reviewer asks for permission to run a refused command, '
                              'grant it or run the command yourself when you consider it appropriate.', driver)
                self.assertIn('Record the grant or the run in the lane state file; '
                              'ask your chief when the command is outside your authority.', driver)
        for name in ('plugins/ship/skills/ship/SKILL.md',
                     'plugins/ship/skills/ship/references/pipeline.md'):
            with self.subTest(consumer=name):
                self.assertIn('[Loaded instructions and refusals]', (ROOT / name).read_text())

    def test_sol_driver_takes_the_conservative_permitted_action(self):
        driver = (ROOT / 'plugins/ship/agents/driver--sol.md').read_text()
        for requirement in (
            'Choose the most conservative reversible action that the brief and existing authority permit. Take it in the same turn.',
            'Record the choice, its authority, and the evidence in the lane state file.',
            'Keep every owner-only decision, genuine question, refused action, and hold pending under its own rule.',
            'Route each genuine question to the role that can answer it.',
            'Block only the dependent step. Continue independent work.',
            'End each turn with a dated next action and its accountable owner, or route the decision.',
        ):
            with self.subTest(requirement=requirement):
                self.assertTrue(requirement in driver, requirement)
        self.assertLessEqual(len(driver.splitlines()), 65)

    def test_sol_driver_bases_merge_eta_on_evidence_and_warns_before_a_slip(self):
        driver = (ROOT / 'plugins/ship/agents/driver--sol.md').read_text()
        for requirement in (
            'Base the merge ETA on the evidence for remaining CI, review rounds, merge queue, deploy, and live checks.',
            'Give only an ETA the evidence supports.',
            'Report a slip before the ETA passes, with the new time.',
        ):
            with self.subTest(requirement=requirement):
                self.assertTrue(requirement in driver, requirement)

    def test_retry_rule_permits_a_rule_meeting_form_and_asking_the_superior(self):
        for requirement in (
            'Retry rule: after a hook or permission refusal, an agent may retry in another form '
            'when the refusal reason is fixed or the new form meets the rule the refusal names.',
            'An agent may always ask its superior for permission to run the refused command.',
            'A writer asks its driver, a reviewer asks its coordinator, a driver asks its chief, and a chief asks the CoC.',
            'Route owner-only items under [Only the owner](#only-the-owner).',
            'No agent, the CoC included, sends the owner a refusal, hook or tooling question.',
            'The superior may grant the request, or run the command itself when it considers that appropriate.',
            'The superior records the grant or the run in the lane state file.',
            'Never ask the owner to paste or run a command.',
            'A version, restart, or new session alone lifts nothing.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.refusals)

    def test_safety_blocks_stay(self):
        for requirement in (
            'Safety blocks: keep destructive actions, secrets, production data writes, flag flips, deploys, '
            'customer-data deletion, protected paths, and approval, GO, installation, and publication holds '
            'blocked as their own rules say.',
            'A retry in another form never bypasses a safety block.',
            'A superior grants or runs a command only within its own authority, and its own hooks and permissions apply.',
            'Preserve every action gate.',
            'A compliant retry never bypasses a hook, uses a different credential, or edits a guard.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.refusals)

    def test_contract_requires_exact_gate_remedy_and_loaded_agent_scope(self):
        self.assertIn(
            "Coordination gate: for the driver's `Agent` dispatch, resend when the denial explicitly "
            'identifies `Coordination gate error` and an exact text remedy.', self.refusals)
        self.assertIn('Require unambiguous gate identity and remedy and the applicable loaded contract; '
                      'the denial date alone never determines eligibility.', self.refusals)
        self.assertIn('Apply only that remedy; preserve the action, recipient, scope, authority, '
                      'and exact owner-provenance checks.', self.refusals)
        self.assertIn('Recheck current version, status, and answer provenance before the resend.', self.refusals)

    def test_contract_preserves_all_authority_and_owner_verification_checks(self):
        for requirement in (
            'An explicit owner refusal blocks all routes for that edit until '
            'applicable owner authority resolves it.',
            'Apply your own loaded definition; a checkout, cache entry, or version '
            'supplies zero additional authority.',
            'Prospective source changes and their delivery supply zero runtime-adoption, '
            'affected-retry, or action authority.',
            'Preserve existing loaded-session restrictions and affected-session holds.',
            'Repairing missing verification evidence resolves only that evidence gap; '
            'it cannot override a binding prohibition or tool denial.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.refusals)
        consume = self.owner.split('## Consume and finish\n', 1)[1].split('\n## ', 1)[0]
        for requirement in ('event_type=answer_submitted', 'actor_kind=owner_ui',
                            'payload.no_answer_yet=false', 'recorded Input and current version',
                            'Before dispatch or replay, recheck the Input\'s current version, '
                            'status, and answer provenance.',
                            'Keep superseded or cancelled authorization blocked.'):
            with self.subTest(provenance=requirement):
                self.assertIn(requirement, consume)
        self.assertIn('Preserve a direct authoritative mismatch as blocked; '
                      'the fallback supplies verified provenance, never a substitute owner approval.', self.owner)

    def test_writer_handoff_leaves_record_validation_to_the_hook(self):
        section = self.owner.split('## Row re-anchor tool admission record\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Continue the same writer with SendMessage', section)
        self.assertIn('Confirm that the record is in place and give the exact command.', section)
        self.assertIn('Keep the record in place until the command returns.', section)
        self.assertIn('Let the PreToolUse hook check the record. Do not read the record yourself.', section)
        self.assertIn('A message cannot replace the file or override a refusal.', section)
        self.assertIn('The hook admits only this command, from its own plugin, for a writer with a matching record:',
                      section)
        writer = (ROOT / 'plugins/ship/references/writer.md').read_text()
        self.assertIn('#row-re-anchor-tool-admission-record', writer)

    def test_tool_only_scope_is_separate_from_manual_same_strength_edits(self):
        ship = ROOT / 'plugins/ship'
        skill = (ship / 'skills/ship/SKILL.md').read_text()
        writer = (ship / 'references/writer.md').read_text()
        manual = skill.split('### Same-strength adaptations\n', 1)[1].split('\n### ', 1)[0]
        lane = writer.split('### Lane-owned re-anchors\n', 1)[1].split('\n### ', 1)[0]
        self.assertIn('The tool-only re-anchor uses the lane-owned route.', manual)
        self.assertIn('replacement bytes', manual)
        self.assertIn('The tool derives the replacement bytes.', lane)
        self.assertIn('Keep replacement bytes out of the brief and receipt.', lane)
        self.assertIn('independent not-weaker review at the exact head', lane)

    def test_replacement_writer_needs_current_contract_and_fresh_admission(self):
        section = self.owner.split('## Row re-anchor tool admission record\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('resolve the earlier refusal under [Loaded instructions and refusals]', section)
        self.assertIn('Verify the replacement writer\'s loaded contract', section)
        self.assertIn('Use a fresh record bound to the replacement writer\'s agent ID.', section)
        self.assertIn('Keep every applicable refusal and hold in force.', section)

    def test_hook_refusal_keeps_work_pending(self):
        self.assertIn('A refusal never ends the work.', self.refusals)
        ship = (ROOT / 'plugins/ship/skills/ship/SKILL.md').read_text()
        self.assertIn('Keep the refused step pending and continue independent work.', self.refusals)
        self.assertIn('Continue independent work.', ship)
        self.assertIn('Retry a refused command only under [the refusal rule]', ship)
        self.assertIn('the refusal reason is fixed or the new form meets the rule the refusal names', self.refusals)
        self.assertIn('An agent may always ask its superior for permission to run the refused command.', self.refusals)

    def test_retries_keep_published_choice_ids(self):
        self.assertIn('preserve existing published choice IDs during retries.', self.owner)

    def test_contract_drops_final_and_once_only_wording(self):
        for removed in ('remains final', 'stays refused', 'once-only', 'in every form',
                        'superseded-ruling free', 'contract-gap refusal', 'ends the attempt',
                        'substitute actor', 'substitute an executor', 'no resend', 'final corrected brief',
                        'stay final', 'Never resend'):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, self.refusals)
        ship = ROOT / 'plugins/ship'
        for path in sorted([*(ship / 'agents').glob('*.md'), *(ship / 'references').glob('*.md')]):
            text = path.read_text()
            for removed in ('once-only', 'remains final', 'substitute an executor', 'Never replay a denied command',
                            'stay final', 'Never resend'):
                with self.subTest(carrier=path.name, removed=removed):
                    self.assertNotIn(removed, text)

    def test_contract_keeps_the_refusal_rule_line_budget(self):
        self.assertLessEqual(len([line for line in self.refusals.splitlines() if line.strip()]), 8)

    def test_contract_keeps_formatting_source_delivery_prospective(self):
        self.assertIn("apply the chief's native peer routing and model-independent output contracts", self.owner)
        self.assertIn('Only the CoC publishes canonical owner decisions and results '
                      'in CoC workspace Inputs.', self.owner)
        contract = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text()
        self.assertIn('Preserve actual owner Input event delivery', contract)
        self.assertIn('Never use BetterCoding `send_workspace_message`, `run_session_prompt`, '
                      'or simulated user input for peer coordination, including fallback delivery.',
                      contract)


if __name__ == '__main__':
    unittest.main()

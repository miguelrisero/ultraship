"""Writer contract files let another process retry a denied step only when it meets the named rule."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WRITER_REFERENCE = 'plugins/ship/references/writer.md'
REFERENCE_FILE = 'plugins/ship/skills/ship/references/owner-decisions.md'
LINK = '(../skills/ship/references/owner-decisions.md#loaded-instructions-and-refusals)'
HEADING = 'Loaded instructions and refusals\n'
CHECKS_SENTENCE = 'Checks that the brief names stay permitted when the hook admits them.'
REFERENCE_SENTENCES = (
    'Retry rule: after a hook or permission refusal, an agent may retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names.',
    'A script file, another interpreter, a module flag or a wrapper command is another form; it must meet that rule too.',
    'An agent may always ask its superior for permission to run the refused command.',
    'Keep the refused step pending and continue independent work.',
    'A writer asks its driver, a reviewer asks its coordinator, a driver asks its chief, and a chief asks the CoC.',
    'The superior may grant the request, or run the command itself when it considers that appropriate.',
    'The superior records the grant or the run in the lane state file.',
    'Never ask the owner to paste or run a command.',
    'A retry in another form never bypasses a safety block.',
    CHECKS_SENTENCE,
)
def refusals_section(text):
    start = text.index(HEADING) + len(HEADING)
    end = text.find('\n#', start)
    return text[start:] if end == -1 else text[start:end]


class WriterDeniedProcessTests(unittest.TestCase):
    def check(self, names, sentences):
        for name in names:
            with self.subTest(file=name):
                section = refusals_section((ROOT / name).read_text(encoding='utf-8'))
                for sentence in sentences:
                    self.assertIn(sentence, section)

    def test_writer_reference_carries_the_retry_rule_in_the_refusals_section(self):
        self.check((WRITER_REFERENCE,), (
            'Apply the [shared scope-refusal and retry rules]' + LINK,
            'Quote the refusal and its cause to your driver.',
        ))

    def test_shared_reference_carries_the_retry_and_superior_rule(self):
        self.check((REFERENCE_FILE,), REFERENCE_SENTENCES)

    def test_read_only_agents_carry_the_inline_refusal_rule(self):
        rule = (
            'A refusal never ends the work. '
            'After a refusal, find the cause and retry in a compliant form, or ask your superior how to proceed. '
            'A writer asks its driver, a driver asks its chief, and a chief asks the CoC. '
            'The ask never blocks your other work. '
            'Only the CoC decides whether an owner-only item becomes an owner Input. '
            'With a CoC, decisions reach the owner through the CoC. In a standalone run, an owner-only item becomes a standalone Input. '
            'No agent, the CoC included, sends the owner a refusal, hook or tooling question. '
            'Product, billing, security policy and big architecture decisions still reach the owner through the CoC. '
            'The refused action keeps its gate: push, merge, protected writes, secrets, production and owner-only items '
            'still need a compliant form or the authority they lacked. '
            'A compliant retry never bypasses a hook, uses a different credential, or edits a guard.'
        )
        agents = [path for path in sorted((ROOT / 'plugins/ship/agents').glob('*.md'))
                  if not path.name.startswith(('writer--', 'driver', 'reviewer--', 'planner--', 'researcher--', 'triage--', 'verifier--'))]
        references = [ROOT / 'plugins/ship/references' / name
                      for name in ('panel-reviewer.md', 'planner.md', 'researcher.md', 'triage.md', 'verifier.md')]
        for path in agents + references:
            with self.subTest(file=path.name):
                text = path.read_text(encoding='utf-8')
                self.assertIn('Ask your coordinator for permission at any time. ' + rule, ' '.join(text.splitlines()))

    def test_standard_reviewer_follows_the_shared_contract_before_its_own_rules(self):
        references = ROOT / 'plugins/ship/references'
        standard = (references / 'reviewer.md').read_text(encoding='utf-8')
        panel = (references / 'panel-reviewer.md').read_text(encoding='utf-8')
        large_result = ('When a result is saved to a file because it is large, never read that file; '
                        'narrow the search instead.')
        intro, rows = standard.split('## Protected row admission\n')
        self.assertEqual(intro.strip(), (
            'Read and follow ${CLAUDE_PLUGIN_ROOT}/references/panel-reviewer.md in full '
            'before applying the instructions below.\n\n' + large_result
        ))
        admission, review = rows.split('## Lane-owned row review\n')
        self.assertIn('Make no further protected reads.', admission)
        self.assertIn("Read rows only under the driver's reviewer admission record.", review)
        for rule in (large_result, '## Protected row admission', '## Lane-owned row review'):
            self.assertNotIn(rule, panel)

    def test_neon_panel_uses_the_shared_reviewer_contract(self):
        neon = (ROOT / 'plugins/ship/skills/ship/references/neon-seat.md').read_text(encoding='utf-8')
        self.assertIn('the severity scale and verdict words in the [reviewer contract]'
                      '(../../../references/panel-reviewer.md)', neon)

    def test_active_lanes_apply_the_shared_refusal_rule(self):
        for name, rule in (
            ('plugins/ship/skills/ship/SKILL.md', 'Apply [Loaded instructions and refusals]'),
            ('plugins/chief/skills/run/SKILL.md', "Apply Ship's `Loaded instructions and refusals`"),
            ('plugins/ship/agents/driver.md', 'Apply [Loaded instructions and refusals]'),
            ('plugins/ship/references/driver.md', '](../agents/driver.md#adaptation-routes-and-refusals)'),
            (WRITER_REFERENCE, 'apply the owner-decisions [retry rule]'),
        ):
            with self.subTest(file=name):
                text = (ROOT / name).read_text(encoding='utf-8')
                self.assertIn(rule, text)
                self.assertIn('Continue independent work.', text)

        shared = refusals_section((ROOT / REFERENCE_FILE).read_text(encoding='utf-8'))
        for rule in (
            'Keep the refused step pending and continue independent work.',
            'Preserve every action gate.',
            'A compliant retry never bypasses a hook, uses a different credential, or edits a guard.',
            'No agent, the CoC included, sends the owner a refusal, hook or tooling question.',
        ):
            self.assertIn(rule, shared)

    def test_scope_refusal_rule_limits_refusal_resolution(self):
        eligible = "or an earlier writer's refusal on the same lane, PR and edit."
        cause = 'The sole stated cause must be that a CoC decision asks for an action the writer contract forbids.'
        resolution = (
            'Only a new CoC decision with a new SHA256 can resolve that refusal for that cause.',
            'Require the new decision to quote the refusal verbatim.',
            'Require it to name the earlier decision by path and SHA256.',
            "Require it to name the same lane, PR and edit for an earlier writer's refusal.",
            'Require it to remove the cause so that every action it grants fits the writer contract.',
            'The new decision grants nothing the writer contract forbids, '
            'and widens no read scope or other guard.',
            'Each action it grants still needs its own route and the authority that route names; '
            'this rule grants no authority.',
            'Never run an action that the writer contract forbids.',
            'Verify the new decision in full before the next attempt.',
            'Compare each action it grants with the writer contract and its route before the next attempt.',
            'Keep the refusal pending when that comparison is inconclusive or finds an action the writer contract forbids.',
            'Follow every other route requirement.',
            'This rule lifts no hook, permission, tool or owner refusal, and no security, secret or production gate.',
            'It lifts no refusal of a push or a merge, and an explicit owner refusal still needs applicable owner authority.',
        )
        reference = ' '.join((
            f"Scope-refusal rule: it applies only to an agent's own refusal {eligible}",
            cause,
            'Quote the refusal and its cause to your superior, who relays them up the superior chain to the CoC.',
            *resolution,
        ))
        self.check((REFERENCE_FILE,), (f'\n{reference}\n',))

    def test_missing_prerequisite_rule_permits_only_a_verified_same_writer_retry(self):
        rule = ' '.join((
            "Missing-prerequisite scope-refusal rule: this rule applies only to the writer's own refusal.",
            'The sole stated cause must be one missing prerequisite on an already-approved route.',
            'Follow the separate rules for hook, permission and tool denials.',
            'The same writer may proceed only after verifying a new decision in full.',
            'Require the new decision to quote the refusal verbatim.',
            'Require it to supply that exact prerequisite for the same lane, PR and edit.',
            "Verify the decision's identity and provenance through the existing route's trusted delivery.",
            "Verify the decision maker's authority under that route.",
            "A file's own hash or a peer's claim supplies zero authority.",
            'Verify that the route still authorizes the writer for the edit.',
            'Check the prerequisite itself against that route.',
            'Match the decision and the prerequisite to the approved lane, PR and edit.',
            'Bind the new decision to any earlier decision the refusal cites or the route requires.',
            "Verify the earlier decision's path and SHA256 if a file identifies that decision.",
            'Keep the refusal pending if the decision or evidence is missing, stale, inconclusive, '
            'mismatched or outside the approved scope.',
            'Keep all writer prohibitions, owner denials, holds and other action gates in force.',
            'This rule grants zero new authority.',
        ))
        self.check((REFERENCE_FILE,), (f'\n{rule}\n',))

    def test_retired_refusal_wording_does_not_return(self):
        for name in (WRITER_REFERENCE, REFERENCE_FILE):
            text = (ROOT / name).read_text(encoding='utf-8')
            for phrase in ('superseded-ruling free', 'attempt record', 'contract-gap refusal',
                           'Never run the refused action under either decision.'):
                with self.subTest(file=name, phrase=phrase):
                    self.assertNotIn(phrase, text)


if __name__ == '__main__':
    unittest.main()

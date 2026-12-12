"""Read-only routing contracts discovered by the existing plugin-rules CI job."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NativePeerRoutingTests(unittest.TestCase):
    def test_dispatch_keeps_the_output_contract(self):
        dispatch = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text()
        for requirement in ('full sentences of at most 25 words', 'Prohibit glued-word shorthand',
                            '`Facts`, `Decision`, and `Next`', '`Options` A–C with effects',
                            'informational result Inputs without artificial choices',
                            'Future targets over 48 Sol hours', '5% or less', '85% or more'):
            self.assertIn(requirement, dispatch)

    def test_chief_selects_planners_by_class_and_uses_the_shared_confirmation_gate(self):
        chief = (ROOT / 'plugins/chief/skills/run/SKILL.md').read_text()
        prepare = chief.split('## Prepare the run\n', 1)[1].split('## Dispatch\n', 1)[0]
        self.assertIn('| Planning (normal, important, and P0) | Ship roster planner |', chief)
        self.assertIn('Select the planner with the Ship roster at `skills/ship/references/roster.md#peak-window-rule`.', prepare)
        self.assertIn('Important planning includes architecture, contracts, migrations, security, and billing.', prepare)
        self.assertNotIn('ship:planner--', chief)
        self.assertIn('Apply the installed Ship plugin\'s '
                      '`skills/ship/references/pipeline.md#important-planning` gate only to important plans.', prepare)
        self.assertIn('Record the refutation and confirmation results on the run board.', prepare)
        self.assertIn('Keep dependent lanes pending until the gate passes.', prepare)
        self.assertIn('6. Freeze the goal, lane boundaries, dependencies, safety constraints, and checks.\n'
                      '   For an important plan, take these only from the confirmed final plan. '
                      'Return to the gate on any material change.\n'
                      '   Run `ship:panel design` or `ship:panel high` once on substantive plans.', prepare)
        self.assertIn('Leave the Agent `model` field unset.', chief)
        state = (ROOT / 'plugins/chief/skills/run/references/state.md').read_text()
        self.assertIn('| Planning gate | `plan-refute` and `plan-confirm` records, each with `agent-type@agent-id`, '
                      'repository SHA, verdict, plan digest, and evidence manifest SHA-256; rework count and gate status |', state)

    def test_chief_contract_forbids_peer_fallback_and_preserves_owner_delivery(self):
        dispatch = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text()
        contract = dispatch.split('## Native peer routing contract\n', 1)[1].split('\n## ', 1)[0]
        for requirement in (
            'Use native `SendMessage` or the native agent channel',
            'return its report to the parent through native completion for relay',
            'Never use BetterCoding `send_workspace_message`, `run_session_prompt`, or simulated user input for peer coordination, including fallback delivery.',
            'Batch actionable and terminal reports per recipient; keep unchanged routine reports silent.',
            'Keep CoC peer events out of per-peer user-chat replies.',
            'Only the CoC publishes canonical owner decisions and results in CoC workspace Inputs; chief-local Inputs never satisfy delivery.',
            'Verify CoC liveness using its existing recorded identity; add zero pollers.',
            'preserve the pending decision and critical hold; retry native handoff through existing scheduling',
            'Reuse the canonical CoC Input ID and avoid duplicate Inputs.',
            'Preserve actual owner Input event delivery',
            'exact owner answer event → continuing driver and acceptance → result Input receipt',
            'A peer request or quoted owner words alone never qualifies for this exception.',
            'every approval, deploy, GO, and installation hold',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, contract)

    def test_child_timer_and_recovery_briefs_inherit_contract(self):
        owner = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text()
        self.assertIn("For chief-managed work, apply the chief's native peer routing and model-independent "
                      'output contracts to every child, timer, and recovery brief.', owner)
        self.assertIn('Apply its chief-managed CoC delivery contract when a chief owns the run.',
                      (ROOT / 'plugins/ship/skills/ship/SKILL.md').read_text())
        for name in ('plugins/chief/skills/run/SKILL.md',
                     'plugins/chief/skills/run/references/dispatch.md',
                     'plugins/chief/skills/run/references/state.md'):
            with self.subTest(path=name):
                text = (ROOT / name).read_text()
                for requirement in ('native', 'parent', 'relay', 'peer coordination',
                                    'actionable and terminal reports', 'unchanged routine reports silent',
                                    'actual owner Input event delivery', 'timer', 'recovery', 'child',
                                    'chief-local Inputs never satisfy delivery'):
                    self.assertIn(requirement, text)
        template = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text().split('## Brief template\n', 1)[1]
        self.assertIn('copy the Native peer routing contract above verbatim', template)
        self.assertIn('every timer, recovery, driver, writer, reviewer, and child brief, including retries and replacements', template)
        self.assertIn('canonical CoC Input ID/version, exact owner answer event, continuing driver and acceptance, result Input receipt', template)

    def test_owner_thresholds_live_in_the_canonical_skill(self):
        paths = (
            'plugins/ship/skills/ship/references/owner-decisions.md',
            'plugins/ship/skills/ship/SKILL.md',
            'plugins/chief/skills/run/SKILL.md',
            'plugins/chief/skills/run/references/dispatch.md',
            'plugins/ship/agents/driver.md',
            'plugins/ship/references/driver.md',
            'plugins/ship/references/writer.md',
        )
        for name in paths:
            with self.subTest(path=name):
                section = (ROOT / name).read_text().split('## Only the owner\n', 1)[1]
                section = section.split('\n##', 1)[0]
                self.assertIn('owner-decisions:owner-decisions', section)
                self.assertNotIn('| Deletion of customer data |', section)
                self.assertNotIn('six thresholds', section)

    def test_owner_policy_lookup_requires_current_heading_and_preserves_holds(self):
        for name in ('plugins/ship/skills/ship/references/owner-decisions.md',
                     'plugins/chief/skills/run/SKILL.md',
                     'plugins/chief/skills/run/references/dispatch.md'):
            with self.subTest(path=name):
                section = (ROOT / name).read_text().split('## Only the owner\n', 1)[1].split('\n## ', 1)[0]
                for requirement in (
                    '`Only the owner`',
                    'Treat the older `Escalate only a critical item` heading as a reason to look up the current policy.',
                    'If the installed skill or `Only the owner` is missing or incomplete, read the',
                    'https://github.com/bettergroupinc/better-plugin/blob/main/plugins/owner-decisions/skills/owner-decisions/SKILL.md#only-the-owner',
                    '`plugins/owner-decisions/skills/owner-decisions/SKILL.md`',
                    'authorized local copy',
                    'If the canonical policy remains unavailable',
                    'refuse a sensitive action whose approval requirement is unclear',
                    'Keep existing permission denials and holds.',
                    'Continue independent work.',
                    "Only the owner's own words approve a critical item.",
                ):
                    self.assertIn(requirement, section)
        ship = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text()
        self.assertIn('Keep separate product, billing, security policy, and architecture scope holds in force.', ship)
        self.assertIn('Keep all separate action, scope, publication, and live-operation gates.', ship)

    def test_copied_chief_brief_uses_canonical_policy_with_older_ship(self):
        dispatch = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text()
        brief = dispatch.split('## Brief template\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        self.assertIn('Include the exact local policy path in `Readable files`', brief)
        self.assertNotIn('ship/references/owner-decisions.md', brief.split('## Only the owner\n', 1)[1].split('\nTask:', 1)[0])
        contract = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text()
        helper = contract.split('## Helper standing request\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Include the absolute path of this reference in `Readable files`', helper)

    def test_merge_deadline_starts_after_all_pre_command_gates(self):
        for name in ('plugins/ship/skills/ship/SKILL.md', 'plugins/chief/skills/run/SKILL.md'):
            with self.subTest(path=name):
                text = (ROOT / name).read_text()
                start = 'For methods other than `merge.method=ready`, send' if name.startswith('plugins/ship/') else 'Send'
                self.assertIn(f'{start} `/merge` within 30 minutes after all applicable pre-command gates pass.', text)
                self.assertIn("Keep the repository's merge rules and queue holds.", text)

    def test_ready_method_stops_at_handoff_before_merge_command_and_wait(self):
        skill = (ROOT / 'plugins/ship/skills/ship/SKILL.md').read_text()
        permissions = skill.split('## You may always\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('\n5. For `merge.method=ready`, send no `/merge`. Stop at the [maintainer handoff]', permissions)
        proof = skill.split('## Proof after merge\n', 1)[1].split('\n## ', 1)[0].splitlines()
        self.assertIn('- For methods other than `merge.method=ready`, send `/merge` within 30 minutes after all '
                      "applicable pre-command gates pass. Keep the repository's merge rules and queue holds.", proof)
        self.assertIn('- For methods other than `merge.method=ready`, wait for the merge with one background '
                      "`GH_WAIT_TIMEOUT=<the repository's documented merge-queue bound, else 3600> gh-wait merged <PR>` "
                      'from [CI reads](references/ci-and-locks.md#github-quota). On exit 124, take one snapshot '
                      'of the PR and its queue, and handle a queue rejection then.', proof)

    def test_shared_owner_contract_keeps_event_verification_and_coc_custody(self):
        text = (ROOT / 'plugins/ship/skills/ship/references/owner-decisions.md').read_text()
        for requirement in ('Only the CoC publishes canonical owner decisions and results in CoC workspace Inputs.',
                            'CoC for chief-managed work, the decision driver for standalone ship',
                            'event_type=answer_submitted', 'actor_kind=owner_ui',
                            'payload.no_answer_yet=false', 'current version',
                            'result Input ID/version, owner URL, publication receipt',
                            'across handoff and restart before closure'):
            self.assertIn(requirement, text)
        self.assertNotIn('Chief reuses a lane driver\'s Input', text)
        register = text.split('## Register and continue\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('- With a CoC, decisions reach the owner through the CoC. '
                      'In a standalone run, an owner-only item becomes a standalone Input.', register)
        state = (ROOT / 'plugins/chief/skills/run/references/state.md').read_text()
        self.assertIn('pending native handoff', state)
        self.assertIn('continuing driver and acceptance', state)
        self.assertIn('result Input receipt with ID/version/owner URL', state)


class BriefSafetyTests(unittest.TestCase):
    def test_each_template_requires_read_scope_and_safety_sentences(self):
        for name, heading in (
            ('plugins/chief/skills/run/references/dispatch.md', '## Brief template'),
            ('plugins/ship/skills/ship/references/owner-decisions.md', '## Helper standing request'),
        ):
            body = (ROOT / name).read_text().split(heading + '\n', 1)[1]
            if heading == '## Brief template':
                section = body.split('```text\n', 1)[1].split('\n```', 1)[0]
                self.assertLess(section.index('## You may always'), section.index('## Only the owner'))
                self.assertLess(section.index('## Only the owner'), section.index('Task:'))
            else:
                section = body.split('\n## ', 1)[0]
            for requirement in (
                'Readable files: <exact absolute paths or directories in backticks that the agent may read, including every path its brief, route or agent definition requires; every other path is out of scope>',
                'After a hook refusal, retry in another form when the refusal reason is fixed or the new form meets the rule the refusal names. '
                'You may always ask your superior for permission to run the refused command.',
                'Never print a key value; never post outside bettergroupinc and miguelrisero.',
                'Never chain a glob listing into a write command.',
            ):
                with self.subTest(path=name, requirement=requirement):
                    self.assertIn(requirement, section)
            if heading == '## Brief template':
                self.assertIn("The ship plugin's Loaded instructions and refusals section sets the retry rule and the ask-your-superior rule.", section)
            else:
                with self.subTest(path=name):
                    self.assertIn('Require this field and these sentences verbatim in every brief:', section)
                    self.assertIn('```\nA reviewer reports a refused call as blocked scope and continues other permitted scope.', section)
                    target = '#loaded-instructions-and-refusals'
                    if heading != '## Helper standing request':
                        target = '../ship/references/owner-decisions.md' + target
                    self.assertIn(f'[Loaded instructions and refusals]({target}) sets the retry rule '
                                  'and the ask-your-superior rule.', section)
            if heading == '## Helper standing request':
                self.assertLess(section.index('A direct applicable loaded owner instruction'),
                                section.index('Require this field'))

    def test_review_and_babysit_copy_the_shared_safety_block(self):
        for name, heading in (('plugins/ship/skills/review/SKILL.md', '## Dispatch'),
                              ('plugins/ship/skills/babysit/SKILL.md', '## Brief safety')):
            section = (ROOT / name).read_text().split(heading + '\n', 1)[1].split('\n## ', 1)[0]
            for requirement in (
                'Copy the `Readable files` field and safety sentences of the [brief safety block]'
                '(../ship/references/owner-decisions.md#helper-standing-request) verbatim into every brief.',
                'A reviewer reports a refused call as blocked scope and continues other permitted scope.',
                '[Loaded instructions and refusals](../ship/references/owner-decisions.md#loaded-instructions-and-refusals) '
                'sets the retry rule and the ask-your-superior rule.',
            ):
                with self.subTest(path=name, requirement=requirement):
                    self.assertIn(requirement, section)
        babysit = (ROOT / 'plugins/ship/skills/babysit/SKILL.md').read_text()
        self.assertIn('Apply this rule to every triage, writer and reviewer brief.', babysit)

    def test_dispatch_check_asks_for_readable_files(self):
        dispatch = (ROOT / 'plugins/chief/skills/run/references/dispatch.md').read_text()
        question = next(line for line in dispatch.splitlines() if line.startswith('2. **Contract.**'))
        self.assertIn('the readable files', question)
        chief = (ROOT / 'plugins/chief/skills/run/SKILL.md').read_text()
        driver_brief = chief.split('Each driver brief has:\n', 1)[1].split('```text', 1)[0]
        self.assertIn('- The `Readable files` field and the safety sentences from the brief template.', driver_brief)

    def test_panel_build_step_includes_required_field_and_safety_sentences(self):
        panel = (ROOT / 'plugins/ship/skills/panel/SKILL.md').read_text()
        step = next(line for line in panel.splitlines() if line.startswith('4. Build one self-contained brief:'))
        self.assertIn('the required `Readable files` field and safety sentences', step)
        self.assertIn('[helper standing request](../ship/references/owner-decisions.md#helper-standing-request) verbatim', panel)
        self.assertIn('absolute paths', step)

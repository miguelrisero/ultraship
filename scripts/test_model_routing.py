"""Ship routes use the roster and keep the required seats' model and effort pins."""
from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_plugins', ROOT / 'scripts/check-plugins.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


@contextmanager
def packaging_git_context():
    if (ROOT / '.git').exists():
        yield
        return

    scratch = ROOT / '.scratch'
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix='packaging-git-') as tmp:
        env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': tmp,
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ATTR_NOSYSTEM': '1'}
        subprocess.run(['git', 'init', '-q', '--template=', tmp], env=env, check=True)
        env.update(GIT_DIR=str(Path(tmp) / '.git'), GIT_WORK_TREE=str(ROOT))
        subprocess.run(['git', 'add', '-f', '--', 'plugins'], cwd=ROOT, env=env, check=True)
        subprocess.run(['git', '-c', 'user.name=Archive Fixture', '-c', 'user.email=archive@example.invalid',
                        'commit', '-qm', 'Archive plugin snapshot'], cwd=ROOT, env=env, check=True)
        with patch.dict(os.environ, env, clear=True):
            yield


PIPELINE_WRITER_RECORD = (
    'Keep the [commit record](#commit-record) for every writer you dispatch and every commit the lane adds.',
    'Keep one commit record on the run board for the lane. It covers every commit that the lane adds to the branch, '
    'from writers, the Neon writer and the driver. Ship and Chief read this same record.',
    "1. At each writer dispatch, record the dispatched seat, its agent ID, and its resolved model from the seat's "
    'agent definition. A continued writer keeps its entry.',
    '2. Bind each lane-added commit SHA to the resolved model of every contributor of content in that commit:',
    '   - A dispatched writer: the model of its dispatch entry.',
    '   - A [Neon writer](neon-seat.md#writer) run: `gemini-4-neon-xhigh`. '
    "Add the driver's model when the driver also changes content in that commit.",
    '   - The driver: its own resolved model for every commit in which it adds or changes content.',
    '   - A merge with conflict resolution or other original content: the model of each contributor of that content.',
    '3. Record a commit as integration-only, with no model, only with proof that it adds no content. '
    'Proof is one of these tree ID matches:',
    "   - The commit's tree ID equals the tree ID of its first parent.",
    "   - The commit merges the base branch cleanly: its tree ID equals the tree ID of a clean automatic merge of its parents.",
    '4. Bind the commit SHAs before you dispatch any review or verification of those commits.',
    'A lane-added commit with no entry, or with an entry whose attribution or proof is not verified, '
    'has a missing attribution.',
)
ROSTER_WRITER_SKIP = (
    "Resolve each seat's model from its agent definition.\n"
    'Apply the contributor rule to slice, verification, completion-gate and lane-owned protected-row reviewers '
    'and to billing and authorization verifiers.\n'
    'Use the [commit record](pipeline.md#commit-record) on the run board for the reviewed range.\n'
    'Skip each seat whose resolved model contributed to any commit in that range. Keep the chain order for the eligible seats.'
)
ROSTER_VERIFIER_HOLD = (
    'Take the billing and authorization verifier from the chain `verifier--opus`, `verifier--astra`, `verifier--sonnet`. '
    'Hold the verification when a commit that the lane added to the reviewed range has a missing attribution in the '
    'commit record, or when no eligible registered verifier remains. '
    'Resume it when the commit record attributes every such commit and an eligible registered verifier is available.'
)
LANDING_WRITER_RECORD = (
    'The rule skips a verifier whose resolved model is a contributor model that the commit record binds to a commit '
    'in the verified range.',
    "Read the commit record of the verified range from the run board. The installed ship plugin's "
    '`skills/ship/references/pipeline.md` Commit record section defines it; keep no second copy.',
    'If a commit that the lane added to the verified range has a missing attribution in the commit record, '
    'or no eligible registered verifier remains, hold verification and record its status on the run board.',
    'Resume verification when the commit record attributes every such commit and an eligible registered verifier '
    'is available.',
    'Record each substitution on the run board.',
)


def roster_rows(section):
    roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
    body = roster.split(f'## {section}\n', 1)[1].split('\n## ', 1)[0]
    lines = [line for line in body.splitlines() if line.startswith('|') and not line.startswith('|---')]
    return [[cell.strip() for cell in line.strip('|').split('|')] for line in lines[1:]]


def seat_names(cell):
    return re.findall(r'`(?:ship:)?([\w-]+--[\w-]+)`', cell)


def seat_model(seat):
    return checks.frontmatter((ROOT / 'plugins/ship/agents' / (seat + '.md')).read_text())['model']


def roster_details():
    return {agent.strip('`').removeprefix('ship:'): [model.strip('`'), effort, use, seat_names(fallback)]
            for agent, model, effort, use, fallback in roster_rows('Seat details')}


def roster_panels():
    return {re.match(r'`(\w+)`', tier).group(1): seat_names(seats) for tier, seats, _ in roster_rows('Panel seats')}


def fill_panel(tier, unavailable):
    """Apply the panels.md fallback rule: skip a fallback whose model another seat reserved or used."""
    seats, fallbacks = roster_panels()[tier], roster_details()
    taken = {seat: seat_model(seat) for seat in seats}
    filled = {}
    for seat in seats:
        if seat not in unavailable:
            filled[seat] = seat
            continue
        others = {model for other, model in taken.items() if other != seat}
        filled[seat] = next((candidate for candidate in fallbacks[seat][3]
                             if candidate not in unavailable and seat_model(candidate) not in others), None)
        taken[seat] = filled[seat] and seat_model(filled[seat])
    return filled


class ImportantPlanningContractTests(unittest.TestCase):
    ship = ROOT / 'plugins/ship'

    def setUp(self):
        pipeline = (self.ship / 'skills/ship/references/pipeline.md').read_text()
        self.plan = pipeline.split('## 2. Plan and premises\n', 1)[1].split('## 3. Slices\n', 1)[0]
        self.pipeline = pipeline
        self.gate = self.plan.partition('### Important planning\n')[2]

    def test_planner_chains_start_and_end_by_plan_class(self):
        roster = (self.ship / 'skills/ship/references/roster.md').read_text()
        row, = (line for line in roster.splitlines() if line.startswith('| Planner '))
        self.assertIn('Planner (normal, important, and P0)', row)
        self.assertIn('[Neon planner](neon-seat.md#roles)', row)
        self.assertIn('Try each seat once per attempt.', roster)
        self.assertIn('Start a rework attempt with the chain for its dispatch time.', roster)

    def test_ship_selects_the_first_planner_by_plan_class(self):
        self.assertIn('Select the planner with the [roster rule](roster.md#peak-window-rule).', self.plan)
        self.assertNotIn('ship:planner--', self.plan)
        goal = (self.ship / 'skills/ship/references/goal.md').read_text()
        self.assertIn('skills/ship/references/roster.md#peak-window-rule for seat selection and fallbacks.', goal)
        self.assertNotIn('ship:planner--', goal)

    def test_planning_gate_applies_only_to_important_plans(self):
        self.assertIn('Apply the [important planning gate](#important-planning) only to important plans.', self.plan)
        self.assertIn('Use this route only for important planning', self.gate)
        goal = (self.ship / 'skills/ship/references/goal.md').read_text()
        self.assertIn('Apply the Ship important planning gate to important plans.', goal)
        skill = (self.ship / 'skills/ship/SKILL.md').read_text()
        completion = skill.split('## Completion gate\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Require both [important planning](references/pipeline.md#important-planning) '
                      'results only for important plans, including in light mode.', completion)

    def test_driver_runs_refutation_before_fresh_confirmation_on_the_important_route(self):
        self.assertRegex(self.gate, r'(?s)Dispatch one independent \[plan refuter\].*'
                                    r'Start a fresh verification reviewer from the \[roster rule\]')
        self.assertIn('Use this route only for important planning', self.gate)
        self.assertIn('Light mode runs steps 1, 3, 5, 7, 9, 10, and 12.', self.pipeline)
        self.assertIn('Apply the [important planning gate](#important-planning) in either mode', self.pipeline)
        skill = (self.ship / 'skills/ship/SKILL.md').read_text()
        self.assertIn('references/pipeline.md#important-planning', skill)
        for seat in ('planner--astra', 'planner--sol', 'planner--opus'):
            with self.subTest(seat=seat):
                planner = (self.ship / 'agents' / (seat + '.md')).read_text()
                self.assertIn('${CLAUDE_PLUGIN_ROOT}/references/planner.md in full', planner)
                self.assertNotIn('Agent', checks.frontmatter(planner)['tools'])
        self.assertIn('#important-planning', (self.ship / 'references/planner.md').read_text())
        for seat in ('researcher--opus', 'researcher--luna', 'researcher--sonnet'):
            with self.subTest(seat=seat):
                self.assertIn('${CLAUDE_PLUGIN_ROOT}/references/researcher.md in full',
                              (self.ship / 'agents' / (seat + '.md')).read_text())
        for seat in ('reviewer--astra', 'reviewer--opus'):
            with self.subTest(seat=seat):
                reviewer = (self.ship / 'agents' / (seat + '.md')).read_text()
                self.assertEqual(checks.frontmatter(reviewer)['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')

    def test_confirmation_uses_only_frozen_evidence_and_keeps_material_conflicts_pending(self):
        for requirement in (
            'Give the refuter the draft, evidence locations, constraints, and falsifiers',
            'Skip any seat whose pinned model authored the plan or served in the other round',
            'Do not resume any earlier agent',
            'Omit earlier verdicts, review transcripts, and coordinator conclusions',
            'Keep the refute findings and the disposition record out of the confirmation brief and its readable files',
            'Confirm the exact final plan against its evidence and falsifiers',
            'Keep the plan pending if either round is missing, blocked, incomplete, or stale',
            'Keep the plan pending on any mismatch between the reviewed and frozen identities.',
            'Require a passing confirmation for the exact final plan.',
            'Keep unresolved material contradictions pending regardless of severity, even after a confirmation pass.',
            'Mark planning passed on the board only after both rounds qualify',
            'Repeat both rounds for every plan or evidence change after confirmation except the verified test-only amendment below.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.plan)

    def test_all_confirmation_routes_share_one_verdict_rule(self):
        heading = '**Passing confirmation.**'
        self.assertEqual(self.gate.count(heading), 1)
        rule = self.gate.partition(heading)[2].partition('\n\n')[0]
        for requirement in (
            'Apply this rule to normal, recovery, and test-only confirmation.',
            '[shared reviewer severity scale](../../../references/panel-reviewer.md)',
            '[code review threshold](../SKILL.md#completion-gate)',
            'Require a complete independent review of the exact frozen plan and evidence '
            'with zero P0 and zero P1 findings.',
            "Preserve the raw reviewer verdict on the run board separately from the driver's decision.",
            'A `pass` or `findings` verdict qualifies only if every reported finding is P2 or P3 '
            'and has a recorded disposition.',
            'Record each P2 and P3 finding on the run board as fixed, ticketed, or assigned to a named follow-up.',
            'Keep confirmation pending for any P0, P1, or missing disposition.',
            'If a fix changes any frozen identity, apply the review and rework rules below to the new identities.',
            'Dispatch dependent work only after both rounds qualify, all material contradictions clear, '
            'and every separate action gate passes.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, rule)

    def test_confirmation_carries_only_verified_implementation_requirements_to_exact_head_review(self):
        rule = self.gate.partition('**Passing confirmation.**')[2].partition('\n\n')[0]
        self.assertNotIn(
            "The finding must accept the plan's design and named acceptance check and identify no defect in the plan.",
            rule,
        )
        for requirement in (
            'Apply this rule to normal, recovery, and test-only confirmation. Include owner-decision resumption.',
            'An implementation-gate finding asks solely for implementation code or test results '
            'that cannot exist before implementation.',
            'The frozen final plan must already name the slice and acceptance check that will produce that evidence.',
            'A finding that calls the plan, its approach or its named check wrong or insufficient remains a plan finding '
            'at its reported severity.',
            'This applies even when the finding also asks for results.',
            'Keep missing planned tests, missing acceptance checks, and design, premise, scope or plan evidence issues '
            'as plan findings at their reported severity.',
            'Use the test-only route for missing planned test controls.',
            'Require the independent confirmer to verify each classification against the exact final plan. '
            'Use a fresh eligible seat if unavailable.',
            'The classification check reviews the same final plan SHA256 once. '
            'It is not a rework attempt, recovery, resumption, or test-only confirmation '
            'and leaves every allowance and count unchanged.',
            'The confirmer judges each finding by its substance. Before confirming an implementation-gate finding, '
            'the confirmer verifies that the finding asks solely for implementation code or test results '
            'that cannot exist before implementation and that it identifies no defect in the plan\'s design, '
            'premises, scope, plan evidence, or named check.',
            'Only confirmed implementation-gate findings become implementation requirements. '
            'Apply the thresholds below to all remaining plan findings.',
            'Record each requirement verbatim on the run board, bound to the scope and final plan SHA256.',
            'Carry it into each dependent slice brief and the completion-gate review brief.',
            'At the exact head, the independent completion-gate review quotes each recorded requirement verbatim '
            'and reports it as met or unmet.',
            'Each unmet or unreported requirement counts as a P1 finding at that head.',
            'Keep the PR unmerged until the review confirms every requirement is met.',
            "Preserve the raw reviewer verdict on the run board separately from the driver's decision.",
            'A `blocked` confirmation qualifies only if the review covered the full plan and evidence '
            'and only confirmed implementation-gate findings caused the block.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, rule)
                rule = rule.partition(requirement)[2]

    def test_owner_decision_resumes_only_ordinary_review_once_per_scope(self):
        rule = self.gate.partition('**Owner-decision resumption.**')[2].partition('\n\n')[0]
        for requirement in (
            'Resume ordinary review once per existing planning scope, even after all three allowances run out.',
            'Require a verified owner decision that resolves the sole blocking finding.',
            '[verification and replay rules](owner-decisions.md#consume-and-finish)',
            'Incorporate the verified owner decision into the resumed draft. Freeze that draft before claiming the resumption.',
            'Freeze the event ID, event hash and blocking finding. '
            'Bind them to the scope, frozen draft SHA256, repository SHA and evidence manifest SHA256.',
            "Apply the assigned driver's sole custody and handoff rules below to the claim and dispatch.",
            "Before refutation, the assigned driver claims the resumption in the scope's authoritative planning recovery record "
            'as one indivisible step:\n'
            'Verify eligibility, sole custody, all bindings and zero prior resumptions for this scope.\n'
            'Only if all checks pass, record the use with the frozen draft SHA256 and all other bindings. Otherwise hold dispatch.',
            'This use covers one ordinary refutation of that frozen draft and one confirmation of a qualifying final plan.',
            'After refutation, apply the ordinary refutation rules above to decide whether the frozen final plan '
            'qualifies for confirmation.',
            'If a later amendment requires fresh refutation, use only a route that the ordinary rework rules permit.',
            'Keep the plan pending if none applies. Preserve the used record and every ordinary limit.',
            'Never start a second owner-decision resumption or reset any count.',
            'Only if the plan qualifies, the assigned driver adds its exact final plan SHA256 once to the same used record.\n'
            'Do this under sole custody before confirmation dispatch. Preserve the draft binding.',
            'Require the confirmation brief, verdict and each dependent dispatch to match that final plan SHA256.',
            'Recheck all bindings before each dispatch, verdict acceptance and dependent work. '
            'Keep the plan and dependent work pending on any mismatch.',
            'Preserve the use across failure, handoff, session recovery and scope renaming.',
            'Leave automatic rework, planning recovery and test-only allowances unchanged.',
            'The event opens review only. Require both ordinary independent rounds to qualify before dependent work. '
            'Keep every separate action and scope gate.',
            'Exclude raw owner-event material from reviewer briefs and readable files unless it qualifies as '
            'authorized frozen plan evidence above.',
            'Keep refutation findings and dispositions out of confirmation even then.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, rule)
                rule = rule.partition(requirement)[2]

    def test_test_only_confirmation_requires_a_verified_amendment_and_a_separate_claim(self):
        rule = self.gate.partition('**Test-only confirmation.**')[2].partition('On exhaustion,')[0]
        for requirement in (
            'Allow one fresh independent confirmation per scope only when both rounds would otherwise repeat.',
            'This option remains available after exhaustion of the automatic attempt and both planning recoveries. '
            'It neither consumes nor resets those allowances.',
            'Require a qualifying refutation of the frozen baseline plan and no open material non-test finding.',
            'Match the repository SHA, evidence manifest SHA256 and every snapshot digest to that refutation.',
            'Freeze the amended plan and the full diff from that baseline before review.',
            'Have an independent reviewer check the full frozen diff against the named reviewer requests.',
            'Accept only additions of requested test controls inside the existing test section. Require coverage of every request.',
            'Preserve all existing tests, premises, falsifiers, design, scope, constraints, acceptance checks and authority.',
            'Apply the author and model exclusions above to all reviewers, including the baseline refuter. '
            'The eligible refuter may review the diff.',
            'Record the qualifying baseline refutation and passing diff review together in the planning recovery record.',
            'Bind them to the scope, baseline and amended plan SHA256s, verified diff SHA256 and named requests.',
            'Include the repository SHA and evidence manifest SHA256. '
            'Recheck all bound identities before dispatch, verdict acceptance and dependent work.',
            "Apply the assigned driver's sole custody and handoff rules below to this separate claim and dispatch.",
            'Before confirmation dispatch, the assigned driver performs one indivisible step:\n'
            '   Verify eligibility, sole custody and zero prior test-only uses in the scope\'s authoritative planning recovery record.\n'
            '   Only if all checks pass, mark the bound test-only claim as used in that same record.\n'
            '   Preserve that used entry across failure, handoff and session recovery.',
            'Follow the confirmation rules above with a fresh independent agent. '
            'Exclude the diff reviewer and the models of the refuter and diff reviewer.',
            'Give the confirmer only the frozen amended plan, permitted evidence and required brief rules.',
            'Exclude the diff, requests and all earlier review material from the brief and readable files.',
            'Count the baseline refutation only with the verified diff. Require a passing confirmation for the exact amended plan.',
            'Hold dispatch and dependent work on failure, stale evidence, uncertain custody or an unverified claim. '
            'Keep every separate action gate.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, rule)

    def test_rework_stops_after_one_additional_attempt(self):
        self.assertRegex(self.gate, r'(?s)Allow one automatic rework attempt per planning scope after the initial attempt\..*'
                                    r'Persist the automatic rework count in the run record before starting the automatic attempt\..*'
                                    r'On exhaustion, keep the plan and dependent slices pending '
                                    r'unless test-only confirmation or owner-decision resumption qualifies and passes\.')
        self.assertIn('Apply this limit to every return to planning or refutation except superior-authorized planning recovery, '
                      'owner-decision resumption and test-only confirmation below.', self.gate)
        self.assertIn("Record each amendment author's model in the run record. "
                      'Treat each as a plan author for both review rounds', self.gate)
        recovery = self.gate.partition('On exhaustion,')[2]
        self.assertNotIn('Two used recoveries exhaust planning recovery for the scope even for a new finding.', recovery)
        for requirement in (
            'Limit ordinary superior authorizations to one recovery per distinct resolved finding and two recoveries per scope.',
            'Before authorization, the superior must have the assigned driver record the finding and the frozen amended plan SHA256',
            'Describe the underlying failed condition in stable terms',
            'Cite evidence for the condition and how the frozen amendment resolves it',
            'Before authorization, compare the condition with every used recovery for the scope',
            'For Ship `1.22.24`, use the recorded blocker and resolution.\n'
            '  Apply the per-finding limit and the two-recovery limit only to ordinary superior authorizations.',
            'The same blocker counts as one finding regardless of label, reviewer, or plan digest',
            'After two used recoveries, the CoC may authorize one further recovery at a time. '
            'In a standalone run, the user authorizes it.\n'
            '  For each further recovery, the frozen amendment must answer every open finding with a recorded disposition.\n'
            '  Keep the plan pending while any finding is unanswered.\n'
            '  A finding that a later review marks unanswered remains open and keeps the plan pending '
            'until another amendment answers it.\n'
            '  Record each authorization as `ordinary` or `further` in the recovery record.\n'
            '  Record the authorization message, its sender, and its time in the recovery record.\n'
            '  The superior may authorize only one pending recovery at a time per scope.\n'
            '  The authorization covers any required refutation followed by one fresh independent confirmation.\n'
            '  Bind each authorization to the scope, amended plan SHA256, repository SHA, and evidence manifest SHA256.\n'
            '  For each further recovery, bind the authorization message, sender, and time to those same four values.\n  '
            "The scope's assigned driver alone controls the authoritative recovery record within the run record "
            'and dispatches recoveries.\n'
            '  Transfer sole custody of the record and dispatch together at handoff, without overlap.\n'
            '  Before the first dispatch, the driver claims the authorization once as an indivisible step:\n'
            '  Verify sole custody and confirm that the exact bound authorization is still '
            "the scope's sole pending authorization.\n"
            '  Verify the recorded authorization type and every binding against the exact frozen amendment.\n'
            "  Check that the type matches the scope's prior uses.\n"
            '  For an ordinary superior authorization, recheck both limits against all current uses in the recovery record.\n'
            '  For a further recovery, verify authorization from the CoC or, in a standalone run, the user.\n'
            '  For that recovery, verify that the frozen amendment answers every open finding with a recorded disposition.\n'
            '  Only if all checks pass, mark that authorization used in the same record before dispatch.\n'
            '  If any check fails or the driver cannot establish sole custody or the claim, hold dispatch and dependent work.',
            'If any bound identity changes after dispatch, keep dependent work pending. Report the blocker to the superior',
            'Keep the authorization marked as used',
            'Start a new planning scope only when the superior removes the blocked work and its dependent slices',
            "Preserve the old scope's rework count and planning recovery record",
            'Apply the normal planning gates to the narrower scope',
            'If removed work returns, use its original scope record',
            "Preserve each scope's rework count and planning recovery record across handoff and session recovery",
            'Renaming a scope resets none of the three limits',
            'The review and any retry grant zero authority for implementation or publication',
            'only after both rounds qualify. Keep dependent slices pending until then',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, recovery)

    def test_design_panel_keeps_a_frozen_plan_on_both_routes(self):
        ordinary = self.plan.split('### Important planning\n', 1)[0]
        self.assertIn('Require prior confirmation only when the important planning gate applies.\n'
                      'Run `ship:panel design` on the frozen plan before step 3 for design-heavy work.', ordinary)

    def test_outside_commit_evidence_stays_bound_until_dependent_work(self):
        for requirement in (
            'Record the source identity, exact readable snapshot path, and SHA256 of each item',
            'Use the same manifest in both rounds',
            'Include the evidence manifest SHA256 in both briefs and both review records',
            'Recompute the plan, manifest, and snapshot digests before each review dispatch and before accepting its verdict',
            'Verify the plan digest and all evidence digests before each dependent dispatch',
            'Match the recomputed digests to the confirmation record for the final plan',
            'Keep dependent work pending on missing, unreadable, or mismatched evidence',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.gate)

    def test_both_rounds_preserve_dispatch_and_action_gates(self):
        for requirement in (
            'helper standing request', 'permitted paths and exclusions', 'security review triage',
            'Leave `model` unset', '[roster](roster.md) for unavailable or ineligible seats', 'execution admission',
            'owner decisions', 'zero authority for implementation or publication',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.plan)


class ModelRoutingTests(unittest.TestCase):
    def test_peak_window_dispatch_chains(self):
        ship = ROOT / 'plugins/ship'
        roster = (ship / 'skills/ship/references/roster.md').read_text()
        rule = roster.split('## Peak-window rule\n', 1)[1].split('\n## ', 1)[0]
        header, separator, *rows = [line for line in rule.splitlines() if line.startswith('|')]
        self.assertEqual(header, '| Role | In window | Outside window | Last fallback |')
        self.assertEqual(separator, '|---|---|---|---|')
        chains = {}
        for row in rows:
            role, inside, outside, last = (cell.strip() for cell in row.strip('|').split('|'))
            self.assertNotIn(role, chains)
            chains[role] = (inside, outside, last)
            if role != 'Chief':
                for seat in set(re.findall(r'`(?:ship:)?([\w-]+)`', inside + outside + last)):
                    self.assertTrue((ship / 'agents' / f'{seat}.md').is_file(), seat)
        self.assertEqual(chains, {
            'Writer': ('`writer--astra`, `writer--opus`', '`writer--opus`, `writer--astra`',
                       '[Neon writer](neon-seat.md#writer)'),
            'Slice and verification reviewer': ('`reviewer--astra`, `reviewer--opus`',
                                                '`reviewer--opus`, `reviewer--astra`', '`reviewer--sonnet`'),
            'Deep review and simplify': ('`reviewer--astra`, `reviewer--opus`, `reviewer--sonnet`',
                                         '`reviewer--opus`, `reviewer--sonnet`', '—'),
            'Triage': ('`triage--astra`, `triage--opus`', '`triage--opus`, `triage--astra`', '`reviewer--sonnet`'),
            'Planner (normal, important, and P0)': ('`planner--astra`, `planner--opus`',
                                                  '`planner--opus`, `planner--astra`', '[Neon planner](neon-seat.md#roles)'),
            'Researcher': ('`researcher--luna`, `researcher--opus`', '`researcher--opus`, `researcher--luna`',
                           '`researcher--sonnet`'),
            'Driver': ('`ship:driver`, `driver--astra`', '`ship:driver`, `driver--astra`', '—'),
            'Chief': ('Launch with `claude-opus-5-5`', 'Launch with `claude-opus-5-5`', '—'),
            'Completion-gate review (exact pushed head before merge)': (
                '`reviewer--opus`, `reviewer--astra`, `reviewer--sonnet`',
                '`reviewer--opus`, `reviewer--astra`, `reviewer--sonnet`', '`reviewer--luna`'),
            'Lane-owned protected-row review': (
                '`reviewer--opus`, `reviewer--astra`', '`reviewer--opus`, `reviewer--astra`', '`reviewer--luna`'),
        })
        self.assertIn('Use the UTC time at dispatch. The peak window starts at 08:00Z and ends before 20:00Z.', rule)
        self.assertIn('Use `driver--astra` only when `ship:driver` is unavailable.', rule)
        self.assertIn('Use `planner--fable52`, `writer--fable52`, or `reviewer--fable52` only when the owner names Fable for that lane or brief.', rule)
        self.assertIn('Use `driver--sol`, `planner--sol`, `reviewer--sol`, `triage--sol`, or `writer--sol` '
                      'only when the owner names Sol for that lane or brief.', rule)
        self.assertIn('Start batch work (benchmarks, mutation batteries, eval cells) only from 20:00Z to before 07:00Z, '
                      'unless it blocks an owner topic due today.', rule)
        self.assertIn('Use `reviewer--astra` for the completion-gate review only when `reviewer--opus` is unavailable or ineligible.', rule)
        self.assertIn('Give every triage seat, including `reviewer--sonnet`, the '
                      '[Babysit triage contract](../../babysit/SKILL.md#one-round) with per-item dispositions.', rule)
        sonnet = (ship / 'agents/reviewer--sonnet.md').read_text()
        self.assertIn('For a triage brief, read ${CLAUDE_PLUGIN_ROOT}/references/triage.md', sonnet)
        chief_dir = ROOT / 'plugins/chief/skills/run'
        chief = (chief_dir / 'SKILL.md').read_text().split('# Chief\n\n', 1)[1]
        self.assertTrue(chief.startswith('Chiefs run on Opus. Check your session model first; if it is not claude-opus-5-5, '
                                         'do no chief work: tell your superior and ask for a relaunch on claude-opus-5-5.'))
        self.assertIn('Apply the [chief session model check](#chief) before every entry point.', chief)
        state = (chief_dir / 'references/state.md').read_text()
        self.assertIn('Apply the [chief session model check](../SKILL.md#chief) before chief work on every timer or recovery wake.', state)
        admission = (ship / 'references/writer.md').read_text().split('### Execution admission and cleanup\n', 1)[1]
        self.assertIn('Apply the batch start window in the [roster rule](../skills/ship/references/roster.md#peak-window-rule), '
                      'including to runs with a GO.', admission.split('\n### ', 1)[0])
        review = (ship / 'skills/review/SKILL.md').read_text()
        self.assertIn('Use the deep review and simplify chain in the [roster rule](../ship/references/roster.md#peak-window-rule) '
                      'for both modes.', review)

    def test_completion_gate_requires_its_own_exact_head_review(self):
        ship = ROOT / 'plugins/ship'
        skill = (ship / 'skills/ship/SKILL.md').read_text()
        gate = skill.split('### Completion-gate review\n', 1)[1].split('\n## ', 1)[0]
        for requirement in (
            'a `completion-gate` review of the exact current pushed head',
            'If that head lacks an `approve` verdict, dispatch an independent reviewer from the '
            '[completion-gate chain](references/roster.md#peak-window-rule) when a seat is available.',
            "Set the brief's review role to `completion-gate` and include the exact pushed head SHA.",
            'Record the `completion-gate` role, agent type and ID, exact head SHA, and verdict on the run board.',
            'Record `approve` or `block` as a verdict only when the reviewer covers the full scope and gives a decision on the head.',
            'After a `block`, record evidence on the run board that fixes or refutes each finding, then dispatch the review again on the same head with that evidence in the brief.',
            'Record a missing verdict, provider error, or timeout as an incomplete attempt without a verdict.',
            'Dispatch again on the same head when a seat is available after an incomplete attempt.',
            'A slice review never satisfies this gate, even at the same SHA.',
            'Require an `approve` verdict before merge.',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, gate)
        pipeline = (ship / 'skills/ship/references/pipeline.md').read_text()
        closing = pipeline.split('## 11. Closing pass\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('[completion-gate review](../SKILL.md#completion-gate-review) on the exact pushed head', closing)

    def test_writer_and_planner_use_only_admitted_fallbacks(self):
        ship = ROOT / 'plugins/ship'
        for seat in ('writer--sonnet', 'planner--sonnet'):
            with self.subTest(seat=seat):
                self.assertFalse((ship / 'agents' / (seat + '.md')).exists())
        skill_dir = ship / 'skills/ship'
        roster = (skill_dir / 'references/roster.md').read_text()
        self.assertIn('If an owner-selected Fable or Sol seat is unavailable, use the applicable chain.', roster)
        for role in ('writer', 'planner'):
            for variant in ('opus', 'astra', 'sol', 'fable52'):
                with self.subTest(role=role, variant=variant):
                    seat = f'{role}--{variant}'
                    row, = (line for line in roster.splitlines() if line.startswith(f'| `ship:{seat}` |'))
                    self.assertEqual(row.split('|')[-2].strip(), '—')
                    desc = checks.frontmatter((ship / 'agents' / (seat + '.md')).read_text())['description']
                    self.assertIn('skills/ship/references/roster.md#peak-window-rule', desc)
        # A 1-hour write costs 2x against 1.25x: it pays only where resume rewrites pass about 40% of a seat's writes.
        for name in ('driver', 'writer--fable52'):
            self.assertRegex((ship / 'agents' / (name + '.md')).read_text(), r'(?m)^experimental:\n  cacheTtl: 1h$')
        self.assertNotIn('cacheTtl', (ship / 'agents' / 'writer--opus.md').read_text())
        for name in ('planner--opus', 'writer--opus', 'triage--opus'):
            opus = checks.frontmatter((ship / 'agents' / (name + '.md')).read_text())
            self.assertEqual((opus['model'], opus['effort']), ('claude-opus-5-5', 'xhigh'))
        self.assertIn('An Astra or Sol seat that sends no message and starts no tool call for 10 minutes, '
                      'with no tool call still running, is unavailable: '
                      'stop it and dispatch the next entry in its chain.', roster)
        base_fields = checks.frontmatter((ship / 'agents/writer--opus.md').read_text())
        own = {'name', 'description', 'model', 'effort'}
        for seat in ('writer--astra', 'writer--sol'):
            with self.subTest(seat=seat):
                path = ship / 'agents' / (seat + '.md')
                writer = path.read_text()
                fields = checks.frontmatter(writer)
                self.assertEqual(fields['name'], seat)
                self.assertEqual(checks.inspect_text(writer, path), [])
                self.assertEqual({k: v for k, v in fields.items() if k not in own},
                                 {k: v for k, v in base_fields.items() if k not in own})
        hold = 'If all admitted writer or planner seats are unavailable, retain the task as pending and report the missing seat.'
        self.assertIn(hold, roster)
        self.assertIn('[roster rule](references/roster.md#peak-window-rule)', (skill_dir / 'SKILL.md').read_text())
        route = (skill_dir / 'references/neon-seat.md').read_text().split('## Writer\n', 1)[1].split('\n## ', 1)[0]
        self.assertEqual(route.split('```bash\n', 1)[1].split('\n', 1)[0].strip(),
                         'AGY_SEAT_WRITE=1 AGY_SEAT_TIMEOUT=1800 bash <wrapper> <workspace-root> <worktree-root> '
                         'gemini-4-neon-xhigh "$(cat <brief-file>)" <slice-path>...')
        self.assertIn('Never add `--dangerously-skip-permissions`, `--add-dir`, a `--settings` permission rule or a saved allow rule.', route)
        self.assertIn('to a writer from the [roster rule](../ship/references/roster.md#peak-window-rule).',
                      (ship / 'skills/babysit/SKILL.md').read_text())

    def test_astra_and_luna_reviewer_names_pin_their_declared_models(self):
        for seat, model, effort in (('reviewer--astra', 'gpt-6.3-astra', 'high'),
                                    ('verifier--astra', 'gpt-6.3-astra', 'high'),
                                    ('reviewer--luna', 'gpt-6-luna', 'medium')):
            with self.subTest(seat=seat):
                path = ROOT / 'plugins/ship/agents' / (seat + '.md')
                fields = checks.frontmatter(path.read_text())
                self.assertEqual(fields['name'], seat)
                self.assertEqual((fields['model'], fields['effort']), (model, effort))
                self.assertEqual(checks.inspect_text(path.read_text(), path), [])

    def test_astra_seats_pin_astra_at_high_and_keep_their_sol_counterparts(self):
        agents = ROOT / 'plugins/ship/agents'
        for seat in ('driver--astra', 'planner--astra', 'reviewer--astra', 'triage--astra',
                     'verifier--astra', 'writer--astra'):
            with self.subTest(seat=seat):
                path = agents / (seat + '.md')
                fields = checks.frontmatter(path.read_text())
                self.assertEqual((fields['name'], fields['model'], fields['effort']), (seat, 'gpt-6.3-astra', 'high'))
                self.assertEqual(checks.inspect_text(path.read_text(), path), [])
        own = {'name', 'description', 'model', 'effort'}
        for role in ('driver', 'planner', 'reviewer', 'triage', 'writer'):
            with self.subTest(counterpart=role):
                astra, sol = ((agents / f'{role}--{variant}.md').read_text() for variant in ('astra', 'sol'))
                self.assertEqual({k: v for k, v in checks.frontmatter(astra).items() if k not in own},
                                 {k: v for k, v in checks.frontmatter(sol).items() if k not in own})
                self.assertEqual(astra.split('\n---\n', 1)[1], sol.split('\n---\n', 1)[1])
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        details = roster.split('## Seat details\n', 1)[1].split('\n## ', 1)[0]
        rows = {line.split('|')[1].strip(): [cell.strip() for cell in line.split('|')[2:-1]]
                for line in details.splitlines() if line.startswith('| `ship:')}
        for seat in ('driver', 'planner', 'reviewer', 'triage', 'verifier', 'writer'):
            name = f'`ship:{seat}--astra`'
            with self.subTest(row=name):
                self.assertEqual(rows[name][:2], ['`gpt-6.3-astra`', 'high'])
                self.assertNotIn('--astra', rows[name][3])
        for seat in ('driver', 'planner', 'reviewer', 'triage', 'writer'):
            name = f'`ship:{seat}--sol`'
            with self.subTest(row=name):
                self.assertEqual(rows[name][:2], ['`gpt-6.2-sol`', 'xhigh'])
                self.assertTrue(rows[name][2].endswith('when the owner names Sol'))
        self.assertEqual(rows['`ship:reviewer--astra`'][3], '`reviewer--sonnet`')
        self.assertIn('Apply its fallback chain from the table if the seat is unavailable or the '
                      '[important planning](pipeline.md#important-planning) seat rules skip it, '
                      'for example when `planner--astra` wrote the plan.', roster)

    def test_required_seats_keep_read_only_tools_effort_and_fallbacks(self):
        agents = ROOT / 'plugins/ship/agents'
        read_only = 'Read, Grep, Glob, LSP, WebFetch, WebSearch'
        for seat in ('reviewer--opus-panel', 'verifier--opus'):
            with self.subTest(seat=seat):
                path = agents / (seat + '.md')
                self.assertTrue(path.is_file(), seat)
                fields = checks.frontmatter(path.read_text())
                self.assertEqual(fields['name'], seat)
                self.assertEqual(fields['model'], 'claude-opus-5-5')
                self.assertEqual(fields['effort'], 'xhigh')
                self.assertEqual(checks.inspect_text(path.read_text(), path), [])
                self.assertEqual(fields['tools'], read_only)
        for seat in ('reviewer--fable', 'verifier--fable'):
            self.assertFalse((agents / (seat + '.md')).exists(), seat)
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        for seat, use, fallback in (
            ('reviewer--opus-panel', 'Design and final panels (required seat)', '`reviewer--astra`'),
            ('verifier--opus', 'Billing and authorization', '`verifier--astra`, then `verifier--sonnet`'),
        ):
            self.assertIn(f'| `ship:{seat}` | `claude-opus-5-5` | xhigh | {use} | {fallback} |', roster)
        self.assertIn('| `ship:reviewer--opus` | `claude-opus-5-5` | xhigh | Review, including the completion gate; '
                      'light and high panels | `reviewer--astra`, then `reviewer--sonnet` |', roster)
        self.assertIn('| `ship:triage--opus` | `claude-opus-5-5` | xhigh | Babysit triage | — |', roster)
        self.assertIn('Use `reviewer--astra` for plan refutation.', roster)
        for seat, trigger in (
            ('reviewer--opus', 'Completion-gate review of the exact pushed head; slice and verification review outside 08:00-20:00Z.'),
            ('reviewer--astra', 'Slice and verification review inside 08:00-20:00Z; completion-gate review only when reviewer--opus is unavailable or ineligible;'),
            ('reviewer--sol', 'Opt-in Sol reviewer, used only when the owner names Sol for the lane or brief.'),
        ):
            with self.subTest(seat=seat):
                path = agents / f'{seat}.md'
                text = path.read_text()
                self.assertTrue(checks.frontmatter(text)['description'].startswith(trigger))
                self.assertEqual(checks.inspect_text(text, path), [])
        for role, peak in (('writer', 'astra'), ('planner', 'astra'), ('triage', 'astra'), ('researcher', 'luna')):
            for variant, window in ((peak, 'inside'), ('opus', 'outside')):
                with self.subTest(role=role, variant=variant):
                    path = agents / f'{role}--{variant}.md'
                    self.assertIn(f'{window} 08:00-20:00Z', checks.frontmatter(path.read_text())['description'])
        for role, variants in (('reviewer', ('astra', 'sol', 'opus', 'sonnet', 'fable52', 'luna')),
                               ('triage', ('astra', 'sol', 'opus')),
                               ('researcher', ('luna', 'opus', 'sonnet')),
                               ('driver', ('astra', 'sol'))):
            for variant in variants:
                with self.subTest(role=role, variant=variant):
                    path = agents / f'{role}--{variant}.md'
                    self.assertIn('skills/ship/references/roster.md#peak-window-rule',
                                  checks.frontmatter(path.read_text())['description'])
        for fallback, primary in (('reviewer--astra', 'reviewer--opus-panel'),
                                  ('verifier--astra', 'verifier--opus'),
                                  ('verifier--sonnet', 'verifier--opus'),
                                  ('verifier--sonnet', 'verifier--astra')):
            fields = checks.frontmatter((agents / (fallback + '.md')).read_text())
            self.assertIn(f'ship:{primary}', fields['description'])
        for path in (ROOT / 'plugins/ship/agents').glob('*.md'):
            if path.stem.endswith('--fable52'):
                continue
            self.assertNotIn('claude-fable-', checks.frontmatter(path.read_text()).get('model', ''))
        for seat in ('driver--sol', 'planner--sol', 'reviewer--sol', 'triage--sol', 'writer--sol'):
            with self.subTest(seat=seat):
                path = ROOT / 'plugins/ship/agents' / (seat + '.md')
                sol = checks.frontmatter(path.read_text())
                self.assertEqual((sol['model'], sol['effort']), ('gpt-6.2-sol', 'xhigh'))
                self.assertEqual(checks.inspect_text(path.read_text(), path), [])
        driver = checks.frontmatter((ROOT / 'plugins/ship/agents/driver.md').read_text())
        self.assertEqual((driver['model'], driver['effort']), ('claude-opus-5-5', 'xhigh'))
        for path in (ROOT / 'plugins/ship/agents').glob('*.md'):
            self.assertNotEqual(checks.frontmatter(path.read_text()).get('model', 'inherit'), 'inherit', path.name)
        with packaging_git_context():
            self.assertEqual(checks.check('HEAD'), [])

    def test_panel_routes_keep_three_seats_and_count_astra_once_on_fallback(self):
        panel_dir = ROOT / 'plugins/ship/skills/panel'
        panels = (panel_dir / 'references/panels.md').read_text()
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        panel_seats = roster.split('## Panel seats\n', 1)[1].split('\n## ', 1)[0]
        for tier, seats in (
            ('light', ('reviewer--luna', 'reviewer--astra', 'reviewer--opus')),
            ('design', ('reviewer--astra', 'reviewer--opus-panel', 'reviewer--luna')),
            ('high', ('reviewer--opus', 'reviewer--astra', 'reviewer--luna')),
            ('final', ('reviewer--astra', 'reviewer--opus-panel', 'reviewer--luna')),
        ):
            label = f'`{tier}`' + (' (default)' if tier == 'high' else '')
            routes = ', '.join(f'`{seat}`' for seat in seats)
            self.assertIn(f'| {label} | {routes} |', panel_seats)
        self.assertIn('[panel seats](../../ship/references/roster.md#panel-seats)', panels)
        self.assertIn('`reviewer--astra` |', next(line for line in roster.splitlines()
                                                 if line.startswith('| `ship:reviewer--opus-panel` |')))
        self.assertIn('Skip a fallback whose resolved model is already reserved for or used by another seat of the same panel, '
                      'and try the next eligible entry in its chain.', panels)
        self.assertNotIn('counts one Astra seat', panels)
        self.assertIn('Anthropic (`opus`, `opus-panel`, `sonnet`, `fable52`)', panels)
        skill = (panel_dir / 'SKILL.md').read_text()
        self.assertIn('[verdict and report rules](references/synthesis.md)', skill)
        synthesis = (panel_dir / 'references/synthesis.md').read_text()
        self.assertIn('Count one vote per model family.', synthesis)
        self.assertIn('Use the majority seat verdict, with the more cautious verdict for a tie.', synthesis)
        self.assertIn('A missing required seat makes the verdict `provisional`.', synthesis)

    def test_panel_fallbacks_skip_reserved_models_and_keep_the_required_seat_rule(self):
        panels_md = (ROOT / 'plugins/ship/skills/panel/references/panels.md').read_text()
        for sentence in (
            "Resolve each seat's model from its agent definition.",
            'Skip a fallback whose resolved model is already reserved for or used by another seat of the same panel, '
            'and try the next eligible entry in its chain.',
            'A seat whose eligible chain runs out stays missing. '
            'When the required seat of `design` or `final` stays missing, the panel is incomplete.',
        ):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, panels_md)
        panels, details = roster_panels(), roster_details()
        self.assertEqual(set(panels), {'light', 'design', 'high', 'final'})
        for tier, seats in panels.items():
            with self.subTest(tier=tier):
                self.assertEqual(sorted(seat_model(seat) for seat in seats),
                                 sorted(('gpt-6.3-astra', 'claude-opus-5-5', 'gpt-6-luna')))
        self.assertEqual(details['reviewer--astra'][:2], ['gpt-6.3-astra', 'high'])
        self.assertEqual(details['reviewer--luna'][:2], ['gpt-6-luna', 'medium'])
        self.assertEqual([seat for seat, row in details.items() if '(required seat)' in row[2]], ['reviewer--opus-panel'])
        for tier in ('light', 'high'):
            with self.subTest(collision=tier):
                self.assertEqual(details['reviewer--opus'][3], ['reviewer--astra', 'reviewer--sonnet'])
                self.assertIn('reviewer--astra', panels[tier])
                self.assertEqual(fill_panel(tier, {'reviewer--opus'})['reviewer--opus'], 'reviewer--sonnet')
        for tier in ('design', 'final'):
            with self.subTest(required=tier):
                self.assertIn('reviewer--opus-panel', panels[tier])
                self.assertEqual(details['reviewer--opus-panel'][3], ['reviewer--astra'])
                self.assertIsNone(fill_panel(tier, {'reviewer--opus-panel'})['reviewer--opus-panel'])
        for tier in panels:
            for seat in ('reviewer--astra', 'reviewer--luna'):
                with self.subTest(tier=tier, unavailable=seat):
                    self.assertEqual(fill_panel(tier, {seat})[seat], 'reviewer--sonnet')
        light = fill_panel('light', {'reviewer--luna', 'reviewer--opus'})
        self.assertEqual((light['reviewer--luna'], light['reviewer--opus']), ('reviewer--sonnet', None))

    def test_important_planning_keeps_astra_opus_and_sonnet_distinct_in_both_windows(self):
        pipeline = (ROOT / 'plugins/ship/skills/ship/references/pipeline.md').read_text()
        self.assertIn('Use the [roster](roster.md) for unavailable or ineligible seats and record substitutions.', pipeline)
        self.assertIn('Skip any seat whose pinned model authored the plan or served in the other round.', pipeline)
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        self.assertIn('Use `reviewer--astra` for plan refutation.', roster)
        chains, details = {row[0]: row for row in roster_rows('Peak-window rule')}, roster_details()
        planners, reviewers = chains['Planner (normal, important, and P0)'], chains['Slice and verification reviewer']
        self.assertFalse([seat for cell in planners[1:] for seat in seat_names(cell) if seat_model(seat) == 'gpt-6-luna'])
        refuters = ['reviewer--astra', *details['reviewer--astra'][3]]
        for column, window, expected in ((1, 'inside', ('planner--astra', 'reviewer--sonnet', 'reviewer--opus')),
                                         (2, 'outside', ('planner--opus', 'reviewer--astra', 'reviewer--sonnet'))):
            with self.subTest(window=window):
                planner = seat_names(planners[column])[0]
                author = seat_model(planner)
                refuter = next(seat for seat in refuters if seat_model(seat) != author)
                confirmer = next(seat for seat in seat_names(reviewers[column]) + seat_names(reviewers[3])
                                 if seat_model(seat) not in {author, seat_model(refuter)})
                self.assertEqual((planner, refuter, confirmer), expected)
                self.assertEqual({seat_model(seat) for seat in expected},
                                 {'gpt-6.3-astra', 'claude-opus-5-5', 'claude-sonnet-5-5'})

    def test_important_planning_falls_back_to_luna_when_a_primary_model_is_unavailable(self):
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        self.assertIn('Use `reviewer--luna` as the last fallback for both [important planning](pipeline.md#important-planning) '
                      'rounds, after the refutation chain and after the verification reviewer chain.', roster)
        luna = checks.frontmatter((ROOT / 'plugins/ship/agents/reviewer--luna.md').read_text())
        self.assertEqual((luna['model'], luna['effort'], luna['tools']),
                         ('gpt-6-luna', 'medium', 'Read, Grep, Glob, LSP, WebFetch, WebSearch'))
        chains, details = {row[0]: row for row in roster_rows('Peak-window rule')}, roster_details()
        planners, reviewers = chains['Planner (normal, important, and P0)'], chains['Slice and verification reviewer']
        refuters = ['reviewer--astra', *details['reviewer--astra'][3], 'reviewer--luna']
        astra, opus, sonnet = 'gpt-6.3-astra', 'claude-opus-5-5', 'claude-sonnet-5-5'

        def first(seats, down, excluded=()):
            return next(seat for seat in seats if seat_model(seat) != down and seat_model(seat) not in excluded)

        for window, column, down, expected in (
            ('inside', 1, None, ('planner--astra', 'reviewer--sonnet', 'reviewer--opus')),
            ('inside', 1, astra, ('planner--opus', 'reviewer--sonnet', 'reviewer--luna')),
            ('inside', 1, opus, ('planner--astra', 'reviewer--sonnet', 'reviewer--luna')),
            ('inside', 1, sonnet, ('planner--astra', 'reviewer--luna', 'reviewer--opus')),
            ('outside', 2, None, ('planner--opus', 'reviewer--astra', 'reviewer--sonnet')),
            ('outside', 2, astra, ('planner--opus', 'reviewer--sonnet', 'reviewer--luna')),
            ('outside', 2, opus, ('planner--astra', 'reviewer--sonnet', 'reviewer--luna')),
            ('outside', 2, sonnet, ('planner--opus', 'reviewer--astra', 'reviewer--luna')),
        ):
            with self.subTest(window=window, unavailable=down):
                planner = first(seat_names(planners[column]), down)
                author = seat_model(planner)
                refuter = first(refuters, down, {author})
                confirmers = seat_names(reviewers[column]) + seat_names(reviewers[3]) + ['reviewer--luna']
                confirmer = first(confirmers, down, {author, seat_model(refuter)})
                self.assertEqual((planner, refuter, confirmer), expected)
                models = {seat_model(seat) for seat in expected}
                self.assertEqual(len(models), 3)
                self.assertNotIn(down, models)

    def test_reviewers_skip_the_model_that_wrote_the_reviewed_commits_in_both_windows(self):
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        self.assertIn(ROSTER_WRITER_SKIP, roster)
        chains = {row[0]: row for row in roster_rows('Peak-window rule')}
        writers, reviewers = chains['Writer'], chains['Slice and verification reviewer']
        gate = chains['Completion-gate review (exact pushed head before merge)']
        rows = chains['Lane-owned protected-row review']
        rule = roster.split('### Exact-head reviews\n', 1)[1].split('\n## ', 1)[0]
        for requirement in (
            'For completion-gate and lane-owned protected-row review, use the applicable [chain above](#peak-window-rule).',
            'Apply the contributor rule to every candidate, including owner selections and fallbacks.',
            'Treat each seat under an active runway hold as unavailable.',
            'For row review, require a reviewer independent of both the PR author and the writer.',
            'Skip unavailable or ineligible seats in order. Use `reviewer--luna` only as the last eligible fallback.',
            'Keep the review pending if no eligible seat remains.',
        ):
            self.assertIn(requirement, rule)

        claude_hold = {seat_model('reviewer--opus'), seat_model('reviewer--sonnet')}

        def first_eligible(row, column, written, held=(), owner_named_sol=False):
            excluded = {seat_model(seat) for seat in written}.union(held)
            seats = seat_names(row[column]) + seat_names(row[3])
            if owner_named_sol:
                seats.insert(0, 'reviewer--sol')
            return next((seat for seat in seats if seat_model(seat) not in excluded), None)

        for column, window, writer, reviewer in ((1, 'inside', 'writer--astra', 'reviewer--opus'),
                                                 (2, 'outside', 'writer--opus', 'reviewer--astra')):
            with self.subTest(window=window):
                self.assertEqual(seat_names(writers[column])[0], writer)
                self.assertEqual(first_eligible(reviewers, column, {writer}), reviewer)
                self.assertNotEqual(seat_model(reviewer), seat_model(writer))
                self.assertEqual(first_eligible(gate, column, {writer}),
                                 'reviewer--astra' if writer == 'writer--opus' else 'reviewer--opus')
                self.assertEqual(first_eligible(gate, column, {'writer--astra', 'writer--opus'}), 'reviewer--sonnet')
                self.assertEqual(first_eligible(reviewers, column, {'writer--astra', 'writer--opus'}), 'reviewer--sonnet')
                self.assertEqual(first_eligible(gate, column, {'writer--fable52'}), 'reviewer--opus')
                self.assertEqual(first_eligible(rows, column, {'writer--astra', 'writer--opus'}), 'reviewer--luna')
            for route in (gate, rows):
                with self.subTest(window=window, route=route[0]):
                    self.assertEqual(first_eligible(route, column, ()), 'reviewer--opus')
                    self.assertEqual(first_eligible(route, column, {'writer--opus'}), 'reviewer--astra')
                    self.assertEqual(first_eligible(route, column, (), claude_hold), 'reviewer--astra')
                    self.assertEqual(first_eligible(route, column, {'writer--astra'}, claude_hold), 'reviewer--luna')
                    self.assertIsNone(first_eligible(route, column, {'writer--astra', 'researcher--luna'}, claude_hold))
                    self.assertIsNone(first_eligible(route, column, {'writer--astra'},
                                                     claude_hold | {seat_model('reviewer--luna')}))
                    self.assertEqual(first_eligible(route, column, (), owner_named_sol=True), 'reviewer--sol')
                    self.assertEqual(first_eligible(route, column, {'writer--sol'}, owner_named_sol=True), 'reviewer--opus')
        self.assertEqual(seat_model('writer--astra'), seat_model('reviewer--astra'))

    def test_sol_seats_run_only_when_the_owner_names_sol(self):
        for row in roster_rows('Peak-window rule'):
            with self.subTest(role=row[0]):
                self.assertFalse([seat for cell in row[1:] for seat in seat_names(cell) if seat.endswith('--sol')])
        for seat, row in roster_details().items():
            if not seat.endswith('--sol'):
                with self.subTest(fallbacks_of=seat):
                    self.assertFalse([entry for entry in row[3] if entry.endswith('--sol')])
        for tier, seats in roster_panels().items():
            with self.subTest(tier=tier):
                self.assertFalse([seat for seat in seats if seat.endswith('--sol')])
        for role in ('driver', 'planner', 'reviewer', 'triage', 'writer'):
            with self.subTest(seat=f'{role}--sol'):
                fields = checks.frontmatter((ROOT / 'plugins/ship/agents' / f'{role}--sol.md').read_text())
                self.assertEqual((fields['name'], fields['model'], fields['effort']), (f'{role}--sol', 'gpt-6.2-sol', 'xhigh'))
                self.assertTrue(fields['description'].startswith('Opt-in Sol '))
                self.assertIn(', used only when the owner names Sol for the ', fields['description'])
                self.assertTrue(fields['description'].endswith('Follow skills/ship/references/roster.md#peak-window-rule.'))
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        rule = roster.split('### Exact-head reviews\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Try `reviewer--sol` first only when the owner names Sol for that lane or brief.', rule)

    def test_row_review_uses_the_roster_and_requires_admission_and_frozen_evidence(self):
        ship = ROOT / 'plugins/ship'
        owner = (ship / 'skills/ship/references/owner-decisions.md').read_text()
        admission = owner.split('## Reviewer admission record for protected row reads\n', 1)[1].split('\n## ', 1)[0]
        self.assertNotIn('reviewer--', admission)
        self.assertIn('1. Select the lane-owned protected-row reviewer with the [roster rule](roster.md#exact-head-reviews). '
                      'Dispatch the eligible reviewer in the background. Include the full brief and 40-digit commit SHA.', admission)
        self.assertIn('`pr` (the PR URL), `agent_id` (the agent ID), `row_files` (the exact canonical absolute row-file paths) '
                      'and `expires_at` (`YYYY-MM-DDTHH:MM:SSZ`, UTC, at most 4 hours ahead)', admission)
        self.assertIn('Run `chmod 600` on the literal absolute path.', admission)
        self.assertIn('continue the same reviewer with SendMessage after the record exists.', admission)
        self.assertIn('Delete the file by its literal absolute path when the review ends.', admission)
        reviewer = (ship / 'references/reviewer.md').read_text()
        self.assertIn('for your agent ID.', reviewer.split('## Protected row admission\n', 1)[1])
        review = reviewer.split('## Lane-owned row review\n', 1)[1]
        for requirement in (
            "Read rows only under the driver's reviewer admission record.",
            'You differ from the PR author and the writer.',
            'Require the brief to name the PR, the frozen head, and each changed, added, declared, retired or restored row by row file and row ID',
            'Block approval if any of these is missing or mismatched.',
            'Confirm that those fields name the frozen head, the row ID, the expected count and zero changed statements.',
            'Require a passing anchor guard run at the frozen head.',
            'Return a blocking finding for an unapproved changed claim, mutant or test, or a weaker row.',
        ):
            self.assertIn(requirement, review)
        driver = (ship / 'agents/driver.md').read_text().split('### Lane-owned row route\n', 1)[1]
        self.assertIn('Require the not-weaker review to use that evidence at the exact review head.', driver)
        self.assertIn('Send `/merge` only after the review passes at the exact head.', driver)

    def test_chief_calls_the_independent_opus_verifier(self):
        chief = ROOT / 'plugins/chief'
        for file in ('README.md', 'skills/run/SKILL.md', 'skills/run/references/landing.md'):
            text = (chief / file).read_text()
            self.assertIn('`ship:verifier--opus`', text, file)
            self.assertNotIn('`ship:verifier--fable`', text, file)
        landing = (chief / 'skills/run/references/landing.md').read_text()
        self.assertIn('independent adversarial verification lane, separate from the builder\'s panels', landing)
        self.assertIn('replay/idempotency, tenant isolation, and authorization cases', landing)
        self.assertIn('Supply authorized test boundaries.', landing)

    def test_chief_holds_verification_when_the_paired_native_route_is_missing(self):
        readme = (ROOT / 'plugins/chief/README.md').read_text()
        self.assertIn('Upgrade Chief and Ship together, from the same marketplace release, before using these routes.', readme)
        run = ROOT / 'plugins/chief/skills/run'
        skill = (run / 'SKILL.md').read_text()
        self.assertIn('[verifier dispatch check](references/landing.md#verifier-dispatch-check)', skill)
        landing = (run / 'references/landing.md').read_text()
        check = landing.split('## Verifier dispatch check\n', 1)
        self.assertEqual(len(check), 2)
        check = check[1].split('\n## ', 1)[0]
        self.assertIn('Before dispatch, confirm that the current session lists the exact native route `ship:verifier--opus`.', check)
        self.assertIn('If the route is absent or cannot be confirmed, hold verification', check)
        self.assertIn('Report that the session needs Ship and Chief from the same marketplace release.', check)
        self.assertNotRegex(check, r'`\d+\.\d+\.\d+`')
        for sentence in (
            "Select the verifier with the roster rule in the installed ship plugin's `skills/ship/references/roster.md`.",
            'The chain is `ship:verifier--opus`, `ship:verifier--astra`, then `ship:verifier--sonnet`.',
            'Dispatch only a registered verifier, with the Agent `model` field unset.',
            'Use a fallback only when the exact Opus route is registered and every earlier verifier in the chain '
            'is unavailable or ineligible.',
            *LANDING_WRITER_RECORD,
        ):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, check)
        for file, line in (('README.md', 'Billing and authorization verification uses the Ship roster verifier chain, '
                                         'which starts with `ship:verifier--opus`.'),
                           ('skills/run/SKILL.md', '| Billing and authorization verification | '
                                                   'Ship roster verifier, starting with `ship:verifier--opus` |')):
            self.assertIn(line, (ROOT / 'plugins/chief' / file).read_text(), file)

    def test_verifiers_skip_the_writer_model_and_hold_without_an_eligible_registered_seat(self):
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        self.assertIn(ROSTER_WRITER_SKIP, roster)
        self.assertIn(ROSTER_VERIFIER_HOLD, roster)
        details = roster_details()
        chain = ['verifier--opus', *details['verifier--opus'][3]]
        self.assertEqual(chain, ['verifier--opus', 'verifier--astra', 'verifier--sonnet'])
        self.assertEqual(details['verifier--astra'][3], ['verifier--sonnet'])
        self.assertEqual(details['verifier--sonnet'], ['claude-sonnet-5-5', 'high', 'Billing and authorization', []])
        agents = ROOT / 'plugins/ship/agents'
        sonnet, opus, reviewer = (checks.frontmatter((agents / (seat + '.md')).read_text())
                                  for seat in ('verifier--sonnet', 'verifier--opus', 'reviewer--sonnet'))
        self.assertEqual((sonnet['name'], sonnet['model'], sonnet['effort']), ('verifier--sonnet', 'claude-sonnet-5-5', 'high'))
        self.assertEqual(sonnet['effort'], reviewer['effort'])
        self.assertEqual(sonnet['tools'], opus['tools'])
        self.assertEqual(sonnet['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')
        self.assertEqual(set(sonnet), set(opus))
        self.assertEqual(*((agents / (seat + '.md')).read_text().split('\n---\n', 1)[1]
                           for seat in ('verifier--sonnet', 'verifier--opus')))
        self.assertEqual(checks.inspect_text((agents / 'verifier--sonnet.md').read_text(), agents / 'verifier--sonnet.md'), [])
        registered_all = tuple(chain)

        def verifier(written, unavailable=(), registered=registered_all):
            if written is None or 'verifier--opus' not in registered:
                return None
            authors = {seat_model(seat) for seat in written}
            return next((seat for seat in chain if seat in registered and seat not in unavailable
                         and seat_model(seat) not in authors), None)

        self.assertEqual(verifier({'writer--astra'}), 'verifier--opus')
        self.assertEqual(verifier({'writer--opus'}), 'verifier--astra')
        self.assertEqual(verifier({'writer--opus'}, unavailable={'verifier--astra'}), 'verifier--sonnet')
        self.assertEqual(verifier({'writer--astra', 'writer--opus'}), 'verifier--sonnet')
        self.assertEqual(verifier({'writer--astra'}, unavailable={'verifier--opus'}), 'verifier--sonnet')
        self.assertIsNone(verifier({'writer--astra'}, unavailable={'verifier--opus'},
                                   registered=('verifier--opus', 'verifier--astra')))
        self.assertIsNone(verifier({'writer--astra', 'writer--opus'}, unavailable={'verifier--sonnet'}))
        self.assertIsNone(verifier({'writer--fable52'}, unavailable=set(chain)))
        self.assertIsNone(verifier(None))
        self.assertIsNone(verifier({'writer--fable52'}, registered=('verifier--astra', 'verifier--sonnet')))
        self.assertEqual(verifier({'writer--fable52'}), 'verifier--opus')
        self.assertEqual(seat_model('verifier--astra'), seat_model('writer--astra'))

    def test_writer_records_bind_the_producer_to_review_and_verification(self):
        pipeline = (ROOT / 'plugins/ship/skills/ship/references/pipeline.md').read_text()
        slices = pipeline.split('## 3. Slices\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('\n### Commit record\n', slices)
        push = pipeline.split('## 9. Push and PR\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('   Add the merge commit to the [commit record](#commit-record).', push)
        neon = 'gemini-4-neon-xhigh'
        self.assertIn(f'`{neon}`', (ROOT / 'plugins/ship/skills/ship/references/neon-seat.md').read_text())
        for sentence in PIPELINE_WRITER_RECORD:
            with self.subTest(producer=sentence):
                self.assertIn(sentence, slices)
        roster = (ROOT / 'plugins/ship/skills/ship/references/roster.md').read_text()
        landing = (ROOT / 'plugins/chief/skills/run/references/landing.md').read_text()
        check = landing.split('## Verifier dispatch check\n', 1)[1].split('\n## ', 1)[0]
        for sentence in (ROSTER_WRITER_SKIP, ROSTER_VERIFIER_HOLD):
            with self.subTest(consumer=sentence):
                self.assertIn(sentence, roster)
        for sentence in LANDING_WRITER_RECORD:
            with self.subTest(consumer=sentence):
                self.assertIn(sentence, check)
        for name, text in (('roster', roster), ('landing', check)):
            with self.subTest(board=name):
                self.assertIn('run board', text)
                self.assertNotRegex(text, r'(?<!run )board')

        dispatches = {agent_id: {'seat': seat, 'agent_id': agent_id, 'model': seat_model(seat)}
                      for agent_id, seat in (('agent-1', 'writer--astra'), ('agent-2', 'writer--opus'))}
        driver = seat_model('driver')
        self.assertEqual((dispatches['agent-1']['model'], driver), ('gpt-6.3-astra', 'claude-opus-5-5'))

        def entry(*contributors, proof=None, verified=True):
            models = {dispatches[name]['model'] if name in dispatches else name for name in contributors}
            return {'models': models, 'proof': proof, 'verified': verified}

        commit_record = {
            'astra-writer': entry('agent-1'),
            'opus-writer': entry('agent-2'),
            'driver-commit': entry(driver),
            'neon-and-driver': entry(neon, driver),
            'neon-only': entry(neon),
            'unchanged-tree': entry(proof='tree ID equals the first parent tree ID'),
            'clean-base-merge': entry(proof='tree ID equals the clean automatic merge tree ID'),
            'astra-driver-conflict-merge': entry(seat_model('driver--astra')),
            'unverified': entry('agent-1', verified=False),
        }
        for sha, item in commit_record.items():
            with self.subTest(integration_only=sha):
                self.assertEqual(not item['models'], item['proof'] is not None)

        def pick(seats, reviewed):
            if any(sha not in commit_record or not commit_record[sha]['verified'] for sha in reviewed):
                return None
            models = set().union(*(commit_record[sha]['models'] for sha in reviewed))
            return next((seat for seat in seats if seat_model(seat) not in models), None)

        chain = ['verifier--opus', *roster_details()['verifier--opus'][3]]
        reviewers = {row[0]: row for row in roster_rows('Peak-window rule')}['Slice and verification reviewer']
        inside = seat_names(reviewers[1]) + seat_names(reviewers[3])
        outside = seat_names(reviewers[2]) + seat_names(reviewers[3])
        for reviewed, slice_inside, slice_outside, verifier in (
            ({'astra-writer'}, 'reviewer--opus', 'reviewer--opus', 'verifier--opus'),
            ({'opus-writer'}, 'reviewer--astra', 'reviewer--astra', 'verifier--astra'),
            ({'driver-commit'}, 'reviewer--astra', 'reviewer--astra', 'verifier--astra'),
            ({'neon-and-driver'}, 'reviewer--astra', 'reviewer--astra', 'verifier--astra'),
            ({'neon-only'}, 'reviewer--astra', 'reviewer--opus', 'verifier--opus'),
            ({'unchanged-tree'}, 'reviewer--astra', 'reviewer--opus', 'verifier--opus'),
            ({'astra-writer', 'clean-base-merge'}, 'reviewer--opus', 'reviewer--opus', 'verifier--opus'),
            ({'driver-commit', 'astra-driver-conflict-merge'}, 'reviewer--sonnet', 'reviewer--sonnet', 'verifier--sonnet'),
            ({'astra-writer', 'opus-writer'}, 'reviewer--sonnet', 'reviewer--sonnet', 'verifier--sonnet'),
        ):
            with self.subTest(reviewed=sorted(reviewed)):
                self.assertEqual((pick(inside, reviewed), pick(outside, reviewed), pick(chain, reviewed)),
                                 (slice_inside, slice_outside, verifier))
        for reviewed in ({'astra-writer', 'missing'}, {'unverified'}, {'clean-base-merge', 'missing'}):
            with self.subTest(hold=sorted(reviewed)):
                self.assertIsNone(pick(chain, reviewed))

    def test_sol_validator_requires_explicit_xhigh_and_rejects_retired_models(self):
        cases = (
            ('gpt-6.2-sol', 'xhigh', []),
            ('gpt-6.2-sol', None, ['gpt-6.2-sol agents require explicit xhigh effort']),
            ('gpt-6.1-sol', 'high', ['unsupported model: gpt-6.1-sol']),
            ('kimi-k3', None, ['unsupported model: kimi-k3']),
            ('unknown-model', 'xhigh', ['unsupported model: unknown-model']),
        )
        cases += tuple(
            ('gpt-6.2-sol', effort, ['gpt-6.2-sol agents require explicit xhigh effort'])
            for effort in ('low', 'medium', 'high', 'max')
        )
        cases += tuple(
            ('gpt-6.1-sol', effort, ['unsupported model: gpt-6.1-sol'])
            for effort in ('low', 'medium', 'xhigh', 'max')
        )
        for model, effort, errors in cases:
            with self.subTest(model=model, effort=effort):
                effort_field = '' if effort is None else f'effort: {effort}\n'
                text = f'---\nname: test\ndescription: Routing contract.\nmodel: {model}\n{effort_field}---\n'
                self.assertEqual(checks.inspect_text(text, Path('agents/test.md')), errors)

    def test_astra_validator_requires_explicit_high_and_rejects_retired_models(self):
        error = ['gpt-6.3-astra agents require explicit high effort']
        cases = (('gpt-6.3-astra', 'high', []), ('gpt-6.3-astra', None, error))
        cases += tuple(('gpt-6.3-astra', effort, error) for effort in ('low', 'medium', 'xhigh', 'max'))
        retired_models = [f'gpt-{version}-astra' for version in ('6', '6.0', '6.1', '6.2')]
        cases += tuple((model, effort, [f'unsupported model: {model}'])
                       for model in retired_models for effort in (None, 'high', 'xhigh'))
        for model, effort, errors in cases:
            with self.subTest(model=model, effort=effort):
                effort_field = '' if effort is None else f'effort: {effort}\n'
                text = f'---\nname: test\ndescription: Routing contract.\nmodel: {model}\n{effort_field}---\n'
                self.assertEqual(checks.inspect_text(text, Path('agents/test.md')), errors)

    def test_quoted_model_key_rejects_retired_astra(self):
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                text = f'---\nname: test\ndescription: Routing contract.\n{quote}model{quote}: gpt-6.2-astra\n---\n'
                self.assertEqual(checks.inspect_text(text, Path('agents/test.md')),
                                 ['unsupported model: gpt-6.2-astra'])

    def test_quoted_model_key_accepts_current_astra_at_high(self):
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                text = f'---\nname: test\ndescription: Routing contract.\n{quote}model{quote} : gpt-6.3-astra\n'
                self.assertEqual(checks.inspect_text(text + 'effort: high\n---\n', Path('agents/test.md')), [])
                self.assertEqual(checks.inspect_text(text + '---\n', Path('agents/test.md')),
                                 ['gpt-6.3-astra agents require explicit high effort'])

    def test_escaped_model_key_rejects_retired_astra(self):
        backslash = '\\'
        for key in (r'"mo\x64el"', f'"m{backslash}u006fdel"', r'"\U0000006dodel"'):
            with self.subTest(key=key):
                text = f'---\nname: test\ndescription: Routing contract.\n{key}: gpt-6.2-astra\n---\n'
                self.assertEqual(checks.inspect_text(text, Path('agents/test.md')),
                                 ['unsupported model: gpt-6.2-astra'])

    def test_astra_validator_accepts_scalar_quotes_comments_and_trailing_space(self):
        for model, effort in (
            ('"model": \'gpt-6.3-astra\' # primary', 'effort: high # required'),
            (r''' 'model': "gpt-6.3-\x61stra"'''.lstrip(), '"effort": \'high\''),
            ('model: "gpt-6.3-astra"  ', 'effort: \'high\'\t '),
            ('model: gpt-6.3-astra\t# primary', 'effort: high  '),
        ):
            with self.subTest(model=model, effort=effort):
                text = f'---\nname: test\ndescription: Routing contract.\n{model}\n{effort}\n---\n'
                self.assertEqual(checks.inspect_text(text, Path('agents/test.md')), [])

    def test_frontmatter_preserves_quotes_and_hashes_inside_scalars(self):
        text = "---\n'agent''s hint': 'Keep ''this'' # text' # comment\nargument-hint: foo#bar # comment\n---\n"
        self.assertEqual(checks.frontmatter(text), {
            "agent's hint": "Keep 'this' # text",
            'argument-hint': 'foo#bar',
        })

    def test_fable52_seats_pin_fable_and_keep_base_tool_limits(self):
        for seat, base, effort in (('planner--fable52', 'planner--sol', 'xhigh'),
                                   ('writer--fable52', 'writer--sol', 'high'),
                                   ('reviewer--fable52', 'reviewer--opus-panel', 'xhigh')):
            with self.subTest(seat=seat):
                path = ROOT / 'plugins/ship/agents' / (seat + '.md')
                text = path.read_text()
                fields = checks.frontmatter(text)
                self.assertEqual((fields['name'], fields['model'], fields['effort']), (seat, 'claude-fable-5-2', effort))
                self.assertEqual(checks.inspect_text(text, path), [])
                base_text = (ROOT / 'plugins/ship/agents' / (base + '.md')).read_text()
                if seat == 'planner--fable52':
                    body = text.split('\n---\n', 1)[1]
                    self.assertEqual(body, base_text.split('\n---\n', 1)[1])
                    route = '[important planning](../skills/ship/references/pipeline.md#important-planning) route'
                    self.assertIn('${CLAUDE_PLUGIN_ROOT}/references/planner.md in full', body)
                    self.assertIn(f"If the coordinator's brief names the {route}, return a draft for that route.",
                                  (ROOT / 'plugins/ship/references/planner.md').read_text())
                    self.assertEqual(fields['tools'], checks.frontmatter(base_text)['tools'])
                    self.assertNotIn('Agent', fields['tools'].split(', '))
                if seat == 'writer--fable52':
                    self.assertEqual(fields['disallowedTools'], checks.frontmatter(base_text)['disallowedTools'])
        reviewer = checks.frontmatter((ROOT / 'plugins/ship/agents/reviewer--fable52.md').read_text())
        self.assertNotIn('Bash', reviewer['tools'])
        self.assertNotIn('Edit', reviewer['tools'])

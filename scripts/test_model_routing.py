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
        for seat in ('planner--sol', 'planner--opus'):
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
            'Keep unresolved material contradictions pending',
            'Mark planning passed on the board only after both rounds qualify',
            'Repeat both rounds if the plan or its evidence changes after confirmation',
        ):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, self.plan)

    def test_rework_stops_after_one_additional_attempt(self):
        self.assertRegex(self.gate, r'(?s)Allow one rework attempt after the initial attempt\..*'
                                    r'Persist the rework count.*'
                                    r'On exhaustion, keep the plan and dependent slices pending')
        self.assertIn('Apply this limit to every return to planning or refutation', self.gate)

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
            'Writer': ('`writer--sol`, `writer--opus`', '`writer--opus`, `writer--sol`',
                       '[Neon writer](neon-seat.md#writer)'),
            'Slice and verification reviewer': ('`reviewer--sol`, `reviewer--opus`',
                                                '`reviewer--opus`, `reviewer--sol`', '`reviewer--sonnet`'),
            'Deep review and simplify': ('`reviewer--sol`, `reviewer--opus`, `reviewer--sonnet`',
                                         '`reviewer--opus`, `reviewer--sonnet`', '—'),
            'Triage': ('`triage--sol`, `triage--opus`', '`triage--opus`, `triage--sol`', '`reviewer--sonnet`'),
            'Planner (normal, important, and P0)': ('`planner--sol`, `planner--opus`',
                                                  '`planner--opus`, `planner--sol`', '[Neon planner](neon-seat.md#roles)'),
            'Researcher': ('`researcher--luna`, `researcher--opus`', '`researcher--opus`, `researcher--luna`',
                           '`researcher--sonnet`'),
            'Driver': ('`ship:driver`, `driver--sol`', '`ship:driver`, `driver--sol`', '—'),
            'Chief': ('Launch with `claude-opus-5-5`', 'Launch with `claude-opus-5-5`', '—'),
            'Completion-gate review (exact pushed head before merge)': (
                '`reviewer--opus`, `reviewer--sol`', '`reviewer--opus`, `reviewer--sol`', '`reviewer--sonnet`'),
        })
        self.assertIn('Use the UTC time at dispatch. The peak window starts at 08:00Z and ends before 20:00Z.', rule)
        self.assertIn('Use `driver--sol` only when `ship:driver` is unavailable.', rule)
        self.assertIn('Use `planner--fable52`, `writer--fable52`, or `reviewer--fable52` only when the owner names Fable for that lane or brief.', rule)
        self.assertIn('Start batch work (benchmarks, mutation batteries, eval cells) only from 20:00Z to before 07:00Z, '
                      'unless it blocks an owner topic due today.', rule)
        self.assertIn('Use `reviewer--sol` for the completion-gate review only when `reviewer--opus` is unavailable.', rule)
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
        self.assertIn('If an owner-selected Fable seat is unavailable, use the applicable chain.', roster)
        for role in ('writer', 'planner'):
            for variant in ('opus', 'sol', 'fable52'):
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
        self.assertIn('A Sol seat that sends no message and starts no tool call for 10 minutes, '
                      'with no tool call still running, is unavailable: '
                      'stop it and dispatch the next entry in its chain.', roster)
        writer, base = ((ship / 'agents' / (name + '.md')).read_text() for name in ('writer--sol', 'writer--opus'))
        fields, base_fields = checks.frontmatter(writer), checks.frontmatter(base)
        self.assertEqual(fields['name'], 'writer--sol')
        self.assertEqual(checks.inspect_text(writer, ship / 'agents/writer--sol.md'), [])
        own = {'name', 'description', 'model', 'effort'}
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
        for seat, model in (('reviewer--astra', 'gpt-6.2-astra'),
                            ('verifier--astra', 'gpt-6.2-astra'),
                            ('reviewer--luna', 'gpt-6-luna')):
            with self.subTest(seat=seat):
                path = ROOT / 'plugins/ship/agents' / (seat + '.md')
                fields = checks.frontmatter(path.read_text())
                self.assertEqual(fields['name'], seat)
                self.assertEqual(fields['model'], model)
                self.assertEqual(checks.inspect_text(path.read_text(), path), [])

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
            ('reviewer--opus-panel', 'Design and final panels (required seat)', 'reviewer--astra'),
            ('verifier--opus', 'Billing and authorization', 'verifier--astra'),
        ):
            self.assertIn(f'| `ship:{seat}` | `claude-opus-5-5` | xhigh | {use} | `{fallback}` |', roster)
        self.assertIn('| `ship:reviewer--opus` | `claude-opus-5-5` | xhigh | Review, including the completion gate; '
                      'light and high panels | `reviewer--sol`, then `reviewer--sonnet` |', roster)
        self.assertIn('| `ship:triage--opus` | `claude-opus-5-5` | xhigh | Babysit triage | — |', roster)
        self.assertIn('Use `reviewer--astra` for plan refutation.', roster)
        for seat, trigger in (
            ('reviewer--opus', 'Completion-gate review of the exact pushed head; slice and verification review outside 08:00-20:00Z.'),
            ('reviewer--sol', 'Slice and verification review inside 08:00-20:00Z; completion-gate review only when reviewer--opus is unavailable.'),
        ):
            with self.subTest(seat=seat):
                path = agents / f'{seat}.md'
                text = path.read_text()
                self.assertTrue(checks.frontmatter(text)['description'].startswith(trigger))
                self.assertEqual(checks.inspect_text(text, path), [])
        for role, peak in (('writer', 'sol'), ('planner', 'sol'), ('triage', 'sol'), ('researcher', 'luna')):
            for variant, window in ((peak, 'inside'), ('opus', 'outside')):
                with self.subTest(role=role, variant=variant):
                    path = agents / f'{role}--{variant}.md'
                    self.assertIn(f'{window} 08:00-20:00Z', checks.frontmatter(path.read_text())['description'])
        for role, variants in (('reviewer', ('sol', 'opus', 'sonnet', 'fable52')),
                               ('triage', ('sol', 'opus')),
                               ('researcher', ('luna', 'opus', 'sonnet')),
                               ('driver', ('sol',))):
            for variant in variants:
                with self.subTest(role=role, variant=variant):
                    path = agents / f'{role}--{variant}.md'
                    self.assertIn('skills/ship/references/roster.md#peak-window-rule',
                                  checks.frontmatter(path.read_text())['description'])
        for fallback, primary in (('reviewer--astra', 'reviewer--opus-panel'),
                                  ('verifier--astra', 'verifier--opus')):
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
        self.assertIn('the panel counts one Astra seat and is incomplete', panels)
        self.assertIn('Anthropic (`opus`, `opus-panel`, `sonnet`, `fable52`)', panels)
        skill = (panel_dir / 'SKILL.md').read_text()
        self.assertIn('Count one vote per model family.', skill)
        self.assertIn('A missing required seat makes the verdict `provisional`.', skill)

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
        self.assertIn('Upgrade Chief to `1.8.9` and Ship to `1.15.58` together', readme)
        run = ROOT / 'plugins/chief/skills/run'
        skill = (run / 'SKILL.md').read_text()
        self.assertIn('[verifier dispatch check](references/landing.md#verifier-dispatch-check)', skill)
        landing = (run / 'references/landing.md').read_text()
        check = landing.split('## Verifier dispatch check\n', 1)
        self.assertEqual(len(check), 2)
        check = check[1].split('\n## ', 1)[0]
        self.assertIn('Before dispatch, confirm that the current session lists the exact native route `ship:verifier--opus`.', check)
        self.assertIn('If the route is absent or cannot be confirmed, hold verification', check)
        self.assertIn('Report Ship `1.15.58` as the required plugin version and Chief `1.8.9` as its paired version.', check)
        self.assertIn('Use the `ship:verifier--astra` fallback only when the exact Opus route is registered but unavailable.', check)

    def test_sol_validator_requires_explicit_xhigh_and_rejects_retired_models(self):
        cases = (
            ('gpt-6.2-sol', 'xhigh', []),
            ('gpt-6.2-sol', None, ['gpt-6.2-sol agents require explicit xhigh effort']),
            ('gpt-6.1-sol', 'high', ['unsupported model: gpt-6.1-sol']),
            ('gpt-6-astra', None, ['unsupported model: gpt-6-astra']),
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

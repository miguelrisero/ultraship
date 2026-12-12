"""Agent seats use their shared instructions and Astra keeps its tools and effort."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_plugins', ROOT / 'scripts/check-plugins.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)
AGENTS = ROOT / 'plugins/ship/agents'


def body(name):
    return (AGENTS / name).read_text().split('\n---\n', 1)[1]


class AgentBodyTests(unittest.TestCase):
    def test_agent_families_use_their_shared_reference(self):
        for reference, agents in (
            ('driver', ('driver--astra', 'driver--sol')),
            ('writer', ('writer--astra', 'writer--sol', 'writer--opus', 'writer--fable52')),
            ('triage', ('triage--astra', 'triage--sol', 'triage--opus')),
            ('verifier', ('verifier--astra', 'verifier--opus', 'verifier--sonnet')),
            ('reviewer', ('reviewer--astra', 'reviewer--sol', 'reviewer--opus')),
            ('planner', ('planner--astra', 'planner--sol', 'planner--opus', 'planner--fable52')),
            ('panel-reviewer', ('reviewer--fable52', 'reviewer--opus-panel')),
        ):
            with self.subTest(reference=reference):
                path = f'references/{reference}.md'
                line = 'Read ${CLAUDE_PLUGIN_ROOT}/' + path + ' in full before any other step and follow it as your instructions.'
                self.assertEqual(
                    ([(agent, body(agent + '.md').removeprefix('\n').removesuffix('\n')) for agent in agents], (AGENTS.parent / path).is_file()),
                    ([(agent, line) for agent in agents], True),
                )
        self.assertEqual(body('reviewer--sonnet.md').strip(),
                         'For a triage brief, read ${CLAUDE_PLUGIN_ROOT}/references/triage.md in full and follow it.\n'
                         'For a review brief, read ${CLAUDE_PLUGIN_ROOT}/references/panel-reviewer.md in full and follow it.')

    def test_luna_uses_the_reviewer_contract_only_for_exact_head_reviews(self):
        self.assertEqual(body('reviewer--luna.md').strip(),
                         'For completion-gate or lane-owned protected-row review, read '
                         '${CLAUDE_PLUGIN_ROOT}/references/reviewer.md in full before any other step and follow it.\n'
                         'For panels or important planning, read '
                         '${CLAUDE_PLUGIN_ROOT}/references/panel-reviewer.md in full before any other step and follow it.')
        fields = checks.frontmatter((AGENTS / 'reviewer--luna.md').read_text())
        self.assertEqual((fields['model'], fields['effort']), ('gpt-6-luna', 'medium'))
        self.assertEqual(fields['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')

    def test_astra_keeps_read_only_tools_and_effort(self):
        fields = checks.frontmatter((AGENTS / 'reviewer--astra.md').read_text())
        self.assertEqual(fields['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')
        self.assertEqual(fields['effort'], 'high')
        for role in ('driver', 'planner', 'reviewer', 'triage', 'verifier', 'writer'):
            with self.subTest(role=role):
                seat = f'{role}--astra'
                fields = checks.frontmatter((AGENTS / (seat + '.md')).read_text())
                self.assertTrue(fields['name'].startswith(role + '--'))
                self.assertEqual((fields['name'], fields['model'], fields['effort']), (seat, 'gpt-6.3-astra', 'high'))
                if role in ('reviewer', 'triage', 'verifier'):
                    self.assertEqual(fields['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')
                if role == 'planner':
                    self.assertEqual(fields['tools'], checks.frontmatter((AGENTS / 'planner--opus.md').read_text())['tools'])
                if role == 'writer':
                    self.assertEqual(fields['disallowedTools'], 'Agent')
                if role == 'driver':
                    self.assertNotIn('tools', fields)
                    self.assertEqual(body('driver--astra.md'), body('driver--sol.md'))


if __name__ == '__main__':
    unittest.main()

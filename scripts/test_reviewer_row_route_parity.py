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
            ('writer', ('writer--sol', 'writer--opus', 'writer--fable52')),
            ('triage', ('triage--sol', 'triage--opus')),
            ('reviewer', ('reviewer--sol', 'reviewer--opus', 'reviewer--astra')),
            ('panel-reviewer', ('reviewer--luna', 'reviewer--fable52', 'reviewer--opus-panel')),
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

    def test_astra_keeps_read_only_tools_and_effort(self):
        fields = checks.frontmatter((AGENTS / 'reviewer--astra.md').read_text())
        self.assertEqual(fields['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')
        self.assertEqual(fields['effort'], 'xhigh')


if __name__ == '__main__':
    unittest.main()

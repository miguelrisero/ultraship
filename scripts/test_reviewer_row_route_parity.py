"""Reviewer seats share one body and astra keeps its read-only tools and effort."""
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


class ReviewerParityTests(unittest.TestCase):
    def test_astra_and_opus_share_the_sol_body(self):
        self.assertEqual(body('reviewer--astra.md'), body('reviewer--sol.md'))
        self.assertEqual(body('reviewer--opus.md'), body('reviewer--sol.md'))

    def test_astra_keeps_read_only_tools_and_effort(self):
        fields = checks.frontmatter((AGENTS / 'reviewer--astra.md').read_text())
        self.assertEqual(fields['tools'], 'Read, Grep, Glob, LSP, WebFetch, WebSearch')
        self.assertEqual(fields['effort'], 'xhigh')


if __name__ == '__main__':
    unittest.main()

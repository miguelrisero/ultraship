from pathlib import Path
import unittest

SHIP = Path(__file__).resolve().parents[1] / 'plugins/ship/skills/ship'


class ReviewPassesTests(unittest.TestCase):
    def test_review_passes_and_ledger(self):
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        step = pipeline.split('## 5. Review passes\n', 1)[1].split('## 6. Select findings\n', 1)[0]
        for phrase in (
            'For every PR, run passes 2 and 3 in parallel on the same frozen SHA',
            'Require passes 1–4 with status `ran`, and the five-row ledger, when the PR changes more than 200 product lines '
            'or touches a critical area',
            'billing, authentication, authorization, tenant isolation, migrations, security policy, or protected mutation rows',
            'Sum additions and deletions in `git diff --numstat <base>...<head>`',
            'excluding tests, docs, generated files and lockfiles',
            '1. Count Better Review on the PR',
            '2. Run `ship:review` for a deep multi-agent review of the whole diff',
            'at the head or an ancestor plus a delta to the head',
            '3. Run `ship:review simplify` for the `/simplify` cleanup pass over the diff',
            '4. Use the independent [completion-gate review](../SKILL.md#completion-gate-review)',
            'of the whole diff by a fresh session with no commits in the PR',
            '5 | CodeRabbit | — | not-run - CodeRabbit decommissioned by owner policy, 28 Sep | —',
            'Fix findings in new commits',
            'post a new one after each pass and push; the newest ledger comment counts', 'one row per pass',
            'pass | seat (engine + effort, session) | range reviewed base..sha | '
            'status (ran / incomplete / not-run + reason) | findings and disposition (fixed in <sha> / rejected + reason)',
            'Ledger at <head>: NO REVIEW OWED - 0 unread units',
            'Ledger at <head>: unread commits: <sha list>',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, step)

    def test_completion_gate_requires_current_ledger_when_triggered(self):
        skill = (SHIP / 'SKILL.md').read_text()
        gate = skill.split('## Completion gate\n', 1)[1].split('### Completion-gate review\n', 1)[0]
        self.assertIn('When the [review passes trigger](references/pipeline.md#5-review-passes) applies', gate)
        self.assertIn("the PR's newest ledger comment has a row for each of the five passes", gate)
        self.assertIn('Passes 1–4 have status `ran`, and pass 5 has its fixed not-run row', gate)
        self.assertIn('An `incomplete` or `not-run` row for passes 1–4 blocks merge', gate)
        self.assertIn('last line names the current head with zero unread units or only the last fix commit unread', gate)

    def test_pass_one_exception_holds_only_where_better_review_is_not_installed(self):
        skill = (SHIP / 'SKILL.md').read_text()
        gate = skill.split('## Completion gate\n', 1)[1].split('### Completion-gate review\n', 1)[0]
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        step = pipeline.split('## 5. Review passes\n', 1)[1].split('## 6. Select findings\n', 1)[0]
        not_installed = ('pass 1 is the fixed row `not-run - Better Review not installed on <repo>` when the repository '
                         'had no `better-review/review` check on any PR in the last 30 days')
        # A repository without Better Review satisfies condition 7 with that pass 1 row.
        self.assertIn(not_installed, gate)
        self.assertIn('record `not-run - Better Review not installed on <repo>`', step)
        # A repository with Better Review still blocks on a not-run pass 1.
        self.assertIn('Where Better Review is installed, a `not-run` pass 1 still blocks merge.', gate)
        self.assertEqual(gate.count('Only exception'), 1)

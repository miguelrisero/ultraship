"""Instruction contracts only; these checks provide zero browser runtime evidence."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship/skills/ship'


class UIBrowserGateTests(unittest.TestCase):
    def test_native_completion_requires_current_head_browser_proof(self):
        skill = (SHIP / 'SKILL.md').read_text()
        gate = skill.split('## Completion gate', 1)[1].split('## Proof after merge', 1)[0]
        for phrase in ('Every UI PR', '[real-browser premerge gate](references/pipeline.md#ui-browser-gate)',
                       'current pushed head and matching preview',
                       'Missing or failed browser evidence blocks merge',
                       'CI and review supply zero substitute browser evidence'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, gate)
        proof = skill.split('## Proof after merge', 1)[1].split('## Boundaries', 1)[0]
        self.assertIn('Mutation proof runs after merge', proof)
        self.assertIn('real-browser UI check runs before merge', proof)
        self.assertIn('5. Every UI PR passes the [real-browser premerge gate]', gate)

    def test_pipeline_requires_safe_real_preview_interaction(self):
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        gate = pipeline.split('### UI browser gate', 1)[1].split('## 11. Closing pass', 1)[0]
        for phrase in ('frontend/app/**', 'frontend design-package changes',
                       'frontend/website/**', 'existing Vercel preview route',
                       'serves that exact head', 'Refuse unsafe data isolation before login, seed, interaction, or capture',
                       'owned synthetic preview fixture', 'existing authorized preview authentication and seed path',
                       '/preview login', 'Vercel share preview', 'agent-browser', 'preview admin',
                       'exercise the changed interaction', 'Redact or recapture unsafe evidence',
                       'safe screenshot or access-restricted evidence link on the PR',
                       'credentials, customer or production data, session tokens, and sensitive browser state',
                       'screenshots, URLs, and logs', 'head or preview change reopens this gate',
                       'Missing or failed browser proof blocks merge', 'zero substitute evidence',
                       'grants zero additional permission', 'no simultaneous CoC plugin installation',
                       'source-contract checks establish zero actual browser execution'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, gate)
        self.assertLess(gate.index('Refuse unsafe data isolation'), gate.index('/preview login'))
        self.assertLess(gate.index('Inspect the image, URL'), gate.index('Publish only a safe screenshot'))
        babysit = pipeline.split('## 10. Babysit', 1)[1].split('### UI browser gate', 1)[0]
        self.assertIn('before the completion gate or any merge command', babysit)

    def test_local_route_requires_secret_handling_condition_and_bound_browser_proof(self):
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        gate = pipeline.split('### UI browser gate', 1)[1].split('## 11. Closing pass', 1)[0]
        local = gate.split('**Conditional local route.**', 1)[1].split('**Shared requirements', 1)[0]
        for phrase in ('Use this route only when preview sign-in requires secret handling',
                       'only behavior faithfully reproduced by the local stack qualifies',
                       'Preview/deployment/config-dependent behavior still requires appropriate preview proof',
                       'Keep that scope held if preview proof is unavailable',
                       'Refuse unsafe data isolation before local setup, login, seed, interaction, or capture',
                       'Require a clean checkout at the exact current pushed head',
                       'Build and start the local server from that head',
                       'passwordless synthetic INTERNAL persona',
                       'database-bound refresh injection', 'isolated synthetic stack',
                       'Never use local tokens to authenticate to a preview or print their values',
                       'real Chromium through agent-browser or the existing e2e harness',
                       'same changed screen and exercise the changed interaction',
                       'reason preview sign-in requires secret handling, without secret values',
                       'local origin, build/server command and result, browser command and result, checked head',
                       'interaction result, and screenshot route'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, local)
        shared = gate.split('**Shared requirements', 1)[1]
        for phrase in ('safe screenshot or access-restricted evidence link on the PR',
                       'Require post-check head equality with the checked head',
                       'Require the local checkout to remain clean on the local route',
                       'Any head or preview change reopens this gate',
                       'If permission or safe isolation is unavailable', 'retain the merge hold'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, shared)
        self.assertIn('**Default preview route (steps 1–5).**', gate)
        self.assertIn('The agent must never request, read, copy, or print preview credentials or session tokens to unblock this gate', gate)

    def test_preview_route_limits_the_wrapper_to_authorized_preview_authentication(self):
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        gate = pipeline.split('### UI browser gate', 1)[1].split('**Conditional local route.**', 1)[0]
        for phrase in (
            'Require owner approval before using the wrapper with real credentials.',
            'Use `${CLAUDE_PLUGIN_ROOT}/scripts/vercel-browser-open.sh` only for a READY Vercel Preview in the linked team\'s scope with the current project name.',
            'Relink if the project name changes.',
            'Use the canonical deployment URL for the checked commit. Exclude branch aliases and custom aliases.',
            'Only the named tool handles the credential value. The agent never sees the value.',
            'Use a fresh named browser session. The wrapper starts it at `about:blank` before it obtains the credential.',
            'Continue the check in the same named browser session.',
            'The wrapper writes the header to a temporary `0600` config file in a `0700` directory for the authenticated open.',
            'The wrapper attempts cleanup after success, failure, or a handled signal. A forced kill can leave the file behind.',
            'The session keeps the header for the preview origin until the session closes.',
            'Allow no network, HAR, or trace output from that session.',
            'Always close the session with `agent-browser --session <name> close` when the check ends, even on failure.',
            'The opt-in synthetic test uses a fake Vercel CLI, a dummy credential, and a local HTTPS server.',
            'It checks header delivery, origin scope, config cleanup on success and failure, retained state after open, and session closure.',
            'This test cannot prove isolation from other processes of the same user.'
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, gate)

    def test_completion_admits_only_the_conditional_local_route(self):
        # The local route lives once in the pipeline gate; the completion gate links to it.
        skill = (SHIP / 'SKILL.md').read_text()
        gate = skill.split('## Completion gate', 1)[1].split('## Proof after merge', 1)[0]
        self.assertIn('default route requires the current pushed head and matching preview', gate)
        self.assertIn('(references/pipeline.md#ui-browser-gate)', gate)
        pipeline = (SHIP / 'references/pipeline.md').read_text()
        local = pipeline.split('**Conditional local route.**', 1)[1].split('**Shared requirements', 1)[0]
        for phrase in ('Use this route only when preview sign-in requires secret handling',
                       'only behavior faithfully reproduced by the local stack qualifies',
                       'Preview/deployment/config-dependent behavior still requires appropriate preview proof'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, local)


if __name__ == '__main__':
    unittest.main()

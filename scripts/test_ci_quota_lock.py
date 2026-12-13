"""Check Ship's CI quota rules and direct use of the flaky-pattern guard."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIP = ROOT / 'plugins/ship'
POLICY_PATHS = (
    SHIP / 'agents/driver.md',
    SHIP / 'references/driver.md',
    SHIP / 'skills/babysit/SKILL.md',
)


class CIQuotaTests(unittest.TestCase):
    def test_watch_checks_reads_one_snapshot_every_five_minutes(self):
        text = (SHIP / 'skills/ship/scripts/watch-checks.sh').read_text()
        self.assertRegex(text, r'(?m)^interval=300$')
        self.assertIn('start_timeout="${2:-600}"', text)
        self.assertIn('timeout="${3:-5400}"', text)
        self.assertIn('reader=(python3 "$(dirname -- "${BASH_SOURCE[0]}")/pr_state.py")', text)
        self.assertEqual(text.count('"${reader[@]}" snapshot'), 1)
        # One required-list read through the cache, and one past it before a pass.
        self.assertEqual(text.count('"${reader[@]}" required'), 2)
        self.assertEqual(text.count('PR_STATE_SOURCE=github "${reader[@]}" required'), 1)
        self.assertIn("printf '%s\\n' \"$rows\"", text)
        for forbidden in ('gh run watch', 'check-runs'):
            self.assertNotIn(forbidden, text)
        # No direct GitHub call: every read goes through pr_state.py.
        self.assertEqual([line for line in text.splitlines()
                          if re.search(r'\bgh (?:pr|api|run)\b', line) and not line.lstrip().startswith('#')], [])

    def test_completion_prints_names_and_links_with_one_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            reader = directory / 'pr_state'
            reader.write_text('''#!/bin/sh
printf '%s\\n' "${PR_STATE_SOURCE:+PR_STATE_SOURCE=$PR_STATE_SOURCE }$*" >> "$CALLS"
case "$1" in
  snapshot) printf '%s\\n' "$SNAPSHOT" ;;
  required) printf 'build\\n' ;;
esac
''')
            reader.chmod(0o755)
            calls = directory / 'calls'
            for bucket, expected in (('pass', 0), ('fail', 1), ('cancel', 1), ('', 2), ('pending', 3)):
                calls.write_text('')
                link = 'https://github.com/example/repo/actions/runs/123/job/1'
                row = f'{bucket}\tbuild\t{link}' if bucket else ''
                # A ready PR whose green run started before the ready event and skipped no job.
                checks = [{'bucket': bucket, 'name': 'build', 'link': link, 'isRequired': True, 'runId': 123,
                           'runCreatedAt': '2026-11-30T09:00:00Z', 'conclusion': None}] if bucket else []
                snapshot = {'url': 'https://github.com/example/repo/pull/123', 'baseRefName': 'main',
                            'headRefOid': 'abc123', 'isDraft': False, 'mergeable': 'MERGEABLE',
                            'mergeStateStatus': 'CLEAN',
                            'readyAt': '2026-11-30T10:00:00Z', 'rollupState': None, 'checks': checks,
                            'suites': []}
                env = {key: value for key, value in os.environ.items() if key != 'PR_STATE_SOURCE'}
                env.update({'PR_STATE_CMD': str(reader), 'CALLS': str(calls), 'SNAPSHOT': json.dumps(snapshot)})
                result = subprocess.run(
                    ['bash', str(SHIP / 'skills/ship/scripts/watch-checks.sh'), '123', '0', '0'],
                    env=env, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                # One poll: one live snapshot read and one required-context read. A pass adds one required-context
                # read past the cache.
                self.assertEqual(calls.read_text().splitlines(), ['snapshot 123', 'required example/repo main'] + (
                    ['PR_STATE_SOURCE=github required example/repo main'] if expected == 0 else []))
                if bucket in ('pass', 'fail', 'cancel'):
                    self.assertEqual(result.stdout, 'head abc123\n' + row + '\n')

    def test_all_coordinators_carry_quota_and_lock_rules(self):
        reference = SHIP / 'skills/ship/references/ci-and-locks.md'
        text = reference.read_text()
        pr_state = (SHIP / 'skills/ship/references/pr-state.md').read_text()
        for phrase in (
            'BetterCoding server cache', 'A wait passes its own start time as `<t>`',
            'reads are live until one succeeds', 'polls are live until one read succeeds',
            'A single snapshot (`<PR> 0 0`) is always live', '`threads.sh`: always live',
            '`polled_at` is at or after `<t>`, at most 180 seconds old',
            'polled at or after `<t>` and at most 60 seconds ago',
            '`PR_STATE_SOURCE=github` skips the server cache, the [host-wide cache](#host-wide-cache) '
            'and the required-context cache',
            'classic protection', 'active rulesets', 'the rules a non-admin sees',
            'keeps the list for one hour',
        ):
            self.assertIn(phrase, pr_state)
        sources = pr_state.split('## Sources\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('`snapshot` reads live GitHub', sources)
        self.assertIn('`watch-checks.sh`, also through `gh-wait checks`: polls are live until one read succeeds, '
                      "and every later poll passes the script's start time. A single snapshot (`<PR> 0 0`) is always live.", sources)
        self.assertIn('`threads.sh`: always live.', sources)
        for phrase in (
            'GraphQL', '`pr_state.py`', '](pr-state.md)', '](pr-state.md#sources)',
            '](pr-state.md#host-wide-cache)', '](pr-state.md#required-contexts)',
            'Waits read every 300 seconds',
            'gh run watch', 'check-runs loop', 'job polling',
            'repeated status comments', 'once per failure',
            'gh run view <run-id> --log-failed', '/mq/queue',
            '## Flaky guard lock', 'Within test admission',
            "writers run the repository's flaky-pattern guard directly",
            'keep its own lock and bound',
            'Never wrap the guard in an outer `flock` or delete its lock file.',
            'blocker',
            'one CI reader at a time', 'completion-gate reads',
            'skills/ship/SKILL.md', 'exempt',
        ):
            self.assertIn(phrase, text)
        for path in POLICY_PATHS:
            with self.subTest(path=path):
                link = '../ship/references/ci-and-locks.md' if path.name == 'SKILL.md' else '../skills/ship/references/ci-and-locks.md'
                self.assertIn(f']({link})', path.read_text())
        pipeline = (SHIP / 'skills/ship/references/pipeline.md').read_text()
        slices = pipeline.split('## 3. Slices', 1)[1].split('\n## ', 1)[0]
        self.assertIn('every writer brief that can run the flaky-pattern guard', slices)
        self.assertIn('ci-and-locks.md#flaky-guard-lock', slices)
        push = pipeline.split('## 9. Push and PR', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Apply the [writer brief rules](#3-slices) to every writer dispatched here.', push)
        for path in POLICY_PATHS[:2]:
            with self.subTest(driver=path):
                self.assertIn(
                    'Apply [CI reads and flaky guard locks](../skills/ship/references/ci-and-locks.md) '
                    'during polling and guard execution.', path.read_text(),
                )
        babysit = POLICY_PATHS[2].read_text().split('## One round', 1)[1]
        self.assertIn('/skills/ship/scripts/pr_state.py" snapshot <PR>', babysit)
        self.assertIn('](../ship/references/pr-state.md)', babysit)
        self.assertIn('](pr-state.md)', pipeline.split('## 10. Babysit', 1)[1].split('\n## ', 1)[0])


if __name__ == '__main__':
    unittest.main()

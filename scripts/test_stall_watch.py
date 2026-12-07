import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

WATCH = Path(__file__).resolve().parents[1] / 'plugins/ship/skills/ship/scripts/stall-watch'


class StallWatchTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(dir=os.environ.get('TMPDIR'), prefix='stall watch '))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.folder)])
        self.transcript = self.folder / 'agent.jsonl'
        self.transcript.write_text('{}\n')
        self.output = self.folder / 'task.output'
        self.output.symlink_to(self.transcript)

    def watch(self, path):
        env = dict(os.environ, STALL_WATCH_TIMEOUT='0')
        return subprocess.run(['bash', str(WATCH), str(path)], env=env, capture_output=True, text=True, timeout=30)

    def age(self, path, seconds, link=False):
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp), follow_symlinks=not link)

    def test_a_transcript_with_no_write_for_15_minutes_is_a_stall(self):
        self.age(self.transcript, 901)
        result = self.watch(self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('no write to', result.stdout)

    def test_the_watch_reads_the_transcript_behind_the_symlink(self):
        self.age(self.output, 5000, link=True)
        self.assertEqual(self.watch(self.output).returncode, 3)

    def test_a_helper_that_ended_its_turn_is_finished_not_stalled(self):
        final = {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Verdict: no findings.'}]}}
        call = {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Bash', 'input': {}}]}}
        for entries, code in (([call, final], 4), ([final, call], 0), ([final, {'type': 'user', 'message': {}}], 0)):
            with self.subTest(last=entries[-1]['type'], code=code):
                self.transcript.write_text(''.join(json.dumps(entry) + '\n' for entry in entries))
                self.age(self.transcript, 901)
                result = self.watch(self.output)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual('Verdict: no findings.' in result.stdout, code == 4)

    def test_an_unreadable_path_is_not_a_stall(self):
        self.transcript.unlink()
        result = self.watch(self.output)
        self.assertEqual(result.returncode, 2)
        self.assertIn('cannot read', result.stderr)


class HelperCloseTests(unittest.TestCase):
    def test_every_driver_doc_and_brief_carries_the_helper_close_rule(self):
        plugins = WATCH.parents[4]
        section = (plugins / 'ship/skills/ship/references/ci-and-locks.md').read_text().split(
            '\n## Helper close\n', 1)[1].split('\n## ', 1)[0]
        for rule in ('TaskStop refuses a completed helper', 'before its final report', 'no follow-up',
                     'read ListAgents', 'reuse until its last task', 'At each wake', 'exit 4 counts as the final report',
                     'skills/ship/scripts/stall-watch', 'gets no stall watch'):
            with self.subTest(rule=rule):
                self.assertIn(rule, section)
        self.assertIn("When it answers the brief's return contract, take it as the final report",
                      (plugins / 'ship/skills/ship/references/ci-and-locks.md').read_text())
        line = 'End every background job you started before your final report, then end your turn.\n'
        safety = (plugins / 'ship/skills/ship/references/owner-decisions.md').read_text().split(
            '## Helper standing request\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        template = (plugins / 'chief/skills/run/references/dispatch.md').read_text().split(
            '## Brief template\n', 1)[1].split('```text\n', 1)[1].split('\n```', 1)[0]
        for name, text in (('safety block', safety + '\n'), ('brief template', template + '\n')):
            with self.subTest(brief=name):
                self.assertIn(line, text)
        for name, link in (('ship/agents/driver.md', '](../skills/ship/references/ci-and-locks.md#helper-close)'),
                           ('ship/agents/driver--sol.md', '](../skills/ship/references/ci-and-locks.md#helper-close)'),
                           ('ship/skills/ship/SKILL.md', '](references/ci-and-locks.md#helper-close)'),
                           ('ship/skills/babysit/SKILL.md', '](../ship/references/ci-and-locks.md#helper-close)'),
                           ('ship/skills/panel/SKILL.md', '](../ship/references/ci-and-locks.md#helper-close)'),
                           ('ship/skills/review/SKILL.md', '](../ship/references/ci-and-locks.md#helper-close)'),
                           ('chief/skills/run/SKILL.md', '`skills/ship/references/ci-and-locks.md` Helper close section')):
            with self.subTest(driver=name):
                self.assertIn(link, (plugins / name).read_text())


if __name__ == '__main__':
    unittest.main()

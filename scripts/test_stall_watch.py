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

    def test_an_unreadable_path_is_not_a_stall(self):
        self.transcript.unlink()
        result = self.watch(self.output)
        self.assertEqual(result.returncode, 2)
        self.assertIn('cannot read', result.stderr)


if __name__ == '__main__':
    unittest.main()

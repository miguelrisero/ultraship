"""The documented optional Neon seat command passes the ship hook for a driver."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ultraship_neon', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)


class NeonSeatRouteTests(unittest.TestCase):
    def test_documented_command_is_allowed_for_a_driver(self):
        text = (ROOT / 'plugins/ship/skills/ship/references/neon-seat.md').read_text()
        command = text.split('```bash\n', 1)[1].split('```', 1)[0].strip()
        for placeholder, value in (
            ('<wrapper>', '/home/u/.claude/plugins/cache/better-plugin/council/1.4.0/skills/council/scripts/agy-seat.sh'),
            ('<workspace-root>', '/w'), ('<seat-dir>', '/w/.scratch/neon/high-1'),
            ('<brief-file>', '/w/.scratch/neon/high-1.brief.md'), ('<readable paths...>', '/w/repo /w/.scratch/plan.md'),
        ):
            self.assertIn(placeholder, command)
            command = command.replace(placeholder, value)
        for agent_type in ('ship:driver', 'ship:driver--sol', ''):
            with self.subTest(agent_type=agent_type):
                output = io.StringIO()
                payload = {'agent_type': agent_type, 'tool_name': 'Bash', 'cwd': '/w/repo',
                           'tool_input': {'command': command, 'run_in_background': True}}
                with contextlib.redirect_stdout(output), contextlib.suppress(SystemExit):
                    ultraship.pre(payload)  # deny() prints its decision, then exits 0
                decision = json.loads(output.getvalue() or '{"hookSpecificOutput": {}}')['hookSpecificOutput']
                self.assertNotEqual(decision.get('permissionDecision'), 'deny', decision)


if __name__ == '__main__':
    unittest.main()

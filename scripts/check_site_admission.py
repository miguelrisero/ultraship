"""Opt-in native admission rehearsal. Supply the harness's decision-only callback to main.

The callback receives a Bash event, the plugin root, session grants and skill grants.
It must return allow, ask or deny without executing the event. Never use user settings.
The offline plugin suite checks the grants, hook and decision matrix with local fixtures.
Stub decisions exercise this rehearsal without providing native admission evidence.
"""
import importlib.util
from pathlib import Path
import sys

SHIP = Path(__file__).resolve().parents[1] / 'plugins/ship'
COMMAND = 'python3 -I -B "${CLAUDE_PLUGIN_ROOT}/scripts/site.py"'
PROBES = (COMMAND, COMMAND + ' extra', 'python3 other.py')
ROUTES = {
    'ship': ('full', 'light'),
    'babysit': ('direct', 'delegated'),
    'review': ('default', 'simplify', '--fix'),
    'panel': ('light', 'design', 'high', 'final', 'custom'),
}
DRIVERS = ('driver', 'driver--astra', 'driver--sol')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


frontmatter = load('check_plugins', Path(__file__).with_name('check-plugins.py')).frontmatter


def routes():
    for skill, modes in ROUTES.items():
        text = (SHIP / 'skills' / skill / 'SKILL.md').read_text()
        for mode in modes:
            yield skill, mode, '', text
    for driver in DRIVERS:
        yield 'ship', driver, 'ship:' + driver, (SHIP / 'skills/ship/SKILL.md').read_text()


def event(agent, command):
    return {'hook_event_name': 'PreToolUse', 'agent_type': agent, 'tool_name': 'Bash',
            'tool_input': {'command': command}, 'cwd': str(SHIP)}


def main(evaluate=None):
    if not callable(evaluate):
        print('native permission evaluator unavailable', file=sys.stderr)
        return 1
    failed = False
    for skill, mode, agent, text in routes():
        grants = frontmatter(text).get('allowed-tools', '')
        inherited = ['Bash'] if skill == 'ship' else []
        for command in PROBES:
            decision = evaluate(event(agent, command), plugin_root=str(SHIP),
                                session_grants=inherited, skill_grants=grants.split(', ') if grants else [])
            print(skill, mode, command, decision)
            if decision not in ('allow', 'ask', 'deny') or ((decision == 'allow') != (
                    command == COMMAND or skill in ('ship', 'babysit'))):
                failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())

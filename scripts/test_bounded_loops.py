"""Every wait loop in plugin briefs and shell scripts carries a bound."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
LOOP = re.compile(r'(?:^|[;&|(`]\s*|\bthen\s+|\bdo\s+)(?:until\s|while\s+(?::|true)(?:\s|;|$))')
BOUND = re.compile(r'\btimeout\s+\d|#\s*bound:\s*\S')
FENCE = re.compile(r'^\s*(```|~~~)')
INLINE = re.compile(r'`([^`\n]+)`')


def code_lines(path, text):
    """Yield (line number, code text) for shell code in a plugin file."""
    if path.suffix == '.sh':
        for number, line in enumerate(text.splitlines(), 1):
            if not line.lstrip().startswith('#'):
                yield number, line
        return
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
        elif fenced:
            yield number, line
        else:
            for span in INLINE.findall(line):
                yield number, span


def unbounded(path, text):
    return [f'{path}:{number}: {code.strip()}' for number, code in code_lines(path, text)
            if LOOP.search(code) and not BOUND.search(code)]


class BoundedLoopTests(unittest.TestCase):
    def test_plugin_wait_loops_have_a_bound(self):
        found = []
        for path in sorted((ROOT / 'plugins').rglob('*')):
            if path.suffix in ('.md', '.sh') and path.is_file():
                found += unbounded(path.relative_to(ROOT), path.read_text(encoding='utf-8'))
        self.assertEqual(found, [], 'add `timeout <seconds>` or a `# bound: <reason>` comment')

    def test_matcher_flags_unbounded_loops_only(self):
        md = Path('brief.md')
        cases = {
            '```\nuntil gh pr checks 1; do sleep 60; done\n```': 1,
            '```\nwhile true; do sleep 5; done\n```': 1,
            '```\nwhile :; do x; done\n```': 1,
            'Run `until test -f out; do sleep 5; done` first.': 1,
            '```\ntimeout 600 bash -c \'until test -f out; do sleep 5; done\'\n```': 0,
            '```\nwhile :; do x; done # bound: deadline exits\n```': 0,
            '```\nwhile IFS= read -r line; do echo "$line"; done\n```': 0,
            'Keep lanes pending until the gate passes.': 0,
        }
        for text, count in cases.items():
            with self.subTest(text=text):
                self.assertEqual(len(unbounded(md, text)), count)
        self.assertEqual(len(unbounded(Path('s.sh'), 'while true; do :; done\n# until x; do\n')), 1)


if __name__ == '__main__':
    unittest.main()

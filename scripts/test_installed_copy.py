import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/ship/skills/ship/scripts'
PROBE = '#!/usr/bin/env bash\nset -euo pipefail\n. "$(dirname -- "${BASH_SOURCE[0]}")/installed-copy.sh"\necho "ran $0 $*"\n'


class InstalledCopyTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=os.environ.get('TMPDIR')))
        self.addCleanup(shutil.rmtree, self.home)
        self.cache = self.home / '.claude/plugins/cache/ultraship/ship'
        for version in ('1.0.0', '2.0.0'):
            self.copy(self.cache / version / 'skills/ship/scripts')

    def copy(self, scripts):
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPTS / 'installed-copy.sh', scripts)
        (scripts / 'probe').write_text(PROBE)
        (scripts / 'probe').chmod(0o755)
        return scripts / 'probe'

    def install(self, version):
        path = self.home / '.claude/plugins/installed_plugins.json'
        entry = {'scope': 'user', 'version': version, 'installPath': str(self.cache / version)}
        path.write_text(json.dumps({'version': 2, 'plugins': {'ship@ultraship': [entry]}}))

    def run_probe(self, probe):
        env = dict(os.environ, HOME=str(self.home))
        return subprocess.run([str(probe), 'a b', 'c'], env=env, capture_output=True, text=True, check=True)

    def test_an_older_cache_copy_runs_the_installed_copy_with_the_same_arguments(self):
        self.install('2.0.0')
        result = self.run_probe(self.cache / '1.0.0/skills/ship/scripts/probe')
        self.assertEqual(result.stdout, f'ran {self.cache.resolve()}/2.0.0/skills/ship/scripts/probe a b c\n')
        self.assertIn('the installed version', result.stderr)

    def test_the_installed_copy_runs_in_place(self):
        self.install('2.0.0')
        result = self.run_probe(self.cache / '2.0.0/skills/ship/scripts/probe')
        self.assertTrue(result.stdout.startswith(f'ran {self.cache}/2.0.0/'))
        self.assertEqual(result.stderr, '')

    def test_a_copy_runs_in_place_when_the_installed_copy_is_unknown_or_missing(self):
        old = self.cache / '1.0.0/skills/ship/scripts/probe'
        self.assertTrue(self.run_probe(old).stdout.startswith(f'ran {self.cache}/1.0.0/'))
        self.install('3.0.0')
        self.assertTrue(self.run_probe(old).stdout.startswith(f'ran {self.cache}/1.0.0/'))

    def test_an_older_cache_copy_runs_unchanged_when_the_installed_version_lacks_the_script(self):
        old = self.cache / '1.0.0/skills/ship/scripts/probe'
        before = self.run_probe(old)
        (self.cache / '2.0.0/skills/ship/scripts/probe').unlink()
        self.install('2.0.0')
        after = self.run_probe(old)
        self.assertEqual((after.stdout, after.stderr), (before.stdout, ''))
        self.assertEqual(after.stdout, f'ran {old} a b c\n')

    def test_a_checkout_copy_runs_in_place(self):
        self.install('2.0.0')
        probe = self.copy(self.home / 'repo/plugins/ship/skills/ship/scripts')
        self.assertTrue(self.run_probe(probe).stdout.startswith(f'ran {self.home}/repo/'))

    def test_long_running_scripts_source_the_installed_copy_check(self):
        for name in ('gh-wait', 'watch-checks.sh'):
            self.assertIn('/installed-copy.sh"\n', (SCRIPTS / name).read_text(), name)


if __name__ == '__main__':
    unittest.main()

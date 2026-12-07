import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/ship/skills/ship/scripts'
PROBE = '#!/usr/bin/env bash\nset -euo pipefail\n. "$(dirname -- "${BASH_SOURCE[0]}")/installed-copy.sh"\nprintf "%s\\n" "$0" "$@"\n'
ARGS = ['a b', 'c']


class InstalledCopyTests(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(dir=os.environ.get('TMPDIR')))
        self.addCleanup(shutil.rmtree, base)
        self.home = base / 'a home'
        self.cache = self.home / '.claude/plugins/cache/ultraship/ship'
        for version in ('1.0.0', '2.0.0'):
            self.copy(self.cache / version / 'skills/ship/scripts')

    def copy(self, scripts):
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPTS / 'installed-copy.sh', scripts)
        (scripts / 'probe').write_text(PROBE)
        (scripts / 'probe').chmod(0o755)
        return scripts / 'probe'

    def probe(self, version, cache=None):
        return (cache or self.cache) / version / 'skills/ship/scripts/probe'

    def install(self, version, cache=None, scope='user', text=None):
        cache = cache or self.cache
        entry = {'scope': scope, 'version': version, 'installPath': str(cache / version)}
        text = json.dumps({'version': 2, 'plugins': {'ship@ultraship': [entry]}}) if text is None else text
        (cache.parents[2] / 'installed_plugins.json').write_text(text)

    def run_probe(self, probe):
        env = dict(os.environ, HOME=str(self.home))
        env.pop('SHIP_INSTALLED_COPY', None)
        return subprocess.run([str(probe), *ARGS], env=env, capture_output=True, text=True, check=True, timeout=30)

    def assertRanInPlace(self, probe):
        result = self.run_probe(probe)
        self.assertEqual((result.stdout.splitlines(), result.stderr), ([str(probe), *ARGS], ''))

    def assertRanInstalled(self, probe, installed_root):
        result = self.run_probe(probe)
        self.assertEqual(result.stdout.splitlines(), [str(installed_root.resolve() / 'skills/ship/scripts/probe'), *ARGS])
        self.assertEqual(result.stderr.count('the installed version'), 1, result.stderr)

    def test_an_older_cache_copy_runs_the_installed_copy_with_the_same_arguments(self):
        self.install('2.0.0')
        self.assertRanInstalled(self.probe('1.0.0'), self.cache / '2.0.0')

    def test_the_installed_copy_runs_in_place(self):
        self.install('2.0.0')
        self.assertRanInPlace(self.probe('2.0.0'))

    def test_a_copy_runs_in_place_without_a_readable_user_scope_install(self):
        self.assertRanInPlace(self.probe('1.0.0'))
        for kwargs in ({'version': '3.0.0'}, {'version': '2.0.0', 'scope': 'project'},
                       {'version': '2.0.0', 'text': '{not json'}):
            self.install(**kwargs)
            self.assertRanInPlace(self.probe('1.0.0'))

    def test_an_older_cache_copy_runs_unchanged_when_the_installed_version_lacks_the_script(self):
        self.probe('2.0.0').unlink()
        self.install('2.0.0')
        self.assertRanInPlace(self.probe('1.0.0'))

    def test_a_checkout_copy_runs_in_place(self):
        self.install('2.0.0')
        self.assertRanInPlace(self.copy(self.home / 'repo/plugins/ship/skills/ship/scripts'))

    def test_a_copy_uses_the_install_record_of_its_own_config_directory(self):
        other = self.home / '.claude-b/plugins/cache/ultraship/ship'
        for version in ('1.0.0', '2.0.0'):
            self.copy(other / version / 'skills/ship/scripts')
        self.install('1.0.0')
        self.install('2.0.0', other)
        self.assertRanInPlace(self.probe('2.0.0', other))
        self.assertRanInstalled(self.probe('1.0.0', other), other / '2.0.0')

    def test_a_script_runs_the_installed_copy_at_most_once(self):
        self.copy(self.cache / '3.0.0/skills/ship/scripts')
        shutil.rmtree(self.cache / '2.0.0/skills')
        (self.cache / '2.0.0/skills').symlink_to(self.cache / '3.0.0/skills')
        self.install('2.0.0')
        self.assertRanInstalled(self.probe('1.0.0'), self.cache / '2.0.0')

    def test_long_running_scripts_source_the_installed_copy_check(self):
        for name in ('gh-wait', 'watch-checks.sh', 'stall-watch'):
            self.assertIn('/installed-copy.sh"\n', (SCRIPTS / name).read_text(), name)


if __name__ == '__main__':
    unittest.main()

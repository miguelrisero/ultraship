"""Shell obfuscation cases used by the merge comment gate."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('ultraship_thread_scope', ROOT / 'plugins/ship/hooks/ultraship.py')
ultraship = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ultraship)

class ShellObfuscationTests(unittest.TestCase):
    def test_obfuscation_check_reads_a_command_substitution_as_one_word(self):
        for command in ('t=$(bash $S/x.sh); echo $t', 'echo "$(gh pr view 7 --json url)"', 'n=$(wc -l < $F) && echo $n'):
            with self.subTest(command=command):
                self.assertFalse(ultraship.obfuscated_shell(command))
        for command in ("a='(' $X", 'a=\\( $X', 'a="(" $X', 'A=$(foo) $CMD', 'x=$($CMD args)', 'y=$(a $($CMD))',
                        '$(printf gh) api graphql', 'X=1 $CMD', 'G=gh; $G api graphql', "$'\\x67\\x68' api",
                        'echo $( $CMD )', "echo $(A=')' $CMD)", 'echo $(A=\\) $CMD)', 'echo $( "$Y" )', 'x=${X:-$( $Y )}'):
            with self.subTest(command=command):
                self.assertTrue(ultraship.obfuscated_shell(command))

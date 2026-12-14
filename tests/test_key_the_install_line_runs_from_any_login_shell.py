"""Plain words and one pipe parse alike in bash, zsh, fish and csh. Parentheses start a
command substitution in fish and ! can wake csh's history expansion.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_a_new_install_starts_at_what_passed import install_line, serve_get_sh


class TheInstallLineRunsFromAnyLoginShell(unittest.TestCase):
    def test_one_plain_pipeline_runs_the_installer(self):
        line = install_line()
        command = r"[A-Za-z0-9_:./-]+(?: [A-Za-z0-9_:./-]+)*"
        self.assertRegex(line, rf"^{command} \| {command}$")
        with Home() as home:
            serve_get_sh(home)
            (home.path / "agentkit/.git").mkdir(parents=True)
            home.write("agentkit/install.sh", "#!/bin/sh\necho installed\n").chmod(0o755)
            done = home.run("bash", "-c", line)
            self.assertEqual((done.code, done.out), (0, "installed\n"), done.err)


if __name__ == "__main__":
    unittest.main(verbosity=2)

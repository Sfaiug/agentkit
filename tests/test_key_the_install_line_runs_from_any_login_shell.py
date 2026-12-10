"""README.md's install line runs from whatever login shell a stranger pastes it into: one
`bash -c` and a single-quoted script, which bash, zsh, fish and csh alike hand to bash unchanged.

Seen 10 Dec 2026 on Debian 13 with fish as the login shell: the bare line's `( … )` stopped at
fish's "command substitutions not allowed in command position" and installed nothing.  Inside
the quotes, no `'` may end them early and no `!` may wake csh's history expansion.
"""

import shlex
import unittest

from test_a_new_install_starts_at_what_passed import install_line


class TheInstallLineRunsFromAnyLoginShell(unittest.TestCase):
    def test_the_line_is_one_script_handed_to_bash(self):
        line = install_line()
        words = shlex.split(line)
        self.assertEqual(words[:2], ["bash", "-c"], line)
        self.assertEqual(line, f"bash -c '{words[2]}'" if len(words) == 3 else None)
        self.assertNotIn("!", words[2])


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""ak's version is how many commits its checkout's history holds, then its date: `Version 3 ·
2026-09-29` under `c`, and the same in `ak update --dry-run`.  Each change merged to main is one
commit, so the number goes up by one with each and a higher one is the newer ak; a history cut
short, a shallow clone, or one git cannot read through, cannot be counted and says its date alone,
never a number that is wrong.  A checkout whose config asks for its log in UTF-16 reads the same.
No line holds the commit's hash, which nobody reads.  `c` is drawn before git has answered, its
last line `Version` alone till then, and a new session's models ask git nothing.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) and run
from outside through tests/fixtures/akbin.py, its ~/agentkit a repository this test makes and
its harness a fake of tests/fixtures/fakeadapter.py; this test fails against `/bin/false`.
"""

import os
import re
import shlex
import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SYSTEM, Home
from fixtures.akterm import Terminal

DAY = "2026-09-29T12:00:00+0000"
# git, but a history it has counted is completed right after, as `fetch --unshallow` would while
# ak reads its version: a count taken of a history cut short is never shown, however it then reads
COMPLETES = ('#!/bin/sh\n{git} "$@" || exit\n'
             '[ "$3 $4" != "rev-list --count" ] || exec {git} -C "$2" fetch -q --unshallow\n')
# git, but the version's date, asked first, is noted in `asked` and comes once `answer` is there,
# a failure where that says so
HELD = ('#!/bin/sh\ncase "$*" in *--format=%cs*) echo >>{root}/asked\n'
        'until [ -e {root}/answer ]; do sleep .05; done; . {root}/answer;; esac\nexec {git} "$@"\n')


class Checkout(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, {"fable": "claude"})
        fakeadapter.install(self.home, claude="pass")
        self.checkout = self.home.path / "agentkit"
        self.git("init", "-q", str(self.checkout))
        for _ in range(3):
            self.commit()

    def git(self, *args):
        done = self.home.run("git", *args, env={"GIT_AUTHOR_DATE": DAY, "GIT_COMMITTER_DATE": DAY})
        self.assertEqual(done.code, 0, done.err)
        return done.out.strip()

    def commit(self):
        self.git("-C", str(self.checkout), "commit", "-q", "--allow-empty", "-m", "change")

    def real_git(self):
        return shlex.quote(shutil.which("git", path=os.pathsep.join(SYSTEM)))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class VersionIsANumber(Checkout):
    def version(self, menu):
        """The version line `c` shows, back on the main screen after."""
        menu.keys("c", "Tab", "Tab")
        screen = menu.wait(lambda screen: "Version " in screen)
        menu.keys("Escape")
        menu.wait(lambda screen: "Version " not in screen and "c config" in screen)
        return next(line.strip() for line in screen.splitlines() if "Version " in line)

    def test_the_version_counts_the_commits_and_a_history_cut_short_says_its_date(self):
        menu = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        menu.wait("c config")
        self.assertEqual(self.version(menu), "Version 3 · 2026-09-29")
        done = self.home.ak("update", "--dry-run")
        self.assertEqual(done.code, 0, done.out + done.err)
        said = [line for line in done.out.splitlines() if line.startswith("update: agentkit")]
        self.assertEqual(len(said), 1, done.out)
        self.assertTrue(said[0].startswith("update: agentkit 3 · 2026-09-29: "), said)

        self.commit()
        self.assertEqual(self.version(menu), "Version 4 · 2026-09-29")

        full = self.home.root / "full"
        self.checkout.rename(full)
        self.git("clone", "-q", "--depth", "1", full.as_uri(), str(self.checkout))
        self.home.fake("git", COMPLETES.format(git=self.real_git()))
        self.assertEqual(self.version(menu), "Version 2026-09-29")

    def test_a_log_in_utf16_reads_the_same_and_a_history_git_cannot_count_says_its_date(self):
        menu = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        menu.wait("c config")
        self.git("-C", str(self.checkout), "config", "i18n.logOutputEncoding", "UTF-16")
        self.assertEqual(self.version(menu), "Version 3 · 2026-09-29")

        first = self.git("-C", str(self.checkout), "rev-list", "--max-parents=0", "HEAD")
        (self.checkout / ".git" / "objects" / first[:2] / first[2:]).unlink()
        self.assertEqual(self.version(menu), "Version 2026-09-29")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DrawnBeforeGitAnswers(Checkout):
    def setUp(self):
        super().setUp()
        self.asked, self.answer = self.home.root / "asked", self.home.root / "answer"
        self.home.fake("git", HELD.format(root=shlex.quote(str(self.home.root)),
                                          git=self.real_git()))
        self.addCleanup(self.answer.touch)
        self.menu = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        self.menu.wait("c config")

    def opened(self, answer):
        """`c`'s lines under its header before git answered, and once it has said `answer`."""
        def drawn(line):
            screen = self.menu.wait(lambda screen: "esc back" in screen and any(
                re.fullmatch(line, one.strip()) for one in screen.splitlines()))
            return [one.rstrip() for one in screen.splitlines()[1:]]
        self.menu.keys("c", "Tab", "Tab")
        before = drawn("Version")
        self.menu.wait(lambda _: self.asked.exists())
        whole = self.answer.with_suffix(".new")     # renamed in, so git never reads it part written
        whole.write_text(answer)
        whole.replace(self.answer)
        return before, drawn("Version .+")

    def test_the_version_lands_with_no_key_and_moves_no_line_asked_once_a_visit(self):
        before, after = self.opened("")
        self.assertEqual([line.replace("Version 3 · 2026-09-29", "Version") for line in after],
                         before)
        self.menu.keys("Down", "Enter", "Escape", "Up")
        self.menu.wait("Version 3 · 2026-09-29")
        self.assertEqual(self.asked.read_text(), "\n")

    def test_what_git_cannot_say_reads_a_question_mark(self):
        self.assertIn("  Version ?", self.opened("exit 1")[1])

    def test_a_new_sessions_models_ask_git_nothing_and_say_no_version(self):
        self.menu.keys("n")
        self.menu.wait("tab models")
        self.menu.keys("Tab")
        screen = self.menu.wait(lambda screen: "↑↓←→ move" in screen and "esc back" in screen)
        self.assertNotIn("Version", screen)
        self.assertFalse(self.asked.exists())


if __name__ == "__main__":
    unittest.main()

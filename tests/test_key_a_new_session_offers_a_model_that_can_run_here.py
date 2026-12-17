"""A new seat keeps its marked default orchestrator even when its harness's program is missing
and another model's is installed: `ak orch NAME --dry-run` and Enter on `n` refuse the missing
default instead of falling back to another model, while with every program installed the default
is offered and starts.

Black-box: the program `AK_BIN` names runs from outside (tests/fixtures/akbin.py), its menu on a
terminal of tests/fixtures/akterm.py, its harnesses tests/fixtures/fakeadapter.py's; Claude's
program is missing once its manifest names it at a path where nothing is, so no Claude the host
installed stands in for it.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

ROW_KEYS = "  ⏎ start   tab models   esc back"
NAMED = 'version = ["claude", '     # the program claude.toml's [update] runs


class OffersWhatRunsHere(unittest.TestCase):
    """opus, on claude, orchestrates by default; astra, on codex, is the other model."""

    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, ["opus", "astra"])
        self.shipped = self.fakes["claude"].manifest.read_text()
        self.assertEqual(self.shipped.count(NAMED), 1, "the shipped claude.toml's [update] changed")

    def name_claude(self, program):
        """Claude's manifest names `program` as the program its harness runs."""
        self.fakes["claude"].manifest.write_text(
            self.shipped.replace(NAMED, f"version = [{fakeadapter.toml(str(program))}, "))

    def uninstall_claude(self):
        self.name_claude(self.home.root / "gone" / "claude")

    def picked(self):
        """The line `ak orch fix-api --dry-run` names the orchestrator on."""
        done = self.home.ak("orch", "fix-api", "--dry-run")
        self.assertEqual(done.code, 0, done.out + done.err)
        return next(line for line in done.out.splitlines() if line.startswith("orch: "))

    def test_a_dry_run_refuses_the_default_whose_program_is_missing(self):
        self.uninstall_claude()
        done = self.home.ak("orch", "fix-api", "--dry-run")
        self.assertEqual(done.code, 2, done.out + done.err)
        self.assertIn("opus: claude is not installed", done.err)

    def test_a_program_it_may_not_reach_or_name_is_not_installed(self):
        hidden = self.home.root / "hidden"
        hidden.mkdir(mode=0)        # a directory this user may not search
        self.addCleanup(hidden.chmod, 0o700)
        for program in (hidden / "claude", f"{self.home.bin / 'claude'}\0", "claude\0"):
            with self.subTest(program=program):
                self.name_claude(program)
                done = self.home.ak("orch", "fix-api", "--dry-run")
                self.assertEqual(done.code, 2, done.out + done.err)
                self.assertIn("opus: claude is not installed", done.err)

    def test_with_every_program_installed_the_default_is_offered(self):
        line = self.picked()
        self.assertTrue(line.startswith("orch: opus ("), line)
        self.assertNotIn("skipped", line)

    def menu_row(self):
        """The new seat's row `n` makes on the menu, and the menu."""
        menu = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        menu.wait("esc leave")
        menu.keys("n")
        rows = menu.wait(ROW_KEYS).splitlines()
        return next(row for row in rows if row.startswith("›")), menu

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_n_keeps_the_default_whose_program_is_missing_and_enter_refuses_it(self):
        self.uninstall_claude()
        row, menu = self.menu_row()
        self.assertRegex(row, r" Opus 5\.5 \w+ +new$")
        menu.type("fix-api")
        menu.keys("Enter")
        menu.wait(lambda _: "opus: claude is not installed" in " ".join(menu.screen(copied=True).split()))
        self.assertFalse((self.home.path / ".agentkit/state/session-fix-api.json").exists())

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_n_offers_the_default_with_every_program_installed(self):
        row, _ = self.menu_row()
        self.assertRegex(row, r" Opus 5\.5 \w+ +new$")


if __name__ == "__main__":
    unittest.main()

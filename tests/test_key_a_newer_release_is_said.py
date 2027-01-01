"""The main screen names a marked model's newer release and whose list on `c` has it."""

import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_models_page_newest_release import MAIN_KEYS, key_line, ticks

OLD = "claude-nova-2\tNova 2\thigh\n"
NEW = "claude-nova-3\tNova 3\thigh\n"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ANewerReleaseIsSaid(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fake = fakeadapter.install(self.home, claude="pass")["claude"]
        self.fake.answer("models", OLD + NEW)
        akconfig.write(self.home, {"nova": {"harness": "claude", "model": "claude-nova-2",
                                           "label": "Nova 2"}}, workers=["nova"])

    def open_list(self, shown=lambda rows: "□ Nova 3" in rows):
        term = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        term.wait(lambda s: key_line(s) == MAIN_KEYS)
        term.keys("c")
        term.drop("Claude Code")
        return term, ticks(term.wait(lambda s: shown(ticks(s))))

    def main_screen(self, term):
        term.keys("Escape")
        term.wait(lambda s: "│" not in s)
        term.keys("Escape")
        return term.wait(lambda s: key_line(s) == MAIN_KEYS)

    def test_owner_switches(self):
        before = akconfig.read(self.home)
        term, rows = self.open_list()
        self.assertEqual(rows, ["■ Nova 2", "□ Nova 3"])
        self.assertRegex(self.main_screen(term), r"Nova 2[^\n]*Nova 3  c then Claude Code")
        self.assertEqual(akconfig.read(self.home), before)

        term.keys("Escape")
        self.assertEqual(term.exit_code(), 0)
        term, _ = self.open_list()
        term.keys("Down", "Space")
        term.wait(lambda s: "■ Nova 3" in ticks(s))
        # Mark Nova 3 for all three roles before taking Nova 2 out.
        term.keys("Escape")
        term.wait(lambda s: "│" not in s)
        # Each mark is saved at once, and a save that takes a while lets go the keys typed over
        # it (menu._saving), so the next is pressed once the last shows.
        for marked, keys in enumerate((["Down"] * 2, ["Right", "Right"], ["Right", "Right"]), 1):
            term.keys(*keys, "Space")
            term.wait(lambda s: any("› Nova 3" in row
                                    and row.count("■") == marked for row in s.splitlines()))
        self.assertIn("│[■]Nova 2", term.drop("Claude Code"))
        term.keys("Space")
        term.wait(lambda s: ticks(s) == ["■ Nova 3"])
        self.assertNotIn("Nova 2", self.main_screen(term))
        cfg = akconfig.read(self.home)
        self.assertEqual([entry["model"] for entry in cfg["models"].values()], ["claude-nova-3"])
        name, = cfg["models"]
        self.assertEqual({k: cfg["defaults"][k] for k in ("orchestrator", "workers", "reviewers")},
                         {"orchestrator": name, "workers": [name], "reviewers": [name]})

    def test_a_fresh_listing_withdraws_the_notice(self):
        term, _ = self.open_list()
        self.main_screen(term)
        term.keys("Escape")
        self.assertEqual(term.exit_code(), 0)
        self.fake.answer("models", OLD)
        reads = len(self.fake.calls("models"))
        term = Terminal(self.home, env={"NO_COLOR": "1"})
        screen = term.wait(lambda s: key_line(s) == MAIN_KEYS)
        self.assertRegex(screen, r"Nova 2[^\n]*Nova 3")
        term.keys("Escape")
        self.assertEqual(term.exit_code(), 0)
        self.assertEqual(len(self.fake.calls("models")), reads)
        term, rows = self.open_list(lambda rows: rows == ["■ Nova 2"])
        self.assertNotIn("Nova 3", self.main_screen(term))

    def test_only_its_last_role_mark_matters(self):
        models = {"plain": {"harness": "claude"}, **akconfig.read(self.home)["models"]}
        akconfig.write(self.home, models, workers=["nova"], reviewers=["plain"])
        term, rows = self.open_list()
        self.assertIn("newer: Nova 3", self.main_screen(term))
        term.keys("Escape")
        self.assertEqual(term.exit_code(), 0)
        akconfig.write(self.home, models, workers=["plain"])
        term, rows = self.open_list()
        self.assertIn("■ Nova 2", rows)
        self.assertNotIn("newer: Nova 3", self.main_screen(term))


if __name__ == "__main__":
    unittest.main()

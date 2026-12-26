"""On new seats' `c`, a ticked model's efforts open in a list under it, where several can be ticked.
`c` on a pty (test_config_matrix's Screen) in a temporary HOME whose kept claude listing offers
what each test says, a file there refusing every save.  Offline."""

import json
import re
import unittest

from test_config_matrix import (CHILD, DOWN, ENTER, ESC, HAIKU, LEFT, REPO, RIGHT, SPACE, UP,
                                Screen, lit, row)
from agentkit import orch

ROLES = ("orchestrator", "executor", "reviewer")
TEXT = (REPO / "config.default.toml").read_text().replace(
    'model = "claude-opus-5-5"\neffort = "xhigh"', 'model = "claude-opus-5-5"\neffort = "high"', 1)
KEPT = CHILD.replace("usage.collect =", """
kept = config.STATE / "listings" / "claude"
kept.mkdir(parents=True, exist_ok=True)
(kept / "default.json").write_text(json.dumps({"models": [
    {"id": "claude-opus-5-5", "label": "Opus 5.5", "efforts": %s}]}))
config.catalog_now = lambda harness, cfg=None: config.catalog_held(harness, cfg)
def refusing(save):
    def saved(*args, **kwargs):
        if os.path.exists(os.path.join(os.environ["HOME"], "refuse")):
            raise config.Error("refused")
        return save(*args, **kwargs)
    return saved
config.save, config.change_session = refusing(config.save), refusing(config.change_session)
usage.collect =""", 1)
BUILDS = '\n[defaults.role_choices]\nexecutor = { opus = ["high", "xhigh"] }\n'
OFFERED = ("low", "medium", "high", "xhigh")


def listed(lines):
    """The open list under Opus, joined: its role heading and choices; "" for none."""
    found = re.search(r"^  Opus 5\.5  ((?:orch|builds|reviews) .*(?:\n +[■□] .*)*)",
                      "\n".join(lines), re.M)
    return " ".join(found[1].split()) if found else ""


class Lists(unittest.TestCase):
    def open(self, text=TEXT, offered=OFFERED, session=None, child=KEPT, **kwargs):
        screen = Screen(self, session=session, text=text, child=child % json.dumps(offered), **kwargs)
        screen.frame()
        return screen

    def shows(self, screen, keys, shown):       # the list, however slow the save `keys` make
        return screen.press(keys, lambda lines: listed(lines) == shown)

    def ticks(self, screen):
        return {role: levels["opus"] for role, levels in
                screen.saved()["defaults"].get("role_choices", {}).items()}

    def click_on(self, screen, text, shown, at=0):
        """A click on cell `at` of `text`, on the first line showing it, and the list then."""
        col, number = next((line.index(text) + 1 + at, number)
                           for number, line in enumerate(screen.frame(), 1) if text in line)
        return self.shows(screen, f"\x1b[<0;{col};{number}M\x1b[<0;{col};{number}m".encode(), shown)


class OpenConfigEfforts(Lists):
    def test_two_efforts_ticked_in_each_role_are_there_when_opened_again(self):
        screen = self.open(TEXT + HAIKU)
        saved, start = screen.saved(), screen.frame()
        lines = screen.through(DOWN + RIGHT)            # Opus's orch effort
        for number, (role, head) in enumerate(zip(ROLES, orch.ROLE_HEADS), 1):
            self.assertIn("⏎ efforts", lines[-1])
            lines = screen.through(ENTER)
            self.assertEqual(listed(lines), f"{head} □ low □ medium ■ high □ xhigh")
            self.assertEqual(lines.lit, (row(lines, "opus")[0], "■"))    # right under its row
            # the last one ticked takes the model out, but the last orchestrator stays
            self.assertEqual(re.findall("␣ [a-z]+", lines[-1]),
                             [] if role == "orchestrator" else ["␣ mark"])
            both = f"{head} □ low □ medium ■ high ■ xhigh"
            self.shows(screen, RIGHT + SPACE, both)
            lines = screen.through(ESC)
            self.assertEqual((listed(lines), lit(lines, "opus")), ("", "xhigh"))
            self.assertEqual(row(lines, "opus")[1].count("high + xhigh"), number)
            self.assertNotIn("␣", lines[-1])            # several: no one level to step
            self.assertEqual(self.ticks(screen)[role], ["high", "xhigh"])
            lines = screen.through(SPACE)               # it opens them, both ticked
            self.assertEqual(listed(lines), both)
            lines = screen.through(ESC + LEFT + ENTER)       # on its mark
            self.assertEqual(listed(lines), both)
            lines = screen.through(ESC + RIGHT * 3)
        self.assertEqual(self.ticks(screen), dict.fromkeys(ROLES, ["high", "xhigh"]))
        self.assertEqual(screen.saved()["models"], saved["models"])
        for name in ("fable", "astra", "haiku"):        # each cell, wherever its column now is
            self.assertEqual(row(lines, name)[1][1:].split(), row(start, name)[1][1:].split())
        screen.leave()
        again = self.open(screen.path.read_text())
        self.assertEqual(listed(again.through(DOWN + RIGHT + ENTER)),
                         "orch □ low □ medium ■ high ■ xhigh")
        again.through(ESC)
        again.leave()

    def test_by_mouse_at_40_columns(self):
        every = [*OFFERED, "max"]
        screen = self.open(TEXT + BUILDS + f"reviewer = {{ opus = {json.dumps(every)} }}\n", every,
                           cols=40, rows=60)
        before = screen.path.read_bytes()
        for text, at, shown in (
                ("high + xhigh", 0, "builds □ low □ medium ■ high ■ xhigh □ max"),
                ("high + xhigh", 8, "builds □ low □ medium ■ high ■ xhigh □ max"),
                ("5 efforts", 0, "reviews ■ low ■ medium ■ high ■ xhigh ■ max")):
            self.click_on(screen, text, shown, at)
            self.click_on(screen, text, "", at)     # folded again
        self.assertEqual(screen.path.read_bytes(), before)
        self.click_on(screen, "5 efforts", "reviews ■ low ■ medium ■ high ■ xhigh ■ max")
        self.click_on(screen, "■ medium", "reviews ■ low □ medium ■ high ■ xhigh ■ max", 3)
        self.assertEqual(self.ticks(screen), {"executor": ["high", "xhigh"],
                                              "reviewer": ["low", "high", "xhigh", "max"]})
        screen.through(ESC)
        screen.leave()

    def test_a_click_on_the_word_opens_and_one_on_its_bar_takes_that_level(self):
        screen = self.open()
        before = screen.path.read_bytes()
        line = row(screen.frame(), "opus")[1]
        bar = re.search(r"[━─]+ +high", line)[0]
        self.click_on(screen, bar, "orch □ low □ medium ■ high □ xhigh", len(bar) - 1)
        self.assertEqual(screen.path.read_bytes(), before)
        # still open, on what the cell now shows
        self.click_on(screen, bar, "orch □ low ■ medium □ high □ xhigh", 1)
        self.assertEqual(screen.saved()["models"]["opus"]["effort"], "medium")
        screen.through(ESC)
        screen.leave()

    def test_a_refused_save_leaves_the_ticks(self):
        screen = self.open()
        before = screen.path.read_bytes()
        lines = screen.through(DOWN + RIGHT * 3 + ENTER)
        self.assertEqual(listed(lines), "builds □ low □ medium ■ high □ xhigh")
        (screen.path.parent.parent / "refuse").touch()
        lines = screen.press(RIGHT + SPACE, lambda lines: "  config: refused" in lines)
        self.assertEqual(listed(lines), "builds □ low □ medium ■ high □ xhigh")
        self.assertEqual(screen.path.read_bytes(), before)
        screen.through(ESC)
        screen.leave()

    def test_the_list_is_one_row_that_stays_open_until_esc_or_its_model_is_unticked(self):
        screen = self.open()
        lines = screen.through(DOWN + RIGHT * 3 + ENTER + DOWN)
        self.assertEqual(lines.lit[0] + 1, row(lines, "astra")[0])
        self.assertTrue(listed(lines))
        lines = screen.through(UP)
        self.assertEqual(lines.lit, (row(lines, "opus")[0], "■"))       # back on the list
        lines = screen.through(DOWN + ESC)
        self.assertEqual((listed(lines), lit(lines, "opus")), ("", "high"))
        screen.through(ENTER + UP + LEFT)       # its builds mark
        self.assertEqual(lit(self.shows(screen, SPACE, ""), "opus"), "□")
        screen.leave()

    def test_an_effort_no_longer_listed_stays_ticked_and_can_be_unticked(self):
        screen = self.open(TEXT + BUILDS, ("low", "high"))
        lines = screen.through(DOWN + RIGHT * 3 + ENTER)
        self.assertEqual(listed(lines), "builds □ low ■ high ■ xhigh")
        lines = self.shows(screen, RIGHT + SPACE, "builds □ low ■ high")
        self.assertEqual(lines.lit, (row(lines, "opus")[0], "■"))       # back on one it lists
        self.assertEqual(self.ticks(screen), {"executor": ["high"]})
        screen.through(ESC)
        screen.leave()

    def test_one_effort_opens_nothing(self):
        lines = self.open(offered=("high",)).through(DOWN + RIGHT + ENTER)
        self.assertEqual((listed(lines), "⏎" in lines[-1]), ("", False))


if __name__ == "__main__":
    unittest.main(verbosity=2)

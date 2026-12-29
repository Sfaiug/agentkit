"""A short config page keeps the running model's status with its visible lines."""

import unittest

from test_config_matrix import CHILD, DOWN, ENTER, ESC, LEFT, RIGHT, UP, Screen, terminal

ONE = ["xhigh"]
TWO = ["high", "xhigh"]
WIDE = ["low", *TWO, "max"]


class FoldedInUse(unittest.TestCase):
    def screen(self, rows, builds=ONE, reviews=ONE, meter=False):
        choices = {"executor": {"fable": builds}, "reviewer": {"fable": reviews}}
        setup = f"""
from agentkit import watch
watch.token_standing = lambda: "claude worker token expires 2027-01-03 (in 18 days) " * 2
config.update_session(session, orchestrator="fable", back_to="astra", reviewers=["fable"],
                      continue_with={{"orchestrator": ["fable"]}}, role_choices={choices!r})
"""
        if meter:
            setup += """
week = {"name": "weekly_all", "used": 25, "window_secs": 604800}
(config.STATE / "usage.json").write_text(json.dumps({"providers": {"anthropic": {"meters": [week]}}}))
"""
        return Screen(self, workers=["fable"], cols=40, rows=rows,
                      child=CHILD.replace("usage.collect =", setup + "usage.collect ="))

    def check_page(self, lines, focus, *expected):
        self.assertEqual(lines.lit, focus, lines)
        self.assertTrue(all(terminal.cells(line) <= 40 for line in lines), lines)
        self.assertEqual([terminal.plain(line) for line in lines[2:lines.index("", 2)]
                          if not line.endswith(" more")],
                         list(expected), lines)

    def test_open_then_builds_and_reviews_with_and_without_the_pointer(self):
        screen = self.screen(12, TWO, TWO)
        self.check_page(screen.frame(), (3, "▒"), "› Fable 5.1", "orchestrates ▒ xhigh in use")
        shown = ("› Fable 5.1", "orchestrates ▒ xhigh", "builds ■ high, xhigh",
                 "reviews ■ high, xhigh in use")
        for at in (4, 5):
            self.check_page(screen.through(DOWN), (at, "■"), *shown)
            away = screen.press(b"\x1b[<35;1;1M", lambda lines: lines.lit is None)
            self.check_page(away, None, "Fable 5.1", *shown[1:])
        screen.leave()

    def test_up_keeps_the_status_on_the_following_role(self):
        for builds, steps in ((WIDE, 1), (TWO, 2)):
            with self.subTest(steps=steps):
                screen = self.screen(13, builds)
                screen.frame()
                build = "builds ■ " + ("low, high – max" if builds == WIDE else "high, xhigh")
                review = "reviews ■ xhigh in use"
                self.check_page(screen.through(DOWN * 2 + RIGHT), (3, "xhigh"), "› Fable 5.1", review)
                lines = screen.through(UP * steps)
                if steps == 1:
                    self.check_page(lines, (3, "max"), "› Fable 5.1 in use", build)
                    self.check_page(screen.through(LEFT * 2), (3, "■"), "› Fable 5.1 in use", build)
                else:
                    self.check_page(lines, (3, "xhigh"), "› Fable 5.1", "orchestrates ▒ xhigh in use")
                screen.leave()

    def test_meters_scroll_with_the_models_and_only_orch_has_room(self):
        screen = self.screen(16, WIDE, WIDE, meter=True)
        screen.frame()
        self.check_page(screen.through(DOWN * 2 + RIGHT), (5, "max"), "› Fable 5.1",
                        "orchestrates ▒ xhigh in use", "builds ■ low, high – max", "reviews ■ low, high – max")
        self.assertRegex(screen.through(UP * 9)[2], r"Claude .*75% left")
        screen.leave()

    def test_down_takes_the_next_role_even_when_the_wheel_hid_the_current_one(self):
        for rows, keys, role, cell in ((11, b"", "builds", "■"), (12, DOWN + RIGHT, "reviews", "max")):
            with self.subTest(rows=rows):
                screen = self.screen(rows, WIDE, WIDE)
                screen.frame()
                turned = screen.through(keys + b"\x1b[<65;5;5M")
                self.assertIsNone(turned.lit, turned)
                self.assertIn("› Fable 5.1", turned)
                lines = screen.through(DOWN)
                self.assertTrue(lines[2].startswith("› Fable 5.1"), lines)
                self.assertEqual(lines.lit, (3, cell), lines)
                self.assertEqual(lines[3].split()[0], role)
                screen.leave()

    def test_a_press_turns_the_page_to_the_status_on_its_own_line(self):
        screen = self.screen(12, WIDE, WIDE)
        screen.frame()
        self.check_page(screen.through(DOWN * 2 + RIGHT), (5, "max"), "› Fable 5.1",
                        "orchestrates ▒ xhigh in use", "builds ■ low, high – max", "reviews ■ low, high – max")
        self.check_page(screen.through(DOWN), None, "› Fable 5.1", "in use", "Opus 5.5", "orchestrates ○")
        self.assertEqual(screen.through(UP).lit, (5, "max"))
        self.assertIn("› Opus 5.5", screen.through(DOWN * 2))
        for role in ("reviews", "builds", "orchestrates"):
            lines = screen.through(UP)
            self.assertIn("› Fable 5.1", lines)
            self.assertEqual(lines[lines.lit[0]].split()[0], role)
        screen.leave()

    def test_a_list_dropped_open_leaves_the_status_beside_it(self):
        screen = self.screen(30, WIDE, WIDE)
        lines = screen.through(DOWN + RIGHT + ENTER)
        self.assertEqual([line.split() for line in lines if "in use" in line],
                         [["in", "use", "│", "■", "low", "│"]], lines)
        screen.through(ESC)
        screen.leave()


if __name__ == "__main__":
    unittest.main()

"""A short config page keeps the running model's status with its visible lines."""

import unittest

from test_config_matrix import CHILD, DOWN, LEFT, RIGHT, UP, Screen, terminal

ONE = ["xhigh"]
TWO = ["high", "xhigh"]
THREE = [*TWO, "max"]


class FoldedInUse(unittest.TestCase):
    def screen(self, rows, orch, builds=ONE, reviews=ONE, meter=False):
        choices = {"orchestrator": {"opus": ONE, "fable": orch},
                   "executor": {"fable": builds}, "reviewer": {"fable": reviews}}
        setup = f"""
from agentkit import watch
watch.token_standing = lambda: "claude worker token expires 2027-01-03 (in 18 days)"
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
        self.assertEqual([terminal.plain(line) for line in lines[2:lines.index("", 2)]],
                         list(expected), lines)

    def test_open_then_builds_and_reviews_with_and_without_the_pointer(self):
        for levels in (TWO, THREE):
            with self.subTest(levels=levels):
                screen = self.screen(12, levels)
                if levels == TWO:
                    self.check_page(screen.frame(), (3, "▒"), "› Fable 5.1",
                                    "orch ▒ high + xhigh in use")
                else:
                    self.check_page(screen.frame(), (3, "▒"), "› Fable 5.1 in use",
                                    "orch ▒ high + xhigh + max")
                for role in ("builds", "reviews"):
                    line = f"{role} ■ xhigh in use"
                    self.check_page(screen.through(RIGHT * 2), (2, "■"), line)
                    away = screen.press(b"\x1b[<35;1;1M", lambda lines: lines.lit is None)
                    self.check_page(away, None, line)
                self.check_page(screen.through(DOWN), None, "in pool in use")
                screen.leave()

    def test_left_keeps_the_status_on_the_following_role(self):
        for builds, steps in ((THREE, 2), (ONE, 4)):
            with self.subTest(steps=steps):
                screen = self.screen(13, THREE, builds)
                screen.frame()
                build = "builds ■ " + " + ".join(builds)
                review = "reviews ■ xhigh in use"
                self.check_page(screen.through(RIGHT * 5), (3, "xhigh"), build, review)
                lines = screen.through(LEFT * steps)
                if steps == 2:
                    self.check_page(lines, (2, "max"), build, review)
                else:
                    self.check_page(lines, (2, "max"), "orch ▒ high + xhigh + max", build, review)
                screen.leave()

    def test_meters_scroll_with_the_models_and_only_orch_has_room(self):
        screen = self.screen(14, TWO, THREE, THREE, meter=True)
        screen.frame()
        self.check_page(screen.through(RIGHT * 5), (4, "max"), "orch ▒ high + xhigh in use",
                        "builds ■ high + xhigh + max", "reviews ■ high + xhigh + max")
        self.assertRegex(screen.through(UP * 9)[2], r"Claude .*75% left")
        screen.leave()

    def test_no_room_leaves_the_status_on_its_own_page(self):
        screen = self.screen(12, THREE, THREE, THREE)
        screen.frame()
        self.check_page(screen.through(RIGHT * 5), (2, "max"), "reviews ■ high + xhigh + max")
        self.check_page(screen.through(DOWN), None, "in use")
        screen.leave()


if __name__ == "__main__":
    unittest.main()

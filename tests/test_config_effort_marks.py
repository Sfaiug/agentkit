"""A session's own page and the new session's tick several efforts for a builder or a reviewer, in
the list new seats' `c` opens (test_open_config_efforts).  A session's orchestrator is left out: a
session runs one orchestrator at one effort, so a second one ticked would be one it never runs.
The pages are the real ones, `c` on a pty and `n` in the program's own menu, each in a temporary
HOME.  Offline."""

import json
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
import test_key_new_session_efforts as new_session
from test_config_matrix import DOWN, ENTER, ESC, LEFT, RIGHT, SPACE, UP, highlighted, row
from test_open_config_efforts import KEPT, Lists, listed
from agentkit import config

SHOW = "    menu.show_config(False, keyboard, session)\n"
TWICE = KEPT.replace(SHOW, SHOW * 2)        # Esc closes the page, and it opens again


class SessionMarks(Lists):
    def ticks_two(self, role, head, right):
        screen = self.open(session="fix-api", child=TWICE)
        other = screen.session.with_name("session-acme.json")
        other.write_bytes(screen.session.read_bytes())
        before, kept = screen.record(), (other.read_bytes(), screen.path.read_bytes())
        self.assertNotIn("reviewers", before)       # its reviewers follow its builders
        given = [[r, *one] for r in ("executor", "reviewer") for one in (("opus", "high"), ("astra", "xhigh"))]
        held = lambda *levels: {**before, "role_choices": {role: {"opus": list(levels)}},
                                "given": [one for one in given if "high" in levels or one != [role, "opus", "high"]]}
        self.assertIn("⏎ efforts", screen.through(DOWN + RIGHT * right)[-1])
        self.assertEqual(listed(screen.through(ENTER)), f"{head} □ low □ medium ■ high □ xhigh")
        self.shows(screen, DOWN + SPACE, f"{head} □ low □ medium ■ high ■ xhigh")
        self.assertEqual(screen.record(), held("high", "xhigh"))        # at once
        self.assertEqual({config.launched_effort(config.run_marks(
            screen.saved(), screen.record()), "opus", role) for _ in range(60)}, {"high", "xhigh"})
        shown = row(screen.through(ESC), "opus")[1]
        self.assertEqual(shown.count("high, xhigh"), 1)
        lines = screen.press(ESC, lambda lines: "Fable" in highlighted(lines))      # reopened
        self.assertEqual(row(lines, "opus")[1].split(), ["Opus", *shown.split()[2:]])
        screen.through(DOWN + RIGHT * right + SPACE)        # several: Space opens them
        self.shows(screen, SPACE, f"{head} □ low □ medium □ high ■ xhigh")
        self.assertEqual(screen.record(), held("xhigh"))
        self.assertNotIn("␣", screen.through(ESC)[-1])
        self.shows(screen, SPACE, f"{head} □ low □ medium □ high ■ xhigh")      # one: so too
        screen.through(ESC)
        screen.leave()
        self.assertEqual(screen.record(), held("xhigh"))
        self.assertEqual((other.read_bytes(), screen.path.read_bytes()), kept)

    def test_a_builder_at_two_efforts(self):
        self.ticks_two("executor", "builds", 3)

    def test_a_reviewer_at_two_efforts_still_follows_the_builders(self):
        self.ticks_two("reviewer", "reviews", 5)

    def test_a_pick_not_saved_yet_stays_with_the_effort_ticked_and_a_refused_tick_leaves_both(self):
        screen = self.open(session="fix-api")
        before, refuse = screen.session.read_bytes(), screen.path.parent.parent / "refuse"
        stepped = "builds □ low □ medium □ high ■ xhigh"
        screen.session.write_text(json.dumps({      # builds go on with it, until another window
            **screen.record(), "workers": ["astra"], "continue_with": {"workers": ["opus"]}}))
        screen.frame(lambda lines: "▒ high" in row(lines, "opus")[1])
        self.assertEqual(listed(screen.through(DOWN + RIGHT * 3 + SPACE + DOWN + SPACE)),
                         "builds ○ low ○ medium ○ high ● xhigh")
        screen.session.write_bytes(before)                          # has it build again
        screen.frame(lambda lines: listed(lines) == stepped)
        refuse.touch()
        lines = screen.press(UP * 3 + SPACE, lambda lines: "  refused" in lines)
        self.assertEqual((listed(lines), screen.session.read_bytes()), (stepped, before))
        refuse.unlink()
        self.shows(screen, SPACE, "builds ■ low □ medium □ high ■ xhigh")
        self.assertEqual(set(screen.record()["role_choices"]["executor"]["opus"]), {"low", "xhigh"})
        self.shows(screen, DOWN * 3 + SPACE, "builds ■ low □ medium □ high □ xhigh")
        ticked = screen.record()
        self.assertEqual(ticked["role_choices"]["executor"]["opus"], ["low"])
        screen.through(ESC)
        screen.leave()
        self.assertEqual(screen.record(), ticked)       # the pick went with the tick

    def test_the_orchestrators_mark_opens_no_list_and_its_effort_picks_one(self):
        # a pool stored on the session too: it runs at one effort all the same
        screen = self.open(session="fix-api", child=KEPT.replace("usage.collect =", """
config.update_session(session, role_choices={"orchestrator": {"opus": ["low", "high"]}})
usage.collect =""", 1))
        lines = screen.through(DOWN + ENTER)            # its mark
        self.assertEqual((listed(lines), "⏎" in lines[-1]), ("", False))
        picks = "orchestrates ○ low ○ medium ● high ○ xhigh"
        self.assertEqual(listed(screen.through(RIGHT + ENTER)), picks)      # its effort
        self.click_on(screen, "high", "")               # folded, and open again
        self.click_on(screen, "high", picks)
        self.shows(screen, DOWN + SPACE, "orchestrates ○ low ○ medium ○ high ● xhigh")
        screen.press(ESC + LEFT + UP + b"w", lambda lines: "▒" in row(lines, "fable")[1])
        screen.press(ENTER, lambda lines: lines.lit and "│ ● xhigh" in lines[lines.lit[0]])    # lit, from a `▒`
        screen.through(ESC)
        screen.leave()
        self.assertEqual((screen.effort("opus"), screen.record()["efforts"]["opus"]["exec_effort"],
                          screen.record()["role_choices"]["orchestrator"]), ("xhigh", "high", {"opus": ["low", "high"]}))

    def test_by_mouse_at_40_columns(self):
        screen = self.open(session="fix-api", cols=40, rows=60)
        self.click_on(screen, "builds         ■ high", "builds □ low □ medium ■ high □ xhigh", 17)
        both = "builds □ low □ medium ■ high ■ xhigh"
        self.click_on(screen, "□ xhigh", both, 3)
        self.click_on(screen, "high, xhigh", "", 8)        # folded, and open again
        self.click_on(screen, "high, xhigh", both)
        self.click_on(screen, "□ low", "builds ■ low □ medium ■ high ■ xhigh")
        self.assertEqual(set(screen.record()["role_choices"]["executor"]["opus"]),
                         {"low", "high", "xhigh"})
        screen.through(ESC)
        screen.leave()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NewSessionMarks(unittest.TestCase):
    started = new_session.NewSessionEfforts.started

    def test_what_its_lists_tick_is_the_session_made_s_and_new_seats_keep_theirs(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        path = akconfig.write(self.home, {"opus": new_session.EFFORTS}, extra=new_session.TICKED)
        before = path.read_bytes()
        self.menu = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        for shown, *keys in (("esc leave", "n"), (new_session.ROW_KEYS, *"fix-api", "Tab"),
                             ("low, high", *["Right"] * 3), ("␣ efforts   ⏎ start", "Space")):
            self.menu.wait(shown)
            self.menu.keys(*keys)
        lists = lambda shown: self.menu.wait(lambda screen: shown in listed(screen.split("\n")))
        lists("builds [■]low □ medium ■ high")
        self.menu.keys("Space")                 # low, the first ticked
        screen = lists("builds [□]low □ medium ■ high").split("\n")
        at = next(at for at, line in enumerate(screen) if "low" in line and "Opus 5.5" in line)
        place = f"{screen[at].rindex('low') + 1};{at + 1}"
        self.menu.keys("Escape")                # the list closed first
        self.menu.type(f"\033[<0;{place}M\033[<0;{place}m")     # one ticked: a click opens it
        lists("reviews [■]low □ medium")
        self.menu.keys("Down", "Space")
        self.menu.wait("low, medium")
        self.menu.keys("Enter", "Enter")        # the list closed, the session starts
        self.assertEqual(self.started()["role_choices"],
                         {"executor": {"opus": ["high"]}, "reviewer": {"opus": ["low", "medium"]}})
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Line two of a seat's bar: at the left the most of its tasks' squares that fit, then what needs
you outside the chat, cut with one `…` after the squares and the three cells between, never in
them; at the right its buttons, all of them from 120 columns, where the text gives way, else they
go from the left, whole, as the room does, `menu` never.
Reads line two the way tmux draws it, on a server of its own.
"""

import os
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, orch, seat_options, statusbar, watch

REASON = "GitHub is logged out: run `gh`"
TWO = "■□□  ■■□"        # one task building, one in review
TASKS = [(0, "moving"), (1, "moving")]
BUTTONS = " ║ pause  models  □ first  stop   ↑  ↓  menu "
GAP = "  "              # what an explanation leaves free before them
RUNS = [BUTTONS[BUTTONS.index(first):] for first in (
    " ║", " models", " □", " stop", " ↑", " ↓", " menu")]


def drawn(value):
    """tmux text as tmux draws it: styles dropped, the doubled `#` single."""
    return re.sub(r"#\[[^\]]*\]", "", value).replace("##", "#")


class SquaresAndButtons(Sandbox):
    def setUp(self):
        super().setUp()
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        sockets = tempfile.mkdtemp(prefix="ak", dir="/tmp")   # a socket path has a length limit
        self.addCleanup(shutil.rmtree, sockets, ignore_errors=True)
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TMUX_TMPDIR": sockets,
            orch.SOCKET_ENV: "line-two"}))
        os.environ.pop("TMUX", None)
        self.addCleanup(orch.tmux_out, "kill-server")
        self.assertEqual(orch.tmux_out("new-session", "-d", "-s", "fix-api", "sleep 600")[0], 0)
        # the mark ak's own start leaves on a seat: no bar names a session without it
        self.assertEqual(orch.tmux_out("set-option", "-t", "=fix-api:", orch.MARK, "1")[0], 0)
        watch.seat_write("fix-api", word="working", reason="", word_since=None)
        self.picks = dict(statusbar.layout())[statusbar.LEFT]

    def dress(self, tasks, word="needs you", paused=False, first=False, reason=REASON):
        """Dress fix-api's bar the way every write does (`statusbar.redress`)."""
        with patch.object(menu, "seat_progress", return_value=(0, 0)), \
                patch.object(menu, "seat_tasks", return_value=tasks), \
                patch.object(seat_options, "on_bar", wraps=seat_options.on_bar) as buttons, \
                patch.object(config, "marks", return_value={"paused": paused, "first": first}):
            statusbar.redress({"name": "fix-api"}, {"word": word, "reason": reason})
        buttons.assert_called_once()

    def line(self, width, version="3.4", utf8="version"):
        """(left, right) of line two on a client `width` cells wide of a tmux `version`, which draws
        UTF-8 where the variable `utf8` says something."""
        def on(shown):
            return shown.replace("#{client_width}", str(width)).replace(
                "#{version}", version).replace("?client_utf8", "?" + utf8)
        orch.tmux_out("set-option", "-t", "=fix-api:", statusbar.LEFT, on(self.picks))
        rc, out = orch.tmux_out("display-message", "-p", "-t", "=fix-api:",
                                on(statusbar.FORMATS[1]))
        self.assertEqual(rc, 0, out)
        left, right = map(drawn, out.rstrip("\n").split("#[align=right]"))
        self.assertLessEqual(len(left) + len(right), width)
        return left, right

    def left(self, width):
        return self.line(width)[0].strip()

    def test_a_the_reason_is_cut_after_the_squares_and_the_cells_between_never_in_them(self):
        self.dress(TASKS)
        lefts = [left for left in map(self.left, range(14, 70)) if left.startswith(TWO)]
        whole = f"{TWO}   {REASON}"
        cut = [left for left in lefts if left not in (TWO, whole)]
        self.assertEqual(lefts, [TWO] * lefts.count(TWO) + cut + [whole] * lefts.count(whole))
        self.assertTrue(lefts.count(TWO) and lefts.count(whole), lefts)
        self.assertEqual(cut[0], f"{whole[:len(TWO) + 4]}…")
        for left in cut:
            self.assertTrue(left.endswith("…") and whole.startswith(left[:-1]), left)

    def test_b_all_the_squares_come_first_and_six_keep_the_reason_where_all_do_not_fit(self):
        self.dress([(0, "moving")] * 15)
        every = "  ".join(["■□□"] * 15)
        self.assertTrue(self.left(100).startswith(f"{every}   G"), self.left(100))
        self.assertEqual(self.left(80), "  ".join(["■□□"] * 6 + ["+9"]) + f"   {REASON}")

    def test_c_the_most_whole_buttons_that_fit_beside_the_squares_stand(self):
        self.dress(TASKS, "working")
        for width in range(6, 70):
            left, right = self.line(width)
            fits = [run for run in RUNS if len(left) + len(run) <= width]
            self.assertEqual(right, fits[0], width)
            if width > 15:      # those and `menu` alone fill it
                self.assertEqual(left, f"  {TWO}")
        self.assertEqual(self.line(70, utf8="none")[1], BUTTONS.replace("↑  ↓", "^  v"))
        with patch.dict(os.environ, {"LC_ALL": "C"}):     # the writer is not the client
            self.dress([], "working")
        self.assertEqual(self.line(12)[1], " ↑  ↓  menu ")

    def test_no_text_moves_a_button_on_a_client_as_wide_as_the_main_screen_gets(self):
        """The owner, 25 Dec 2026: "inside of the session, be able to press the buttons"."""
        for tasks in [], TASKS, TASKS * 15:
            self.dress(tasks, reason="Which price goes first? " * 12)
            for width in (120, 146, 240):
                left, right = self.line(width)
                self.assertEqual(right, BUTTONS, (len(tasks), width))
                self.assertTrue("   Which" in " " + left and left.endswith("…"), left)
            self.assertEqual(self.line(119)[1], " menu ")

    def test_d_no_button_moves_as_a_mark_is_turned_or_a_seat_ends(self):
        self.dress([], "done", paused=True, first=True)
        self.assertEqual(self.line(70)[1], " ▸ play   models  ■ first  close  ↑  ↓  menu ")

    def test_explanations_give_way_before_squares_the_owner_question_and_every_button(self):
        tasks = menu.own_tasks([("acme", dict(state="running", step="reviewer", step_at=910))], 1000)
        for word, left in (("working", "  ■■□"), ("needs you", f"  ■■□   {REASON}")):
            self.dress([tuple(task) for task in tasks], word)
            narrow = self.line(30)
            self.dress(tasks, word)
            self.assertEqual(self.line(30), narrow)
            explained = left + "   reviewing 1m"
            width = len(explained + GAP + BUTTONS)
            self.assertEqual(self.line(width), (explained, BUTTONS))
            self.assertEqual(self.line(width - 1), (left, BUTTONS))
        self.assertEqual(self.line(90, "3.3a"),
                         (f"  ■■□   {REASON}   reviewing 1m", statusbar.HINT + " "))

    def test_only_adjacent_groups_with_the_same_reason_and_age_share_a_number_range(self):
        tasks = [menu.Task(0, "moving", "acme", "building", at, 1000) for at in (840, 850, 910)]
        tasks.append(menu.Task(1, "waiting", "fix-api", "stalled"))
        self.dress(tasks, "working")
        left = "  ■□□  ■□□  ■□□  ■■□"
        for extra in ("", "   4 stalled", "   1-2 building 2m   4 stalled",
                      "   1-2 building 2m   3 building 1m   4 stalled"):
            self.assertEqual(self.line(len(left + extra + GAP + BUTTONS)), (left + extra, BUTTONS))

    def test_room_beside_a_wait_explains_the_shared_check_before_one_build(self):
        tasks = [menu.Task(0, "moving", "acme", "building", 910, 1000),
                 menu.Task(1, "moving", "docs", "reviewing", 870, 1000)]
        tasks.extend(menu.Task(2, "moving", str(i), "running tests on helper", 850, 1000) for i in range(4))
        tasks.append(menu.Task(2, "waiting", "last", "waiting for suite", 910, 1000))
        self.dress(tasks, "working")
        wait = "7 waiting for suite 1m"
        both = "3-6 running tests on helper 2m   " + wait
        for label in (wait, both, "1 building 1m   2 reviewing 2m   " + both):
            left = "  ■□□  ■■□" + "  ■■■" * 5 + "   " + label
            self.assertEqual(self.line(len(left + GAP + BUTTONS)), (left, BUTTONS))

    def test_a_shorter_wait_fits_before_falling_back_to_a_build(self):
        self.dress([menu.Task(0, "moving", "acme", "building", 1910, 2000),
                    menu.Task(0, "waiting", "docs", "waiting for a slot", 1850, 2000),
                    menu.Task(1, "waiting", "fix-api", "model retry", 740, 2000)], "working")
        squares = "  ■□□  ■□□  ■■□"
        for label in ("1 building 1m", "3 model retry 21m", "2 waiting for a slot 2m",
                      "2 waiting for a slot 2m   3 model retry 21m"):
            left = f"{squares}   {label}"
            self.assertEqual(self.line(len(left + GAP + BUTTONS)), (left, BUTTONS))

    def test_the_first_redraw_can_read_an_older_sessions_squares_and_question(self):
        # The new layout can arrive before any of its text on a long write.
        old = "  ■■□   Choose a branch?"
        self.assertEqual(orch.tmux_out("set-option", "-t", "=fix-api:", "@ak_why", old)[0], 0)
        self.assertEqual(self.line(119)[0], old)

    def test_a_redraw_between_options_keeps_explanations_off_until_the_write_finishes(self):
        self.dress([menu.Task(1, "moving", "acme", "reviewing")], "working")
        self.assertIn("reviewing", self.left(100))
        # A long write clears the digest before replacing any of the options, one by one.
        for option, text in ((statusbar.TOLD, ""), (statusbar.WHYS[0], "  ■■■   merging")):
            self.assertEqual(orch.tmux_out("set-option", "-t", "=fix-api:", option, text)[0], 0)
            self.assertEqual(self.line(100), ("  ■■□", BUTTONS))

    def test_e_a_tmux_that_tells_no_word_of_a_click_has_the_key_in_their_place(self):
        self.dress(TASKS)
        for width in range(6, 15):
            self.assertEqual(self.line(width, "3.3a")[1], " menu ")
        for width in (15, 20, 40, 120):
            self.assertEqual(self.line(width, "3.3a")[1], f"{statusbar.HINT} ")
        self.assertEqual(self.line(120, "3.3a")[0], f"  {TWO}   {REASON}")
        self.assertEqual(sum(map(len, self.line(40, "3.3a"))), 39)      # a blank between


if __name__ == "__main__":
    unittest.main(verbosity=2)

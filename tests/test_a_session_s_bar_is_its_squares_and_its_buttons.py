"""Line two of a seat's bar: how many of its tasks are at each stage, on a line right under its
progress line, then what needs you outside the chat, or both from the left edge where not all of
it fits there, cut with one `…`; at the right its buttons, all of them from 120 columns, where the
text gives way, else they go from the left, whole, as the room does, `menu` never.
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
TWO = " 1 ──────── 1 ───────────"      # one task building, one in review
UNDER = " " * (statusbar.PLACE + len("fix-api"))    # what stands before its progress line
TASKS = [(0, "moving"), (1, "moving")]
BUTTONS = " ║ pause  models  □ first  stop   ↑  ↓  menu "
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

    def test_a_a_reason_stands_whole_under_the_progress_line_or_from_the_left_edge(self):
        self.dress(TASKS)
        whole = f"{TWO}   {REASON}"
        edge = len(UNDER + whole + BUTTONS)
        self.assertEqual(self.line(edge), (UNDER + whole, BUTTONS))
        self.assertEqual(self.line(edge - 1), (f" {whole}", BUTTONS))
        lefts = [self.line(width)[0] for width in range(40, edge)]
        cut = [left for left in lefts if left != f" {whole}"]
        self.assertEqual(lefts[:len(cut)], cut)
        for left in cut:        # as narrow as a layout gets, never in its tasks
            self.assertTrue(left.endswith("…") and f" {whole}".startswith(left[:-1]), left)
            self.assertTrue(left.startswith(f" {TWO}   {REASON[0]}"), left)

    def test_b_its_tasks_leave_the_progress_line_where_a_button_would_not_fit_beside_them(self):
        edge = len(UNDER + TWO + BUTTONS)
        for tasks, line in (TASKS, TWO), ([(0, "moving")] * 15, f" 15 {'─' * (statusbar.LINE - 4)}"):
            self.dress(tasks, "working")
            self.assertEqual(self.line(edge), (UNDER + line, BUTTONS))
            self.assertEqual(self.line(edge - 1), (f" {line}", BUTTONS))

    def test_c_the_most_whole_buttons_that_fit_beside_the_squares_stand(self):
        self.dress(TASKS, "working")
        for width in range(6, 75):
            left, right = self.line(width)
            fits = [run for run in RUNS if len(left) + len(run) <= width]
            self.assertEqual(right, fits[0], width)
            if width > 31:      # those and `menu` alone fill it
                self.assertEqual(left, f" {TWO}")
        self.assertEqual(self.line(75, utf8="none")[1], BUTTONS.replace("↑  ↓", "^  v"))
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

    def test_the_first_redraw_can_read_an_older_sessions_squares_and_question(self):
        # The new layout can arrive before any of its text on a long write.
        old = "  ■■□   Choose a branch?"
        for option in statusbar.WHYS:
            self.assertEqual(orch.tmux_out("set-option", "-t", "=fix-api:", option, old)[0], 0)
        self.assertEqual(self.line(119)[0], old)

    def test_e_a_tmux_that_tells_no_word_of_a_click_has_the_key_in_their_place(self):
        self.dress(TASKS)
        for width in range(6, 15):
            self.assertEqual(self.line(width, "3.3a")[1], " menu ")
        for width in (15, 20, 40, 120):
            self.assertEqual(self.line(width, "3.3a")[1], f"{statusbar.HINT} ")
        self.assertEqual(self.line(120, "3.3a")[0], f"{UNDER}{TWO}   {REASON}")
        self.assertEqual(sum(map(len, self.line(40, "3.3a"))), 39)      # a blank between
        for n, line in ((1, f" {'─' * 20} 1 "), (12, f" {'─' * 19} 12 ")):
            self.dress([(2, "moving")] * n, "working")
            self.assertEqual([self.line(w, "3.3a") for w in (40, 41)], [(line, f"{statusbar.HINT} ")] * 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)

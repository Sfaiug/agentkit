"""A notice goes into an OpenCode seat only where tmux shows its cursor in the composer's box on
the screen it captures in that same request (`watch.pane_cursor`), read whole: a terminal resized
after the cursor is read -- between two requests, or by a hook between one's commands -- sets the
cursor of one screen on the rows of another, and a key goes into a dialog.  Offline: real OpenCode
captures, each with the cursor it was taken at, fixtures.seats' seat, and its tmux client faked
under the real `orch.tmux_out`, which keeps what tmux prints.
"""

from itertools import groupby
import re
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.seats import PANE, REPO, SEAT, Seats
from agentkit import config, orch, watch

TMUX_OUT = orch.tmux_out        # the real one, before fixtures.seats stands a fake in for it
FIX = REPO / "tests/fixtures"
NOTICE = "Run finished."
EMPTY = '┃  Ask anything… "What is the tech stack of this project?"'     # opencode-prompt's
TORN = "  Copied\u2028paragraph\u2028with\u2028separators"     # one row: tmux ends rows at \n


def screen(name):
    return (FIX / f"{name}-pane.txt").read_text(encoding="utf-8")


def reply(stdout, returncode=0, stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class CursorPane(Seats):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "mimo", ["astra"], {
            "cwd": str(self.root / SEAT), "created": 10})          # OpenCode
        run = patch.object(orch.subprocess, "run", side_effect=self.client)
        run.start()
        self.addCleanup(run.stop)
        # a fresh prompt drawn under blank rows (2.0.13), its cursor on the composer's text row
        self.base = self.pane = screen("opencode-prompt")
        self.cursor, self.after, self.said, self.keys, self.looks = "1 16 16 100", None, None, [], 0

    def tmux(self, *args, **kwargs):
        if args[0] == "send-keys":
            self.keys.append(args[-1])
            self.pane = self.base.replace(EMPTY, "┃  " + args[-1]) if "-l" in args else self.base
            return 0, ""
        if args[0] in ("display-message", "capture-pane"):
            return TMUX_OUT(*args, **kwargs)
        return super().tmux(*args, **kwargs)

    def client(self, argv, **_kw):
        """tmux 3.5a prints unknown names blank. A hook between commands can change the
        terminal right after the cursor is read."""
        if argv[1:2] != ["-L"]:     # `infocmp`: the terminal is known
            return reply("")
        args, out = argv[3:], ""
        if any("#{cursor_y}" in word for word in args):
            self.looks += 1
            if isinstance(self.said, BaseException):
                raise self.said
            if self.said is not None:
                return self.said
        for command in (list(words) for apart, words in groupby(args, ";".__eq__) if not apart):
            if command[:2] == ["display-message", "-p"]:
                flag, row, column, width = self.cursor.split(" ")
                known = {"cursor_flag": flag, "cursor_y": row, "pane_id": PANE,
                         "cursor_x": column, "pane_width": width,
                         "pane_height": str(self.pane.count("\n"))}
                out += re.sub(r"#\{([^}]*)\}", lambda name: known.get(name[1], ""),
                              command[-1]) + "\n"
                if "#{cursor_y}" in command[-1] and self.after:
                    self.pane, self.cursor = self.after
            else:
                self.assertEqual(command[:2], ["capture-pane", "-p"])
                out += self.pane
        return reply(out)

    def notice(self):
        """The notice the tick types into the seat as a run ends, and whether it went in."""
        return watch.type_at_prompt(self.seat, NOTICE, lambda _: None)

    def assert_deferred(self):
        looks = self.looks
        self.assertFalse(self.notice())
        self.assertEqual(self.looks, looks + 1)
        self.assertEqual(self.keys, [])
        self.assertEqual(self.receipts(), [])


class CursorSnapshot(CursorPane):
    def test_a_resize_after_the_cursor_is_read_puts_no_key_into_the_dialog(self):
        # 2.4.6, 100x44: its models dialog clear of a composer read empty, the cursor on the
        # dialog's search row; at 100x20, that row inside the composer's box
        self.pane, self.cursor = screen("opencode-cursor-model-dialog-tall"), "1 15 24 100"
        self.after = screen("opencode-cursor-model-dialog-resized"), "1 9 24 100"
        self.assertEqual(watch.composer_draft("opencode", self.pane), "")
        self.assert_deferred()

    def test_a_reply_without_a_whole_cursor_record_takes_no_key(self):
        rows, whole, past = self.pane, "<cursor 1 16 30 16 100>", "<cursor 1 30 30 16 100>"
        short = rows.partition("\n")[2]
        torn = screen("opencode-cursor-prompt").split("\n")    # its box on rows 23-27
        torn[12] = TORN
        torn = "\n".join(torn)
        for said in (
                reply("<cursor     >\n", 1, f"can't find session: {SEAT}\n"),  # no such pane
                reply(f"{whole}\n", 1, "can't find pane: %7\n"),             # capture refused
                subprocess.TimeoutExpired(["tmux"], orch.TMUX_CEILING),
                reply(f"{rows}{whole}\n"), reply(f"{whole}\n{rows}"),         # a record missing
                reply(f"\n{rows}{whole}\n"),                                 # one blank
                *(reply(f"{bad}\n{rows}{bad}\n") for bad in (                 # blank, invalid,
                    "<cursor 1  30 16 100>", "<cursor 1 -1 30 16 100>", "<cursor 1 16.0 30 16 100>",
                    "<cursor 1 16 30 16 100", "<cursor 0 16 30 16 100>")),    # unframed, hidden
                reply(f"{whole}\n{rows}<cursor 1 9 30 16 100>\n"),           # records that differ
                reply(f"{whole}\n{short}{whole}\n"),                         # a row short
                reply(f"{past}\n{torn}{past}\n"),                            # a row past them
                reply(f"{whole}\nhook-noise\n{rows}{whole}\nhook-noise\n")):  # a hook printing
            with self.subTest(said=said):
                self.said = said
                self.assert_deferred()

    def test_a_prompt_under_blank_rows_takes_the_notice(self):
        self.base = self.pane = TORN + self.pane      # over the blank rows, in the first's place
        self.assertEqual(watch.pane_cursor(self.seat), (self.pane.split("\n")[:-1], True, 16, 16))
        self.assertTrue(self.notice())
        self.assertEqual(self.keys, [NOTICE, "Enter"])


class CursorColumn(CursorPane):
    def test_a_move_or_resize_on_the_same_row_takes_no_key(self):
        for after in ("1 16 72 100", "1 16 16 120"):
            with self.subTest(after=after):
                self.cursor, self.after = "1 16 16 100", (self.pane, after)
                self.assert_deferred()

    def test_invalid_columns_or_widths_are_unreadable(self):
        for pair in (" 100", "-1 100", "1.5 100", "101 100", "0 ", "0 -1", "0 0", "0 wide"):
            with self.subTest(pair=pair):
                self.cursor = f"1 16 {pair}"
                self.assertIsNone(watch.pane_cursor(self.seat))

    def test_the_measured_column_includes_pending_wrap(self):
        for column in (0, 19, 20):
            with self.subTest(column=column):
                line = "x" * column
                self.pane, self.cursor = f"\n{line}\n", f"1 1 {column} 20"
                self.assertEqual(watch.pane_cursor(self.seat), (["", line], True, 1, column))


if __name__ == "__main__":
    unittest.main()

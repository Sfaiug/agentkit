"""A notice goes into an OpenCode seat only where tmux shows its cursor in the composer's box on
the screen it captures in that same request (`watch.pane_cursor`): read apart, a terminal resized
in between sets the cursor of one screen on the rows of another, and a key goes into a dialog.
Offline: real OpenCode captures, each with the cursor it was taken at, fixtures.seats' seat, and
its tmux client faked under the real `orch.tmux_out`, which keeps what tmux prints.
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


def screen(name):
    return (FIX / f"{name}-pane.txt").read_text(encoding="utf-8")


class CursorSnapshot(Seats):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "mimo", ["astra"], {
            "cwd": str(self.root / SEAT), "created": 10})          # OpenCode
        run = patch.object(orch.subprocess, "run", side_effect=self.client)
        run.start()
        self.addCleanup(run.stop)
        # a fresh prompt drawn under blank rows (2.0.13), its cursor on the composer's text row
        self.base = self.pane = screen("opencode-prompt")
        self.cursor, self.resized, self.said, self.keys, self.looks = "1 16", None, None, [], 0

    def tmux(self, *args, **kwargs):
        if args[0] == "send-keys":
            self.keys.append(args[-1])
            self.pane = self.base.replace(EMPTY, "┃  " + args[-1]) if "-l" in args else self.base
            return 0, ""
        if args[0] in ("display-message", "capture-pane"):
            return TMUX_OUT(*args, **kwargs)
        return super().tmux(*args, **kwargs)

    def client(self, argv, **_kw):
        """tmux 3.5a's client: one command sequence runs off one screen, a name a format does not
        know prints blank, and a resize lands right after the request that read the cursor."""
        if argv[1:2] != ["-L"]:     # `infocmp`: the terminal is known
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        args, out = argv[3:], ""
        flag, row = self.cursor.split()
        known = {"cursor_flag": flag, "cursor_y": row, "pane_id": PANE}
        for command in (list(words) for apart, words in groupby(args, ";".__eq__) if not apart):
            if command[:2] == ["display-message", "-p"]:
                out += re.sub(r"#\{([^}]*)\}", lambda name: known.get(name[1], ""),
                              command[-1]) + "\n"
            else:
                self.assertEqual(command[:2], ["capture-pane", "-p"])
                out += self.pane
        reply = SimpleNamespace(returncode=0, stdout=out, stderr="")
        if any("#{cursor_y}" in word for word in args):
            self.looks += 1
            reply = self.said or reply
            if self.resized:
                self.pane, self.cursor = self.resized
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def notice(self):
        """The notice the tick types into the seat as a run ends, and whether it went in."""
        return watch.type_at_prompt(self.seat, NOTICE, lambda _: None)

    def test_a_resize_after_the_cursor_is_read_puts_no_key_into_the_dialog(self):
        # 2.4.6, 100x44: its models dialog clear of a composer read empty, the cursor on the
        # dialog's search row; at 100x20, that row inside the composer's box
        self.pane, self.cursor = screen("opencode-cursor-model-dialog-tall"), "1 15"
        self.resized = screen("opencode-cursor-model-dialog-resized"), "1 9"
        self.assertEqual(watch.composer_draft("opencode", self.pane), "")
        self.assertFalse(self.notice())
        self.assertEqual(self.keys, [])
        self.assertEqual(self.receipts(), [])
        self.assertEqual(self.looks, 1)

    def test_a_reply_without_a_whole_cursor_record_takes_no_key(self):
        rows = self.pane
        for said in (
                SimpleNamespace(returncode=1, stdout="<cursor  >\n",      # a pane tmux cannot find
                                stderr=f"can't find session: {SEAT}\n"),
                SimpleNamespace(returncode=1, stdout="<cursor 1 16>\n",   # the capture refused
                                stderr="can't find pane: %7\n"),
                subprocess.TimeoutExpired(["tmux"], orch.TMUX_CEILING),
                SimpleNamespace(returncode=0, stdout=rows, stderr=""),
                SimpleNamespace(returncode=0, stdout=f"{rows}\n<cursor 1 16>\n", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"\n{rows}", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"<cursor 1 >\n{rows}", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"<cursor 1 -1>\n{rows}", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"<cursor 1 16.0>\n{rows}", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"<cursor 1 16\n{rows}", stderr=""),
                SimpleNamespace(returncode=0, stdout=f"<cursor 0 16>\n{rows}", stderr="")):
            with self.subTest(said=said):
                self.said, looks = said, self.looks
                self.assertFalse(self.notice())
                self.assertEqual(self.looks, looks + 1)
                self.assertEqual(self.keys, [])
                self.assertEqual(self.receipts(), [])

    def test_a_prompt_under_blank_rows_takes_the_notice(self):
        self.assertTrue(self.notice())
        self.assertEqual(self.keys, [NOTICE, "Enter"])


if __name__ == "__main__":
    unittest.main()

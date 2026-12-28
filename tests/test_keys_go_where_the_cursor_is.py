"""No key of ak's goes into a dialog OpenCode draws over its transcript -- its models, commands,
sessions, themes.  Such a dialog sits wherever centring leaves it, above the rows a seat's state
is read off; what is typed goes into its search and Enter picks a row.  OpenCode keeps the
terminal cursor in its composer's box while keys go there and moves it into the dialog, so ak
sends keys only while the cursor sits in that box, whatever text the screen shows (20 Oct 2026).
A dialog with no field hides the cursor where it stood, in that box too, and takes keys all the
same (2.4.6, 16 Dec 2026).  Offline: real 2.0.32 and 2.4.6 captures, renamed, with the cursor
each was taken at, and tmux faked under `orch.tmux_out`, which strips what tmux prints.
"""

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, watch  # noqa: E402

FIX = REPO / "tests/fixtures"
SEAT = {"name": "acme", "created": 10, "legacy": False}
WHERE = {"id": "%7", "tty": "/dev/null", "keys": ("C-x", "e"), "harness": "opencode"}


class KeysGoWhereTheCursorIs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-cursor-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        patches = [patch.dict(os.environ, {"HOME": str(root), "AGENTKIT_SESSION": ""}),
                   patch.object(orch.subprocess, "run", side_effect=self.tmux),
                   patch.object(watch, "pane_unread", return_value=False),
                   patch.object(watch, "SENT_WAIT", 0)]
        patches += [patch.object(config, name, root / ".agentkit" / name.lower())
                    for name in ("HOME", "STATE", "RUNS", "WT", "WORK", "TMP", "SECRETS", "ENV",
                                 "CODE")]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        config.ensure_dirs()
        config.save_session(config.load(), SEAT["name"], "mimo", ["mimo"], {"cwd": str(root)})
        self.keys = []

    def tmux(self, argv, **_kw):
        """What tmux 3.5a prints for the cursor's record and the pane in one request: whether the
        cursor shows, its position and the pane's size, around every row of the pane, blank ones
        too; for a pane it cannot find, the record blank and a refusal."""
        args, out = argv[3:] if argv[1] == "-L" else argv[1:], ""
        said = ["display-message", "-p", "-t", "=acme:",
                "<cursor #{cursor_flag} #{cursor_y} #{pane_height} #{cursor_x} #{pane_width}>"]
        if args == [*said, ";", "capture-pane", "-p", "-t", "=acme:", ";", *said]:
            if self.row is None:
                return SimpleNamespace(returncode=1, stdout="<cursor     >\n",
                                       stderr="can't find session: acme\n")
            record = f"<cursor {self.shows:d} {self.row} {len(self.pane.splitlines())} 16 120>\n"
            out = record + self.pane + record
        elif args[0] == "send-keys":
            self.keys.append(tuple(args[3:]))
        elif args[0] == "capture-pane":
            out = self.pane
        elif args[0] == "display-message":
            out = "%7\t4207"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    def shown(self, name, row, shows=True):
        self.pane = (FIX / f"{name}-pane.txt").read_text(encoding="utf-8")
        self.row, self.shows = row, shows

    def test_a_dialog_over_the_transcript_takes_no_key(self):
        self.shown("opencode-cursor-model-dialog", 11)      # its search row
        self.assertIsNone(watch._send_line(SEAT, "Build finished.", lambda _: None))
        self.assertFalse(watch._send_enter(SEAT, lambda _: None))
        self.assertIsNone(watch._edit(SEAT, WHERE, "line", "Build finished."))
        self.assertEqual(self.keys, [])

    def test_a_dialog_hiding_the_cursor_in_the_composer_takes_no_key(self):
        self.shown("opencode-cursor-limit-dialog", 24, shows=False)    # its free limit's
        self.assertTrue(watch.off_composer(SEAT))
        self.assertFalse(watch._send_enter(SEAT, lambda _: None))
        self.assertEqual(self.keys, [])

    def test_keys_go_while_the_cursor_is_in_the_composer_whatever_the_text_shows(self):
        # a dialog's title quoted in the transcript; a fresh prompt drawn under blank rows
        for name, row in (("opencode-cursor-prompt", 24), ("opencode-cursor-quoted-dialog", 24),
                          ("opencode-prompt", 16)):
            with self.subTest(name=name):
                self.shown(name, row)
                self.keys = []
                self.assertFalse(watch.off_composer(SEAT))
                self.assertTrue(watch._send_enter(SEAT, lambda _: None))
                self.assertEqual(self.keys, [("Enter",)])

    def test_a_cursor_that_cannot_be_read_takes_no_key(self):
        self.shown("opencode-cursor-prompt", None)
        self.assertFalse(watch._send_enter(SEAT, lambda _: None))
        self.assertEqual(self.keys, [])

    def test_a_side_chat_on_the_screen_takes_no_key(self):
        """Codex's `/side`: over the seat's own chat, or beside it.  Its tabs off real 0.180.0 captures:
        one's, then of several that do not all fit, with more to the right, on both sides, to the left."""
        config.save_session(config.load(), SEAT["name"], "astra", ["astra"], {"cwd": "/"})
        self.shown("codex-covered", None)
        strips = (self.pane.split("\n")[0], "   hi         ×   two        ×  › +  ›",
                  "‹  two   ×  › +  ›", "‹  two        ×   a longer … ×    +  ›")
        for name, key in ("codex-prompt", "Enter"), ("codex-limit-chooser", "Escape"):
            self.shown(name, None)
            own = self.pane
            over = [tabs + "\n" + own for tabs in strips]
            beside = ["\n".join("  Worked for 3s • 00:42   │" + row for row in pane.split("\n"))
                      for pane in over]
            for self.pane in *over, *beside, "", own:
                with self.subTest(name, pane=self.pane):
                    self.keys = []
                    watch._send_enter(SEAT, print) if key == "Enter" else watch.dismiss(SEAT, "codex")
                    self.assertEqual(self.keys, [(key,)] if self.pane == own else [])

    def test_a_harness_keeping_no_cursor_there_is_never_asked(self):
        config.save_session(config.load(), SEAT["name"], "opus", ["opus"], {"cwd": "/"})
        self.shown("opencode-cursor-model-dialog", 11)
        self.assertFalse(watch.off_composer(SEAT))


if __name__ == "__main__":
    unittest.main()

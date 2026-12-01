"""A dialog drawn in place of one a look put away is put away by the same look.

On a workspace spend-cap refusal (Codex 0.172.0, 1 Dec 2026), Escape puts Codex's `Request
increase?` dialog away and Codex draws its `Approaching rate limits` chooser (`asking.limit`) in
its place: another rule with an `answer`.  `watch.dismiss` answers that screen too under the same
lock, restarting its wait, and answers each rule at most once a call so a dialog drawn again on
Escape gets one Escape and stands when the wait is over.  Black-box: `AK_BIN` runs from outside
through tests/fixtures/akbin.py, on a Codex seat built as
tests/test_key_codexs_request_increase_dialog_is_put_away.py builds one, its look run by Codex's
hook (`fixtures.hookdrive.Hooks(home, "codex")`) while `watch.tick.lock` is held.
"""

import fcntl
import json
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import FIXTURES, Seat
from fixtures.hookdrive import Hooks
from test_key_codexs_request_increase_dialog_is_put_away import PROXIES, WIDE

# Draws SCREEN, keeps every key it receives in TYPED, and on each Esc steps to the next screen
# in STEPS (redrawing the same screen again when STEPS is empty).
HARNESS = r"""
import os, re, select, sys, tty
from pathlib import Path
sys.path.insert(0, FIXTURES)
from akpane import stamp
steps = [Path(FIXTURES, name).read_bytes() for name in STEPS]
typed, screen, drawn = b"", Path(sys.argv[1]).read_bytes(), None
tty.setraw(0)
while True:
    if drawn != (screen, len(typed)):
        drawn = screen, len(typed)
        frame = screen.decode().rstrip("\n").replace("\n", "\r\n")
        os.write(1, f"\x1b[H\x1b[2J{frame}\x1b]2;{stamp(screen, len(typed))}\x1b\\".encode())
    if select.select([0], [], [], 0.05)[0]:
        if not (got := os.read(0, 4096)):
            break
        typed += got
        with open(sys.argv[2], "ab") as keep:
            keep.write(got)
        for _ in re.finditer(rb"\x1b(?!\[)", got):
            if steps:
                screen = steps.pop(0)
"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ADialogDrawnInPlaceOfOnePutAwayIsPutAwayToo(unittest.TestCase):
    def seat(self, *steps):
        self.home = home = Home()
        lock = None
        self.addCleanup(lambda: (home.close(), lock and lock.close()))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["astra"], providers={"openai": {"accounts": ["default"]}})
        fakeadapter.install(home, codex="pass")
        seat = Seat(home, "acme", model="astra", screen=WIDE, alive=False, composer="›",
                    record={"conversation": "4b2d6f81-0c3e-4a7b-9d2f-3e5a7b9c1d2e", "account": "default"})
        seat.program = home.root / "panes" / "dialogs.py"
        seat.program.write_text(f"FIXTURES = {str(FIXTURES)!r}\nSTEPS = {list(steps)!r}\n{HARNESS}")
        seat.start()
        # `WIDE` is 6 rows tall; fit the chooser and prompt drawn in its place without clipping.
        resized = home.tmux("resize-window", "-t", "=acme:", "-x", "120", "-y", "24")
        self.assertEqual(resized.code, 0, resized.err)
        now = time.time()
        meter = {"provider": "openai", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 100, "window_secs": 604800, "resets_at": now + 259200}]}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
                   "providers": {"openai": {**meter, "accounts": {"default": meter}}}})
        # Hold the tick lock as a running tick does so no tick can run meanwhile.
        lock = (home.path / ".agentkit/state/watch.tick.lock").open("a+")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return seat

    def look(self, seat):
        fired = Hooks(self.home, "codex").fire(
            "UserPromptSubmit", {"prompt": "go"}, seat="acme", pane=seat, finished=True)
        self.assertEqual(fired.code, 0, fired)

    def why(self):
        done = self.home.ak("orch", "why", "acme")
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def test_chooser_drawn_after_dialog_is_put_away_by_the_same_look(self):
        seat = self.seat("codex-limit-chooser-pane.txt", "codex-prompt-pane.txt")
        self.look(seat)
        self.assertEqual(seat.typed(), "\x1b\x1b")
        published = json.loads((self.home.path / ".agentkit/state/seat-acme.json").read_text())
        self.assertNotEqual(published["word"], "needs you")
        self.assertNotRegex(self.why(), r"rule:\s+asking\b")

    def test_dialog_drawn_again_on_every_escape_gets_one_escape(self):
        seat = self.seat()
        self.look(seat)
        self.assertEqual(seat.typed(), "\x1b")


if __name__ == "__main__":
    unittest.main()

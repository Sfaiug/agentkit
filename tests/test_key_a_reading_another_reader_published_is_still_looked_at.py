"""A reading another reader published first is still looked at by the seat's own look.

Black-box: a real tmux seat (`tests/fixtures/akseat.py`) runs `AK_BIN`'s `ak orch why` and the
seat wrapper (`adapters/claude.sh interactive`) around a fake Claude.  When `ak orch why`
publishes a limit menu before the wrapper checks, the wrapper's look still puts it away (Escape
is typed into the pane) and the seat's word reads `idle` from the prompt drawn after; returning
to a looked prompt after `ak orch why` published a question restores `idle` too.  The whole file
runs in one box (`rerun_boxed`) so a tick started by dismissal cannot reach the host's /tmp.
"""

import fcntl
import json
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home, rerun_boxed
from fixtures.akseat import FIXTURES, Seat
from fixtures.hookdrive import Hooks, ROOT

BOUND = 60      # seconds any look may take on a loaded host
# Draws `screen` in place without clearing first (the pane already holds it), records every byte
# typed into it, and on Escape alone draws `after` when given.
FAKE = """#!{python}
import os, select, tty
from pathlib import Path
tty.setraw(0)
draw = lambda p, prefix="": os.write(
    1, (prefix + Path(p).read_text("utf-8").rstrip("\\n").replace("\\n", "\\r\\n")).encode())
draw({screen!r}, "\\x1b[H")
while True:
    if not select.select([0], [], [], 0.05)[0]:
        continue
    got = os.read(0, 4096)
    if not got:
        break
    with open({typed!r}, "ab") as out:
        out.write(got)
    if {after!r} and got == b"\\x1b":
        draw({after!r}, "\\x1b[H\\x1b[2J")
"""
PREDRAW = (
    "import pathlib, sys; "
    "sys.stdout.write(pathlib.Path(sys.argv[1]).read_text('utf-8').rstrip('\\n').replace('\\n', '\\r\\n'))"
)


def seat_word(path):
    """The seat's published word alone, or None until the record holds one."""
    try:
        return json.loads(path.read_text()).get("word")
    except (OSError, ValueError):
        return None


def typed_bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnotherReaderPublishedFirst(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        # Hold the tick lock so a tick started by dismissal exits at once: this key tests the look.
        lock = (self.home.path / ".agentkit/state/watch.tick.lock").open("a+")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(lambda: (self.home.close(), lock.close()))
        self.hooks = Hooks(self.home)

    def wait_until(self, check, describe):
        deadline = time.monotonic() + BOUND
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail(describe())

    def wrap_after_why(self, name, published_screen, wrapped_screen, after="",
                       published_word="needs you"):
        seat = Seat(self.home, name, screen="claude-prompt-pane.txt")
        self.assertEqual(self.hooks.fire("Stop", {}, seat=name, pane=seat, finished=True).code, 0)
        path = self.home.path / ".agentkit" / "state" / f"seat-{name}.json"
        self.assertEqual(seat_word(path), "idle")
        seat.show(published_screen)
        why = self.home.ak("orch", "why", name)
        self.assertEqual(why.code, 0, why.err)
        self.assertEqual(seat_word(path), published_word)
        if wrapped_screen != published_screen:
            # match the pane size to the screen the fake will draw
            seat.show(wrapped_screen)
        typed = self.home.root / f"{name}.typed"
        self.home.fake("claude", FAKE.format(
            python=sys.executable, screen=str(FIXTURES / wrapped_screen), typed=str(typed),
            after=str(FIXTURES / after) if after else ""))
        told = {"AGENTKIT_SESSION": name, "AGENTKIT_ACCOUNT": "",
                "AGENTKIT_RULEBOOK": str(self.home.write("rb.md", "rb\n")),
                "AGENTKIT_FIRST_PROMPT": "", "AGENTKIT_CLAUDE_CHECKED": "1"}
        printed = self.home.run("bash", str(ROOT / "adapters" / "claude.sh"), "interactive",
                                "claude-opus-5-5", "high", env=told, cwd=seat.cwd)
        self.assertEqual(printed.code, 0, printed.err)
        # Draw the screen before the wrapper starts so its first capture never sees a blank pane
        # cleared by `respawn-pane`.
        predraw = shlex.join([sys.executable, "-c", PREDRAW, str(FIXTURES / wrapped_screen)])
        wrapped = shlex.join(shlex.split(printed.out))
        done = self.home.tmux("respawn-pane", "-k", "-t", seat.pane, "-c", str(seat.cwd),
                              f"{predraw}; exec {wrapped}")
        self.assertEqual(done.code, 0, done.err)
        return path, typed

    def test_a_limit_menu_orch_why_published_first_is_still_dismissed_by_the_wrapper(self):
        path, typed = self.wrap_after_why("acme", "claude-limit-menu-pane.txt",
                                          "claude-limit-menu-pane.txt", "claude-prompt-pane.txt",
                                          published_word="working")
        self.wait_until(
            lambda: seat_word(path) == "idle" and typed_bytes(typed) == b"\x1b",
            lambda: (f"wrapper never dismissed limit menu: word={seat_word(path)!r}, "
                     f"typed={typed_bytes(typed)!r}"),
        )

    def test_returning_to_looked_reading_after_orch_why_published_another_is_looked_at(self):
        path, _ = self.wrap_after_why("beta", "claude-question-pane.txt", "claude-prompt-pane.txt")
        self.wait_until(
            lambda: seat_word(path) == "idle",
            lambda: f"wrapper never looked at prompt again: word={seat_word(path)!r}",
        )


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()

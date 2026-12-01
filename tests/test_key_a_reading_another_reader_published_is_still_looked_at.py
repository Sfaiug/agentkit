"""A reading another reader published first is still looked at by the seat's own look.

Black-box: a real tmux seat (`tests/fixtures/akseat.py`) runs `AK_BIN`'s `ak orch why` and the
seat wrapper (`adapters/claude.sh interactive`) around a fake harness.  When `ak orch why`
publishes a new reading first, the wrapper still runs the seat's own look (dismissing a limit
menu); returning to a looked reading after `ak orch why` published another still looks too.
"""

import json, shlex, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import FIXTURES, Seat
from fixtures.hookdrive import Hooks, ROOT

PROMPT = ["at_prompt", "Stop", ""]
FAKE = """#!{python}
import os, re, select, tty
from pathlib import Path
tty.setraw(0)
show = lambda p: os.write(1, ("\\x1b[H\\x1b[2J" + Path(p).read_text("utf-8").rstrip("\\n").replace("\\n", "\\r\\n")).encode())
show({screen!r})
while True:
    if not select.select([0], [], [], 0.05)[0]: continue
    got = os.read(0, 4096)
    if not got: break
    with open({typed!r}, "ab") as out: out.write(got)
    if {after!r} and re.search(rb"\\x1b(?!\\[)", got): show({after!r})
"""


def settled(path):
    deadline, got = time.monotonic() + 60, {}
    while time.monotonic() < deadline:
        try:
            got = json.loads(path.read_text())
        except (OSError, ValueError):
            got = {}
        if (got.get("word"), got.get("word_from"), got.get("looked_from")) == ("idle", PROMPT, PROMPT):
            return got
        time.sleep(0.1)
    return got


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnotherReaderPublishedFirst(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.hooks = Hooks(self.home)

    def wrap_after_why(self, name, published_screen, wrapped_screen, after=""):
        seat = Seat(self.home, name, screen="claude-prompt-pane.txt")
        self.assertEqual(self.hooks.fire("Stop", {}, seat=name, pane=seat, finished=True).code, 0)
        seat.show(published_screen)
        self.assertEqual(self.home.ak("orch", "why", name).code, 0)
        path = self.home.path / ".agentkit" / "state" / f"seat-{name}.json"
        before = json.loads(path.read_text())
        self.assertEqual((before["word"], before["looked_from"]), ("needs you", PROMPT))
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
        done = self.home.tmux("respawn-pane", "-k", "-t", seat.pane, "-c", str(seat.cwd),
                              shlex.join(shlex.split(printed.out)))
        self.assertEqual(done.code, 0, done.err)
        return settled(path), typed

    def test_a_limit_menu_orch_why_published_first_is_still_dismissed_by_the_wrapper(self):
        after, typed = self.wrap_after_why("acme", "claude-limit-menu-pane.txt",
                                           "claude-limit-menu-pane.txt", "claude-prompt-pane.txt")
        self.assertEqual(after.get("word"), "idle", after)
        self.assertIn(b"\x1b", typed.read_bytes())

    def test_returning_to_looked_reading_after_orch_why_published_another_is_looked_at(self):
        after, _ = self.wrap_after_why("beta", "claude-question-pane.txt", "claude-prompt-pane.txt")
        self.assertEqual(after.get("word"), "idle", after)


if __name__ == "__main__":
    unittest.main()

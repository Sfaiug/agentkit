"""ak puts away Codex's `Request increase?` dialog before it looks at the seat.

On a workspace spend-cap or credit refusal (0.172.0, 30 Nov 2026), a look sends Escape alone on
120- and 80-column shapes with `› ` on either row, leaves `Usage limit` untouched as
`draft.picker`, and still reads 0.172.0's rate-limit chooser as `asking.limit`.  Black-box:
`AK_BIN` runs from outside through tests/fixtures/akbin.py.
"""

import json
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, Seat

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
FINE = {"mem_total_mb": 16000, "cpus": 8, "load": 0.1, "free_mb": 12000}
TAIL = "  1. Yes (y)\n› 2. No (default) (n)\n  enter select · esc back\n"
WIDE = (
    "■ You hit your spend cap set by the owner of your workspace. Ask an owner to increase your spend cap to continue.\n"
    "  Usage limit reached\n"
    "  Request a limit increase from your owner to continue using codex. Request increase?\n" + TAIL)
NARROW = (
    "  Usage limit reached\n"
    "  Request a limit increase from your owner to continue using codex. Request\n"
    "  increase?\n" + TAIL)
# Draws SCREEN, keeps every key it receives in TYPED, and on Esc draws Codex's empty prompt.
HARNESS = r"""
import os, re, select, sys, tty
from pathlib import Path
sys.path.insert(0, FIXTURES)
from akpane import stamp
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
        if re.search(rb"\x1b(?!\[)", got):
            screen = Path(FIXTURES, "codex-prompt-pane.txt").read_bytes()
"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CodexsRequestIncreaseDialogIsPutAway(unittest.TestCase):
    def seat(self, screen):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["astra"], providers={"openai": {"accounts": ["default"]}})
        fakeadapter.install(home, codex="pass")
        seat = Seat(home, "acme", model="astra", screen=screen, alive=False, composer="›",
                    record={"conversation": "4b2d6f81-0c3e-4a7b-9d2f-3e5a7b9c1d2e", "account": "default"})
        seat.program = home.root / "panes" / "increase.py"
        seat.program.write_text(f"FIXTURES = {str(FIXTURES)!r}\n{HARNESS}")
        seat.start()
        now = time.time()
        meter = {"provider": "openai", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 100, "window_secs": 604800, "resets_at": now + 259200}]}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now,
                   "providers": {"openai": {**meter, "accounts": {"default": meter}}}})
        return seat

    def tick(self):
        if not boxable():
            self.skipTest("no bwrap able to box a tick here")
        done = self.home.ak("watch", boxed=True, env={"AK_HOST_READINGS": json.dumps(FINE)})
        self.assertEqual(done.code, 0, done.out + done.err)

    def why(self):
        done = self.home.ak("orch", "why", "acme")
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def test_a_look_sends_escape_and_nothing_else_for_each_dialog_shape(self):
        yes_first = NARROW.replace(TAIL, "› 1. Yes (y)\n  2. No (default) (n)\n  enter select · esc back\n")
        for name, screen in (("120-cols", WIDE), ("80-cols", NARROW), ("yes-selected", yes_first)):
            with self.subTest(shape=name):
                seat = self.seat(screen)
                self.tick()
                self.assertEqual(seat.typed(), "\x1b")

    def test_another_heading_gets_no_key_and_reads_draft_picker(self):
        seat = self.seat(WIDE.replace("  Usage limit reached\n", "  Usage limit\n"))
        self.tick()
        self.assertEqual(seat.typed(), "")
        self.assertRegex(self.why(), r"authority:\s+screen\s+rule:\s+draft\.picker\b")

    def test_approaching_rate_limits_chooser_still_reads_asking_limit(self):
        self.seat("codex-limit-chooser-pane.txt")
        self.assertRegex(self.why(), r"authority:\s+screen\s+rule:\s+asking\.limit\b")


if __name__ == "__main__":
    unittest.main()

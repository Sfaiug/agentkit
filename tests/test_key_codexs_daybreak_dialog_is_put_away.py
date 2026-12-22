"""ak puts away Codex's `Turn on Daybreak?` dialog when `continue_safety_pause` is on.

After a safety refusal (0.179.0, 21 Dec 2026), with `continue_safety_pause = true`, a tick
sends Escape alone on the captured shape, the model-already-supports-it shape, and with `›`
on `Not now`.  With the setting absent (the default), a tick sends nothing and `ak orch why`
reads the new rule as `asking` (`needs you`), and flipping the setting on takes effect at the
next tick without restarting the seat.  A near-miss picker without the Daybreak row gets no
key either way and reads `draft.picker`.  Black-box: `AK_BIN` runs from outside through
tests/fixtures/akbin.py.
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
CAPTURED = (
    "ⓘ This content can’t be shown\n"
    "  This model doesn’t support Daybreak Blue. You can switch models for authorized security work. Some limits still apply.\n"
    "  Learn more: https://help.openai.com/en/articles/20001326\n"
    "\n\n"
    "  Turn on Daybreak for this chat?\n"
    "\n\n"
    "› 1. Switch to GPT-6-Sol and enable Daybreak\n"
    "  2. Not now\n"
    "\n"
    "  enter select · esc back\n"
)
SUPPORTED = (
    "  Turn on Daybreak for your next request?\n"
    "\n\n"
    "› 1. Enable Daybreak\n"
    "  2. Not now\n"
    "\n"
    "  enter select · esc back\n"
)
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
class CodexsDaybreakDialogIsPutAway(unittest.TestCase):
    def configure(self, settings=None):
        akconfig.write(self.home, ["astra"], providers={"openai": {"accounts": ["default"]}},
                       settings=settings)

    def seat(self, screen, settings=None):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        self.configure(settings)
        fakeadapter.install(home, codex="pass")
        seat = Seat(home, "acme", model="astra", screen=screen, alive=False, composer="›",
                    record={"conversation": "7c9e2a14-5b8d-4f31-a6e0-1d9c3b5e7f2a", "account": "default"})
        seat.program = home.root / "panes" / "daybreak.py"
        seat.program.write_text(f"FIXTURES = {str(FIXTURES)!r}\n{HARNESS}")
        seat.start()
        now = time.time()
        meter = {"provider": "openai", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800, "resets_at": now + 259200}]}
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

    def test_setting_on_sends_escape_and_nothing_else_for_each_shape(self):
        not_now = CAPTURED.replace("› 1. ", "  1. ").replace("  2. Not now", "› 2. Not now")
        for name, screen in (("captured", CAPTURED), ("supported", SUPPORTED), ("not-now", not_now)):
            with self.subTest(shape=name):
                seat = self.seat(screen, settings={"continue_safety_pause": True})
                self.tick()
                self.assertEqual(seat.typed(), "\x1b")

    def test_setting_absent_sends_no_key_reads_asking_and_flipping_on_puts_it_away(self):
        seat = self.seat(CAPTURED)
        self.tick()
        self.assertEqual(seat.typed(), "")
        why = self.why()
        self.assertRegex(why, r"^acme\s+needs you\b")
        self.assertRegex(why, r"authority:\s+screen\s+rule:\s+asking\.daybreak\b")
        self.configure({"continue_safety_pause": True})
        self.tick()
        self.assertEqual(seat.typed(), "\x1b")
        self.assertRegex(self.why(), r"^acme\s+idle\b")

    def test_near_miss_gets_no_key_and_reads_draft_picker(self):
        near_miss = CAPTURED.replace("› 1. Switch to GPT-6-Sol and enable Daybreak\n  2. Not now",
                                     "› 1. Not now")
        for label, settings in (("off", None), ("on", {"continue_safety_pause": True})):
            with self.subTest(setting=label):
                seat = self.seat(near_miss, settings=settings)
                self.tick()
                self.assertEqual(seat.typed(), "")
                self.assertRegex(self.why(), r"authority:\s+screen\s+rule:\s+draft\.picker\b")


if __name__ == "__main__":
    unittest.main()

"""A failed turn's look looks again at a screen its harness redrew while the look decided.

A harness that leaves `working` and fires its failed-turn hook before drawing the refusal lets
`settle_account` capture the prompt first, so `seat_account` finds the redrawn screen changed
under its lock ("nor typing") and returns `"redrawn"`.  `settle_account` then captures and looks
again until a pass answers otherwise or `RECORD_WAIT` has passed since its first pass, keeping
the guard strict when the screen keeps changing.  Black-box (`AK_BIN`, tests/fixtures/akbin.py),
on the fixtures of tests/test_key_a_failed_turns_look_settles_on_the_screen_its_turn_ended_on.py.
"""

import json
import re
import shlex
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home
from fixtures.akseat import FIXTURES, PANE, Seat, _size
from fixtures.hookdrive import Hooks

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
CONVERSATION = "3f8a6c1d-7e2b-4d9a-a4e1-9c5b2f8d1a6e"
LIMIT = "You've hit your session limit · resets 3:20pm (Europe/Berlin)"
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [{"type": "text", "text": LIMIT}]}}
REDRAW = (
    "import json, os, pathlib, subprocess, sys, time, zlib\n"
    "spec, tmux, sock, tdir, pane, screen, typed = sys.argv[1:]\n"
    "p = pathlib.Path(spec)\n"
    "if not p.exists(): sys.exit(0)\n"
    "d = json.loads(p.read_text())\n"
    "if d.get('every'):\n"
    " d['n'] = d.get('n', 0) + 1; text, w, h = d['every'].replace('{n}', str(d['n'])), d['w'], d['h']\n"
    "elif d.get('once'): text, w, h = d.pop('once')\n"
    "else: sys.exit(0)\n"
    "p.write_text(json.dumps(d)); env = {**os.environ, 'TMUX_TMPDIR': tdir}\n"
    "subprocess.run([tmux, '-L', sock, 'resize-window', '-t', pane, '-x', str(w), '-y', str(h)], env=env, check=True)\n"
    "sf, raw = pathlib.Path(screen), text.encode('utf-8'); swap = sf.with_suffix('.swap')\n"
    "swap.write_bytes(raw); swap.replace(sf)\n"
    "tf = pathlib.Path(typed); want = f'akpane {zlib.crc32(raw):08x} {tf.stat().st_size if tf.exists() else 0}'\n"
    "end = time.monotonic() + 30\n"
    "while time.monotonic() < end:\n"
    " if subprocess.run([tmux, '-L', sock, 'display-message', '-p', '-t', pane, '#{pane_title}'],\n"
    "   env=env, capture_output=True, text=True).stdout.rstrip('\\n') == want: sys.exit(0)\n"
    " time.sleep(0.02)\n"
    "sys.exit(1)\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux here")
class FailedTurnsLookLooksAgainAtRedrawnScreen(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["default", "second"]}})
        self.claude = fakeadapter.install(home, claude="pass")["claude"]
        self.seat = Seat(home, "acme", screen="claude-prompt-pane.txt",
                         record={"conversation": CONVERSATION, "account": "default"})
        self.claude.answer("interactive", shlex.join(
            [sys.executable, str(PANE), str(self.seat.screen_file), str(self.seat.typed_file)]))
        self.spec = home.root / "redraw.json"
        hook = shlex.join([sys.executable, "-c", REDRAW, str(self.spec), REAL_TMUX, SOCKET,
                           str(home.tmux_dir), self.seat.pane, str(self.seat.screen_file),
                           str(self.seat.typed_file)])
        self.claude.script.write_text(self.claude.script.read_text().replace(
            "#!/bin/sh\n", f'#!/bin/sh\nif [ "$1" = auth ]; then {hook} || exit 1; fi\n', 1))
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(self.seat.cwd))
        self.conversation = home.path / f".claude/projects/{folder}/{CONVERSATION}.jsonl"
        self.conversation.parent.mkdir(parents=True)
        (home.path / ".claude-second").mkdir()
        (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
        self.hooks = Hooks(home)
        now = time.time()
        reading = lambda used: {"provider": "anthropic", "resets": 0, "meters": [
            {"name": "session", "used": used, "window_secs": 18000, "resets_at": now + 10800},
            {"name": "weekly_all", "used": 30, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading(20), "accounts": {"default": reading(20), "second": reading(10)}}}})

    def fire(self, event, payload):
        return self.hooks.fire(event, payload, seat="acme", pane=self.seat, finished=True).code

    def fail_turn(self, spec):
        self.conversation.write_text(json.dumps(
            {"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        self.assertEqual(self.fire("UserPromptSubmit", {"prompt": "go"}), 0)
        with self.conversation.open("a") as conversation:
            conversation.write(json.dumps(REFUSED) + "\n")
        self.spec.write_text(json.dumps(spec))
        self.assertEqual(
            self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT}), 0)

    def usage(self, account):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)["providers"]["anthropic"]["accounts"][account]["exhausted"]

    def test_refusal_drawn_while_deciding_parks_and_reopens_on_the_second_login(self):
        refusal = (FIXTURES / "claude-session-limit-pane.txt").read_text(encoding="utf-8")
        self.fail_turn({"once": [refusal, *_size(refusal)]})
        self.assertNotIn("once", json.loads(self.spec.read_text()), "auth never redrew the screen")
        self.assertGreaterEqual(len(self.claude.calls("auth")), 2)
        self.assertEqual((self.usage("default"), self.usage("second")), (True, False))
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual(record.get("account"), "second")
        [opened] = self.claude.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn("Continue that turn", opened["env"].get("AGENTKIT_FIRST_PROMPT") or "")

    def test_screen_changing_while_each_pass_decides_parks_and_reopens_nothing(self):
        lines = (FIXTURES / "claude-prompt-pane.txt").read_text(encoding="utf-8").splitlines()
        lines[10] = "  frame {n}"
        changing = "\n".join(lines) + "\n"
        w, h = _size(changing)
        self.fail_turn({"every": changing, "w": w, "h": h})
        self.assertGreaterEqual(json.loads(self.spec.read_text()).get("n", 0), 2)
        self.assertGreaterEqual(len(self.claude.calls("auth")), 2)
        self.assertEqual((self.usage("default"), self.usage("second")), (False, False))
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual(record.get("account"), "default")
        self.assertEqual(self.claude.calls("interactive"), [])


if __name__ == "__main__":
    unittest.main()

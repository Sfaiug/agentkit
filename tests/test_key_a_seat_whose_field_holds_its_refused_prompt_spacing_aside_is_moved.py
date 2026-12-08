"""A seat refused for usage whose input field holds its refused prompt moves to a login with room."""

import json
import shlex
import sys
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat, _size
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading
from test_key_a_seat_whose_input_field_holds_its_refused_prompt_is_resumed import (
    opencode_draft_screen, opencode_session)
from test_key_opencode_free_limit_waits import SESSION
from test_key_usage_return_resumes_every_harness import ACCOUNT_LINE, MODELS

ROWS = (
    "Rename the acme report and check",
    "every monthly total against the ledger.",
)
PROMPT = " ".join(ROWS)

# Redraw the pane once the move asks for its reopen command, before its last look reads the pane.
STAGE_EDIT = (
    "import json, os, pathlib, subprocess, sys, time, zlib\n"
    "spec, tmux, sock, tdir, pane, screen, typed = sys.argv[1:]\n"
    "p = pathlib.Path(spec)\n"
    "if not p.exists(): sys.exit(0)\n"
    "text, w, h = json.loads(p.read_text()); p.unlink()\n"
    "env = {**os.environ, 'TMUX_TMPDIR': tdir}\n"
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


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class RefusedPromptInFieldMovesToLoginWithRoom(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.now = time.time()
        akconfig.write(self.home, [MODELS["opencode"]],
                       providers={"mimo": {"mode": "subscription",
                                           "accounts": ["default", "second"]}})
        self.opencode = fakeadapter.install(self.home, opencode="pass")["opencode"]
        entry = {**reading(self.now, 10), "provider": "mimo", "resets": 0, "probed_at": self.now}
        self.opencode.answer("usage", json.dumps(reading(self.now, 10)))
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": self.now, "reset_checked_at": self.now,
            "providers": {"mimo": {**entry, "accounts": {"default": entry, "second": entry}}}})

    def opencode_seat(self, rows):
        seat = Seat(self.home, "fix-api-opencode", model=MODELS["opencode"],
                    screen=opencode_draft_screen(rows),
                    record={"conversation": SESSION, "account": "default"}, composer="┃")
        # Reset in the future so the tick parks the first login rather than retrying in place.
        opencode_session(self.home, self.now + 590, PROMPT)
        working = (FIXTURES / "opencode-working-pane.txt").read_text(encoding="utf-8")
        screens = self.home.write("acme-opencode-screens.json", {ACCOUNT_LINE: working})
        self.opencode.answer("interactive", shlex.join([
            sys.executable, str(PANE), str(FIXTURES / "opencode-prompt-pane.txt"),
            str(seat.typed_file), "┃  Ask anything…", str(screens)]))
        return seat

    def parked(self, account):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return bool(json.loads(done.out)["providers"]["mimo"]["accounts"][account].get("exhausted"))

    def account(self, seat):
        return json.loads((self.home.path / f".agentkit/state/session-{seat.name}.json")
                          .read_text()).get("account")

    def pane_pid(self, seat):
        done = self.home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_pid}")
        self.assertEqual(done.code, 0, done.err)
        return done.out.strip()

    def test_refused_prompt_over_two_rows_parks_first_login_and_reopens_on_second(self):
        seat = self.opencode_seat(ROWS)
        before_pid = self.pane_pid(seat)
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual((self.parked("default"), self.parked("second")), (True, False))
        [opened] = self.opencode.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn(SESSION, opened["argv"])
        self.assertEqual(self.account(seat), "second")
        self.assertNotEqual(self.pane_pid(seat), before_pid)

    def test_one_word_changed_in_field_keeps_seat_and_leaves_first_login_unparked(self):
        seat = self.opencode_seat((ROWS[0], ROWS[1].replace("ledger.", "totals.")))
        before, before_pid = seat.capture(), self.pane_pid(seat)
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual(self.opencode.calls("interactive"), [])
        self.assertEqual((self.parked("default"), self.parked("second")), (False, False))
        self.assertEqual(self.account(seat), "default")
        self.assertEqual(self.pane_pid(seat), before_pid)
        self.assertEqual(seat.capture(), before)
        self.assertEqual(seat.typed(), "")

    def test_word_added_after_decision_and_before_last_look_keeps_seat(self):
        seat = self.opencode_seat(ROWS)
        before_pid = self.pane_pid(seat)
        edited = opencode_draft_screen((ROWS[0], f"{ROWS[1]} please"))
        spec = self.home.root / "edit-before-last-look.json"
        spec.write_text(json.dumps([edited, *_size(edited)]))
        hook = shlex.join([sys.executable, "-c", STAGE_EDIT, str(spec), REAL_TMUX, SOCKET,
                           str(self.home.tmux_dir), seat.pane, str(seat.screen_file),
                           str(seat.typed_file)])
        self.opencode.script.write_text(self.opencode.script.read_text().replace(
            "#!/bin/sh\n", f'#!/bin/sh\nif [ "$1" = interactive ]; then {hook} || exit 1; fi\n', 1))
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertFalse(spec.exists(), "staged edit never ran before the last look")
        self.assertEqual(self.pane_pid(seat), before_pid)
        self.assertEqual(self.account(seat), "default")
        self.assertIn("please", seat.capture())
        self.assertEqual(seat.typed(), "")
        state = json.loads((self.home.path / f".agentkit/state/seat-{seat.name}.json").read_text())
        self.assertIsNone(state.get("usage_wait"))


if __name__ == "__main__":
    unittest.main()

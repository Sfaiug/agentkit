"""A refused prompt shown whole on thirteen rows still moves its seat to a login with room."""

import json
import shlex
import sys
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
from test_key_a_refill_resumes_waiting_seats_in_the_same_tick import reading
from test_key_a_seat_whose_input_field_holds_its_refused_prompt_is_resumed import (
    opencode_draft_screen, opencode_session)
from test_key_opencode_free_limit_waits import SESSION
from test_key_usage_return_resumes_every_harness import ACCOUNT_LINE, MODELS

ROWS = tuple(f"Check acme ledger section {n} against the monthly report." for n in range(1, 14))


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class RefusedPromptOnManyRowsMovesToLoginWithRoom(unittest.TestCase):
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

    def opencode_seat(self, shown_rows, refused_prompt):
        seat = Seat(self.home, "fix-api-opencode", model=MODELS["opencode"],
                    screen=opencode_draft_screen(shown_rows),
                    record={"conversation": SESSION, "account": "default"}, composer="┃")
        opencode_session(self.home, self.now + 590, refused_prompt)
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

    def test_refused_prompt_shown_whole_on_thirteen_rows_moves_to_second_login(self):
        self.assertEqual(len(ROWS), 13)
        seat = self.opencode_seat(ROWS, " ".join(ROWS))
        before_pid = self.pane_pid(seat)
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual((self.parked("default"), self.parked("second")), (True, False))
        [opened] = self.opencode.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn(SESSION, opened["argv"])
        self.assertEqual(self.account(seat), "second")
        self.assertNotEqual(self.pane_pid(seat), before_pid)

    def test_one_word_changed_on_first_row_moves_nothing_and_types_nothing(self):
        edited = (ROWS[0].replace("ledger", "totals"), *ROWS[1:])
        seat = self.opencode_seat(edited, " ".join(ROWS))
        before, before_pid = seat.capture(), self.pane_pid(seat)
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual(self.opencode.calls("interactive"), [])
        self.assertEqual((self.parked("default"), self.parked("second")), (False, False))
        self.assertEqual(self.account(seat), "default")
        self.assertEqual(self.pane_pid(seat), before_pid)
        self.assertEqual(seat.capture(), before)
        self.assertEqual(seat.typed(), "")


if __name__ == "__main__":
    unittest.main()

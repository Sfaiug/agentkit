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
class TwoLogins(unittest.TestCase):
    """An OpenCode seat refused on its first login, a second login with room."""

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
        screens = self.home.write("acme-opencode-screens.json", {
            ACCOUNT_LINE: (FIXTURES / "opencode-working-pane.txt").read_text(encoding="utf-8")})
        self.opencode.answer("interactive", shlex.join([
            sys.executable, str(PANE), str(FIXTURES / "opencode-prompt-pane.txt"),
            str(seat.typed_file), "┃  Ask anything…", str(screens)]))
        return seat

    def state(self, seat):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        accts = json.loads(done.out)["providers"]["mimo"]["accounts"]
        pid = self.home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_pid}")
        self.assertEqual(pid.code, 0, pid.err)
        acct = json.loads((self.home.path / f".agentkit/state/session-{seat.name}.json")
                          .read_text()).get("account")
        return (bool(accts["default"].get("exhausted")), bool(accts["second"].get("exhausted")),
                acct, pid.out.strip())


class RefusedPromptOnManyRowsMovesToLoginWithRoom(TwoLogins):
    def test_refused_prompt_shown_whole_on_thirteen_rows_moves_to_second_login(self):
        self.assertEqual(len(ROWS), 13)
        seat = self.opencode_seat(ROWS, " ".join(ROWS))
        before_pid = self.state(seat)[3]
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        parked_first, parked_second, acct, after_pid = self.state(seat)
        self.assertEqual((parked_first, parked_second, acct), (True, False, "second"))
        self.assertNotEqual(after_pid, before_pid)
        [opened] = self.opencode.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn(SESSION, opened["argv"])

    def test_one_word_changed_on_first_row_moves_nothing_and_types_nothing(self):
        seat = self.opencode_seat((ROWS[0].replace("ledger", "totals"), *ROWS[1:]), " ".join(ROWS))
        before, before_pid = seat.capture(), self.state(seat)[3]
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual(self.opencode.calls("interactive"), [])
        self.assertEqual(self.state(seat), (False, False, "default", before_pid))
        self.assertEqual((seat.capture(), seat.typed()), (before, ""))


if __name__ == "__main__":
    unittest.main()

"""A seat whose field shows more than one row of its refused prompt's end, the prompt taller
than the field, moves to a login with room; usage back on the same login sends nothing."""

import unittest

import test_key_a_refused_prompt_shown_whole_on_many_rows_still_moves_the_seat as many_rows
from fixtures import akconfig
from fixtures.akseat import Seat
from test_key_a_seat_whose_input_field_holds_its_refused_prompt_is_resumed import (
    opencode_draft_screen, opencode_session)
from test_key_opencode_free_limit_waits import SESSION
from test_key_usage_return_resumes_every_harness import MODELS, refill, usage_wait

ROWS = tuple(f"Check acme ledger section {n} against the monthly report." for n in range(1, 19))
PROMPT = " ".join(ROWS)


class FieldShowingTheEndOfItsRefusedPrompt(many_rows.TwoLogins):
    def held(self, shown_rows):
        seat = self.opencode_seat(shown_rows, PROMPT)
        before, before_pid = seat.capture(), self.state(seat)[3]
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual(self.opencode.calls("interactive"), [])
        self.assertEqual(self.state(seat), (False, False, "default", before_pid))
        self.assertEqual((seat.capture(), seat.typed()), (before, ""))

    def test_last_sixteen_rows_move_the_seat_to_the_second_login(self):
        seat = self.opencode_seat(ROWS[2:], PROMPT)
        before_pid = self.state(seat)[3]
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        parked_first, parked_second, acct, after_pid = self.state(seat)
        self.assertEqual((parked_first, parked_second, acct), (True, False, "second"))
        self.assertNotEqual(after_pid, before_pid)
        [opened] = self.opencode.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn(SESSION, opened["argv"])

    def test_one_word_changed_in_a_shown_row_moves_nothing_and_types_nothing(self):
        self.held((*ROWS[2:10], ROWS[10].replace("ledger", "totals"), *ROWS[11:]))

    def test_last_row_alone_moves_nothing_and_types_nothing(self):
        self.held(ROWS[-1:])

    def test_usage_back_on_its_own_login_presses_no_enter(self):
        akconfig.write(self.home, [MODELS["opencode"]])
        seat = Seat(self.home, "fix-api-opencode", model=MODELS["opencode"],
                    screen=opencode_draft_screen(ROWS[2:]), record={"conversation": SESSION},
                    composer="┃", asks={"": "opencode-working-pane.txt"})
        opencode_session(self.home, self.now, PROMPT)
        usage_wait(self.home, seat, "opencode", self.now, continuing=True)
        tick = refill(self.home, {"opencode": self.opencode}, self.now)
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        self.assertEqual((seat.typed(), self.opencode.calls("interactive")), ("", []))


if __name__ == "__main__":
    unittest.main()

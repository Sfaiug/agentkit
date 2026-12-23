"""A paused seat reads `paused` unless only its owner can settle what stands."""

import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, look, notify, orch, update, watch


class PausedIsASeatsWord(Sandbox):
    def word(self, state):
        watch.seat_write("acme", state=state, began=9000, authority="screen")
        return watch.session_state("acme", session={"name": "acme"})["word"]

    def test_it_hides_no_question_and_no_turn_an_upgrade_would_break(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        self.assertEqual(self.word("working"), "working")
        config.set_seat_paused("acme", True)
        self.assertEqual([self.word("asking"), self.word("working")], ["needs you", "paused"])
        with patch.object(orch, "listing", return_value=[{"name": "acme"}]):
            self.assertEqual(update.working_sessions(config.load()), ["acme"])

    def test_a_menu_ak_closes_waits_for_play_and_one_its_key_left_is_the_owners(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        menu = {"answerable": True, "rule_key": "limit"}
        watch.seat_write("acme", **menu)
        self.assertEqual(self.word("asking"), "working")
        config.set_seat_paused("acme", True)
        for later in (0, watch.TICK_HUNG):
            self.assertEqual(watch.session_state("acme", 9001 + later,
                                                 session={"name": "acme"})["word"], "paused")
        watch.seat_write("acme", stood=["limit", 9000])
        self.assertEqual(self.word("asking"), "needs you")

    def test_it_has_no_time_beside_it_whatever_the_seat_read_before(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        watch.seat_write("acme", state="working", began=9000, authority="screen")
        self.assertEqual(watch.announce_state({"name": "acme"})["since"], 9000)
        config.set_seat_paused("acme", True)
        for _ in range(2):
            found = watch.announce_state({"name": "acme"})
            self.assertEqual((found["word"], found["since"]), ("paused", None))

    def test_a_pass_that_read_the_record_before_the_press_says_paused(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        with look.one_look():
            self.assertEqual(self.word("working"), "working")
            config.set_seat_paused("acme", True)
            self.assertEqual(self.word("working"), "paused")

    def test_a_pause_in_a_turn_a_question_stands_through_asks_it_no_second_time(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        seen = []
        with patch.dict(os.environ, {"AK_RUN_ROLE": ""}), \
                patch.object(notify, "needs_transition", return_value=0):
            notify.record("acme", "needs", "Which color?", time=9000)
            for state, paused in (("at_prompt", False), ("working", True), ("at_prompt", True)):
                config.set_seat_paused("acme", paused)
                word = self.word(state)
                notify.transition("acme", seat={"name": "acme"})
                seen.append((word, notify._card_read("acme")["episode"]))
        self.assertEqual([word for word, _ in seen], ["needs you", "needs you", "needs you"])
        self.assertEqual(len({episode for _, episode in seen}), 1)


if __name__ == "__main__":
    unittest.main()

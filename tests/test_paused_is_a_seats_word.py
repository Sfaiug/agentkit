"""A paused seat reads `paused` unless only its owner can settle what stands."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch, update, watch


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


if __name__ == "__main__":
    unittest.main()

"""A turn of a paused seat may end with work open (`turn_end.held`)."""

import unittest

from fixtures.sandbox import Sandbox
from agentkit import config, turn_end


class PausedSeatsTurnMayEnd(Sandbox):
    def stop(self):
        return turn_end.judge("acme", '{"hook_event_name":"Stop","last_assistant_message":"Half"}')

    def test_open_work_holds_no_paused_seat_and_an_unseen_question_does(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.rename_session("acme", "build")
        config.write_latch(config.stop_path("acme"), {"session": "acme", "turn": 9000, "blocks": 0})
        config.plan_path("build").write_text("- [ ] the parser parses · check: `false` · acme\n")
        self.assertIn('"block"', self.stop())
        config.set_seat_paused("build", True)
        self.assertEqual(self.stop(), "")
        turn_end.keep("build", "Which parser?")
        self.assertIn("Which parser?", self.stop())


if __name__ == "__main__":
    unittest.main()

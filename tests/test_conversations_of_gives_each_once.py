"""Each conversation a seat had is read once, where it was last (`notify.conversations_of`): a
record whose `left` names its current conversation, as one its move back resumed, gives it once,
as the current one; a `left` naming one twice gives it once, at its later place."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, harness, notify

MAIN, FALLBACK = {"harness": "claude", "conversation": "main"}, {"harness": "grokbuild",
                                                                    "conversation": "fallback"}


class ConversationsOfGivesEachOnce(Sandbox):
    def given(self, left):
        """(harness, conversation, whether it is the current one) of each the seat gives."""
        config.save_session(self.cfg, "acme", "opus", ["opus"], {
            "cwd": str(self.root / "acme"), "conversation": "main",
            "id_source": harness.LAUNCHER, "left": left})
        return [(plugin.name, conversation, "harness" not in record)
                for plugin, record, _, conversation in notify.conversations_of("acme")]

    def test_its_current_conversation_left_before_is_given_once_as_the_current_one(self):
        self.assertEqual(self.given([MAIN, FALLBACK]),
                         [("grokbuild", "fallback", False), ("claude", "main", True)])

    def test_one_left_twice_is_given_once_at_its_later_place(self):
        self.assertEqual(self.given([FALLBACK, {**MAIN, "conversation": "old"}, FALLBACK]),
                         [("claude", "old", False), ("grokbuild", "fallback", False),
                          ("claude", "main", True)])


if __name__ == "__main__":
    unittest.main()

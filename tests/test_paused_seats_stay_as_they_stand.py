"""ak moves a paused seat to no other login or model, and calls it stuck on nothing."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch, watch


class PausedSeatsStayAsTheyStand(Sandbox):
    def test_it_moves_nowhere_and_its_stall_begins_anew(self):
        cfg, names = config.load(), ["acme", "fix-api"]
        for name in names:
            config.save_session(cfg, name, "opus", ["opus"])
            config.change_session(name, lambda record, _: {
                **record, "continue_with": {"orchestrator": ["sol"]}})
        config.set_seat_paused("acme", True)
        moves = [watch.continue_marks(config.load_session(cfg, name), {"reason": "spent"})
                 for name in names]
        self.assertEqual(moves, [[], [("sol", False)]])
        self.assertEqual(watch.seat_account(cfg, {"name": "acme"}, "claude", "anthropic", "",
                                            False, print), "paused")
        stalls = {name: {"kind": "quiet", "since": 0, "pane": ""} for name in names}
        with patch.object(orch, "sessions", return_value=[{"name": name} for name in names]):
            watch.health(cfg, {"stalls": stalls}, True, print)
        self.assertEqual(list(stalls), ["fix-api"])


if __name__ == "__main__":
    unittest.main()

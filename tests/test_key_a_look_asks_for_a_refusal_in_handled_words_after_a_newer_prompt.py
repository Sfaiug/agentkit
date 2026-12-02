"""A look asks for a refusal in handled words once a newer prompt has been stamped.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Codex seat beside a real `ak watch` held at
`gh api user` (after seat health), holding the refusal's line as handled either before or after
the `UserPromptSubmit` the test fires, with the rollout ending in that same line completed after
the prompt.  The whole file runs in one box (`rerun_boxed`), so any detached tick a look starts
sweeps only this box's /tmp and reaches no host browser.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import BOXED, REAL_TMUX, rerun_boxed
import test_key_a_look_asks_for_a_seat_whose_record_ends_on_a_refusal as record_look


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ALookAsksForARefusalInHandledWordsAfterANewerPrompt(unittest.TestCase):
    codex_held_tick = record_look.ALookAsksForASeatWhoseRecordEndsOnARefusal.codex_held_tick
    tick_logs = record_look.ALookAsksForASeatWhoseRecordEndsOnARefusal.tick_logs
    finish = record_look.ALookAsksForASeatWhoseRecordEndsOnARefusal.finish
    look = record_look.ALookAsksForASeatWhoseRecordEndsOnARefusal.look
    parked = record_look.ALookAsksForASeatWhoseRecordEndsOnARefusal.parked

    def setup_refusal(self, handled_offset):
        seat, rollout, proc, release = self.codex_held_tick()
        prompt = json.loads((self.home.path / ".agentkit/state/stop-acme.json").read_text())["turn"]
        rollout.write_text(rollout.read_text() + record_look._refusal(prompt + 10))
        state = self.home.path / ".agentkit/state/seat-acme.json"
        saved = json.loads(state.read_text())
        state.write_text(json.dumps({
            **saved, "usage_refusal": {"line": record_look.REFUSAL, "at": prompt + handled_offset,
                                       "handled": True}}) + "\n")
        return seat, state, saved, proc, release

    def test_a_handled_refusal_before_the_prompt_has_the_look_ask_and_the_tick_park(self):
        seat, _state, _saved, proc, release = self.setup_refusal(-10)
        self.look(seat)
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_handled_refusal_after_the_prompt_makes_no_asking(self):
        seat, state, saved, proc, release = self.setup_refusal(20)
        self.look(seat)
        # Clear handled before releasing so any stray asking from the look would park `default`.
        state.write_text(json.dumps(saved) + "\n")
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": False, "second": False})


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()

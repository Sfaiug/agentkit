"""A refused Codex turn is dated by its `task_complete` entry's own `timestamp`, not `completed_at`.

Codex 0.172.0 writes `completed_at` in whole seconds and the entry's `timestamp` to the
millisecond, so a refusal on the login moved to within the continue prompt's own second reads
after the prompt stamp only from `timestamp`, and a refusal before the stamp within that second
still reads before it.  Black-box (`AK_BIN`, tests/fixtures/akbin.py), its seat built and passed
over as tests/test_key_a_codex_refusal_on_the_login_moved_to_is_settled.py builds and passes
over its own.
"""

import json, math, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, boxable
import test_key_a_codex_refusal_on_the_login_moved_to_is_settled as settled


def refusal(stamp, after):
    whole = int(stamp)
    ms = math.floor((stamp - whole) * 1000)
    target = (ms + 1000) // 2 if after else ms // 2
    return settled.refused("turn-2", settled.LIMIT, whole + (target + 0.5) / 1000)


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ARefusedCodexTurnIsDatedByItsEntrysOwnMoment(unittest.TestCase):
    state = settled.ACodexRefusalOnTheLoginMovedToIsSettled.state
    tick = settled.ACodexRefusalOnTheLoginMovedToIsSettled.tick
    fire = settled.ACodexRefusalOnTheLoginMovedToIsSettled.fire
    prompt = settled.ACodexRefusalOnTheLoginMovedToIsSettled.prompt
    moved = settled.ACodexRefusalOnTheLoginMovedToIsSettled.moved

    def pin_prompt(self):
        # Hold the prompt at .500 of a whole second past the move so both sides stay inside it.
        stop = self.home.path / ".agentkit/state/stop-acme.json"
        saved = json.loads(stop.read_text(encoding="utf-8"))
        saved["turn"] = int(saved["turn"]) + 1.5
        stop.write_text(json.dumps(saved) + "\n", encoding="utf-8")
        return saved["turn"]

    def test_a_refusal_stamped_after_the_prompt_in_its_whole_second_moves_to_the_third(self):
        seat, rollout = self.moved()
        self.prompt(seat)
        settled.append(rollout, *refusal(self.pin_prompt(), after=True))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": True, "third": False}, "third"))

    def test_a_refusal_stamped_before_the_prompt_in_its_whole_second_parks_nothing_more(self):
        seat, rollout = self.moved()
        self.prompt(seat)
        settled.append(rollout, *refusal(self.pin_prompt(), after=False))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))


if __name__ == "__main__":
    unittest.main()

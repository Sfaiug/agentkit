"""A refused Codex turn is dated by its `task_complete` entry's own `timestamp`, not `completed_at`.

Codex 0.172.0 writes `completed_at` in whole seconds and the entry's `timestamp` to the
millisecond, so a refusal on the login moved to within the continue prompt's own second reads
after the prompt stamp only from `timestamp`, and a refusal before the stamp within that second
still reads before it.  Black-box (`AK_BIN`, tests/fixtures/akbin.py), its seat built and passed
over as tests/test_key_a_codex_refusal_on_the_login_moved_to_is_settled.py builds and passes
over its own.
"""

import json, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, boxable
import test_key_a_codex_refusal_on_the_login_moved_to_is_settled as settled


def refusal(stamp, after):
    whole = int(stamp)
    frac = stamp - whole
    at = (whole + (frac + 1) / 2 if frac < 0.99 else stamp + 0.01) if after else (
        whole + frac / 2 if frac > 0.01 else stamp - 0.01)
    started, done = settled.refused("turn-2", settled.LIMIT, at)
    done["payload"]["completed_at"] = whole
    return started, done


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ARefusedCodexTurnIsDatedByItsEntrysOwnMoment(unittest.TestCase):
    state = settled.ACodexRefusalOnTheLoginMovedToIsSettled.state
    tick = settled.ACodexRefusalOnTheLoginMovedToIsSettled.tick
    fire = settled.ACodexRefusalOnTheLoginMovedToIsSettled.fire
    prompt = settled.ACodexRefusalOnTheLoginMovedToIsSettled.prompt
    moved = settled.ACodexRefusalOnTheLoginMovedToIsSettled.moved

    def prompt_stamp(self):
        return json.loads((self.home.path / ".agentkit/state/stop-acme.json").read_text())["turn"]

    def test_a_refusal_stamped_after_the_prompt_in_its_whole_second_moves_to_the_third(self):
        seat, rollout = self.moved()
        self.prompt(seat)
        settled.append(rollout, *refusal(self.prompt_stamp(), after=True))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": True, "third": False}, "third"))

    def test_a_refusal_stamped_before_the_prompt_in_its_whole_second_parks_nothing_more(self):
        seat, rollout = self.moved()
        self.prompt(seat)
        settled.append(rollout, *refusal(self.prompt_stamp(), after=False))
        self.tick()
        self.assertEqual(self.state(), ({"default": True, "second": False, "third": False}, "second"))


if __name__ == "__main__":
    unittest.main()

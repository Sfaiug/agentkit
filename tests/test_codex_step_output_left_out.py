"""A Codex step that leaves its output out of its running counts still keeps it to itself.

A rollout's step totals the thread so far (`total_token_usage`), its input holding the cached
and cache-written input, and its own output is what grew since the step before.  A step leaving
its output out has what its total holds beyond its input; one leaving its input out too has the
step before's.  Neither counts it 0, which would hand all of it to the next step that writes it.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit.harness.codex import seat_token_usage

T0 = 1_793_955_600      # 2026-11-05 09:00 UTC


def outputs(*steps):
    """The output each step of one invented rollout adds, in order."""
    cursor = {"source": "rollout-acme.jsonl", "model": "anvil-1"}
    return [seat_token_usage({"type": "event_msg", "timestamp": at, "payload": {
        "type": "token_count", "info": {"total_token_usage": usage}}}, cursor)[4][-1]
        for at, usage in enumerate(steps, T0)]


class StepOutputLeftOut(unittest.TestCase):
    def test_it_is_what_the_total_holds_beyond_the_input(self):
        self.assertEqual(outputs(
            {"input_tokens": 10_000, "cached_input_tokens": 6_000, "total_tokens": 10_400},
            {"input_tokens": 10_100, "cached_input_tokens": 6_000, "output_tokens": 425,
             "total_tokens": 10_525}), [400, 25])

    def test_beside_no_input_it_is_the_step_befores(self):
        for total in (3_000, 3_150):
            with self.subTest(total=total):
                self.assertEqual(outputs({"input_tokens": 2_800, "total_tokens": 3_000},
                                         {"total_tokens": total},
                                         {"input_tokens": 3_300, "output_tokens": 250,
                                          "total_tokens": 3_550}), [200, 0, 50])


if __name__ == "__main__":
    unittest.main()

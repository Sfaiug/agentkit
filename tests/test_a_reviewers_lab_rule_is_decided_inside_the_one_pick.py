"""A reviewer's lab rule is decided inside the one `usage.pick_order` call, off the candidates
and readings that call already takes: no second pick, and a refusal or spent meter on another
lab lets the writer's lab stay in that single pick.

Offline: the lineup and sandbox of `tests/test_reviewers_beside_writers.py`.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
sys.path.insert(0, str(TESTS))
from fixtures.sandbox import Sandbox
from agentkit import config, staffing, usage
from test_reviewers_beside_writers import meters


class LabRuleInsideOnePick(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg = {
            "defaults": {"orchestrator": "opus", "workers": ["opus", "fable", "astra"]},
            "models": {n: {"harness": "test", "model": f"{n}-1", "effort": "high", "provider": p}
                       for n, p in (("opus", "acme"), ("fable", "acme"), ("astra", "beta"))},
            "providers": {"acme": {}, "beta": {}},
        }
        self.providers = meters(acme=10, beta=70)
        self.logs = []

    def pick(self, listed=("opus", "astra"), writers=None, log=None):
        return staffing.ready_order(self.cfg, self.providers, listed and list(listed), log,
                                    writers=writers, role="reviewer", quiet=True)

    def at_two_moments(self, listed):
        """The pick of `listed` beside opus with astra refused until 10001, and how many picks
        `pick_order` made: the first read at the sandbox's 10000, any second at 10002."""
        self.providers["beta"]["exhausted_until"] = 10001
        pick_order, read = usage.pick_order, []

        def at_the_next_moment(*args, **kwargs):
            read.append((10000, 10002)[len(read)])
            with patch.object(usage.time, "time", return_value=read[-1]):
                return pick_order(*args, **kwargs)

        with patch.object(usage, "pick_order", at_the_next_moment):
            return self.pick(listed, ["opus"], self.logs.append), len(read)

    def test_one_on_another_provider_refused_until_after_the_pick_starts_uses_one_pick(self):
        self.assertEqual(self.at_two_moments(["opus", "astra"]), (["opus"], 1))
        self.assertEqual(self.logs, [])
        self.assertEqual(self.at_two_moments(["astra"]), ([], 1))

    def test_with_the_one_on_another_provider_spent_the_writers_lab_reviews_in_one_pick(self):
        for acme in (10, 97):
            with self.subTest(acme=acme):
                self.logs.clear()
                self.providers = meters(acme=acme, beta=100)
                with patch.object(usage, "pick_order", wraps=usage.pick_order) as picked:
                    self.assertEqual(self.pick(None, ["opus"], self.logs.append), ["opus", "fable"])
                self.assertEqual((self.logs, picked.call_count), ([], 1))

    def test_skip_log_uses_the_marks_the_pick_read(self):
        want = ["skipped opus: a reviewer of another lab than opus is marked: astra"]
        edited = [{"workers": ["opus"], "reviewers": ["opus", "astra"]},
                  {"workers": ["opus"], "reviewers": ["astra"]}]
        with patch.object(config, "selection", side_effect=edited):
            self.assertEqual((self.pick(None, ["opus"], self.logs.append), self.logs),
                             (["astra"], want))
        self.logs.clear()
        order = staffing.ready_order(self.cfg, self.providers, (n for n in ("opus", "astra")),
                                     self.logs.append, writers=["opus"], role="reviewer", quiet=True)
        self.assertEqual((order, self.logs), (["astra"], want))


if __name__ == "__main__":
    unittest.main()

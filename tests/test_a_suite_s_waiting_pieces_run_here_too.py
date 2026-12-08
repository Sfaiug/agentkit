"""A suite on another machine whose pieces waited a poll there for a place waits for a turn here
too, and once it holds one each waiting piece runs on the first place to free, here or there.
Offline, on test_suite_on_a_helper's fakes: the machine fits two VMs and no more, each holding
its first piece until every other piece has run, or for 10 seconds.
"""

import io
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_suite_helper as fixture
from test_suite_on_a_helper import Turn
from agentkit import gate, helper, worker

VMS = 2


class WaitingPiecesRunHereToo(unittest.TestCase):
    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.01))
        self.holds = []

    def turn(self, *_args, wait=True, **_kw):
        if not wait:    # none is free at once
            return None
        self.holds.append(Turn(2))
        return self.holds[-1]

    def test_pieces_no_vm_there_holds_run_here_on_a_turn_taken_here(self):
        fits = [((VMS, 2, 820, VMS), "")]
        held, ran, logs = [], [], []
        lock, others_ran = threading.Lock(), threading.Event()

        def go(place, env):
            with lock:
                holds = place == "there" and len(held) < VMS
                held.extend([env["AK_SHARD"]] if holds else [])
            if holds:
                others_ran.wait(10)
            with lock:
                ran.append((place, env["AK_SHARD"], env.get("AK_HEAVY_TURN")))
                if len(ran) == 2 * VMS - len(held):
                    others_ran.set()
            return 0, "", False

        with patch.object(helper, "room", side_effect=lambda *_a, **_kw: (
                fits.pop() if fits else (None, "has no room"))), \
                patch.object(worker, "limited", side_effect=lambda *_a, env, **_kw: go(
                    "there", env)), \
                patch.object(worker, "boxed", side_effect=lambda *_a, env, **_kw: go(
                    "here", env)), \
                patch.object(gate._SuiteMeasure, "save", autospec=True) as saved, \
                gate.gate_turn(None, self.root / "live.log", logs.append, fixture.SUITE, self.repo):
            code, text, killed = gate.run_suite(    # beneath a list's own turn, as checks run it
                fixture.SUITE, 30, cwd=self.repo, activity=self.root / "live.log",
                output=io.BytesIO(), log=logs.append)
            self.assertEqual([hold.released for hold in self.holds], [True])
        self.assertEqual((code, killed), (0, False), text)
        shards = [f"{k}/{2 * VMS}" for k in range(1, 2 * VMS + 1)]
        self.assertEqual(sorted(shard for _, shard, _ in ran), shards)
        here = sorted(set(shards) - set(held))
        self.assertEqual(sorted((shard, heavy) for place, shard, heavy in ran if place == "here"),
                         [(shard, "1") for shard in here])
        self.assertIsNone(gate._GATE_HELD.hold)
        for shard in here:
            self.assertIn(f"AK_SHARD={shard} runs here: every place on the suite helper is taken",
                          logs)
        self.assertIsNone(saved.call_args.args[3])    # a place joined mid-pass


if __name__ == "__main__":
    unittest.main()

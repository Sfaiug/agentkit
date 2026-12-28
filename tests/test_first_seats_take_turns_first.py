"""The next free heavy-suite turn goes to a check a seat marked first waits for: its own run's, or a
landing line's while a change of it waits in that line or merged ahead of the suite it owes.

The fixture is tests/test_gate_landers.py's: real wait files and records of this process.
"""

import fcntl
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_gate_landers as landers
from agentkit import behind, config, gate
from agentkit import record as run_record

ACME = landers.ACME


class FirstSeatsTakeTurnsFirst(unittest.TestCase):
    until, mark = landers.GateLanders.until, landers.GateLanders.mark
    turn, line_waits = landers.GateLanders.turn, staticmethod(landers.GateLanders.line_waits)

    def setUp(self):
        landers.GateLanders.setUp(self)
        for seat in ("acme", "docs"):
            config.save_session(config.load(), seat, "opus", ["opus"])
        config.set_seat_first("acme", True)

    def record(self, name, repo, first=False, landing=False):
        """A run's record, launched from the seat its name starts with."""
        directory = landers.GateLanders.record(self, name, repo, first, landing)
        self.change(name, launched_session=name.partition("-")[0])
        return directory

    def change(self, name, **fields):
        with run_record.record(config.RUNS / name) as state:
            state.update(fields)

    def round_check(self, name, since, **turn):
        """A round check waiting since then; how it asks for its turn."""
        self.record(name, ACME)
        self.change(name, gate_turn={"pid": os.getpid(), "of": ACME, "since": since, **turn})
        return name, since, False, False, None

    def line_check(self, name, since, holds=False):
        """The check of a line of its own, for the change `name` in it."""
        self.member(name, name)
        turn = f".merge-{name}.lock"
        self.stack.enter_context(gate.landing_wait(True, since, name, turn, holds))
        return name, since, True, turn, holds

    def member(self, name, line):
        self.record(name, ACME)
        self.change(name, state="waiting", pid=None,
                    waiting_on={"line": f".merge-{line}.lock", "joined": 1})

    def next(self, *asks):
        """Which of the checks that wait takes the next free turn."""
        return [ask[0] for ask in asks if not gate._gate_waiter_before(ACME, *ask)]

    def test_its_round_check_goes_before_a_lines_and_an_older_one(self):
        asks = (self.line_check("docs-line", 1), self.round_check("docs-old", 10, by_seat=True),
                self.round_check("acme-new", 9000, by_seat=True))
        self.assertEqual(self.next(*asks), ["acme-new"])
        config.rename_session("acme", "build")
        self.assertEqual(self.next(*asks), ["acme-new"])
        config.set_seat_first("build", False)
        self.assertEqual(self.next(*asks), ["docs-line"])

    def test_the_check_of_a_line_its_change_waits_in_is_its_own(self):
        asks = (self.line_check("docs-line", 1), self.line_check("docs-more", 9000, holds=True),
                self.round_check("acme-old", 10, by_seat=True))
        self.assertEqual(self.next(*asks), ["acme-old"])
        self.member("acme-change", "docs-more")
        self.assertEqual(self.next(*asks), ["docs-more"])
        self.change("acme-change", landing_reds=2)      # it stands behind the others there
        self.assertEqual(self.next(*asks), ["acme-old"])
        for verdict in "land", "fix":       # checked: it waits for no check now
            self.change("acme-change", landing_reds=0, waiting_on={
                "line": ".merge-docs-more.lock", "joined": 1, verdict: {}})
            self.assertEqual(self.next(*asks), ["acme-old"])

    def test_the_check_a_line_owes_its_merged_change_is_its_own(self):
        asks = (self.line_check("docs-line", 1), self.line_check("docs-more", 9000))
        self.record("acme-merged", ACME)
        self.change("acme-merged", state="pass", merged=True)
        line = config.RUNS / ".merge-docs-more.lock"
        behind.owe(line, "tip", "acme-merged")
        self.assertEqual(self.next(*asks), ["docs-more"])
        behind.settle(line, behind.owed(line))
        self.assertEqual(self.next(*asks), ["docs-line", "docs-more"])

    def test_the_check_stays_its_own_once_the_change_it_runs_on_left_the_line(self):
        self.member("docs-top", "acme")
        self.member("acme-change", "acme")
        turn = ".merge-acme.lock"
        context = {"repo": ACME, "run_id": "docs-top", "landing": True, "since": 9000, "line": turn}
        self.stack.enter_context(gate.landing_wait(True, 9000, "docs-top", turn, False))
        asks = (("docs-top", 9000, True, turn, False), self.line_check("docs-line", 1))
        self.change("docs-top", state="stopped")
        self.assertTrue(gate._still_landing(context))
        self.assertEqual(self.next(*asks), ["docs-top"])
        self.change("acme-change", state="stopped")
        self.assertFalse(gate._still_landing(context))      # nobody waits for it

    def test_the_run_that_left_a_line_and_the_lines_check_of_it_are_two_waits(self):
        line = self.line_check("acme-top", 1)
        self.member("docs-other", "acme-top")
        own = "acme-top", 10, False, False, None
        self.change("acme-top", state="running", waiting_on=None, **run_record.process_owner(),
                    gate_turn={"pid": os.getpid(), "of": ACME, "since": 10, "by_seat": True})
        for first in True, False:
            config.set_seat_first("acme", first)
            self.assertEqual([gate._gate_waiter_before(ACME, *ask) for ask in (line, own)],
                             [first, not first])

    def abandoned(self, command=None):
        """A line's check waiting for a turn, everybody having left its line: the thread it waits
        in, the list its hold comes in, and the lock on the turn it waits for."""
        holder = gate.gate_lock(ACME, 0).open("a")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        self.member("docs-top", "acme")
        context = {"repo": ACME, "run_id": "docs-top", "landing": True, "since": 9000,
                   "line": ".merge-acme.lock"}
        held = []
        check = threading.Thread(daemon=True, target=lambda: held.append(gate._acquire_gate_turn(
            None, self.root / "line.log", None, command, self.root, context=context)))
        check.start()
        self.until(self.line_waits, "the line's check to wait")
        self.change("docs-top", state="stopped")
        self.until(lambda: not self.line_waits(), "it to wait as nobody's")
        return check, held, holder

    def test_a_check_everybody_had_left_is_its_own_once_its_change_joins_the_line(self):
        check, held, holder = self.abandoned()
        docs = self.round_check("docs-round", 2, by_seat=True)
        self.assertEqual(self.next(docs), ["docs-round"])
        self.member("acme-change", "acme")
        self.until(self.line_waits, "it to wait as its line's again")
        self.assertEqual(self.next(docs), [])
        fcntl.flock(holder, fcntl.LOCK_UN)
        check.join(20)
        held[0].release()

    def test_so_is_one_that_asks_for_more_turns(self):
        # one turn on this host, whatever room it has
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=1))
        check, held, holder = self.abandoned("AK_SHARD=1 true")
        fcntl.flock(holder, fcntl.LOCK_UN)
        check.join(20)
        hold = held[0]
        self.addCleanup(hold.release)
        first, more = hold.take(lambda: False), []
        taker = threading.Thread(target=lambda: more.append(hold.take(lambda: False)), daemon=True)
        taker.start()
        self.until(lambda: hold.shown, "its next piece to wait")
        self.assertFalse(self.line_waits())
        self.member("acme-change", "acme")
        self.until(self.line_waits, "it to ask as its line's again")
        self.assertEqual(self.next(self.line_check("docs-line", 1)), [])
        hold.give(first)
        taker.join(20)
        self.assertEqual(more, [first])

    def test_beside_a_wait_on_code_from_before_the_mark_somebody_goes(self):
        # That wait gives way to the line's check, which so must not give way to it.
        self.assertIn("docs-line", self.next(self.line_check("docs-line", 1),
                                             self.round_check("acme-old", 10)))

    def test_the_freed_turn_goes_to_it(self):
        holder = gate.gate_lock(ACME, 0).open("a")
        self.addCleanup(holder.close)
        fcntl.flock(holder, fcntl.LOCK_EX)
        checks = [landers.Gate(self, "docs-fork", ACME, [self.mark("docs")], landing=True),
                  landers.Gate(self, "acme-round", ACME, [self.mark("acme")])]
        for check in checks:
            check.start()
            self.until(lambda: self.turn(check.run_dir.name).get("since"), "its wait")
        fcntl.flock(holder, fcntl.LOCK_UN)
        for check in checks:
            check.join(60)
            self.assertIsNone(check.error, check.error)
        self.assertEqual(self.marks.read_text(), "acme\ndocs\n")


if __name__ == "__main__":
    unittest.main()

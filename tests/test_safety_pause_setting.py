"""With "Continue after safety pause" off, a seat a safety check stopped is left to its owner."""
import json
import unittest
from unittest.mock import patch

import test_seat_error_record as seats
from agentkit import config, harness, notify, orch, record, watch


class SafetyPauseSetting(unittest.TestCase):
    record = seats.SeatErrorRecord.record

    def setUp(self, shaped=notify.shaped):      # the real one, which its setUp fakes
        seats.SeatErrorRecord.setUp(self)
        self.stack.enter_context(patch.object(notify, "shaped", shaped))
        self.stack.enter_context(patch.object(watch, "sync_title"))
        self.taken = self.stack.enter_context(patch.object(harness.Harness, "continue_main"))
        self.state = watch.load_state()

    def refused(self, text="We take extra care with some requests."):
        self.name = self.record("codex", seats.failed("codex", "cyber_policy", None, text),
                                f"■ {text}\nGoal stalled\n› Ask Codex\n  Astra high · /acme")

    def look(self, after=0, on=False, dry=False):
        self.now += after
        watch.health({"continue_safety_pause": on}, self.state, dry, self.lines.append)
        return notify.last(self.name)

    def test_off_it_is_left_to_its_owner_who_is_told_once(self):
        self.refused("Not shown under the cybersecurity rate limit.")   # no quota
        first = self.look()
        self.assertIn("Continue after safety pause is off", first["text"])
        for after, on in (watch.STALL_WAIT, False), (watch.GIVE_UP, "yes"):     # or mistyped
            self.assertEqual(self.look(after, on), first)
        row = watch.session_state(self.name, stalls=self.state["stalls"])
        self.assertEqual((self.typed, self.taken.called, row["word"]), ([], False, "needs you"))

    def test_switched_on_it_goes_on_and_the_notice_goes_until_it_is_off_again(self):
        for sent in "accepted", "unsent":
            self.taken.return_value = sent
            self.refused()
            self.look()
            self.assertIsNone(self.look(60, on=True))
            self.look(watch.STALL_WAIT, on=True)
            self.assertEqual((self.taken.called, self.typed), (True, []))
            self.assertIn("for an hour", self.look(watch.GIVE_UP, on=True)["text"])
            watch.save_state(self.state)
            self.assertIn("safety check", self.look(60)["text"])
            self.assertEqual(watch.load_state()["stalls"][self.name].get("kind"), "safety")

    def test_a_line_that_was_refused_runs_no_more_once_its_owner_is_told(self):
        def row(*looks, on=False, blank=False, event="UserPromptSubmit"):
            """Its row as published, a line and those looks on, no other hook having run: that hook's
            own look comes first, or is yet to come where the screen is blank."""
            config.record_hook_fact(self.name, {"event": event, "at": config.heard_at(self.name)})
            with patch.object(self, "pane", "" if blank else self.pane):
                if not blank:
                    watch.announce_state(self.seat, look=True)
                for after in looks:
                    self.look(after, on)
            return watch.seat_read(self.name)["word"]

        def waits():
            watch.seat_write(self.name, wait={"kind": "until", "on": "deployment", "until": "2027-01-20",
                                              "at": self.now})

        def runs():
            run_dir = config.RUNS / "20270115-0800-fix-api"
            run_dir.mkdir()
            record.save_state(run_dir, {"run_id": run_dir.name, "state": "running", "started_at": self.now,
                                        "launched_session": self.name, "repo": str(self.work)})

        def spent():
            watch.seat_write(self.name, usage_wait={"since": self.now, "until": self.now + 86400,
                                                    "continue": True, "reason": "openai out of usage"})

        # none goes on with the refused line
        for busy, else_reads in (None, "working"), (waits, "working"), (runs, "working"), (spent, "out of usage"):
            with self.subTest(busy=busy and busy.__name__):
                self.refused()
                self.lines.clear()
                if busy:
                    busy()
                self.assertEqual([row(60, 60), row(), row(-1), row(60, blank=True), row(60, on=True)],
                                 ["needs you", else_reads, "needs you", "needs you", else_reads])
                self.assertEqual(sum("asked the user" in line for line in self.lines), 3)   # once a line
                if busy:    # a turn that ended since was no refused one, before a look says so
                    self.assertEqual([row(60), row(event="Stop")], ["needs you", else_reads])

    def test_what_was_refused_is_no_turn_that_the_end_of_its_harness_cut_off(self):
        def told(on):
            return watch.cut_off({**self.cfg, "continue_safety_pause": on}, self.name)[1]
        self.refused()
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        with patch.object(harness.Harness, "safety_paused", side_effect=OSError):     # never read
            self.assertEqual(told(False), watch.MIDTURN_LINE)
        self.assertEqual([told(on) for on in (False, "yes", True)],     # or mistyped
                         [None, None, watch.MIDTURN_LINE])
        rollout, = self.root.glob("rollout-*.jsonl")
        with rollout.open("a") as out:      # the next turn runs
            out.write(json.dumps(seats.started("turn-2")) + "\n")
        self.assertEqual(told(False), watch.MIDTURN_LINE)

    def test_a_refusal_its_owner_was_told_of_stands_where_its_record_is_not_to_be_read(self):
        def told():
            return watch.cut_off({**self.cfg, "continue_safety_pause": False}, self.name)[1]
        self.refused()
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        with patch.object(harness.Harness, "error_at", side_effect=OSError):    # when it was
            self.assertIsNone(told())
        self.look()
        with patch.object(harness.Harness, "safety_paused", side_effect=OSError):
            self.assertIsNone(told())
            config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now + 60})
            self.assertEqual(told(), watch.MIDTURN_LINE)

    def test_the_tick_tells_a_dead_seat_nothing_of_its_refused_turn(self):
        def revived(on, meanwhile=lambda: None):
            """How often it was reopened, and the lines it was then owed."""
            watch.seat_write(self.name, reopened_at=None, owed_lines=None)
            listing = lambda: meanwhile() or [{"name": self.name, "exited": True}]
            with patch.object(orch, "listing", listing), \
                    patch.object(orch, "ensure", return_value="resumed") as ensure, \
                    patch.object(watch, "tell_owed"):
                watch.revive_seats({**self.cfg, "continue_safety_pause": on}, self.lines.append)
            return ensure.call_count, [owed["line"] for owed in
                                       watch.seat_read(self.name).get("owed_lines") or []]
        self.refused()
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        self.assertEqual([revived(on) for on in (False, True)], [(0, []), (1, [watch.MIDTURN_LINE])])
        rollout, = self.root.glob("rollout-*.jsonl")
        whole = rollout.read_text()

        def cut_short():
            rollout.write_text("".join(whole.splitlines(True)[:-1]))
        cut_short()     # its refusal is written as the tick finds its process gone
        self.assertEqual(revived(False, lambda: rollout.write_text(whole) and None), (0, []))
        run_dir = config.RUNS / "20270115-0800-fix-api"
        run_dir.mkdir()
        record.save_state(run_dir, {"run_id": run_dir.name, "state": "running", "started_at": self.now,
                                    "launched_session": self.name, "repo": str(self.work)})
        self.assertEqual(revived(False), (1, []))       # a run of its own still goes
        cut_short()
        self.assertEqual(revived(False, lambda: rollout.write_text(whole) and None), (1, []))

    def test_a_refusal_once_read_stands_where_its_record_is_not_to_be_read_again(self):
        off = {**self.cfg, "continue_safety_pause": False}
        self.refused()
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        self.assertTrue(watch.refusal_left(off, self.name))
        with patch.object(harness.Harness, "safety_paused", side_effect=OSError):
            self.assertIsNone(watch.cut_off(off, self.name)[1])
            config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now + 60})
            self.assertEqual(watch.cut_off(off, self.name)[1], watch.MIDTURN_LINE)

    def test_a_line_kept_from_before_goes_on_with_no_refused_turn(self):
        off, held = {**self.cfg, "continue_safety_pause": False}, watch.HELD_LINE.format("shell")
        going, fresh = f"continue: your run is still going; {watch.PICK_UP}", watch.FRESH_NOTE
        self.refused()
        typed = self.stack.enter_context(patch.object(watch, "type_at_prompt", return_value=True))
        for line, rest in ((watch.MIDTURN_LINE, None), (watch.MIDTURN_LINE + fresh, None), (going, None),
                           (f"{watch.MIDTURN_LINE} {held}{fresh}", held + fresh), ("Which port?", "Which port?")):
            with self.subTest(line=line):
                typed.reset_mock()
                watch.seat_write(self.name, owed_lines=[{"id": "1", "line": line}, {"id": "2", "line": "PR #12 merged"}])
                for _ in range(2):
                    watch.tell_owed(self.name, self.lines.append, off)
                self.assertEqual([call.args[1] for call in typed.call_args_list],
                                 [rest, "PR #12 merged"] if rest else ["PR #12 merged"])
                self.assertEqual(watch.line_left({**off, "continue_safety_pause": True}, self.name, line), line)
        watch.relaunched(self.name, "codex", f"{watch.MIDTURN_LINE} {held}", self.now, launched=False)
        self.assertEqual(watch.cut_off(off, self.name)[1], held)
        with patch.object(watch, "type_into", return_value=False) as sent:
            watch.continue_turns(off, self.lines.append, names=[self.name])
        self.assertEqual([call.args[1] for call in sent.call_args_list], [held])

    def test_told_anew_where_its_notice_is_gone(self):
        self.refused()
        notify.record(self.name, "needs", "Which port?")    # stands before the notice
        for gone in notify.clear, lambda name: watch.forget(name, opening=True):
            self.look()
            gone(self.name)
            self.look(60)       # passed over right after an open
            self.assertIn("safety check", self.look(60)["text"])

    def test_a_question_that_stands_beside_a_refused_line_is_in_no_turn(self):
        self.refused()
        notify.record(self.name, "needs", "Which port?")
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": config.heard_at(self.name)})
        for in_turn in True, None:      # until its owner is told
            row = watch.announce_state(self.seat, look=True)
            self.assertEqual((row["reason"], row.get("in_turn")), ("Which port?", in_turn))
            self.look()

    def test_its_notice_goes_once_its_record_ends_otherwise_and_it_is_typed_at(self):
        self.refused()
        first = self.look()
        with patch.object(harness.Harness, "safety_paused", side_effect=(OSError, False, False)):
            self.assertEqual(self.look(60), first)      # unreadable says nothing of its end
            self.assertIsNone(self.look(60))
            self.look(watch.STALL_WAIT)
        self.assertEqual(self.typed, ["/goal resume"])

    def test_a_dry_run_says_so_and_sends_nothing(self):
        self.refused()
        self.assertEqual([self.look(watch.STALL_WAIT, dry=True) for _ in range(3)], [None] * 3)
        self.assertEqual({line.partition(":")[0] for line in self.lines}, {"would notify needs"})


if __name__ == "__main__":
    unittest.main()

"""With "Continue after safety pause" off, a seat a safety check stopped is left to its owner."""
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
                told, first = row(60), notify.last(self.name)
                watch.forget(self.name, acknowledge=False, opening=True)    # they look in, and leave
                self.assertEqual([told, watch.session_state(self.name)["word"], self.look(60), self.look(60)],
                                 ["needs you", "needs you", first, first])
                # a turn that ended since was no refused one, before a look says so
                self.assertEqual(row(event="Stop"), else_reads if busy else "idle")

    def closed(self, event):
        """A refused seat whose process is gone, that hook its last."""
        self.refused()
        config.record_hook_fact(self.name, {"event": event, "at": self.now})
        watch.resume_after_boot(self.cfg)       # this boot's
        self.enterContext(patch.dict(self.seat, exited=True))
        self.enterContext(patch.multiple(orch, listing=lambda **_kw: [self.seat], find=lambda _name: self.seat))

    def back(self, on=False, paused=False):
        """How many bring it back, of its pane's end, the tick and a boot."""
        cfg, self.now = {**self.cfg, "continue_safety_pause": on}, self.now + 60
        with (patch.object(orch, "resume", return_value=False) as resume, patch.object(orch, "ensure", resume),
              patch.multiple(config, load=lambda: cfg, paused=lambda _name: paused),
              patch.object(watch, "boot_id", return_value=f"boot {self.now}")):
            orch.main(["ended", self.name, str(self.now)])
            watch.revive_seats(cfg, self.lines.append)
            with patch.object(orch, "sessions", list):
                watch.resume_after_boot(cfg, log=self.lines.append)
        return resume.call_count

    def test_its_process_gone_it_stays_closed_for_its_owner_to_open(self):
        self.closed("UserPromptSubmit")
        self.assertEqual((self.back(paused=True), self.lines), (0, []))
        self.assertEqual([self.back(), self.back(), self.back(on=True), self.back()], [0, 0, 3, 0])
        rollout = next(self.root.glob("rollout-*"))
        rollout.rename(self.root / "kept")
        rollout.mkdir()     # its record cannot be read
        self.assertEqual((self.back(), sum("asked the user" in line for line in self.lines)), (0, 2))
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        self.assertTrue(self.back())     # that prompt's turn is another

    def test_a_goals_refused_turn_that_no_hook_told_of_is_left_to_its_owner_too(self):
        self.closed("Stop")     # of the turn before
        self.assertEqual([self.back(), self.back()], [0, 0])
        self.assertEqual(sum("asked the user" in line for line in self.lines), 1)
        self.assertEqual(watch.cut_off(self.cfg, self.name), ("turn", watch.MIDTURN_LINE))  # its number's
        self.assertEqual(self.back(on=True), 3)
        self.assertEqual(watch.cut_off({**self.cfg, "continue_safety_pause": True}, self.name), ("turn", None))

    def test_its_model_off_the_list_since_it_stays_closed_too(self):
        was = self.cfg["models"]["astra"]
        self.cfg = {**self.cfg, "models": {k: v for k, v in self.cfg["models"].items() if k != "astra"},
                    "removed_models": {"astra": [was["provider"], was["harness"], was["model"]]}}
        with patch.dict(self.cfg["models"], astra=was):
            self.closed("UserPromptSubmit")
        with patch.object(watch, "seat_model", return_value=(None, None)):      # as the real one says
            self.assertEqual([self.back(), self.back(on=True)], [0, 3])

    def test_told_anew_where_its_notice_is_gone(self):
        self.refused()
        notify.record(self.name, "needs", "Which port?")    # stands before the notice
        for gone in notify.clear, lambda name: watch.forget(name, opening=True):
            self.look()
            gone(self.name)
            self.look(60)       # passed over right after an open
            self.assertIn("safety check", self.look(60)["text"])

    def test_a_goals_refused_turn_that_no_hook_told_of_brings_it_back_too(self):
        for turn, owed in ((seats.answered("codex", "Fixed."), None),
                           (seats.failed("codex", "cyber_policy", None, "Declined."), "turn")):
            name, cfg = self.record("codex", turn, "› Ask Codex"), {**self.cfg, "continue_safety_pause": True}
            self.assertEqual(watch.cut_off(cfg, name), (owed, None))
            with (patch.object(orch, "listing", return_value=[{**self.seat, "exited": True}]),
                  patch.object(orch, "ensure", return_value="resumed") as back):
                watch.revive_seats(cfg, self.lines.append)
            self.assertEqual((back.called, watch.seat_read(name).get("owed_lines")), (bool(owed), None))
        self.assertEqual(self.lines, [f"reopened {name}"])

    def test_a_question_that_stands_beside_a_refused_line_is_in_no_turn(self):
        self.refused()
        notify.record(self.name, "needs", "Which port?")
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": config.heard_at(self.name)})
        for in_turn in True, None:      # until its owner is told
            row = watch.announce_state(self.seat, look=True)
            self.assertEqual((row["reason"], row.get("in_turn")), ("Which port?", in_turn))
            self.look()
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": config.heard_at(self.name)})
        self.assertEqual(watch.announce_state(self.seat, look=True)["reason"], "Which port?")   # still

    def test_its_notice_goes_once_its_record_ends_otherwise_and_it_is_typed_at(self):
        self.refused()
        first = self.look()
        with patch.object(harness.Harness, "safety_paused", side_effect=(OSError, False, False)):
            self.assertEqual(self.look(60), first)      # unreadable says nothing of its end
            self.assertIsNone(self.look(60))
            self.look(watch.STALL_WAIT)
        self.assertEqual(self.typed, ["/goal resume"])

    def test_its_notice_goes_once_a_closed_seats_record_ends_otherwise(self):
        self.refused()
        first = self.look()
        self.enterContext(patch.dict(self.seat, exited=True))
        self.assertEqual(self.look(60), first)
        with patch.object(harness.Harness, "error", return_value=""):
            self.assertIsNone(self.look(60))
        self.assertEqual((self.state["stalls"], self.typed), ({}, []))

    def test_a_seat_played_during_a_look_is_typed_nothing(self):
        self.taken.return_value = "unsent"
        for reads in range(1, 5):       # that find it paused, before one finds it played
            self.refused()
            self.look(on=True)          # a stall since then: due a line at the next look
            with patch.object(config, "paused", side_effect=lambda _n, left=[1] * reads: bool(left and left.pop())):
                self.look(watch.STALL_WAIT)
            self.assertEqual(self.typed, [], reads)
            self.assertIn("safety check", self.look(60)["text"])

    def test_a_dry_run_says_so_and_sends_nothing(self):
        self.refused()
        self.assertEqual([self.look(watch.STALL_WAIT, dry=True) for _ in range(3)], [None] * 3)
        self.assertEqual({line.partition(":")[0] for line in self.lines}, {"would notify needs"})


if __name__ == "__main__":
    unittest.main()

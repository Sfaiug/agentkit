"""With "Continue after safety pause" off, a seat a safety check stopped is left to its owner."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import test_seat_error_record as seats
from agentkit import config, harness, notify, watch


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
        self.rollout, = self.root.glob(f"rollout-*{self.seats:02d}.jsonl")

    def ended(self, kind):
        """Another turn ends now, on an error of that kind."""
        stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        with self.rollout.open("a") as out:
            out.writelines(json.dumps({**entry, "timestamp": stamp}) + "\n" for entry in
                           seats.failed("codex", kind, None, "Declined."))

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

    def test_off_its_row_says_so_too_where_a_line_was_refused(self):
        def look(prompted=None, on=False):
            """The row's word after a look, no hook but a prompt's having run."""
            if prompted:
                config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": prompted})
            self.look(60, on)
            watch.save_state(self.state)
            return watch.session_state(self.name, stalls=watch.load_state()["stalls"])["word"]

        self.refused()
        prompted = watch.recorded_error_at("codex", self.name)[1] - 1
        self.assertEqual((look(prompted, on=True), look()), ("working", "needs you"))
        # Lines of ak's own leave the notice: one turn is refused too, the next fails on what ak retries.
        for kind, word in ("cyber_policy", "needs you"), ("server_overloaded", "working"):
            self.assertEqual(look(self.now), "working")     # its turn is not on record yet
            self.ended(kind)
            self.assertEqual(look(), word)

    def test_a_refusals_moment_is_never_a_later_errors(self, error_at=harness.Harness.error_at):
        self.refused()
        with patch.object(harness.Harness, "error_at", lambda *read: (
                self.ended("server_overloaded"), error_at(*read))[1]):      # between the two reads
            self.assertIsNone(watch.safety_refusal(harness.load("codex"), self.name))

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

    def test_told_anew_where_its_notice_is_gone(self):
        self.refused()
        notify.record(self.name, "needs", "Which port?")    # stands before the notice
        for gone in notify.clear, lambda name: watch.forget(name, opening=True):
            self.look()
            gone(self.name)
            self.look(60)       # passed over right after an open
            self.assertIn("safety check", self.look(60)["text"])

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

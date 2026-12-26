"""With "Continue after safety pause" off, a seat a safety check stopped is left to its owner."""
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

    def look(self, after=0, on=False):
        self.now += after
        watch.health({"continue_safety_pause": on}, self.state, False, self.lines.append)
        return watch.session_state(self.name, cfg={"continue_safety_pause": on}, stalls=self.state["stalls"])

    def test_off_it_is_left_to_its_owner_who_is_told_once(self):
        self.refused("Not shown under the cybersecurity rate limit.")   # no quota
        first = self.look()
        self.assertIn("Continue after safety pause", first["reason"])
        for after, on in (watch.STALL_WAIT, False), (watch.GIVE_UP, "yes"):     # or mistyped
            self.assertEqual(self.look(after, on), first)
            notify.transition(self.name, seat=self.seat)
        self.assertTrue(notify._card_read(self.name)["sent"])
        watch.forget(self.name, opening=True)       # they looked in, and said nothing
        row = watch.session_state(self.name, stalls=self.state["stalls"])
        self.assertEqual((self.typed, self.taken.called, row["word"]), ([], False, "needs you"))

    def test_its_record_says_whether_it_runs_and_one_unreadable_nothing_new(self):
        self.refused()
        begun, _, refused = seats.failed("codex", "cyber_policy", None, "Declined.")
        # Their line's prompt is all its hooks said: Codex runs none where a turn fails.
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
        rollout = next(self.root.glob("rollout-*"))
        for entry, word in (refused, "needs you"), (begun, "working"), (refused, "needs you"):
            with rollout.open("a") as out:
                out.write(json.dumps(entry) + "\n")
            for mode in 0o600, 0, 0o600:
                rollout.chmod(mode)
                self.assertEqual(self.look()["word"], word)

    def test_switched_on_it_goes_on_and_the_notice_goes_until_it_is_off_again(self):
        for sent in "accepted", "unsent":
            self.taken.return_value = sent
            self.refused()
            self.look()
            self.assertEqual(self.look(60, on=True)["word"], "working")
            self.look(watch.STALL_WAIT, on=True)
            self.assertEqual((self.taken.called, self.typed), (True, []))
            self.assertIn("for an hour", self.look(watch.GIVE_UP, on=True)["reason"])
            self.assertIn("safety check", self.look(60)["reason"])

    def test_it_is_typed_at_once_its_record_ends_otherwise(self):
        self.refused()
        self.look()
        with patch.object(harness.Harness, "safety_paused", return_value=False):
            self.look(60)
            self.look(watch.STALL_WAIT)
        self.assertEqual(self.typed, ["/goal resume"])


if __name__ == "__main__":
    unittest.main()

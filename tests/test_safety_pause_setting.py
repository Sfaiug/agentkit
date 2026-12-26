"""With "Continue after safety pause" off, a seat a safety check stopped is left to its owner."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

import test_seat_error_record as seats
from agentkit import config, harness, notify, usage, watch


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

    def test_off_its_row_says_so_too_where_a_line_was_refused(self):
        row = lambda: watch.session_state(self.name, stalls=self.state["stalls"])["word"]
        self.refused()
        rollout, = self.root.glob("rollout-*")
        # A prompt of ak's own leaves the notice, and its turn is refused too, or fails on what ak retries.
        for code, word in (("cyber_policy", "needs you"),) * 2 + (("server_overloaded", "working"),):
            # no hook but this one runs in such a turn
            config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now})
            self.look(60)
            self.assertEqual(row(), "working")      # that turn is not on record yet
            stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
            with rollout.open("a") as out:
                out.writelines(json.dumps({**entry, "timestamp": stamp}) + "\n" for entry in
                               seats.failed("codex", code, None, "Declined."))
            self.assertEqual(row(), word)

    def test_on_its_row_says_so_once_nothing_has_come_of_the_tries_for_an_hour(self):
        self.taken.return_value = "unsent"
        self.refused()
        refused = watch.recorded_error_at("codex", self.name)[1]
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": refused - 1})
        words = [(self.look(after, on=True), watch.session_state(self.name, stalls=self.state["stalls"])["word"])[1]
                 for after in (0, watch.GIVE_UP - 60, 60)]
        self.assertEqual(words, ["working", "working", "needs you"])
        notify.clear(self.name)     # nobody is asked while no notice stands
        self.assertEqual(watch.session_state(self.name, stalls=self.state["stalls"])["word"], "working")

    def test_on_its_row_says_so_too_where_its_account_kept_the_hour(self):
        (config.HOME / config.CONFIG_NAME).write_text("continue_safety_pause = true\n")
        cfg = config.load()
        self.taken.return_value = "unsent"
        self.stack.enter_context(patch.object(usage, "collect", return_value={
            "openai": {"provider": "openai", "meters": [], "resets": 0}}))
        self.refused("Not shown under the cybersecurity rate limit.")
        self.now = watch.recorded_error_at("codex", self.name)[1]
        config.record_hook_fact(self.name, {"event": "UserPromptSubmit", "at": self.now - 1})
        words = []
        for after in 0, watch.GIVE_UP:
            self.now += after
            watch.health(cfg, self.state, False, self.lines.append)
            words.append(watch.session_state(self.name, stalls=self.state["stalls"])["word"])
        self.assertEqual((words, self.state["stalls"]), (["working", "needs you"], {}))

    def test_no_conversation_is_looked_for_where_no_safety_check_is_known(self):
        plugin = harness.load("antigravity")
        with patch.object(harness.Harness, "conversation") as found:    # finding it writes its record
            self.assertIsNone(watch.safety_refusal(plugin, "acme"))
        found.assert_not_called()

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
        with patch.object(harness.Harness, "safety_paused", side_effect=(OSError, *[(False, None)] * 2)):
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

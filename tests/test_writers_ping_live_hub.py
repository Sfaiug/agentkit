"""Each change to a seat's tmux session marks `live_sync.seats_moved_path()` once it is done, so a
hub's `ChangeTracker` lists sessions again within a poll: a start, a resume's respawn, a stop's
`kill-session`, a forget, a rename and a pane's death, and still when a step after it fails.
Offline: fake HOME and tmux, no real seat.  The fake tmux erases the marker as it mutates and
polls a tracker there, as a hub reading tmux then would; each mark notes what had changed by
then -- tmux's sessions, their dressing, the seats' records -- which must be all that did.
"""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, live_sync, notify, orch, statusbar, watch

SEAT = "acme"
MUTATIONS = {"new-session", "respawn-pane", "kill-session", "rename-session"}


class WritersPingLiveHub(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.seat = {"name": SEAT, "path": str(self.root), "created": 100, "attached": False,
                     "exited": False, "legacy": False}
        self.stack.enter_context(patch.object(orch, "find", side_effect=lambda name:
                                              self.seat if name == self.seat["name"] else None))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.dress = self.stack.enter_context(patch.object(statusbar, "dress"))
        self.stack.enter_context(patch.object(statusbar, "retell"))
        self.stack.enter_context(patch.object(notify, "forget_card"))
        touch = live_sync.touch_seats_moved
        self.stack.enter_context(patch.object(live_sync, "touch_seats_moved", side_effect=lambda: (
            self.marks.append(self.changed()), touch())))
        self.tracker, self.mutated, self.marks = live_sync.ChangeTracker(), [], []
        self.erase()

    def changed(self):
        return list(self.mutated), self.dress.call_count, sorted(config.session_records())

    def erase(self):
        """No marker, and a hub that has read everything up to now."""
        live_sync.seats_moved_path().unlink(missing_ok=True)
        self.tracker.poll()

    def tmux(self, *args, **_kw):
        verb = MUTATIONS & set(args)
        if verb:
            self.mutated += verb
            self.erase()
        if args[0] == "show-options":
            return 0, "%3"
        if args[0] == "display-message":
            return 0, SEAT
        return 0, ""

    def assert_moved(self, *mutated):
        """`mutated` ran, the last mark came once all that changed had, and the hub's next poll
        lists sessions again; then, none ran."""
        change = self.tracker.poll() or live_sync.empty_change()
        self.assertEqual((self.mutated, self.marks[-1:], change["tmux"], change["sessions"]),
                         (list(mutated), [self.changed()], True, True))
        self.mutated, self.marks = [], []
        self.erase()

    def test_a_started_seat(self):
        orch.start(SEAT, self.root, ["true"], "opus")
        self.assert_moved("new-session")

    def test_a_resumed_seat_s_respawned_pane(self):
        self.seat["exited"] = True
        self.assertEqual(orch.reopen(self.cfg, SEAT), "fresh")      # its record holds no conversation
        self.assert_moved("respawn-pane")

    def test_a_stop_marks_after_its_kill_and_a_second_stop_after_its_forget(self):
        # the fake's poll at the kill is a hub woken by the stop mark, tmux still holding the seat
        self.assertEqual(orch.cmd_stop([SEAT]), 0)
        self.assertTrue(watch.seat_closed_by_owner(SEAT))
        self.assert_moved("kill-session")
        self.seat = {"name": None}          # tmux holds it no more: the next stop forgets it
        self.assertEqual(orch.cmd_stop([SEAT]), 0)
        self.assertNotIn(SEAT, config.session_records())
        self.assert_moved()

    def test_a_forgotten_seat(self):
        orch.forget_seat(SEAT, config.session_records()[SEAT])
        self.assert_moved()

    def test_a_renamed_seat(self):
        with patch.object(watch, "announce_state"), patch.object(watch, "sync_title"):
            self.assertEqual(orch.rename(SEAT, "fix-api"), "fix-api")
        self.assert_moved("rename-session")

    def test_a_change_a_later_step_fails_after_is_marked_still(self):
        self.seat["exited"] = True
        for later, change, mutated in [
                ((statusbar, "dress"), lambda: orch.start(SEAT, self.root, ["true"], "opus"),
                 ["new-session"]),
                ((orch, "seat_environment"), lambda: orch.reopen(self.cfg, SEAT), ["respawn-pane"]),
                ((watch, "_write_state"), lambda: orch.rename(SEAT, "fix-api"), ["rename-session"]),
                ((orch, "drop_aliases"), lambda: orch.forget_seat("fix-api", {}), [])]:  # renamed
            with self.subTest(later[1]), patch.object(*later, side_effect=config.Error("refused")):
                self.assertRaises(config.Error, change)
                self.assert_moved(*mutated)

    def test_a_dead_pane_left_exited_or_reopened(self):
        self.seat["exited"] = True
        with patch.object(orch, "reopen") as reopened:
            for died, reopens in [(0, False), (watch.INBOX_WARMUP + 1, True)]:
                with self.subTest(reopens=reopens):
                    self.assertEqual(orch.cmd_ended([SEAT, str(died)]), 0)
                    self.assertEqual(reopened.called, reopens)
                    self.assert_moved()
        self.assertEqual(orch.cmd_ended(["fix-api", "0"]), 0)   # no seat of ak's: nothing moved
        self.assertIsNone(self.tracker.poll())


if __name__ == "__main__":
    unittest.main(verbosity=2)

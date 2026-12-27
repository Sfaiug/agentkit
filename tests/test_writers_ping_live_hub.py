"""Each change to a seat's tmux session marks `live_sync.seats_moved_path()` once it is done and
before what follows could hold the mark up, so a hub's `ChangeTracker` lists sessions again
within a poll: a start once dressed, a resume's respawn, a stop's `kill-session`, a forget, a
rename once its records moved, and a pane's death -- and still when a step after it fails.
Offline: fake HOME and tmux, no real seat.  The fakes log each step in order -- tmux's mutations
and environment, a bar dressed or retold, each mark -- and the fake tmux erases the marker as it
mutates and polls a tracker there, as a hub reading tmux then would.
"""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, live_sync, notify, orch, statusbar, watch
from agentkit import record as run_record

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
        self.stack.enter_context(patch.object(statusbar, "dress", side_effect=lambda *_a:
                                              self.steps.append("dress")))
        self.stack.enter_context(patch.object(statusbar, "retell", side_effect=lambda _seat:
                                              self.steps.append("retell")))
        self.stack.enter_context(patch.object(notify, "forget_card"))
        self.touch = live_sync.touch_seats_moved
        self.stack.enter_context(patch.object(live_sync, "touch_seats_moved", self.mark))
        self.tracker, self.steps, self.seen = live_sync.ChangeTracker(), [], None
        self.erase()

    def records(self):
        """The seats' records and the seat each run answers to: what a mark must come after."""
        return sorted(config.session_records()), [run_record.read_state(run)["launched_session"]
                                                  for run in run_record.run_dirs()]

    def mark(self):
        self.steps.append("mark")
        self.seen = self.records()
        self.touch()

    def erase(self):
        """No marker, and a hub that has read everything up to now."""
        live_sync.seats_moved_path().unlink(missing_ok=True)
        self.tracker.poll()

    def tmux(self, *args, **_kw):
        if args[0] != "source-file":     # the server's own setup, before there is a seat
            self.steps += sorted((MUTATIONS | {"set-environment"}) & set(args))
        if MUTATIONS & set(args):
            self.erase()
        if args[0] == "rename-session":
            self.seat["name"] = args[-1]
        if args[0] == "set-environment" and args[-2] == config.SESSION_ENV:
            self.assertIn(args[-1], config.session_records())
        if args[0] == "show-options":
            return 0, "%3"
        if args[0] == "display-message":
            return 0, SEAT
        return 0, ""

    def assert_moved(self, *steps):
        """`steps` ran in this order, the last mark saw every record as it is now, and the hub's
        next poll lists sessions again; then, none ran."""
        change = self.tracker.poll() or live_sync.empty_change()
        self.assertEqual((self.steps, self.seen, change["tmux"], change["sessions"]),
                         (list(steps), self.records(), True, True))
        self.steps = []
        self.erase()

    def test_a_started_seat(self):
        orch.start(SEAT, self.root, ["true"])
        self.assert_moved("new-session", "set-environment", "dress", "mark")

    def test_a_resumed_seat_s_respawned_pane(self):
        self.seat["exited"] = True
        self.assertEqual(orch.reopen(self.cfg, SEAT), "fresh")      # its record holds no conversation
        self.assert_moved("respawn-pane", "mark", "set-environment", "dress")

    def test_a_stop_marks_after_its_kill_and_a_second_stop_after_its_forget(self):
        # the fake's poll at the kill is a hub woken by the stop mark, tmux still holding the seat
        self.assertEqual(orch.cmd_stop([SEAT]), 0)
        self.assertTrue(watch.seat_closed_by_owner(SEAT))
        self.assert_moved("kill-session", "mark", "retell")
        self.seat = {"name": None}          # tmux holds it no more: the next stop forgets it
        self.assertEqual(orch.cmd_stop([SEAT]), 0)
        self.assertNotIn(SEAT, config.session_records())
        self.assert_moved("mark")

    def test_a_forgotten_seat(self):
        orch.forget_seat(SEAT, config.session_records()[SEAT])
        self.assert_moved("mark")

    def test_a_renamed_seat(self):
        self.ended("acme-job", owner=SEAT)
        with patch.object(watch, "announce_state"), patch.object(watch, "sync_title"):
            self.assertEqual(orch.rename(SEAT, "fix-api"), "fix-api")
        self.assertEqual(self.seen, (["fix-api"], ["fix-api"]))
        self.assert_moved("rename-session", "set-environment", "mark", "retell")

    def test_a_change_a_later_step_fails_after_is_marked_still(self):
        self.seat["exited"] = True
        for later, change, steps in [  # in order: the rename's seat is the one forgotten
                ((statusbar, "dress"), lambda: orch.start(SEAT, self.root, ["true"]),
                 ["new-session", "set-environment"]),
                ((orch, "seat_environment"), lambda: orch.reopen(self.cfg, SEAT), ["respawn-pane"]),
                ((watch, "_write_state"), lambda: orch.rename(SEAT, "fix-api"),
                 ["rename-session", "set-environment"]),
                ((orch, "drop_aliases"), lambda: orch.forget_seat("fix-api", {}), [])]:
            with self.subTest(later[1]), patch.object(*later, side_effect=config.Error("refused")):
                self.assertRaises(config.Error, change)
                self.assert_moved(*steps, "mark")

    def test_a_dead_pane_left_exited_or_reopened(self):
        self.seat["exited"] = True
        with patch.object(orch, "reopen") as reopened:
            for died, reopens in [(0, False), (watch.INBOX_WARMUP + 1, True)]:
                with self.subTest(reopens=reopens):
                    self.assertEqual(orch.cmd_ended([SEAT, str(died)]), 0)
                    self.assertEqual(reopened.called, reopens)
                    self.assert_moved("mark")
        self.assertEqual(orch.cmd_ended(["fix-api", "0"]), 0)   # no seat of ak's: nothing moved
        self.assertEqual((self.steps, self.tracker.poll()), ([], None))


if __name__ == "__main__":
    unittest.main(verbosity=2)

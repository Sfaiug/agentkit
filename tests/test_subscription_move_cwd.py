"""A move off a removed login reads a seat with no recorded directory where its pane runs now."""

import json
import re
import time
import unittest
import uuid
from unittest.mock import patch

import test_subscription_move_history as moves
from agentkit import config, orch
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat

TURN = '{"type":"user","message":{"role":"user","content":"go"}}\n'


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MoveCwd(unittest.TestCase):
    """The seat's session began in a checkout now gone; ak respawned its pane in `live`, and the
    owner has a window of their own, in `other`, selected."""

    def setUp(self):
        self.home = home = self.enterContext(Home())
        self.now = now = time.time()
        akconfig.write(home, {"acme-one": "claude"},
                       providers={"anthropic": {"accounts": ["default"]}})
        self.claude = fakeadapter.install(home, claude="pass")["claude"]
        self.id = str(uuid.uuid4())
        self.seat = Seat(home, model="acme-one", record={
            "cwd": None, "conversation": self.id, "account": "second", "home_account": "second"})
        self.live, self.other = home.path / "code/live é", home.path / "code/other"
        self.live.mkdir()
        self.other.mkdir()
        self.tmux("respawn-pane", "-k", "-c", str(self.live), "-t", self.seat.pane,
                  self.seat.pane_command())
        self.tmux("new-window", "-t", "=acme:", "-c", str(self.other), "sleep 600")
        self.seat._settle()
        self.seat.cwd.rmdir()
        self.assertEqual(self.shown("=acme:", "session_path"), str(self.seat.cwd))
        self.assertEqual(self.shown("=acme:", "pane_current_path"), str(self.other))
        for login in (".claude", ".claude-second"):
            (home.path / login / "projects").mkdir(parents=True)
        self.source = self.history(".claude-second", self.live)
        self.source.write_text(TURN)
        reading = {"provider": "anthropic", "resets": 0, "meters": [{
            "window_secs": 604800, "resets_at": now + 3 * 86400, "name": "weekly_all", "used": 20}]}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading, "accounts": {"default": reading}}}})

    def tmux(self, *args):
        done = self.home.tmux("-u", *args)
        self.assertEqual(done.code, 0, done.err)
        return done.out.strip()

    def shown(self, target, name):
        return self.tmux("display-message", "-p", "-t", target, f"#{{{name}}}")

    def history(self, login, folder):
        path = (self.home.path / login / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder))
                / f"{self.id}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def state(self):
        read = lambda name: json.loads((self.home.path / f".agentkit/state/{name}-acme.json").read_text())
        record = read("session")
        return (self.shown(self.seat.pane, "pane_pid"), record["account"], record["conversation"],
                record.get("cwd"), read("seat")["usage_wait"])

    def tick(self):
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)

    def wait(self, going_on):
        self.home.write(".agentkit/state/seat-acme.json", {"session": "acme", "usage_wait": {
            "reason": "anthropic out of usage", "since": self.now - 600,
            "until": self.now + 3 * 86400, "continue": going_on}})
        return self.state()

    def test_source_only_history_keeps_the_seat_and_shared_history_resumes_where_it_runs(self):
        for going_on in (False, True):
            with self.subTest(going_on=going_on):
                before = self.wait(going_on)
                self.tick()
                self.assertEqual(self.state(), before)
        self.history(".claude", self.live).hardlink_to(self.source)
        self.tick()
        pid, *moved = self.state()
        self.assertNotEqual(pid, before[0])
        self.assertEqual(moved, ["default", self.id, None, None])
        self.assertEqual(self.claude.calls("interactive")[-1]["argv"][2:], [self.id])
        self.assertEqual(self.shown(self.seat.pane, "pane_current_path"), str(self.live))
        self.assertEqual(self.shown("=acme:", "pane_current_path"), str(self.other))

    def test_a_live_directory_since_removed_keeps_the_seat(self):
        self.history(".claude", self.live).hardlink_to(self.source)
        self.live.rmdir()
        before = self.wait(False)
        self.tick()
        self.assertEqual(self.state(), before)


class UnrecordedCwd(unittest.TestCase):
    def setUp(self):
        self.seat = moves.RemovedLoginMoveHistory()
        self.addCleanup(self.seat.doCleanups)
        self.seat.setUp()
        self.seat.prepare("claude", "opus", "anthropic", history=("default",))
        config.update_session(moves.NAME, cwd=None)

    def test_no_live_directory_or_another_at_the_last_look_keeps_the_seat(self):
        root = self.seat.root
        for folders in ([None], [root, None], [root, root / "code"]):
            with self.subTest(folders=folders), \
                    patch.object(orch, "pane_folder", side_effect=folders) as asked:
                with self.assertRaises(orch.Kept):
                    self.seat._move()
                self.assertEqual(asked.call_count, len(folders))
                self.seat._assert_kept()
        with patch.object(orch, "harness_pane", return_value=None), self.assertRaises(orch.Kept):
            self.seat._move()
        self.seat._assert_kept()

    def test_a_manual_move_reads_the_session_path_as_before(self):
        with patch.object(orch, "pane_folder", side_effect=AssertionError("not asked")):
            self.assertEqual(self.seat._move(still=None), "resumed")
        self.seat._assert_launch("--resume")


if __name__ == "__main__":
    unittest.main()

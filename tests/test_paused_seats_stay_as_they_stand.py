"""ak moves a paused seat to no other login or model, and calls it stuck on nothing."""

import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, notify, orch, watch


class PausedSeatsStayAsTheyStand(Sandbox):
    def test_it_moves_nowhere_and_its_stall_begins_anew(self):
        cfg, names = config.load(), ["acme", "fix-api"]
        for name in names:
            config.save_session(cfg, name, "opus", ["opus"])
            config.change_session(name, lambda record, _: {
                **record, "continue_with": {"orchestrator": ["sol"]}})
        config.set_seat_paused("acme", True)
        moves = [watch.continue_marks(config.load_session(cfg, name), {"reason": "spent"})
                 for name in names]
        self.assertEqual(moves, [[], [("sol", False)]])
        self.assertEqual(watch.seat_account(cfg, {"name": "acme"}, "claude", "anthropic", "",
                                            False, print), "paused")
        stalls = {name: {"kind": "quiet", "since": 0, "pane": ""} for name in names}
        with patch.object(orch, "sessions", return_value=[{"name": name} for name in names]):
            watch.health(cfg, {"stalls": stalls}, True, print)
        self.assertEqual(list(stalls), ["fix-api"])

    def test_health_clears_told_stall_on_disk_and_skips_auth_for_paused(self):
        seats = [{"name": name, "pane": pane} for name, pane in (("fix-api", "%1"), ("acme", "%2"))]
        for name in ("fix-api", "acme"):
            config.save_session(self.cfg, name, "opus", ["opus"])
            config.set_seat_paused(name, True)
        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(orch, "bind_pane"), \
                patch.object(watch, "follow_title", return_value=None), \
                patch.object(watch, "sync_title"), \
                patch.object(watch, "dismiss") as dismissed, \
                patch.object(watch, "pane_text", return_value=""), \
                patch.object(watch, "_announce_health"), \
                patch.object(notify, "shaped", return_value=0) as card:
            state = watch.load_state()
            state["stalls"]["acme"] = {"kind": "quiet", "since": 8000, "told": 9000, "pane": "Working"}
            watch.save_state(state)
            watch.health(self.cfg, state, False, lambda _: None)
            watch.save_state(state)
            self.assertEqual(watch.load_state()["stalls"], {})
            state["auth_out"] = {"claude": {"ok": False, "at": 10000, "why": "login expired"}}
            with patch.object(watch.worker, "auth_ok", return_value=(False, "login expired")):
                watch.health(self.cfg, state, False, lambda _: None, names=["fix-api"])
            self.assertNotIn("fix-api", state["stalls"])
            self.assertEqual((card.call_count, dismissed.call_count), (0, 0))

    def test_a_pause_mid_check_stops_login_and_cross_provider_moves(self):
        (config.HOME / "config.toml").write_text(
            (config.REPO / "config.default.toml").read_text().replace(
                "[providers.anthropic]", '[providers.anthropic]\naccounts = ["default", "second"]'))
        cfg, seat = config.load(), {"name": "acme", "pane": "%1"}
        config.save_session(cfg, "acme", "opus", ["opus"], {"cwd": str(self.root)})
        config.update_session("acme", account="retired")
        watch.seat_write("acme", state="at_prompt")
        tty = self.root / "pane-tty"
        tty.touch()
        os.utime(tty, (1000, 1000))

        def pause_on_auth(account, provider):
            config.set_seat_paused("acme", True)
            return True, "signed in"

        with patch.object(watch.usage, "collect", return_value={"anthropic": {"accounts": {"second": {"meters": []}}}}), \
                patch.object(orch, "resumable", return_value=True), \
                patch.object(orch.harness_plugin("claude"), "seat_auth", side_effect=pause_on_auth), \
                patch.object(orch, "find", return_value=seat), \
                patch.object(orch, "tmux_out", return_value=(0, str(tty))), \
                patch.object(watch, "pane_text", return_value="❯"), \
                patch.object(watch, "observed", return_value={"state": "at_prompt"}), \
                patch.object(watch, "pane_unread", return_value=False), \
                patch.object(orch, "resume") as resume:
            watch.seat_account(cfg, seat, "claude", "anthropic", "❯", False, lambda _: None)
        self.assertEqual((config.resolved_record("acme")["account"], resume.call_count), ("retired", 0))

        config.set_seat_paused("acme", False)
        config.change_session("acme", lambda data, _: {**data, "continue_with": {"orchestrator": ["astra"]}})

        def pause_on_plan(*_a, **_kw):
            config.set_seat_paused("acme", True)
            return "", None

        with patch.object(watch.usage, "collect", return_value={}), \
                patch.object(orch, "_switch_plan", side_effect=pause_on_plan), \
                patch.object(orch, "switch_orchestrator") as switch:
            self.assertFalse(watch.restart_elsewhere(cfg, "acme", lambda _: None))
        self.assertEqual((config.resolved_record("acme")["orchestrator"], switch.call_count), ("opus", 0))


if __name__ == "__main__":
    unittest.main()

"""`watch.hook_look` asks the tick on unhandled usage refusals only where no `failed` event exists."""

from contextlib import nullcontext
import json, sys, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, seat_pass, watch  # noqa: E402
from agentkit.harness import codex  # noqa: E402
import test_live_status  # noqa: E402

FIXTURES = REPO / "tests/fixtures"
STALL = (FIXTURES / "antigravity-stall-pane.txt").read_text()
SPENT = "⚠ You have exhausted your quota on this model.\nError ID: 4b2dfd88-49e6-427b-a8ec-6140e96b28b7-1"


class LookRefusalAsk(unittest.TestCase):
    def setUp(self):
        self.seat = test_live_status.LiveStatus()
        self.seat.setUp()
        self.addCleanup(lambda: self.assertTrue(self.seat.doCleanups()))

    def look(self, model, pane, hook=None):
        config.save_session(self.seat.cfg, "herdr", model, [model], {"repo": self.seat.repo, "cwd": self.seat.repo})
        self.seat.pane.return_value = (FIXTURES / pane).read_text() if pane.endswith(".txt") else pane
        seat_pass.take()
        with patch.object(watch, "start_tick") as tick, (patch.object(*hook) if hook else nullcontext()):
            watch.hook_look("herdr", records=[])
            return seat_pass.take(), tick.call_count

    def test_look_asks_only_for_unhandled_usage_refusals_from_its_own_observation(self):
        self.assertEqual(self.look("gemini", STALL), ({"herdr"}, 1))
        self.assertEqual(self.look("gemini", STALL.replace("You have exhausted your quota on this model.", "Rate limited (code 429)")), ({"herdr"}, 1))
        self.assertEqual(self.look("gemini", STALL.replace("You have exhausted your quota on this model.", "UNAVAILABLE: try again")), (set(), 0))
        watch.seat_write("herdr", usage_refusal={"line": SPENT, "at": 1.0, "handled": True})
        self.assertEqual(self.look("gemini", STALL), (set(), 0))
        watch.seat_write("herdr", usage_refusal={"line": SPENT, "at": 1.0})
        self.assertEqual(self.look("gemini", STALL), ({"herdr"}, 1))
        watch.seat_write("herdr", usage_refusal=None)
        for pane in ("antigravity-working-pane.txt", "antigravity-dialog-pane.txt", "antigravity-draft-pane.txt", "antigravity-prompt-pane.txt", SPENT, STALL.replace("? for shortcuts", "esc to cancel  ")):
            self.assertEqual(self.look("gemini", pane), (set(), 0), pane)
        self.seat.seat["exited"] = True
        self.assertEqual(self.look("gemini", STALL), (set(), 0))
        self.seat.seat["exited"] = False
        with patch.object(watch, "recorded_error", return_value="You've hit your weekly limit") as rec, patch.object(watch, "_turn_failure", wraps=watch._turn_failure) as read:
            self.assertEqual(self.look("opus", "claude-prompt-pane.txt"), (set(), 0))
            rec.reset_mock(); self.seat.hook("Stop"); self.assertEqual(self.look("opus", ""), (set(), 0))
            config.hook_facts_path("herdr").unlink(missing_ok=True)
        read.assert_not_called(); rec.assert_not_called()
        limit = "You've hit your usage limit. Try again at Nov 30th, 2026 9:00 PM."
        with patch.object(watch, "recorded_error", return_value=limit):
            self.assertEqual(self.look("astra", "codex-prompt-pane.txt"), ({"herdr"}, 1))
            watch.seat_write("herdr", usage_refusal={"line": limit, "at": 1.0, "handled": True})
            self.assertEqual(self.look("astra", "codex-prompt-pane.txt"), (set(), 0))
            watch.seat_write("herdr", usage_refusal=None)
            self.assertEqual(self.look("astra", ""), ({"herdr"}, 1))
            self.seat.hook("UserPromptSubmit")
            self.assertEqual(self.look("astra", "codex-working-pane.txt"), ({"herdr"}, 1))
            watch.seat_write("herdr", usage_refusal={"line": limit, "at": 1.0, "handled": True})
            self.assertEqual(self.look("astra", "codex-working-pane.txt"), (set(), 0))
            config.write_latch(config.stop_path("herdr"), {"session": "herdr", "turn": 10.0, "blocks": 0})
            for at, expected in ((9.0, ({"herdr"}, 1)), (10.0, (set(), 0)), (11.0, (set(), 0)), (None, (set(), 0))):
                watch.seat_write("herdr", usage_refusal={"line": limit, "at": at, "handled": True})
                self.assertEqual(self.look("astra", "codex-working-pane.txt"), expected, at)
            config.stop_path("herdr").unlink(missing_ok=True)
            watch.seat_write("herdr", usage_refusal=None)
        with patch.object(watch, "recorded_error", return_value=""):
            self.assertEqual(self.look("astra", "codex-limit-refusal-pane.txt"), (set(), 0))
        self.assertEqual(self.look("gemini", "antigravity-prompt-pane.txt", (watch.statusbar, "redress", lambda *_a, **_kw: setattr(self.seat.pane, "return_value", STALL))), (set(), 0))
        self.assertEqual(self.look("gemini", STALL, (watch.statusbar, "redress", lambda *_a, **_kw: setattr(self.seat.pane, "return_value", ""))), ({"herdr"}, 1))
        rollout, aside = self.seat.root / "rollout.jsonl", self.seat.root / "rollout.moving"
        entry = json.dumps({"type": "event_msg", "payload": {"type": "task_complete", "error": {"message": limit}}}) + "\n"
        rollout.write_text("")
        with patch.object(codex, "transcript", return_value=str(rollout)):
            self.assertEqual(self.look("astra", "codex-working-pane.txt", (watch, "ask_kept_back", lambda *_a, **_kw: rollout.write_text(entry))), (set(), 0))
            self.assertEqual(self.look("astra", "codex-working-pane.txt", (watch, "ask_kept_back", lambda *_a, **_kw: rollout.rename(aside))), ({"herdr"}, 1))
        config.hook_facts_path("herdr").unlink(missing_ok=True)

if __name__ == "__main__":
    unittest.main()

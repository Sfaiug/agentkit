"""The real menu, with both a saved bot and a webhook on loopback."""

import json
import re
import unittest

from fixtures.akbin import Home, REAL_TMUX
from fixtures.akterm import Terminal
from fixtures.sink import Sink


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Notifications(unittest.TestCase):
    def test_preview_choice_marks_and_sample(self):
        with Home() as home, Sink(home) as sink:
            login = {"chat": 77, "token": "123:acme"}
            path = home.write(".agentkit/secrets/notify.json", {"on": "telegram", "telegram": login})
            home.write(".agentkit/secrets/discord_webhook", sink.url)
            term = Terminal(home, size=(100, 16), env={"NO_COLOR": "1"})
            term.open("Notifications")
            first = term.wait("⏎ connect")
            self.assertIn("␣ choose", first)
            self.assertIn("🙋 Needs you · checkout-speed", first)
            self.assertIn("■ needs me ■ is done", " ".join(first.split()))
            term.keys("Right", "Space", "Right", "Space")
            away = term.wait(lambda s: "│ Email" in s and "not connected yet" in s)
            for word in ("Tell me on", "Phone push", "when a session", "send me one now", "esc back"):
                self.assertEqual(first.split(word)[0].count("\n"), away.split(word)[0].count("\n"))
            self.assertEqual(json.loads(path.read_text())["on"], "telegram")
            term.keys("Right", "Space", "Down", "Left", "Space")
            term.wait("✅ Done · checkout-speed")
            term.keys("Right", "Space")
            term.wait("No notifications selected")
            self.assertEqual(json.loads(path.read_text()), {
                "on": "discord", "telegram": login, "needs": False, "done": False})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            term.keys("Down", "Enter")
            term.wait("✓ sent")
            self.assertEqual(sink.pages(), ["🙋 Needs you · agentkit"])
            for height in (16, 12):     # with and without room for the whole card
                term.resize(100, height)
                term.wait("⏎ send")
                sink.script(403)
                with sink._lock:     # the refusal lands after the waiting page is drawn
                    term.keys("Enter")
                    term.wait(lambda s: "esc back" in s and "⏎ send" not in s)
                refused = term.wait("Could not send the message (HTTP 403).")
                self.assertTrue(refused.startswith("agentkit · config · notifications"), refused)

    def test_a_phone_is_connected_by_its_steps_and_gets_a_first_message(self):
        with Home() as home, Sink(home) as sink:
            term = Terminal(home, size=(100, 16), env={"NO_COLOR": "1"})
            term.open("Notifications")
            term.keys("Left", "Left")       # from Discord, where cards go until one is connected
            topic = re.search(r"  1  Install the app ntfy on your phone\n\n  2  Subscribe in it to "
                              r"(ak(-\w{4}){3})\n\n  3  Press", term.wait("Enter for a first"))[1]
            path = home.path / ".agentkit/secrets/notify.json"
            self.assertFalse(path.exists())
            term.keys("Down", "Enter")
            term.wait(lambda s: "✓ sent" in s and "│ Phone push" in s)
            self.assertEqual(json.loads(path.read_text()), {
                "on": "push", "push": {"topic": topic}, "needs": True, "done": True})
            self.assertEqual(sink.pages(), ["🙋 Needs you · agentkit"])

    def test_a_short_screen_shows_every_step_before_enter_connects(self):
        for size, to_phone in (((100, 12), ("Left", "Left")), ((40, 12), ("Up",))):
            with self.subTest(size=size), Home() as home, Sink(home) as sink:
                term = Terminal(home, size=size, env={"NO_COLOR": "1"})
                term.open("Notifications")
                term.keys(*to_phone)
                topic, seen = None, term.wait("⏎ next")
                path = home.path / ".agentkit/secrets/notify.json"
                while "⏎ next" in seen:
                    self.assertFalse(path.exists())
                    before = seen
                    term.keys("Enter")
                    seen = term.wait(lambda s: "esc back" in s and s != before)
                    topic = re.search(r"ak(-\w{4}){3}", before + seen) or topic
                self.assertIn("message", seen)
                term.keys("Enter")
                term.wait("✓ sent")
                self.assertEqual(json.loads(path.read_text())["push"], {"topic": topic[0]})
                self.assertEqual(sink.pages(), ["🙋 Needs you · agentkit"])

    def test_a_phone_connected_in_another_window_stays(self):
        with Home() as home, Sink(home) as sink:
            term = Terminal(home, size=(100, 14), env={"NO_COLOR": "1"})
            term.open("Notifications")
            term.keys("Left", "Left")
            term.wait("⏎ next")
            other = {"on": "discord", "push": {"topic": "ak-7f3k-q2mv-x4hd"}}
            path = home.write(".agentkit/secrets/notify.json", other)
            # drawn again since, the steps are still this page's, and Space chooses no other phone
            term.keys("Space", "Enter")
            term.wait("Enter for a first")
            term.keys("Enter")
            term.wait("Already connected in another window.")
            self.assertEqual(json.loads(path.read_text()), other)
            self.assertEqual(sink.pages(), [])


if __name__ == "__main__":
    unittest.main()

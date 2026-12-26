"""The real menu, with both a saved bot and a webhook on loopback."""

import json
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
            term = Terminal(home, env={"NO_COLOR": "1"})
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
            sink.script(403)
            term.keys("Enter")
            term.wait("Could not send the message (HTTP 403).")


if __name__ == "__main__":
    unittest.main()

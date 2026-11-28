"""A refusal naming when it resets (`resets at <moment>`) parks the login until then.

A Grok Build seat on a meterless provider whose `updates.jsonl` ends on a 429 refusal naming
`Usage resets at <ISO>.` two days ahead of the test's clock has its login parked until that
moment in `ak usage --json` after a tick; the same refusal with the moment left out parks the
login, and not until that moment.
Black-box: tests/fixtures/akbin.py, akseat.py, fakeadapter.py.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import unittest
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

SESSION = "01a219a3-43f3-73b2-a4f2-400124f501ba"
PROMPT_ID = "f5bff44e-2859-4aeb-bea9-ff86765c5cd0"
REFUSAL = ("API error (status 429 Too Many Requests): subscription:free-usage-exhausted: "
           "You have exhausted your free Grok Build usage.")


def rate_limited_rows(message):
    def row(method, update):
        return {"timestamp": 1795726461, "method": method,
                "params": {"sessionId": SESSION, "update": update}}
    return [
        row("session/update", {"sessionUpdate": "user_message_chunk",
                               "content": {"type": "text", "text": "say hi"}}),
        row("_x.ai/session/update", {"sessionUpdate": "retry_state", "type": "exhausted",
                                     "attempts": 0, "reason": message, "is_rate_limited": True}),
        row("_x.ai/session/update", {"sessionUpdate": "turn_completed", "prompt_id": PROMPT_ID,
                                     "stop_reason": "rate_limit", "elapsed_ms": 480,
                                     "error": {"code": -32003, "message": "Rate limited",
                                               "data": message}}),
    ]


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ARefusalNamingWhenItResetsIsParkedUntilThen(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def after_tick(self, message, now):
        akconfig.write(self.home, ["grok"])
        fakeadapter.install(self.home, grokbuild="pass")
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"xai": {"provider": "xai", "meters": [], "none": True,
                                  "none_reason": "no meter", "resets": 0}}})
        seat = Seat(self.home, "acme", model="grok", screen="grok-prompt-pane.txt",
                    record={"conversation": SESSION, "launched": now - 600})
        path = (self.home.path / ".grok/sessions" / quote(str(seat.cwd), safe="")
                / SESSION / "updates.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rate_limited_rows(message)), "utf-8")
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        shown = self.home.ak("usage", "--json")
        self.assertEqual(shown.code, 0, shown.err)
        return json.loads(shown.out)["providers"]["xai"]

    def test_refusal_naming_reset_moment_parks_login_until_that_moment(self):
        now = int(time.time())
        reset = now + 2 * 86400
        iso = datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        xai = self.after_tick(f"{REFUSAL} Usage resets at {iso}.", now)
        self.assertIs(xai["exhausted"], True, xai)
        self.assertEqual(xai.get("exhausted_until"), reset, xai)

    def test_refusal_without_reset_moment_parks_login_not_until_that_moment(self):
        now = int(time.time())
        reset = now + 2 * 86400
        xai = self.after_tick(REFUSAL, now)
        self.assertIs(xai["exhausted"], True, xai)
        self.assertIsNotNone(xai.get("exhausted_until"), xai)
        self.assertLess(xai["exhausted_until"], reset, xai)


if __name__ == "__main__":
    unittest.main()

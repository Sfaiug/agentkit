"""A Grok Build turn ended on a rate limit (`stop_reason: "rate_limit"`) is read from its
session's `updates.jsonl` (`error.data`).

Grok Build 1.0.92 records a 429 refusal without `agent_result`: a `retry_state` of
`type: "exhausted"` followed by a `turn_completed` with `stop_reason: "rate_limit"` and the
server's words in `error.data`.  A tick reads those words, parks the spent login and moves
the seat to a second login with room; a `rate_limit` completion with no `error` reads `""`
and parks nothing.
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

REPO = Path(__file__).resolve().parents[1]
SESSION = "01a219a3-43f3-73b2-a4f2-400124f501ba"
PROMPT_ID = "f5bff44e-2859-4aeb-bea9-ff86765c5cd0"
RESETS = datetime.fromtimestamp(int(time.time()) + 2 * 86400, timezone.utc).strftime(
    "%Y-%m-%dT%H:%M:%SZ")
RATE_LIMIT = ("API error (status 429 Too Many Requests): subscription:free-usage-exhausted: "
              "You have exhausted your free Grok Build usage. "
              f"Usage resets at {RESETS}.")
ASK_ERROR = ("import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import harness; "
             "plugin = harness.load('grokbuild'); "
             "print(json.dumps(plugin.error({'cwd': sys.argv[2]}, sys.argv[2], sys.argv[3])))")


def user_row(text, session=SESSION):
    return {"timestamp": 1795726461, "timestamp_us": 1795726461507860, "method": "session/update",
            "params": {"sessionId": session, "update": {
                "sessionUpdate": "user_message_chunk",
                "content": {"type": "text", "text": text}}}}


def rate_limited_rows(message=RATE_LIMIT, session=SESSION):
    return [
        user_row("say hi", session=session),
        {"timestamp": 1795726461, "timestamp_us": 1795726461532508,
         "method": "_x.ai/session/update",
         "params": {"sessionId": session, "update": {
             "sessionUpdate": "retry_state", "type": "exhausted", "attempts": 0,
             "reason": message, "is_rate_limited": True}}},
        {"timestamp": 1795726461, "timestamp_us": 1795726461575204,
         "method": "_x.ai/session/update",
         "params": {"sessionId": session, "update": {
             "sessionUpdate": "turn_completed", "prompt_id": PROMPT_ID,
             "stop_reason": "rate_limit",
             "error": {"code": -32003, "message": "Rate limited", "data": message},
             "elapsed_ms": 480}}},
    ]


def rate_limit_no_error_rows(session=SESSION):
    return [
        user_row("say hi", session=session),
        {"timestamp": 1795726461, "timestamp_us": 1795726461575204,
         "method": "_x.ai/session/update",
         "params": {"sessionId": session, "update": {
             "sessionUpdate": "turn_completed", "prompt_id": PROMPT_ID,
             "stop_reason": "rate_limit", "elapsed_ms": 480}}},
    ]


def write_updates(home, cwd, session, rows):
    path = home.path / ".grok/sessions" / quote(str(cwd), safe="") / session / "updates.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


class GrokBuildsRateLimitedTurnIsReadFromItsRecord(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def plugin_error(self, cwd, session=SESSION):
        done = self.home.run(sys.executable, "-c", ASK_ERROR, str(REPO), str(cwd), session)
        self.assertEqual(done.code, 0, done.err)
        return json.loads(done.out)

    def two_login_seat(self, rows):
        """A Grok Build seat on a provider with two logins with room, at an empty composer, its
        record ending on `rows`, after one `ak watch` tick; returns (now, usage, record)."""
        akconfig.write(self.home, ["grok"],
                       providers={"xai": {"mode": "subscription",
                                          "accounts": ["default", "second"]}})
        fakeadapter.install(self.home, grokbuild="pass")
        now = time.time()
        reading = {"provider": "xai", "meters": [], "none": True, "none_reason": "no meter",
                   "resets": 0}
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"xai": {**reading,
                                  "accounts": {"default": reading, "second": dict(reading)}}}})
        seat = Seat(self.home, "acme", model="grok", screen="grok-prompt-pane.txt",
                    record={"conversation": SESSION, "account": "default", "launched": now - 600})
        write_updates(self.home, seat.cwd, SESSION, rows)
        tick = self.home.tick()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        usage = json.loads((self.home.path / ".agentkit/state/usage.json").read_text())
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        return now, usage["providers"]["xai"], record

    def test_plugin_error_reads_rate_limit_error_data(self):
        cwd = self.home.path / "code" / "acme"
        cwd.mkdir(parents=True)
        write_updates(self.home, cwd, SESSION, rate_limited_rows())
        self.assertEqual(self.plugin_error(cwd), RATE_LIMIT)
        verbatim = f"{RATE_LIMIT}  \n"
        write_updates(self.home, cwd, SESSION, rate_limited_rows(verbatim))
        self.assertEqual(self.plugin_error(cwd), verbatim)
        # Missing error, non-string error.data and non-dict error are left unread ("").
        write_updates(self.home, cwd, SESSION, rate_limit_no_error_rows())
        self.assertEqual(self.plugin_error(cwd), "")
        for bad in ({"code": -32003, "message": "Rate limited", "data": {"message": RATE_LIMIT}},
                    {"code": -32003, "message": "Rate limited"},
                    "Rate limited"):
            write_updates(self.home, cwd, SESSION, [
                user_row("say hi"),
                {"timestamp": 1795726461, "timestamp_us": 1795726461575204,
                 "method": "_x.ai/session/update",
                 "params": {"sessionId": SESSION, "update": {
                     "sessionUpdate": "turn_completed", "prompt_id": PROMPT_ID,
                     "stop_reason": "rate_limit", "error": bad, "elapsed_ms": 480}}}])
            self.assertEqual(self.plugin_error(cwd), "")
        # A newer user_message_chunk after a rate_limit clears it.
        write_updates(self.home, cwd, SESSION, [*rate_limited_rows(), user_row("try again")])
        self.assertEqual(self.plugin_error(cwd), "")

    @unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
    def test_a_rate_limited_seat_parks_its_login_and_moves_to_the_second(self):
        now, xai, record = self.two_login_seat(rate_limited_rows())
        accounts = xai["accounts"]
        self.assertGreater(accounts["default"].get("exhausted_until", 0), now, accounts)
        self.assertNotIn("exhausted_until", accounts["second"], accounts)
        self.assertEqual(record.get("account"), "second", record)

    @unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
    def test_a_rate_limit_without_error_reads_empty_and_parks_nothing(self):
        _, xai, record = self.two_login_seat(rate_limit_no_error_rows())
        self.assertNotIn("exhausted_until", xai, xai)
        self.assertNotIn("exhausted_until", xai["accounts"]["default"], xai)
        self.assertNotIn("exhausted_until", xai["accounts"]["second"], xai)
        self.assertEqual(record.get("account"), "default", record)


if __name__ == "__main__":
    unittest.main()

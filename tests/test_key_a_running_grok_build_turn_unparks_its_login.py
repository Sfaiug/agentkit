"""A running Grok Build turn unparks the login it ran on: a Stop judges the turn it ends by the
later of its start and the last `phase_changed` to `waiting_for_model` in that conversation's
`events.jsonl`, where no `turn_started` stands after it.  A refusal made after the prompt and
before that line goes on Stop (even past an unrelated malformed line); one made after it, with
no `events.jsonl`, after another phase, after a later `turn_started`, or with only another
session's file holding one, stays.  Unusable `events.jsonl` (a named pipe, an unparseable line,
or an out-of-range timestamp) falls back to the turn's start, leaving Stop answered as ever.
"""

from datetime import datetime, timezone
import json, os, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.unparking import LOGINS, Unparking

BEFORE, MARKED, AFTER, LATER = 1, 2, 3, 4   # seconds past the prompt hook
WORDS = "The api is fixed and its tests pass."


def stamp(at):
    """A moment as Grok Build 1.0.92 writes `ts` in events.jsonl."""
    return datetime.fromtimestamp(at, timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def phase(at, name="waiting_for_model"):
    return {"ts": stamp(at), "type": "phase_changed", "phase": name}


def started(at):
    return {"ts": stamp(at), "type": "turn_started", "turn_number": 1}


class ARunningGrokBuildTurnUnparksItsLogin(Unparking):
    HARNESS, PROVIDER, MODEL, SCREEN = "grokbuild", "xai", "grok", "grok-prompt-pane.txt"

    def completed(self, seat):
        return {"timestamp": 1795726461, "method": "_x.ai/session/update", "params": {
            "sessionId": seat.record["conversation"],
            "update": {"sessionUpdate": "turn_completed", "stop_reason": "end_turn"}}}

    def ran(self, lines=None, *, other=False):
        """A turn of `acme` on the second login, both logins refused MARKED past its prompt;
        `events.jsonl` holds `lines` (in that conversation, or another when `other`) before Stop."""
        seat = self.seat("acme")
        self.prompt(seat)
        heard = time.time()     # the prompt hook dated the turn before this
        for login in LOGINS:
            self.mark(login, heard + MARKED)
        self.assertEqual(self.parked(), {"default": True, "second": True})
        if lines is not None:
            path = self.updates(seat).with_name("events.jsonl")
            target = (path.parents[1] / "other-session" / "events.jsonl") if other else path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("".join(
                (entry if isinstance(entry, str) else json.dumps(entry)) + "\n"
                for line, at in lines for entry in (line(heard + at),)), encoding="utf-8")
        return self.stop(seat, self.completed(seat), lastAssistantMessage=WORDS)

    def test_a_request_after_the_parking_unparks_that_login_alone(self):
        self.ran([(started, BEFORE), (phase, AFTER), (lambda at: phase(at, "idle"), LATER)])
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_malformed_line_after_the_request_still_unparks(self):
        self.ran([(started, BEFORE), (phase, AFTER), (lambda _at: "[" * 10000, LATER)])
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_parking_made_after_the_request_stays(self):
        self.ran([(started, 0), (phase, BEFORE)])
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_no_events_file_leaves_the_parking(self):
        self.ran(None)
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_turn_started_after_the_request_leaves_the_parking(self):
        self.ran([(phase, AFTER), (started, LATER)])
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_another_phase_after_the_parking_leaves_it(self):
        self.ran([(phase, BEFORE), (lambda at: phase(at, "executing_tool"), AFTER)])
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_another_sessions_request_leaves_the_parking(self):
        self.ran([(started, BEFORE), (phase, AFTER)], other=True)
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_unusable_events_falls_back_to_start_time(self):
        plain = self.seat("plain")
        self.prompt(plain)
        unmarked = self.stop(plain, self.completed(plain), lastAssistantMessage=WORDS)
        self.assertTrue(unmarked.said, unmarked)
        seat = self.seat("acme")
        path = self.updates(seat).with_name("events.jsonl")
        cases = (
            ("fifo", lambda: os.mkfifo(path)),
            ("deep", lambda: path.write_text("[" * 10000 + "\n", encoding="utf-8")),
            ("overflow", lambda: path.write_text(
                json.dumps({"type": "phase_changed", "phase": "waiting_for_model",
                            "ts": 10**1000}) + "\n", encoding="utf-8")),
        )
        for label, prepare in cases:
            with self.subTest(case=label):
                for login in LOGINS:
                    self.mark(login)
                self.assertEqual(self.parked(), {"default": True, "second": True})
                self.prompt(seat)
                path.unlink(missing_ok=True)
                prepare()
                marked = self.stop(seat, self.completed(seat), lastAssistantMessage=WORDS)
                self.assertEqual(self.parked(), {"default": True, "second": False})
                self.assertEqual(marked.out, unmarked.out)


if __name__ == "__main__":
    unittest.main()

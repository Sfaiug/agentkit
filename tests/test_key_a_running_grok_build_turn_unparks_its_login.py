"""A running Grok Build turn unparks the login it ran on: a Stop judges the turn it ends by the
later of its start and the last `phase_changed` to `waiting_for_model` in that conversation's
`events.jsonl`, where no `turn_started` stands after it.  A refusal made after the prompt and
before that line goes on Stop; one made after it, with no `events.jsonl`, after another phase,
after a later `turn_started`, or with only another session's file holding one, stays.

The Home, its seat and its refusals are tests/fixtures/unparking.py's.  Each refusal and each
event line is dated whole seconds past a moment read once the prompt hook has returned.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import unittest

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

    def write_events(self, path, lines):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")

    def ran(self, lines=None, *, name="acme", marked=True, other=False, unreadable=False):
        """A turn of seat `name` on the second login, both logins refused MARKED past its prompt
        where `marked`; `events.jsonl` holds `lines` (in that conversation, or another when
        `other`), or is unreadable when `unreadable`, before its Stop answers the turn."""
        seat = self.seat(name)
        self.prompt(seat)
        heard = time.time()     # the prompt hook dated the turn before this
        if marked:
            for login in LOGINS:
                self.mark(login, heard + MARKED)
            self.assertEqual(self.parked(), {"default": True, "second": True})
        path = self.updates(seat).with_name("events.jsonl")
        if unreadable:
            path.mkdir(parents=True, exist_ok=True)
        elif lines is not None:
            target = (path.parents[1] / "other-session" / "events.jsonl") if other else path
            self.write_events(target, [line(heard + at) for line, at in lines])
        return self.stop(seat, self.completed(seat), lastAssistantMessage=WORDS)

    def test_a_request_after_the_parking_unparks_that_login_alone(self):
        self.ran([(started, BEFORE), (phase, AFTER),
                  (lambda at: phase(at, "idle"), LATER)])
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

    def test_an_unreadable_events_file_leaves_the_parking_and_the_stop_as_ever(self):
        unmarked = self.ran(name="plain", marked=False, unreadable=True)
        marked = self.ran(unreadable=True)
        self.assertEqual(self.parked(), {"default": True, "second": True})
        self.assertEqual(marked.out, unmarked.out)


if __name__ == "__main__":
    unittest.main()

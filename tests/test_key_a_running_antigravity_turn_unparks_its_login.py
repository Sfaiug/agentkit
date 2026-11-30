"""A running Antigravity turn unparks the login it ran on: a Stop judges the turn it ends by the
later of its start and when the last model step (`MODEL`, 15) of its conversation began
(`metadata` field 1), where no step of the owner's (`USER`, 14) stands after it.  A refusal
made after the prompt and before that model step goes on Stop (even with a non-user step after
it); one made after the model step began (though it ended later), with a later owner step, on
an error or cancelled Stop, with no conversation or only another conversation's database
holding one, stays.  An unusable database (corrupt bytes, a named pipe, no `steps` table, a
null metadata field, or an out-of-range timestamp) falls back to the turn's start, leaving
Stop answered as ever.

The Home, its seat, its hooks and its refusals are tests/fixtures/unparking.py's; the
conversation's database is built as tests/test_key_card_answers_antigravity.py builds one.
"""

import contextlib
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akseat import Seat
from fixtures.unparking import LOGINS, Unparking

USER, MODEL, TOOL = 14, 15, 16
BEFORE, MARKED, AFTER, LATER = 1, 2, 3, 4   # seconds past the prompt hook
WORDS = "The api is fixed and its tests pass."
# the schema of agy's steps table, as agy 1.2.13 wrote it
STEPS = ("CREATE TABLE `steps` (`idx` integer,`step_type` integer NOT NULL DEFAULT 0,"
         "`status` integer NOT NULL DEFAULT 0,`metadata` blob,`step_payload` blob,"
         "PRIMARY KEY (`idx`))")


def varint(value):
    out = b""
    while True:
        byte, value = value & 0x7F, value >> 7
        if not value:
            return out + bytes([byte])
        out += bytes([byte | 0x80])


def number(field, value):
    return varint(field << 3) + varint(value)


def nested(field, data):
    return varint(field << 3 | 2) + varint(len(data)) + data


def stamp(at):
    if isinstance(at, int):
        return number(1, at)
    seconds = int(at)
    nanos = round((at - seconds) * 1_000_000_000)
    if nanos == 1_000_000_000:
        seconds, nanos = seconds + 1, 0
    return number(1, seconds) + (number(2, nanos) if nanos else b"")


def step(kind, began, *, ended=None):
    metadata = nested(1, stamp(began)) + (nested(8, stamp(ended)) if ended is not None else b"")
    return kind, metadata, b""


class ARunningAntigravityTurnUnparksItsLogin(Unparking):
    HARNESS, PROVIDER, MODEL, SCREEN = "antigravity", "google", "gemini", "antigravity-prompt-pane.txt"

    def db_path(self, conversation):
        return self.home.path / ".gemini/antigravity-cli/conversations" / f"{conversation}.db"

    def write_steps(self, path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            db.execute(STEPS)
            db.executemany("INSERT INTO steps (idx, step_type, status, metadata, step_payload)"
                           " VALUES (?, ?, 3, ?, ?)",
                           [(idx, *row) for idx, row in enumerate(rows)])

    def ran(self, rows=None, *, name="acme", other=False, termination="NO_TOOL_CALL", record=None):
        """A turn of `name` on the second login, both logins refused MARKED past its prompt;
        the conversation's database holds `rows` (in that conversation, or another when
        `other`) before Stop."""
        seat = (self.seat(name) if record is None else
                Seat(self.home, name, model=self.MODEL, screen=self.SCREEN,
                     record={"account": "second", **record}, planned=True))
        self.prompt(seat)
        heard = time.time()     # the prompt hook dated the turn before this
        for login in LOGINS:
            self.mark(login, heard + MARKED)
        self.assertEqual(self.parked(), {"default": True, "second": True})
        if rows is not None:
            conv = "conv-other" if other else seat.record["conversation"]
            self.write_steps(self.db_path(conv), [build(heard) for build in rows])
        return self.stop(seat, finalModelOutput=WORDS, terminationReason=termination)

    def test_a_model_step_after_the_parking_unparks_that_login_alone(self):
        self.ran([lambda t: step(USER, t + BEFORE), lambda t: step(MODEL, t + AFTER),
                  lambda t: step(TOOL, t + LATER)])
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_parking_made_after_the_model_step_began_stays(self):
        self.ran([lambda t: step(USER, t), lambda t: step(MODEL, t + BEFORE, ended=t + AFTER)])
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_user_step_after_the_model_step_leaves_the_parking(self):
        self.ran([lambda t: step(MODEL, t + AFTER), lambda t: step(USER, t + LATER)])
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_only_another_conversations_model_step_leaves_the_parking(self):
        self.ran([lambda t: step(USER, t + BEFORE), lambda t: step(MODEL, t + AFTER)], other=True)
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_an_error_or_cancelled_stop_after_a_model_step_leaves_the_parking(self):
        for name, reason in (("errored", "ERROR"), ("cancelled", "USER_CANCELED")):
            with self.subTest(reason=reason):
                self.ran([lambda t: step(USER, t + BEFORE), lambda t: step(MODEL, t + AFTER)],
                         name=name, termination=reason)
                self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_seat_without_a_conversation_stays_parked(self):
        self.ran([lambda t: step(MODEL, t + AFTER)], other=True,
                 record={"conversation": None, "id_source": None, "resumable": False})
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_an_unusable_database_falls_back_to_turn_start(self):
        plain = self.seat("plain")
        self.prompt(plain)
        unmarked = self.stop(plain, finalModelOutput=WORDS, terminationReason="NO_TOOL_CALL")
        self.assertTrue(unmarked.said, unmarked)
        seat = self.seat("acme")
        path = self.db_path(seat.record["conversation"])
        path.parent.mkdir(parents=True, exist_ok=True)
        cases = (
            ("corrupt", lambda: path.write_bytes(b"not a sqlite database")),
            ("fifo", lambda: os.mkfifo(path)),
            ("no_table", lambda: sqlite3.connect(path).close()),
            ("null_metadata", lambda: self.write_steps(path, [(MODEL, None, b"")])),
            ("overflow", lambda: self.write_steps(path, [step(MODEL, 10**400)])),
        )
        for label, prepare in cases:
            with self.subTest(case=label):
                for login in LOGINS:
                    self.mark(login)
                self.assertEqual(self.parked(), {"default": True, "second": True})
                self.prompt(seat)
                path.unlink(missing_ok=True)
                prepare()
                marked = self.stop(seat, finalModelOutput=WORDS, terminationReason="NO_TOOL_CALL")
                self.assertEqual(self.parked(), {"default": True, "second": False})
                self.assertEqual(marked.out, unmarked.out)


if __name__ == "__main__":
    unittest.main()

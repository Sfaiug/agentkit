"""A move its last look holds for a draft leaves the seat's record as the tick found it.

A seat on a spent login, at an empty field under its refusal or with the refused prompt its harness
put back there, moves to a login with room; a draft typed as ak freezes the pane keeps the old
harness, and the seat waits as one whose draft the first look saw.  test_seat_account's offline
seat: fake tmux, meters and pane.
"""

import errno
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_seat_account as seats
from agentkit import config, orch, watch
from test_key_a_seat_whose_input_field_holds_its_refused_prompt_is_resumed import (
    PROMPT, ROWS, opencode_draft_screen)
from test_key_opencode_free_limit_waits import SESSION

NAME = seats.NAME
# its refusal above the input field Claude Code draws between two rules
EMPTY = "Usage limit reached\n─────\n❯\n─────"
DRAFT = EMPTY.replace("❯", "❯ the owner is typing")


def put_back(case):
    """Make `case`'s seat one whose harness put its refused prompt back into its field, on a
    spent login beside one with room, for as long as `case` lasts."""
    refusal = "provider.free-limit: free usage limit reached"
    case.cfg["models"]["alpha"] = dict(harness="opencode", provider="acme",
                                       model="acme/alpha", effort="high")
    case.cfg["providers"]["acme"] = {"mode": "subscription", "accounts": ["default", "second"]}
    config.save(case.cfg)
    config.save_session(case.cfg, NAME, "alpha", ["alpha"], {
        "cwd": str(case.root), "conversation": SESSION, "account": "default"})
    seats.SeatAccount.cached(case, lambda p: p.update(acme={"accounts": {
        "default": {"provider": "acme", "meters": [], "exhausted_until": case.now + 3600},
        "second": {"provider": "acme", "meters": []}}}))
    case.pane = opencode_draft_screen(ROWS)
    watch.seat_write(NAME, usage_refusal={"line": refusal, "at": case.now - 60})
    for owner, name, said in ((orch, "command", ["true"]), (watch, "recorded_error", refusal),
                              (watch, "_last_user_prompt", PROMPT)):
        case.stack.enter_context(patch.object(owner, name, return_value=said))


class HeldAtItsLastLook(unittest.TestCase):
    setUp, meters, type_into, tick = (
        seats.SeatAccount.setUp, seats.SeatAccount.meters, seats.SeatAccount.type_into,
        seats.SeatAccount.tick)
    drafted = None      # the screen the owner types from the move's last look on

    def tmux(self, *args, **kwargs):
        if self.drafted is not None and args[:2] == ("set-option", "-p") and orch.FROZEN_OPTION in args:
            self.pane = self.drafted    # typed as ak froze the pane, drawn before its last look
        return seats.SeatAccount.tmux(self, *args, **kwargs)

    def record(self):
        seat = watch.seat_read(NAME)
        return (config.session_records()[NAME]["account"], seat.get("usage_refusal"),
                seat.get("usage_wait"))

    def test_the_seat_waits_with_its_record_as_found_and_moves_once_its_field_is_empty(self):
        self.pane, self.drafted = EMPTY, DRAFT
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 60})
        found = self.record()
        for _ in range(2):      # the move's last look, then a first look, see the draft
            self.tick()
            self.assertEqual((self.record(), self.typed, self.commands), (found, [], []))
            self.assertEqual(self.pane, DRAFT)
        self.assertFalse([line for line in self.logs if "reopen failed" in line])
        self.pane, self.drafted = EMPTY, None
        self.tick()
        self.assertEqual((self.record()[0], len(self.commands)), ("second", 1))

    def test_a_pane_closed_at_its_last_look_leaves_the_record_as_found(self):
        self.pane, self.drafted = EMPTY, ""     # read as tmux reads a pane gone: nothing
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 60})
        found = self.record()
        self.tick()
        self.assertEqual((self.record(), self.typed, self.commands), (found, [], []))
        self.assertFalse([line for line in self.logs if "reopen failed" in line])

    def test_what_fails_to_go_back_after_its_last_look_is_reported(self):
        for method, gone in (("unlink", lambda: config.seat_file("launch", NAME).with_suffix("")),
                             ("replace", lambda: config.session_path(NAME)),
                             ("replace", lambda: config.seat_state_path(NAME))):
            self.setUp()
            path = str(gone())
            with self.subTest(path=path):
                self.pane, self.drafted, real = EMPTY, "", getattr(Path, method)
                watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 60})

                def failing(*args, **kwargs):   # by name: each launch file has a suffix of its own
                    if self.pane == "" and any(str(arg).startswith(path) for arg in args):
                        raise OSError(errno.EIO, "disk gone")
                    return real(*args, **kwargs)
                with patch.object(Path, method, failing):
                    self.tick()
                self.assertEqual((self.record()[0], self.commands), ("default", []))
                self.assertTrue([line for line in self.logs
                                 if "account reopen failed" in line and "disk gone" in line])

    def test_both_rollback_failures_are_reported(self):
        self.pane = EMPTY
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 60})
        facts = config.hook_facts_path(NAME)
        facts.write_text('{"event":"Stop"}')

        def refuse(*args, **kwargs):
            if "respawn-pane" in args:
                update.side_effect = OSError(errno.ENOSPC, "session full")
                return 1, "respawn refused"
            return self.tmux(*args, **kwargs)

        with patch.object(config, "update_session", wraps=config.update_session) as update, \
                patch.object(orch, "tmux_out", side_effect=refuse), \
                patch.object(os, "link", side_effect=OSError(errno.EIO, "disk gone")) as link:
            self.tick()
        self.assertEqual((self.record()[0], self.commands), ("default", []))
        self.assertEqual(link.call_args.args[0].read_text(), '{"event":"Stop"}')
        self.assertTrue([line for line in self.logs if "account reopen failed" in line
                         and "session full" in line and "disk gone" in line])

    def test_a_word_added_to_the_refused_prompt_put_back_leaves_the_record_as_found(self):
        put_back(self)
        self.drafted = opencode_draft_screen((*ROWS[:-1], f"{ROWS[-1]} please"))
        found = self.record()
        with patch.object(watch, "pane_unread", return_value=False):
            self.tick()
        self.assertEqual((self.record(), self.typed, self.commands), (found, [], []))
        self.assertEqual(self.pane, self.drafted)
        self.assertFalse([line for line in self.logs if "reopen failed" in line])


if __name__ == "__main__":
    unittest.main()

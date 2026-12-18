"""A seat keeps its place and spends its turn even while its receipts change names."""

import functools
import json
import os
import unittest
from unittest.mock import patch

from test_admission_seats_in_turn import AdmissionFixture
from agentkit import config, gate, look, record, update


class RenamedTurns(AdmissionFixture, unittest.TestCase):
    def line(self):
        for at, name in enumerate("abcde", 1):
            self.queued(name, at, "acme" if name in "abc" else "docs")
        self.grant("a")

    def change(self, name, **fields):
        with record.record(config.RUNS / name) as state:
            state.update(fields)

    def grant(self, names):
        for name in names:
            self.assertTrue(self.claim(name), name)
            self.change(name, state="pass")

    def drain(self, names):
        self.assert_order(list(names))
        self.grant(names)
        self.assertEqual(gate.slot_queue()[5], {})

    def test_renaming_the_seat_just_admitted(self):
        self.line()
        config.rename_session("acme", "build")
        for name in "bc":
            self.change(name, launched_session="build")
        self.assertFalse(self.claim("b"))
        self.drain("dbec")

    def test_renaming_the_seat_due_next(self):
        self.line()
        config.rename_session("docs", "guide")
        for name in "de":
            self.change(name, launched_session="guide")
        self.drain("dbec")

    def test_partly_updated_receipts_including_a_legacy_launch(self):
        self.line()
        config.rename_session("acme", "build")
        config.rename_session("docs", "guide")
        self.change("b", launched_session="build")
        self.change("d", launched_session=None, session="docs")
        self.change("e", launched_session="guide")
        self.drain("dbec")

    def test_stopping_the_renamed_peer_leaves_its_turn_to_its_next_waiter(self):
        self.queued("f", 6, "lint")
        self.line()
        config.rename_session("docs", "guide")
        self.change("d", launched_session="guide", state="stopped", slot_waiting=False)
        self.change("e", launched_session="guide")
        self.drain("efbc")

    def test_stopping_the_whole_renamed_seat_preserves_both_other_batches(self):
        self.queued("f", 6, "lint")
        self.queued("g", 7, "lint")
        self.line()
        config.rename_session("docs", "guide")
        for name in "de":
            self.change(name, launched_session="guide", state="stopped", slot_waiting=False)
        self.drain("fbgc")

    def test_a_rename_during_the_host_check_charges_the_ranked_batch(self):
        self.line()
        self.grant("d")
        admit = gate._host_admits

        def rename(state, readings, is_first, running=0, **_kw):
            config.rename_session("acme", "build")
            state["launched_session"] = "build"
            self.change("c", launched_session="build")
            return admit(state, readings, is_first, running)

        with patch.object(gate, "_host_admits", rename):
            self.grant("b")
        self.drain("ec")

    def test_two_renames_while_resolving_older_names_before_ranking(self):
        self.line()
        self.grant("d")
        config.rename_session("acme", "build")
        config.rename_session("build", "check")
        self.change("c", launched_session="build")
        follow = config.followed_session
        moves = {"acme": "ship", "check": "release"}
        reached = []

        def racing(name):
            current, data = follow(name)
            reached.append(current)
            if name in moves:
                with look.aside(), patch.object(config, "followed_session", follow):
                    config.rename_session(current, moves.pop(name))
            return current, data

        def priority(state):
            self.assertIn("release", reached)
            return False

        with look.one_look(), patch.object(config, "followed_session", racing), \
                patch.object(update, "first_place", side_effect=priority) as first:
            self.grant("b")
            self.assertCountEqual([call.args[0]["run_id"] for call in first.call_args_list],
                                  "bbce")  # once per waiter, then b's count bypass decision
        self.assertFalse(self.claim("c"))
        self.drain("ec")

    def test_a_held_repair_gets_first_place_without_its_normal_turn_count(self):
        self.line()
        self.queued("f", 6, "lint", first=True)
        self.assertFalse(self.claim("b"))  # f has spent no first turns
        config.rename_session("acme", "build")
        self.change("b", launched_session="build", started_at=2,
                    pr="https://github.com/acme/tools/pull/1")
        self.change("a", state="running")  # the count cap is full
        held = config.TMP / update.PUT_BACK
        held.mkdir(parents=True)
        (held / "handed").write_text('{"seat":"acme","at":1}')
        with patch.object(update, "_git", return_value=(0, "acme/tools")) as git:
            self.grant("b")
            self.assertEqual(git.call_count, 2)  # rank and count bypass
        self.change("a", state="pass")
        self.drain("fdce")

    def test_repair_reunites_the_batches_at_the_greatest_surviving_count(self):
        config.STATE.mkdir()
        pointer = config.session_path("build")
        pointer.write_text('{"renamed":"docs"}')
        self.queued("a", 1, "acme")
        self.queued("b", 2, "build")
        self.queued("c", 3, "acme")
        self.queued("d", 4, "docs")
        self.queued("e", 5, "docs")
        with look.one_look():
            self.assertEqual(config.resolve_session("build"), "docs")
            pointer.write_text("{")
            self.grant("a")
            self.assert_order(list("bdce"))
            pointer.write_text('{"renamed":"acme"}')
            self.drain("dbec")
            self.assertEqual(config.resolve_session("build"), "docs")

    def test_an_overlong_old_name_still_has_one_turn(self):
        for at, name in enumerate("ab", 1):
            self.queued(name, at, "old " + "x" * 300)
        self.queued("c", 3, "docs")
        self.drain("acb")

    def test_a_malformed_target_leaves_the_recorded_seats_separate(self):
        config.STATE.mkdir()
        config.session_path("acme").write_text('{"renamed":"build"}')
        config.session_path("build").write_text('{"renamed":null}')
        for at, name in enumerate("abcd", 1):
            self.queued(name, at, "acme" if name in "ab" else "build")
        self.grant("a")
        self.assertEqual(gate.slot_queue()[2], list("cbd"))
        self.drain("cbd")

    def test_a_later_seats_pipe_cannot_block_a_grant(self):
        config.STATE.mkdir()
        fifo = config.session_path("build")
        os.mkfifo(fifo)
        self.queued("a", 1, "acme", first=True)
        self.queued("b", 2, "build", first=True)
        real_open = os.open

        def guarded(path, flags, *args, **kwargs):
            if os.fspath(path) == os.fspath(fifo):
                self.assertTrue(flags & os.O_NONBLOCK)
            return real_open(path, flags, *args, **kwargs)

        checked = functools.partial(open, opener=guarded)
        with patch.object(os, "open", guarded), patch("io.open", checked), \
                patch("builtins.open", checked):
            self.grant("a")

    def test_a_damaged_pending_id_in_a_stopped_batch_cannot_block_a_fresh_grant(self):
        queue = {"at": 1, "running": 0, "queue": ["stopped"],
                 "turns": [[True, True, True, "old", "", 4, [["stopped"]]]]}
        (config.RUNS / ".slots.queue").write_text(json.dumps(queue))
        self.queued("a", 2, "docs")
        self.drain("a")

    def test_a_fresh_batch_and_seatless_arrivals_each_take_their_own_turn(self):
        self.queued("j", 6, "docs")
        self.line()
        self.grant("db")
        config.rename_session("acme", "build")
        self.change("c", state="stopped", slot_waiting=False)
        self.queued("f", 7, "build")
        self.queued("g", 8)
        self.queued("h", 9, "")
        self.queued("i", 10, "g")
        self.drain("efghij")


if __name__ == "__main__":
    unittest.main()

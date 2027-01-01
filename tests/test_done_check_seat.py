"""A check belongs to the launch it began on, even across a rename or reuse of its name."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
from itertools import permutations
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import (config, done_check, hand_in, look, macbridge, notify, orch, plan, stop, turn_end,
                      usage, worker)

ASK = "Email a receipt."
RENAMED = "acme-site"
STEP = "- [x] Send receipts"


class DoneCheckSeat(Seats):
    def setUp(self):
        super().setUp()     # SEAT's record is a legacy one, with no `created`
        self.enterContext(patch.object(done_check, "checkers", return_value=[["opus"]]))
        owner = SimpleNamespace(name="fake", said=lambda *_a: [], answers=lambda *_a: [],
                                read_by=lambda *_a: None,
                                user_messages=lambda *_a, **_kw: [{"at": 20.0, "text": ASK}])
        self.enterContext(patch.object(notify, "conversation_of",
                                       lambda *_a, **_kw: (owner, {}, None, "conv")))
        self.enterContext(patch.object(worker, "turn", self.turn))
        self.enterContext(patch.object(done_check.asks, "listed", return_value=[]))
        self.enterContext(patch.object(done_check.asks, "again", return_value=(None, [], [])))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.pool = self.enterContext(ThreadPoolExecutor(3))
        self.turns = []
        self.checked = config.seat_file("checked", SEAT)
        self.plan = config.seat_file("plan", SEAT)
        self.plan.write_text(STEP + "\n")

    def turn(self, _cfg, _model, ask, _workspace, out, limit, **_kw):
        self.assertEqual(limit, 60 * done_check.record.SILENCE_MINUTES)
        if ask.startswith("# Which of these"):
            raise RuntimeError("whatever fails as a gap is weighed, it stands")
        begun, release, gap = self.turns.pop(0)
        begun.set()
        self.assertTrue(release.wait(10))
        rows = [{"kind": "finding", "path": "owner/1.md", "line": 1, "what": "No receipts",
                 "why": "Asked for", "evidence": {"quote": ASK}}] if gap else []
        out.mkdir()
        hand_in.write(out / hand_in.FILE, [{"kind": "turn", "role": "reviewer-scratch"},
                                           *rows, {"kind": "done"}])

    def start(self, gap=False, name=SEAT):
        """Pause the model until end(). The caller's pass still holds the original record."""
        begun, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.turns.append((begun, release, gap))

        def run():
            with look.one_look():
                return done_check.check(*config.followed_session(name))[0]
        check = self.pool.submit(run)
        self.assertTrue(begun.wait(10))

        def end():
            release.set()
            self.assertEqual(check.result(timeout=10), int(gap))
        return end

    def test_collection_while_reading_a_copy_leaves_the_seat_unchecked(self):
        shot = "/Users/acme/shot.png"
        self.enterContext(patch.object(notify, "owner_messages", return_value=[{"at": 20, "text": shot}]))
        with macbridge.ask(macbridge.directories(), shot, 0) as answer:
            answer.dest.touch()
            answer.delivered = True
        stat = Path.stat

        def collect(path, **kw):
            if path == answer.dest:
                path.unlink()
            return stat(path, **kw)

        with patch.object(Path, "stat", collect):
            code, why = done_check.check(*config.followed_session(SEAT))
        self.assertEqual(code, done_check.FAILED)
        self.assertIn(answer.dest.name, why)
        self.assertFalse(self.checked.exists())
        self.start()()     # the next check no longer names it

    def test_late_checks_cannot_confirm_or_revoke_a_fresh_launch(self):
        forget = plan.forget

        def cleanup(name):
            with notify.session_lock(name, wait=False) as free:
                self.assertIsNone(free)     # no check can publish during cleanup
            forget(name)

        self.enterContext(patch.object(plan, "forget", cleanup))
        self.enterContext(patch.object(usage, "collect", return_value={}))
        self.enterContext(patch.object(config, "harness_present", return_value=True))
        self.enterContext(patch.object(orch, "held_names", return_value=set()))
        self.enterContext(patch.object(orch, "find", return_value=None))
        self.enterContext(patch.object(orch.shutil, "which", return_value="tmux"))
        self.enterContext(patch.object(orch, "fresh_command", return_value=(["fake"], None)))
        self.enterContext(patch.object(orch, "launch"))
        clock = self.enterContext(patch.object(orch, "time"))

        late = self.start()
        asks = config.seat_file("asks", SEAT)
        asks.write_text("owner/1.md | old | old\n")
        clock.time.return_value = 1
        orch.create(self.cfg, SEAT, self.root, prompting=False)
        self.assertFalse(asks.exists())
        self.plan.write_text(STEP + "\n")     # same words and plan, different launch
        late()
        self.assertFalse(self.checked.exists())
        self.assertTrue(stop.owed(SEAT))

        success, gap = self.start(), self.start(gap=True)
        clock.time.return_value = 2
        self.assertTrue(orch.ensure(self.cfg, SEAT))
        self.plan.write_text(STEP + " by email\n")
        own = self.start()
        own()
        kept = self.checked.read_text()
        success()
        self.assertEqual(self.checked.read_text(), kept)
        gap()
        self.assertEqual(self.checked.read_text(), kept)
        self.assertFalse(stop.owed(SEAT))

    def test_removed_legacy_name_cannot_change_its_slugs_receipt(self):
        spaced = SEAT.replace("-", " ")     # legacy too; a user spelling it leads to SEAT
        self.checked.write_text("SEAT's own\n")
        for gap in (False, True):
            with self.subTest(gap=gap):
                config.save_session(self.cfg, spaced, "opus", ["astra"], {"cwd": str(self.root)})
                late = self.start(gap, spaced)
                orch.forget_seat(spaced, config.session_record(spaced))
                late()
                self.assertEqual(self.checked.read_text(), "SEAT's own\n")
                self.assertFalse(config.seat_file("checked", spaced).exists())

    def test_last_check_to_finish_wins_across_a_rename(self):
        gap, success = self.start(gap=True), self.start()
        config.rename_session(SEAT, RENAMED)
        moved = config.seat_file("checked", RENAMED)
        success()
        self.assertTrue(moved.exists())
        self.assertFalse(stop.owed(RENAMED))
        gap()
        self.assertFalse(moved.exists())
        self.assertFalse(self.checked.exists())

        success, gap = self.start(), self.start(gap=True)
        config.rename_session(RENAMED, SEAT)
        gap()
        success()
        self.assertTrue(self.checked.exists())
        self.assertFalse(moved.exists())

    def test_merged_entry_keeps_again_from_later_line_and_orders_by_first(self):
        quotes = ("Print it.", "Email it.", "Archive it.")
        lines = [f"owner/1.md | {q} | {w}" for q, w in zip(quotes, ("print", "email", "archive"))]
        before = {"code": {}, "held": {lines[0]: "ran it", lines[1]: "ran it"},
                  "gaps": {lines[2]: [["no archive", "asked for", {}]]}}
        owner = SimpleNamespace(name="fake", said=lambda *_a: [], answers=lambda *_a: [],
                                read_by=lambda *_a: None,
                                user_messages=lambda *_a, **_kw: [{"at": 20.0, "text": " ".join(quotes)}])
        gap = lambda line, what: {"kind": "finding", "path": "asks.md", "line": line, "what": what,
                                  "why": "asked", "evidence": {"quote": quotes[line - 1]}}
        by_model = {}

        def turn(_cfg, model, ask, _workspace, out, env, **_kw):
            if ask.startswith("# Which of these"):
                raise RuntimeError("stand")
            rows, holds = by_model[model]
            out.mkdir()
            given = json.loads(Path(json.loads(env[hand_in.CHECKS_ENV])["asks"]).read_text())
            Path(given["holds"]).write_text(holds)
            hand_in.write(out / hand_in.FILE, [{"kind": "turn", "role": "reviewer-scratch"}, *rows, {"kind": "done"}])

        with patch.object(done_check, "checkers", return_value=[["opus"], ["astra"]]), \
                patch.object(notify, "conversation_of", lambda *_a, **_kw: (owner, {}, None, "conv")), \
                patch.object(done_check.asks, "listed", return_value=lines), \
                patch.object(done_check.asks, "again", return_value=(before, lines, [3])), \
                patch.object(worker, "turn", turn):
            # Opus files on held line 1 (+3), Astra on open line 3 (+1): merged entry keeps again=True.
            by_model.update(opus=([gap(2, "no email"), gap(1, "no print")], "3 | gap at line 1\n"),
                            astra=([gap(3, "still no archive")], "1 | gap at line 3\n2 | ran it\n"))
            self.assertEqual(done_check.check(*config.followed_session(SEAT)), (
                1, f"{SEAT}: 2 things its owner asked not in its work\n"
                   f'- no print\n  still no archive\n  the owner: "{quotes[0]}", open since an earlier check\n'
                   f'- no email\n  the owner: "{quotes[1]}"'))
            # Line 2 alone and line 3 linking back to line 1: entry for first=1 still comes first.
            by_model["opus"] = ([gap(2, "no email")], "1 | ran it\n3 | ran it\n")
            self.assertEqual(done_check.check(*config.followed_session(SEAT)), (
                1, f"{SEAT}: 2 things its owner asked not in its work\n"
                   f'- still no archive\n  the owner: "{quotes[2]}", open since an earlier check\n'
                   f'- no email\n  the owner: "{quotes[1]}"'))
            # Both find line 2 missing and only Opus links line 1 to it: one ask.
            by_model.update(opus=([gap(2, "no email")], "1 | gap at line 2\n3 | ran it\n"),
                            astra=([gap(2, "no email")], "1 | ran it\n3 | ran it\n"))
            self.assertEqual(done_check.check(*config.followed_session(SEAT)), (
                1, f"{SEAT}: 1 thing its owner asked not in its work\n"
                   f'- no email\n  the owner: "{quotes[1]}"'))
            # Opus finds two apart, alike in words: Astra linking one to the other hides neither.
            by_model.update(opus=([gap(1, "it fails"), gap(2, "it fails")], "3 | gap at line 1\n"),
                            astra=([gap(2, "it fails")], "1 | gap at line 2\n3 | gap at line 2\n"))
            self.assertEqual(done_check.check(*config.followed_session(SEAT)), (
                1, f"{SEAT}: 2 things its owner asked not in its work\n"
                   f'- it fails\n  the owner: "{quotes[0]}"\n- it fails\n  the owner: "{quotes[1]}"'))


class ManualSeat(Seats):
    def setUp(self):
        super().setUp()
        config.seat_file("plan", SEAT).write_text(STEP + "\n")
        self.checked = config.seat_file("checked", SEAT)
        self.checked.write_text(done_check.fingerprint([(20, ASK, ASK)], [STEP]) + "\n")

    def test_stop_ignores_an_orphaned_receipt_without_opening_it(self):
        config.session_path(SEAT).unlink()     # only tmux knows this seat
        self.assertEqual(stop.recorded_ending(SEAT), (True, []))
        self.checked.write_bytes(b"\xff")
        self.assertEqual(stop.recorded_ending(SEAT), (True, []))
        self.checked.unlink()
        self.assertEqual(stop.recorded_ending(SEAT), (True, []))

    def assertHeld(self):
        config.write_latch(config.stop_path(SEAT), {"turn": 100})
        self.assertTrue(turn_end.held(SEAT, {"last_assistant_message": "Receipts sent."}, []))

    def test_an_unreadable_record_still_holds_the_seat(self):
        for damaged in ("{", "[]", "null", '{"renamed":null}', '{"renamed":"acme","created":1}'):
            with self.subTest(damaged=damaged):
                config.session_path(SEAT).write_text(damaged)
                self.assertIs(done_check.comparison(SEAT, [STEP]), True)
                self.assertEqual(stop.recorded_ending(SEAT), (False, []))
                self.assertHeld()

    def test_a_damaged_launch_pointer_holds_the_seat_after_its_plan_moved(self):
        saved = config.session_record(SEAT)
        config.rename_session(SEAT, RENAMED)
        self.assertHeld()
        config.session_path(SEAT).write_text(json.dumps({**saved, "renamed": RENAMED}))
        self.assertHeld()

    def test_stop_distinguishes_a_missing_rename_target_from_a_damaged_one(self):
        config.session_path(SEAT).write_text('{"renamed":"acme"}')
        self.assertEqual(stop.recorded_ending(SEAT), (True, []))
        config.session_path("acme").write_text("null")
        self.assertEqual(stop.recorded_ending(SEAT), (False, []))

    def test_unreadable_answers_leave_no_lines_to_skip(self):
        path = config.seat_file("answers", SEAT)
        lines = ["a", "b"]
        for damaged in (None, {"code": {}, "held": {"a": None}, "gaps": {}},
                        {"code": {}, "held": {"a": "ran it"},
                         "gaps": {"b": [["no b", "asked for", {"acme": None}]]}}):
            path.write_text(json.dumps(damaged))
            self.assertEqual(done_check.asks.again(SEAT, lines, {}), (None, lines, None))

    def test_a_model_standing_in_begins_the_list_anew(self):
        asks, ws = done_check.asks, self.root / "ws"
        ws.mkdir()
        (ws / asks.FILE).symlink_to("gone")     # what the one before it left

        def lists(*_):
            (ws / asks.FILE).write_text("owner/1.md | Retry. | a button\n")
            return SimpleNamespace(done=True)
        self.assertEqual(asks.listed(SEAT, config.session_record(SEAT), [(1, "Retry.", "Retry.")], [], {}, ws,
                                     "", lists), ["owner/1.md | Retry. | a button"])

    def test_a_line_nobody_came_to_an_answer_on_stays_open(self):
        asks = done_check.asks
        owner = {"owner/1.md": "Email the following:\nBuyer\nEmail the following:\nSeller"}

        def gap(line, what, quote="", path="owner/1.md", **also):
            return {"path": path, "line": line, "what": what, "why": "asked for", "evidence": {"quote": quote},
                    **also}
        # Two gaps on no line get one each, though their quotes share their longest line.
        old, new = {"acme": "abc"}, {"acme": "def"}
        # The gap b goes with was dropped, and of d nothing was said.
        left = asks.answered(["a", "b", "c", "d"], [(1, "ran it"), (2, "gap at line 1")], [
            gap(3, "no c", path=asks.FILE), gap(2, "no email", "Email the following:\nBuyer"),
            gap(4, "no email", "Email the following:\nSeller")], owner, None, old)
        buyer, seller = [line for line in left["gaps"] if line.startswith("owner/")]
        self.assertIn("Buyer", buyer)
        self.assertIn("Seller", seller)
        self.assertEqual(left, {"held": {"a": "ran it"}, "gaps": {
            "b": [], "c": [["no c", "asked for", old]], buyer: [["no email", "asked for", old]],
            seller: [["no email", "asked for", old]], "d": []}})
        # the turn that had the last three came to nothing: they stay as they were
        self.assertEqual(asks.answered(["a", "b", "c", "d", buyer, seller], [(2, "gap at line 1")],
                                       [gap(1, "a broke", path=asks.FILE, also=[2])], owner, left, new),
                         {"held": {}, "gaps": {**left["gaps"], "a": [["a broke", "asked for", new]],
                                               "b": [["a broke", "asked for", new]]}})
        # A normal ask whose quote holds ` | mended: ` is not a generated line and lends no age,
        # while a genuinely generated mended line does; an empty [] from a failed turn is not a prior gap.
        mended_owner = {"owner/1.md": "Print counts. Show broken: N | mended: M on screen."}
        mended_lines = ["owner/1.md | Print counts. | print",
                        "owner/1.md | Show broken: N | mended: M on screen. | show counts"]
        first = asks.answered(mended_lines, [(1, "printed")],
                              [gap(2, "missing counts", path=asks.FILE),
                               gap(1, "page blank", "Print counts.")], mended_owner, None, old)
        mended_line = next(line for line in first["gaps"] if line not in mended_lines)
        linked_normal = gap(1, "broken print", path=asks.FILE, also=[2])
        linked_mended = gap(1, "still blank", path=asks.FILE, also=[3])
        asks.answered([*mended_lines, mended_line], [(2, "gap at line 1"), (3, "gap at line 1")],
                      [linked_normal, linked_mended], mended_owner, first, new)
        self.assertEqual((linked_normal["again"], linked_mended["again"]), (False, True))
        # A failed turn leaves [] in gaps; finding it missing on the next check is not "again".
        unchecked = asks.answered(mended_lines, [], [gap(2, "missing counts", path=asks.FILE)],
                                  mended_owner, None, old)
        first_seen = gap(1, "no print", path=asks.FILE)
        asks.answered(mended_lines, [(2, "shown")], [first_seen], mended_owner, unchecked, new)
        self.assertFalse(first_seen["again"])
        # A gap on no list line whose quote ends in ` |` (e.g. a Markdown table row) stays in again().
        row = "| Plan | Price |"
        table_owner = {"owner/1.md": f"Print it.\n{row}"}
        table_lines = ["owner/1.md | Print it. | print"]
        saved = asks.answered(table_lines, [(1, "printed")],
                              [gap(2, "no price column", row)], table_owner, None, old)
        config.seat_file("answers", SEAT).write_text(json.dumps({**saved, "code": old}))
        _, next_lines, left_open = asks.again(SEAT, table_lines, table_owner)
        self.assertEqual((len(next_lines), left_open, asks.quote(next_lines[-1], table_owner)), (2, [2], row))
        linked_table = gap(1, "broken table", path=asks.FILE, also=[2])
        asks.answered(next_lines, [(2, "gap at line 1")], [linked_table], table_owner, saved, new)
        self.assertTrue(linked_table["again"])

    def test_which_gaps_are_one_is_the_same_in_any_order_of_the_asks(self):
        for count, *gaps in (       # each the line it stands on, then those its turn said go with it
                (1, "ba", "b"), (1, "bac", "cb"),
                (2, "ba", "ca"),                # two causes of one more line
                (2, "ab", "b"),                 # the second's turn saw a hold
                (2, "ac", "b", "bac"),          # the first two one turn's, found apart
                (1, "ab", "bac", "cb")):        # the outer two are one by the middle one alone
            for lines in permutations("abc"):
                with self.subTest(gaps=gaps, lines=lines):
                    at = lambda line: lines.index(line) + 1
                    found = [{"path": done_check.asks.FILE, "line": at(line), "also": [*map(at, also)],
                              "what": "it fails", "why": "asked for"} for line, *also in gaps]
                    found.sort(key=lambda row: row["line"])
                    done_check.asks.answered(lines, [], found, {}, None, {})
                    self.assertEqual(len({row["first"] for row in found}), count)

    def test_whatever_stops_one_model_the_next_takes_its_turn(self):
        def turn(model):
            model.encode("ascii")
            return model
        self.assertEqual(done_check.first_of(["opus-é", "astra"], turn), "astra")


if __name__ == "__main__":
    unittest.main()

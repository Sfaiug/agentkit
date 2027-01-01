"""Reopening a Codex thread can move its last turn to another rollout."""

from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
import glob
import gzip
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from test_seat_error_record import completed
from agentkit import box, config, done_check, harness, history, retention
from agentkit.harness import codex

KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")
T = 1_798_286_400       # 26 Dec 2026 12:00 UTC


class ContinuedRollout(Sandbox):
    def setUp(self):
        super().setUp()
        self.saved = self.rollout(13, "", 10)
        self.seat = ({"conversation": "thread", "transcript": str(self.saved)},
                     str(self.root), "thread")

    def path(self, day, suffix):
        folder = self.root / f".codex/sessions/2026/12/{day}"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"rollout-2026-12-{day}T12-00-00-thread{suffix}.jsonl"

    def rollout(self, day, suffix, at, message=None, **meta):
        path = self.path(day, suffix)
        header = {"type": "session_meta", "payload": {"id": "thread", "cwd": str(self.root), **meta}}
        error = {"message": message, "codex_error_info": "other"} if message else None
        path.write_text(json.dumps(header) + "\n" + json.dumps(completed("turn", error=error)) + "\n")
        os.utime(path, (at, at))
        return path

    def hold(self, day, suffix, at, text, model="astra", extra=()):
        path = self.rollout(day, suffix, at)
        u, a = [{"type": "item_completed", "item": {"type": k, "content": [{"type": "text", "text": s}]}}
                for k, s in (("UserMessage", f"{text}?"), ("AgentMessage", f"{text}."))]
        rows = [("turn_context", {"model": model, "effort": "high"}), ("event_msg", u),
                ("response_item", {"type": "custom_tool_call", "name": "exec", "input": text}),
                ("compacted", {"message": f"{text} so far"}), ("event_msg", a),
                ("response_item", {"type": "custom_tool_call_output", "output": ""}), *extra]
        with path.open("a") as file:
            file.writelines(json.dumps({"timestamp": f"2026-12-{day}T12:00:0{i}Z",
                                        "type": k, "payload": p}) + "\n" for i, (k, p) in enumerate(rows))
        os.utime(path, (at, at))
        return path

    def test_all_that_was_said_is_read_in_the_order_the_rollouts_began(self):
        """The saved one's words read first, and hide none, also where it was written last."""
        card = ("response_item", {"type": "function_call", "name": codex.PLAN_TOOL, "call_id": "c",
                                  "arguments": '{"questions":[{"id":"q","question":"Pick?"}]}'})
        pick = ("response_item", {"type": "function_call_output", "call_id": "c",
                                  "output": '{"answers":{"q":{"answers":["Blue"]}}}'})
        paths = [self.hold(13, "", 40, "One", extra=(card,)),
                 self.hold(17, "_b", 20, "Two", extra=(pick,)), self.hold(18, "_a", 10, "Three")]
        self.assertEqual((codex.read_by(*self.seat), codex.transcript(*self.seat)),
                         ([str(p.resolve()) for p in paths], str(paths[0].resolve())))
        for mode in (nullcontext(), harness.strictly()):
            with mode:
                self.assertEqual([t["text"] for t in codex.said(*self.seat)],
                                 ["One?", "One.", "Two?", "Two.", "Three?", "Three."])
                self.assertEqual([r["text"] for r in codex.user_messages(*self.seat)], ["One?", "Two?", "Three?"])
                self.assertEqual([r["answer"] for r in codex.answers(*self.seat)], ["Blue"])
                self.assertEqual(codex.compacted(*self.seat)[::2], ("Three so far", [{"who": "model", "text": "Three."}]))
                self.assertEqual([a for t, a in codex.calls(*self.seat) if t == "exec"], ["One", "Two", "Three"])
        seat = [(harness.load("codex"), *self.seat)]
        before = done_check.asked("acme", seat, [], [], None)
        os.utime(paths[2], (50, 50))
        self.assertNotEqual(done_check.asked("acme", seat, [], [], None), before)

    def test_the_model_and_the_last_request_are_the_newest_rollouts(self):
        err = ("event_msg", completed("turn", error={"message": "Original error"})["payload"])
        self.hold(13, "", 10, "One", extra=(err,))
        newer = self.hold(17, "_a", 20, "Two", model="sol")
        self.assertEqual(codex.running(*self.seat)[:2], ("sol", "high"))
        self.assertEqual(codex.last_request(*self.seat), harness.moment("2026-12-17T12:00:05Z"))
        with newer.open("a") as file:
            file.write('{"d":' + "[" * 20000 + "0" + "]" * 20000 + "}\n" + newer.read_text().splitlines()[-2] + "\n")
        os.utime(newer, (20, 20))
        self.assertEqual(codex.error(*self.seat), "Original error")
        self.assertEqual(codex.running(*self.seat), ("astra", "high", harness.moment("2026-12-13T12:00:04Z")))

    def test_last_write_wins_only_for_errors(self):
        self.rollout(17, "_one", 30, "Request declined")
        self.rollout(18, "_two", 20, "Earlier error")
        self.assertEqual(codex.error(*self.seat), "Request declined")
        os.utime(self.saved, (40, 40))
        self.assertEqual(codex.error(*self.seat), "")

    def test_a_continuation_holding_only_its_header_dates_no_turn(self):
        self.assertEqual(codex.turn_at(*self.seat), harness.moment(completed("turn")["timestamp"]))
        path = self.rollout(17, "_one", 20)
        path.write_text(path.read_text().splitlines()[0] + "\n")
        os.utime(path, (20, 20))
        self.assertIsNone(codex.turn_at(*self.seat))

    def test_newer_files_must_belong_to_the_thread(self):
        self.rollout(17, "_one", 20, "Request declined")
        self.rollout(18, "_other", 30, "Other thread", id="other")
        self.rollout(19, "_child", 40, "Child", thread_source="subagent")
        self.rollout(20, "_spawn", 50, "Spawn", source={"subagent": {}})
        self.rollout(21, "-other_one", 60, "Wrong filename")
        self.assertEqual(codex.error(*self.seat), "Request declined")
        self.assertEqual(len(codex.read_by(*self.seat)), 2)
        for raw, bad in (("", False), ('{"type":"session_meta","payl', False),
                         ("{broken\n", True), ('{"type":"other"}\n', True)):
            self.path(22, "_draft").write_text(raw)
            with harness.strictly():
                (self.assertRaises(ValueError, codex.read_by, *self.seat) if bad
                 else self.assertEqual(len(codex.read_by(*self.seat)), 2))

    def test_saved_rollout_without_a_continuation(self):
        self.rollout(13, "", 10, "Original error")
        self.assertEqual(codex.error(*self.seat), "Original error")
        self.path(17, "_directory").mkdir()
        os.mkfifo(self.path(18, "_pipe"))
        self.assertEqual(codex.error(*self.seat), "Original error")

    def test_unreadable_saved_path_stays_the_history_source(self):
        self.saved.unlink()
        self.saved.mkdir()
        with self.assertRaises(IsADirectoryError):
            codex.error(*self.seat)
        self.rollout(17, "_one", 20, "Request declined")
        self.assertEqual(codex.error(*self.seat), "Request declined")
        with harness.strictly(), self.assertRaises(IsADirectoryError):
            list(codex.user_messages(*self.seat))

    def test_an_empty_day_removed_during_the_scan(self):
        self.rollout(13, "", 10, "Original error")
        empty = self.saved.parent.with_name("17")
        empty.mkdir()
        scan = os.scandir

        def cleanup(path):
            if Path(path) == empty:
                empty.rmdir()
            return scan(path)

        with patch.object(os, "scandir", cleanup):
            self.assertEqual(codex.error(*self.seat), "Original error")

    def test_header_and_turn_survive_archiving_together(self):
        newer = self.rollout(17, "_one", 20, "Request declined")
        original = config.open_regular

        @contextmanager
        def archive(path):
            with original(path) as file:
                yield file
                if path == newer:
                    newer.rename(self.root / newer.name)

        with patch.object(config, "open_regular", archive):
            self.assertEqual(codex.error(*self.seat), "Request declined")
        self.assertEqual(codex.error(*self.seat), "")


class RefusedTurn(Sandbox):
    """A turn without a `turn.completed` counts only its own growth of its thread's rollout."""
    def turn(self, folder, at, done=None, *, thread="t"):
        out = self.root / folder
        out.mkdir(parents=True)
        (out / "model").write_text("astra")
        usage = dict(zip(KEYS, done)) if isinstance(done, tuple) else done
        ended = [{"type": "turn.completed", "usage": usage}] if done else [
            {"type": "error", "message": "flagged"}, {"type": "turn.failed"}]
        (out / "events.jsonl").write_text("".join(
            json.dumps(event) + "\n" for event in [{"type": "thread.started", "thread_id": thread},
                                                    *ended]))
        os.utime(out / "events.jsonl", (at, at))
        return out

    def thread(self, run):
        first, *refused = (self.turn(f"{run}/round-1/executor{name}", *ended) for name, *ended in (
            ("", T, (1000, 400, 100)), ("-retry1", T + 100), ("-retry2", T + 150)))
        # The second retry went silent but kept spending until the box stopped it.
        report = refused[1] / box.PROCESSES
        report.write_text('{"returncode": -15}')
        os.utime(report, (T + 1350,) * 2)
        later = self.turn(f"{run}/round-2/executor", T + 1600, (2600, 900, 260))
        rollout = self.root / ".codex/sessions/2026/12/26/rollout-2026-12-26T12-00-00-t.jsonl"
        rollout.parent.mkdir(parents=True, exist_ok=True)
        rollout.write_text("".join(json.dumps({
            "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(), "type": "event_msg",
            "payload": {"type": "token_count", "info": {"total_token_usage": dict(zip(KEYS, n))}}})
            + "\n" for at, n in ((T, (1000, 400, 100)), (T + 90, (1500, 600, 150)),
                                 (T + 100.02, (1800, 700, 180)), (T + 101, ()),
                                 (T + 900, (2000, 800, 200)), (T + 1500, (2600, 900, 260)))))
        return first, refused, later, rollout

    def test_its_rollout_s_growth_is_its_own_and_nothing_counts_twice(self):
        first, refused, later, rollout = self.thread("run")
        rollout.with_name(rollout.stem + "_a.jsonl").write_text("bad header\n")
        self.assertEqual([codex.turn_usage(out)[2] for out in (first, *refused, later)], [
            {"astra": (600, 0, 400, 100)}, {"astra": (500, 0, 300, 80)},
            {"astra": (100, 0, 100, 20)}, {"astra": (500, 0, 100, 60)}])
        self.assertEqual([codex.tokens(out) for out in (*refused, later)], [880, 220, 660])
        # where the rollout is not on this machine it reports nothing, as before
        rollout.rename(rollout.with_name(rollout.stem + "wo.jsonl"))   # thread two, not t
        codex._rolled.cache_clear()
        self.assertEqual((codex.turn_usage(refused[0]), codex.turn_usage(later)[2]),
                         (None, {"astra": (1100, 0, 500, 160)}))

    def test_ordering_a_mixed_round_leaves_later_rollouts_until_collection(self):
        first, refused, later, rollout = self.thread("acme")
        other = self.turn("acme/round-1/reviewer", T + 1400, (100, 0, 10), thread="other")
        path = other / "events.jsonl"
        self.assertTrue(retention.compress(path, retention.fingerprint(path)))
        away = rollout.rename(rollout.with_suffix(".away"))
        history.start_run("acme")
        history.add_turn_tokens("acme", "executor", [first], harness="codex")
        away.rename(rollout)
        history.add_turn_tokens("acme", "executor", refused, harness="codex")
        self.assertEqual(history.get("acme")["executor_tokens"], 2200)
        self.assertEqual([codex.tokens(out) for out in (*refused, later)], [880, 220, 660])

    def test_one_counted_with_its_thread_s_next_turn_is_not_counted_again(self):
        # Reuse the paths so a later turn's counts from another run cannot stand in for its own.
        first, refused, later, _ = self.thread("acme")
        # A missing completed turn still needs counting even if the refused ones were included.
        for run, before in (("fix-api", 2860), ("missing-first", 1760), ("new", 1760), ("old", 2860)):
            history.start_run(run)
            kept = [later] if run == "missing-first" else [first, later]
            with nullcontext() if run == "new" else patch.object(codex, "_rolled", return_value=None):
                history.add_turn_tokens(run, "executor", kept, harness="codex")
            if run == "old":    # counted before per-model rows
                history._write(lambda db: db.execute("DELETE FROM turn_usage WHERE run_id=?", (run,)))
            self.assertEqual(history.get(run)["executor_tokens"], before)
            history.add_turn_tokens(run, "executor", (first, *refused, later), harness="codex")
            self.assertEqual(history.get(run)["executor_tokens"], 2860)

    def test_plain_report_without_a_thread_uses_the_generic_counter(self):
        out = self.turn("acme/round-1/executor", T)
        tool = '{"type":"tool","arguments":' + "[" * 10000 + "0" + "]" * 10000 + "}\n"
        (out / "events.jsonl").write_text(tool + '{"type":"result","usage":{"total_tokens":37}}\n')
        with patch.object(harness, "last_entry", side_effect=AssertionError("searched for a Codex turn")):
            self.assertEqual(codex.tokens(out), 37)
        self.assertIsNone(codex.turn_usage(out))

    def test_another_threads_late_box_report_cannot_move_an_archived_retry(self):
        other = self.turn("acme/round-1/executor", T, (100, 0, 10), thread="other")
        first = self.turn("acme/round-1/reviewer", T + 100, (1000, 400, 100))
        retry = self.turn("acme/round-1/reviewer-retry1", T + 200, (2600, 900, 260))
        for out, at in ((other, T + 301), (first, T + 101), (retry, T + 201)):
            report = out / box.PROCESSES
            report.write_text("{}")
            os.utime(report, (at, at))
        path = retry / "events.jsonl"
        self.assertTrue(retention.compress(path, retention.fingerprint(path)))
        self.assertEqual([codex.tokens(out) for out in (first, retry)], [1100, 1760])
        self.assertEqual(codex.turn_usage(retry)[2], {"astra": (1100, 0, 500, 160)})

    def test_compression_preserves_growth_across_retries_and_numeric_rounds(self):
        first = self.turn("acme/round-2/executor", T, (1000, 400, 100))
        retry = self.turn("acme/round-2/executor-retry1", T + 1, (2600, 900, 260))
        later = self.turn("acme/round-10/executor", T - 100, (3000, 1000, 300))
        # The first box exit ties the retry's last event, but precedes its box exit.
        for out, at in ((first, T + 1), (retry, T + 2)):
            report = out / box.PROCESSES
            report.write_text("{}")
            os.utime(report, (at, at))
        turns = first, retry, later

        def check():
            self.assertEqual([codex.tokens(out) for out in turns], [1100, 1760, 440])
            self.assertEqual([codex.turn_usage(out)[2] for out in turns], [
                {"astra": (600, 0, 400, 100)}, {"astra": (1100, 0, 500, 160)},
                {"astra": (300, 0, 100, 40)}])

        check()
        for out, at in ((first, T + 500), (retry, T + 400), (later, T + 300)):
            path = out / "events.jsonl"
            self.assertTrue(retention.compress(path, retention.fingerprint(path)))
            os.utime(out / "events.jsonl.gz", (at, at))
            check()
        history.start_run("acme")
        history.add_turn_tokens("acme", "executor", turns, harness="codex")
        self.assertEqual(history.get("acme")["executor_tokens"], 3300)
        self.assertFalse(any((out / "events.jsonl").exists() for out in turns))

    def test_an_archived_predecessor_cannot_reduce_a_plain_only_migration_prefix(self):
        first = self.turn(config.RUNS / "acme/round-1/executor", T, (1000, 400, 100))
        self.turn(config.RUNS / "acme/round-2/executor", T + 200, (2600, 900, 260))
        path = first / "events.jsonl"
        self.assertTrue(retention.compress(path, retention.fingerprint(path)))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("PRAGMA user_version=1")
            db.execute("INSERT INTO runs (run_id, executor_tokens) VALUES ('acme', 2860)")
        self.assertEqual(history.get("acme")["executor_tokens"], 2860)

    def test_cleanup_can_finish_between_reading_the_thread_and_its_completion(self):
        first = self.turn("acme/round-1/executor", T, (1000, 400, 100))
        second = self.turn("acme/round-2/executor", T + 200, (2600, 900, 260))
        path = first / "events.jsonl"
        (first / "events.jsonl.gz").write_bytes(gzip.compress(path.read_bytes()))
        original = open

        def finish(name, *args, **kwargs):
            stream = original(name, *args, **kwargs)
            if name == path and path.exists():
                self.assertTrue(retention.compress(path, retention.fingerprint(path)))
            return stream

        history.start_run("acme")
        history.add_turn_tokens("acme", "executor", [first], harness="codex")
        with patch("builtins.open", finish):
            history.add_turn_tokens("acme", "executor", [second], harness="codex")
        self.assertFalse(path.exists())
        self.assertEqual(history.get("acme")["executor_tokens"], 2860)

    def test_cache_counts_survive_even_without_a_generic_token_total(self):
        out = self.turn("acme/round-1/executor", T, {"cached_input_tokens": 400,
                                                    "cache_write_input_tokens": 20})
        path = out / "events.jsonl"
        expected = codex.turn_usage(out)
        self.assertEqual(expected[2], {"astra": (0, 20, 400, 0)})
        self.assertTrue(retention.compress(path, retention.fingerprint(path)))
        self.assertIsNone(codex.tokens(out))
        self.assertEqual(codex.turn_usage(out), expected)
        history.start_run("acme")
        history.add_turn_tokens("acme", "executor", [out], harness="codex")
        self.assertEqual(history.get("acme")["executor_tokens"], 420)

    def test_plain_file_wins_and_a_broken_archive_contributes_no_prefix(self):
        first = self.turn("acme/round-1/executor", T, (1000, 400, 100))
        second = self.turn("acme/round-2/executor", T + 200, (2600, 900, 260))
        path = first / "events.jsonl"
        archive = first / "events.jsonl.gz"
        archive.write_bytes(gzip.compress((second / "events.jsonl").read_bytes()))
        self.assertEqual(list(codex.token_counts(self.root / "acme", archived=True)), [
            (path, 1100, 1100), (second / "events.jsonl", 2860, 1760)])
        packed = gzip.compress(path.read_bytes() + b'{}\n' * 5000)
        path.unlink()
        archive.write_bytes(packed[:-1])
        self.assertIsNone(codex.tokens(first))
        self.assertIsNone(codex.turn_usage(first))
        self.assertEqual(codex.tokens(second), 2860)
        self.assertEqual(codex.turn_usage(second)[2], {"astra": (1700, 0, 900, 260)})

    def test_reading_one_completed_archived_thread_leaves_other_rollouts_alone(self):
        for run, compress in (("plain", False), ("archived", True)):
            with self.subTest(run=run):
                first, retries, last, rollout = self.thread(run)
                reviews = [p.rename(p.with_name(p.name.replace("executor", "reviewer")))
                           for p in (first, *retries, last)]
                prior = self.turn(f"{run}/round-1/executor", T - 100, (100, 0, 10), thread="other")
                for out, seconds in ((prior, -99), (reviews[0], 1)):
                    report = out / box.PROCESSES
                    report.write_text("{}")
                    os.utime(report, (T + seconds,) * 2)
                if compress:
                    event = prior / "events.jsonl"
                    self.assertTrue(retention.compress(event, retention.fingerprint(event)))
                away = rollout.rename(rollout.with_suffix(".away"))
                history.start_run(run)
                with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
                    self.assertEqual(codex.tokens(prior), 110)
                    self.assertEqual(codex.turn_usage(prior)[2], {"astra": (100, 0, 0, 10)})
                    history.add_turn_tokens(run, "executor", [prior], harness="codex")
                    self.assertEqual(spy.call_args_list, [])
                away.rename(rollout)
                history.add_turn_tokens(run, "reviewer", reviews[:3], harness="codex")
                self.assertEqual(history.get(run)["reviewer_tokens"], 2200)
                self.assertEqual([codex.tokens(p) for p in reviews], [1100, 880, 220, 660])

    def test_archived_turn_counts_earlier_different_role_in_same_thread_only(self):
        first, retries, last, rollout = self.thread("acme")
        reviews = [p.rename(p.with_name(p.name.replace("executor", "reviewer")))
                   for p in (first, *retries, last)]
        prior = self.turn("acme/round-1/executor", T - 100, (100, 0, 10), thread="other")
        followup = self.turn("acme/round-1/reviewer-other", T - 50, (300, 50, 30), thread="other")
        for out, seconds in ((prior, -99), (followup, -49)):
            report = out / box.PROCESSES
            report.write_text("{}")
            os.utime(report, (T + seconds,) * 2)
        event = followup / "events.jsonl"
        self.assertTrue(retention.compress(event, retention.fingerprint(event)))
        away = rollout.rename(rollout.with_suffix(".away"))
        history.start_run("acme")
        with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
            self.assertEqual(codex.tokens(followup), 220)
            self.assertEqual(codex.turn_usage(followup)[2], {"astra": (150, 0, 50, 20)})
            history.add_turn_tokens("acme", "reviewer", [followup], harness="codex")
            self.assertEqual(spy.call_args_list, [])
        self.assertEqual(history.get("acme")["reviewer_tokens"], 220)
        away.rename(rollout)
        self.assertEqual([codex.tokens(p) for p in reviews], [1100, 880, 220, 660])

    def test_truncated_archive_cannot_claim_a_thread_or_query_its_rollouts(self):
        first, retries, last, rollout = self.thread("acme")
        broken = self.turn("acme/round-2/reviewer", T + 1700, (3000, 1000, 300))
        path = broken / "events.jsonl"
        packed = gzip.compress(path.read_bytes() + b"{}\n" * 5000)
        path.unlink()
        (broken / "events.jsonl.gz").write_bytes(packed[:-1])
        away = rollout.rename(rollout.with_suffix(".away"))
        with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
            self.assertIsNone(codex.tokens(broken))
            self.assertIsNone(codex.turn_usage(broken))
            self.assertEqual(spy.call_args_list, [])
        away.rename(rollout)
        self.assertEqual([codex.tokens(p) for p in (first, *retries, last)], [1100, 880, 220, 660])

    def _stamp_reports(self, outs):
        for i, out in enumerate(outs):
            report = out / box.PROCESSES
            if not report.exists():
                report.write_text("{}")
                at = (out / "events.jsonl").stat().st_mtime + 1
                os.utime(report, (at, at))
            (out / "model").write_text("astra" if i in (0, 3) else "sol")

    def test_archived_retries_match_plain_across_mixed_and_archived_threads(self):
        first, retries, last, _ = self.thread("acme")
        outs = [first, *retries, last]
        self._stamp_reports(outs)

        def snapshot():
            codex._rolled.cache_clear()
            return ([(codex.tokens(p), codex.turn_usage(p)) for p in outs],
                    list(codex.later_turns(outs[1])),
                    list(codex.token_counts(first.parent.parent, archived=True)))

        plain = snapshot()
        self.assertEqual([t for t, _ in plain[0]], [1100, 880, 220, 660])
        self.assertEqual(plain[1], [outs[2], last])
        for i in (2, 0, 1, 3):
            stream = outs[i] / "events.jsonl"
            self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
            self.assertEqual(snapshot(), plain)
        # Plain-only recount excludes archived retries and completed turns.
        self.assertEqual(list(codex.token_counts(first.parent.parent)), [])
        # Replay protection holds for archived retries counted after a later turn.
        for run, before in (("fix-api", 2860), ("missing-first", 1760), ("new", 1760), ("old", 2860)):
            history.start_run(run)
            kept = [last] if run == "missing-first" else [first, last]
            with nullcontext() if run == "new" else patch.object(codex, "_rolled", return_value=None):
                history.add_turn_tokens(run, "executor", kept, harness="codex")
            if run == "old":
                history._write(lambda db: db.execute("DELETE FROM turn_usage WHERE run_id=?", (run,)))
            self.assertEqual(history.get(run)["executor_tokens"], before)
            history.add_turn_tokens(run, "executor", outs, harness="codex")
            self.assertEqual(history.get(run)["executor_tokens"], 2860)

    def test_archived_retry_requires_nonempty_regular_report_and_rollout(self):
        cases = ("missing", "empty", "symlink", "dir", "fifo")
        target = self.root / "report-target"
        target.write_text("{}")
        os.utime(target, (T + 1350,) * 2)
        for kind in cases:
            with self.subTest(kind=kind):
                first, retries, last, _ = self.thread(f"run-{kind}")
                retry = retries[1]
                stream = retry / "events.jsonl"
                self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                report = retry / box.PROCESSES
                report.unlink()
                if kind == "empty":
                    report.write_text("")
                    os.utime(report, (T + 1350,) * 2)
                elif kind == "symlink":
                    report.symlink_to(target)
                elif kind == "dir":
                    report.mkdir()
                    os.utime(report, (T + 1350,) * 2)
                elif kind == "fifo":
                    os.mkfifo(report)
                    os.utime(report, (T + 1350,) * 2)
                # Neither archive nor directory timestamps establish exit.
                os.utime(retry / "events.jsonl.gz", (T + 1350,) * 2)
                os.utime(retry, (T + 1350,) * 2)
                codex._rolled.cache_clear()
                with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
                    self.assertIsNone(codex.tokens(retry))
                    self.assertIsNone(codex.turn_usage(retry))
                    self.assertEqual(list(codex.later_turns(retry)), [])
                    self.assertEqual(spy.call_args_list, [])
                self.assertEqual(codex.tokens(last), 880)
                self.assertEqual(list(codex.later_turns(retries[0])), [last])
                self.assertNotIn(stream, [p for p, _, _ in codex.token_counts(first.parent.parent, archived=True)])
        # Valid report without native rollout or with unreadable rollout leaves archived retry unknown.
        first, retries, last, rollout = self.thread("no-rollout")
        self._stamp_reports([first, *retries, last])
        for out in retries:
            stream = out / "events.jsonl"
            self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
        rollout.chmod(0)
        self.addCleanup(lambda: rollout.exists() and rollout.chmod(0o600))
        codex._rolled.cache_clear()
        self.assertEqual([codex.tokens(p) for p in (first, *retries, last)], [1100, None, None, 1760])
        self.assertEqual([codex.turn_usage(p) for p in retries], [None, None])
        self.assertEqual(list(codex.later_turns(retries[1])), [])
        self.assertEqual(list(codex.token_counts(first.parent.parent, archived=True)), [
            (first / "events.jsonl", 1100, 1100), (last / "events.jsonl", 2860, 1760)])
        rollout.chmod(0o600)
        rollout.unlink()
        codex._rolled.cache_clear()
        self.assertEqual([codex.tokens(p) for p in (first, *retries, last)], [1100, None, None, 1760])
        self.assertEqual([codex.turn_usage(p) for p in retries], [None, None])
        self.assertEqual(list(codex.later_turns(retries[0])), [])

    def test_archived_retry_validates_gzip_preserves_plain_and_delays_rollouts(self):
        first, retries, last, rollout = self.thread("acme")
        self._stamp_reports([first, *retries, last])
        # Truncated archived retry with a valid report cannot claim the thread or query rollouts.
        broken = self.turn("acme/round-2/reviewer", T + 1700)
        report = broken / box.PROCESSES
        report.write_text("{}")
        os.utime(report, (T + 1701,) * 2)
        path = broken / "events.jsonl"
        packed = gzip.compress(path.read_bytes() + b"{}\n" * 5000)
        path.unlink()
        (broken / "events.jsonl.gz").write_bytes(packed[:-1])
        # Unrelated archived retry and future archived retry stay untouched during earlier reads.
        other = self.turn("acme/round-1/reviewer", T - 50, thread="other")
        orep = other / box.PROCESSES
        orep.write_text("{}")
        os.utime(orep, (T - 49,) * 2)
        for out in (other, *retries):
            stream = out / "events.jsonl"
            self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
        away = rollout.rename(rollout.with_suffix(".away"))
        codex._rolled.cache_clear()
        with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
            self.assertIsNone(codex.tokens(broken))
            self.assertIsNone(codex.turn_usage(broken))
            self.assertEqual(list(codex.later_turns(broken)), [])
            self.assertEqual(codex.tokens(first), 1100)
            self.assertEqual(codex.turn_usage(first)[2], {"astra": (600, 0, 400, 100)})
            self.assertEqual(list(codex.later_turns(first)), [])
            self.assertEqual(spy.call_args_list, [])
        # Archived completed turn still short-circuits later_turns without querying earlier retries.
        archived_done = self.turn("acme/round-3/executor", T + 1800, (3000, 1000, 300))
        dstream = archived_done / "events.jsonl"
        self.assertTrue(retention.compress(dstream, retention.fingerprint(dstream)))
        with patch.object(codex, "_rolled", wraps=codex._rolled) as spy:
            self.assertEqual(list(codex.later_turns(archived_done)), [])
            self.assertEqual(spy.call_args_list, [])
        # Rollout arrives later; cached misses were never recorded for future archived retries.
        away.rename(rollout)
        self.assertEqual([codex.tokens(p) for p in (*retries, last)], [880, 220, 660])
        # Uncounted archived retry stops later_turns at target instead of poisoning a future retry.
        future = self.turn("acme/round-4/executor", T + 1900)
        entry = json.loads(rollout.read_text().splitlines()[-1])
        entry["timestamp"] = datetime.fromtimestamp(T + 1890, timezone.utc).isoformat()
        entry["payload"]["info"]["total_token_usage"]["input_tokens"] += 840
        with rollout.open("a") as fh:
            fh.write(json.dumps(entry) + "\n")
        codex._rolled.cache_clear()
        away = rollout.rename(rollout.with_suffix(".away"))
        self.assertEqual(list(codex.later_turns(retries[1])), [])
        away.rename(rollout)
        self.assertEqual(codex.tokens(future), 400)
        codex._rolled.cache_clear()
        # Plain file (and dangling symlink) always wins over an archived retry sibling.
        (retries[1] / "events.jsonl").write_text("")
        self.assertIsNone(codex.tokens(retries[1]))
        self.assertIsNone(codex.turn_usage(retries[1]))
        self.assertEqual(list(codex.later_turns(retries[1])), [])
        (retries[1] / "events.jsonl").unlink()
        (retries[1] / "events.jsonl").symlink_to(self.root / "missing-plain")
        self.assertIsNone(codex.tokens(retries[1]))
        self.assertIsNone(codex.turn_usage(retries[1]))
        self.assertEqual(list(codex.later_turns(retries[1])), [])
        # Plain-only token_counts ignores archived retries even when plain turns surround them.
        (retries[1] / "events.jsonl").unlink()
        self.assertEqual(list(codex.token_counts(first.parent.parent)), [
            (first / "events.jsonl", 1100, 1100), (last / "events.jsonl", 2860, 1760),
            (future / "events.jsonl", 3700, 840)])

    def _usage_rows(self, run_id):
        rows = []
        history._write(lambda db: rows.extend(db.execute(
            "SELECT turn, model, input, cache_write, cache_read, output "
            "FROM turn_usage WHERE run_id=?", (run_id,))))
        return rows

    def test_recorded_retry_keeps_its_share_without_an_archived_exit_report(self):
        first, (a, b), last, rollout = self.thread("acme")
        outs = [first, a, b, last]
        self._stamp_reports(outs)
        (a / box.PROCESSES).unlink()
        receipt = a / "harness"
        receipt.write_text("codex")
        os.utime(receipt, (T + 30,) * 2)

        def add(run, paths):
            history.add_turn_tokens(run, "executor", paths, harness="codex")
            return history.get(run)["executor_tokens"]

        for run in ("mixed", "present", "missing"):
            history.start_run(run)
            self.assertEqual(add(run, [first, a]), 1980)
        for run, pack in (("mixed", [a]), ("present", [first, b, last]), ("missing", [])):
            with self.subTest(run=run):
                for out in pack:
                    stream = out / "events.jsonl"
                    self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                if run == "missing":
                    rollout.rename(rollout.with_suffix(".away"))
                self.assertEqual(add(run, outs), 2860)
                rows = self._usage_rows(run)
                self.assertEqual(tuple(map(sum, zip(*(r[2:] for r in rows)))), (1700, 0, 900, 260))
                self.assertEqual({r[0]: r[2:] for r in rows}[str(a.resolve())], (500, 0, 300, 80))
                self.assertEqual(add(run, outs), 2860)
                self.assertEqual(self._usage_rows(run), rows)

        history.start_run("fresh")
        with patch.object(codex, "_rolled", side_effect=AssertionError("no exit time")):
            self.assertIsNone(add("fresh", [a]))
        self.assertEqual(add("fresh", outs), 2860)
        self.assertNotIn(str(a.resolve()), {r[0] for r in self._usage_rows("fresh")})

    def test_recorded_retries_keep_their_share_when_rollout_disappears(self):
        cases = (
            ("first-only", (0,), 1100, (1100, 0, 500, 160), {"astra": 2860}),
            ("first-retry", (0, 1), 1980, (600, 0, 200, 80), {"astra": 1980, "sol": 880}),
            ("second-retry", (0, 2), 1320, (1000, 0, 400, 140), {"astra": 2640, "sol": 220}),
            ("both-retries", (0, 1, 2), 2200, (500, 0, 100, 60), {"astra": 1760, "sol": 1100}),
        )
        for archive in (False, True):
            for label, prior, before, last_counts, by_model in cases:
                with self.subTest(archive=archive, case=label):
                    run_id = f"run-{int(archive)}-{label}"
                    first, retries, last, rollout = self.thread(run_id)
                    outs = [first, *retries, last]
                    self._stamp_reports(outs)

                    def remember(paths):
                        codex._rolled.cache_clear()
                        history.add_turn_tokens(run_id, "executor", paths, harness="codex")
                        return history.get(run_id)["executor_tokens"]

                    history.start_run(run_id)
                    self.assertEqual(remember([outs[i] for i in prior]), before)
                    if archive:
                        for out in outs:
                            stream = out / "events.jsonl"
                            self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                    away = rollout.rename(rollout.with_suffix(".away"))
                    try:
                        codex._rolled.cache_clear()
                        # Standalone file readers never consult live history.
                        self.assertEqual(codex.tokens(last), 1760)
                        self.assertEqual(codex.turn_usage(last)[2], {"astra": (1100, 0, 500, 160)})
                        self.assertEqual(remember(outs), 2860)
                        self.assertEqual(remember(outs), 2860)
                        rows = self._usage_rows(run_id)
                        self.assertEqual({r[0]: r[2:] for r in rows}[str(last.resolve())], last_counts)
                        totals = {}
                        for _, model, *counts in rows:
                            totals[model] = totals.get(model, 0) + sum(counts)
                        self.assertEqual(totals, by_model)
                        self.assertEqual(tuple(map(sum, zip(*(r[2:] for r in rows)))),
                                         (1700, 0, 900, 260))
                    finally:
                        away.rename(rollout)
                    self.assertEqual(remember(outs), 2860)
                    self.assertEqual(self._usage_rows(run_id), rows)

    def test_missing_rollout_replay_isolates_threads_runs_and_later_baselines(self):
        first, retries, last, rollout = self.thread("acme")
        after = self.turn("acme/round-3/executor", T + 1800, (3000, 1000, 300))
        outs = [first, *retries, last, after]
        self._stamp_reports(outs[:4])
        rep = after / box.PROCESSES
        rep.write_text("{}")
        os.utime(rep, (T + 1801,) * 2)
        # Independent thread in the same run, with its own baseline, retry, completion and rollout.
        other_first = self.turn("acme/round-1/reviewer", T + 10, (1000, 400, 100), thread="other")
        other_retry = self.turn("acme/round-1/reviewer-retry1", T + 110, thread="other")
        other_last = self.turn("acme/round-2/reviewer", T + 1610, (2600, 900, 260), thread="other")
        other_outs = [other_first, other_retry, other_last]
        for i, out in enumerate(other_outs):
            r = out / box.PROCESSES
            r.write_text("{}")
            at = (out / "events.jsonl").stat().st_mtime + 1
            os.utime(r, (at, at))
            (out / "model").write_text("sol" if i == 1 else "astra")
        other_rollout = rollout.with_name(rollout.name.replace("-t.", "-other."))
        other_rollout.write_text(rollout.read_text())
        history.start_run("acme")
        history.start_run("other-run")
        history.start_run("both-missing")
        codex._rolled.cache_clear()
        history.add_turn_tokens("acme", "executor", outs[:3], harness="codex")
        history.add_turn_tokens("acme", "reviewer", other_outs[:2], harness="codex")
        history.add_turn_tokens("other-run", "executor", [first], harness="codex")
        history.add_turn_tokens("both-missing", "executor", outs[:3], harness="codex")
        history.add_turn_tokens("both-missing", "reviewer", [other_first], harness="codex")
        self.assertEqual(history.get("acme")["executor_tokens"], 2200)
        self.assertEqual(history.get("acme")["reviewer_tokens"], 1980)
        # Remove only thread "t"'s rollout: "other" still uses its rollout without double subtraction.
        away = rollout.rename(rollout.with_suffix(".away"))
        try:
            codex._rolled.cache_clear()
            history.add_turn_tokens("acme", "executor", outs, harness="codex")
            history.add_turn_tokens("acme", "reviewer", other_outs, harness="codex")
            history.add_turn_tokens("other-run", "executor", outs[:4], harness="codex")
            # With both rollouts missing, thread "t"'s recorded retries still never reduce "other".
            other_away = other_rollout.rename(other_rollout.with_suffix(".away"))
            try:
                codex._rolled.cache_clear()
                history.add_turn_tokens("both-missing", "reviewer", other_outs, harness="codex")
            finally:
                other_away.rename(other_rollout)
        finally:
            away.rename(rollout)
        # Retries before `last` reduce `last` once and never reduce `after` (which sees `last`).
        self.assertEqual(history.get("acme")["executor_tokens"], 3300)
        # Independent thread keeps its exact total (not reduced by thread "t"'s retries, nor twice).
        self.assertEqual(history.get("acme")["reviewer_tokens"], 2860)
        self.assertEqual(history.get("both-missing")["reviewer_tokens"], 2860)
        # Independent run reusing the same paths is never reduced by "acme"'s recorded retries.
        self.assertEqual(history.get("other-run")["executor_tokens"], 2860)
        by_turn = {r[0]: (r[1], r[2:]) for r in self._usage_rows("acme")}
        self.assertEqual(by_turn[str(last.resolve())], ("astra", (500, 0, 100, 60)))
        self.assertEqual(by_turn[str(after.resolve())], ("astra", (300, 0, 100, 40)))
        self.assertEqual(by_turn[str(other_last.resolve())], ("astra", (600, 0, 200, 80)))
        other_rows = self._usage_rows("other-run")
        self.assertEqual({r[1] for r in other_rows}, {"astra"})
        self.assertEqual({r[0]: r[2:] for r in other_rows}[str(last.resolve())], (1100, 0, 500, 160))

    def test_rollout_loss_and_restoration_stay_fresh_without_cache_clear(self):
        def with_retry3(roll):
            lines = roll.read_text().splitlines()
            entry = json.loads(lines[-2])
            entry["timestamp"] = datetime.fromtimestamp(T + 1390, timezone.utc).isoformat()
            entry["payload"]["info"]["total_token_usage"]["input_tokens"] += 300
            lines.insert(-1, json.dumps(entry))
            return "\n".join(lines) + "\n"

        def add(run_id, paths):
            history.add_turn_tokens(run_id, "executor", paths, harness="codex")
            return history.get(run_id)["executor_tokens"]

        # 1. Rollout disappearance invalidates cached hits, and restoration invalidates misses.
        first, (a, b), last, roll = self.thread("fresh-loss")
        c = self.turn("fresh-loss/round-1/executor-retry3", T + 1400)
        self._stamp_reports([first, a, b, last])
        self._stamp_reports([c])
        roll.write_text(with_retry3(roll))
        outs = [first, a, b, c, last]
        for run_id in ("fresh-loss", "restart-restore", "other-run"):
            history.start_run(run_id)
        self.assertEqual(add("fresh-loss", [first, b]), 1320)
        self.assertEqual(add("fresh-loss", [a]), 2200)
        self.assertEqual(add("restart-restore", [first, a]), 1980)
        off = roll.rename(roll.with_suffix(".off"))
        try:
            self.assertEqual(add("fresh-loss", [last]), 2860)
            self.assertEqual(add("restart-restore", [b]), 1980)
            codex._rolled.cache_clear()
            self.assertEqual(add("restart-restore", [b]), 1980)
        finally:
            off.rename(roll)
        self.assertEqual(add("restart-restore", outs), 2860)
        self.assertEqual(add("other-run", [first, a]), 1980)
        # 2. Completion excess covering retry 3 never skips unabsorbed retry 1 on replay.
        first, (a, b), last, roll = self.thread("unabsorbed")
        self._stamp_reports([first, a, b, last])
        c = self.turn("unabsorbed/round-1/executor-retry3", T + 1400)
        self._stamp_reports([c])
        roll.write_text(with_retry3(roll))
        history.start_run("unabsorbed")
        self.assertEqual(add("unabsorbed", [first, b]), 1320)
        # Hide retry 3 temporarily while b is visible so last absorbs only retry 3's 300.
        hidden = c.rename(self.root / "hidden-c")
        self.assertEqual(add("unabsorbed", [last]), 1980)
        hidden.rename(c)
        self.assertEqual(add("unabsorbed", [first, a, b, c, last]), 2860)
        self.assertEqual(add("unabsorbed", [a, c]), 2860)

    def test_mid_call_rollout_arrival_keeps_one_view_and_later_reads_see_it(self):
        def add(run_id, paths):
            history.add_turn_tokens(run_id, "executor", paths, harness="codex")
            return history.get(run_id)["executor_tokens"]

        def row_total(run_id):
            return sum(sum(row[2:]) for row in self._usage_rows(run_id))

        for archive in (False, True):
            for counted, mode in ((True, "scan"), (True, "fallback"), (False, "scan")):
                with self.subTest(archive=archive, counted=counted, mode=mode):
                    run_id = f"arr-{int(archive)}-{int(counted)}-{mode}"
                    fresh_id = f"fresh-{run_id}"
                    first, (a, b), last, roll = self.thread(run_id)
                    outs = [first, a, b, last]
                    self._stamp_reports(outs)
                    history.start_run(run_id)
                    history.start_run(fresh_id)
                    add(run_id, [first, b if counted else a])
                    if archive:
                        for out in outs:
                            stream = out / "events.jsonl"
                            self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                    off = roll.rename(roll.with_suffix(".off"))
                    try:
                        if counted:
                            add(run_id, [last])
                        scan, scans = glob.iglob, []

                        def restore_on_scan(*args, **kw):
                            yield from scan(*args, **kw)
                            scans.append(args[0])
                            if len(scans) == 1 and off.exists():
                                off.rename(roll)

                        if mode == "scan":
                            with patch.object(glob, "iglob", restore_on_scan):
                                total = add(run_id, outs)
                            self.assertEqual(len(scans), 1)
                        else:
                            real_replay = codex.replay_turn_usage

                            def restore_before_fallback(out, recorded):
                                result = real_replay(out, recorded)
                                if out == a and result is None and off.exists():
                                    off.rename(roll)
                                return result

                            with patch.object(codex, "replay_turn_usage", side_effect=restore_before_fallback):
                                total = add(run_id, outs)
                        self.assertFalse(off.exists())
                        self.assertEqual((total, row_total(run_id)), (2860, 2860))
                        # Standalone reads and later calls notice the arrived rollout without cache_clear.
                        self.assertEqual(codex.tokens(a), 880)
                        self.assertEqual(codex.turn_usage(a)[2], {"sol": (500, 0, 300, 80)})
                        self.assertEqual(list(codex.later_turns(a)), [b, last])
                        self.assertEqual((add(run_id, outs), row_total(run_id)), (2860, 2860))
                        self.assertEqual(add(fresh_id, [first, a]), 1980)
                    finally:
                        if off.exists():
                            off.rename(roll)
        # Other harnesses default to a no-op scope, and exceptions clear the Codex scope.
        with harness.load("claude").token_replay(), harness.load(None).token_replay():
            pass
        with self.assertRaises(RuntimeError):
            with codex.token_replay():
                raise RuntimeError("boom")
        self.assertIsNone(codex._REPLAY_ROLLOUTS.get())

    def test_mid_call_rollout_loss_permissions_and_thread_isolation(self):
        def add(run_id, paths, role="executor"):
            history.add_turn_tokens(run_id, role, paths, harness="codex")
            return history.get(run_id)[f"{role}_tokens"]

        def row_total(run_id):
            return sum(sum(row[2:]) for row in self._usage_rows(run_id))

        # 1. Rollout disappearing after the first lookup still gives one consistent hit in-call.
        for archive in (False, True):
            with self.subTest(loss_archive=archive):
                run_id = f"loss-{int(archive)}"
                first, (a, b), last, roll = self.thread(run_id)
                outs = [first, a, b, last]
                self._stamp_reports(outs)
                history.start_run(run_id)
                add(run_id, [first, a])
                if archive:
                    for out in outs:
                        stream = out / "events.jsonl"
                        self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                off = roll.with_suffix(".off")
                scan, scans = glob.iglob, []

                def hide_after_first(*args, **kw):
                    yield from scan(*args, **kw)
                    scans.append(args[0])
                    if len(scans) == 1 and roll.exists():
                        roll.rename(off)

                try:
                    with patch.object(glob, "iglob", hide_after_first):
                        self.assertEqual((add(run_id, outs), row_total(run_id)), (2860, 2860))
                    self.assertEqual(len(scans), 1)
                    self.assertIsNone(codex.tokens(a))
                    self.assertIsNone(codex.turn_usage(a))
                finally:
                    if off.exists():
                        off.rename(roll)
        # 2. Unreadable rollout becoming readable mid-call stays a miss until the call ends.
        first, (a, b), last, roll = self.thread("perm")
        outs = [first, a, b, last]
        self._stamp_reports(outs)
        history.start_run("perm")
        add("perm", [first, b])
        roll.chmod(0)
        self.addCleanup(lambda: roll.exists() and roll.chmod(0o600))
        add("perm", [last])
        scan, scans = glob.iglob, []

        def restore_perm(*args, **kw):
            try:
                yield from scan(*args, **kw)
            finally:
                scans.append(args[0])
                if len(scans) == 1:
                    roll.chmod(0o600)

        with patch.object(glob, "iglob", restore_perm):
            self.assertEqual((add("perm", outs), row_total("perm")), (2860, 2860))
        self.assertEqual(len(scans), 1)
        self.assertEqual(codex.tokens(a), 880)
        self.assertEqual((add("perm", outs), row_total("perm")), (2860, 2860))
        # 2b. Unreadable continuation header under strictly() still caches the miss in-call.
        for archive in (False, True):
            with self.subTest(strict_continuation_archive=archive):
                run_id = f"strict-cont-{int(archive)}"
                first, (a, b), last, roll = self.thread(run_id)
                outs = [first, a, b, last]
                self._stamp_reports(outs)
                roll = roll.rename(roll.with_name(roll.stem + "_a.jsonl"))
                meta = {"type": "session_meta", "payload": {"id": "t", "cwd": str(self.root)}}
                roll.write_text(json.dumps(meta) + "\n" + roll.read_text())
                if archive:
                    for out in outs:
                        stream = out / "events.jsonl"
                        self.assertTrue(retention.compress(stream, retention.fingerprint(stream)))
                history.start_run(run_id)
                add(run_id, [first, b])
                away = roll.rename(roll.with_suffix(".away"))
                try:
                    add(run_id, [last])
                    roll.touch(mode=0)
                    original = Path.open

                    def replace_on_denied(path, *args, **kw):
                        try:
                            return original(path, *args, **kw)
                        except PermissionError:
                            if path == roll and away.exists():
                                away.replace(roll)
                            raise

                    with harness.strictly(), patch.object(Path, "open", replace_on_denied):
                        self.assertEqual((add(run_id, outs), row_total(run_id)), (2860, 2860))
                    self.assertFalse(away.exists())
                    self.assertEqual(codex.tokens(a), 880)
                    self.assertEqual((add(run_id, outs), row_total(run_id)), (2860, 2860))
                finally:
                    if away.exists():
                        away.unlink()
                    if roll.exists():
                        roll.chmod(0o600)
                        roll.unlink()
        # 3. Unrelated threads are never scanned eagerly and another thread sees its own lookup.
        first, (a, b), last, roll = self.thread("iso")
        outs = [first, a, b, last]
        self._stamp_reports(outs)
        o_first = self.turn("iso/round-1/reviewer", T + 10, (1000, 400, 100), thread="other")
        o_retry = self.turn("iso/round-1/reviewer-retry1", T + 110, thread="other")
        o_last = self.turn("iso/round-2/reviewer", T + 1610, (2600, 900, 260), thread="other")
        other_outs = [o_first, o_retry, o_last]
        self._stamp_reports(other_outs)
        o_roll = roll.with_name(roll.name.replace("-t.", "-other."))
        o_roll.write_text(roll.read_text())
        history.start_run("iso")
        history.start_run("both")
        off, o_off = roll.rename(roll.with_suffix(".off")), o_roll.rename(o_roll.with_suffix(".off"))
        try:
            scan, patterns = glob.iglob, []

            def spy_scan(*args, **kw):
                patterns.append(args[0])
                yield from scan(*args, **kw)

            with patch.object(glob, "iglob", spy_scan):
                self.assertEqual(add("iso", outs), 2860)
            self.assertEqual(len(patterns), 1)
            self.assertFalse(any("other" in p for p in patterns))

            def restore_both(*args, **kw):
                yield from scan(*args, **kw)
                if off.exists():
                    off.rename(roll)
                if o_off.exists():
                    o_off.rename(o_roll)

            with patch.object(glob, "iglob", restore_both):
                self.assertEqual(add("both", [*outs, *other_outs]), 5720)
            turns = {row[0] for row in self._usage_rows("both")}
            self.assertNotIn(str(a.resolve()), turns)
            self.assertIn(str(o_retry.resolve()), turns)
        finally:
            if off.exists():
                off.rename(roll)
            if o_off.exists():
                o_off.rename(o_roll)


if __name__ == "__main__":
    unittest.main()

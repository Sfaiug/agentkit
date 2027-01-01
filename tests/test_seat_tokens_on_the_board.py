"""Offline seat spending: invented harness records, a temporary HOME, no model calls."""

from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, parsed, scoreboard, seat_tokens, waiter
from agentkit.harness import antigravity, claude, muse
import test_key_an_agy_seats_usage_is_kept as agy
from test_key_an_agy_seats_turn_is_kept import EXECUTORS, ended

NOW, WEEK = 1_800_000_000, 7 * 86400


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def message(key, tokens, at=NOW - 1):
    return {"type": "assistant", "timestamp": stamp(at),
            "message": {"id": key, "usage": {"input_tokens": tokens}}}


def total(tokens, at=NOW - 1):
    return {"timestamp": stamp(at), "type": "event_msg", "payload": {"type": "token_count",
            "info": {"total_token_usage": {"total_tokens": tokens},
                     "last_token_usage": {"total_tokens": 999999}}}}


def muse_usage(key, tokens, family="provider"):
    return {"id": key, "recorded_at": (NOW - 1) * 1_000_000, "payload": {"kind": "run",
            "event": {"kind": "goal_usage_attribution", "record": {"usage_family": family,
            "quantity": {"input_tokens": tokens, "output_tokens": 0, "reported": True}}}}}


class SeatTokens(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix=".ak-test-seat-tokens-", dir=REPO)))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "XDG_DATA_HOME": str(self.root / "data"), "NO_COLOR": "1"}))
        self.stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        self.stack.enter_context(patch.object(config, "REPO", self.root / "toolkit"))
        self.stack.enter_context(patch.object(scoreboard, "_git", return_value=None))
        cfg = {"providers": {"p": {}}, "models": {name: {
            "harness": name, "model": "fixture", "effort": "high", "provider": "p"}
            for name in ("claude", "codex", "muse", "echo", "antigravity")}}
        self.stack.enter_context(patch.object(config, "load", return_value=cfg))

    def write(self, path, *events):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as output:
            output.writelines(json.dumps(event) + "\n" for event in events)
        return path

    def seat(self, name, adapter, **fields):
        record = {"orchestrator": adapter, "conversation": name, "cwd": str(self.root / "acme"),
                  "repo": str(self.root / "acme"), **fields}
        config.session_path(name).parent.mkdir(parents=True, exist_ok=True)
        config.session_path(name).write_text(json.dumps(record))
        return record

    def fixtures(self):
        seat = self.seat("larch", "claude", repo=str(config.REPO), account="second")
        own = message("m1", 10)
        own["message"]["usage"].update(output_tokens=20, cache_creation_input_tokens=30,
                                        cache_read_input_tokens=40)
        self.main = self.write(claude.transcript_path(seat, "larch"),
                               message("ancient", 9, NOW - 3 * WEEK),
                               message("old", 10, NOW - WEEK - 1), own, own)
        self.child = self.write(self.main.with_suffix("") / "subagents/agent-child.jsonl",
                                message("child", 20), {"type": "result", "usage": {"input_tokens": 999}})
        self.workflow = self.write(self.main.with_suffix("") / "subagents/workflows/wf_fixture/agent-wf.jsonl",
                                   message("workflow", 5))
        store = self.root / ".codex/agentkit-seats/fixture/sessions/2026/10/21"
        self.rollout = self.write(store / "rollout-seat.jsonl", total(100, NOW - WEEK - 1), total(160))
        self.write(store / "rollout-child.jsonl", total(40), total(40))
        self.seat("birch", "codex", codex_launch="1" * 32)
        (config.STATE / ("codex-launch-" + "1" * 32 + ".json")).write_text(json.dumps({
            "launch": "1" * 32, "remote": "fixture", "event": {"transcript_path": str(self.rollout)}}))
        self.seat("cedar", "muse", muse_launch="2" * 32)
        (config.STATE / ("muse-launch-" + "2" * 32)).mkdir()
        (config.STATE / ("muse-launch-" + "2" * 32) / "session").write_text("cedar")
        store = self.root / "data/muse/sessions/2026/10/21"
        def metadata(session):
            return {"stream": {"kind": "session", "id": session}, "payload": {"kind": "metadata",
                    "record": {"model_id": "fixture", "provider_id": "p"}}}
        retained = {"retained_frame": "x", "frame_schema_version": 1, "children": []}
        self.muse = self.write(store / "cedar/session.jsonl", retained, metadata("cedar"), muse_usage("u1", 70),
                               muse_usage("u2", 30), muse_usage("tool", 999, "tool"))
        self.muse_child = self.write(store / "cedar/subagent/child/session.jsonl", retained, metadata("child"))
        self.write(store / "unrelated/session.jsonl", metadata("unrelated"), muse_usage("other", 999))
        for name, merged in (("merged", True), ("failed", False)):
            history.start_run(name, repo="acme", started_at=NOW - 10)
            history.finish_run(name, final_state="pass" if merged else "fail", finished_at=NOW - 1,
                               changed_lines=1 if merged else None, rounds_used=1)
            history.update_run(name, executor_tokens=80, reviewer_tokens=20)

    def test_backfill_counts_each_message_child_and_cumulative_delta_in_its_week(self):
        self.fixtures()
        board = scoreboard.compute(NOW)
        self.assertEqual(board["tokens"], [
            {"total_tokens": 525, "seat_tokens": 325, "not_counted": []},
            {"total_tokens": 110, "seat_tokens": 110, "not_counted": []}])
        self.assertEqual(board["ak"][0]["token_share"], 125 / 525)
        self.assertEqual((board["ak"][0]["first_round"], board["ak"][0]["unmerged"]), (None, None))
        self.assertEqual(board["sunk"][0], {"share": 100 / 525, "tokens": 100})
        self.assertEqual(scoreboard.compute(NOW - 2 * WEEK)["tokens"][0]["seat_tokens"], 9)
        self.write(self.main, message("seven", 7, NOW - WEEK), message("fourteen", 11, NOW - 2 * WEEK))
        self.assertEqual([cell["total_tokens"] for cell in scoreboard.compute(NOW)["tokens"]], [532, 121])

    def test_history_free_while_locating_transcripts(self):
        self.fixtures()
        seat = self.seat("larch", "claude", conversation="current", repo=str(config.REPO),
                         left=[{"harness": "claude", "conversation": "larch", "account": "second"}])
        self.write(claude.transcript_path(seat, "current"))
        locate, parse = claude.seat_token_sources, claude.seat_token_usage
        located, parsed = [], []

        def sources(record, conversation=None):
            try:
                with waiter.writing(history.path(), wait=False):
                    located.append(conversation or record["conversation"])
                    paths = locate(record, conversation)
            except BlockingIOError:
                self.fail("history locked during transcript discovery")
            yield from paths

        def usage(entry, cursor):
            with self.assertRaises(BlockingIOError), waiter.writing(history.path(), wait=False):
                pass
            parsed.append(entry)
            return parse(entry, cursor)

        with (patch.object(claude, "seat_token_sources", sources),
              patch.object(claude, "seat_token_usage", usage)):
            self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 325)
            parsed.clear()
            new = message("late", 50)
            self.write(self.main, new)
            for _ in range(2):
                self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 375)
                with closing(history._connect(readonly=True)) as db:
                    rows = db.execute("SELECT tokens, account FROM seat_usage WHERE event = 'claude:late'")
                    self.assertEqual(rows.fetchall(), [(50, "second")])
                    cursor, = db.execute("SELECT cursor FROM seat_sources WHERE path = ?",
                                         (str(self.main),)).fetchone()
                    self.assertEqual(json.loads(cursor)["offset"], self.main.stat().st_size)
        self.assertEqual(located, ["larch", "current"] * 3)
        self.assertEqual(parsed, [new])

    def test_only_appended_complete_lines_are_read_and_replacements_do_not_recount(self):
        self.fixtures()
        # A tick from before Muse seats were read by their session logs alone registered a
        # child's log too, which every tick after reads on.
        with patch.object(muse, "seat_token_sources", return_value=[self.muse, self.muse_child]):
            scoreboard.compute(NOW)
        with patch.object(claude, "seat_token_usage", wraps=claude.seat_token_usage) as parsed:
            scoreboard.compute(NOW)
            parsed.assert_not_called()
            self.write(self.main, message("new", 50), message("m1", 100))
            self.write(self.workflow, message("new-workflow", 5))
            self.write(self.rollout, total(220))
            self.write(self.muse_child, muse_usage("u3", 10))
            self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 450)
            self.assertEqual(parsed.call_count, 3)
        line = json.dumps(message("partial", 7)) + "\n"
        with self.main.open("a") as output:
            output.write(line[:40])
        self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 450)
        self.seat("larch", "claude", account="second")
        with self.main.open("a") as output:
            output.write(line[40:])
        replacement = self.main.with_suffix(".tmp")
        replacement.write_bytes(self.main.read_bytes())
        replacement.replace(self.main)
        config.session_path("larch").rename(config.session_path("renamed"))
        self.rollout.rename(self.rollout.parent.parent / self.rollout.name)
        self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 457)
        self.assertEqual(scoreboard.compute(NOW)["ak"][0]["token_share"], 180 / 657)
        for path in config.STATE.glob("session-*.json"):
            path.unlink()
        self.assertEqual(scoreboard.compute(NOW)["tokens"][0]["seat_tokens"], 457)

    def store(self):
        # Age only stores. A seat can join in the same clock tick as the last directory read.
        self.stack.enter_context(patch.object(antigravity, "parsed", wraps=parsed, FRESH=0))
        self.read_store = self.stack.enter_context(patch.object(
            antigravity, "seat_token_entries", wraps=antigravity.seat_token_entries))
        self.seat("pine", "antigravity", id_source=antigravity.SOURCE)
        path = antigravity.store("pine")
        agy.write(path, agy.call("first", 7, 10, 0, 0, 1, 2))
        return path

    def collect(self, *tokens):
        rows, missing = seat_tokens.read(0, NOW)
        self.assertEqual(missing, [])
        self.assertEqual(sorted(row[2] for row in rows), sorted(tokens))

    def test_an_unchanged_unregistered_store_does_not_repeat_the_whole_read(self):
        path = self.store()
        with closing(sqlite3.connect(path)) as db:
            db.execute(EXECUTORS)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("SELECT * FROM steps").fetchall()  # keep the WAL open across writers
            before = parsed._stamp(path.stat())
            self.collect(10)
            self.read_store.reset_mock()
            config.session_path("pine").unlink()
            self.collect(10)
            self.read_store.assert_not_called()
            agy.write(path, agy.call("first", 7, 99, 0, 0, 1),
                      agy.call("late", 7, 20, 0, 0, 3, 5) + agy.nested(12, b"answer"))
            with db:
                db.execute("INSERT INTO executor_metadata VALUES (0, ?)", (ended("answer", 4),))
            self.assertEqual(parsed._stamp(path.stat()), before)
            self.assertGreater(Path(f"{path}-wal").stat().st_size, 0)
            self.collect(10, 20)
            self.read_store.assert_called_once_with(str(path))
        self.collect(10, 20)
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT event, seconds FROM seat_turns").fetchall(),
                             [("antigravity:answer", 2)])
        history._write(lambda db: db.execute("DELETE FROM seat_turns"))
        self.collect(10, 20)
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT event FROM seat_turns").fetchall(),
                             [("antigravity:answer",)])

    def test_a_stamp_requires_the_calls_in_this_history(self):
        path = self.store()
        agy.write(path, agy.call("second", 7, 20, 0, 0, 2))
        self.collect(10, 20)
        config.session_path("pine").unlink()
        history._write(lambda db: db.execute("DELETE FROM seat_usage WHERE tokens = 10"))
        self.collect(10, 20)
        agy.write(path, agy.call("third", 7, 30, 0, 0, 3))
        write = history._write

        def rollback(collect):
            def fail(db):
                collect(db)
                raise sqlite3.OperationalError("cannot commit")
            return write(fail)

        with patch.object(history, "_write", rollback):
            self.assertEqual(seat_tokens.read(0, NOW), ([], ["seat usage unreadable"]))
        self.collect(10, 20, 30)

    def test_only_a_quiet_mature_store_with_a_valid_cursor_can_skip(self):
        path = self.store()
        self.collect(10)
        config.session_path("pine").unlink()
        self.read_store.reset_mock()
        with (patch("time.time_ns", return_value=path.stat().st_ctime_ns),
              patch.object(antigravity.parsed, "FRESH", 1)):
            self.collect(10)
        self.collect(10)
        self.collect(10)
        self.assertEqual(self.read_store.call_count, 2)
        journal = Path(f"{path}-journal")
        journal.write_bytes(b"unfinished")
        self.collect(10)
        journal.unlink(missing_ok=True)
        self.assertEqual(self.read_store.call_count, 3)
        self.collect(10)
        history._write(lambda db: db.execute("UPDATE seat_sources SET cursor = 'bad'"))
        self.collect(10)
        self.assertEqual(self.read_store.call_count, 5)

    def test_a_replacement_and_a_change_during_a_whole_read_are_collected(self):
        path = self.store()
        self.collect(10)
        config.session_path("pine").unlink()
        replacement = path.with_suffix(".new")
        agy.write(replacement, agy.call("other", 7, 20, 0, 0, 2))
        replacement.replace(path)
        entries = antigravity.seat_token_entries

        def growing(source):
            batch = entries(source)
            agy.write(path, agy.call("late", 7, 30, 0, 0, 3))
            os.utime(path, (NOW, NOW))
            return batch

        with patch.object(antigravity, "seat_token_entries", growing):
            self.collect(10, 20)
        self.collect(10, 20, 30)

    def test_a_registered_store_is_read_even_when_unchanged(self):
        path = self.store()
        self.collect(10)
        config.session_path("pine").unlink()
        self.collect(10)
        self.read_store.reset_mock()
        self.seat("elm", "antigravity", conversation="pine", id_source=antigravity.SOURCE)
        self.collect(10)
        self.read_store.assert_called_once_with(str(path))
        self.read_store.reset_mock()
        self.seat("elm", "claude", conversation=None,
                  left=[{"harness": "antigravity", "conversation": "pine"}])
        self.collect(10)
        self.read_store.assert_called_once_with(str(path))

    def test_harness_without_a_reader_and_missing_records_are_named(self):
        self.seat("ash", "echo")
        self.seat("elm", "claude")
        self.seat("new", "codex", conversation=None)
        self.seat("fir", "codex")
        store = self.root / ".codex/sessions"
        self.write(store / "rollout-fir.jsonl",
                   {"type": "session_meta", "payload": {"id": "fir", "source": "vscode"}}, total(100))
        self.write(store / "rollout-child.jsonl", {"type": "session_meta", "payload": {
            "id": "child", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "fir", "depth": 1}}}}},
            total(25))
        self.write(self.root / ".codex/sessions/rollout-other.jsonl",
                   {"type": "session_meta", "payload": {"id": "other", "source": {}}}, total(999))
        board = scoreboard.compute(NOW)
        self.assertEqual(board["tokens"][0]["total_tokens"], 125)
        self.assertEqual(board["tokens"][0]["not_counted"], ["ash (echo)", "elm (claude)"])
        with patch.object(scoreboard.terminal, "content_width", return_value=180):
            text = " ".join(" ".join(scoreboard.render(board)).split())
        self.assertIn("not counted: ash (echo), elm (claude)", text)


if __name__ == "__main__":
    unittest.main()

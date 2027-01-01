"""A forked Codex session counts its own requests, never its parent's running total.

Codex 0.178 writes a session continued from another as its own rollout file whose first
`token_count` carries the parent's `total_token_usage` beside the request's `last_token_usage`.
The first step read of a rollout counts `last_token_usage` when it is strictly below the total
and gives counts by kind, then grows from `total_token_usage`; and `history._connect` drops
already-filed Codex `seat_usage` rows over 2,000,000 tokens once.
"""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, history, seat_tokens
from agentkit.harness import codex

PARENT = "019a5f32-8d5c-7e21-9f30-4cab7d2e5f01"
CHILD = "019a5f32-9e6d-7f32-a041-5dbc8e3f6a02"
LAUNCH, REMOTE = "7" * 32, "8" * 32
T0 = 1_793_955_600      # 2026-11-05 09:00 UTC


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds")[:-6] + "Z"


def usage(fresh, cached, output, written=0):
    return {"input_tokens": fresh, "cached_input_tokens": cached,
            "cache_write_input_tokens": written, "output_tokens": output,
            "reasoning_output_tokens": output // 2, "total_tokens": fresh + output}


def token_event(at, total, last=...):
    info = {"total_token_usage": total, "model_context_window": 272_000}
    if last is not ...:
        info["last_token_usage"] = last
    return {"timestamp": stamp(at), "type": "event_msg",
            "payload": {"type": "token_count", "info": info}}


def append(path, *entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as out:
        out.writelines(json.dumps(entry) + "\n" for entry in entries)


class ForkedCodexSessionUsage(Sandbox):
    def test_header_asks_for_no_read_ahead_but_needs_no_advice(self):
        sessions = self.root / ".codex/sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        paths = []
        for thread, parent in (("one", None), ("two", "one"), ("other", None)):
            path = sessions / f"rollout-{thread}.jsonl"
            payload = {"id": thread, "instructions": "x" * 100_000}
            if parent:
                payload["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}
            path.write_text(json.dumps({"type": "session_meta", "payload": payload}) + "\n")
            paths.append(path)

        advised = []

        def refuse(fd, offset, length, advice):
            self.assertEqual((os.lseek(fd, 0, os.SEEK_CUR), offset, length, advice),
                             (0, 0, 0, os.POSIX_FADV_RANDOM))
            advised.append(os.fstat(fd).st_ino)
            raise OSError("no advice here")

        with patch.object(os, "POSIX_FADV_RANDOM", 42, create=True), \
                patch.object(os, "posix_fadvise", refuse, create=True):
            self.assertCountEqual(codex.seat_token_sources({}, "one"), paths[:2])
        self.assertCountEqual(advised, [p.stat().st_ino for p in paths])

    def test_usage_reuses_a_thread_header_until_the_file_changes(self):
        def entry(parent):
            origin = {"thread_spawn": {"parent_thread_id": parent}}
            payload = {"id": "child", "source": {"subagent": origin}}
            return json.dumps({"type": "session_meta", "payload": payload}) + "\n"

        path = self.root / ".codex/sessions/rollout-child.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(entry("one"))
        with patch("agentkit.parsed.FRESH", 0):
            self.assertEqual(codex.seat_token_sources({}, "one"), [path])
            with patch.object(Path, "open", side_effect=AssertionError("reopened header")):
                self.assertEqual(codex.seat_token_sources({}, "two"), [])
        replacement = self.root / "new"
        replacement.write_text(entry("two"))
        replacement.replace(path)
        self.assertEqual(codex.seat_token_sources({}, "one"), [])
        self.assertEqual(codex.seat_token_sources({}, "two"), [path])
        path.write_text(entry("one").rstrip())
        self.assertEqual(codex.seat_token_sources({}, "one"), [])
        with path.open("a") as out:
            out.write("\n")
        self.assertEqual(codex.seat_token_sources({}, "one"), [path])

    def test_forked_child_counts_its_own_requests_and_grows_from_total(self):
        store = self.root / ".codex/agentkit-seats" / REMOTE / "sessions/2026/12/25"
        parent = store / f"rollout-2026-12-25T09-00-00-{PARENT}.jsonl"
        child = store / f"rollout-2026-12-25T09-05-00-{PARENT}_{CHILD}.jsonl"
        turn = {"timestamp": stamp(T0), "type": "turn_context",
                "payload": {"model": "gpt-6-astra", "effort": "high"}}
        meta = {"timestamp": stamp(T0), "type": "session_meta",
                "payload": {"id": PARENT, "cwd": str(self.root / "acme"), "source": "cli"}}
        first_parent = usage(1_500_000, 1_400_000, 20_000, written=5_000)
        second_parent = usage(1_700_000, 1_580_000, 25_000, written=6_000)
        append(parent, meta, turn,
               token_event(T0 + 1, first_parent, first_parent),
               token_event(T0 + 2, second_parent, usage(200_000, 180_000, 5_000, written=1_000)))
        child_last_1 = usage(113_000, 100_000, 1_187, written=2_000)
        child_total_1 = usage(1_813_000, 1_680_000, 26_187, written=8_000)
        child_total_2 = usage(1_863_000, 1_720_000, 26_687, written=9_000)
        append(child, meta, turn,
               token_event(T0 + 10, child_total_1, child_last_1),
               token_event(T0 + 11, child_total_1, child_last_1),
               token_event(T0 + 12, child_total_2, usage(99_000, 90_000, 999)))

        config.session_path("acme").write_text(json.dumps({
            "orchestrator": "astra", "conversation": PARENT, "codex_launch": LAUNCH,
            "cwd": str(self.root / "acme"), "repo": str(self.root / "code/acme")}))
        (config.STATE / f"codex-launch-{LAUNCH}.json").write_text(json.dumps({
            "launch": LAUNCH, "remote": REMOTE, "cwd": str(self.root / "acme"),
            "event": {"hook_event_name": "SessionStart", "source": "startup",
                      "session_id": PARENT, "transcript_path": str(parent)}}))

        _, missing = seat_tokens.read(T0, T0 + 100)
        self.assertEqual(missing, [])
        # A later tick continues growing from the child's persisted running total.
        append(child, token_event(T0 + 20, usage(1_873_000, 1_725_000, 27_000, written=9_500),
                                  usage(1_000, 500, 10)))
        _, missing = seat_tokens.read(T0, T0 + 100)
        self.assertEqual(missing, [])

        with closing(sqlite3.connect(history.path())) as db:
            got = [(round(at - T0, 3), *rest) for at, *rest in db.execute(
                "SELECT at, model, input, cache_write, cache_read, output, tokens "
                "FROM seat_usage WHERE tokens != 0 ORDER BY at")]
        self.assertEqual(got, [
            (1.0, "gpt-6-astra", 95_000, 5_000, 1_400_000, 20_000, 1_520_000),
            (2.0, "gpt-6-astra", 19_000, 1_000, 180_000, 5_000, 205_000),
            (10.0, "gpt-6-astra", 11_000, 2_000, 100_000, 1_187, 114_187),
            (12.0, "gpt-6-astra", 9_000, 1_000, 40_000, 500, 50_500),
            (20.0, "gpt-6-astra", 4_500, 500, 5_000, 313, 10_313),
        ])

    def test_first_step_falls_back_when_last_is_missing_untyped_or_not_smaller(self):
        base = usage(10_000, 6_000, 400, written=1_500)
        for label, last in (
            ("same_as_total", base),
            ("missing", ...),
            ("none", None),
            ("no_counts_by_kind", {"total_tokens": 500}),
            ("larger_than_total", usage(20_000, 10_000, 500)),
        ):
            with self.subTest(case=label):
                cursor = {"source": "rollout-acme.jsonl", "model": "gpt-6-astra"}
                _, _, tokens, _, by_type = codex.seat_token_usage(
                    token_event(T0, base, last), cursor)
                self.assertEqual((tokens, by_type), (10_400, [2_500, 1_500, 6_000, 400]))

        # A forked first step whose last_token_usage omits output_tokens still derives its output.
        cursor = {"source": "rollout-acme_fork.jsonl", "model": "gpt-6-astra"}
        last = {"input_tokens": 113_000, "cached_input_tokens": 100_000, "total_tokens": 114_187}
        _, _, tokens, _, by_type = codex.seat_token_usage(
            token_event(T0, usage(1_800_000, 1_600_000, 40_000), last), cursor)
        self.assertEqual((tokens, by_type), (114_187, [13_000, 0, 100_000, 1_187]))

    def test_history_connect_drops_oversized_codex_seat_usage_rows_once(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(f"CREATE TABLE seat_usage ({', '.join(seat_tokens.TABLES['seat_usage'])})")
            db.execute("PRAGMA user_version = 2")
            for event, tokens in (
                ("codex:rollout-fork.jsonl:3000000", 3_000_000),
                ("codex:rollout-fork.jsonl:3300000", 300_000),
                ("codex:rollout-edge.jsonl:2000000", 2_000_000),
                ("claude:msg_big", 3_000_000),
            ):
                db.execute("INSERT INTO seat_usage (event, repo, at, tokens) VALUES (?, ?, ?, ?)",
                           (event, "acme", T0, tokens))

        def kept():
            with closing(sqlite3.connect(history.path())) as db:
                return (db.execute("PRAGMA user_version").fetchone()[0],
                        db.execute("SELECT event, tokens FROM seat_usage ORDER BY event").fetchall())

        expected = [
            ("claude:msg_big", 3_000_000),
            ("codex:rollout-edge.jsonl:2000000", 2_000_000),
            ("codex:rollout-fork.jsonl:3300000", 300_000),
        ]
        with closing(history._connect()):
            pass
        self.assertEqual(kept(), (3, expected))

        # A second open leaves the remaining rows untouched and does not rerun the cleanup.
        with closing(history._connect()):
            pass
        self.assertEqual(kept(), (3, expected))

        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("INSERT INTO seat_usage (event, repo, at, tokens) VALUES (?, ?, ?, ?)",
                       ("codex:rollout-after.jsonl:3000000", "acme", T0 + 1, 3_000_000))
        with closing(history._connect()):
            pass
        self.assertEqual(kept(), (3, sorted([*expected, ("codex:rollout-after.jsonl:3000000", 3_000_000)])))


if __name__ == "__main__":
    unittest.main()

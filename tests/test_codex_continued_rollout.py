"""Reopening a Codex thread can move its last turn to another rollout."""

import json
import os
import unittest

from fixtures.sandbox import Sandbox
from test_seat_error_record import completed
from agentkit.harness import codex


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
        error = {"message": message, "codex_error_info": "cyber_policy"} if message else None
        path.write_text(json.dumps(header) + "\n" + json.dumps(completed("turn", error=error)) + "\n")
        os.utime(path, (at, at))
        return path

    def test_last_write_wins_only_for_errors(self):
        self.rollout(17, "_one", 30, "Request declined")
        self.rollout(18, "_two", 20, "Earlier error")
        self.assertEqual(codex.error(*self.seat), "Request declined")
        self.assertEqual(codex.read_by(*self.seat), str(self.saved))
        os.utime(self.saved, (40, 40))
        self.assertEqual(codex.error(*self.seat), "")

    def test_newer_files_must_belong_to_the_thread(self):
        self.rollout(17, "_one", 20, "Request declined")
        self.rollout(18, "_other", 30, "Other thread", id="other")
        self.rollout(19, "_child", 40, "Child", thread_source="subagent")
        self.rollout(20, "_spawn", 50, "Spawn", source={"subagent": {}})
        self.rollout(21, "-other_one", 60, "Wrong filename")
        self.assertEqual(codex.error(*self.seat), "Request declined")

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
        self.assertEqual(codex.read_by(*self.seat), str(self.saved))


if __name__ == "__main__":
    unittest.main()

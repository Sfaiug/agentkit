"""Reopening a Codex thread can move its last turn to another rollout."""

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from test_seat_error_record import completed
from agentkit import config, done_check, harness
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


if __name__ == "__main__":
    unittest.main()

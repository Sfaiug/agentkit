"""A Codex main conversation its provider's safety check stopped starts again through its own
server: its unfinished goal is set active, a chat without one queues the line, else left."""
import contextlib
import json
import unittest
from unittest.mock import patch

import test_codex_main_result as wire
from test_codex_client_deadline import frame, unframe
from agentkit import config, harness
from agentkit.harness import codex

GET = {"id": 3, "method": "thread/goal/get", "params": {"threadId": "main"}}
RECHECK, ADD = {**GET, "id": 5}, {**wire.ADD, "id": 4}
SET = {"id": 4, "method": "thread/goal/set",
       "params": {"threadId": "main", "status": "active", "origin": "automatic"}}

refusal = lambda words: {"error": {"code": -32600, "message": words}}


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OverTheServer(n) for n in vars(OverTheServer) if n.startswith("test_"))


class OverTheServer(wire.MainResult):
    def offer(self, outcome, goal, *writes, again=None, reply=None, status="systemError", **how):
        """That goal's thread, its last turn refused, takes those writes and answers `reply`."""
        self.serve(self.listener)
        self.chunks += [frame({"id": i, **(r if "error" in r else {"result": r})}) for i, r in (
            (2, {"thread": {"id": "main", "ephemeral": False, "path": str(self.path),
                            "status": {"type": status}}}), (3, goal), (5, again), (4, reply))
            if r is not None]
        self.allow.reset_mock()
        self.inputs.unlink(missing_ok=True)
        self.assertEqual(harness.load("codex").continue_main(
            "acme", "main", wire.LINE, wire.MESSAGE, self.allow, deadline=112, **how), outcome)
        self.assertEqual([unframe(packet) for packet in self.sent[3:]], [wire.READ, *[GET] * (goal is not None), *writes])
        return [sent["message_id"] for sent in harness.entries(self.inputs)]

    def test_an_unfinished_goal_is_set_active(self):
        for status in ("blocked", "active"):
            goal = {"goal": {"status": status}}
            self.assertEqual(self.offer("accepted", goal, RECHECK, SET, again=goal, reply=goal), [])
            self.allow.assert_called_once_with()
        self.assertEqual(self.offer("uncertain", goal, RECHECK, SET, again=goal), [])
        self.allow.return_value = False
        self.offer("unsent", goal, RECHECK, again=goal)
        self.allow.assert_called_once_with()

    def test_in_another_lines_turn_only_a_goal_a_safety_check_stopped_is_set_going(self):
        with self.path.open("a") as out:
            out.write(json.dumps({"timestamp": 9900.5, "type": "event_msg", "payload": {
                "type": "task_complete", "error": {"codex_error_info": "cyber_policy", "message": "Declined."}}})
                + '\n{"timestamp": 9901, "type": "ev')     # that turn's start, half written
        goal = lambda status, at=9900: {"goal": {"status": status, "updatedAt": at}}
        blocked, turn = goal("blocked"), {"status": "active", "refused": True}
        self.assertEqual(self.offer("accepted", blocked, RECHECK, SET, again=blocked, reply=blocked, **turn), [])
        self.allow.assert_called_once_with()
        self.offer("unsent", blocked, RECHECK, again=goal("blocked", 9950), **turn)     # by that turn, meanwhile
        self.allow.assert_not_called()
        for other in goal("blocked", 9800), goal("paused"), goal("active"), {"goal": None}:
            self.assertEqual(self.offer("unsent", other, **turn), [])
            self.allow.assert_not_called()
        self.offer("unsent", None, status="active")     # the retry of another error

    def test_without_an_unfinished_goal_the_line_is_queued(self):
        reply = {"queuedSubmission": wire.SUBMISSION}
        for goal in ({"goal": None}, {"goal": {"status": "complete"}}, refusal("goals feature is disabled")):
            self.assertEqual(self.offer("accepted", goal, RECHECK, ADD, again=goal, reply=reply), [wire.MESSAGE])
            self.allow.assert_called_once_with()

    def test_a_goal_its_owner_stopped_or_none_can_read_is_left(self):
        for goal in ({"goal": {"status": "paused"}}, {"goal": {}}, {}, refusal("thread not found: main")):
            self.assertEqual(self.offer("unsent", goal), [])
            self.allow.assert_not_called()

    def test_a_goal_changed_or_seat_switched_during_recheck_is_left(self):
        self.allow.side_effect = lambda: (
            self.assertEqual([unframe(p) for p in self.sent[3:]], [wire.READ, GET, RECHECK]) or True)
        blocked, paused, none = {"goal": {"status": "blocked"}}, {"goal": {"status": "paused"}}, {"goal": None}
        for first, changed in (
                *((blocked, c) for c in (paused, {"goal": {"status": "complete"}}, none, {}, None)),
                (none, paused), (none, blocked)):
            self.assertEqual(self.offer("unsent", first, RECHECK, again=changed), [])
            self.allow.assert_not_called()
        self.allow.side_effect = lambda: bool(self.path.write_text(self.path.read_text() + "{}\n"))
        for goal in (none, blocked):    # as by a pause while `allow` ran
            self.assertEqual(self.offer("unsent", goal, RECHECK, again=goal), [])
            self.allow.assert_called_once_with()
        self.allow.side_effect = None
        receive = codex.Client.receive
        with patch.object(codex.Client, "receive", lambda c: (
                len(self.sent) > 3 and unframe(self.sent[-1]) == RECHECK
                and config.update_session("acme", conversation="side"), receive(c))[1]):
            for goal in (none, blocked):
                config.update_session("acme", conversation=None)
                self.assertEqual(self.offer("unsent", goal, RECHECK, again=goal), [])
                self.allow.assert_called_once_with()

    def test_nested_call_after_write_leaves_outer_reply(self):
        self.serve(self.listener)
        client = self.enterContext(contextlib.closing(codex.Client(self.sock, deadline=112)))
        outer, inner = {"queuedSubmission": wire.SUBMISSION}, {"goal": None}
        self.chunks += [frame({"id": 2, "result": outer}), frame({"id": 3, "result": inner})]
        @contextlib.contextmanager
        def window():
            yield
            self.assertEqual(client.call("thread/goal/get", {"threadId": "main"}), inner)
        self.assertEqual(client.call("thread/queue/add", wire.ADD["params"], write_window=window), outer)

    def test_safety_paused_reads_the_recorded_error_kind(self):
        plugin, record = harness.load("codex"), config.session_record("acme")
        for got, want in ((plugin.safety_paused(record, self.root, "main"), False),
                          (harness.load("claude").safety_paused(record, self.root, "main"), False),
                          (plugin.safety_paused({}, self.root, "missing"), None)):
            self.assertIs(got, want)
        for kind, want in (("server_overloaded", False), ("cyber_policy", True)):
            with self.path.open("a") as out:
                out.write(json.dumps({"timestamp": "2026-12-22T00:00:00Z", "type": "event_msg", "payload": {
                    "type": "task_complete", "error": {"codex_error_info": kind, "message": "Declined."}}}) + "\n")
            self.assertIs(plugin.safety_paused(record, self.root, "main"), want)


if __name__ == "__main__":
    unittest.main()

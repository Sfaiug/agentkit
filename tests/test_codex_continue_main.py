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
QLIST = {**wire.QLIST, "id": 4}
RECHECK, RECHECK_LINE = {**GET, "id": 5}, {**GET, "id": 6}
START = {**wire.START, "id": 5}
SET = {"id": 4, "method": "thread/goal/set",
       "params": {"threadId": "main", "status": "active", "origin": "automatic"}}

refusal = lambda words: {"error": {"code": -32600, "message": words}}


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OverTheServer(n) for n in vars(OverTheServer) if n.startswith("test_"))


class OverTheServer(wire.MainResult):
    def offer(self, outcome, goal, *writes, again=None, reply=None, queued=None, status="systemError", **how):
        """That goal's thread, its last turn refused, takes those writes and answers `reply`."""
        self.serve(self.listener)
        line = QLIST in writes
        if line and queued is None:
            queued = {"data": [], "nextCursor": None}
        answers = ((4, queued), (6, again), (5, reply)) if line else ((5, again), (4, reply))
        self.chunks += [frame({"id": i, **(r if "error" in r else {"result": r})}) for i, r in (
            (2, {"thread": {"id": "main", "ephemeral": False, "path": str(self.path),
                            "status": {"type": status}}}), (3, goal), *answers)
            if r is not None]
        self.allow.reset_mock()
        self.inputs.unlink(missing_ok=True)
        self.assertEqual(harness.load("codex").continue_main(
            "acme", "main", wire.LINE, wire.MESSAGE, self.allow, deadline=112, **how), outcome)
        self.assertEqual([unframe(packet) for packet in self.sent[3:]],
                         [wire.READ, *[GET] * (goal is not None), *writes])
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

    def test_in_another_lines_turn_only_an_unfinished_goal_is_set_going(self):
        blocked, turn = {"goal": {"status": "blocked"}}, {"status": "active", "beside": True}
        self.assertEqual(self.offer("accepted", blocked, RECHECK, SET, again=blocked, reply=blocked, **turn), [])
        self.allow.assert_called_once_with()
        for goal in {"goal": {"status": "paused"}}, {"goal": None}:
            self.assertEqual(self.offer("unsent", goal, **turn), [])
            self.allow.assert_not_called()
        self.offer("unsent", None, status="active", refused=True)     # refused in no turn before that one

    def test_without_an_unfinished_goal_the_line_starts_a_turn(self):
        reply = {"turn": wire.TURN}
        for goal in ({"goal": None}, {"goal": {"status": "complete"}}, refusal("goals feature is disabled")):
            self.assertEqual(self.offer("accepted", goal, QLIST, RECHECK_LINE, START, again=goal, reply=reply),
                             [wire.MESSAGE])
            self.allow.assert_called_once_with()
        self.assertEqual(self.offer("unsent", {"goal": None}, QLIST,
                                    queued={"data": [{"id": "q1"}], "nextCursor": None}), [])
        self.allow.assert_not_called()

    def test_a_goal_its_owner_stopped_or_none_can_read_is_left(self):
        for goal in ({"goal": {"status": "paused"}}, {"goal": {}}, {}, refusal("thread not found: main")):
            self.assertEqual(self.offer("unsent", goal), [])
            self.allow.assert_not_called()

    def test_a_goal_changed_or_seat_switched_during_recheck_is_left(self):
        blocked, paused, none = {"goal": {"status": "blocked"}}, {"goal": {"status": "paused"}}, {"goal": None}
        checks = lambda goal: (QLIST, RECHECK_LINE) if goal is none else (RECHECK,)
        for first, changed in (
                *((blocked, c) for c in (paused, {"goal": {"status": "complete"}}, none, {}, None)),
                (none, paused), (none, blocked)):
            self.allow.side_effect = lambda want=[wire.READ, GET, *checks(first)]: (
                self.assertEqual([unframe(p) for p in self.sent[3:]], want) or True)
            self.assertEqual(self.offer("unsent", first, *checks(first), again=changed), [])
            self.allow.assert_not_called()
        self.allow.side_effect = lambda: bool(self.path.write_text(self.path.read_text() + "{}\n"))
        for goal in (none, blocked):    # as by a pause while `allow` ran
            self.assertEqual(self.offer("unsent", goal, *checks(goal), again=goal), [])
            self.allow.assert_called_once_with()
        self.allow.side_effect = None
        receive = codex.Client.receive
        with patch.object(codex.Client, "receive", lambda c: (
                len(self.sent) > 3 and unframe(self.sent[-1]) in (RECHECK, RECHECK_LINE)
                and config.update_session("acme", conversation="side"), receive(c))[1]):
            for goal in (none, blocked):
                config.update_session("acme", conversation=None)
                self.assertEqual(self.offer("unsent", goal, *checks(goal), again=goal), [])
                self.allow.assert_called_once_with()

    def test_nested_call_after_write_leaves_outer_reply(self):
        self.serve(self.listener)
        client = self.enterContext(contextlib.closing(codex.Client(self.sock, deadline=112)))
        outer, inner = {"turn": wire.TURN}, {"goal": None}
        self.chunks += [frame({"id": 2, "result": outer}), frame({"id": 3, "result": inner})]
        @contextlib.contextmanager
        def window():
            yield
            self.assertEqual(client.call("thread/goal/get", {"threadId": "main"}), inner)
        self.assertEqual(client.call("turn/start", wire.START["params"], write_window=window), outer)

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

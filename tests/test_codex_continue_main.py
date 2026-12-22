"""A Codex main conversation its provider's safety check stopped starts again through its own
server: its unfinished goal is set active, a chat without one queues the line, and a goal its
owner paused -- before or while permission is asked -- is left untouched."""
import json
import unittest

import test_codex_main_result as wire
from test_codex_client_deadline import frame, unframe
from agentkit import config, harness

GET = {"id": 3, "method": "thread/goal/get", "params": {"threadId": "main"}}
RECHECK = {**GET, "id": 5}
SET = {"id": 4, "method": "thread/goal/set",
       "params": {"threadId": "main", "status": "active", "origin": "automatic"}}
ADD = {**wire.ADD, "id": 4}


def load_tests(loader, tests, pattern):
    """The fixture brings its own tests, which run from its own file."""
    return unittest.TestSuite(OverTheServer(name) for name in vars(OverTheServer)
                              if name.startswith("test_"))


class OverTheServer(wire.MainResult):
    def offer(self, outcome, goal, *writes, again=None, reply=None):
        """That goal's thread, its last turn refused, takes those writes and answers `reply`."""
        self.serve(self.listener)
        self.chunks += [frame({"id": 2, "result": {"thread": {
            "id": "main", "ephemeral": False, "path": str(self.path),
            "status": {"type": "systemError"}}}}), frame({"id": 3, "result": goal})]
        if again is not None:
            self.chunks.append(frame({"id": 5, "result": again}))
        if reply is not None:
            self.chunks.append(frame({"id": 4, "result": reply}))
        self.allow.reset_mock()
        self.inputs.unlink(missing_ok=True)
        self.assertEqual(harness.load("codex").continue_main(
            "acme", "main", wire.LINE, wire.MESSAGE, self.allow, deadline=112), outcome)
        self.assertEqual([unframe(packet) for packet in self.sent[3:]], [wire.READ, GET, *writes])
        return [sent["message_id"] for sent in harness.entries(self.inputs)]

    def test_an_unfinished_goal_is_set_active(self):
        for status in ("blocked", "active"):
            goal = {"goal": {"status": status}}
            self.assertEqual(self.offer("accepted", goal, RECHECK, SET, again=goal, reply=goal), [])
            self.allow.assert_called_once_with()
        self.assertEqual(self.offer("uncertain", goal, RECHECK, SET, again=goal), [])
        self.allow.return_value = False
        self.offer("unsent", goal)
        self.allow.assert_called_once_with()

    def test_without_an_unfinished_goal_the_line_is_queued(self):
        for goal in ({"goal": None}, {"goal": {"status": "complete"}}):
            self.assertEqual(self.offer("accepted", goal, RECHECK, ADD, again=goal, reply={
                "queuedSubmission": wire.SUBMISSION}), [wire.MESSAGE])
            self.allow.assert_called_once_with()

    def test_a_goal_its_owner_stopped_or_none_can_read_is_left(self):
        for goal in ({"goal": {"status": "paused"}}, {"goal": {"status": "usageLimited"}}, {"goal": {}}, {}):
            self.assertEqual(self.offer("unsent", goal), [])
            self.allow.assert_not_called()

    def test_a_goal_changed_while_allow_is_asked_is_left(self):
        def meanwhile():
            self.assertEqual([unframe(packet) for packet in self.sent[3:]], [wire.READ, GET])
            return True

        self.allow.side_effect = meanwhile
        blocked = {"goal": {"status": "blocked"}}
        for changed in ({"goal": {"status": "paused"}}, {"goal": {"status": "complete"}},
                        {"goal": None}, {}, None):
            self.assertEqual(self.offer("unsent", blocked, RECHECK, again=changed), [])
            self.allow.assert_called_once_with()
        for appeared in ({"goal": {"status": "paused"}}, {"goal": {"status": "blocked"}}):
            self.assertEqual(self.offer("unsent", {"goal": None}, RECHECK, again=appeared), [])
            self.allow.assert_called_once_with()

    def test_safety_paused_reads_the_recorded_error_kind(self):
        plugin, record = harness.load("codex"), config.session_record("acme")
        self.assertIs(plugin.safety_paused(record, self.root, "main"), False)
        for kind, want in (("server_overloaded", False), ("cyber_policy", True)):
            with self.path.open("a") as out:
                out.write(json.dumps({"timestamp": "2026-12-22T00:00:00Z", "type": "event_msg",
                                      "payload": {"type": "task_complete", "error": {
                                          "codex_error_info": kind, "message": "Declined."}}}) + "\n")
            self.assertIs(plugin.safety_paused(record, self.root, "main"), want)
        self.assertIs(harness.load("claude").safety_paused(record, self.root, "main"), False)
        self.assertIsNone(plugin.safety_paused({}, self.root, "missing"))


if __name__ == "__main__":
    unittest.main()

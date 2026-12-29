"""One offer to the verified idle main thread, even when its answer is lost."""
import json
import os
import unittest
from unittest.mock import Mock, patch

from test_codex_client_deadline import LocalPeer, frame, unframe
from test_codex_main_target import FreshStart
from agentkit import config, harness
from agentkit.harness import codex

LINE = 'AK result for "fix-api" — done'
MESSAGE = "01a15a00-0000-7000-8000-000000000001"
ITEM = {"type": "text", "text": LINE}
TURN = {"id": "turn", "status": "inProgress", "items": []}
READ = {"id": 2, "method": "thread/read", "params": {"threadId": "main", "includeTurns": False}}
QLIST = {"id": 3, "method": "thread/queue/list", "params": {"threadId": "main", "limit": 1}}
EMPTY = frame({"id": 3, "result": {"data": [], "nextCursor": None}})
START = {"id": 4, "method": "turn/start",
         "params": {"threadId": "main", "clientUserMessageId": MESSAGE, "input": [ITEM]}}


def ack(turn):
    return frame({"id": 4, "result": {"turn": turn}})


class MainResult(LocalPeer, FreshStart):
    def setUp(self):
        super().setUp()
        self.queue = harness.load("codex").queue_result
        self.allow = Mock(return_value=True)
        self.inputs = config.seat_file("input", "acme")

    def check(self, outcome, *replies, deadline=112, sent=None, queued=EMPTY, **changes):
        sock = self.serve(self.listener)
        thread = {"id": "main", "ephemeral": False, "path": str(self.path),
                  "status": {"type": "idle"}, **changes}
        is_idle = thread.get("id") == "main" and thread.get("status", {}).get("type") in ("idle", "systemError")
        self.chunks += [frame({"id": 2, "result": {"thread": thread}}), *([queued] if is_idle else []), *replies]
        self.allow.reset_mock()
        self.assertEqual(self.queue("acme", "main", LINE, MESSAGE, self.allow, deadline=deadline), outcome)
        self.assertEqual(sock.fileno(), -1)
        packets = [unframe(packet) for packet in self.sent[3:]]
        sent = outcome != "unsent" if sent is None else sent
        expected = [READ, QLIST, START] if sent else ([READ, QLIST] if is_idle else [READ])
        self.assertEqual(packets, expected)
        if sent:
            self.allow.assert_called_once_with()

    def test_no_connection(self):
        with patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
            args = LINE, MESSAGE, self.allow
            self.assertEqual(harness.load("claude").queue_result("acme", "main", *args), "unsent")
            self.assertEqual(self.queue("acme", "side", *args), "unsent")
            self.assertEqual(self.queue("acme", "main", *args, deadline=100), "unsent")
            connect.assert_not_called()
            self.allow.assert_not_called()

    def test_only_explicit_idle_on_main(self):
        for change in ({"id": "side"}, {"status": {"type": "active"}}, {"status": {}}):
            self.check("unsent", **change)
            self.allow.assert_not_called()
            self.assertFalse(self.inputs.exists())

    def test_paused_or_unreadable_queue_is_left(self):
        for reply in (frame({"id": 3, "result": {"data": [{"id": "q1"}], "nextCursor": None}}),
                      frame({"id": 3, "result": {"data": [], "nextCursor": "more"}}),
                      frame({"id": 3, "result": {"data": None, "nextCursor": None}}),
                      frame({"id": 3, "result": {}}),
                      frame({"id": 3, "error": {"code": -32600, "message": "unsupported"}})):
            with self.subTest(reply=reply):
                self.check("unsent", queued=reply)
                self.allow.assert_not_called()
                self.assertFalse(self.inputs.exists())

    def test_input_receipt(self):
        prior = b'{"text":"prior"}'
        expected = [{"text": "prior"}, {"at": 10000, "source": "ak", "harness": "codex",
                                        "conversation": "main", "text": LINE, "message_id": MESSAGE}]

        def allow():
            self.assertEqual(list(harness.entries(self.inputs)), expected)
            return self.allow.return_value

        self.allow.side_effect = allow
        for outcome, replies in (("accepted", [ack(TURN)]), ("uncertain", []), ("unsent", [])):
            self.inputs.write_bytes(prior)
            self.allow.return_value = outcome != "unsent"
            self.check(outcome, *replies)
            self.allow.assert_called_once_with()
            if outcome == "unsent":
                self.assertEqual(self.inputs.read_bytes(), prior)
            else:
                self.assertEqual(list(harness.entries(self.inputs)), expected)

        self.allow.return_value = True
        self.check_append(prior, lambda: setattr(self, "now", 112))
        self.check_append(prior, lambda: setattr(self, "now", 115), deadline=200)  # RPC budget
        self.check_append(prior, lambda: self.peer.close())  # socket path still present
        self.check_append(prior, lambda: os.unlink(self.sock))

    def check_append(self, prior, change, deadline=112):
        write = os.write

        def append(fd, data):
            size = write(fd, data)
            change()
            return size

        self.now = 100
        self.inputs.write_bytes(prior)
        with patch.object(os, "write", side_effect=append) as appending:
            self.check("unsent", deadline=deadline)
            appending.assert_called_once()
        self.allow.assert_not_called()
        self.assertEqual(self.inputs.read_bytes(), prior)

    def test_receipt_failure(self):
        self.inputs.mkdir()
        self.check("unsent")
        self.allow.assert_not_called()

    def test_permission_error(self):
        prior = b'{"text":"prior"}'
        self.inputs.write_bytes(prior)
        for error in (OSError("delivery mark"), config.Error("delivery state"), KeyError("state")):
            with self.subTest(error=error):
                self.allow.side_effect = error
                self.check("unsent")
                self.allow.assert_called_once_with()
                self.assertEqual(self.inputs.read_bytes(), prior)

        self.allow.side_effect = LookupError("permission")
        with self.assertRaisesRegex(LookupError, "permission"):
            self.check("unsent")
        self.assertEqual(self.inputs.read_bytes(), prior)
        self.assertEqual([unframe(packet) for packet in self.sent[3:]], [READ, QLIST])

    def test_permission_error_survives_receipt_cleanup_failure(self):
        for operation in ("close", "ftruncate"):
            cleanup = getattr(os, operation)

            def fail(fd, *args):
                if os.path.samestat(os.fstat(fd), self.inputs.stat()):
                    if operation == "close":
                        cleanup(fd)
                    raise OSError("receipt cleanup failed")
                return cleanup(fd, *args)

            self.allow.side_effect = LookupError("permission")
            with self.subTest(operation=operation), patch.object(os, operation, fail):
                with self.assertRaises(LookupError) as raised:
                    self.check("unsent")
                self.assertIs(raised.exception, self.allow.side_effect)
                self.assertEqual([unframe(packet) for packet in self.sent[3:]], [READ, QLIST])

    def test_new_launch_during_read(self):
        read = codex.Client.thread_activity

        def restart(client, thread, rollout):
            status = read(client, thread, rollout)
            receipt = codex.prepare("acme", self.root, None)
            codex.capture(receipt, self.event)
            token = json.loads(receipt.read_text())["launch"]
            self.connection.write_text(json.dumps({"socket": self.sock, "launch": token}))
            return status

        with patch.object(codex.Client, "thread_activity", restart):
            self.check("unsent")
        self.allow.assert_not_called()

    def test_final_permission(self):
        for answer in (False, None, 1):
            self.allow.return_value = answer
            self.check("unsent")
            self.allow.assert_called_once_with()

    def check_switch(self, change):
        def switch():
            change()
            return True

        self.allow.side_effect = switch
        self.check("unsent", ack(TURN))
        self.allow.assert_called_once_with()
        self.assertEqual(self.inputs.read_bytes(), b"")

    def test_switch_during_permission(self):
        self.check_switch(lambda: config.update_session("acme", conversation="side"))

    def test_disconnect_during_permission(self):
        self.check_switch(lambda: self.peer.close())

    def test_receipt_path_retargeted_during_permission(self):
        dated = self.link / "dated"
        dated.symlink_to(self.path.parent)
        with codex._locked_receipt(self.receipt) as receipt:
            receipt["event"] = self.event | {"transcript_path": str(dated / self.path.name)}
        other = self.path.parent / "other"
        other.mkdir()
        (other / self.path.name).hardlink_to(self.path)
        replacement = self.link / "next"
        replacement.symlink_to(other)
        self.check_switch(lambda: replacement.replace(dated))

    def test_sessions_moved_during_permission(self):
        sessions = self.path.parent
        moved = codex.seat_conversations("other") / "sessions"
        moved.parent.mkdir()

        def relocate():
            sessions.rename(moved)
            sessions.symlink_to(moved)

        self.check_switch(relocate)

    def test_expired_during_permission(self):
        def expire():
            self.now = 112
            return True

        self.allow.side_effect = expire
        self.check("unsent")
        self.allow.assert_called_once_with()

    def test_owner_first(self):
        def owner():
            self.assertEqual([unframe(packet) for packet in self.sent[3:]], [READ, QLIST])
            self.chunks.insert(0, frame({"method": "turn/started",
                                         "params": {"threadId": "main", "turn": {"id": "owner"}}}))
            return True

        self.allow.side_effect = owner
        self.check("accepted", ack(TURN))

    def test_permission_after_preparing_offer(self):
        def encode(packet):
            data = json.dumps(packet)
            if packet == START:
                self.now = ready
            return data

        self.allow.side_effect = lambda: self.now < 105
        with patch.object(codex, "json", loads=json.loads, dumps=encode):
            ready = 108
            self.check("unsent", ack(TURN))
            self.allow.assert_called_once_with()
            for deadline, ready in ((112, 112), (200, 115)):
                self.now = 100
                with patch.object(harness, "input_receipt") as receipt:
                    self.check("unsent", deadline=deadline)
                    receipt.assert_not_called()
                self.assertEqual(self.now, ready)
                self.allow.assert_not_called()

    def test_permission_and_write_budget_after_verification(self):
        observe = codex.Client.main_target

        def slow_check(*args, **kwargs):
            if self.sent[3:]:
                self.allow.assert_not_called()
                self.now += 1
            return observe(*args, **kwargs)

        with patch.object(codex.Client, "main_target", side_effect=slow_check):
            self.check("accepted", ack(TURN))
        self.assertEqual(self.exchanges[-2], ("send", 112 - self.now))

    def test_expired_during_write(self):
        def last_second():
            self.now = 111
            self.tick = 1
            return True

        self.allow.side_effect = last_second
        self.check("uncertain")
        self.assertEqual(self.exchanges[-1], ("send", 1))

    def test_shared_budget(self):
        def last_two_seconds():
            self.now = 110
            self.tick = 1
            return True

        self.check("accepted", ack(TURN))
        self.allow.side_effect = last_two_seconds
        self.check("uncertain", ack(TURN))
        self.assertEqual(self.exchanges[-2:], [("send", 2), ("recv", 1)])

    def test_lost_or_invalid_reply(self):
        self.check("uncertain")
        for reply in (None, frame(b"{"), frame({"id": 4, "result": {}}),
                      frame({"id": 4, "error": {"message": "failed"}})):
            self.check("uncertain", reply)

    def test_a_refused_request(self):
        # What Codex 0.180.0 answered to a busy moment, an unknown thread and too long a text, and
        # its internal error, which says nothing of what came before it (27 Dec 2026).
        for code, outcome in (-32001, "unsent"), (-32600, "unsent"), (-32602, "unsent"), (-32603, "uncertain"):
            with self.subTest(code=code):
                self.inputs.write_bytes(prior := b'{"text":"prior"}')
                self.check(outcome, frame({"id": 4, "error": {"code": code, "message": "no"}}), sent=True)
                self.assertIs(self.inputs.read_bytes() == prior, outcome == "unsent")

    def test_a_reply_naming_no_turn(self):
        for turn in ({}, "turn", {"id": "  "}, {"id": 1}):
            with self.subTest(turn=turn):
                self.check("uncertain", ack(turn))


if __name__ == "__main__":
    unittest.main()

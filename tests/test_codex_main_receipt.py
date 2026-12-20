"""Confirm an automatic result reached a turn on the verified main thread."""
import json
import os
import socket
import unittest
from unittest.mock import call, patch

from test_codex_client_deadline import LocalPeer, frame, unframe
from test_codex_main_target import FreshStart
from agentkit import config, harness
from agentkit.harness import codex

LINE = 'AK result for "fix-api" — done'
MESSAGE = "01a15a00-0000-7000-8000-000000000001"
ITEM = {"type": "text", "text": LINE}
USER = {"id": "item-1", "type": "userMessage", "clientId": MESSAGE, "content": [ITEM]}
OTHER = {"id": "item-0", "type": "userMessage", "clientId": "other",
         "content": [{"type": "text", "text": "owner follow-up"}]}
TURN = {"id": "turn-1", "status": "inProgress", "items": [USER]}
NEWER = {"id": "turn-2", "status": "inProgress", "items": [OTHER]}
READ = {"id": 2, "method": "thread/read", "params": {"threadId": "main", "includeTurns": False}}
LIST = {"id": 3, "method": "thread/turns/list",
        "params": {"threadId": "main", "limit": 2, "deferImages": True}}


def turns(data, **extra):
    return frame({"id": 3, "result": {"data": data, **extra}})


class MainReceipt(LocalPeer, FreshStart):
    def setUp(self):
        super().setUp()
        self.seen = harness.load("codex").result_seen

    def check(self, expected, *replies, packets=None, status="active", deadline=112, **changes):
        sock = self.serve(self.listener)
        thread = {"id": "main", "ephemeral": False, "path": str(self.path),
                  "status": {"type": status}, **changes}
        self.chunks += [frame({"id": 2, "result": {"thread": thread}}), *replies]
        self.assertIs(self.seen("acme", "main", LINE, MESSAGE, deadline=deadline), expected)
        self.assertEqual(sock.fileno(), -1)
        got = [unframe(packet) for packet in self.sent[3:]]
        self.assertEqual(got, [READ, LIST] if packets is None else packets)

    def test_no_connection(self):
        with patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
            self.assertIsNone(harness.load("claude").result_seen("acme", "main", LINE, MESSAGE))
            self.assertIsNone(self.seen("acme", "side", LINE, MESSAGE))
            self.assertIsNone(self.seen("acme", "main", LINE, MESSAGE, deadline=100))
            for line, message_id in (("", MESSAGE), ("   ", MESSAGE), (None, MESSAGE),
                                     (LINE, ""), (LINE, "   "), (LINE, None), (LINE, 1)):
                self.assertIsNone(self.seen("acme", "main", line, message_id))
            connect.assert_not_called()

    def test_positive_active_and_idle(self):
        with patch.object(codex.Client, "main_target", wraps=codex.Client.main_target) as observe:
            self.check(True, turns([TURN]), status="active")
        self.assertEqual(observe.call_args_list, [call("acme", "main", deadline=112)] * 4)
        idle_turn = {"id": "turn-1", "status": "completed", "items": [
            USER | {"content": [ITEM | {"text_elements": []}]},
            {"id": "item-2", "type": "agentMessage", "text": "Handled."}]}
        notice = frame({"method": "turn/started",
                        "params": {"threadId": "main", "turn": {"id": "turn-2"}}})
        self.check(True, notice, turns([idle_turn], nextCursor="older"), status="idle")
        for order, deadline in (([TURN, NEWER], 112), ([NEWER, TURN], None)):
            self.check(True, turns(order, nextCursor="older"), status="active", deadline=deadline)

    def test_only_known_main_thread(self):
        for change in ({"id": "side"}, {"ephemeral": True},
                       {"status": {"type": "notLoaded"}}, {"status": {}}):
            with self.subTest(change=change):
                self.check(None, turns([TURN]), packets=[READ], **change)

    def test_uncertain_replies(self):
        with patch.object(codex, "Client", side_effect=ConnectionRefusedError,
                          main_target=codex.Client.main_target):
            self.assertIsNone(self.seen("acme", "main", LINE, MESSAGE, deadline=112))
        self.check(None)
        raw_dup = (f'{{"id":3,"result":{{"data":[{{"id":"turn-1","items":[{{"type":"userMessage",'
                   f'"clientId":"other","clientId":{json.dumps(MESSAGE)},'
                   f'"content":[{json.dumps(ITEM)}]}}]}}]}}}}').encode()
        queued = {"id": "q1", "clientUserMessageId": MESSAGE, "clientId": MESSAGE,
                  "type": "userMessage", "input": [ITEM], "content": [ITEM]}
        bad = [None, frame(b"{"), frame(raw_dup),
               frame({"id": 3, "error": {"message": "failed"}}),
               frame({"id": 3, "result": {}}),
               frame({"id": 3, "result": {"data": None}}),
               frame({"id": 3, "result": {"data": {}}}),
               turns([]), turns([], queuedSubmissions=[queued]),
               turns([queued]), turns([None, "turn"]),
               turns([{"items": [USER]}]), turns([{"id": "", "items": [USER]}]),
               turns([{"id": "  ", "items": [USER]}]), turns([{"id": 1, "items": [USER]}]),
               turns([{"id": "turn-1"}]), turns([{"id": "turn-1", "items": None}]),
               turns([{"id": "turn-1", "items": USER}]),
               turns([{"id": "turn-1", "items": [None, "item"]}])]
        for reply in bad:
            with self.subTest(reply=reply):
                self.check(None, reply)

    def test_nonmatching_items(self):
        cases = [{k: v for k, v in USER.items() if k != "clientId"},
                 USER | {"clientId": None}, USER | {"clientId": "other"},
                 {k: v for k, v in USER.items() if k != "clientId"} | {"clientUserMessageId": MESSAGE},
                 USER | {"type": "agentMessage"}, USER | {"type": "assistantMessage"},
                 USER | {"type": "queuedSubmission"},
                 {k: v for k, v in USER.items() if k != "content"} | {"input": [ITEM]},
                 USER | {"content": []}, USER | {"content": ITEM},
                 USER | {"content": [ITEM, ITEM]},
                 USER | {"content": [ITEM, {"type": "image", "url": "https://example.com/a.png"}]},
                 USER | {"content": [ITEM | {"text": LINE + " "}]},
                 USER | {"content": [ITEM | {"type": "other"}]},
                 USER | {"content": [ITEM | {"extra": True}]},
                 USER | {"content": [ITEM | {"text_elements": [{}]}]},
                 USER | {"content": [ITEM | {"text_elements": None}]}]
        for item in cases:
            with self.subTest(item=item):
                self.check(None, turns([{"id": "turn-1", "items": [item]}]))

    def test_shared_budget_and_late_answer(self):
        def run(deadline, expected):
            sock = self.serve(self.listener)
            self.now, self.tick = 100, 1
            thread = {"id": "main", "ephemeral": False, "path": str(self.path),
                      "status": {"type": "active"}}
            self.chunks += [frame({"id": 2, "result": {"thread": thread}}), turns([TURN])]
            self.assertIs(self.seen("acme", "main", LINE, MESSAGE, deadline=deadline), expected)
            self.assertEqual(sock.fileno(), -1)

        run(112, True)
        self.assertEqual(self.exchanges[-2:], [("send", 3), ("recv", 2)])
        run(111, None)
        self.assertEqual(self.exchanges[-2:], [("send", 2), ("recv", 1)])
        run(110, None)
        self.assertEqual(self.exchanges[-1], ("send", 1))

    def new_launch(self):
        receipt = codex.prepare("acme", self.root, None)
        codex.capture(receipt, self.event)
        token = json.loads(receipt.read_text())["launch"]
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": token}))

    def check_changed(self, stage, change, expected=None):
        read = codex.Client.thread_activity
        call_rpc = codex.Client.call
        close = codex.Client.close

        def after_read(client, thread, rollout):
            status = read(client, thread, rollout)
            change()
            return status

        def after_list(client, method, params=None, **kwargs):
            reply = call_rpc(client, method, params, **kwargs)
            if method == "thread/turns/list":
                change()
            return reply

        def during_close(client):
            change()
            close(client)

        target, replacement = {
            "before_read": ("thread_activity", after_read),
            "after_reply": ("call", after_list),
            "during_close": ("close", during_close),
        }[stage]
        with patch.object(codex.Client, target, replacement):
            self.check(expected, turns([TURN]),
                       packets=[READ] if stage == "before_read" and expected is None else [READ, LIST])

    def test_ordinary_updates(self):
        def edit():
            config.update_session("acme", title="Edited")
            config.update_session("acme", codex.reconcile)
            with self.path.open("a") as out:
                out.write("{}\n")

        self.check_changed("after_reply", edit, expected=True)

    def test_changed_identity_before_read_and_after_reply(self):
        for stage in ("before_read", "after_reply", "during_close"):
            seat, saved = self.seat.read_bytes(), self.receipt.read_bytes()
            header, conn = self.path.read_bytes(), self.connection.read_text()

            def restore():
                self.seat.write_bytes(seat)
                self.receipt.write_bytes(saved)
                self.path.write_bytes(header)
                self.connection.write_text(conn)
                self.now = 100

            def replace_socket():
                os.unlink(self.sock)
                self.listener = self.enterContext(socket.socket(socket.AF_UNIX))
                self.listener.bind(self.sock)
                self.listener.listen()

            def replace_rollout():
                self.path.unlink()
                self.path.write_bytes(header)

            changes = [
                ("switch", lambda: config.update_session("acme", conversation="side")),
                ("new_launch", self.new_launch),
                ("receipt_gone", self.receipt.unlink),
                ("rollout_replaced", replace_rollout),
                ("socket_replaced", replace_socket),
                ("expired", lambda: setattr(self, "now", 112)),
            ]
            for label, change in changes:
                with self.subTest(stage=stage, change=label):
                    self.check_changed(stage, change)
                    restore()


if __name__ == "__main__":
    unittest.main()

"""A fresh seat may read only its launch's own main thread."""
import json
import os
import socket
import unittest
from unittest.mock import DEFAULT, call, patch

from test_codex_client_deadline import LocalPeer, frame, unframe
from test_codex_main_target import FreshStart
from agentkit import config, harness, look
from agentkit.harness import codex


class MainActivity(LocalPeer, FreshStart):
    def setUp(self):
        super().setUp()
        self.activity = harness.load("codex").main_activity

    def answer(self, thread):
        sock = self.serve(self.listener)
        reply = {"id": thread, "ephemeral": False, "path": str(self.path), "status": {"type": "idle"}}
        self.chunks.append(frame({"id": 2, "result": {"thread": reply}}))
        result = self.activity("acme", "main", deadline=112)
        self.assertEqual(sock.fileno(), -1)
        self.assertEqual([unframe(packet) for packet in self.sent[3:]], [
            {"id": 2, "method": "thread/read", "params": {"threadId": "main", "includeTurns": False}}])
        return result

    def test_fresh_start(self):
        with patch.object(codex.Client, "main_target", wraps=codex.Client.main_target) as observe:
            self.assertEqual(self.answer("main"), "idle")
        self.assertEqual(observe.call_args_list, [call("acme", "main", deadline=112)] * 3)

    def test_side_reply(self):
        self.assertIsNone(self.answer("side"))

    def test_switch_during_close(self):
        close = codex.Client.close

        def switch(client):
            config.update_session("acme", conversation="side")
            close(client)

        with patch.object(codex.Client, "close", switch):
            self.assertIsNone(self.answer("main"))

    def test_unknown_before_connect(self):
        with patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
            self.assertIsNone(harness.load("claude").main_activity("acme", "main"))
            self.assertIsNone(self.activity("acme", "side"))
            self.assertIsNone(self.activity("acme", "main", deadline=100))
            with codex._locked_receipt(self.receipt) as receipt:
                receipt["event"] = self.event | {"source": "resume"}
            self.assertIsNone(self.activity("acme", "main"))
            with codex._locked_receipt(self.receipt) as receipt:
                receipt["event"] = self.event
            config.update_session("acme", conversation="main", id_source=codex.SOURCE,
                                  transcript=str(self.path))
            self.assertIsNone(self.activity("acme", "main"))
            connect.assert_not_called()

    def test_unavailable(self):
        with patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
            client = connect.return_value
            client.thread_activity.side_effect = [None, config.Error("offline")]
            for _ in range(2):
                self.assertIsNone(self.activity("acme", "main"))
            self.assertEqual(client.close.call_count, 2)
            connect.side_effect = ConnectionRefusedError
            self.assertIsNone(self.activity("acme", "main"))

    def check_change(self, change, restore=None, expected=None):
        def changed(*args, **kwargs):
            change()
            return DEFAULT

        for stage in ("connect", "read"):
            with self.subTest(stage=stage), look.one_look(), \
                    patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
                config.session_record("acme")
                client = connect.return_value
                read = client.thread_activity
                read.return_value = "active"
                transition = connect if stage == "connect" else read
                transition.side_effect = changed
                self.assertEqual(self.activity("acme", "main", deadline=112), expected)
                connect.assert_called_once_with(self.sock, deadline=112)
                if stage == "connect" and expected is None:
                    read.assert_not_called()
                else:
                    read.assert_called_once_with("main", self.path)
                client.close.assert_called_once_with()
            if restore:
                restore()

    def test_ordinary_updates(self):
        seat, saved = self.seat.read_bytes(), self.receipt.read_bytes()

        def edit():
            config.update_session("acme", title="Edited")
            config.update_session("acme", codex.reconcile)
            with codex._locked_receipt(self.receipt) as receipt:
                receipt["skipped_questions"] = ["shape"]
            with self.path.open("a") as out:
                out.write("{}\n")

        def restore():
            self.seat.write_bytes(seat)
            self.receipt.write_bytes(saved)

        self.check_change(edit, restore, expected="active")

    def test_switch(self):
        seat = json.loads(self.seat.read_text())
        self.check_change(lambda: self.seat.write_text(json.dumps(seat | {"conversation": "other"})),
                          lambda: self.seat.write_text(json.dumps(seat)))
        self.check_change(lambda: config.update_session("acme", orchestrator="opus"),
                          lambda: self.seat.write_text(json.dumps(seat)))

    def test_new_launch(self):
        def launch():
            receipt = codex.prepare("acme", self.root, None)
            codex.capture(receipt, self.event)
            token = json.loads(receipt.read_text())["launch"]
            self.connection.write_text(json.dumps({"socket": self.sock, "launch": token}))

        self.check_change(launch)

    def test_socket(self):
        def bind():
            listener = self.enterContext(socket.socket(socket.AF_UNIX))
            listener.bind(self.sock)
            listener.listen()

        def replace():
            os.unlink(self.sock)
            bind()

        self.check_change(lambda: os.unlink(self.sock), bind)
        self.check_change(replace)
        connection = self.connection.read_text()
        self.check_change(self.connection.unlink, lambda: self.connection.write_text(connection))
        other = self.sock + ".new"
        self.enterContext(socket.socket(socket.AF_UNIX)).bind(other)
        changed = json.dumps(json.loads(connection) | {"socket": other})
        self.check_change(lambda: self.connection.write_text(changed),
                          lambda: self.connection.write_text(connection))

    def test_rollout(self):
        header = self.path.read_bytes()
        moved = self.root / "moved"

        def replace():
            self.path.unlink()
            self.path.write_bytes(header)

        self.check_change(lambda: self.path.rename(moved), lambda: moved.rename(self.path))
        self.check_change(replace)
        self.check_change(lambda: self.path.write_bytes(b" " + header), lambda: self.path.write_bytes(header))
        self.check_change(self.link.unlink, lambda: self.link.symlink_to(self.path.parent))

    def test_withdrawn_receipt(self):
        saved = self.receipt.read_bytes()
        self.check_change(self.receipt.unlink, lambda: self.receipt.write_bytes(saved))

    def test_expiry(self):
        self.check_change(lambda: setattr(self, "now", 112), lambda: setattr(self, "now", 100))


if __name__ == "__main__":
    unittest.main()

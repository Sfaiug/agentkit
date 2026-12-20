"""A local WebSocket peer, stepped synchronously so the test clock owns every delay."""
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config
from agentkit.harness import codex


def frame(value):
    data = value if isinstance(value, bytes) else json.dumps(value).encode()
    head = bytes([129, len(data)]) if len(data) < 126 else (
        bytes([129, 126]) + len(data).to_bytes(2, "big"))
    return head + data


def unframe(packet):
    size, start = packet[1] & 127, 2
    if size == 126:
        size, start = int.from_bytes(packet[2:4], "big"), 4
    mask, payload = packet[start:start + 4], packet[start + 4:start + 4 + size]
    return json.loads(bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload)))


READY = frame({"id": 1, "result": {}})
ANSWER = frame({"id": 2, "result": {"thread": {}}})


class LocalPeer:
    def setUp(self):
        super().setUp()
        self.now = 100
        self.enterContext(patch.object(codex, "time")).monotonic.side_effect = lambda: self.now

    def serve(self, server):
        self.sent, self.chunks, self.exchanges = [], [READY], []
        self.tick = 0

        class Local(socket.socket):
            def record(sock, action):
                self.exchanges.append((action, sock.gettimeout()))
                self.now += self.tick

            def connect(sock, path):
                sock.record("connect")
                super().connect(path)
                self.peer = self.enterContext(server.accept()[0])

            def sendall(sock, data):
                sock.record("send")
                super().sendall(data)
                packet = self.peer.recv(len(data), socket.MSG_WAITALL)
                self.sent.append(packet)
                if packet.startswith(b"GET "):
                    key = packet.split(b"Sec-WebSocket-Key: ")[1].splitlines()[0]
                    accept = base64.b64encode(hashlib.sha1(
                        key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
                    self.chunks[:0] = [b"HTTP/1.1 101 Switching Protocols\r\n",
                                       b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n"]

            def recv(sock, size):
                sock.record("recv")
                if not self.chunks:
                    self.peer.shutdown(socket.SHUT_WR)
                elif chunk := self.chunks.pop(0):
                    self.peer.sendall(chunk)
                else:
                    raise TimeoutError
                return super().recv(size)

        sock = self.enterContext(Local(socket.AF_UNIX))
        self.enterContext(patch.object(codex, "socket", AF_UNIX=socket.AF_UNIX,
                                       socket=lambda family: sock))
        return sock


class Deadline(LocalPeer, unittest.TestCase):
    def setUp(self):
        super().setUp()
        server = self.enterContext(socket.socket(socket.AF_UNIX))
        self.path = str(Path(self.enterContext(tempfile.TemporaryDirectory())) / "acme")
        server.bind(self.path)
        server.listen()
        self.sock = self.serve(server)

    def test_setup_calls_and_control_frames_share_one_budget(self):
        self.tick = 1
        client = codex.Client(self.path, deadline=114)
        self.chunks += [frame({"method": "event"}) + b'\x01\x01{\x89\x01?',
                        bytes([128, len(ANSWER) - 3]) + ANSWER[3:]]
        self.assertEqual(client.call("thread/read"), {"thread": {}})
        self.assertEqual(self.sent[-1][0], 138)  # pong
        self.assertEqual([limit for _, limit in self.exchanges], list(range(14, 3, -1)))
        self.now = 114
        with self.assertRaises(TimeoutError):
            client.call("thread/read")
        client.close()
        self.assertEqual(len(self.exchanges), 11)
        self.assertEqual(self.peer.recv(1, socket.MSG_DONTWAIT), b"")

    def test_expired_before_connect(self):
        with self.assertRaises(TimeoutError):
            codex.Client(self.path, deadline=100)
        self.assertEqual(self.exchanges, [])
        self.assertEqual(self.sock.fileno(), -1)

    def test_expiry_after_connect_closes_before_upgrade(self):
        self.tick = 1
        with self.assertRaises(TimeoutError):
            codex.Client(self.path, deadline=101)
        self.assertEqual(self.exchanges, [("connect", 1)])
        self.assertEqual(self.peer.recv(1, socket.MSG_DONTWAIT), b"")

    def test_expiry_during_initialized_write_closes_socket(self):
        self.tick = 1
        with self.assertRaises(TimeoutError):
            codex.Client(self.path, deadline=107)
        self.assertEqual(self.exchanges[-1], ("send", 1))
        self.assertEqual(self.sock.fileno(), -1)

    def test_expiry_during_encoding_sends_nothing(self):
        client = codex.Client(self.path, deadline=101)
        sent = self.sent.copy()

        def encode(value):
            self.now = 101
            return json.dumps(value)

        with patch.object(codex, "json", dumps=encode), self.assertRaises(TimeoutError):
            client.call("thread/read")
        self.assertEqual(self.sent, sent)

    def test_expiry_while_setting_timeout_sends_nothing(self):
        client = codex.Client(self.path, deadline=101)
        sent = self.sent.copy()
        settimeout = self.sock.settimeout

        def delayed(seconds):
            settimeout(seconds)
            self.now = 101

        with patch.object(self.sock, "settimeout", delayed), self.assertRaises(TimeoutError):
            client.call("thread/read")
        self.assertEqual(self.sent, sent)
        self.assertEqual(self.sock.gettimeout(), 15)

    def test_late_decoded_reply_already_in_buffer(self):
        self.chunks = [READY + ANSWER]
        client = codex.Client(self.path, deadline=101)

        def decode(data, **strict):
            message = json.loads(data, **strict)
            self.now = 101
            return message

        with patch.object(codex, "json", loads=decode, dumps=json.dumps), \
                self.assertRaises(TimeoutError):
            client.call("thread/read")

    def test_shorter_socket_timeout_and_default_rpc_limit(self):
        client = codex.Client(self.path, deadline=200)
        self.assertEqual({limit for _, limit in self.exchanges}, {15})
        client.socket.settimeout(.25)
        self.chunks += [b"\x89\x00", ANSWER]
        self.assertEqual(client.call("thread/read"), {"thread": {}})
        self.assertEqual([limit for _, limit in self.exchanges[-4:]], [.25] * 4)
        self.assertEqual(client.socket.gettimeout(), .25)
        client.socket.settimeout(15)
        self.tick = 5
        self.chunks += [frame({"method": "event"}), frame({"id": 3, "result": {}})]
        with self.assertRaises(TimeoutError):
            client.call("thread/read")
        self.assertEqual([limit for _, limit in self.exchanges[-3:]], [15, 10, 5])

    def test_expiry_after_receive_rejects_result(self):
        client = codex.Client(self.path)
        self.chunks.append(ANSWER)
        receive = client.receive

        def delayed():
            message = receive()
            self.now = 115
            return message

        with patch.object(client, "receive", delayed), self.assertRaises(TimeoutError):
            client.call("thread/read")

    def test_next_call_can_finish_a_frame_started_at_the_previous_deadline(self):
        client = codex.Client(self.path)
        self.chunks += [ANSWER[:3], ANSWER[3:], frame({"id": 3, "result": {"thread": "acme"}})]
        self.tick = 7.5  # send and first read use the whole RPC budget
        with self.assertRaises(TimeoutError):
            client.call("thread/read")
        self.tick = 0
        self.assertEqual(client.call("thread/read"), {"thread": "acme"})

    def test_shorter_receive_timeout_preserves_partial_notification(self):
        self.sock.settimeout(1)
        client = codex.Client(self.path, deadline=105)
        event = frame({"method": "event"})
        self.chunks += [event[:3], None, event[3:]]
        with self.assertRaises(TimeoutError):
            client.receive()
        self.assertEqual(client.receive(), {"method": "event"})
        self.assertEqual({limit for _, limit in self.exchanges}, {1})

    def test_invalid_initialize_closes_socket(self):
        self.chunks = [frame([])]
        with self.assertRaises(config.Error):
            codex.Client(self.path)
        self.assertEqual(self.sock.fileno(), -1)

    def test_ambiguous_messages_are_invalid(self):
        client = codex.Client(self.path)
        for raw in (b'{"thread":{"id":"other","id":"main"}}', b'{"at":NaN}', b'{"at":Infinity}',
                    b'{"at":-Infinity}', b'{"id":"main","thread":{"id":"main","at":1.5}}'):
            self.chunks.append(bytes([129, len(raw)]) + raw)
        for _ in range(4):
            with self.assertRaises(config.Error):
                client.receive()
        # The same key in two objects is no repeat.
        self.assertEqual(client.receive(), {"id": "main", "thread": {"id": "main", "at": 1.5}})

    def test_invalid_replies_and_eof(self):
        client = codex.Client(self.path)
        for serial, fields in enumerate((None, {}, {"result": None}, {"result": []},
                                         {"error": None, "result": {}},
                                         {"error": {"message": "failed"}}), 2):
            with self.subTest(fields=fields), self.assertRaises(config.Error):
                self.chunks.append(frame([] if fields is None else {"id": serial, **fields}))
                client.call("thread/read")
        with self.assertRaises(config.Error):
            client.call("thread/read")

    def test_thread_activity(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(strict=True)
        rollout = root / "rollout-a.jsonl"
        other = root / "rollout-b.jsonl"
        rollout.write_text("{}\n")
        other.write_text("{}\n")
        link = root / "link.jsonl"
        link.symlink_to(rollout)
        dir_link = root / "dir-link"
        dir_link.symlink_to(root)
        hardlink = root / "hard.jsonl"
        os.link(rollout, hardlink)
        broken = root / "broken.jsonl"
        broken.symlink_to(root / "missing.jsonl")
        loop = root / "loop.jsonl"
        loop.symlink_to(loop)
        fifo = root / "fifo"
        os.mkfifo(fifo)

        client = codex.Client(self.path, deadline=200)
        base = {"id": "main", "ephemeral": False, "path": str(rollout), "status": {"type": "idle"}}

        def answer(fields):
            self.chunks.append(frame({"id": client.serial + 1, **fields}))

        # Idle after interleaved event/ping, plus active through file and directory symlinks.
        sent = len(self.sent)
        self.chunks += [frame({"method": "event"}), b"\x89\x00"]
        answer({"result": {"thread": base}})
        self.assertEqual(client.thread_activity("main", rollout), "idle")
        self.assertEqual(unframe(self.sent[sent]), {
            "id": 2, "method": "thread/read", "params": {"threadId": "main", "includeTurns": False}})
        self.assertEqual(len(self.sent), sent + 2)  # request + pong
        self.assertEqual(self.sent[-1][0], 138)
        for path in (link, dir_link / rollout.name):
            sent = len(self.sent)
            answer({"result": {"thread": base | {
                "path": str(path), "status": {"type": "active", "activeFlags": ["waiting"]}}}})
            self.assertEqual(client.thread_activity("main", rollout), "active")
            self.assertEqual(len(self.sent), sent + 1)
            self.assertEqual(unframe(self.sent[-1]), {
                "id": client.serial, "method": "thread/read",
                "params": {"threadId": "main", "includeTurns": False}})

        # Another rollout file under the same thread ID is unknown for rollout, active for itself.
        same_id_other_file = base | {"path": str(other), "status": {"type": "active"}}
        answer({"result": {"thread": same_id_other_file}})
        self.assertIsNone(client.thread_activity("main", rollout))
        answer({"result": {"thread": same_id_other_file}})
        self.assertEqual(client.thread_activity("main", other), "active")
        answer({"result": {"thread": base | {"path": str(hardlink)}}})
        self.assertIsNone(client.thread_activity("main", rollout))

        # Malformed, missing, conflicting, and error replies give None without closing.
        bad_threads = [{k: v for k, v in base.items() if k != key} for key in base]
        bad_threads.extend(base | change for change in (
            {"id": "side"}, {"id": 1}, {"ephemeral": True}, {"ephemeral": 0}, {"ephemeral": None},
            {"status": "idle"}, {"status": None}, {"status": {}},
            {"status": {"type": "notLoaded"}}, {"status": {"type": "systemError"}},
            {"path": os.path.relpath(rollout)}, {"path": ""}, {"path": None}, {"path": 1},
            {"path": str(root / "missing.jsonl")}, {"path": str(broken)}, {"path": str(loop)},
            {"path": str(rollout) + "\x00"}, {"path": str(root)}, {"path": str(fifo)},
            {"path": f"{rollout}/"}, {"path": f"{rollout}/."},
            {"path": f"{link}/"}, {"path": f"{link}/."},
            {"path": f"{rollout}/./../{rollout.name}"},
            {"path": f"{root}/missing/../{rollout.name}"}))
        bad_replies = [
            {}, {"result": {}}, {"result": {"thread": None}}, {"result": {"thread": []}},
            {"result": []}, {"error": {"message": "not found"}},
            {"error": None, "result": {"thread": base}},
            *({"result": {"thread": thread}} for thread in bad_threads)]
        for fields in bad_replies:
            with self.subTest(fields=fields):
                answer(fields)
                self.assertIsNone(client.thread_activity("main", rollout))
        # Duplicate keys in JSON stay invalid through Client.receive's strict parser.
        raw = (f'{{"id":{client.serial + 1},"result":{{"thread":{{"id":"other","id":"main",'
               f'"ephemeral":false,"path":{json.dumps(str(rollout))},'
               f'"status":{{"type":"idle"}}}}}}}}').encode()
        self.chunks.append(frame(raw))
        self.assertIsNone(client.thread_activity("main", rollout))

        # Invalid caller inputs send nothing.
        sent = len(self.sent)
        for bad_args in (("", rollout), (None, rollout), ("main\x00", rollout),
                         ("main", str(rollout)), ("main", Path(os.path.relpath(rollout))),
                         ("main", link), ("main", root / "missing.jsonl"), ("main", root),
                         ("main", fifo), ("main", root / ".." / root.name / rollout.name)):
            with self.subTest(bad_args=bad_args):
                self.assertIsNone(client.thread_activity(*bad_args))
        self.assertEqual(len(self.sent), sent)

        # Expiry before the call, during the call, on recv timeout, and during the final path check.
        client.deadline = self.now
        self.assertIsNone(client.thread_activity("main", rollout))
        self.assertEqual(len(self.sent), sent)

        self.tick = 1
        client.deadline = self.now + 1
        self.assertIsNone(client.thread_activity("main", rollout))
        self.tick = 0

        client.deadline = self.now + 10
        self.chunks.append(None)
        self.assertIsNone(client.thread_activity("main", rollout))

        original_resolve = Path.resolve
        for offset, advance in ((5, 5), (None, 15), (100, 15)):
            saved_deadline = None if offset is None else self.now + offset
            with self.subTest(offset=offset, advance=advance):
                client.deadline = saved_deadline
                answer({"result": {"thread": base | {"path": str(link), "status": {"type": "active"}}}})

                def slow_resolve(path, strict=False):
                    resolved = original_resolve(path, strict=strict)
                    if path == link:
                        self.now += advance
                    return resolved

                with patch.object(Path, "resolve", slow_resolve):
                    self.assertIsNone(client.thread_activity("main", rollout))
                self.assertEqual(client.deadline, saved_deadline)

        # Unavailable server (EOF) gives None and leaves the connection owned by the caller.
        client.deadline = None
        self.chunks.clear()
        self.assertIsNone(client.thread_activity("main", rollout))
        self.assertNotEqual(client.socket.fileno(), -1)
        client.close()
        self.assertEqual(client.socket.fileno(), -1)


if __name__ == "__main__":
    unittest.main()

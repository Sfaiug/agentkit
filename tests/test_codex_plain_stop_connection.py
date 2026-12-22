"""A seat launched with the old shell Stop hook can still prove its own bare socket."""
import base64
from concurrent.futures import ThreadPoolExecutor
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS)]
from agentkit import config, lifecycle
from agentkit.harness import codex
import test_codex_guard_launch

PLAIN = ["bash", str(TESTS.parent / codex.SEAT_STATE)]
WRAPPED = [sys.executable, str(TESTS.parent / "tools/codex-seat.py"), "stop"]


class PlainStopConnection(unittest.TestCase):
    def setUp(self):
        remote = test_codex_guard_launch.make_remote()
        remote.setUp()
        self.addCleanup(remote.doCleanups)
        self.receipt = codex.prepare("acme-seat", remote.cwd, None)
        self.record = config.session_records()["acme-seat"]
        self.before = self.receipt.read_bytes()
        home = codex.remote_home(codex.read(self.record)["remote"])
        home.mkdir()
        self.fact = config.STATE / "hook-acme-seat.json"
        self.env = {**os.environ, "CODEX_HOME": str(home), codex.CAPTURE_ENV: str(self.receipt)}
        # This process is the app server. Its child runs the registered command.
        self.server = self.enterContext(socket.socket(socket.AF_UNIX))
        self.sock = str(remote.root / "acme.sock")
        self.server.bind(self.sock)
        self.server.listen()
        self.server.settimeout(15)
        self.connection = home / "connection.json"
        self.bare = json.dumps({"socket": self.sock})
        self.connection.write_text(self.bare)

    def stop(self, command=PLAIN, *, event="Stop", **extra):
        self.fact.unlink(missing_ok=True)
        payload = {"hook_event_name": "Stop", "session_id": "acme-thread",
                   "last_assistant_message": "Done.", "stop_hook_active": False, **extra}
        proc = subprocess.run(command, env=self.env, input=json.dumps(payload), text=True,
                              capture_output=True, timeout=20)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        actual = json.loads(self.fact.read_text())["event"] if self.fact.exists() else None
        self.assertEqual(actual, event)

    def assert_no_connection(self):
        timeout = self.server.gettimeout()
        self.server.setblocking(False)
        try:
            with self.assertRaises(BlockingIOError):
                self.server.accept()
        finally:
            self.server.settimeout(timeout)

    def assert_unproven(self):
        self.assertEqual(self.receipt.read_bytes(), self.before)
        self.assertIsNone(codex.connection_socket(self.record))
        self.assertEqual(codex.connection_socket(self.record, allow_untagged=True), self.sock)

    def test_only_a_main_stop_of_the_caller_proves_the_socket(self):
        self.stop(event=None, transcript_path=None)
        self.stop(event=None, agent_id="acme-agent")
        self.assert_no_connection()
        self.assert_unproven()

        # The socket belongs to an ancestor, but another process actually launched the script.
        self.stop([sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:], check=True)",
                   *PLAIN])
        self.assert_unproven()

        # A long-lived seat can outlive its model's entry in the config.
        config.update_session("acme-seat", orchestrator="acme-gone")
        self.env["SECONDS"] = str(codex.HOOK_TIMEOUT)
        self.stop()
        self.assertEqual(self.receipt.read_bytes(), self.before)
        self.assertEqual(self.connection.read_text(), self.bare)
        self.assertEqual(codex.connection_socket(self.record), self.sock)

    def test_delayed_stop_cannot_adopt_a_replacement(self):
        other = self.sock + ".new"
        listen = """import socket, sys
s = socket.socket(socket.AF_UNIX)
s.bind(sys.argv[1])
s.listen()
print("ready", flush=True)
sys.stdin.read()
"""
        with subprocess.Popen([sys.executable, "-c", listen, other], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as replacement:
            self.assertTrue(replacement.stdout.readline())
            self.connection.write_text(json.dumps({"socket": other}))
            self.stop()
            self.assertIsNone(codex.connection_socket(self.record))
        self.connection.write_text(self.bare)
        self.assert_unproven()

    def test_wrapped_stop_never_retries_a_refused_handshake(self):
        def refuse():
            conn, _ = self.server.accept()
            with conn:
                self.assertTrue(conn.recv(4096))
                conn.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

        with ThreadPoolExecutor(1) as pool:
            served = pool.submit(refuse)
            self.stop(WRAPPED)
            served.result()
        self.assert_no_connection()
        self.assert_unproven()

    def serve_websocket(self):
        conn, _ = self.server.accept()
        with conn, conn.makefile("rb") as wire:
            conn.settimeout(4)
            headers = {}
            self.assertTrue(wire.readline().startswith(b"GET "))
            while line := wire.readline().strip():
                key, value = line.split(b":", 1)
                headers[key.lower()] = value.strip()
            accept = base64.b64encode(hashlib.sha1(
                headers[b"sec-websocket-key"] + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: "
                         + accept + b"\r\n\r\n")
            while head := wire.read(2):
                size = head[1] & 127
                if size == 126:
                    size = int.from_bytes(wire.read(2), "big")
                mask = wire.read(4)
                msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(wire.read(size))))
                if "id" in msg:
                    raw = json.dumps({"id": msg["id"], "result": {"data": []}}).encode()
                    conn.sendall(bytes([129, len(raw)]) + raw)

    def test_wrapped_only_proves_a_main_seat_stop(self):
        for marker in ({"agent_id": "acme-child"}, {"agentId": "acme-child"},
                       {"agent_type": "worker"}, {"agentType": "worker"},
                       {"subagentType": "worker"}, {"subagent_type": "worker"},
                       {"agent_id": ""}, {"agent_id": 0}, {"subagent_type": False}):
            with self.subTest(marker=marker):
                self.stop(WRAPPED, event=None, **marker)
        for override in ({"AK_RUN_ROLE": "worker"}, {"AGENTKIT_SESSION": ""},
                         {"AGENTKIT_SESSION": ".."}, {"AGENTKIT_SESSION": "a/b"}):
            with self.subTest(override=override):
                saved = self.env.copy()
                self.env.update(override)
                try:
                    self.stop(WRAPPED, event=None)
                finally:
                    self.env = saved
        self.assert_no_connection()
        self.assert_unproven()

        # Explicit null agent_id is the seat's own Stop, matching hooks/sub-agent.jq.
        with ThreadPoolExecutor(1) as pool:
            served = pool.submit(self.serve_websocket)
            self.stop(WRAPPED, agent_id=None)
            served.result()
        self.assertEqual(codex.connection_socket(self.record), self.sock)

    def test_subagent_matches_jq_rule(self):
        rule = str(TESTS.parent / "hooks/sub-agent.jq")
        samples = [{}, {"agent_id": None}, {"agent_id": False}, {"subagent_type": False},
                   {"agent_id": ""}, {"agent_id": 0}, {"agent_id": "acme-child"},
                   {"agentId": "c"}, {"agent_type": "w"}, {"agentType": "w"},
                   {"subagentType": "w"}, {"subagent_type": "w"},
                   {"agent_id": False, "agentType": "w"}]
        for sample in samples:
            with self.subTest(sample=sample):
                jq = subprocess.run(["jq", "-e", "-f", rule], input=json.dumps(sample), text=True,
                                    capture_output=True, timeout=5)
                self.assertEqual(lifecycle.subagent(sample), jq.returncode == 0)

    def test_an_adopted_hook_does_not_prove_its_new_parent(self):
        # Release the script only after the old server has exited. Even bash's
        # initial $PPID then names this server, whether the hook kept its session or started one.
        prctl = ctypes.CDLL(None).prctl
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)  # PR_SET_CHILD_SUBREAPER
        self.addCleanup(prctl, 36, 0, 0, 0, 0)
        launch = """import os, sys
child = os.fork()
if child:
    print(child)
else:
    if sys.argv.pop(1) == "new":
        os.setsid()
    os.read(0, 1)
    os.execvp(sys.argv[1], sys.argv[1:])
"""
        for session in ("kept", "new"):
            self.fact.unlink(missing_ok=True)
            with subprocess.Popen([sys.executable, "-c", launch, session, *PLAIN], env=self.env,
                                  start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as old:
                self.assertEqual(old.wait(timeout=20), 0)
                pid, _ = old.communicate(b' {"hook_event_name":"Stop"}', timeout=20)
            self.assertEqual(os.waitpid(int(pid), 0)[1], 0)
            self.assertEqual(json.loads(self.fact.read_text())["event"], "Stop")
            self.assert_unproven()

    def test_only_a_bare_connection_with_a_capture_is_tried(self):
        for extra in ({"launch": self.record["codex_launch"]}, {"other": True}):
            self.connection.write_text(json.dumps({"socket": self.sock, **extra}))
            self.stop()
        self.connection.write_text(self.bare)
        del self.env[codex.CAPTURE_ENV]
        self.stop()
        self.assert_no_connection()
        self.assert_unproven()

    def test_missing_blocked_or_damaged_evidence_leaves_the_stop(self):
        for path in (self.connection, self.receipt):
            with self.subTest(path=path):
                before = path.read_bytes()
                path.unlink()
                self.stop()
                self.assertFalse(path.exists())
                os.mkfifo(path)
                self.stop()
                path.unlink()
                path.write_text("{")
                self.stop()
                self.assertEqual(path.read_text(), "{")
                path.write_bytes(before)
                self.assert_unproven()
        with self.receipt.open() as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.stop()
        self.assert_unproven()

    def test_both_evidence_reads_are_nonblocking(self):
        modes, read = {}, codex._bounded_read

        def observe(fh):
            modes[Path(fh.name)] = os.get_blocking(fh.fileno())
            return read(fh)

        with (patch.dict(os.environ, self.env), patch.object(codex, "_bounded_read", observe),
              patch.object(codex, "_peer_is_ancestor", return_value=True)):
            codex.plain_stop(os.getpid(), os.getppid())
        self.assertEqual(modes, {self.connection: False, self.receipt: False})

    def test_deadline_covers_adapter_load_and_publication_after_bookkeeping(self):
        marker = self.fact.with_suffix(".seen")
        with (Path(self.env["HOME"]) / "sitecustomize.py").open("a") as setup:
            setup.write(f"""
import signal, sys
def stalled(*args, **kwargs):
    Path({str(marker)!r}).write_bytes(Path({str(self.fact)!r}).read_bytes())
    signal.pause()
class SlowAdapter:
    def find_spec(self, fullname, *args):
        if fullname == "agentkit.harness.codex":
            stalled()
if os.environ.get("ACME_SLOW_IMPORT"):
    sys.meta_path.insert(0, SlowAdapter())
else:
    os.setxattr = stalled
""")
        for slow_import in ("", "yes"):
            self.env["ACME_SLOW_IMPORT"] = slow_import
            self.stop()
            self.assertEqual(marker.read_bytes(), self.fact.read_bytes())
            marker.unlink()
            self.assert_unproven()


if __name__ == "__main__":
    unittest.main()

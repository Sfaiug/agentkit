"""A Codex app server publishes its receipt's launch beside its socket; lookups verify it."""
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(TESTS))
from agentkit import config
from agentkit.harness import codex
import test_codex_remote

IN_FLIGHT = {"thread/backgroundTerminals/list": {
    "data": [{"processId": "41", "command": "acme-task"}], "nextCursor": None}}


def make_remote():
    class _Remote(test_codex_remote.Remote):
        def runTest(self):
            pass
    return _Remote()


def lock_held(home):
    with home.with_suffix(".lock").open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fh, fcntl.LOCK_UN)
        return False


class GuardLaunch(unittest.TestCase):
    def setUp(self):
        self.remote = make_remote()
        self.remote.setUp()
        self.addCleanup(self.remote.doCleanups)

    def pause_tui_before_session_start(self, gate):
        # Hold the fake TUI before it opens WebSocket / SessionStart, publishing its PID atomically.
        self.remote.fake("codex", f"""import os, sys, time
from pathlib import Path
if '--remote' in sys.argv[1:]:
    gate = Path({str(gate)!r})
    part = gate.with_suffix('.pid')
    part.write_text(str(os.getpid()))
    part.replace(gate.with_suffix('.waiting'))
    while not gate.exists():
        time.sleep(.05)
""" + test_codex_remote.FAKE)

    def test_publishes_receipt_launch_before_session_start_and_tears_down_before_capture(self):
        gate = self.remote.root / "release-tui"
        self.pause_tui_before_session_start(gate)
        first_receipt = codex.prepare("acme-seat", self.remote.cwd, None)
        first_record = config.session_records()["acme-seat"]
        # Even if prepare already published another launch on the seat, serve uses its receipt.
        second_receipt = codex.prepare("acme-seat", self.remote.cwd, None)
        second_record = config.session_records()["acme-seat"]
        self.assertNotEqual(first_record["codex_launch"], second_record["codex_launch"])
        self.assertTrue(second_receipt.exists())

        proc, home, _ = self.remote.start(receipt=first_receipt, ready=False)
        self.remote.wait_for(lambda: gate.with_suffix(".waiting").exists())
        self.assertTrue((home / "connection.json").exists())
        self.assertTrue(lock_held(home))
        self.assertIsNone(codex.read(first_record).get("event"))
        self.assertIsNone(codex.conversation(first_record))
        self.assertFalse((home / "fake-tui.json").exists())

        server = json.loads((home / "fake-server.json").read_text())
        expected_sock = server["argv"][server["argv"].index("--listen") + 1].removeprefix("unix://")
        published = json.loads((home / "connection.json").read_text())
        self.assertEqual(published, {"socket": expected_sock,
                                     "launch": first_record["codex_launch"]})
        self.assertEqual(codex.connection_socket(first_record), expected_sock)
        self.assertIsNone(codex.connection_socket(second_record))

        # Teardown before SessionStart/capture still stops server and TUI and drops connection.json.
        tui_pid = int(gate.with_suffix(".waiting").read_text())
        subprocess.run(["tmux", "-L", "agentkit-test", "kill-session", "-t", "=acme-seat:"],
                       check=True)
        proc.wait(timeout=10)
        self.remote.wait_for(lambda: not (home / "connection.json").exists())
        self.assertFalse(lock_held(home))
        self.assertIsNone(codex.connection_socket(first_record))
        for pid in (server["pid"], tui_pid):
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_prepared_resume_cannot_use_old_tagged_connection_and_tears_down_after_retire(self):
        (self.remote.root / "in-flight.json").write_text(json.dumps(IN_FLIGHT))
        proc, home, old_receipt = self.remote.start()
        old_record = config.session_records()["acme-seat"]
        old_conn = json.loads((home / "connection.json").read_text())
        self.assertEqual(old_conn["launch"], old_record["codex_launch"])
        self.assertEqual(codex.connection_socket(old_record), old_conn["socket"])
        self.assertEqual(codex.holds(old_record), ["terminal"])

        # Prepare a resume on the same thread while the old server still holds connection.json.
        new_receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        new_record = config.session_records()["acme-seat"]
        self.assertNotEqual(new_record["codex_launch"], old_record["codex_launch"])
        self.assertEqual(codex.conversation(new_record), "acme-thread")
        with patch.object(codex, "Client", wraps=codex.Client) as client_spy:
            self.assertIsNone(codex.connection_socket(new_record))
            self.assertIsNone(codex.holds(new_record))
            self.assertEqual(client_spy.call_count, 0)
        self.assertEqual(json.loads((home / "connection.json").read_text()), old_conn)

        # Teardown still cleans up connection.json after the old receipt has been removed.
        codex.retire(old_record)
        self.assertFalse(old_receipt.exists())
        self.assertIsNone(codex.connection_socket(old_record))
        self.remote.stop(proc, home)
        self.assertFalse(lock_held(home))

        # The resumed launch publishes its own tag and works through connection_socket and holds.
        resumed, _, _ = self.remote.start("acme-thread", receipt=new_receipt)
        new_conn = json.loads((home / "connection.json").read_text())
        self.assertEqual(new_conn["launch"], new_record["codex_launch"])
        self.assertEqual(codex.connection_socket(new_record), new_conn["socket"])
        self.assertEqual(codex.holds(new_record), ["terminal"])
        self.remote.stop(resumed, home)

    def test_refuses_mismatched_and_malformed_tags_without_contacting_endpoint(self):
        proc, home, _ = self.remote.start()
        record = config.session_records()["acme-seat"]
        self.remote.stop(proc, home)

        probe_path = str(self.remote.root / "probe.sock")
        probe = socket.socket(socket.AF_UNIX)
        self.addCleanup(probe.close)
        probe.bind(probe_path)
        probe.listen(5)
        probe.setblocking(False)

        launch = record["codex_launch"]
        other = ("0" if launch[0] != "0" else "1") + launch[1:]
        bad_payloads = [
            json.dumps({"socket": probe_path, "launch": other}),
            json.dumps({"socket": probe_path, "launch": ""}),
            json.dumps({"socket": probe_path, "launch": None}),
            json.dumps({"socket": probe_path, "launch": 123}),
            json.dumps({"socket": probe_path, "launch": "not-hex"}),
            '{"socket": %s, "launch": "%s", "launch": "%s"}' % (json.dumps(probe_path), other, launch),
            '{"socket": %s, "launch": "%s", "launch": "%s"}' % (json.dumps(probe_path), launch, other),
            json.dumps({"socket": probe_path, "extra": 1}),
            json.dumps({"socket": "", "launch": launch}),
            json.dumps({"socket": "   ", "launch": launch}),
            json.dumps({"socket": 123, "launch": launch}),
            json.dumps({"launch": launch}),
            json.dumps(["not-a-dict"]),
            "{bad-json",
        ]
        conn_file = home / "connection.json"
        for raw in bad_payloads:
            with self.subTest(raw=raw):
                conn_file.write_text(raw)
                self.assertIsNone(codex.connection_socket(record))
                self.assertIsNone(codex.holds(record))
                self.assertEqual(conn_file.read_text(), raw)
                with self.assertRaises(BlockingIOError):
                    probe.accept()

    def test_legacy_socket_only_file_still_works_for_holds_alone(self):
        (self.remote.root / "in-flight.json").write_text(json.dumps(IN_FLIGHT))
        login_tmp = Path(os.environ["CODEX_HOME"]) / "connection.json.tmp"
        login_tmp.write_text("acme login file\n")
        proc, home, _ = self.remote.start()
        self.assertEqual(login_tmp.read_text(), "acme login file\n")
        record = config.session_records()["acme-seat"]
        conn_file = home / "connection.json"
        sock = json.loads(conn_file.read_text())["socket"]

        legacy = json.dumps({"socket": sock})
        conn_file.write_text(legacy)
        self.assertIsNone(codex.connection_socket(record))
        self.assertEqual(codex.holds(record), ["terminal"])
        self.assertEqual(conn_file.read_text(), legacy)

        empty_legacy = json.dumps({"socket": ""})
        conn_file.write_text(empty_legacy)
        self.assertIsNone(codex.connection_socket(record))
        self.assertIsNone(codex.holds(record))
        self.assertEqual(conn_file.read_text(), empty_legacy)
        self.remote.stop(proc, home)


if __name__ == "__main__":
    unittest.main()

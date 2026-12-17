"""A running pre-upgrade Codex app server proves its bare socket at its own Stop hook."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(TESTS))
from agentkit import config, host
from agentkit.harness import codex
import test_codex_guard_launch
import test_codex_remote

STOP_TOOL = [sys.executable, str(REPO / "tools/codex-seat.py"), "stop"]


class CodexConnectionLaunch(unittest.TestCase):
    def setUp(self):
        self.remote = test_codex_guard_launch.make_remote()
        self.remote.setUp()
        self.addCleanup(self.remote.doCleanups)
        (self.remote.root / "in-flight.json").write_text(
            json.dumps(test_codex_guard_launch.IN_FLIGHT))

    def pause_tui(self, gate):
        self.remote.fake("codex", f"""import sys, time
from pathlib import Path
if '--remote' in sys.argv[1:]:
    gate = Path({str(gate)!r})
    gate.with_suffix('.waiting').touch()
    while not gate.exists():
        time.sleep(.05)
""" + test_codex_remote.FAKE)

    def write_bare(self, home):
        sock = json.loads((home / "connection.json").read_text())["socket"]
        raw = json.dumps({"socket": sock})
        (home / "connection.json").write_text(raw)
        return sock, raw

    def fire_server_stop(self, home):
        fact = config.STATE / "hook-acme-seat.json"
        before = json.loads(fact.read_text())["at"]
        os.kill(json.loads((home / "fake-server.json").read_text())["pid"], signal.SIGUSR1)
        self.remote.wait_for(lambda: json.loads(fact.read_text())["at"] > before)
        return json.loads(fact.read_text())

    def stop_payload(self, home, thread="acme-thread", **extra):
        return {"hook_event_name": "Stop", "session_id": thread, "cwd": str(self.remote.cwd),
                "transcript_path": str((home / "sessions" / f"rollout-{thread}.jsonl").resolve()),
                "last_assistant_message": "Done.", "stop_hook_active": False, **extra}

    def test_bare_server_proves_at_stop_and_survives_refused_respawn(self):
        proc, home, old_receipt = self.remote.start()
        old_record = config.session_records()["acme-seat"]
        sock, bare = self.write_bare(home)
        self.assertNotIn("socket", json.loads(old_receipt.read_text()))
        self.assertIsNone(codex.connection_socket(old_record))

        # A side-chat Stop does not prove the bare socket or move seat state.
        server_env = json.loads((home / "fake-server.json").read_text())["env"]
        fact_path = config.STATE / "hook-acme-seat.json"
        before_fact = fact_path.read_text()
        side_run = subprocess.run(STOP_TOOL, input=json.dumps(self.stop_payload(
            home, "side-thread", transcript_path=None)), text=True, capture_output=True,
            env=server_env, check=True)
        self.assertEqual((side_run.stdout, fact_path.read_text()), ("", before_fact))
        self.assertIsNone(codex.connection_socket(old_record))

        # Refused respawn before old proof leaves the old server alive; Stop proves only its receipt.
        new_receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        new_record = config.session_records()["acme-seat"]
        self.assertEqual(self.fire_server_stop(home)["holds"], ["terminal"])
        self.assertEqual((home / "connection.json").read_text(), bare)
        self.assertEqual(json.loads(old_receipt.read_text())["socket"], sock)
        self.assertEqual((codex.connection_socket(old_record), codex.holds(old_record)),
                         (sock, ["terminal"]))
        self.assertNotIn("socket", json.loads(new_receipt.read_text()))
        self.assertIsNone(codex.connection_socket(new_record))

        # After refusal restores the old launch, a later respawn still cannot inherit its bare proof.
        codex.retire(new_record)
        config.update_session("acme-seat", codex_launch=old_record["codex_launch"])
        later_receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        later_record = config.session_records()["acme-seat"]
        self.assertNotIn("socket", json.loads(later_receipt.read_text()))
        self.assertIsNone(codex.connection_socket(later_record))
        self.assertEqual(codex.connection_socket(old_record), sock)
        self.remote.stop(proc, home)

    def test_delayed_old_stop_before_replacement_capture_and_same_thread_new_socket(self):
        proc1, home, old_receipt = self.remote.start()
        old_record = config.session_records()["acme-seat"]
        old_env = json.loads((home / "fake-server.json").read_text())["env"]
        old_sock, _ = self.write_bare(home)
        self.fire_server_stop(home)
        self.assertEqual(codex.connection_socket(old_record), old_sock)

        unproven_receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        unproven_record = config.session_records()["acme-seat"]
        unproven_env = {**old_env, codex.CAPTURE_ENV: str(unproven_receipt)}
        self.remote.stop(proc1, home)
        self.assertIsNone(codex.connection_socket(old_record))

        # Replacement starts on the same home and thread, paused before its SessionStart/capture.
        gate = self.remote.root / "release-replacement"
        self.pause_tui(gate)
        new_receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        new_record = config.session_records()["acme-seat"]
        proc2, _, _ = self.remote.start("acme-thread", receipt=new_receipt, ready=False)
        self.remote.wait_for(lambda: gate.with_suffix(".waiting").exists())
        self.assertFalse((home / "fake-tui.json").exists())
        new_sock, new_bare = self.write_bare(home)
        self.assertNotEqual(new_sock, old_sock)

        # Replay delayed outgoing Stops (proved and unproven) before replacement capture.
        stop_json = json.dumps(self.stop_payload(home, "acme-thread"))
        for env in (old_env, unproven_env):
            subprocess.run(STOP_TOOL, input=stop_json, text=True, capture_output=True,
                           env=env, check=True)
        self.assertEqual((home / "connection.json").read_text(), new_bare)
        self.assertEqual(json.loads(old_receipt.read_text())["socket"], old_sock)
        self.assertNotIn("socket", json.loads(unproven_receipt.read_text()))
        for check in (codex.connection_socket(old_record),
                      codex.connection_socket(old_record, allow_untagged=True),
                      codex.holds(old_record), codex.connection_socket(unproven_record),
                      codex.connection_socket(new_record)):
            self.assertIsNone(check)

        # Release replacement: its own genuine Stop proves new_sock for new_record alone.
        gate.touch()
        self.remote.wait_for(lambda: (home / "fake-tui.json").exists())
        self.assertEqual((home / "connection.json").read_text(), new_bare)
        self.assertEqual((codex.connection_socket(new_record), codex.holds(new_record)),
                         (new_sock, ["terminal"]))
        self.assertIsNone(codex.connection_socket(old_record))

        # Tagged connections remain authoritative even when a receipt holds a matching bare proof.
        (home / "connection.json").write_text(json.dumps({
            "socket": new_sock, "launch": old_record["codex_launch"]}))
        self.assertEqual((codex.connection_socket(new_record), codex.connection_socket(old_record)),
                         (None, new_sock))
        self.remote.stop(proc2, home)

    def test_removed_receipt_never_recreated_and_indeterminate_peer_gives_no_binding(self):
        proc, home, receipt = self.remote.start()
        record = config.session_records()["acme-seat"]
        sock, bare = self.write_bare(home)

        other_home = self.remote.root / "other-home"
        other_home.mkdir()
        client = codex.Client(sock)
        try:
            self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
            with patch.object(host, "proc_stat", return_value=None):
                self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
            with patch.object(codex, "_peer_is_ancestor", return_value=True):
                self.assertFalse(codex.prove_connection(client.socket, sock, other_home, str(receipt)))
                wrong = config.STATE / "codex-launch-wrong.json"
                wrong.write_text(receipt.read_text())
                self.assertFalse(codex.prove_connection(client.socket, sock, home, str(wrong)))
            if hasattr(socket, "SO_PEERCRED"):
                with patch.object(socket, "SO_PEERCRED", create=True):
                    del socket.SO_PEERCRED
                    self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
        finally:
            client.close()
        self.assertNotIn("socket", json.loads(receipt.read_text()))
        self.assertIsNone(codex.connection_socket(record))

        # Removing the receipt before a genuine Stop never recreates it and keeps Stop holds working.
        codex.retire(record)
        self.assertEqual(self.fire_server_stop(home)["holds"], ["terminal"])
        self.assertFalse(receipt.exists())
        self.assertEqual((home / "connection.json").read_text(), bare)
        self.assertIsNone(codex.connection_socket(record))
        self.remote.stop(proc, home)


if __name__ == "__main__":
    unittest.main()

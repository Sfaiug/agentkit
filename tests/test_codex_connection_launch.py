"""A running pre-upgrade Codex app server proves its bare socket at its own Stop hook."""
import json
import os
from pathlib import Path
import resource
import signal
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent), str(TESTS)]
from agentkit import config, host
from agentkit.harness import codex
import test_codex_guard_launch
import test_codex_remote

STOP_TOOL = [sys.executable, str(TESTS.parent / "tools/codex-seat.py"), "stop"]


class CodexConnectionLaunch(unittest.TestCase):
    def setUp(self):
        self.remote = test_codex_guard_launch.make_remote()
        self.remote.setUp()
        self.addCleanup(self.remote.doCleanups)
        self.prepared = {}
        (self.remote.root / "in-flight.json").write_text(json.dumps(test_codex_guard_launch.IN_FLIGHT))

    def pause_tui(self, gate):
        self.remote.fake("codex", f"import sys, time; from pathlib import Path\n"
                         f"if '--remote' in sys.argv[1:]:\n"
                         f"    Path({str(gate)!r}).with_suffix('.waiting').touch()\n"
                         f"    while not Path({str(gate)!r}).exists(): time.sleep(.05)\n"
                         + test_codex_remote.FAKE)

    def prepare(self):
        receipt = codex.prepare("acme-seat", self.remote.cwd, "acme-thread")
        self.prepared[receipt] = receipt.read_bytes()
        return receipt, config.session_records()["acme-seat"]

    def write_bare(self, home):
        sock = json.loads((home / "connection.json").read_text())["socket"]
        raw = json.dumps({"socket": sock})
        (home / "connection.json").write_text(raw)
        return sock, raw

    def assert_unproven(self, record, sock):
        receipt = codex.path_for(record)
        self.assertEqual(receipt.read_bytes(), self.prepared[receipt])
        self.assertIsNone(codex.connection_socket(record))
        # A conflicting proof would also refuse the fallback used by holds.
        self.assertEqual(codex.connection_socket(record, allow_untagged=True), sock)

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

    def test_interrupted_proof_keeps_launch(self):
        proc, home, receipt = self.remote.start()
        record = config.session_records()["acme-seat"]
        sock, _ = self.write_bare(home)
        with codex._locked_receipt(receipt) as data:
            data["skipped_questions"] = ["shape"]
        before = receipt.read_bytes()

        def prove():
            return codex.prove_connection(client, sock, home, str(receipt))

        server, client = socket.socketpair()
        self.addCleanup(server.close)
        self.addCleanup(client.close)
        with patch.object(codex, "_peer_is_ancestor", return_value=True):
            with patch.object(os, "setxattr", side_effect=OSError):
                self.assertFalse(prove())
            with patch.object(os, "setxattr", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                prove()
            self.assertEqual(receipt.read_bytes(), before)
            self.assertIsNone(codex.connection_socket(record))
            self.assertEqual(codex.conversation(record), "acme-thread")

            publish = os.setxattr

            def after_retirement(*args, **kwargs):
                codex.retire(record)
                receipt.write_bytes(before)
                publish(*args, **kwargs)

            with patch.object(os, "setxattr", side_effect=after_retirement) as delayed:
                prove()
                delayed.assert_called_once()
            self.assertEqual(receipt.read_bytes(), before)
            self.assertIsNone(codex.connection_socket(record))

        # A rewrite can publish just two extra bytes before hitting the file size limit.
        # The child sees its parent as the peer of the inherited socket.
        pid = os.fork()
        if not pid:
            status = 1
            try:
                limit = len(before) + 2
                resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
                status = int(not prove())
            finally:
                os._exit(status)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(receipt.read_bytes(), before)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(codex.read(record), json.loads(before))
        self.assertEqual(codex.conversation(record), "acme-thread")
        self.assertEqual(codex.connection_socket(record), sock)
        self.assertEqual(codex.Client.main_target("acme-seat", "acme-thread").socket, sock)
        self.remote.stop(proc, home)

    def test_connection_read_leaves_receipt_free_for_skips(self):
        receipt = codex.prepare("acme-seat", self.remote.cwd, None)
        record = config.session_records()["acme-seat"]

        def during_read(home, **_kw):
            with codex._locked_receipt(receipt, blocking=False) as data:
                data["skipped_questions"] = ["shape"]
            return {"socket": "acme.sock", "launch": record["codex_launch"]}

        with patch.object(codex, "connection_file", during_read):
            self.assertEqual(codex.connection_socket(record), "acme.sock")
        self.assertEqual(codex.read(record)["skipped_questions"], ["shape"])

    def test_retirement_during_connection_read_keeps_socket_mismatch(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                receipt = codex.prepare("acme-seat", self.remote.cwd, None)
                record = config.session_records()["acme-seat"]
                home = codex.remote_home(codex.read(record)["remote"])
                before = receipt.read_bytes()
                with patch.object(codex, "_peer_is_ancestor", return_value=True):
                    self.assertTrue(codex.prove_connection(None, "old.sock", home, str(receipt)))

                def during_read(home, **_kw):
                    codex.retire(record)
                    if replace:
                        receipt.write_bytes(before)
                    return {"socket": "new.sock"}

                with patch.object(codex, "connection_file", during_read):
                    self.assertIsNone(codex.connection_socket(record, allow_untagged=True))

    def test_bare_proof_is_specific_to_launch_remote_and_socket(self):
        receipt = codex.prepare("acme-seat", self.remote.cwd, None)
        record = config.session_records()["acme-seat"]
        launch = codex.read(record)
        home = codex.remote_home(launch["remote"])
        home.mkdir()
        connection = home / "connection.json"
        sock = str(home / "acme.sock")
        bare = json.dumps({"socket": sock})
        connection.write_text(bare)
        with patch.object(codex, "_peer_is_ancestor", return_value=True):
            self.assertTrue(codex.prove_connection(None, sock, home, str(receipt)))
            with patch.object(os, "getxattr", side_effect=OSError):
                self.assertIsNone(codex.connection_socket(record))
                self.assertFalse(codex.prove_connection(None, sock + ".other", home, str(receipt)))
        self.assertEqual(codex.connection_socket(record), sock)
        other = codex.remote_home("other")
        other.mkdir()
        (other / "connection.json").write_text(bare)
        receipt.write_text(json.dumps(launch | {"remote": "other"}))
        self.assertIsNone(codex.connection_socket(record, allow_untagged=True))
        moved = {"codex_launch": "0" * 32}
        receipt.write_text(json.dumps(launch | {"launch": moved["codex_launch"]}))
        receipt.rename(codex.path_for(moved))
        self.assertIsNone(codex.connection_socket(moved, allow_untagged=True))

        receipt.write_text(json.dumps(launch))
        for malformed in (b"{", json.dumps(["short", launch["remote"], sock]).encode(),
                          json.dumps([launch["launch"], "moved/acme", sock]).encode()):
            with self.subTest(proof=malformed), patch.object(os, "getxattr", return_value=malformed):
                self.assertIsNone(codex.connection_socket(record))
                self.assertEqual(codex.connection_socket(record, allow_untagged=True), sock)
        with patch.object(os, "getxattr") as get:
            receipt.write_text(json.dumps(launch | {"socket": sock}))
            self.assertEqual(codex.connection_socket(record), sock)
            receipt.write_text(json.dumps(launch | {"socket": "other"}))
            self.assertIsNone(codex.connection_socket(record, allow_untagged=True))
            receipt.write_text(json.dumps(launch))
            connection.write_text(json.dumps({"socket": sock, "launch": launch["launch"]}))
            self.assertEqual(codex.connection_socket(record), sock)
            get.assert_not_called()

    def test_bare_server_proves_at_stop_and_survives_refused_respawn(self):
        proc, home, old_receipt = self.remote.start()
        old_record = config.session_records()["acme-seat"]
        sock, bare = self.write_bare(home)
        before = old_receipt.read_bytes()
        self.assertIsNone(codex.connection_socket(old_record))

        # A side-chat Stop does not prove the bare socket or move seat state.
        fact_path = config.STATE / "hook-acme-seat.json"
        before_fact = fact_path.read_text()
        side_run = subprocess.run(STOP_TOOL, input=json.dumps(self.stop_payload(
            home, "side-thread", transcript_path=None)), text=True, capture_output=True,
            env=json.loads((home / "fake-server.json").read_text())["env"], check=True)
        self.assertEqual((side_run.stdout, fact_path.read_text(), codex.connection_socket(old_record)),
                         ("", before_fact, None))

        # Refused respawn before old proof leaves the old server alive; Stop proves only its receipt.
        _, new_record = self.prepare()
        self.assertEqual(self.fire_server_stop(home)["holds"], ["terminal"])
        self.assertEqual((home / "connection.json").read_text(), bare)
        self.assertEqual((old_receipt.read_bytes(), codex.connection_socket(old_record), codex.holds(old_record)),
                         (before, sock, ["terminal"]))
        self.assert_unproven(new_record, sock)

        # After refusal restores the old launch, a later respawn still cannot inherit its bare proof.
        codex.retire(new_record)
        config.update_session("acme-seat", codex_launch=old_record["codex_launch"])
        later_receipt, later_record = self.prepare()
        self.assert_unproven(later_record, sock)
        self.assertEqual(codex.connection_socket(old_record), sock)

        # A stale receipt symlinked to the incoming receipt cannot bind the old socket to it.
        old_receipt.unlink()
        old_receipt.symlink_to(later_receipt.name)
        self.assertEqual(self.fire_server_stop(home)["holds"], ["terminal"])
        self.assert_unproven(later_record, sock)
        self.remote.stop(proc, home)

    def test_delayed_old_stop_before_replacement_capture_and_same_thread_new_socket(self):
        proc1, home, old_receipt = self.remote.start()
        old_record = config.session_records()["acme-seat"]
        old_env = json.loads((home / "fake-server.json").read_text())["env"]
        old_sock, _ = self.write_bare(home)
        before = old_receipt.read_bytes()
        self.fire_server_stop(home)
        self.assertEqual(codex.connection_socket(old_record), old_sock)

        unproven_receipt, unproven_record = self.prepare()
        unproven_env = {**old_env, codex.CAPTURE_ENV: str(unproven_receipt)}
        self.remote.stop(proc1, home)
        self.assertIsNone(codex.connection_socket(old_record))

        # Replacement starts on the same home and thread, paused before its SessionStart/capture.
        gate = self.remote.root / "release-replacement"
        self.pause_tui(gate)
        new_receipt, new_record = self.prepare()
        proc2, _, _ = self.remote.start("acme-thread", receipt=new_receipt, ready=False)
        self.remote.wait_for(lambda: gate.with_suffix(".waiting").exists())
        self.assertFalse((home / "fake-tui.json").exists())
        new_sock, new_bare = self.write_bare(home)
        self.assertNotEqual(new_sock, old_sock)

        # Replay delayed outgoing Stops (proved and unproven) before replacement capture.
        stop_json = json.dumps(self.stop_payload(home, "acme-thread"))
        for env in (old_env, unproven_env):
            subprocess.run(STOP_TOOL, input=stop_json, text=True, capture_output=True, env=env, check=True)
        self.assertEqual(((home / "connection.json").read_text(), old_receipt.read_bytes()), (new_bare, before))
        self.assert_unproven(unproven_record, new_sock)
        self.assert_unproven(new_record, new_sock)
        for check in (codex.connection_socket(old_record), codex.holds(old_record),
                      codex.connection_socket(old_record, allow_untagged=True)):
            self.assertIsNone(check)

        # Release replacement: its own genuine Stop proves new_sock for new_record alone.
        gate.touch()
        self.remote.wait_for(lambda: (home / "fake-tui.json").exists())
        self.assertEqual(((home / "connection.json").read_text(), codex.connection_socket(new_record),
                          codex.holds(new_record), codex.connection_socket(old_record)),
                         (new_bare, new_sock, ["terminal"], None))

        # Tagged connections remain authoritative even when a receipt holds a matching bare proof.
        (home / "connection.json").write_text(json.dumps({"socket": new_sock, "launch": old_record["codex_launch"]}))
        self.assertEqual((codex.connection_socket(new_record), codex.connection_socket(old_record)), (None, new_sock))
        self.remote.stop(proc2, home)

    def test_removed_and_damaged_receipt_and_indeterminate_peer(self):
        proc, home, receipt = self.remote.start()
        record = config.session_records()["acme-seat"]
        sock, bare = self.write_bare(home)
        other_home = self.remote.root / "other-home"
        other_home.mkdir()
        client = codex.Client(sock)
        self.addCleanup(client.close)
        self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
        with patch.object(host, "proc_stat", return_value=None):
            self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
        with patch.object(codex, "_peer_is_ancestor", return_value=True):
            wrong = config.STATE / "codex-launch-wrong.json"
            wrong.write_text(receipt.read_text())
            for target_home, target_path in ((other_home, receipt), (home, wrong)):
                self.assertFalse(codex.prove_connection(client.socket, sock, target_home, str(target_path)))
        if hasattr(socket, "SO_PEERCRED"):
            with patch.object(socket, "SO_PEERCRED", create=True):
                del socket.SO_PEERCRED
                self.assertFalse(codex.prove_connection(client.socket, sock, home, str(receipt)))
        self.assertNotIn("socket", json.loads(receipt.read_text()))
        self.assertIsNone(codex.connection_socket(record))
        # Damaged (over-nested JSON, symlink loop) or removed receipts keep Stop holds and never recreate.
        for damage in (lambda: receipt.write_text('{"m":' + "[" * 1500 + "0" + "]" * 1500 + "}"),
                       lambda: (receipt.unlink(), receipt.symlink_to(receipt.name)),
                       lambda: codex.retire(record)):
            damage()
            self.assertEqual((self.fire_server_stop(home)["holds"], (home / "connection.json").read_text(),
                              codex.connection_socket(record)), (["terminal"], bare, None))
        self.assertFalse(os.path.lexists(receipt))
        self.remote.stop(proc, home)


if __name__ == "__main__":
    unittest.main()

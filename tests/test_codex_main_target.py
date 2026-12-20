"""Local evidence for a fresh Codex seat survives ordinary rollout appends."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, look
from agentkit.harness import codex

target = codex.Client.main_target


class MainTarget(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, "acme", "astra", ["opus"], {"cwd": str(self.root)})
        self.seat = config.session_path("acme")
        self.receipt = codex.prepare("acme", self.root, None)
        launch = json.loads(self.receipt.read_text())
        home = codex.remote_home(launch["remote"])
        home.mkdir()
        self.link = home / "sessions"
        sessions = codex.seat_conversations(launch["remote"]) / "sessions"
        sessions.mkdir(parents=True)
        self.link.symlink_to(sessions)
        path = self.rollout("main", self.root, 100, "main", thread_source="user")
        self.path = path.replace(sessions / path.name)
        self.event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "main",
                      "cwd": str(self.root), "transcript_path": str(self.link / path.name)}
        codex.capture(self.receipt, self.event)
        self.sock = os.path.join(os.environ["TMUX_TMPDIR"], "acme.sock")
        listener = self.enterContext(socket.socket(socket.AF_UNIX))
        listener.bind(self.sock)
        listener.listen()
        self.connection = home / "connection.json"
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": launch["launch"]}))

    def test_identity(self):
        before = target("acme", "main")
        self.assertEqual((before.socket, before.rollout), (self.sock, self.path))
        config.update_session("acme", title="Edited", conversation="main", id_source=codex.SOURCE)
        with codex._locked_receipt(self.receipt) as receipt:
            receipt["skipped_questions"] = ["shape"]
        with self.path.open("a") as out:
            out.write("{}\n" * 400000)
        self.assertEqual(target("acme", "main"), before)
        moved = self.path.rename(self.root / "moved")
        self.path.write_bytes(moved.read_bytes())
        self.assertNotEqual(target("acme", "main"), before)

    def test_exact_current_seat(self):
        with look.one_look():
            config.session_record("acme")
            config.update_session("acme", orchestrator="opus")
            self.assertIsNone(target("acme", "main"))
        config.update_session("acme", orchestrator="astra")
        config.rename_session("acme", "moved")
        self.assertIsNone(target("acme", "main"))
        self.assertIsNotNone(target("moved", "main"))

    def test_only_first_startup(self):
        for thread in ("side", None, "", "-x"):
            self.assertIsNone(target("acme", thread))
        launch = json.loads(self.receipt.read_text())
        for fields in ({"expected": "main"}, {"ambiguous": True}, {"launch": "0" * 32},
                       {"socket": "/other"}, {"event": None},
                       *({"event": self.event | change} for change in (
                           {"source": "resume"}, {"cwd": "/other"}, {"session_id": "other"},
                           {"hook_event_name": "UserPromptSubmit"}))):
            self.receipt.write_text(json.dumps(launch | fields))
            self.assertIsNone(target("acme", "main"), fields)
        self.receipt.write_text(json.dumps({k: v for k, v in launch.items() if k != "expected"}))
        self.assertIsNone(target("acme", "main"))
        self.receipt.write_text(json.dumps(launch))
        for fields in ({"conversation": "other"}, {"conversation": "main", "id_source": "other"},
                       {"id_source": codex.SOURCE, "transcript": str(self.path)}, {"transcript": []}):
            config.update_session("acme", **fields)
            self.assertIsNone(target("acme", "main"), fields)

    def test_sessions_directory(self):
        other = codex.seat_conversations("other") / "sessions"
        other.mkdir(parents=True)
        login = self.root / ".codex/sessions"
        moved = self.path.rename(login / self.path.name)
        self.path.symlink_to(moved)
        self.assertIsNone(target("acme", "main"))
        (other / moved.name).write_bytes(moved.read_bytes())
        self.link.unlink()
        self.link.symlink_to(other)
        self.assertIsNone(target("acme", "main"))
        self.link.unlink()
        self.link.symlink_to(login)
        self.assertEqual(target("acme", "main").rollout, moved)

    def test_unavailable_or_conflicting_proof(self):
        with patch.object(fcntl, "flock", side_effect=BlockingIOError) as lock:
            self.assertIsNone(target("acme", "main"))
        self.assertTrue(lock.call_args.args[1] & fcntl.LOCK_NB)
        for path, key in ((self.seat, "orchestrator"), (self.receipt, "launch"),
                          (self.path, "type"), (self.connection, "socket")):
            original = path.read_text()
            for prefix in (f'{{"{key}": "other",', '{"at": NaN,', " " * (1 << 20) + "{"):
                path.write_text(prefix + original[1:])
                self.assertIsNone(target("acme", "main"), path)
            path.unlink()
            self.assertIsNone(target("acme", "main"), path)
            os.mkfifo(path)
            self.assertIsNone(target("acme", "main"), path)
            path.unlink()
            path.write_text(original)
        for extra in ({}, {"launch": "0" * 32}):
            self.connection.write_text(json.dumps({"socket": self.sock, **extra}))
            self.assertIsNone(target("acme", "main"))

    def during_stat(self, where, change, repeat=False, sample=1):
        sockets = 0
        original, changed = os.stat, False

        def checking(path, *args, **kwargs):
            nonlocal changed, sockets
            result = original(path, *args, **kwargs)
            if path == self.sock:
                sockets += 1
            if sockets >= sample and path == where and (repeat or not changed):
                changed = True
                change()
            return result

        with patch.object(os, "stat", checking):
            observed = target("acme", "main")
        self.assertTrue(changed)
        return observed

    def test_append_during_every_socket_check(self):
        before = target("acme", "main")
        with self.path.open("a") as out:
            after = self.during_stat(self.sock, lambda: print("{}", file=out, flush=True), repeat=True)
        self.assertEqual(after, before)

    def test_direct_receipt_still_needs_socket_and_mapping(self):
        with codex._locked_receipt(self.receipt) as receipt:
            receipt["event"] = self.event | {"transcript_path": str(self.path)}
        displaced = self.root / "displaced"
        displaced.symlink_to(self.root / ".codex/sessions")
        self.assertIsNone(self.during_stat(self.sock, lambda: displaced.replace(self.link)))
        self.link.unlink()
        self.link.symlink_to(self.path.parent)
        self.assertIsNone(self.during_stat(str(self.path), self.link.unlink))
        self.link.symlink_to(self.path.parent)
        self.assertIsNone(self.during_stat(str(self.path), lambda: os.unlink(self.sock)))
        Path(self.sock).touch()
        self.assertIsNone(target("acme", "main"))

    def test_changes_during_socket_check(self):
        header = self.path.read_text()
        for text in (header.rstrip(), header.replace('"user"', '"subagent"')):
            self.assertIsNone(self.during_stat(self.sock, lambda: self.path.write_text(text)))
            self.assertIsNone(target("acme", "main"))
            self.path.write_text(header)
        self.assertIsNone(self.during_stat(self.sock, lambda: self.path.write_text(" " + header)))
        replacement = self.root / "new"
        replacement.write_text(" " + header)
        self.assertIsNone(self.during_stat(self.sock, lambda: replacement.replace(self.path)))
        self.assertIsNone(self.during_stat(self.sock, self.receipt.unlink))

    def test_changes_during_second_sample(self):
        with codex._locked_receipt(self.receipt) as receipt:
            receipt["event"] = self.event | {"transcript_path": str(self.path)}
        header = self.path.read_text()
        subagent = header.replace('"user"', '"subagent"')
        for where, text in ((self.sock, subagent), (self.sock, header.rstrip()), (str(self.path), subagent)):
            with self.subTest(where=where, text=text):
                self.assertIsNone(self.during_stat(where, lambda: self.path.write_text(text), sample=2))
            self.path.write_text(header)
        replacement = self.root / "replacement"
        replacement.write_text(header)
        with self.subTest("replacement"):
            self.assertIsNone(self.during_stat(self.path, lambda: replacement.replace(self.path), sample=2))
        self.assertIsNone(self.during_stat(str(self.path), lambda: os.unlink(self.sock), sample=2))

    def test_missing_config_becomes_unreadable(self):
        home = config.HOME / config.CONFIG_NAME
        self.assertIsNotNone(target("acme", "main"))
        self.assertIsNone(self.during_stat(self.sock, lambda: home.symlink_to(home.name)))

    def during_rollout_open(self, change, deadline=None):
        regular = config.open_regular

        @contextlib.contextmanager
        def delayed(path):
            with regular(path) as fh:
                if path == self.path:
                    change(fh)
                yield fh

        with patch.object(config, "open_regular", delayed):
            return target("acme", "main", deadline=deadline)

    def test_replacement_during_reopen(self):
        replacement = self.root / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        opened = False

        def replace(fh):
            nonlocal opened
            if opened:
                replacement.replace(self.path)
            opened = True

        self.assertIsNone(self.during_rollout_open(replace))
        self.assertFalse(replacement.exists())

    def test_deadline(self):
        clock = self.enterContext(patch.object(codex, "time")).monotonic
        clock.return_value = 10
        self.assertIsNone(target("acme", "main", deadline=10))

        def expire(fh):
            clock.return_value = 12
            fh.readline = lambda *args: self.fail("read after expiry")

        self.assertIsNone(self.during_rollout_open(expire, deadline=12))


if __name__ == "__main__":
    unittest.main()

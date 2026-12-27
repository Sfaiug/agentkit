"""Local evidence for a Codex seat's first start survives ordinary rollout appends."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, harness, look
from agentkit.harness import codex

target = codex.Client.main_target


class FreshStart(Sandbox):
    def setUp(self):
        super().setUp()
        self.start("acme", "main")
        self.listener = self.enterContext(socket.socket(socket.AF_UNIX))
        self.listener.bind(self.sock)
        self.listener.listen()

    def start(self, name, thread):
        config.save_session(self.cfg, name, "astra", ["opus"], {"cwd": str(self.root)})
        self.seat = config.session_path(name)
        self.receipt = codex.prepare(name, self.root, None)
        launch = json.loads(self.receipt.read_text())
        home = codex.remote_home(launch["remote"])
        home.mkdir()
        self.link = home / "sessions"
        sessions = codex.seat_conversations(launch["remote"]) / "sessions"
        sessions.mkdir(parents=True)
        self.link.symlink_to(sessions)
        path = self.rollout(thread, self.root, 100, thread, thread_source="user")
        self.path = path.replace(sessions / path.name)
        self.event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                      "cwd": str(self.root), "transcript_path": str(self.link / path.name)}
        codex.capture(self.receipt, self.event)
        self.sock = os.path.join(os.environ["TMUX_TMPDIR"], "acme.sock")
        self.connection = home / "connection.json"
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": launch["launch"]}))


class MainTarget(FreshStart):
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

    def test_a_fresh_launch_needs_its_own_first_start(self):
        for thread in ("side", None, "", "-x"):
            self.assertIsNone(target("acme", thread))
        launch = json.loads(self.receipt.read_text())
        for fields in ({"expected": "side"}, {"ambiguous": True}, {"launch": "0" * 32},
                       {"socket": "/other"}, {"event": None}, {"event_launch": "0" * 32},
                       *({"event": self.event | change} for change in (
                           {"cwd": "/other"}, {"session_id": "other"},
                           {"hook_event_name": "UserPromptSubmit"}))):
            self.receipt.write_text(json.dumps(launch | fields))
            self.assertIsNone(target("acme", "main"), fields)
        self.receipt.write_text(json.dumps(launch))
        for fields in ({"conversation": "other"}, {"conversation": "main", "id_source": "other"}):
            config.update_session("acme", **fields)
            self.assertIsNone(target("acme", "main"), fields)

    def test_current_resume(self):
        before = target("acme", "main")
        event = self.event | {"source": "resume"}
        receipt = codex.prepare("acme", self.root / "elsewhere", "main")
        launch = json.loads(receipt.read_text())
        old = self.connection.read_text()
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": launch["launch"]}))
        current = before._replace(launch=launch["launch"])
        self.assertEqual(target("acme", "main"), current)   # reopened, not prompted yet

        # Older launches copied the last event. A later hook cannot vouch for it.
        receipt.write_text(json.dumps(launch | {"event": event}))
        self.assertIsNone(target("acme", "main"))
        codex.capture(receipt, event)
        self.assertIsNone(target("acme", "main"))
        receipt.write_text(json.dumps(launch))
        codex.capture(receipt, event)
        resumed = json.loads(receipt.read_text())
        self.assertEqual(resumed["event"], self.event | {"source": "resume"})
        self.assertEqual(target("acme", "main"), current)

        other = self.path.with_name("copy.jsonl")
        other.write_bytes(self.path.read_bytes())
        for fields in {"conversation": None}, {"conversation": "side"}, {"id_source": "other"}:
            config.update_session("acme", **fields)
            self.assertIsNone(target("acme", "main"), fields)
            config.update_session("acme", conversation="main", id_source=codex.SOURCE, transcript=str(self.path))
        for fields in {"ambiguous": True}, {"event_launch": before.launch}, {"event": None}:
            receipt.write_text(json.dumps(resumed | fields))
            self.assertIsNone(target("acme", "main"), fields)
        # whatever this launch started on or in, the seat's record says where it is now
        for fields in ({"expected": None}, {"expected": "side"}, *({"event": event | change} for change in (
                {"source": "startup"}, {"session_id": "side"}, {"cwd": "/other"}, {"transcript_path": str(other)}))):
            receipt.write_text(json.dumps(resumed | fields))
            self.assertEqual(target("acme", "main"), current, fields)

        def switch(candidate):
            self.assertEqual(candidate, current)
            config.update_session("acme", transcript=str(other))
            return True

        self.assertIsNone(target("acme", "main", confirm=switch))
        self.assertEqual(config.session_record("acme")["transcript"], str(other))
        config.update_session("acme", transcript=str(self.path))
        self.connection.write_text(old)
        self.assertIsNone(target("acme", "main"))

    def test_a_continued_thread_is_found_where_it_goes_on(self):
        day = self.link / "2026/12/17"
        day.mkdir(parents=True)

        def rollout(minute, own="", **header):
            path = day / f"rollout-2026-12-17T17-{minute}-00-main{own}.jsonl"
            path.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": "main", "cwd": str(self.root), "thread_source": "user", **header}}) + "\n")
            os.utime(path, (minute, minute))
            return path

        def found():
            seen = target("acme", "main")
            return seen and seen.rollout

        def started(path, **fields):
            with codex._locked_receipt(receipt) as launch:
                launch["event"] = self.event | {"transcript_path": str(path), **fields}

        first, receipt = rollout(10), self.receipt
        started(first)
        self.assertEqual(found(), first.resolve())
        edited = rollout(11, "_edit")
        self.assertEqual(found(), edited.resolve())     # edited since the seat's start

        config.update_session("acme", conversation="main", id_source=codex.SOURCE,
                              transcript=str(first.resolve()))
        receipt = codex.prepare("acme", self.root, "main")
        launch = json.loads(receipt.read_text())["launch"]
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": launch}))
        codex.capture(receipt, self.event | {"source": "resume", "transcript_path": str(edited)})
        self.assertEqual(found(), edited.resolve())     # reopened: its start names that one
        self.assertEqual(config.session_record("acme")["transcript"], str(first.resolve()))
        self.assertEqual((again := rollout(12, "_again")) and found(), again.resolve())
        for header in ({"id": "other"}, {"thread_source": "subagent"}):
            rollout(13, "_not", **header)
            self.assertIsNone(found(), header)

    def test_result_route(self):
        def route(name="codex"):
            return harness.load(name).queues_on(config.session_record("acme"))

        self.assertIs(route("claude"), False)
        self.assertEqual(route(), "main")
        launch = self.receipt.read_text()
        with codex._locked_receipt(self.receipt), harness.strictly():
            self.assertIsNone(route())
        for doubt in ('{"ambiguous": true, ', '{"event": {"session_id": "other"}, '):
            self.receipt.write_text(doubt + launch[1:])
            self.assertIsNone(route(), doubt)
        self.receipt.unlink()
        self.assertIsNone(route())
        os.mkfifo(self.receipt)
        self.assertIsNone(route())
        self.receipt.unlink()
        self.receipt.write_text(launch)
        config.update_session("acme", codex_queues=None)
        self.assertIs(route(), False)

        launch = codex.prepare("acme", self.root, "main")
        self.connection.unlink()
        for damage in (lambda: None, lambda: os.mkfifo(self.connection)):
            damage()
            self.assertEqual(route(), "main")   # its server's to take, up yet or not
        for doubt in {"transcript": None}, {"conversation": "other"}:
            seat = config.session_record("acme")
            config.update_session("acme", **doubt)
            self.assertIsNone(route(), doubt)
            config.update_session("acme", **{key: seat[key] for key in doubt})
        for damage in {"expected": None}, {"socket": None}:     # the record still names its thread
            with codex._locked_receipt(launch) as receipt:
                receipt.update(damage)
            self.assertEqual(route(), "main", damage)
        launch = codex.prepare("acme", self.root, "main")
        codex.capture(launch, self.event | {"source": "resume"})
        self.assertEqual(route(), "main")
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertEqual(route(), "main")
        codex.prepare("acme", self.root, None)
        self.assertIs(route(), False)           # opened fresh, it has no thread yet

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

    def during_check(self, where, change, *, repeat=False, when=None):
        owner, method = (Path, "resolve") if where == self.link else (os, "stat")
        original, changed = getattr(owner, method), False

        def checking(path, *args, **kwargs):
            nonlocal changed
            result = original(path, *args, **kwargs)
            if path == where and (repeat or not changed):
                changed = True
                change()
            return result

        with contextlib.ExitStack() as stack:
            def watch(fh=None):
                stack.enter_context(patch.object(owner, method, checking))

            observed = (when or self.during_rollout_open)(watch)
        self.assertTrue(changed)
        return observed

    def test_append_during_every_socket_check(self):
        before = target("acme", "main")
        with self.path.open("a") as out:
            after = self.during_check(self.sock, lambda: print("{}", file=out, flush=True), repeat=True)
        self.assertEqual(after, before)

    def direct_receipt(self):
        with codex._locked_receipt(self.receipt) as receipt:
            receipt["event"] = self.event | {"transcript_path": str(self.path)}
        self.assertIsNotNone(target("acme", "main"))

    def test_direct_receipt_still_needs_socket_and_mapping(self):
        self.direct_receipt()
        displaced = self.root / "displaced"
        displaced.symlink_to(self.root / ".codex/sessions")
        self.assertIsNone(self.during_check(self.sock, lambda: displaced.replace(self.link)))
        self.link.unlink()
        self.link.symlink_to(self.path.parent)
        self.assertIsNone(self.during_check(str(self.path), self.link.unlink))
        self.link.symlink_to(self.path.parent)
        self.assertIsNone(self.during_check(str(self.path), lambda: os.unlink(self.sock)))
        Path(self.sock).touch()
        self.assertIsNone(target("acme", "main"))

    def test_changes_during_socket_check(self):
        header = self.path.read_text()
        for text in (header.rstrip(), header.replace('"user"', '"subagent"')):
            self.assertIsNone(self.during_check(self.sock, lambda: self.path.write_text(text)))
            self.assertIsNone(target("acme", "main"))
            self.path.write_text(header)
        self.assertIsNone(self.during_check(self.sock, lambda: self.path.write_text(" " + header)))
        replacement = self.root / "new"
        replacement.write_text(" " + header)
        self.assertIsNone(self.during_check(self.sock, lambda: replacement.replace(self.path)))
        self.assertIsNone(self.during_check(self.sock, self.receipt.unlink))

    def test_changes_during_second_sample(self):
        self.direct_receipt()
        header = self.path.read_text()
        subagent = header.replace('"user"', '"subagent"')
        for when in (self.during_reopen, self.during_reread):
            for where, text in ((self.sock, subagent), (self.sock, header.rstrip()),
                                (str(self.path), subagent), (self.link, subagent)):
                with self.subTest(when=when.__name__, where=where, text=text):
                    self.assertIsNone(self.during_check(where, lambda: self.path.write_text(text), when=when))
                self.path.write_text(header)
            for where in (self.sock, str(self.path), self.link, self.path):
                replacement = self.root / "replacement"
                replacement.write_text(header)
                with self.subTest(when=when.__name__, replacement=where):
                    self.assertIsNone(self.during_check(where, lambda: replacement.replace(self.path), when=when))
            for where in (str(self.path), self.path):
                self.assertIsNone(self.during_check(where, self.link.unlink, when=when))
                self.link.symlink_to(self.path.parent)
                moved = self.sock + ".moved"
                self.assertIsNone(self.during_check(where, lambda: os.rename(self.sock, moved), when=when))
                os.rename(moved, self.sock)

    def test_move_during_canonical_rollout_check(self):
        self.direct_receipt()
        displaced = self.root / "displaced"
        displaced.symlink_to(self.root / ".codex/sessions")
        self.assertIsNone(self.during_check(self.path, lambda: displaced.replace(self.link), when=self.during_reread))
        self.link.unlink()
        self.link.symlink_to(self.path.parent)
        archive = self.path.with_name("archived")

        def move():
            self.path.rename(archive)
            if replace:
                self.path.write_bytes(archive.read_bytes())

        for replace in (False, True):
            self.assertIsNone(self.during_check(self.path, move, when=self.during_reread))
            archive.replace(self.path)

    def test_missing_config_becomes_unreadable(self):
        home = config.HOME / config.CONFIG_NAME
        self.assertIsNotNone(target("acme", "main"))
        self.assertIsNone(self.during_check(self.sock, lambda: home.symlink_to(home.name)))

    def during_rollout_open(self, change, *, reopen=False, deadline=None):
        regular = config.open_regular
        opened = False

        @contextlib.contextmanager
        def delayed(path):
            nonlocal opened
            with regular(path) as fh:
                if path == self.path:
                    if opened == reopen:
                        change(fh)
                    opened = True
                yield fh

        with patch.object(config, "open_regular", delayed):
            return target("acme", "main", deadline=deadline)

    def during_reopen(self, change):
        return self.during_rollout_open(change, reopen=True)

    def test_replacement_during_reopen(self):
        replacement = self.root / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        self.assertIsNone(self.during_reopen(lambda fh: replacement.replace(self.path)))
        self.assertFalse(replacement.exists())

    def during_reread(self, change):
        def intercept(fh):
            read = fh.readline

            def readline(limit):
                change()
                return read(limit)

            fh.readline = readline

        return self.during_reopen(intercept)

    def test_changes_during_header_reread(self):
        self.direct_receipt()
        before = target("acme", "main")
        with self.path.open("a") as out:
            self.assertEqual(self.during_reread(lambda: print("{}", file=out, flush=True)), before)
        replacement = self.root / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        self.assertIsNone(self.during_reread(lambda: replacement.replace(self.path)))
        self.assertIsNone(self.during_reread(self.link.unlink))
        self.link.symlink_to(self.path.parent)
        self.assertIsNone(self.during_reread(lambda: os.unlink(self.sock)))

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

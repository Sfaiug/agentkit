"""Finding 3: seat ownership regression. Offline; all state and fake harnesses stay here."""

from contextlib import ExitStack, redirect_stdout
from datetime import datetime
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, orch, statusbar, terminal, usage
from agentkit.harness import codex as codex_plugin
from fixtures import pane


class Ownership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".codex-seat-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "CODEX_HOME": str(self.root / ".codex"),
            "AGENTKIT_TMUX_SOCKET": "agentkit-test", "TMUX_TMPDIR": str(self.root / "sockets"),
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_SESSION": "",
            "AGENTKIT_RUN_DIR": "", "AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
            "AK_RUN_LOG": "", "AK_RUN_ROLE": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1"}))
        for key in (codex_plugin.CAPTURE_ENV, codex_plugin.RECEIPT_ENV):
            os.environ.pop(key, None)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        config.ensure_dirs()
        self.cwd = self.root / "shared cwd"
        self.cwd.mkdir()
        (self.root / ".codex").mkdir()
        (self.root / '.codex/auth.json').write_text(json.dumps({
            'tokens': {'access_token': 'acme-token', 'account_id': 'acme-account'}}))
        (self.root / "sockets").mkdir(mode=0o700)
        (self.root / 'sitecustomize.py').write_text(
            (REPO / 'tests/fixtures/codex-remote-http-fake.py').read_text())
        self.stack.enter_context(patch.dict(os.environ, {'PYTHONPATH': str(self.root)}))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {"PATH": f"{self.bin}:{os.environ['PATH']}"}))
        # No real tmux invocation is needed. The stand-in refuses every other socket.
        self.fake("tmux", '''import sys
assert sys.argv[1:3] == ["-L", "agentkit-test"], sys.argv
''')
        self.stack.enter_context(patch.dict(os.environ, {"TMPDIR": str(self.root)}))
        self.fake("codex", (REPO / "tests/fixtures/codex-remote-fake.py").read_text())
        adapters = self.root / "adapters"
        adapters.mkdir()
        for harness in ("claude", "codex", "muse"):
            path = adapters / f"{harness}.sh"
            if harness == "codex":
                path.write_text('#!/bin/sh\n[ "$1" = interactive ] || exit 97\n'
                                f'exec {shlex.quote(str(REPO / "adapters/codex.sh"))} "$@"\n')
            else:
                path.write_text('#!/bin/sh\n[ "$1" = interactive ] || exit 97\necho true\n')
            path.chmod(0o755)
        self.stack.enter_context(patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}))
        self.cfg = config.load()
        self.seats = []
        self.stack.enter_context(patch.object(orch, "sessions", side_effect=lambda: self.seats))
        self.stack.enter_context(patch.object(orch, "attach", return_value=0))
        self.stack.enter_context(patch.object(usage, "collect", return_value={}))
        self.stack.enter_context(patch.object(orch, "start", side_effect=self.start))
        self.stack.enter_context(patch.object(statusbar, "dress"))
        self.stack.enter_context(patch.object(orch.time, "time", return_value=100))

    def fake(self, name, script):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + script)
        path.chmod(0o755)

    def start(self, name, cwd, cmd, model, *_a, resumable=True):
        record = config.session_records()[name]
        if model == "astra":
            self.assertTrue(codex_plugin.path_for(record).exists())
        subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True)

    def create(self, name, sid, **env):
        with patch.dict(os.environ, {"FAKE_THREAD": sid, **env}), redirect_stdout(io.StringIO()):
            orch.create(self.cfg, name, self.cwd, forced="astra", forced_workers="opus")
        return orch.records()[name]

    def rollout(self, sid, stamp="2026-09-11T09:00:00Z", cwd=None):
        path = self.root / ".codex/sessions" / f"rollout-{sid}.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": sid, "cwd": str(cwd or self.cwd), "timestamp": stamp}}) + "\n")
        return path

    def resume(self, name):
        logs = []
        with patch.dict(os.environ, {"FAKE_THREAD": "fresh-thread"}):
            orch.resume(self.cfg, name, log=logs.append)
        return json.loads((self.root / "last-command.json").read_text()), logs

    def test_interleaved_seats_and_same_second_launches_never_cross(self):
        base = datetime.fromisoformat("2026-09-11T08:00:00+00:00").timestamp()
        for simultaneous in (False, True):
            with self.subTest(simultaneous=simultaneous):
                a, b = f"alpha-{int(simultaneous)}", f"beta-{int(simultaneous)}"
                with patch.object(orch.time, "time", return_value=base):
                    alpha = self.create(a, a, FAKE_STAMP="2026-09-11T08:00:00Z" if simultaneous
                                        else "2026-09-11T08:01:00Z")
                with patch.object(orch.time, "time", return_value=base if simultaneous else base + 120):
                    beta = self.create(b, b, FAKE_STAMP="2026-09-11T08:00:00Z" if simultaneous
                                       else "2026-09-11T08:03:00Z")
                self.assertEqual(alpha["created"] == beta["created"], simultaneous)
                self.assertNotEqual(alpha["codex_launch"], beta["codex_launch"])
                self.rollout("unrelated-latest")
                for name in (a, b, a, b):
                    args, logs = self.resume(name)
                    self.assertEqual(args[args.index("resume") + 1], name)
                    self.assertIn(f"conversation {name}", logs[0])
                    record = orch.records()[name]
                    self.assertEqual(record["conversation"], name)
                    self.assertEqual(record["id_source"], codex_plugin.SOURCE)

    def test_legacy_zero_one_many_rollouts_preserve_data_and_start_fresh(self):
        for count in (0, 1, 2):
            with self.subTest(count=count):
                for path in (self.root / ".codex/sessions").glob("rollout-*.jsonl"):
                    path.unlink()
                name = f"legacy-{count}"
                original = {"cwd": str(self.cwd), "created": 100, "conversation": "old-guess",
                            "id_source": "discovered", "resumable": True, "before": ["old-data"]}
                config.save_session(self.cfg, name, "astra", ["opus"], original)
                for i in range(count):
                    self.rollout(f"candidate-{i}")
                record = orch.records()[name]
                self.assertFalse(record["resumable"])
                for key in ("conversation", "id_source", "before"):
                    self.assertEqual(record[key], original[key])
                self.assertIsNone(orch.seat_conversation(record))
                row = next(s for s in orch.listing() if s["name"] == name)
                # nobody is in it and it owes nothing: it rests, its number the way back in
                self.assertEqual(menu.state(row), "idle")
                self.assertIn("starts a new Codex conversation", menu.row(self.cfg, 1, row)[4])
                for width in (40, 100):
                    with patch.object(terminal, "width", return_value=width), \
                            redirect_stdout(io.StringIO()) as output:
                        menu.draw(self.cfg, [row])
                    # A gone seat with a conversation to resume into keeps its row
                    self.assertIn("1  legacy-", output.getvalue())
                    self.assertTrue(all(terminal.cells(line) <= width
                                        for line in output.getvalue().splitlines()))
                with patch.object(orch, "resume", return_value=0) as resume:
                    menu.open_session(self.cfg, row, False)
                    resume.assert_called_once()
                args, logs = self.resume(name)
                self.assertNotIn("resume", args)
                self.assertIn("it starts a new Codex conversation", logs[0])
                saved = config.session_records()[name]
                self.assertEqual(saved["codex_history"][0]["conversation"], "old-guess")
                self.assertEqual(saved["before"], ["old-data"])

    def test_missing_malformed_and_conflicting_metadata_never_falls_back(self):
        for kind in ("missing", "partial", "wrong-id", "wrong-cwd", "stale-id", "stale-launch",
                     "malformed-receipt"):
            with self.subTest(kind=kind):
                name = "seat-" + kind
                record = self.create(name, name)
                receipt = codex_plugin.read(record)
                path = Path(receipt["event"]["transcript_path"])
                if kind == "missing":
                    path.unlink()
                elif kind == "partial":
                    path.write_text('{"type":')
                elif kind in ("wrong-id", "wrong-cwd"):
                    data = json.loads(path.read_text())
                    data["payload"]["id" if kind == "wrong-id" else "cwd"] = "unrelated"
                    path.write_text(json.dumps(data))
                elif kind == "stale-id":
                    config.update_session(name, conversation="unrelated")
                elif kind == "stale-launch":
                    receipt["launch"] = "0" * 32
                    codex_plugin.path_for(record).write_text(json.dumps(receipt))
                else:
                    codex_plugin.path_for(record).write_text("[]")
                self.rollout("later-unrelated")
                self.assertIsNone(orch.seat_conversation(orch.records()[name]))
                args, _ = self.resume(name)
                self.assertNotIn("resume", args)

    def test_rename_exit_stop_and_late_hook(self):
        record = self.create("old", "owned")
        receipt_path = codex_plugin.path_for(record)
        event = codex_plugin.read(record)["event"]
        self.seats = [{"name": "old", "exited": True, "created": 100,
                       "path": str(self.cwd), "resumable": False}]
        self.assertEqual(menu.state(orch.listing()[0]), "idle")    # gone, owing nothing
        # Actual tmux command construction reaches only the isolated socket stand-in.
        orch.rename("old", "renamed")
        self.seats[0]["name"] = "renamed"
        codex_plugin.capture(receipt_path, event)
        self.assertEqual(orch.records()["renamed"]["conversation"], "owned")
        with patch.object(orch, "tmux_out", side_effect=lambda *args, **_kw: (
                0, "%7" if args[-1] == "#{pane_id}" else "")) as tmux:
            args, _ = self.resume("renamed")
            respawn = next(c for c in tmux.call_args_list if c.args[0] == "respawn-pane")
            self.assertEqual(respawn.kwargs["socket"], "agentkit-test")
            self.assertIn("resume owned", pane.resolved(respawn.args)[-1])
        self.seats = []
        args, _ = self.resume("renamed")
        self.assertEqual(args[args.index("resume") + 1], "owned")
        receipt_path = codex_plugin.path_for(orch.records()["renamed"])
        with redirect_stdout(io.StringIO()):
            orch.cmd_stop(["old"])          # stopped: kept, the receipt with it
        self.assertTrue(receipt_path.exists())
        with redirect_stdout(io.StringIO()):
            orch.cmd_stop(["old"])          # stopped again: gone, receipt and pointer with it
        codex_plugin.capture(receipt_path, event)
        self.assertFalse(receipt_path.exists())
        self.assertEqual(orch.listing(), [])
        self.assertEqual(config.session_aliases(), {})
        new = self.create("old", "replacement")
        self.assertEqual(orch.seat_conversation(new), "replacement")

    def test_unsupported_capture_and_stale_callback(self):
        record = self.create("unsupported", "real-unbound", FAKE_UNSUPPORTED="1")
        self.assertFalse(record["resumable"])
        old_path = codex_plugin.path_for(record)
        self.rollout("unrelated")
        args, _ = self.resume("unsupported")
        self.assertNotIn("resume", args)
        codex_plugin.capture(old_path, {"hook_event_name": "SessionStart", "source": "startup",
                                    "session_id": "real-unbound", "cwd": str(self.cwd),
                                    "transcript_path": str(self.rollout("real-unbound"))})
        self.assertFalse(old_path.exists())
        self.assertEqual(orch.records()["unsupported"]["conversation"], "fresh-thread")

    def test_hook_trust_is_preserved_and_definition_is_stable(self):
        record = self.create("untrusted", "untrusted-thread", FAKE_UNTRUSTED="1")
        self.assertFalse(record["resumable"])
        self.assertEqual(menu.state(orch.listing()[0]), "idle")    # gone, owing nothing
        before = json.loads((self.root / "last-command.json").read_text())
        after, _ = self.resume("untrusted")
        self.assertEqual([a for a in before if a.startswith("hooks.SessionStart=")],
                         [a for a in after if a.startswith("hooks.SessionStart=")])
        self.assertEqual(orch.records()["untrusted"]["conversation"], "fresh-thread")

    def test_unbound_without_an_old_id_and_changed_session_in_one_launch(self):
        config.save_session(self.cfg, "unbound", "astra", ["opus"],
                            {"cwd": str(self.cwd), "created": 100})
        self.rollout("only-candidate")
        self.assertIsNone(orch.seat_conversation(orch.records()["unbound"]))
        self.assertFalse(orch.listing()[0]["resumable"])
        record = self.create("used", "first-owned")
        event = codex_plugin.read(record)["event"]
        # A compaction retains ownership, and so does a later start the receipt hears: only the
        # seat's own Codex moves the seat to another thread (`codex.follow`).
        codex_plugin.capture(codex_plugin.path_for(record), {**event, "source": "compact"})
        self.assertEqual(orch.seat_conversation(record), "first-owned")
        second = self.rollout("second-owned")
        codex_plugin.capture(codex_plugin.path_for(record),
                           {**event, "source": "startup", "session_id": "second-owned",
                            "transcript_path": str(second)})
        self.assertEqual(orch.seat_conversation(record), "first-owned")
        self.assertTrue(orch.records()["used"]["resumable"])
        # A receipt a second start marked ambiguous before seats followed one reads as it did.
        codex_plugin.path_for(record).write_text(
            json.dumps({**codex_plugin.read(record), "ambiguous": True}))
        self.assertIsNone(orch.seat_conversation(record))
        self.assertFalse(orch.records()["used"]["resumable"])

    def test_a_seat_follows_only_its_owner_s_threads_past_a_read_from_before(self):
        config.save_session(self.cfg, "acme", "astra", ["opus"], {"cwd": str(self.cwd)})
        receipt = codex_plugin.prepare("acme", self.cwd, None)
        store = codex_plugin.seat_conversations(json.loads(receipt.read_text())["remote"])
        store.mkdir(parents=True)
        def start(thread, hook=103, **header):
            path = store / f"rollout-{thread}.jsonl"
            path.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": thread, "cwd": str(self.cwd), **header}}) + "\n")
            event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": thread,
                     "transcript_path": str(path), "cwd": str(self.cwd)}
            codex_plugin.capture(receipt, event)
            codex_plugin.follow("acme", event, hook)
        # The hook's parent is 0.167's native app server, which npm's `codex` started in the pane.
        server = ["app-server", "--remote-control", "--listen", "unix:///acme/seat.sock"]
        table = {100: (1, ["python3", "tools/codex-seat.py", "codex"]),
                 101: (100, ["node", "/opt/acme/bin/codex", *server]),
                 102: (101, ["/opt/acme/vendor/codex", *server]),
                 103: (102, ["sh", "-c", "bash hooks/seat-state.sh"]),
                 104: (102, ["/opt/acme/vendor/codex", *server]),   # a Codex the seat's ran
                 105: (104, ["sh", "-c", "bash hooks/seat-state.sh"])}
        with patch.multiple(orch, find=lambda name: {"name": name}, processes=lambda: table,
                            tmux_out=lambda *_a, **_k: (0, "/acme/tmux\tacme\t100\t%7")), \
                patch.dict(os.environ, {"TMUX": "/acme/tmux,1,0", "TMUX_PANE": "%7"}):
            start("acme-agent", thread_source="subagent")   # a subagent's, even first, is no one's
            # ... nor is one whose header has no `thread_source` and names a subagent in `source`
            start("acme-spawned", source={"subagent": {"thread_spawn": {"parent_thread_id": "x"}}})
            read = config.session_records()                 # a status read from before A
            start("acme-a", thread_source="user")
            start("acme-older")         # a header from before `thread_source` proves no later thread
            start("acme-b", thread_source="user")
            start("acme-nested", 105, thread_source="user")
        with patch.object(config, "session_records", return_value=read):
            orch.records()
        seat = config.session_records()["acme"]
        self.assertEqual((codex_plugin.conversation(seat), seat["conversation"]), ("acme-b",) * 2)
        self.assertEqual([was["conversation"] for was in seat["left"]], ["acme-a"])

    def test_old_launch_cannot_move_resumed_seat(self):
        server = ["app-server", "--remote-control", "--listen", "unix:///acme/seat.sock"]
        table = {100: (1, ["python3", "tools/codex-seat.py", "codex"]),
                 101: (100, ["node", "/opt/acme/bin/codex", *server]),
                 102: (101, ["/opt/acme/vendor/codex", *server]),
                 103: (102, ["sh", "-c", "bash hooks/seat-state.sh"]),
                 104: (102, ["/opt/acme/vendor/codex", *server]),
                 105: (104, ["sh", "-c", "bash hooks/seat-state.sh"])}
        state_alias = self.root / "state-alias"
        state_alias.symlink_to(config.STATE)
        for event_name in ("SessionStart", "UserPromptSubmit"):
            for via_alias in (False, True):
                with self.subTest(event=event_name, via_alias=via_alias):
                    name = f"acme-{event_name.lower()}-{int(via_alias)}"
                    config.save_session(self.cfg, name, "astra", ["opus"], {"cwd": str(self.cwd)})
                    old_receipt = codex_plugin.prepare(name, self.cwd, None)
                    remote = json.loads(old_receipt.read_text())["remote"]
                    store = codex_plugin.seat_conversations(remote)
                    store.mkdir(parents=True)
                    def write_thread(thread, thread_source="user"):
                        path = store / f"rollout-{thread}.jsonl"
                        path.write_text(json.dumps({"type": "session_meta", "payload": {
                            "id": thread, "cwd": str(self.cwd),
                            "thread_source": thread_source}}) + "\n")
                        return path
                    def hook_payload(thread, kind=event_name):
                        base = {"hook_event_name": kind, "session_id": thread,
                                "transcript_path": str(store / f"rollout-{thread}.jsonl"),
                                "cwd": str(self.cwd)}
                        return {**base, "source": "startup"} if kind == "SessionStart" else base
                    main, nxt, third, agent = (
                        f"{name}-{tag}" for tag in ("main", "next", "third", "agent"))
                    main_path = write_thread(main)
                    next_path = write_thread(nxt)
                    third_path = write_thread(third)
                    write_thread(agent, thread_source="subagent")
                    codex_plugin.capture(old_receipt, hook_payload(main, "SessionStart"))
                    new_receipt = codex_plugin.prepare(name, self.cwd, main)
                    self.assertNotEqual(old_receipt, new_receipt)
                    self.assertEqual(json.loads(new_receipt.read_text())["remote"], remote)
                    before = config.session_records()[name]
                    self.assertEqual(before["conversation"], main)
                    self.assertNotIn("left", before)
                    stale_link = config.STATE / f"codex-launch-{'0' * 32}.json"
                    stale_link.unlink(missing_ok=True)
                    stale_link.symlink_to(new_receipt.name)
                    current_path = (state_alias / new_receipt.name) if via_alias else new_receipt
                    old_path = (state_alias / old_receipt.name) if via_alias else old_receipt
                    with patch.multiple(orch, find=lambda s: {"name": s}, processes=lambda: table,
                                        tmux_out=lambda *_a, **_k: (0, f"/acme/tmux\t{name}\t100\t%7")), \
                            patch.dict(os.environ, {"TMUX": "/acme/tmux,1,0", "TMUX_PANE": "%7"}):
                        # Late hooks from the superseded launch (or a stale symlink) leave the seat alone.
                        for wrong in (old_path, stale_link):
                            with patch.dict(os.environ, {codex_plugin.CAPTURE_ENV: str(wrong)}):
                                codex_plugin.follow(name, hook_payload(nxt), 103)
                            self.assertEqual(config.session_records()[name], before)
                        # Existing process, seat and owner-thread checks stay enforced on the current launch.
                        with patch.dict(os.environ, {codex_plugin.CAPTURE_ENV: str(current_path)}):
                            codex_plugin.follow(name, hook_payload(nxt), 105)
                            with patch.object(orch, "tmux_out",
                                              return_value=(0, "/acme/tmux\tother-seat\t100\t%7")):
                                codex_plugin.follow(name, hook_payload(nxt), 103)
                            codex_plugin.follow(name, hook_payload(agent), 103)
                            self.assertEqual(config.session_records()[name], before)
                            # A genuine hook from the replacement selects next and leaves main behind.
                            codex_plugin.follow(name, hook_payload(nxt), 103)
                        seat = config.session_records()[name]
                        self.assertEqual((codex_plugin.conversation(seat), seat["conversation"]), (nxt,) * 2)
                        self.assertEqual(seat["transcript"], str(next_path.resolve()))
                        self.assertEqual([was["conversation"] for was in seat["left"]], [main])
                        # Legacy callers without CAPTURE_ENV keep following the seat's threads.
                        codex_plugin.follow(name, hook_payload(third), 103)
                        moved = config.session_records()[name]
                        self.assertEqual((codex_plugin.conversation(moved), moved["conversation"]), (third,) * 2)
                        self.assertEqual(moved["transcript"], str(third_path.resolve()))
                        self.assertEqual([was["conversation"] for was in moved["left"]], [main, nxt])
                        self.assertEqual(main_path.resolve(), Path(moved["left"][0]["transcript"]))

    def test_follow_and_reopen_from_replacement(self):
        """A seat reopened in another folder opens its next thread there: it goes there with it,
        and reopens it, whether or not its resume was heard first."""
        table = {100: (1, ["python3", "tools/codex-seat.py", "codex"]),
                 101: (100, ["/opt/acme/vendor/codex", "app-server"]),
                 102: (101, ["sh", "-c", "bash hooks/seat-state.sh"])}
        for case, kind in enumerate(("SessionStart", "UserPromptSubmit") * 2):
            name, main, after = (f"{each}-{case}" for each in ("acme", "main", "next"))
            with self.subTest(event=kind, heard=case > 1):
                (new := self.root / name).mkdir()
                config.save_session(self.cfg, name, "astra", ["opus"], {"cwd": str(self.cwd)})
                receipt = codex_plugin.prepare(name, self.cwd, None)
                store = codex_plugin.seat_conversations(json.loads(receipt.read_text())["remote"])
                store.mkdir(parents=True)

                def hook(thread, opened, **said):
                    path = store / f"rollout-{thread}.jsonl"
                    path.write_text(json.dumps({"type": "session_meta", "payload": {
                        "id": thread, "cwd": str(opened), "thread_source": "user"}}) + "\n")
                    return {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(opened),
                            "session_id": thread, "transcript_path": str(path), **said}
                codex_plugin.capture(receipt, hook(main, self.cwd))
                receipt = codex_plugin.prepare(name, new, main)
                if case > 1:
                    codex_plugin.capture(receipt, hook(main, self.cwd, source="resume", cwd=str(new)))
                with patch.multiple(orch, find=lambda name: {"name": name}, processes=lambda: table,
                                    tmux_out=lambda *_a, **_k: (0, f"/acme/tmux\t{name}\t100\t%7")), \
                        patch.dict(os.environ, {"TMUX": "/acme/tmux,1,0", "TMUX_PANE": "%7"}):
                    codex_plugin.follow(name, hook(after, new, hook_event_name=kind), 102)
                self.assertEqual(codex_plugin.conversation(config.session_records()[name]), after)
                receipt = codex_plugin.prepare(name, self.cwd, after)
                self.assertEqual(json.loads(receipt.read_text())["cwd"], str(new))
                receipt.unlink()        # a launch without its receipt proves no thread
                self.assertIsNone(codex_plugin.conversation(config.session_records()[name]))

    def test_resume_uses_the_receipt_that_proved_the_thread(self):
        replacement = self.root / "replacement"
        replacement.mkdir()
        rollout = self.rollout("main")
        link = self.root / "linked.jsonl"
        link.symlink_to(rollout)
        read = codex_plugin.read
        for name, cwd in (("acme", self.cwd), ("acme-moved", replacement)):
            with self.subTest(cwd=cwd):
                config.save_session(self.cfg, name, "astra", ["opus"], {"cwd": str(self.cwd)})
                old = codex_plugin.prepare(name, self.cwd, None)
                codex_plugin.capture(old, {"hook_event_name": "SessionStart", "source": "startup",
                                           "session_id": "main", "transcript_path": str(link),
                                           "cwd": str(self.cwd)})
                original = json.loads(old.read_text())

                def read_once(record, **kw):
                    receipt = read(record, **kw)
                    old.unlink(missing_ok=True)
                    return receipt

                with patch.object(codex_plugin, "read", side_effect=read_once) as reads, \
                        patch.object(codex_plugin, "proven", wraps=codex_plugin.proven) as proofs:
                    new = codex_plugin.prepare(name, cwd, "main")
                waiting = json.loads(new.read_text())
                for key in ("remote", "cwd", "home"):
                    self.assertEqual(waiting[key], original[key])
                self.assertEqual(waiting["expected"], "main")
                self.assertNotIn("event", waiting)
                seat = config.session_records()[name]
                self.assertEqual(seat["transcript"], str(rollout.resolve()))
                self.assertEqual(codex_plugin.conversation(seat), "main")
                reads.assert_called_once()
                proofs.assert_called_once()

                new.unlink()
                with self.assertRaises(config.Error):
                    codex_plugin.prepare(name, cwd, "main")
                self.assertEqual(config.session_records()[name], seat)

    def test_resume_records_its_own_first_start(self):
        for replacement in (False, True):
            with self.subTest(replacement=replacement):
                name = f"acme-resume-{int(replacement)}"
                main = f"{name}-main"
                config.save_session(self.cfg, name, "astra", ["opus"], {"cwd": str(self.cwd)})
                old_receipt = codex_plugin.prepare(name, self.cwd, None)
                main_path = self.rollout(main)
                startup = {"hook_event_name": "SessionStart", "source": "startup",
                           "session_id": main, "transcript_path": str(main_path),
                           "cwd": str(self.cwd)}
                codex_plugin.capture(old_receipt, startup)
                old_data = json.loads(old_receipt.read_text())
                self.assertEqual(old_data["event"], startup)

                resume_cwd = self.root / f"replacement-{int(replacement)}" if replacement else self.cwd
                resume_cwd.mkdir(exist_ok=True)
                new_receipt = codex_plugin.prepare(name, resume_cwd, main)
                self.assertNotEqual(new_receipt, old_receipt)
                self.assertEqual(json.loads(old_receipt.read_text()), old_data)

                waiting_receipt = json.loads(new_receipt.read_text())
                self.assertNotIn("event", waiting_receipt)
                self.assertEqual(waiting_receipt["home"], old_data["home"])
                self.assertEqual(waiting_receipt["cwd"], str(self.cwd.resolve()))
                self.assertEqual(waiting_receipt["expected"], main)
                self.assertEqual(waiting_receipt["remote"], old_data["remote"])

                waiting = config.session_records()[name]
                self.assertEqual(waiting["transcript"], str(main_path.resolve()))
                self.assertEqual(waiting["conversation"], main)
                self.assertEqual(codex_plugin.conversation(waiting), main)
                self.assertEqual(orch.seat_conversation(waiting), main)
                self.assertEqual(codex_plugin.transcript(waiting, resume_cwd, main),
                                 str(main_path.resolve()))
                self.assertIn(main_path.resolve(),
                              {p.resolve() for p in codex_plugin.seat_token_sources(waiting)})
                reconciled = orch.records()[name]
                self.assertEqual(reconciled["conversation"], main)
                self.assertTrue(reconciled["resumable"])

                # Compaction and a header whose cwd matches only the replacement directory
                # cannot satisfy the launch's first start.
                codex_plugin.capture(new_receipt, {"hook_event_name": "SessionStart",
                                                   "source": "compact", "session_id": main,
                                                   "transcript_path": str(main_path),
                                                   "cwd": str(resume_cwd)})
                if replacement:
                    wrong = self.root / f"wrong-{name}.jsonl"
                    wrong.write_text(json.dumps({"type": "session_meta", "payload": {
                        "id": main, "cwd": str(resume_cwd),
                        "timestamp": "2026-09-11T09:00:00Z"}}) + "\n")
                    codex_plugin.capture(new_receipt, {"hook_event_name": "SessionStart",
                                                       "source": "resume", "session_id": main,
                                                       "transcript_path": str(wrong),
                                                       "cwd": str(resume_cwd)})
                self.assertNotIn("event", json.loads(new_receipt.read_text()))

                resume_event = {"hook_event_name": "SessionStart", "source": "resume",
                                "session_id": main, "transcript_path": str(main_path),
                                "cwd": str(resume_cwd)}
                codex_plugin.capture(new_receipt, resume_event)
                self.assertEqual(codex_plugin.read(waiting)["event"], resume_event)
                self.assertEqual(json.loads(old_receipt.read_text()), old_data)
                self.assertEqual(codex_plugin.conversation(config.session_records()[name]), main)

                # Repeated callbacks keep the first valid SessionStart recorded on this launch.
                later = self.rollout(f"{name}-later")
                codex_plugin.capture(new_receipt, {"hook_event_name": "SessionStart",
                                                   "source": "startup",
                                                   "session_id": f"{name}-later",
                                                   "transcript_path": str(later),
                                                   "cwd": str(resume_cwd)})
                codex_plugin.capture(new_receipt, {**resume_event, "source": "compact"})
                self.assertEqual(codex_plugin.read(waiting)["event"], resume_event)

        # Existing legacy receipts (without home or saved transcript) keep working as-is and on resume.
        legacy_token = "a" * 32
        legacy_path = self.rollout("acme-legacy")
        legacy_event = {"hook_event_name": "SessionStart", "source": "startup",
                        "session_id": "acme-legacy", "transcript_path": str(legacy_path),
                        "cwd": str(self.cwd.resolve())}
        legacy_data = {"launch": legacy_token, "cwd": str(self.cwd.resolve()),
                       "expected": None, "event": legacy_event}
        legacy_receipt = codex_plugin.path_for({"codex_launch": legacy_token})
        legacy_receipt.write_text(json.dumps(legacy_data))
        config.save_session(self.cfg, "acme-legacy", "astra", ["opus"], {
            "cwd": str(self.cwd), "codex_launch": legacy_token,
            "conversation": "acme-legacy", "id_source": codex_plugin.SOURCE})
        legacy_record = config.session_records()["acme-legacy"]
        self.assertEqual(codex_plugin.conversation(legacy_record), "acme-legacy")
        self.assertIn(legacy_path.resolve(),
                      {p.resolve() for p in codex_plugin.seat_token_sources(legacy_record)})
        resumed_legacy = codex_plugin.prepare("acme-legacy", self.cwd, "acme-legacy")
        self.assertEqual(json.loads(legacy_receipt.read_text()), legacy_data)
        resumed_data = json.loads(resumed_legacy.read_text())
        self.assertNotIn("event", resumed_data)
        self.assertNotIn("home", resumed_data)
        updated = config.session_records()["acme-legacy"]
        self.assertEqual(updated["transcript"], str(legacy_path.resolve()))
        self.assertEqual(codex_plugin.conversation(updated), "acme-legacy")
        self.assertIn(legacy_path.resolve(),
                      {p.resolve() for p in codex_plugin.seat_token_sources(updated)})

    def test_sweep_removes_receipt_but_keeps_the_transcript(self):
        record = self.create("swept", "saved")
        receipt_path = codex_plugin.path_for(record)
        event = codex_plugin.read(record)["event"]
        config.update_session("swept", seen=1)
        with patch.object(orch.time, "time", return_value=config.SESSION_STALE + 2), \
                patch.object(orch, "tmux_out", return_value=(1, "no server running on fixture socket")):
            orch.sweep(lambda _: None)
        codex_plugin.capture(receipt_path, event)
        self.assertFalse(receipt_path.exists())
        self.assertTrue(Path(event["transcript_path"]).exists())
        self.assertEqual(orch.listing(), [])

    def test_other_harnesses_keep_their_launch_contract(self):
        for model in ("fable", "spark"):
            name = "other-" + model
            config.save_session(self.cfg, name, model, ["opus"], {"cwd": str(self.cwd)})
            with patch.object(orch, "start"):
                orch.launch(name, model, self.cwd, ["true"], "pinned" if model == "fable" else None)
            record = orch.records()[name]
            self.assertNotIn("codex_launch", record)
            self.assertEqual(orch.resumable(record), model == "fable")


if __name__ == "__main__":
    unittest.main()

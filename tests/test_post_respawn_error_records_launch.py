"""A tmux error after `respawn-pane` in the same command list still records the new harness.

`_start_harness` sends `respawn-pane` and its post-respawn option resets in one tmux command list
with no command between `respawn-pane` and clearing `@ak_input_tty`, so a failed respawn keeps the
old guard and a succeeded respawn clears it before a new wrapper can publish (even under a global
`after-display-message` hook) without adding to tmux's 16 KiB command limit.  When a later command
in that list fails after `respawn-pane` forked a child, `_start_harness` still thaws the pane,
marks seats moved, keeps the launch file for the running pane, and notifies `started` before
raising; a refused fork (`pane_pid == -1`) or pre-respawn failure is treated as not started.
"""

import json
import os
import resource
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation
from fixtures.sandbox import Sandbox
from agentkit import config, live_sync, orch
from agentkit.guard import commands


def _tmux_quote(command):
    """Minimal tmux `args_escape` double-quoting for fake `#{pane_start_command}` replies."""
    escaped = command.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


class PostRespawnCommandError(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.calls = []
        self.thawed = False
        self.fail_at = None
        self.pane_pid = "10"
        self.pane_command = '"sleep 600"'
        self.pane_gone_after_respawn = False
        self.display_hook = None

    def tmux(self, *args, **_kw):
        self.calls.append(args)
        for cmd in commands(args):
            if cmd[:2] == ["select-pane", "-e"]:
                self.thawed = True
            elif cmd[:2] == ["show-options", "-pv"] and cmd[-1] == orch.FROZEN_OPTION:
                if self.fail_at == "show-options":
                    return 1, f"invalid option: {orch.FROZEN_OPTION}"
            elif cmd[0] == "respawn-pane":
                if self.fail_at == "respawn-pane":
                    return 1, "can't find pane: %7"
                self.pane_command = _tmux_quote(cmd[-1])
                if self.fail_at == "fork":
                    self.pane_pid = "-1"
                    return 1, "respawn pane failed: fork failed: Resource temporarily unavailable"
                self.pane_pid = "42"
                if self.pane_gone_after_respawn:
                    _, path = shlex.split(cmd[-1])
                    Path(path).unlink(missing_ok=True)
            elif cmd[:2] == ["set-option", "-pu"] and cmd[-1] == orch.INPUT_TTY_OPTION:
                if self.fail_at == "set-option":
                    return 1, "no such pane: %999999"
            elif cmd[0] == "display-message" and "#{pane_start_command}" in cmd[-1]:
                if self.pane_gone_after_respawn:
                    return 1, "can't find pane: %7"
                line = (cmd[-1]
                        .replace("#{pane_pid}", self.pane_pid)
                        .replace("#{pane_start_command}", self.pane_command))
                if self.display_hook == "print":
                    return 0, f"{line}\nhook output"
                if self.display_hook == "fail":
                    return 1, f"{line}\ncan't find pane: %999999"
                return 0, line
        return 0, ""

    def run_start(self, fail_at, gone=False, display_hook=None):
        self.calls, self.thawed, self.fail_at = [], False, fail_at
        self.pane_pid, self.pane_command = "10", '"sleep 600"'
        self.pane_gone_after_respawn = gone
        self.display_hook = display_hook
        started, moved, launch_paths = [], [], []
        real_seat_command = orch.seat_command

        def capture_command(*args, **kwargs):
            command, launch = real_seat_command(*args, **kwargs)
            launch_paths.append(launch)
            return command, launch

        with patch.object(orch, "tmux_out", side_effect=self.tmux), \
                patch.object(orch, "seat_command", side_effect=capture_command), \
                patch.object(live_sync, "touch_seats_moved", side_effect=lambda: moved.append(True)):
            with self.assertRaises(config.Error) as raised:
                orch._start_harness(
                    "acme", "opus", self.root, ["true"],
                    {"name": "acme", "pane": "%7", "legacy": False},
                    started=lambda: started.append(True),
                    still=lambda _pane: True,
                )
        return raised.exception, started, moved, launch_paths[0]

    def test_post_respawn_error_notifies_started_via_pane_start_command_and_keeps_launch(self):
        for hook in (None, "print", "fail"):
            with self.subTest(display_hook=hook):
                exc, started, moved, launch = self.run_start("set-option", display_hook=hook)
                self.assertEqual(started, [True])
                self.assertEqual(moved, [True])
                self.assertTrue(self.thawed)
                self.assertTrue(launch.exists())
                self.assertIn("no such pane: %999999", str(exc))

    def test_post_respawn_error_notifies_started_when_launch_already_execed_and_pane_exited(self):
        _exc, started, moved, launch = self.run_start("set-option", gone=True)
        self.assertEqual(started, [True])
        self.assertEqual(moved, [True])
        self.assertTrue(self.thawed)
        self.assertFalse(launch.exists())

    def test_pre_respawn_respawn_or_fork_error_keeps_old_record_and_unlinks_launch(self):
        for fail_at in ("show-options", "respawn-pane", "fork"):
            with self.subTest(fail_at=fail_at):
                _exc, started, moved, launch = self.run_start(fail_at)
                self.assertEqual(started, [])
                self.assertEqual(moved, [])
                self.assertTrue(self.thawed)
                self.assertFalse(launch.exists())

    def test_respawn_started_uses_filesystem_encoding_for_command_comparison(self):
        launch = self.root / "launch-acme.1234abcd"
        launch.write_text("exec true\n")
        command = "sh '/tmp/state-\u00e9/launch-acme.1234abcd'"

        def tmux(*args, **_kw):
            tag = args[-1].split(" ", 1)[0]
            return 0, f'{tag} 42 "sh \'/tmp/state-\\351/launch-acme.1234abcd\'"'

        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(os, "fsencode", side_effect=lambda s: s.encode("iso8859-1")):
            self.assertTrue(orch._respawn_started("%7", command, launch, True, ""))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RealTmuxPostRespawnError(unittest.TestCase):
    def test_account_move_records_new_account_when_post_respawn_command_fails(self):
        now = time.time()
        with Home() as home:
            akconfig.write(home, {"acme-one": "claude"},
                           providers={"anthropic": {"accounts": ["default", "second"]}})
            claude = fakeadapter.install(home, claude="pass")["claude"]
            (home.path / ".claude/projects").mkdir(parents=True)
            second = home.path / ".claude-second"
            second.mkdir()
            (second / "projects").symlink_to(home.path / ".claude/projects")
            cid = str(uuid.uuid4())
            seat = Seat(home, "acme", model="acme-one", record={
                "conversation": cid, "account": "default", "home_account": "default"})
            path = conversation(home, seat)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"type":"user","message":{"role":"user","content":"go"}}\n')
            home.write(".agentkit/state/seat-acme.json", {"session": "acme", "usage_wait": {
                "reason": "anthropic out of usage", "since": now - 600,
                "until": now + 3 * 86400, "continue": True}})

            def reading(used):
                return {"provider": "anthropic", "resets": 0, "meters": [
                    {"window_secs": 604800, "resets_at": now + 3 * 86400,
                     "name": "weekly_all", "used": used}]}

            accounts = {"default": reading(100), "second": reading(20)}
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {"anthropic": {**accounts["default"], "accounts": accounts}}})

            pane_var = lambda fmt: home.tmux("display-message", "-p", "-t", seat.pane, fmt).out.strip()
            before = pane_var("#{pane_pid}")
            tmux = home.bin / "tmux"
            head, tail = tmux.read_text().rsplit("\nexec ", 1)
            inject = '''
case " $* " in
    *" respawn-pane "*)
        original=$#
        phase=
        for arg; do
            if [ "$phase" = replace ]; then
                arg=%999999
                phase=done
            elif [ "$phase" = target ] && [ "$arg" = -t ]; then
                phase=replace
            elif [ "$phase" = respawn ] && [ "$arg" = set-option ]; then
                phase=target
            elif [ "$arg" = respawn-pane ]; then
                phase=respawn
            fi
            set -- "$@" "$arg"
        done
        shift "$original"
        ;;
esac
'''
            tmux.write_text(head + "\n" + inject + "exec " + tail)
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            after = pane_var("#{pane_pid}")
            self.assertTrue(before.isdigit() and after.isdigit(), (before, after, done.out))
            self.assertNotEqual(before, after, done.out)
            self.assertEqual(claude.calls("interactive")[0]["env"].get("AGENTKIT_ACCOUNT"), "second")
            record = json.loads((home.path / ".agentkit/state/session-acme.json").read_text())
            self.assertEqual(record["account"], "second", done.out)
            self.assertEqual(pane_var("#{pane_input_off}"), "0")

    def test_after_display_message_hook_cannot_race_tty_reset_on_respawn(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp)
            prefix = [shutil.which("tmux"), "-S", str(root / "tmux")]

            def tmux(*args, check=True):
                return subprocess.run([*prefix, *args], check=check, timeout=10,
                                      capture_output=True, text=True)

            try:
                tmux("-f", "/dev/null", "new-session", "-ds", "acme", "sleep 600")
                tmux("set-option", "-p", "-t", "%0", orch.INPUT_TTY_OPTION, "/dev/pts/old")
                tmux("set-hook", "-g", "after-display-message", "wait-for published")
                publish = shlex.join([
                    *prefix, "set-option", "-p", "-t", "%0",
                    orch.INPUT_TTY_OPTION, "/dev/pts/replacement",
                    ";", "wait-for", "-S", "published",
                    ";", "wait-for", "-S", "ready",
                ])
                with patch.object(config, "STATE", root), \
                        patch.object(orch, "tmux_argv", side_effect=lambda _s, *a: [*prefix, *a]), \
                        patch.object(orch, "seat_env", return_value={}), \
                        patch.object(orch, "user_manager", return_value=False), \
                        patch.object(orch.guard, "install_shim", return_value=root):
                    orch._start_harness(
                        "acme", "opus", root,
                        ["sh", "-c", publish + " && exec sleep 600"],
                        {"name": "acme", "pane": "%0", "legacy": True},
                    )
                tmux("wait-for", "ready")
                tty = tmux("show-options", "-pqv", "-t", "%0", orch.INPUT_TTY_OPTION).stdout.strip()
                self.assertEqual(tty, "/dev/pts/replacement")
            finally:
                tmux("kill-server", check=False)

    def test_refused_fork_is_not_treated_as_started(self):
        if not hasattr(resource, "prlimit"):
            self.skipTest("resource.prlimit unavailable")
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp)
            prefix = [shutil.which("tmux"), "-S", str(root / "tmux")]

            def tmux(*args, check=True):
                return subprocess.run([*prefix, *args], check=check, timeout=10,
                                      capture_output=True, text=True)

            try:
                tmux("-f", "/dev/null", "new-session", "-ds", "acme", "sleep 600")
                tmux("set-option", "-wg", "remain-on-exit", "on")
                server_pid = int(tmux("display-message", "-p", "-t", "%0", "#{pid}").stdout)
                resource.prlimit(server_pid, resource.RLIMIT_NPROC, (1, 1))
                started = []
                with patch.object(config, "STATE", root), \
                        patch.object(orch, "tmux_argv", side_effect=lambda _s, *a: [*prefix, *a]), \
                        patch.object(orch, "seat_env", return_value={}), \
                        patch.object(orch, "user_manager", return_value=False), \
                        patch.object(orch.guard, "install_shim", return_value=root):
                    with self.assertRaises(config.Error):
                        orch._start_harness(
                            "acme", "opus", root, ["sleep", "600"],
                            {"name": "acme", "pane": "%0", "legacy": False},
                            started=lambda: started.append(True),
                        )
                pane_pid = tmux("list-panes", "-t", "acme", "-F", "#{pane_pid}").stdout.strip()
                self.assertEqual(pane_pid, "-1")
                self.assertEqual(started, [])
                self.assertEqual(list(root.glob("launch-*")), [])
            finally:
                tmux("kill-server", check=False)

    def test_post_respawn_lookup_survives_c_locale_escapes_raw_bytes_and_display_hooks(self):
        cases = (
            ("unicode_c_locale", "state-\u00e9", "C", ""),
            ("control_escape", "state-\x07", "C.UTF-8", ""),
            ("non_utf8_byte", "state-\udcff", "C.UTF-8", ""),
            ("unicode_nel", "state-\u0085", "C.UTF-8", ""),
            ("unicode_lsep", "state-\u2028", "C.UTF-8", ""),
            ("unicode_psep", "state-\u2029", "C.UTF-8", ""),
            ("hook_prints", "state", "C.UTF-8", 'display-message -p "hook output"'),
            ("hook_fails", "state", "C.UTF-8", "select-pane -t %999999"),
        )
        for label, path_part, locale, hook in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory(dir="/tmp") as tmp:
                root = Path(tmp)
                state = root / path_part
                state.mkdir()
                shim = root / "shim"
                shim.mkdir()
                prefix = [shutil.which("tmux"), "-S", str(root / "tmux")]
                gate = shim / "sh"
                gate.write_text("#!/bin/sh\n" + shlex.join([*prefix, "wait-for", "launch-release"])
                                + ' || exit $?\nexec /bin/sh "$@"\n')
                gate.chmod(0o755)
                started = []

                def tmux(*args, check=True):
                    return subprocess.run([*prefix, *args], check=check, timeout=10,
                                          capture_output=True, text=True)

                def argv(_socket, *args):
                    args = list(args)
                    if "respawn-pane" in args:
                        at = args.index(orch.INPUT_TTY_OPTION)
                        args[at - 1] = "%999999"
                    return [*prefix, *args]

                try:
                    tmux("-f", "/dev/null", "new-session", "-ds", "acme", "sleep 600")
                    before = tmux("list-panes", "-t", "acme", "-F", "#{pane_pid}").stdout.strip()
                    if hook:
                        tmux("set-hook", "-g", "after-display-message", hook)
                    with patch.dict(os.environ, {"LC_ALL": locale}), \
                            patch.object(config, "STATE", state), \
                            patch.object(orch, "tmux_argv", side_effect=argv), \
                            patch.object(orch, "seat_env", return_value={}), \
                            patch.object(orch, "user_manager", return_value=False), \
                            patch.object(orch.guard, "install_shim", return_value=shim):
                        with self.assertRaises(config.Error) as raised:
                            orch._start_harness(
                                "acme", "opus", root, ["sleep", "600"],
                                {"name": "acme", "pane": "%0", "legacy": False},
                                started=lambda: started.append(True),
                                still=lambda _pane: True,
                            )
                    after = tmux("list-panes", "-t", "acme", "-F", "#{pane_pid}").stdout.strip()
                    self.assertNotEqual(before, after)
                    self.assertIn("%999999", str(raised.exception))
                    self.assertEqual(started, [True])
                    self.assertTrue(list(state.glob("launch-acme.*")))
                finally:
                    tmux("kill-server", check=False)

    def test_shared_launch_suffix_after_rename_does_not_satisfy_refused_respawn(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp)
            prefix = [shutil.which("tmux"), "-S", str(root / "tmux")]
            ids = iter([
                uuid.UUID("cafe1234-0000-4000-8000-000000000001"),
                uuid.UUID("cafe1234-0000-4000-8000-000000000002"),
                uuid.UUID("beef5678-0000-4000-8000-000000000003"),
            ])

            def tmux(*args, check=True):
                return subprocess.run([*prefix, *args], check=check, timeout=10,
                                      capture_output=True, text=True)

            def expire_freeze(pane):
                tmux("set-option", "-pu", "-t", pane, orch.FROZEN_OPTION)
                return True

            started = []
            try:
                with patch.object(config, "STATE", root), \
                        patch.object(orch, "uuid", SimpleNamespace(uuid4=lambda: next(ids))), \
                        patch.object(orch, "tmux_argv", side_effect=lambda _s, *a: [*prefix, *a]), \
                        patch.object(orch, "seat_env", return_value={}), \
                        patch.object(orch, "user_manager", return_value=False), \
                        patch.object(orch.guard, "install_shim", return_value=root):
                    earlier, _ = orch.seat_command("earlier", ["sleep", "600"])
                    tmux("-f", "/dev/null", "new-session", "-ds", "earlier", earlier)
                    tmux("rename-session", "-t", "earlier", "acme")
                    before = tmux("list-panes", "-t", "acme", "-F", "#{pane_pid}").stdout.strip()
                    with self.assertRaises(config.Error):
                        orch._start_harness(
                            "acme", "opus", root, ["sleep", "600"],
                            {"name": "acme", "pane": "%0", "legacy": False},
                            started=lambda: started.append(True),
                            still=expire_freeze,
                        )
                after = tmux("list-panes", "-t", "acme", "-F", "#{pane_pid}").stdout.strip()
                self.assertEqual(before, after)
                self.assertEqual(started, [])
                self.assertEqual(list(root.glob("launch-acme.*")), [])
            finally:
                tmux("kill-server", check=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)

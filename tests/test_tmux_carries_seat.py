"""Whatever a seat starts in tmux speaks for that seat: the seat's tmux shim gives every command
that starts a process `-e AGENTKIT_SESSION=<seat>` (and `config.PINS`), so an `ak run --review-pr`
started in a tmux session the seat made is the seat's own, as it is from the seat's shell.

Offline: the shim is `tmux` first on PATH and a fake real tmux behind it records the argv it is
handed, NUL-separated, so a word holding spaces or a newline is seen whole.  No tmux server is
asked or touched; that tmux keeps the last of two `-e` for one name is its own (tmux 3.5a).
"""

from io import StringIO
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, pane_scope

SHIM = REPO / "tools/tmux-shim"
REAL = "#!/bin/sh\nprintf '%s\\0' \"$@\" > \"$RAN_LOG\"\n"
SEAT = [*(word for key, value in config.PINS.items() for word in ("-e", f"{key}={value}")),
        "-e", "AGENTKIT_SESSION=mine"]
OWNED = [*SEAT, "-e", "AK_TMUX_OWNER=mine"]      # a new session also names its creator
REVIEW = "ak run --review-pr https://github.com/acme/api/pull/7 --bg"


class TmuxCarriesSeat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / ".agentkit/state").mkdir(parents=True)
        (home / ".agentkit/state/session-mine.json").write_text("{}\n")
        shimdir, realdir = home / "shim", home / "real"
        shimdir.mkdir()
        realdir.mkdir()
        (shimdir / "tmux").symlink_to(SHIM)
        (realdir / "tmux").write_text(REAL)
        (realdir / "tmux").chmod(0o755)
        self.ran = home / "ran.log"
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("AK_RUN_ROLE", "AGENTKIT_SESSION", "TMUX")}
        self.env.update(HOME=str(home), AGENTKIT_SESSION="mine", RAN_LOG=str(self.ran),
                        PATH=f"{shimdir}{os.pathsep}{realdir}{os.pathsep}{os.environ.get('PATH', '')}")
        self.tmux = shimdir / "tmux"

    def handed(self, args, **env):
        """The argv the real tmux got for that seat's call."""
        self.ran.unlink(missing_ok=True)
        result = subprocess.run([str(self.tmux), *args], capture_output=True, text=True,
                                timeout=30, env={**self.env, **env})
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.ran.read_bytes().decode().split("\0")[:-1]

    def pane_scopes(self):
        root = self.ran.parent / "groups"
        (root / "seats/tmux-spawn-acme.scope").mkdir(parents=True)
        membership = self.ran.parent / "cgroup"
        membership.write_text("0::/seats/agentkit-seat-mine.scope\n")
        self.env.update(TMUX="socket,42,0", AK_CGROUP_FILE=str(membership), AK_CGROUP_ROOT=str(root))
        return membership

    def test_children_start_in_their_pane_scope(self):
        self.pane_scopes()
        command = """printf '%s\\n' "$0" "$$" "$PWD" "$NOTE" "$LC_CTYPE" 'a "quote"
$(false)' | cat; kill -PIPE $$; exit 7"""
        options = ["-dPs", "watch", "-F", "#{pane_id}", "-c/tmp", "-e", "NOTE=a b", "--"]
        args = ["-u", "new", *options, command + ";", "splitw", "-dhl25%", "-t", "watch", REVIEW]
        got = self.handed(args)
        launcher = got[got.index(command) - 3:got.index(command)]
        self.assertEqual(launcher[1:], ["-IS", pane_scope.__file__])
        self.assertTrue(Path(launcher[0]).is_absolute())
        self.assertEqual(got, ["-u", "new", *OWNED, *options, *launcher, command, ";",
                               "splitw", *SEAT, "-dhl25%", "-t", "watch", *launcher, REVIEW])
        for name, flags in (("new-w", ["-dSn", "watch"]), ("respawnp", ["-kt%1"]),
                            ("respawn-window", ["-e", "AGENTKIT_SESSION=", "-k"])):
            self.assertEqual(self.handed([name, *flags, command]),
                             [name, *SEAT, *flags, *launcher, command])

        # A legacy scope and a lookalike in the unified hierarchy must not let the shell fork.
        server = "1:cpu:/tmux-spawn-old.scope\n0::/seats/not-tmux-spawn-x.scope\n"
        placed = "0::/seats/tmux-spawn-new.scope\n"
        self.check_launch(command, [server, server, placed], sleeps=2)

        home = self.ran.parent
        shell = home / "my-shell"
        shell.symlink_to("/bin/sh")
        env = dict(self.env, SHELL=str(shell), NOTE="a b", LC_CTYPE="C")
        env.pop("LC_ALL", None)
        with subprocess.Popen([*launcher, command], cwd=home, stdout=subprocess.PIPE, text=True,
                              env=env) as proc:
            output, _ = proc.communicate(timeout=10)
        self.assertEqual(output, f'my-shell\n{proc.pid}\n{home.resolve()}\na b\nC\na "quote"\n$(false)\n')
        self.assertEqual(proc.returncode, -signal.SIGPIPE)

    def check_launch(self, command, readings, sleeps):
        events = []
        readings = iter(readings)

        def sleep(delay):
            self.assertGreater(delay, 0)
            self.assertLessEqual(delay, 0.25)
            events.append("sleep")

        def read(path, **_kw):
            self.assertEqual(path, "/proc/self/cgroup")
            events.append("read")
            value = next(readings)
            if value is None:
                raise OSError
            return StringIO(value)

        with patch.object(pane_scope, "open", read, create=True), patch.object(pane_scope, "signal"), \
                patch.object(pane_scope, "time") as clock, patch.object(os, "execv") as execute, \
                patch.dict(os.environ, SHELL="/bin/my-shell", LC_ALL="C"):
            clock.monotonic.side_effect = lambda: 10 + 0.25 * clock.sleep.call_count
            clock.sleep.side_effect = sleep
            execute.side_effect = lambda *_: events.append("exec")
            pane_scope.launch(command)
            execute.assert_called_once_with("/bin/my-shell", ["my-shell", "-c", command])
        self.assertEqual(events, ["read", "sleep"] * sleeps + ["read", "exec"])

    def test_missing_and_unchanging_membership_cannot_hold_a_pane(self):
        for reading in (None, "1:cpu:/other\n", "0::/tmux-spawn-acme.scope\n"):
            self.check_launch(REVIEW, [reading], sleeps=0)
        self.check_launch(REVIEW, ["0::/server\n"] * 5, sleeps=4)

    def test_only_a_clear_shell_operand_on_a_server_with_pane_scopes_waits(self):
        membership = self.pane_scopes()
        for args in (["neww", "-n", "watch"], ["new", "-f", "flags"], ["splitw", "-I"],
                     ["splitw", "-p", "50"], ["splitw", ""], ["respawnp", "-kt", "watch"],
                     ["respawnw", "-k", "sh", "-c", REVIEW], ["new-w", "-Q", REVIEW],
                     ["-uLother", "new", REVIEW], ["-S", "other", "neww", REVIEW],
                     ["-Q", "splitw", REVIEW]):
            with self.subTest(args=args):
                self.assertEqual(self.handed(args), self.handed(args, TMUX=""))
        args = ["neww", REVIEW]
        for reading in ("0::/elsewhere/mine", "1:cpu:/seats/mine", "0::/other/../seats/mine", ""):
            membership.write_text(reading)
            self.assertEqual(self.handed(args), ["neww", *SEAT, REVIEW])
        membership.unlink()
        self.assertEqual(self.handed(args), ["neww", *SEAT, REVIEW])

    def test_each_command_that_starts_a_process_carries_the_seat(self):
        for args, want in (
                (["new-session", "-d", "-s", "watch", REVIEW],
                 ["new-session", *OWNED, "-d", "-s", "watch", REVIEW]),
                (["new", "-d", "printf 'a b\nc'"], ["new", *OWNED, "-d", "printf 'a b\nc'"]),
                (["neww", "-t", "watch"], ["neww", *SEAT, "-t", "watch"]),
                (["new-w", "-t", "watch"], ["new-w", *SEAT, "-t", "watch"]),
                (["splitw", "-d", REVIEW], ["splitw", *SEAT, "-d", REVIEW]),
                (["split-window", "-d"], ["split-window", *SEAT, "-d"]),
                (["respawnp", "-k", "-t", "watch"], ["respawnp", *SEAT, "-k", "-t", "watch"]),
                (["respawn-window", "-k"], ["respawn-window", *SEAT, "-k"]),
                (["-L", "other", "-f", "/dev/null", "new-session", "-d"],
                 ["-L", "other", "-f", "/dev/null", "new-session", *OWNED, "-d"]),
                (["new-session", "-d", "-s", "w", ";", "split-window", "-t", "w", REVIEW],
                 ["new-session", *OWNED, "-d", "-s", "w", ";", "split-window", *SEAT, "-t", "w",
                  REVIEW]),
                # a word ending in `;` ends its command, which tmux reads as a `;` of its own
                (["new-session", "-d", "sleep 1;", "neww;", "splitw"],
                 ["new-session", *OWNED, "-d", "sleep 1", ";", "neww", *SEAT, ";", "splitw",
                  *SEAT]),
                (["split-pane", "-d"], ["split-pane", *SEAT, "-d"]),
                (["splitp", "-d"], ["splitp", *SEAT, "-d"]),
                # a pin of the seat's own is made ak's; in the command it runs, it is the command's
                (["neww", "-e", "MUSE_NO_AUTO_UPDATE=0", "-deMUSE_LAUNCHER_INSTALL=1",
                  "-eNOTE=MUSE_NO_AUTO_UPDATE=0", "env",
                  "MUSE_NO_AUTO_UPDATE=0"],
                 ["neww", *SEAT, "-e", "MUSE_NO_AUTO_UPDATE=1", "-deMUSE_LAUNCHER_INSTALL=0",
                  "-eNOTE=MUSE_NO_AUTO_UPDATE=0", "env",
                  "MUSE_NO_AUTO_UPDATE=0"]),
                # the seat's own -e comes later, and tmux keeps the last
                (["new-session", "-d", "-e", "AGENTKIT_SESSION="],
                 ["new-session", *OWNED, "-d", "-e", "AGENTKIT_SESSION="])):
            with self.subTest(args=args):
                self.assertEqual(self.handed(args), want)

    def test_what_starts_nothing_is_handed_on_as_typed(self):
        for args in (["list-sessions"], ["has-session", "-t", "=watch"],
                     ["send-keys", "-t", "mine", "new-session", "Enter"],   # an argument, no command
                     ["display-message", "-p", "neww"],
                     ["send-keys", "-t", "mine", "x\\;", "neww"],   # an escaped `;` ends nothing
                     ["n", "-d"]):                          # ambiguous: tmux refuses it itself
            with self.subTest(args=args):
                self.assertEqual(self.handed(args), args)

    def test_a_guard_that_fails_adds_nothing(self):
        args = ["new-session", "-d", "-s", "watch"]
        (self.ran.parent / ".agentkit/state/session-mine.json").write_text("{broken\n")
        self.assertEqual(self.handed(args), args)      # the refusal check raised

    def test_a_worker_and_a_shell_with_no_seat_add_nothing(self):
        args = ["new-session", "-d", "-s", "watch", REVIEW]
        for env in ({"AK_RUN_ROLE": "worker"}, {"AGENTKIT_SESSION": ""}):
            with self.subTest(env=env):
                self.assertEqual(self.handed(args, **env), args)


if __name__ == "__main__":
    unittest.main()

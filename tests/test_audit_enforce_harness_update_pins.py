"""Finding 12: real launch boundaries, with offline harnesses and repo-local state."""

import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, statusbar, update
from fixtures import akconfig, fakeadapter, installer, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class PinnedHome(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix=".ak-test-pins-", dir=REPO))
        root = self.root = Path(tmp)
        binaries = root / "bin"
        binaries.mkdir()
        (root / "sockets").mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(root), "TMPDIR": str(root), "XDG_CONFIG_HOME": str(root / ".config"),
            "PATH": f"{binaries}:/usr/bin:/bin", "PIN_RECORD": str(root / "launches.jsonl"),
            "TMUX_TMPDIR": str(root / "sockets"), "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "AGENTKIT_DISCORD_WEBHOOK": "off",
        }))
        os.environ.pop(config.ADAPTER_DIR_ENV, None)
        os.environ.pop("TMUX", None)
        # Deliberately hostile inherited values, with no interactive shell initialization.
        os.environ.update(MUSE_NO_AUTO_UPDATE="0", MUSE_LAUNCHER_INSTALL="1", DISABLE_AUTOUPDATER="0")
        self.enterContext(patch.multiple(config, HOME=root / ".agentkit", **{
            name: root / ".agentkit" / name.lower()
            for name in ("TMP", "STATE", "RUNS", "WT", "SECRETS", "ENV", "WORK")
        }))
        self.enterContext(patch.object(tempfile, "tempdir", None))     # a Home goes in this TMPDIR
        config.ensure_dirs()
        launcher = binaries / "muse"
        launcher.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
record = pathlib.Path(os.environ["PIN_RECORD"])
pin = os.environ.get("MUSE_NO_AUTO_UPDATE")
install = os.environ.get("MUSE_LAUNCHER_INSTALL")
with record.open("a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "pin": pin, "install": install}) + "\\n")
if install == "1" or pin != "1":
    record.with_suffix(".updated").write_text("updated")
if "--version" in sys.argv:
    print("Muse Code 1.1.1")
    print("build 1.1.1-R2514.1 (commit abcdef123)")
else:
    print('{"payload":{"kind":"run_terminal","text":"offline"}}')
''')
        launcher.chmod(0o755)


def records(root):
    return [json.loads(line) for line in (root / "launches.jsonl").read_text().splitlines()]


def muse():
    return next(h for h in update.harnesses() if h["name"] == "muse")


def adapter(*args):
    return subprocess.run([str(REPO / "adapters/muse.sh"), *args],
                          text=True, capture_output=True, check=True)


class HarnessUpdatePins(PinnedHome):
    def test_interactive_headless_and_install_checks_are_pinned(self):
        root = self.root
        prompt = root / "prompt.md"
        prompt.write_text("offline fixture")
        adapter("run", "fake model", "ultra", str(root), str(prompt), str(root / "out"))
        assert (root / "out/final.md").read_text().strip() == "offline"
        for session in ([], ["resume-me"]):
            cmd = shlex.split(adapter("interactive", "fake model", "ultra", *session).stdout)
            subprocess.run(cmd, check=True, capture_output=True)
            argv = records(root)[-1]["argv"]
            assert argv[argv.index("--model") + 1] == "fake model"
            assert argv[argv.index("--reasoning-effort") + 1] == "ultra"
        installed = adapter("install").stdout
        assert "build 1.1.1-R2514.1 (commit abcdef123)" in installed
        assert all(r["pin"] == "1" and r["install"] == "0" for r in records(root))
        assert not (root / "launches.updated").exists()

    def test_version_and_dry_run_preserve_build_identity(self):
        root = self.root
        for name in ("claude", "codex"):
            path = root / "bin" / name
            path.write_text('#!/bin/sh\n[ "$DISABLE_AUTOUPDATER" = 1 ] || exit 9\necho "1.0.0 (full build)"\n')
            path.chmod(0o755)
        identity = update.version(muse())
        assert identity == "Muse Code 1.1.1; build 1.1.1-R2514.1 (commit abcdef123)"
        out = io.StringIO()
        with redirect_stdout(out):
            assert update.main(["--dry-run"]) == 0
        assert identity in out.getvalue()
        assert "frozen installed release" in out.getvalue()
        assert "versioned reinstall" in out.getvalue()
        assert all(r["pin"] == "1" and r["install"] == "0" for r in records(root))
        assert not (root / "launches.updated").exists()
        (root / "bin/muse").write_text('#!/bin/sh\necho "Muse 1.1.1 broken"\nexit 1\n')
        assert update.version(muse()) == ""

    def test_only_explicit_upgrade_enables_installer(self):
        root = self.root
        with (root / "update.log").open("w") as fh:
            assert update.step(muse()["upgrade"], fh, muse()["env"])
        assert records(root) == [{"argv": [], "pin": "1", "install": "1"}]
        assert (root / "launches.updated").exists()

    def test_a_bare_muse_in_a_run_updates_nothing(self):
        with Home() as home:
            rig = Rig(home, "acme")
            akconfig.write(home, ["opus", "astra"])
            fakeadapter.install(home, claude="work", codex="pass")
            home.fake("muse", '#!/bin/sh\necho "$MUSE_NO_AUTO_UPDATE $MUSE_LAUNCHER_INSTALL"\n')
            task = taskfile.write(home, rig.path, done_when=(
                "test -f retry.txt", 'test "$(muse --version)" = "1 0"'))
            done = home.ak("run", str(task), "--no-merge", timeout=300,     # from a hostile shell
                           env={"MUSE_NO_AUTO_UPDATE": "0", "MUSE_LAUNCHER_INSTALL": "1"})
            self.assertEqual(done.code, 0, done.out + done.err)

    def test_detached_seat_pins_its_command_with_stale_tmux_environment(self):
        root = self.root
        assert shutil.which("tmux"), "offline detached coverage requires tmux"
        cfg = {"models": {"fixture": {"harness": "muse", "model": "fake model", "effort": "ultra",
                                       "provider": "meta"}}, "providers": {"meta": {}}}
        conf = root / "tmux.conf"
        conf.write_text("set -g remain-on-exit on\nset -g default-shell /bin/bash\n")
        self.enterContext(patch.object(orch, "tmux_conf", lambda: conf))
        self.enterContext(patch.object(statusbar, "dress", lambda *a, **kw: None))
        # The private tmux server needs no unit in the host's real systemd manager.
        self.enterContext(patch.object(orch, "user_manager", return_value=False))
        cmd, conversation = orch.fresh_command(cfg, "fixture")
        assert conversation is None
        # This checkout's absolute path exceeds Unix's socket length limit. A relative -S
        # keeps the real socket in this repository, as in the existing retention tests.
        # The pane must share the server's cwd so its inherited $TMUX names that socket.
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root / "sockets")
        def tmux_argv(socket, *args):
            assert socket == "agentkit-test"
            return ["tmux", "-L", "agentkit-test", "-S", "./agentkit-test", *args]
        self.enterContext(patch.object(orch, "tmux_argv", tmux_argv))
        try:
            orch.start("pin-fixture", Path.cwd(), cmd)
            deadline = time.monotonic() + 30
            # the adapter asks muse what it knows before the pane starts one: wait for the pane's
            while not (seat := [r for r in records(root) if "--model" in r["argv"]]):
                assert time.monotonic() < deadline, "the pane started no muse"
                time.sleep(.02)
            assert seat[0]["pin"] == "1"
            assert seat[0]["install"] == "0"
            # so is a bare `muse` its shell runs, which no adapter's line pins
            orch.start("bare-fixture", Path.cwd(), ["muse", "bare"])
            while not (bare := [r for r in records(root) if r["argv"] == ["bare"]]):
                assert time.monotonic() < deadline, "the bare muse never ran"
                time.sleep(.02)
            assert (bare[0]["pin"], bare[0]["install"]) == ("1", "0")
            assert not (root / "launches.updated").exists()
        finally:
            subprocess.run(tmux_argv("agentkit-test", "kill-server"), capture_output=True)

    def test_what_a_seat_starts_in_tmux_updates_nothing(self):
        with Home() as home:
            installer.prepare(home)
            launcher = home.write("opt/muse/muse", """#!/usr/bin/env bash
# the rule of Meta's launcher: unless told not to, it updates an hour after its last check, whose
# date is beside the file any link to it leads to
date=$(dirname "$(readlink -f "$0")")/.muse-update-checked-at
[ "$MUSE_NO_AUTO_UPDATE" = 1 ] || (($(date +%s) - $(<"$date") < 3600)) ||
  echo "$1" >>"$HOME/updated"
echo "$1" >>"$HOME/ran"
""")
            launcher.chmod(0o755)
            (home.path / ".local/bin").mkdir(parents=True)
            (home.path / ".local/bin/muse").symlink_to(launcher)
            home.write("opt/muse/.muse-version", "1.1.1-R2514.1\n")
            home.write("opt/muse/.muse-update-checked-at", "1798346895\n")
            def tmux(*words):       # a server from a shell in which Muse updates itself
                done = home.run("tmux", "-L", "acme", *words, env={"MUSE_NO_AUTO_UPDATE": "0"})
                self.assertEqual(done.code, 0, done.err)
            tmux("new-session", "-d", "-s", "work", "sleep 60")
            done = installer.run(home, "--server")
            self.assertEqual(done.code, 0, done.out + done.err)
            starts = ("new-window -d", "run-shell -b", "pipe-pane")
            for start in starts:
                tmux(*start.split(), "-t", "work:", f"~/.local/bin/muse '{start}'")
            ran, deadline = home.path / "ran", time.monotonic() + 30
            while not ran.exists() or not {*starts} <= {*ran.read_text().splitlines()}:
                self.assertLess(time.monotonic(), deadline, "not every muse ran")
                time.sleep(.02)
            self.assertFalse((home.path / "updated").exists())

    def test_a_grok_started_by_hand_updates_nothing(self):
        with Home() as home:
            installer.prepare(home)
            home.write(".local/bin/grok", f"""#!{sys.executable}
# the rule of its guide: it updates on launch unless its environment or its settings say not to
import os, pathlib, tomllib
os.chdir(pathlib.Path.home())
cli = tomllib.loads(pathlib.Path(".grok/config.toml").read_text()).get("cli", {{}})
told = os.environ.get("GROK_DISABLE_AUTOUPDATER") == "1" or cli.get("auto_update") is False
pathlib.Path("ran").write_text("as it was" if told else "updated")
""").chmod(0o755)
            mine = ('# mine\n[ui]\nb = 1\na = 2\n\n[cli]  # its installer\'s\ninstaller = "internal"\n'
                    'auto_update = true  # on launch\n\n[acme]\nauto_update = true\n')
            kept, link = home.write("dotfiles/grok.toml", mine), home.path / ".grok/config.toml"
            link.parent.mkdir()
            link.symlink_to(kept)
            def tmux(*words):
                done = home.run("tmux", "-L", "acme", *words)
                self.assertEqual(done.code, 0, done.err)
            tmux("new-session", "-d", "-s", "work", "sleep 60")     # older than the switches
            for _ in range(2):
                done = installer.run(home, "--server")
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertEqual(kept.read_text(), mine.replace("true", "false", 1))
                self.assertTrue(link.is_symlink())
            tmux("new-window", "-d", "-t", "work:", "~/.local/bin/grok; tmux -L acme wait-for -S ran")
            tmux("wait-for", "ran")
            self.assertEqual((home.path / "ran").read_text(), "as it was")
            off = "[cli]\nauto_update = false\n"
            for before, after in (("", off), ("a = 1", "a = 1\n" + off), ("[cli]\n[b]\n", off + "[b]\n"),
                                  ("not toml\n", None), ('cli.installer = "internal"\n', None),
                                  ("cli = { auto_update = true }\n", None)):
                with self.subTest(before):
                    kept.write_text(before)
                    done = home.run("bash", str(REPO / "adapters/grokbuild.sh"), "hooks")
                    self.assertEqual((done.code, kept.read_text()), (0, after or before), done.err)
                    self.assertEqual([str(link) in line for line in done.err.splitlines()],
                                     [] if after else [True])

    def test_an_antigravity_in_a_terminal_opened_by_hand_updates_nothing(self):
        with Home() as home:
            installer.prepare(home)
            home.fake("agy", '#!/bin/sh\n[ "$AGY_CLI_DISABLE_AUTO_UPDATE" = true ] || echo updated\n')
            shell, rc = ("zsh", ".zshrc") if sys.platform == "darwin" else ("bash", ".bashrc")
            wrote = []
            for _ in range(2):
                done = installer.run(home, "--server")
                self.assertEqual(done.code, 0, done.out + done.err)
                wrote.append((home.path / rc).read_text())
            self.assertEqual(*wrote)
            done = home.run(shell, "-ic", "agy")
            self.assertEqual((done.code, done.out), (0, ""), done.err)

    def test_a_muse_outside_home_is_changed_from_the_accounts_own_home_alone(self):
        with Home() as home:
            home.fake("muse", "#!/bin/sh\nexit 1\n")        # on PATH, beside this HOME
            (home.bin / ".muse-version").write_text("1.1.1-R2514.1\n")
            date = home.bin / ".muse-update-checked-at"
            date.write_text("1798346895\n")
            def hooks():
                done = home.run("bash", str(REPO / "adapters/muse.sh"), "hooks")
                self.assertEqual((done.code, done.err), (0, ""))
                return date.read_text()
            self.assertEqual(hooks(), "1798346895\n")
            installer.own_home(home)
            self.assertEqual(hooks(), "9999999999\n")

    def test_installer_keeps_claude_and_codex_guards(self):
        # Run only the existing configuration/alias sections, in the fake HOME. Installing
        # packages, logins, cron and the live acceptance gates is deliberately outside this test.
        source = (REPO / "install.sh").read_text()
        start = source.index("# --- yolo") if "# --- yolo" in source else source.index("# (a) Claude")
        end = source.index("# --- (e) the phone key")
        prelude = f"ROLE=server\nREPO={shlex.quote(str(REPO))}\nPY3={shlex.quote(sys.executable)}\n"
        subprocess.run(["bash", "-c", prelude + source[start:end]], check=True, capture_output=True)
        settings = json.loads((self.root / ".claude/settings.json").read_text())
        assert settings["env"]["DISABLE_AUTOUPDATER"] == "1"
        assert "check_for_update_on_startup = false" in (self.root / ".codex/config.toml").read_text()
        # Run the actual offline assertion block too: a stale exact alias string here would
        # otherwise fail smoke.sh at landing after all unit tests passed.
        smoke = (REPO / "tests/smoke.sh").read_text()
        check = smoke[smoke.index("# --- 7b:"):smoke.index("# --- 7c:")]
        prelude += f"FAKE={shlex.quote(str(self.root))}\n"
        prelude += 'ok() { printf "%s\\n" "$*"; }\nno() { printf "%s\\n" "$*" >&2; exit 1; }\n'
        proc = subprocess.run(["bash", "-c", prelude + check], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "7b install.sh yolo defaults and update pins" in proc.stdout


if __name__ == "__main__":
    unittest.main()

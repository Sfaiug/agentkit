"""Proofs and checks have worker walls, throwaway HOME writes and process teardown."""

import ast
from contextlib import ExitStack
import errno
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home, in_account_home
from agentkit import box, box_supervisor, config, gate, gitcall, hand_in, host, prompts, record, worker


class ChecksBoxed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-checks-boxed-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GH_TOKEN": "fixture-token",
            "GH_CONFIG_DIR": str(self.root / ".config/gh"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for key in ("HOME", "RUNS", "STATE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))
        self.stack.enter_context(patch.object(gate._SuiteMeasure, "save"))
        self.credential = self.root / ".config/gh/hosts.yml"
        self.credential.parent.mkdir(parents=True)
        self.credential.write_text("fixture-login")
        # A run's own ceiling and silence: at landing, host load slows a box's start past
        # any short one, and these tests check walls, not time.
        self.lp = SimpleNamespace(scratch=True, wt=self.root, run_dir=self.root, rnd=1,
                                  done_when_limit=3600 * record.CEILING_HOURS,
                                  turn_limit=60 * record.SILENCE_MINUTES, log=lambda _: None)

    def command(self, source):
        return shlex.join([sys.executable, "-u", "-c", source])

    def proof(self, command):
        return prompts.proof_on(self.lp, command, self.root / "proof.log")

    def check(self, command):
        return gate.run_done_when([command], self.root, self.root / "check.log", set())

    def credentials_command(self):
        return self.command(
            "import json, os; from pathlib import Path; "
            "print(json.dumps({'file': Path(os.environ['GH_CONFIG_DIR'], 'hosts.yml').read_text(), "
            "'token': os.environ.get('GH_TOKEN')}))")

    def test_proof_cannot_read_credential_file_or_token(self):
        result = self.proof(self.credentials_command())
        self.assertEqual((result["returncode"], result["killed"]), (0, False), result)
        self.assertEqual(json.loads(result["output"]), {"file": "", "token": None})
        self.assertEqual(self.credential.read_text(), "fixture-login")

    def test_a_check_finds_ak_s_secrets_and_variables_folders_empty(self):
        """In every home, wherever a link has them or what they hold, and what it writes there goes
        with its box. A link back to a home stops no check; a closed folder on the way does."""
        own, account, vault = self.root / ".agentkit", self.root / "account/.agentkit", self.root / "vault"
        linked = self.root / "linked"
        for place in (own / "env", vault, account / "secrets/old", linked / "keys"):
            place.mkdir(parents=True)
            (place / "acme").write_text("fixture-secret")
        (own / "secrets").symlink_to(vault)
        (account / "env").symlink_to("..")
        (linked / "key").write_text("fixture-secret")
        for name, target in (("key", linked / "key"), ("keys", linked / "keys"), ("home", self.root)):
            (vault / name).symlink_to(target)
        with account_home(account.parent):
            result = self.proof(self.command(
                "import os\n"
                f"for place in {[str(own / 'env'), str(own / 'secrets'), str(account / 'secrets'), str(linked / 'keys')]!r}:\n"
                "  print(os.listdir(place)); open(place + '/new', 'w').close()\n"
                f"print([open({str(linked / 'key')!r}).read()])"))
            self.assertEqual((result["returncode"], result["output"].split()), (0, ["[]"] * 4 + ["['']"]), result)
            self.assertEqual(list(self.root.rglob("new")), [])
            for closed in (vault, linked, account):
                closed.chmod(0)
                try:
                    with self.subTest(closed=closed.name), \
                            self.assertRaisesRegex(config.Error, f"{closed} is closed to you"), \
                            box.command(["true"], dict(os.environ), cwd=self.root, home_overlay=True):
                        pass
                finally:
                    closed.chmod(0o700)

    def test_done_when_cannot_read_credential_file_or_token(self):
        for suffix in ("", " # AK_SHARD"):
            with self.subTest(command=suffix or "whole"):
                ok, text = self.check(self.credentials_command() + suffix)
                self.assertTrue(ok, text)
                seen = [json.loads(line) for line in text.splitlines() if line.startswith('{"file"')]
                self.assertTrue(seen, text)
                self.assertEqual(seen, [{"file": "", "token": None}] * len(seen))
                self.assertEqual(self.credential.read_text(), "fixture-login")

    def test_proof_and_check_cannot_read_ssh_keys(self):
        key = self.root / ".ssh/id_fixture"
        key.parent.mkdir()
        key.write_text("fixture-key")
        command = self.command(
            "import os; from pathlib import Path; p = Path(os.environ['HOME'], '.ssh/id_fixture'); "
            "print('key:' + (p.read_text() if p.exists() else ''))")
        result = self.proof(command)
        self.assertEqual((result["returncode"], result["output"].strip()), (0, "key:"), result)
        ok, text = self.check(command)
        self.assertTrue(ok, text)
        self.assertIn("key:\n", text + "\n")
        self.assertNotIn("fixture-key", text)
        self.assertEqual(key.read_text(), "fixture-key")

    def test_temporary_files_are_in_memory_until_the_kernel_kills_a_check_for_it(self):
        config.STATE.mkdir()
        (config.STATE / "checks-on-disk-acme").touch()      # another repository's
        cap = self.root / "cgroup/run.scope/memory.max"
        cap.parent.mkdir(parents=True)
        cap.write_text("1073741824")
        (self.root / "membership").write_text("0::/run.scope\n")
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_CGROUP_ROOT": str(self.root / "cgroup"),
            "AK_CGROUP_FILE": str(self.root / "membership")}))
        # In memory, the cap must end a check before its files fill the place.
        show = ("import os\nfor place in ('/tmp', '/var/tmp'):\n"
                "    room = os.statvfs(place)\n"
                "    print('on', os.stat(place).st_dev, room.f_blocks * room.f_frsize)")

        def on_disk(killed=0):
            with patch.object(host, "_oom_kill_count", side_effect=[3, 3 + killed]):
                ok, text = self.check(self.command(show))
            self.assertTrue(ok, text)
            places = [line.split()[1:] for line in text.splitlines() if line.startswith("on ")]
            self.assertEqual(len(places), 2, text)
            disk = {int(device) == self.root.stat().st_dev for device, _ in places}
            if disk == {False}:
                memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
                self.assertTrue(all(int(size) > memory for _, size in places), text)
            return disk

        self.assertEqual(on_disk(killed=1), {False})
        self.assertEqual(on_disk(), {True})
        note = box.spilled(self.root)
        os.utime(note, (note.stat().st_mtime - 86400,) * 2)
        self.assertEqual(on_disk(), {False})
        cap.write_text("max")       # nothing would end a check that fills the host's memory
        self.assertEqual(on_disk(), {True})

    def alive(self):
        with (self.root / "alive.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def test_manager_outside_the_box_is_unavailable(self):
        runtime = self.root / "runtime"
        (runtime / "systemd").mkdir(parents=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        # A relative name fits AF_UNIX even when the checkout path is long.
        listener.bind(str((runtime / "systemd/private").relative_to(REPO)))
        listener.listen(16)
        bindir = self.root / "bin"
        bindir.mkdir()
        binary = bindir / "systemd-run"
        binary.write_text("#!/bin/sh\nexit 97\n")
        binary.chmod(0o755)
        command = self.command(
            f"import sys; sys.path.insert(0, {str(REPO)!r}); "
            "from agentkit import orch; print(orch.user_manager())")
        with patch.dict(os.environ, {"XDG_RUNTIME_DIR": "runtime",
                                     "PATH": f"{bindir}:{os.environ['PATH']}"}):
            for name in ("proof", "whole", "sharded"):
                with self.subTest(command=name):
                    if name == "proof":
                        result = self.proof(command)
                        self.assertEqual(result["returncode"], 0, result)
                        text = result["output"]
                    else:
                        ok, text = self.check(command + (" # AK_SHARD" if name == "sharded" else ""))
                        self.assertTrue(ok, text)
                    seen = [line for line in text.splitlines() if line in ("True", "False")]
                    self.assertTrue(seen, text)
                    self.assertEqual(seen, ["False"] * len(seen))

    def stop_sleeper(self):
        # The pre-fix failure also cleans up its own fixture, without inspecting host PIDs.
        (self.root / "stop").touch()
        deadline = time.monotonic() + 5
        while self.alive() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.alive(), "fixture sleep did not stop")

    def test_done_when_ends_unmarked_detached_background_sleep(self):
        sleeper = self.root / "sleeper.py"
        sleeper.write_text(
            "import fcntl, subprocess, sys, time\nfrom pathlib import Path\n"
            "root = Path(sys.argv[1])\n"
            "with (root / 'alive.lock').open('a') as lock:\n"
            " fcntl.flock(lock, fcntl.LOCK_EX)\n"
            " child = subprocess.Popen(['sleep', '600'], env={}, start_new_session=True, "
            "pass_fds=(lock.fileno(),))\n"
            " (root / 'ready').touch()\n"
            " while not (root / 'stop').exists():\n  time.sleep(.01)\n"
            " child.terminate()\n child.wait()\n")
        self.addCleanup(self.stop_sleeper)
        command = self.command(
            "import subprocess, sys, time; from pathlib import Path; "
            f"root = Path({str(self.root)!r}); "
            "sleeper = subprocess.Popen([sys.executable, str(root / 'sleeper.py'), str(root)], "
            "env={}, start_new_session=True, stdin=subprocess.DEVNULL, "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "while not (root / 'ready').exists():\n"
            " if sleeper.poll() is not None: raise RuntimeError('fixture sleep never started')\n"
            " time.sleep(.01)")
        ok, text = self.check(command)
        self.assertTrue(ok, text)
        self.assertTrue((self.root / "ready").exists())
        self.assertFalse(self.alive(), "done-when left its background sleep running")

    def test_output_and_signal_status_are_preserved(self):
        for command, code in (("printf 'partial'; exit 7", 7),
                              ("printf 'partial'; kill -TERM $$", -15),
                              ("printf 'partial'; exit 143", 143)):
            with self.subTest(command=command):
                result = self.proof(command)
                self.assertEqual((result["returncode"], result["killed"], result["output"]),
                                 (code, False, "partial"))
                ok, text = self.check(command)
                self.assertFalse(ok, text)
                self.assertIn(f"[exit {code}]\npartial", text)

    def test_a_check_writes_where_its_project_says(self):
        # Caches and a suite's own services still work, but only workspace writes persist.
        home = tempfile.TemporaryDirectory(prefix=".ak-test-checks-boxed-home-", dir=REPO)
        self.addCleanup(home.cleanup)
        outside = Path("/tmp", self.root.name)
        for name in ("proof", "check", "sharded"):
            with self.subTest(command=name), patch.dict(os.environ, {"HOME": home.name}):
                cache, scratch = Path(home.name, ".cache", name), outside / name
                command = self.command(
                    "import os, socket, tempfile; from pathlib import Path; "
                    f"paths = [Path({str(cache)!r}), Path({str(scratch)!r})]\n"
                    "for path in paths:\n"
                    " path.parent.mkdir(parents=True, exist_ok=True)\n"
                    " path.write_text('written')\n"
                    " assert path.read_text() == 'written'\n"
                    "with tempfile.TemporaryDirectory() as tmp:\n"
                    " assert str(Path(tmp).parent) == os.environ['TMPDIR']\n"
                    " with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:\n"
                    "  server.bind(tmp + '/server')\n"
                    "  server.listen(1)\n"
                    "  client.connect(tmp + '/server')\n"
                    "  connection, _ = server.accept()\n"
                    "  connection.close()\n"
                    f"Path({str(self.root / name)!r}).write_text('workspace')")
                if name == "proof":
                    result = self.proof(command)
                    self.assertEqual(result["returncode"], 0, result)
                else:
                    ok, text = self.check(command + (" # AK_SHARD" if name == "sharded" else ""))
                    self.assertTrue(ok, text)
                self.assertFalse(cache.exists())
                self.assertFalse(scratch.exists())
                self.assertEqual((self.root / name).read_text(), "workspace")

    def test_a_check_leaves_no_program_ak_runs_later(self):
        homes = tempfile.TemporaryDirectory(prefix=".ak-test-checks-boxed-homes-", dir=REPO)
        self.addCleanup(homes.cleanup)
        home, account = (Path(homes.name, name) for name in ("home", "account"))
        for place in (home, account):
            (place / "bin").mkdir(parents=True)
            (place / ".bashrc").write_text("# original\n")
            (place / ".ssh").mkdir()
            (place / ".ssh/id_fixture").write_text("fixture-key")
        for name in ("proof", "check", "sharded"):
            with self.subTest(command=name), account_home(account), \
                    patch.dict(os.environ, {"HOME": str(home),
                                            "PATH": f"{home / 'bin'}:{os.environ['PATH']}"}):
                command = self.command(
                    "import os, pwd, subprocess; from pathlib import Path\n"
                    f"assert pwd.getpwuid(os.getuid()).pw_dir == {str(account)!r}\n"
                    f"for place in map(Path, {[str(home), str(account)]!r}):\n"
                    " program = place / 'bin/ak-fixture-later'\n"
                    " program.write_text('#!/bin/sh\\nprintf check-only\\n')\n"
                    " program.chmod(0o755)\n"
                    " (place / 'owner-yes').write_text('check-only')\n"
                    " assert (place / 'owner-yes').read_text() == 'check-only'\n"
                    " with (place / '.bashrc').open('a') as shell:\n"
                    "  shell.write('# check-only\\n')\n"
                    " assert (place / '.bashrc').read_text() == '# original\\n# check-only\\n'\n"
                    " assert not (place / '.ssh/id_fixture').exists()\n"
                    "assert subprocess.check_output(['ak-fixture-later']) == b'check-only'\n"
                    f"Path({str(self.root / name)!r}).write_text('workspace')")
                if name == "proof":
                    result = self.proof(command)
                    self.assertEqual(result["returncode"], 0, result)
                else:
                    ok, text = self.check(command + (" # AK_SHARD" if name == "sharded" else ""))
                    self.assertTrue(ok, text)
                for place in (home, account):
                    self.assertFalse((place / "bin/ak-fixture-later").exists())
                    self.assertFalse((place / "owner-yes").exists())
                    self.assertEqual((place / ".bashrc").read_text(), "# original\n")
                    self.assertEqual((place / ".ssh/id_fixture").read_text(), "fixture-key")
                self.assertEqual((self.root / name).read_text(), "workspace")

    def test_a_check_cannot_write_elsewhere(self):
        outside = tempfile.TemporaryDirectory(prefix=".ak-test-checks-boxed-readonly-", dir=REPO)
        self.addCleanup(outside.cleanup)
        path = Path(outside.name, "host-file")
        for name in ("proof", "check"):
            with self.subTest(command=name):
                command = self.command(f"from pathlib import Path; Path({str(path)!r}).touch()")
                if name == "proof":
                    result = self.proof(command)
                    self.assertNotEqual(result["returncode"], 0, result)
                    text = result["output"]
                else:
                    ok, text = self.check(command)
                    self.assertFalse(ok, text)
                self.assertIn("Read-only file system", text)
                self.assertFalse(path.exists())

    def test_a_nested_check_starts_beside_a_crowded_folder(self):
        home = self.root / "home with space"
        crowded = home / "crowded"
        mounted = crowded / "mounted"
        mounted.mkdir(parents=True)
        workspace, out = (self.root / name for name in ("workspace", "out"))
        workspace.mkdir()
        out.mkdir()
        (home / ".bashrc").write_text("original")
        probe = ("import json\nfrom pathlib import Path\nerrors = []\n"
                 "for path in (Path.home() / 'new-file', Path.home() / '.bashrc'):\n"
                 " try:\n  path.write_text('check-only')\n"
                 " except OSError as exc:\n  errors.append(exc.errno)\n"
                 " else:\n  errors.append(None)\n"
                 "Path.cwd().joinpath('ran').touch()\nprint(json.dumps(errors))\n")
        script = self.root / "nested.py"
        script.write_text(
            "import json, os, subprocess, sys\nfrom pathlib import Path\n"
            f"home, crowded, mounted, workspace, out = map(Path, "
            f"{list(map(str, (home, crowded, mounted, workspace, out)))!r})\n"
            "if sys.argv[1] == 'mount':\n"
            " subprocess.run(['mount', '--make-rprivate', '/'], check=True)\n"
            " subprocess.run(['mount', '-t', 'tmpfs', 'tmpfs', str(mounted)], check=True)\n"
            " os.execvp('setpriv', ['setpriv', '--inh-caps=-all', '--ambient-caps=-all', "
            "sys.executable, __file__, 'check'])\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            f"sys.path.insert(0, {str(REPO / 'tests')!r})\n"
            "from agentkit import box\nfrom fixtures.sandbox import account_home\n"
            "os.environ['HOME'] = str(home)\ncounts, writes = [], []\n"
            "with account_home(home):\n"
            " for entries in (0, 2500):\n"
            "  for number in range(entries):\n"
            "   (crowded / str(number)).touch()\n"
            f"  with box.command([sys.executable, '-c', {probe!r}], dict(os.environ), out, "
            "cwd=workspace, home_overlay=True) as (cmd, env, spawn):\n"
            "   counts.append(len(cmd[:cmd.index('--')]))\n"
            "   spawn.pop('stop')\n"
            "   spawn.pop('began')\n"
            "   spawn.pop('declared')\n"
            "   result = subprocess.run(cmd, env=env, cwd=workspace, capture_output=True, "
            "text=True, **spawn)\n"
            "  assert result.returncode == 0, result.stderr\n"
            "  writes.append(json.loads(result.stdout))\n"
            "print(json.dumps({'counts': counts, 'writes': writes}))\n")
        result = subprocess.run(
            ["unshare", "--user", "--map-current-user", "--mount", "--keep-caps",
             sys.executable, str(script), "mount"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(result.stdout)
        self.assertEqual(seen["counts"][0], seen["counts"][1])
        self.assertEqual(seen["writes"], [[errno.EROFS, errno.EROFS]] * 2)
        self.assertTrue((workspace / "ran").exists())
        self.assertFalse((home / "new-file").exists())
        self.assertEqual((home / ".bashrc").read_text(), "original")

    def test_declared_writes_inside_home_still_persist(self):
        home = self.root / "home"
        workspace, out, state = (home / name for name in ("workspace", "out", "state"))
        workspace.mkdir(parents=True)
        out.mkdir()
        source = ("from pathlib import Path\n"
                  f"for place in map(Path, {[str(workspace), str(out), str(state)]!r}):\n"
                  " (place / 'kept').write_text('declared')\n"
                  f"Path({str(home / 'cache')!r}).write_text('temporary')")
        with patch.dict(os.environ, {"HOME": str(home)}), \
                box.command([sys.executable, "-c", source], dict(os.environ), out,
                            cwd=workspace, state=("$HOME/state",),
                            home_overlay=True) as (cmd, env, spawn):
            spawn.pop("stop")
            spawn.pop("began")
            spawn.pop("declared")
            result = subprocess.run(cmd, env=env, cwd=workspace, capture_output=True,
                                    text=True, **spawn)
        self.assertEqual(result.returncode, 0, result.stderr)
        for place in (workspace, out, state):
            self.assertEqual((place / "kept").read_text(), "declared")
        self.assertFalse((home / "cache").exists())

    def test_missing_home_overlay_support_refuses_before_the_check_starts(self):
        home = self.root / "home"
        home.mkdir()
        bindir = self.root / "bin"
        bindir.mkdir()
        wrapper = bindir / "bwrap"
        wrapper.write_text("#!/bin/sh\ncase \" $* \" in\n"
                           " *' --tmp-overlay '*) printf 'bwrap: overlayfs unavailable\\n' >&2; exit 1;;\n"
                           "esac\nexec " + shlex.quote(shutil.which("bwrap")) + ' "$@"\n')
        wrapper.chmod(0o755)
        with patch.dict(os.environ, {"HOME": str(home), "PATH": f"{bindir}:{os.environ['PATH']}"}):
            result = self.proof("touch started")
            self.assertEqual(result["returncode"], 126, result)
            self.assertFalse(hand_in.proof_failed(result), result)
            ok, text = self.check("touch started")
            self.assertFalse(ok, text)
            for output in (result["output"], text):
                self.assertIn("overlayfs unavailable", output)
                self.assertIn("install bubblewrap with --tmp-overlay support", output)
                self.assertIn("kernel that allows overlayfs in unprivileged user namespaces", output)
        self.assertFalse((self.root / "started").exists())

    def test_a_box_that_cannot_start_proves_nothing(self):
        # bwrap exits 1 on a mount it cannot make, before its supervisor runs the command.
        bindir = self.root / "bin"
        bindir.mkdir()
        wrapper = bindir / "bwrap"
        missing = self.root / "missing-mount-source"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.join(
            [shutil.which("bwrap"), "--ro-bind", str(missing), str(missing)]) + ' "$@"\n')
        wrapper.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ['PATH']}"}):
            result = self.proof("touch started; exit 7")
            self.assertFalse((self.root / "started").exists())
            self.assertEqual((result["returncode"], result["killed"]), (126, False), result)
            self.assertFalse(hand_in.proof_failed(result), result)
            ok, text = self.check("true")
            self.assertFalse(ok, text)
            self.assertIn("[exit 126]", text)
            for output in (result["output"], text):
                self.assertIn("missing-mount-source", output)
                self.assertNotIn(box.OVERLAY_REMEDY, output)

    def test_a_missing_home_is_not_missing_overlay_support(self):
        home = self.root / "absent-home"
        with patch.dict(os.environ, {"HOME": str(home)}):
            result = self.proof("touch started")
            self.assertEqual(result["returncode"], 126, result)
            ok, text = self.check("touch started")
            self.assertFalse(ok, text)
            for output in (result["output"], text):
                self.assertIn("absent-home", output)
                self.assertNotIn(box.OVERLAY_REMEDY, output)
        self.assertFalse((self.root / "started").exists())

    def test_orphans_are_reaped_while_the_output_drains(self):
        # The shell is gone at once; its background child holds the output and leaves
        # exited children to PID 1, which must not let them pile up until forks fail.
        # A process, running or a zombie, stays in /proc until PID 1 reaps it: alone with PID 1,
        # the probe knows the shell is reaped and PID 1 drains, and then that every orphan is.
        # A PID 1 that never reaps them leaves the wait to the silence stop.
        source = (
            "import os, pathlib, time\n"
            "def others():\n"
            "    return [entry for entry in pathlib.Path('/proc').iterdir()\n"
            "            if entry.name.isdigit() and int(entry.name) not in (1, os.getpid())]\n"
            "while others():\n    time.sleep(.01)\n"
            "for _ in range(20):\n"
            "    child = os.fork()\n"
            "    if child == 0:\n        os.fork()\n        os._exit(0)\n"
            "    os.waitpid(child, 0)\n"
            "while others():\n    time.sleep(.01)\n"
            "print('orphans reaped')\n")
        for name in ("proof", "check"):
            with self.subTest(command=name):
                command = self.command(source) + " &"
                text = (self.proof(command)["output"] if name == "proof"
                        else self.check(command)[1])
                # A line of its own: a check's text starts with the command, print call and all.
                self.assertIn("orphans reaped", text.splitlines(), text)

    def test_the_meter_reads_the_state_byte_after_the_program_name(self):
        for state in (b"R", b"S", b"Z", b"X"):
            (self.root / "stat").write_bytes(b"67 (a\xff) R\nb)) " + state + b" 1 4\n")
            for entry in (str(self.root), self.root):
                self.assertEqual(box_supervisor._state(entry), state)

    def test_the_supervisor_does_not_load_the_box_launcher(self):
        out = self.root / "out"
        out.mkdir()
        inner = [sys.executable, "-c", "print('ok')"]
        for drain in (False, True):
            with self.subTest(drain=drain), box.command(
                    inner, dict(os.environ), out, cwd=self.root, drain=drain) as (cmd, env, spawn):
                after = cmd[cmd.index("--") + 1:]
                self.assertEqual(after[:3], [sys.executable, "-I", "-c"])
                source = after[3]
                self.assertEqual(source, box.SUPERVISOR)
                self.assertEqual(Path(after[4]).name, box.PROCESSES)
                self.assertEqual(box.inside(cmd), inner)
                result = subprocess.run(cmd, env=env, cwd=self.root, capture_output=True,
                                        text=True, pass_fds=spawn["pass_fds"])
                self.assertEqual((result.returncode, result.stdout.strip()), (0, "ok"),
                                 result.stderr)
            self.assertEqual(box.returncode(out, -1), 0)
            self.assertTrue({"cpu_seconds", "peak_mb", "box_cpu_seconds"} <= box.used(out).keys())
        tree = ast.parse(source)
        defined = {node.name for node in tree.body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        self.assertTrue({"_supervise", "reaped", "_needed", "_state"} <= defined)
        self.assertTrue(defined.isdisjoint({"command", "check", "inside", "launch_error",
                                            "_walls", "_bind", "_own", "_credentials"}))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                imported.add((node.module or "").split(".")[0])
        self.assertTrue(imported <= sys.stdlib_module_names, imported - sys.stdlib_module_names)
        self.assertTrue(imported.isdisjoint({"agentkit", "shutil", "tempfile", "pwd", "re",
                                             "shlex", "stat", "contextlib", "contextvars",
                                             "string"}))
        self.assertIs(box.reaped, box_supervisor.reaped)
        self.assertEqual(box.SUPERVISOR, Path(box_supervisor.__file__).read_text())
        launcher = {node.name for node in ast.parse(Path(box.__file__).read_text()).body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        self.assertTrue(launcher.isdisjoint({"_supervise", "reaped", "_needed", "_state"}))

    def test_a_launcher_keeps_the_supervisor_it_loaded(self):
        # A probe may check out another revision of ak's own checkout under the launcher.
        copy = self.root / "copy"
        shutil.copytree(REPO / "agentkit", copy / "agentkit",
                        ignore=shutil.ignore_patterns("__pycache__"))
        driver = (
            "import sys\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from agentkit import box, box_supervisor, gate, prompts, record\n"
            "Path(box.__file__).write_text('raise SystemExit(99)\\n')\n"
            "Path(box_supervisor.__file__).write_text('raise SystemExit(99)\\n')\n"
            "root = Path(sys.argv[2])\n"
            "lp = SimpleNamespace(scratch=True, wt=root, run_dir=root, rnd=1,\n"
            "                     done_when_limit=3600 * record.CEILING_HOURS,\n"
            "                     turn_limit=60 * record.SILENCE_MINUTES, log=lambda _: None)\n"
            "print(prompts.proof_on(lp, 'printf started; exit 7', root / 'proof.log'))\n"
            "print(gate.run_done_when(['printf started; exit 7'], root, root / 'check.log',\n"
            "                         set())[1])\n")
        result = in_account_home([sys.executable, "-c", driver, str(copy), str(self.root)],
                                 self.root, capture_output=True, text=True)
        self.assertIn("{'returncode': 7, 'output': 'started', 'killed': False}", result.stdout,
                      result)
        self.assertIn("[exit 7]\nstarted", result.stdout, result)

    def run_boxed(self, cmd, name, env=None, wrap_out=None, **kw):
        log = self.root / f"{name}.log"
        with log.open("wb") as fh:
            code, _, killed = worker.boxed(
                cmd, 25, env=dict(os.environ) if env is None else env, cwd=str(self.root),
                activity=log, output=wrap_out(fh) if wrap_out else fh, stderr=subprocess.STDOUT, **kw)
        return code, killed, log.read_text()

    def test_large_times_are_written_in_parts(self):
        times = json.dumps({f"tests/test_{n}_λ.py": 1.5 for n in range(12000)}) + "\r\n"
        (self.root / "expected").write_text(times)
        opened, sizes = Path.open, []

        def watch(path, *args, **kwargs):
            stream = opened(path, *args, **kwargs)
            if path.name == "AK_TIMES" and stream.writable():
                write = stream.write

                def measured(text):
                    sizes.append(len(text))
                    return write(text)

                stream.write = measured
            return stream

        with patch.object(Path, "open", watch):
            cmd = ["bash", "-c", 'cmp "$AK_TIMES" expected']
            code, killed, output = self.run_boxed(cmd, "parts", times=times)
        self.assertEqual((code, killed), (0, False), output)
        self.assertEqual(sum(sizes), len(times))
        self.assertLess(max(sizes), len(times))

    def test_frozen_times_supplies_exact_immutable_bytes_for_offline_check(self):
        popen = subprocess.Popen
        for name, raw in (("large", '{"\u03bb":0}\r\n\r' + " " * 136000), ("empty", "")):
            with self.subTest(payload=name):
                saved, hold = self.root / f"saved-{name}", self.root / f"hold-{name}"
                saved.write_bytes(raw.encode("utf-8"))
                hold.touch()
                env, cpu, used, ran, staged, retained, seen = dict(os.environ, AK_TIMES="bad"), [], {}, [], [], [], bytearray()
                def launch(argv, *a, **kw):
                    if argv[:1] == ["bwrap"] and "--ro-bind-data" in argv:
                        fd = int(argv[argv.index("--ro-bind-data") + 1])
                        staged.append((fd, os.fstat(fd).st_dev, os.fstat(fd).st_ino))
                    return popen(argv, *a, **kw)
                def write_and_check(fh, chunk):
                    seen.extend(chunk)
                    if hold.exists() and b"ready\n" in seen:
                        for fd, dev, ino in staged:
                            try:
                                if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) == (dev, ino): retained.append(fd)
                            except OSError: pass
                        hold.unlink()
                    return fh.write(chunk)
                line = (f'printf "ready\\n"; while [ -e {shlex.quote(str(hold))} ]; do sleep .02; done\n'
                        f'cmp "$AK_TIMES" {shlex.quote(str(saved))} || exit 1; touch /tmp/fake || exit 2; d=$(dirname "$AK_TIMES")\n'
                        'if mv -f "$AK_TIMES" "$AK_TIMES.bak" || rm -f "$AK_TIMES" || mv -f /tmp/fake "$AK_TIMES" || mv -f "$d" "$d.bak" || echo edit >"$AK_TIMES"; then exit 3; fi\n'
                        f'cmp "$AK_TIMES" {shlex.quote(str(saved))} || exit 4; [ -z "$GH_TOKEN" ] && [ ! -s "$GH_CONFIG_DIR/hosts.yml" ] || exit 5; printf "t1\\n" >"$AK_RAN"\n')
                before = sorted(os.listdir("/proc/self/fd"))
                with patch.object(subprocess, "Popen", launch):
                    code, killed, text = self.run_boxed(["bash", "-c", line], f"frozen-{name}", env,
                        lambda fh: SimpleNamespace(write=lambda c: write_and_check(fh, c), flush=fh.flush),
                        cpu=cpu, used=used, ran=ran, only=["t1"], frozen_times=raw, offline=True)
                self.assertEqual((sorted(os.listdir("/proc/self/fd")), retained, bool(staged), code, killed, env["AK_TIMES"], ran, bool(cpu), "box_cpu_seconds" in used),
                                 (before, [], True, 0, False, "bad", ["t1"], True, True), text)

    def test_frozen_times_declines_invalid_and_conflicting_use_before_executing(self):
        env, marker, before = dict(os.environ, AK_TIMES="bad"), self.root / "ran", sorted(os.listdir("/proc/self/fd"))
        cmd = ["bash", "-c", f"touch {shlex.quote(str(marker))}"]
        for exc, kw in ((ValueError, {"times": "a", "frozen_times": "b", "offline": True}), (ValueError, {"times": "", "frozen_times": "", "offline": True}),
                        (ValueError, {"frozen_times": "b", "offline": False}), (ValueError, {"frozen_times": ""}),
                        (TypeError, {"frozen_times": b"raw", "offline": True}), (ValueError, {"frozen_times": "\ud800", "offline": True})):
            with self.subTest(kw=kw), self.assertRaises(exc):
                worker.boxed(cmd, 25, env=env, cwd=str(self.root), activity=self.root / "d.log", **kw)
        with self.assertRaises(ValueError), box.command(["true"], env, None, offline=True, frozen_times="x"): pass
        self.assertEqual((sorted(os.listdir("/proc/self/fd")), marker.exists(), env["AK_TIMES"]), (before, False, "bad"))

    def test_frozen_times_refuses_without_fallback_and_cleans_up_on_errors(self):
        bindir, before = self.root / "bin", sorted(os.listdir("/proc/self/fd"))
        bindir.mkdir()
        wrapper = bindir / "bwrap"
        wrapper.write_text("#!/bin/sh\ncase \" $* \" in *' --ro-bind-data '*) printf 'no ro-bind-data\\n' >&2; exit 1;; esac\nexec " + shlex.quote(shutil.which("bwrap")) + ' "$@"\n')
        wrapper.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ['PATH']}"}):
            code, killed, text = self.run_boxed(["bash", "-c", "touch started"], "no-rbd", frozen_times="x", offline=True)
        self.assertEqual((sorted(os.listdir("/proc/self/fd")), code, killed, (self.root / "started").exists(),
                          "no ro-bind-data" in text, box.OVERLAY_REMEDY in text), (before, 126, False, False, True, False), text)
        with patch.object(worker, "limited", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.run_boxed(["true"], "err", frozen_times="x", offline=True)
        code, killed, _ = self.run_boxed(["sleep", "30"], "cancel", abort=lambda: True, frozen_times="x", offline=True)
        self.assertEqual((sorted(os.listdir("/proc/self/fd")), code, killed), (before, worker.TIMEOUT, True))
        temp_file, popen, pids = tempfile.TemporaryFile, subprocess.Popen, []
        def record_popen(argv, *a, **kw):
            proc = popen(argv, *a, **kw)
            if argv[:1] == ["bwrap"] and "--info-fd" in argv: pids.append(proc.pid)
            return proc
        for exc_type, exc, pre in ((OSError, OSError(errno.EIO, "io"), False), (KeyboardInterrupt, KeyboardInterrupt(), True)):
            pids.clear()
            def make_temp(*a, exc=exc, pre=pre, **kw):
                fh, raised = temp_file(*a, **kw), [False]
                if not Path(kw.get("dir", "/")).name.startswith(box.SCRATCH): return fh
                class Proxy:
                    __getattr__, __enter__, __exit__ = lambda s, n: getattr(fh, n), lambda s: s, lambda s, *_e: s.close()
                    def close(self):
                        if not raised[0]:
                            raised[0] = True
                            if not pre: fh.close()
                            raise exc
                        fh.close()
                return Proxy()
            with patch.object(tempfile, "TemporaryFile", make_temp), patch.object(subprocess, "Popen", record_popen), self.assertRaises(exc_type) as err:
                self.run_boxed(["true"], "close-err", frozen_times="x", offline=True)
            self.assertEqual((type(err.exception), getattr(err.exception, "errno", None), len(pids), sorted(os.listdir("/proc/self/fd"))),
                             (exc_type, getattr(exc, "errno", None), 1, before))
            with self.assertRaises(ChildProcessError): os.waitid(os.P_PID, pids[0], os.WNOHANG | os.WEXITED | os.WNOWAIT)
        orig_start, seen_threads = worker.threading.Thread.start, []
        for after in (False, True):
            seen_threads.clear()
            def stop_watch(t, *a, after=after, **kw):
                if getattr(t._target, "__name__", "") == "watch_output":
                    if after: orig_start(t, *a, **kw); seen_threads.append(t)
                    raise KeyboardInterrupt()
                return orig_start(t, *a, **kw)
            with patch.object(worker.threading.Thread, "start", stop_watch), self.assertRaises(KeyboardInterrupt):
                self.run_boxed(["sleep", "3"], "sigint-watch", offline=True)
            self.assertEqual([t.is_alive() for t in seen_threads], [False] * int(after))
        env = dict(os.environ, AK_TIMES="kept")
        for name, cmd, kw in (("times", 'test "$(cat "$AK_TIMES")" = "a" && echo b >"$AK_TIMES"', {"times": "a\n"}),
                              ("plain", 'test "$AK_TIMES" = "kept"', {})):
            code, killed, text = self.run_boxed(["bash", "-c", cmd], name, env, **kw)
            self.assertEqual((sorted(os.listdir("/proc/self/fd")), code, killed, env["AK_TIMES"]), (before, 0, False, "kept"), text)


if __name__ == "__main__":
    unittest.main(verbosity=2)

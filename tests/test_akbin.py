"""The answer key's runner keeps the program it runs away from the caller's world.

A test of the answer key runs a whole ak program, which reaches for tmux, GitHub and the owner's
units on its own; tests/fixtures/akbin.py is all that stands between it and the real ones.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import _BOX, _FILES, REAL_TMUX, SOCKET, Home, _strays, boxable
from fixtures.clock import Clock


class Exec:
    """A /proc entry whose reads come in turn, as from a process in the middle of an exec, the
    last of each for good."""

    def __init__(self, pid, **reads):
        self.name, self.reads = str(pid), reads

    def __truediv__(self, field):
        reads = self.reads[field]
        return SimpleNamespace(read_bytes=lambda: reads.pop(0) if len(reads) > 1 else reads[0])


class Runner(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def test_the_program_sees_none_of_the_callers_environment(self):
        planted = {"AGENTKIT_SESSION": "acme", "AK_RUN_ID": "run-1", "TMUX": "/tmp/x,1,0",
                   "TMUX_PANE": "%1", "CLAUDE_CONFIG_DIR": "/tmp/claude"}
        with patch.dict(os.environ, planted):
            done = self.home.run("env")
        lines = done.out.splitlines()
        names = {line.partition("=")[0] for line in lines}
        self.assertFalse(names & set(planted), done.out)
        self.assertIn(f"HOME={self.home.path}", lines)
        self.assertIn("AGENTKIT_GC_DISK_PERCENT=100", lines)
        unset = self.home.run("env", env={"AGENTKIT_GC_DISK_PERCENT": None})
        self.assertNotIn("AGENTKIT_GC_DISK_PERCENT",
                         {line.partition("=")[0] for line in unset.out.splitlines()})

    def test_a_host_tool_is_logged_and_refused(self):
        done = self.home.run("gh", "pr", "merge", "1")
        self.assertEqual(done.code, 1)
        self.assertEqual(self.home.calls("gh"), [["pr", "merge", "1"]])

    def test_a_terminal_on_stdin_carries_what_was_typed(self):
        done = self.home.run("sh", "-c", 'test -t 0 && read -r answer && echo "$answer"',
                             input="yes\n", tty=True, timeout=30)
        self.assertEqual((done.code, done.out), (0, "yes\n"))

    def test_a_hang_fails_and_leaves_nothing_running(self):
        with self.assertRaisesRegex(AssertionError, "still running after 1 s: sleep 60"):
            self.home.run(Path("sleep"), "60", timeout=1)     # an argument may be a Path

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "no /proc to find strays in")
    def test_a_hang_fails_while_a_detached_process_still_holds_its_output(self):
        with self.assertRaisesRegex(AssertionError, "still running after 1 s"):
            self.home.run("sh", "-c", "setsid sleep 60 & sleep 60", timeout=1)
        self.assertTrue(_strays(self.home.root, self.home.tmux_dir))

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "no /proc to find strays in")
    def test_a_process_the_program_detached_ends_with_the_home(self):
        done = self.home.run("sh", "-c", "setsid sleep 60 </dev/null >/dev/null 2>&1 & echo $!")
        pid = int(done.out)
        self.home.close()
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertFalse(self.home.root.exists())

    def test_a_process_caught_in_an_exec_is_found_once_the_exec_sets_its_environment(self):
        fields = [b"1"] * 50
        fields[23:25] = [b"0", b"0"]      # its environment being walked, its code not placed yet
        execing = b"7 (sh) " + b" ".join(fields)
        entries = [Exec(6, environ=[b""], stat=[execing]),        # stuck there for good
                   Exec(7, environ=[b"", b"", f"HOME={self.home.path}\0".encode()],
                        stat=[execing])]
        slept = []      # each sleep a second, so the stuck exec is given up after STUCK of them
        clock = Clock(slept.append)
        clock.monotonic = lambda: len(slept)
        with patch.object(Path, "glob", return_value=entries), patch("fixtures.akbin.time", clock):
            self.assertEqual(_strays(self.home.root, self.home.tmux_dir), [7])

    def test_each_box_is_probed_once_as_itself(self):
        self.addCleanup(boxable.cache_clear)
        mark = self.home.root / ".akbin-boxable"    # never the piece's own, which may be made
        for able, built, probes in ((_FILES, (True, False), [_FILES, _BOX]),
                                    (_BOX, (False, True), [_FILES, _BOX]),
                                    (None, (False, True), [_FILES])):    # by the marker _BOX left
            boxable.cache_clear()
            probed = []

            def bwrap(argv, **_kw):
                probed.append(tuple(argv[:-2]))
                return SimpleNamespace(returncode=int(probed[-1] != able))
            with self.subTest(able=able), \
                    patch.dict(os.environ, {"AKBIN_BOXABLE_FILE": str(mark)}), \
                    patch("fixtures.akbin.shutil.which", return_value="bwrap"), \
                    patch("fixtures.akbin.subprocess.run", bwrap):
                for _ in "12":
                    self.assertEqual((boxable(_FILES), boxable()), built)
                self.assertEqual(probed, probes)
                self.assertEqual(mark.exists(), built[1])

    def test_boxable_probes_the_requested_box_and_caches_each_independently(self):
        pid_box = (*_FILES, "--unshare-pid", "--proc", "/proc")
        self.addCleanup(boxable.cache_clear)
        for allowed in ((), (pid_box,), (pid_box, _BOX)):
            boxable.cache_clear()
            probed = []

            def bwrap(argv, **_kw):
                probed.append(tuple(argv))
                rc = 0 if any(tuple(argv) == (*box, "--", "true") for box in allowed) else 1
                return subprocess.CompletedProcess(argv, rc, "", "")

            with patch.dict(os.environ, {"AKBIN_BOXABLE_FILE": ""}), \
                    patch("fixtures.akbin.shutil.which", return_value="bwrap"), \
                    patch("fixtures.akbin.subprocess.run", bwrap):
                for _ in range(2):
                    self.assertEqual(boxable(pid_box), pid_box in allowed)
                    self.assertEqual(boxable(), _BOX in allowed)
                    self.assertEqual(boxable(_BOX), _BOX in allowed)
                    self.assertEqual(boxable(list(_BOX)), _BOX in allowed)
            self.assertEqual(probed, [(*pid_box, "--", "true"), (*_BOX, "--", "true")])

    @unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
    def test_a_file_run_in_one_box_waits_for_one_network_and_keeps_its_exit(self):
        built = self.home.log("built")
        bwrap = f'#!/bin/sh\necho box >>"{built}"\nexec {shutil.which("bwrap")} "$@"\n'
        case = self.home.path / "case.py"
        case.write_text(f"""import os, sys
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from fixtures.akbin import BOXED, Home, rerun_boxed
rerun_boxed()
if BOXED:
    with Home() as home:
        home.program = home.fake("ak", "#!/bin/sh\\nreadlink /proc/self/ns/net /proc/self/ns/pid\\n")
        tick = home.tick()
        assert tick.code == 0, tick.err
        net, pid = tick.out.splitlines()
        assert net == os.readlink("/proc/self/ns/net")
        assert pid != os.readlink("/proc/self/ns/pid")
print("boxed" if BOXED else "unboxed")
sys.exit(int(sys.argv[1]))
""")
        for script, code, said, boxes in ((bwrap, 0, "boxed\n", 1), (bwrap, 1, "boxed\n", 1),
                                          (bwrap, 3, "boxed\n", 1),
                                          ("#!/bin/sh\nexit 1\n", 0, "unboxed\n", 0)):
            with self.subTest(code=code, said=said):
                built.write_text("")
                self.home.fake("bwrap", script)
                # the box holds the folder of the program AK_BIN names, so the case is there
                done = self.home.run(sys.executable, case, str(code), env={"AK_BIN": str(case)})
                self.assertEqual((done.code, done.out), (code, said), done.err)
                self.assertEqual(built.read_text().count("box"), boxes)

    @unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
    def test_a_tick_waits_out_what_it_detached_however_long_it_runs(self):
        # as a run the tick resumes goes on in its box, past a minute on a loaded host
        slow = self.home.path / "slow-ak"
        slow.write_text("#!/bin/sh\nsetsid sh -c 'sleep 65; touch \"$HOME/ended\"' "
                        "</dev/null >/dev/null 2>&1 &\n")
        slow.chmod(0o755)
        with patch.object(self.home, "program", str(slow)):
            done = self.home.tick()
        self.assertEqual(done.code, 0, done.err)
        self.assertTrue((self.home.path / "ended").exists())

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_a_tmux_call_is_logged_only_in_a_home_that_asks(self):
        self.assertEqual(self.home.run("tmux", "-V").code, 0)
        self.assertEqual(self.home.calls("tmux"), [])
        with Home(tmux_log=True) as logged:
            logged.run("tmux", "-V")
            self.assertEqual(logged.calls("tmux"), [["-V"]])

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_tmux_is_real_and_only_this_homes_own(self):
        own = self.home.tmux_dir / f"tmux-{os.getuid()}" / SOCKET
        # links inside the socket directory that lead out of it
        (self.home.tmux_dir / "out").symlink_to("/tmp", target_is_directory=True)
        (self.home.tmux_dir / "linked.sock").symlink_to("/tmp/elsewhere")
        for flags in (["-S", "/tmp/elsewhere"], ["-2S/tmp/elsewhere"], ["-2uS", "/tmp/elsewhere"],
                      ["-2f", "/dev/null", "-S", "/tmp/elsewhere"], ["-L", "../../elsewhere"],
                      ["-uL../../elsewhere"], ["-S", f"{own}/../../../elsewhere"],
                      ["-S", str(own), "-S", "/tmp/elsewhere"],
                      ["-S", f"{self.home.tmux_dir}/out/elsewhere"],
                      ["-S", f"{self.home.tmux_dir}/linked.sock"], ["-S", f"{own}\n"],
                      ["-S", str(own.with_name("other"))]):
            refused = self.home.run("tmux", *flags, "list-sessions")
            self.assertEqual(refused.code, 2, (flags, refused.err))
        kept = self.home.run("tmux", "-f/dev/null", "-L", "Sx", "-uLS", "list-sessions")
        self.assertNotEqual(kept.code, 2, kept.err)
        started = self.home.run("tmux", "-L", SOCKET, "new-session", "-d", "-s", "acme",
                                "sleep 600", env={"TMUX": "/tmp/elsewhere,1,0"})
        self.assertEqual(started.code, 0, started.err)
        self.assertEqual(self.home.tmux("has-session", "-t", "=acme").code, 0)
        # a seat's pane asks its own server by the path tmux gives it
        asked = self.home.run("tmux", "-S", str(own), "has-session", "-t", "=acme")
        self.assertEqual(asked.code, 0, asked.err)
        asked = self.home.run("tmux", "has-session", "-t", "=acme", env={"TMUX": f"{own},1,0"})
        self.assertEqual(asked.code, 0, asked.err)
        self.assertEqual(self.home.tmux("new-session", "-d", "-s", "beta", "sleep 600",
                                        server="other").code, 0)
        forgot = self.home.run("tmux", "has-session", "-t", "=beta",
                               env={"TMUX": f"{own.with_name('other')},1,0"})
        self.assertNotEqual(forgot.code, 0)
        pid = int(self.home.tmux("display-message", "-p", "-t", "=acme", "#{pid}").out)
        self.home.close()
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_replacing_a_running_fake_never_hits_text_file_busy(self):
        tool = self.home.bin / "tool"
        shutil.copy2(shutil.which("sleep"), tool)
        proc = subprocess.Popen([str(tool), "60"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.home.fake("tool", "#!/bin/sh\necho replaced\n")
        done = self.home.run("tool")
        self.assertEqual((done.code, done.out), (0, "replaced\n"))

    def test_boxable_caches_a_working_probe_in_its_marker_without_a_short_timeout(self):
        self.addCleanup(boxable.cache_clear)
        mark = self.home.root / ".akbin-boxable"
        boxable.cache_clear()
        with patch.dict(os.environ, {"AKBIN_BOXABLE_FILE": str(mark)}), \
                patch("fixtures.akbin.shutil.which", return_value="/usr/bin/bwrap"), \
                patch("fixtures.akbin.subprocess.run",
                      return_value=SimpleNamespace(returncode=1)) as run:
            self.assertIs(boxable(), False)
            run.assert_called_once()
            self.assertNotIn("timeout", run.call_args.kwargs)
            self.assertFalse(mark.exists())
        boxable.cache_clear()
        with patch.dict(os.environ, {"AKBIN_BOXABLE_FILE": str(mark)}), \
                patch("fixtures.akbin.shutil.which", return_value="/usr/bin/bwrap"), \
                patch("fixtures.akbin.subprocess.run",
                      return_value=SimpleNamespace(returncode=0)) as run:
            self.assertIs(boxable(), True)
            run.assert_called_once()
            self.assertNotIn("timeout", run.call_args.kwargs)
            self.assertTrue(mark.is_file())
        boxable.cache_clear()
        with patch.dict(os.environ, {"AKBIN_BOXABLE_FILE": str(mark)}), \
                patch("fixtures.akbin.subprocess.run") as run:
            self.assertIs(boxable(), True)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()

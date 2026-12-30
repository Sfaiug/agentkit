"""Each seat and each tmux pane holds a run's memory cap, and a runaway in one dies alone.

Offline: the `Installer` fakes from `test_slice` -- a fake `systemctl`, `nproc` and `tmux`
on PATH, a throwaway HOME -- and no real user manager.  The live mode's check installs into
a throwaway HOME the same way, then starts two throwaway scopes under `agentkit-test-cap*`,
inside `agentkit-test.slice`, with the properties that install wrote for a cap of 64 MB, on
the real manager the suite started with; the kernel's own cap ends the allocator, and the
only systemctl stop is of those names, minted here.
"""

import ctypes
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_slice import Installer
from test_memory_cap import ALLOCATOR

# The manager and the binaries the suite started with, before `Installer` puts its fakes on
# PATH and points the runtime directory at a socket of its own.
REAL_ENV = dict(os.environ)
REAL = {name: shutil.which(name) for name in ("systemd-run", "systemctl")}

UNITS = {"agentkit-seat-.scope": "Scope", "agentkit-seat-.service": "Service",
         "tmux-spawn-.scope": "Scope"}

# Lock only each process's argument and environment pages before allocation so an outside
# /proc/PID/cmdline read cannot fault a swapped arg page back into a full cgroup and kill
# the surviving harness while the runaway is still freeing memory.
LOCK_ARG_ENV = """
def _lock_arg_env():
    import ctypes, os
    from pathlib import Path
    fields = Path("/proc/self/stat").read_bytes().rsplit(b")", 1)[1].split()
    start, end = int(fields[45]), int(fields[48])
    if start <= 0 or end <= start:
        raise RuntimeError(f"invalid arg/env range: {start}..{end}")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mlock.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mlock.restype = ctypes.c_int
    ctypes.set_errno(0)
    if libc.mlock(ctypes.c_void_p(start), ctypes.c_size_t(end - start)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
_lock_arg_env()
del _lock_arg_env
"""

# The seat's parent stands in for its harness: it starts the job and lives on after it.
# With OOMPolicy=stop the manager ends the whole scope moments after the kill, so it
# waits two seconds before it says it went on.
SEAT_HARNESS = """
import subprocess, sys, time
job = subprocess.run([sys.executable, "-c", *sys.argv[1:]])
print(f"job {job.returncode}", flush=True)
time.sleep(2)
print("harness goes on", flush=True)
"""


def dropin(home, unit):
    return home / ".config/systemd/user" / f"{unit}.d" / "agentkit-limits.conf"


class JobCap(Installer):
    def pinned_home(self, name, cap_mb):
        home = self.root / name
        (home / ".agentkit").mkdir(parents=True)
        (home / ".agentkit/config.toml").write_text(f"run_memory_max_mb = {cap_mb}\n")
        return home

    def test_a_every_seat_and_pane_gets_a_runs_cap_and_a_quarter_of_it_in_swap(self):
        home = self.pinned_home("pinned-home", 4000)
        result = self.install(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        for unit, section in UNITS.items():
            written = dropin(home, unit).read_text()
            self.assertTrue(written.startswith("# Written by agentkit's install.sh"), written)
            self.assertIn(f"[{section}]\nMemoryMax=4000M\nMemorySwapMax=1000M\n"
                          "OOMPolicy=continue\n", written)
        self.assertIn("capped at 4000M of memory and 1000M of swap", result.stdout)
        self.assertIn(["systemctl", "--user", "daemon-reload"], self.commands("systemctl"))

    def test_b_unpinned_the_cap_follows_the_slice_ceiling(self):
        home = self.root / "derived-home"
        home.mkdir()
        result = self.install(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        fields = dict(line.split("=", 1) for line in
                      dropin(home, "agentkit-seat-.scope").read_text().splitlines()
                      if "=" in line)
        cap = int(fields["MemoryMax"].removesuffix("M"))
        # 40% of the slice's 70% of whatever this host has, never the 4 GB fallback
        self.assertNotEqual(cap, 4096)
        self.assertGreater(cap, 0)
        self.assertEqual(fields["MemorySwapMax"], f"{cap // 4}M")

    def test_c_a_file_the_owner_wrote_is_left_byte_identical(self):
        home = self.pinned_home("owned-home", 4000)
        owned = dropin(home, "tmux-spawn-.scope")
        owned.parent.mkdir(parents=True)
        owned.write_text("[Scope]\nMemoryMax=12G\n")
        result = self.install(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(owned.read_text(), "[Scope]\nMemoryMax=12G\n")
        self.assertIn("MemoryMax=4000M", dropin(home, "agentkit-seat-.scope").read_text())

    # tests/live.sh selects this explicitly; landing discovers only the fake-manager cases.
    def check_a_runaway_dies_alone_and_its_seat_and_the_next_seat_go_on(self):
        def real(*argv, timeout=10):
            return subprocess.run([REAL[argv[0]], *argv[1:]], env=REAL_ENV, timeout=timeout,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if not all(REAL.values()) or real("systemctl", "--user", "is-system-running").stdout \
                .strip() not in ("running", "degraded"):
            self.skipTest("no user systemd manager")
        version = real("systemctl", "--user", "show", "-p", "Version", "--value").stdout
        if int(version.split(".")[0].split("-")[0] or 0) < 253:
            self.skipTest("a scope takes OOMPolicy from systemd 253")
        home = self.pinned_home("live-home", 64)
        result = self.install(home)
        self.assertEqual(result.returncode, 0, result.stderr)
        props = [arg for line in dropin(home, "agentkit-seat-.scope").read_text().splitlines()
                 if line.startswith(("Memory", "OOMPolicy")) for arg in ("-p", line)]
        self.assertEqual(props, ["-p", "MemoryMax=64M", "-p", "MemorySwapMax=16M",
                                 "-p", "OOMPolicy=continue"])
        token = f"agentkit-test-cap{os.getpid() % 100000}{uuid.uuid4().hex[:4]}"
        seats = f"{token}-seats.slice"
        runaway, neighbour = f"{token}-seat-a", f"{token}-seat-b"

        def stop():
            # Only the two scopes and the throwaway slice minted above.
            real("systemctl", "--user", "stop", f"{runaway}.scope", f"{neighbour}.scope",
                 f"{token}.slice")
            real("systemctl", "--user", "reset-failed", f"{runaway}.scope")
        sleeper = subprocess.Popen(
            [REAL["systemd-run"], "--user", f"--slice={seats}", "--scope", "--quiet",
             f"--unit={neighbour}", *props, "--", "sleep", "30"], env=REAL_ENV,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Cleanups run LIFO, so stop the minted scopes before waiting for the neighbour.
        self.addCleanup(sleeper.wait, timeout=15)
        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while real("systemctl", "--user", "is-active", f"{neighbour}.scope").stdout.strip() \
                != "active" and time.monotonic() < deadline:
            time.sleep(0.05)
        seat = real("systemd-run", "--user", f"--slice={seats}", "--scope", "--quiet",
                    f"--unit={runaway}", *props, "--", sys.executable, "-c",
                    LOCK_ARG_ENV + SEAT_HARNESS, LOCK_ARG_ENV + ALLOCATOR, runaway, neighbour,
                    timeout=60)
        lines = seat.stdout.splitlines()
        self.assertTrue(lines and lines[0].startswith("armed "), seat.stdout + seat.stderr)
        # Python's negative return code distinguishes kernel SIGKILL from ordinary exit 137.
        self.assertIn(f"job {-signal.SIGKILL}", lines, seat.stdout + seat.stderr)
        self.assertEqual(lines[-1], "harness goes on", seat.stdout + seat.stderr)
        self.assertEqual(seat.returncode, 0, seat.stdout + seat.stderr)
        self.assertEqual(real("systemctl", "--user", "is-active", f"{neighbour}.scope")
                         .stdout.strip(), "active")
        self.assertIsNone(sleeper.poll())

    def test_d_live_probe_locks_arg_env_pages_requires_sigkill_and_stops_before_waiting(self):
        # Offline fake-manager regression: leaves the real user manager alone while proving
        # multi-page arg/env locking in both processes, SIGKILL vs exit 137, and cleanup order.
        check = "check_a_runaway_dies_alone_and_its_seat_and_the_next_seat_go_on"
        probe = """
from pathlib import Path
import json, os, re
def locked(pid):
    root = Path("/proc") / str(pid)
    fields = (root / "stat").read_bytes().rsplit(b")", 1)[1].split()
    start, end = int(fields[45]), int(fields[48])
    assert 0 < start < end
    for line in (root / "smaps").read_text().splitlines():
        if re.match("^[0-9a-f]+-", line):
            lo, hi = (int(part, 16) for part in line.split()[0].split("-"))
        elif line.startswith("VmFlags:") and lo <= start < hi:
            if "lo" not in line.split():
                return 0
            start = hi
            if start >= end:
                return 1
    return 0
print("armed fake", flush=True)
print("locked", json.dumps([locked(os.getppid()), locked(os.getpid())]), flush=True)
""" + "#" + "x" * 20000 + "\n"

        def run_with(child_code):
            seen, calls = [], []
            raw_run, raw_popen = subprocess.run, subprocess.Popen

            class Sleeper:
                def poll(self):
                    return None

                def wait(self, *args, **kwargs):
                    calls.append("wait")
                    return 0

            def fake_popen(argv, *args, **kwargs):
                if isinstance(argv, (list, tuple)) and argv and argv[0] == "fake-manager":
                    return Sleeper()
                return raw_popen(argv, *args, **kwargs)

            def fake_run(argv, **kwargs):
                if not isinstance(argv, (list, tuple)) or not argv or argv[0] not in (
                        "fake-manager", "fake-ctl"):
                    return raw_run(argv, **kwargs)
                if argv[0] == "fake-manager":
                    cmd = argv[argv.index("--") + 1:]
                    result = raw_run(cmd, **kwargs)
                    seen.extend(json.loads(line.split("locked ", 1)[1])
                                for line in result.stdout.splitlines()
                                if line.startswith("locked "))
                    return result
                if "stop" in argv:
                    calls.append("stop")
                out = ("running\n" if "is-system-running" in argv else
                       "260\n" if "show" in argv else "active\n")
                return subprocess.CompletedProcess(argv, 0, out, "")

            result = unittest.TestResult()
            with patch.dict(REAL, {"systemctl": "fake-ctl", "systemd-run": "fake-manager"}), \
                    patch(f"{__name__}.ALLOCATOR", child_code), \
                    patch.object(subprocess, "Popen", fake_popen), \
                    patch.object(subprocess, "run", fake_run):
                JobCap(check).run(result)
            return result, seen, calls

        # Ordinary exit 137 must fail, yet still lock both processes and stop before waiting.
        failed, seen, calls = run_with(probe + "raise SystemExit(137)\n")
        self.assertEqual((len(failed.failures), len(failed.errors), len(failed.skipped)),
                         (1, 0, 0), failed.errors)
        self.assertEqual(seen, [[1, 1]])
        self.assertIn("wait", calls)
        self.assertLess(calls.index("stop"), calls.index("wait"))

        # Actual SIGKILL passes and also stops the minted scopes before waiting.
        passed, seen, calls = run_with(
            probe + "import signal\nos.kill(os.getpid(), signal.SIGKILL)\n")
        self.assertEqual((len(passed.failures), len(passed.errors), len(passed.skipped)),
                         (0, 0, 0), passed.failures + passed.errors)
        self.assertEqual(seen, [[1, 1]])
        self.assertIn("wait", calls)
        self.assertLess(calls.index("stop"), calls.index("wait"))

    def test_e_lock_arg_env_rejects_invalid_range_and_refused_mlock(self):
        def stat_with(start, end):
            fields = [b"R"] + [b"0"] * 49
            fields[45], fields[48] = str(start).encode(), str(end).encode()
            return b"1 (python3) " + b" ".join(fields) + b"\n"

        for bad in ((0, 100), (100, 100)):
            with patch.object(Path, "read_bytes", return_value=stat_with(*bad)):
                with self.assertRaises(RuntimeError):
                    exec(LOCK_ARG_ENV, {})

        def refused(_addr, _size):
            ctypes.set_errno(errno.ENOMEM)
            return -1

        libc = type("Libc", (), {"mlock": staticmethod(refused)})()
        with patch.object(ctypes, "CDLL", return_value=libc):
            with self.assertRaises(OSError) as raised:
                exec(LOCK_ARG_ENV, {})
        self.assertEqual(raised.exception.errno, errno.ENOMEM)


if __name__ == "__main__":
    unittest.main(verbosity=2)

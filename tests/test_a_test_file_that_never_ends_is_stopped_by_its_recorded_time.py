"""A test file that runs far past the seconds its record gives it is stopped by
tests/every_file.py, its own process alone, though a process it left holds its output open: it
runs again alone, is stopped again and is named failed, and the run ends by itself.  One the
record gives no seconds of its own runs on, and one taking a few times its record passes.

Offline: the real every_file.py, its minute (LEAST) lowered for this run alone, runs on a
temporary checkout of a stand-in noting each run, with injected host readings.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import every_file

REPO = Path(__file__).resolve().parents[1]

# Notes each run, then ends after ACME_TAKES seconds, optionally leaving ACME_LEFT
# holding its output.  Started in a group of its own, it fails; it ends once its runner is gone.
STAND_IN = '''import os, subprocess, sys, time
runner = os.getppid()
assert os.getpgrp() == os.getpgid(runner), "started in a group of its own"
with open(os.environ["ACME_LOG"], "a") as fh:
    fh.write("ran\\n")
ends = time.monotonic() + float(os.environ["ACME_TAKES"])
if os.environ["ACME_LEFT"]:
    subprocess.Popen([sys.executable, "-c", os.environ["ACME_LEFT"], str(runner)])
    print("OK", flush=True)
while time.monotonic() < ends and os.getppid() == runner:
    time.sleep(.05)
print("TESTS_RUN=1")
'''
# Holds the output it was started with until the runner, its argument, is gone; then notes it
# ended by itself.
LEFT = '''import os, sys, time
while True:
    try:
        os.kill(int(sys.argv[1]), 0)
    except OSError:
        break
    time.sleep(.05)
with open(os.environ["ACME_ENDED"], "a") as fh:
    fh.write("ended\\n")
'''
LEAST = 2
RUNNER = f'''import sys
sys.path.insert(0, sys.argv[1])
import every_file
every_file.LEAST = {LEAST}
sys.exit(every_file.main(every_file.Path(sys.argv[2])))
'''
ACME = "tests/test_acme.py"
STOPPED = re.compile(r"^(?:RETRY|FAIL ) tests/test_acme\.py: stopped after \d+s, "
                     r"the record giving it 0\.3s", re.MULTILINE)


class IdleWatchdog(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.member = self.root / "member"
        self.member.write_text("0::/scope\n")
        self.idle = self.root / "scope/cpu.idle"
        self.idle.parent.mkdir()
        self.idle.write_text("1\n")
        self.stats = self.root / "42/schedstat"
        self.stats.parent.mkdir()
        self.stats.write_text("1000000000 48000000000 59\n")
        reader, self.writer = os.pipe()
        self.addCleanup(os.close, self.writer)
        self.pipe = self.enterContext(os.fdopen(reader, "rb"))
        self.enterContext(patch.object(every_file.host, "PROC", self.root))
        self.enterContext(patch.dict(os.environ, AK_CGROUP_ROOT=str(self.root),
                                     AK_CGROUP_FILE=str(self.member), AK_ONLY="names"))

    def attempt(self, *ticks, finish=None, recorded=2, status=None, reaped=False, read_delay=0,
                poll_delay=0):
        now, ticks = 0, iter(ticks)
        self.reads = []
        read = every_file.host._read_regular

        def reading(name, *args, **kw):
            nonlocal now
            self.reads.append((now, Path(name).name))
            if name == "schedstat":
                now += read_delay
            return read(name, *args, **kw)

        def poll():
            nonlocal now
            now += poll_delay
            return status

        def communicate(timeout):
            nonlocal now
            if proc.kill.called:
                return b"partial\n", None
            now = next(ticks)
            if now == finish:
                proc.returncode = 0
                return b"TESTS_RUN=1\n", None
            raise subprocess.TimeoutExpired(ACME, timeout, output=b"TESTS_RUN=1\n\xe3")

        with patch.object(every_file.time, "monotonic", lambda: now), \
                patch.object(every_file.host, "_read_regular", reading), \
                patch.object(subprocess, "Popen") as popen:
            self.proc = proc = popen.return_value.__enter__.return_value
            proc.pid, proc.returncode = 42, 0 if reaped else None
            proc.stdout = self.pipe
            proc.poll.side_effect = status if isinstance(status, OSError) else poll
            proc.communicate.side_effect = communicate
            return every_file.run_file(self.root, self.root / ACME, {}, recorded)

    def test_exit_takes_the_queued_tail_once_even_if_more_arrives(self):
        unread = every_file.unread

        def writing(fd):
            queued = unread(fd)
            os.write(self.writer, b"later")
            return queued

        os.write(self.writer, b"\x81\x81\n")
        with patch.object(every_file, "unread", writing):
            self.assertEqual(self.attempt(60, status=9), (9, "TESTS_RUN=1\nぁ\n", 60))
        self.assertEqual(unread(self.pipe), len(b"later"))
        self.proc.kill.assert_not_called()

    def test_exit_first_seen_past_the_limit_keeps_the_tail_but_times_out(self):
        os.write(self.writer, b"\x81\x81\n")
        self.assertEqual(self.attempt(59, status=0, poll_delay=4), (None, "TESTS_RUN=1\nぁ\n", 63))
        self.assertEqual(self.reads, [])

    def test_a_timeout_after_eof_leaves_the_output_with_communicate(self):
        self.pipe.close()
        self.assertEqual(self.attempt(1, 2, status=0, finish=2), (0, "TESTS_RUN=1\n", 2))

    def test_a_poll_error_is_no_exit(self):
        self.assertEqual(self.attempt(1, 2, status=OSError(), finish=2), (0, "TESTS_RUN=1\n", 2))

    def test_a_lost_tail_cannot_pass(self):
        with patch.object(every_file, "unread", side_effect=OSError("lost tail")):
            code, out, _ = self.attempt(1, status=0, recorded=None)
        self.assertTrue(code)
        self.assertIn("TESTS_RUN=1", out)
        self.assertIn("lost tail", out)
        os.write(self.writer, b"\x81\x81\n")
        with patch.object(os, "read", side_effect=[b"\x81\x81", OSError("short read")]):
            code, out, _ = self.attempt(1, status=9)
        self.assertEqual(code, 9)
        self.assertIn("ぁ", out)
        self.assertIn("short read", out)

    def test_only_the_first_expired_poll_reads_the_wait_each_attempt(self):
        for _ in range(2):
            self.assertEqual(self.attempt(60, 61, 82, finish=82), (0, "TESTS_RUN=1\n", 82))
            self.assertEqual(self.reads, [(61, "cpu.idle"), (61, "schedstat")])
            self.proc.kill.assert_not_called()
        self.assertEqual(self.attempt(61, 108, 108.1), (None, "partial\n", 108.1))
        self.assertEqual(self.reads, [(61, "cpu.idle"), (61, "schedstat")])
        self.proc.kill.assert_called_once_with()

    def test_counters_can_advance_between_the_poll_and_the_read(self):
        self.stats.write_text("13000500000 48000000000 59\n")
        self.assertEqual(self.attempt(61, 82, finish=82, read_delay=.001)[0], 0)
        self.assertIsNone(self.attempt(61, read_delay=.0001)[0])
        self.assertEqual(self.attempt(108, read_delay=.001), (None, "partial\n", 108.001))

    def test_fractional_wait_extends_the_limit_from_the_start_not_the_poll(self):
        self.stats.write_text("1 1250000000 59\n")
        self.assertEqual(self.attempt(61, 61.25, 61.26), (None, "partial\n", 61.26))
        self.assertIsNone(self.attempt(62)[0])

    def test_late_poll_caps_the_credit_at_the_recorded_limit(self):
        self.stats.write_text("1 95000000000 59\n")
        self.assertEqual(self.attempt(100, 160, 161, recorded=8), (None, "partial\n", 161))
        self.assertIsNone(self.attempt(121)[0])

    def test_no_record_or_already_finished_never_looks_up_the_pid(self):
        self.assertEqual(self.attempt(61, 200, finish=200, recorded=None)[0], 0)
        self.assertEqual(self.reads, [])
        self.assertEqual(self.attempt(61, finish=61), (None, "TESTS_RUN=1\n", 61))
        self.proc.poll.assert_not_called()
        self.assertEqual(self.reads, [])
        self.assertIsNone(self.attempt(61, reaped=True)[0])
        self.proc.poll.assert_not_called()
        self.assertEqual(self.reads, [])
        for status in (0, OSError()):
            self.assertIsNone(self.attempt(61, status=status)[0])
            self.assertEqual(self.reads, [(61, "cpu.idle")])

    def test_only_a_selection_in_its_own_idle_group_gets_credit(self):
        with patch.dict(os.environ, AK_ONLY=""):
            self.assertIsNone(self.attempt(61)[0])
            self.assertEqual(self.reads, [])
        (self.root / "cpu.idle").write_text("1\n")
        for idle in ("0", "01", "1\n0", ""):
            self.idle.write_text(idle)
            self.assertIsNone(self.attempt(61)[0])
            self.assertEqual(self.reads, [(61, "cpu.idle")])
        self.idle.unlink()
        self.assertIsNone(self.attempt(61)[0])
        self.idle.write_text("1\n")
        for member in ("scope", "/scope/..", "/./scope", "//scope", "/scope\0", ""):
            self.member.write_text(f"0::{member}\n")
            self.assertIsNone(self.attempt(61)[0])
            self.assertEqual(self.reads, [])

    def test_missing_malformed_or_impossible_counters_give_no_extra_time(self):
        self.stats.unlink()
        self.assertIsNone(self.attempt(61)[0])
        for stats in ("1 0 59", "1 -48000000000 59", "1 48_000000000 59", "1 bad 59",
                      "1 48000000000", "1 48000000000 59 0", "bad 48000000000 59",
                      "1 48000000000 bad", "1 61000000001 59", "14000000000 48000000000 59"):
            with self.subTest(stats=stats):
                self.stats.write_text(stats)
                self.assertIsNone(self.attempt(61)[0])


class ATestFileThatNeverEndsIsStoppedByItsRecordedTime(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-stopped-", dir=REPO)))
        (self.root / "tests").mkdir()
        (self.root / "tests/smoke.sh").write_text("")
        (self.root / "tests/test_acme.py").write_text(STAND_IN)
        # On record at nothing: a file never measured is guessed at nothing a byte, and the
        # stop at LEAST would end one whose guess it took for a record.
        (self.root / "tests/test_widget.py").write_text('print("TESTS_RUN=1")\n')

    def read(self, name):
        path = self.root / name
        return path.read_text().splitlines() if path.exists() else []

    def every_file(self, record, takes=0, leave=False):
        """every_file.py's run, handed `record`; the stand-in's runs are in ran.log."""
        (self.root / "times").write_text(json.dumps({"tests/test_widget.py": 0, **record}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env.update(HOME=str(self.root), ACME_LOG=str(self.root / "ran.log"), ACME_TAKES=str(takes),
                   ACME_LEFT=LEFT if leave else "", ACME_ENDED=str(self.root / "ended"),
                   AK_FAILED=str(self.root / "failed"), AK_TIMES=str(self.root / "times"),
                   AK_CGROUP_FILE=str(self.root / "no-cgroup"),
                   AK_HOST_READINGS='{"cpu_pressure": 0, "free_mb": 4096}')
        # A runner that never stops the file never ends: the ceiling fails it.
        return subprocess.run([sys.executable, "-c", RUNNER, str(REPO / "tests"), str(self.root)],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=120)

    def ended(self, count):
        """How many processes the stand-in left ended by themselves, waiting for `count`."""
        deadline = time.monotonic() + 60
        while len(self.read("ended")) < count and time.monotonic() < deadline:
            time.sleep(.05)
        return len(self.read("ended"))

    def test_a_file_that_never_ends_is_stopped_twice_and_named(self):
        proc = self.every_file({ACME: 0.3}, takes=float("inf"), leave=True)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(len(STOPPED.findall(proc.stdout)), 2, proc.stdout)
        self.assertIn("      OK\n", proc.stdout)
        self.assertEqual((self.read("ran.log"), self.read("failed")), (["ran", "ran"], [ACME]))
        self.assertEqual(self.ended(2), 2)

    def test_a_file_without_a_record_can_finish_with_its_pipe_held_open(self):
        proc = self.every_file({}, leave=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.read("ran.log"), ["ran"])
        self.assertEqual(self.ended(1), 1)

    def test_a_file_with_no_record_of_its_own_is_not_stopped(self):
        proc = self.every_file({}, takes=LEAST + 1)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((self.read("ran.log"), self.read("failed")), (["ran"], []))

    def test_a_file_taking_a_few_times_its_record_passes(self):
        proc = self.every_file({ACME: 0.3}, takes=1)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((self.read("ran.log"), self.read("failed")), (["ran"], []))


if __name__ == "__main__":
    unittest.main()

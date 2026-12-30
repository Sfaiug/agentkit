"""A detached run's own log stays UTF-8 whatever encoding the terminal that launched it handed
down: a queued resume writing straight to its log says there that it waits, reads the log back
when its slot comes and goes on to its work, while output going anywhere else keeps its encoding.

Offline: a throwaway Home (tests/fixtures/akbin.py) whose harnesses all refuse, so the work after
the slot ends at once; run records written here; the real `bin/ak run resume`, handed its receipt
the way a launch hands it (`run.spawn_bg`).
"""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.akbin import AK, Home
from agentkit import config, gitcall, record

TASK = "---\nrepo: none\nrounds: 1\n---\n# Acme fix\n\n## Done when\n```bash\ntest -f done\n```\n"
NOTE = "waiting for a slot · 1 ahead\n"
RECEIPT = r"waited \d+ min for a slot \(count\)\n"
ODD = "acme-·-\udcff"   # a character past ASCII and a byte no text holds, in a path the log names


def escaped(path):
    """`path` as the log holds it: text as itself, a byte that is no text as its escape."""
    return str(path).encode("utf-8", "backslashreplace").decode()


class CapacityStdout(unittest.TestCase):
    def resume(self, encoding, stdout=None, work="acme-fix", made=True):
        """A queued resume in a Home of its own under PYTHONIOENCODING=`encoding` (empty: Python's
        own), writing to `stdout`, else to its log with stderr beside it, behind a running holder
        of the one slot that ends once the resume waits: (its log read as UTF-8, its record, what
        reached a pipe, its worktree)."""
        home = self.enterContext(Home())
        work = home.path / ".agentkit" / "work" / work
        if made:
            work.mkdir(parents=True)

        def receipt(name, **extra):
            run_dir = home.path / ".agentkit" / "runs" / name
            run_dir.mkdir(parents=True)
            (run_dir / "task.md").write_text(TASK)
            (run_dir / "log.txt").touch()
            record.save_state(run_dir, {
                "run_id": name, "title": "Acme fix", "state": "queued", "verdict": None,
                "slot_waiting": True, "queued_at": time.time(), "started_at": time.time(),
                "finished_at": None, "scratch": True, "worktree": str(work), "rounds": 1,
                "round_summaries": [], "findings": "", "no_merge": True, "executor": "opus",
                "reviewer": "astra", "scope": None, "run_depth": 0, "resume_from": "interrupted",
                **record.process_owner(), **extra})
            return run_dir

        # both this process's, so they hold the slot and the head of the line till their records end
        holder = receipt("20990101-0000-acme-holder", state="running", slot_waiting=False)
        ahead = receipt("20990101-0001-acme-ahead", queued_at=time.time() - 1)
        run_dir = receipt("20990101-0002-acme-fix")
        log = run_dir / "log.txt"
        inode = log.stat().st_ino
        # Only the queue should delay the resume. Live CPU pressure can change its receipt.
        env = {**home.env, "PYTHONIOENCODING": encoding, config.RUN_DIR_ENV: str(run_dir),
               "AK_MAX_RUNS": "1", "AK_SLOT_POLL": "0.1", "AK_HOST_READINGS": "{}"}
        with record.recovery_lock(run_dir), log.open("a") as own:
            child = subprocess.Popen([sys.executable, AK, "run", "resume", run_dir.name],
                                     env=env, cwd=home.path, start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=stdout or own,
                                     stderr=subprocess.STDOUT)
            record.save_state(run_dir, {**record.read_state(run_dir),
                                        **record.process_owner(child.pid)})
        # behind the first, it waits in the light waiter, which enters ak again on the same streams
        cmdline = Path(f"/proc/{child.pid}/cmdline")
        while child.poll() is None and b"waiter.py" not in cmdline.read_bytes():
            time.sleep(0.05)
        for done in (holder, ahead):
            record.save_state(done, {**record.read_state(done), "state": "pass", "verdict": "PASS"})
        out, _ = child.communicate(timeout=120)
        self.assertEqual(log.stat().st_ino, inode)
        return log.read_bytes().decode("utf-8"), record.read_state(run_dir), out, work

    def went_to_work(self, text, state, work):
        """The log opens with the waiting receipt, and the run went on from its slot to its work,
        which ends at once with no harness to run it."""
        self.assertRegex(text, f"^{RECEIPT}")
        work = re.escape(escaped(work))
        self.assertRegex(text, rf"(?m)^\[[\d:]+\] resuming at round 1/1: {work}$")
        self.assertEqual((state["state"], bool(state["slot_started_at"])), ("error", True))

    def test_a_resume_writing_its_log_waits_and_goes_on_in_utf8(self):
        for encoding in ("ascii", "latin-1"):
            with self.subTest(encoding=encoding):
                text, state, _, work = self.resume(encoding, work=ODD)
                self.went_to_work(text, state, work)
                self.assertIn(f"\n{NOTE}", text)
                # opening the log, and said where the wait ended
                self.assertEqual(len(re.findall(RECEIPT, text)), 2, text)
            # refused before it waits, it says why on stderr, the same log
            with self.subTest(encoding=encoding, stream="stderr"):
                text, *_, work = self.resume(encoding, work=ODD, made=False)
                self.assertIn(f"its worktree {escaped(work)} is gone", text)

    def test_output_elsewhere_keeps_the_encoding_it_was_given(self):
        text, state, out, work = self.resume("latin-1", stdout=subprocess.PIPE)
        self.went_to_work(text, state, work)
        # the note went to its own pipe, in the pipe's encoding
        self.assertNotIn(NOTE, text)
        self.assertIn(NOTE.encode("latin-1"), out)
        # and with its handler: UTF-8 mode's hands a path's bytes on as they are
        text, state, out, work = self.resume("", stdout=subprocess.PIPE, work=ODD)
        self.went_to_work(text, state, work)
        self.assertIn(os.fsencode(work), out)
        # a reader gone before the first line ends the reading, never the run, nor the ak it
        # enters again from the light waiter, whatever text its encoding and handler cannot hold
        for encoding in ("ascii", "ascii:surrogateescape"):
            with self.subTest(encoding=encoding):
                read, write = os.pipe()
                os.close(read)
                try:
                    text, state, _, work = self.resume(encoding, stdout=write, work=ODD)
                finally:
                    os.close(write)
                self.went_to_work(text, state, work)

    def test_only_output_going_nowhere_escapes(self):
        # what someone reads keeps its handler: a path it cannot hold fails, never names no file
        with open(os.devnull, "w", encoding="ascii") as nowhere, \
                tempfile.TemporaryFile("w", encoding="ascii") as read:
            for stream in (nowhere, read):
                gitcall.discarded(stream)
            nowhere.write(NOTE)
            self.assertRaises(UnicodeEncodeError, read.write, NOTE)


if __name__ == "__main__":
    unittest.main()

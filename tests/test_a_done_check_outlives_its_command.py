"""A done check goes on when the command that asked for it ends, and the next ask gives its result.

A harness ends a command at its limit, sooner than a check takes.  The fake checker says it has
begun, then waits for a file, and the test ends the `ak plan` that asked as a harness does: its
process group and every process below it.  Whoever asks meanwhile gets that check's result; gaps
found with nobody waiting are the next ask's, once; and a check killed itself holds nobody up.
Black-box, as tests/test_key_done_check_names_gaps.py is.
"""

import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import suppress
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, REAL_TMUX, Home
from fixtures.akseat import Seat

CONVERSATION = "5b8e2d17-4c6a-4f39-8d0b-7a3e9c1f2b64"
ASKED = "Email me a receipt after every upload."
SEAT = {"AGENTKIT_SESSION": "acme"}
WAITS = "waiting for the check of"


def below(pid):
    """Every process below `pid`."""
    children = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [each for child in map(int, children.split()) for each in (child, *below(child))]


class OutlivesItsCommand(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.fake = fakeadapter.install(home, claude="pass")["claude"]
        akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
        self.begun, self.go = self.fake.dir / "begun", self.fake.dir / "go"
        self.addCleanup(self.go.touch)
        self.checker(gap=True)
        seat = Seat(home, "acme", alive=bool(REAL_TMUX), record={"conversation": CONVERSATION})
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        home.write(f".claude/projects/{folder}/{CONVERSATION}.jsonl", json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": ASKED}}) + "\n")
        home.write(".agentkit/state/plan-acme.md", "- [x] Uploads work · check: `true` · acme · "
                                                   "written 2026-11-05 10:05 · done 0123456789ab\n")

    def checker(self, gap):
        finding = (f"; {shlex.quote(AK)} hand-in finding owner/1.md:1 'no receipt' 'asked for' "
                   f"--quote {shlex.quote(ASKED)}" if gap else "")
        self.fake.behave({"sh": f"echo $$ >> {self.begun}; while [ ! -e {self.go} ]; do sleep 0.1; "
                                f"done{finding}", "final": "Checked.", "hand_in": [["done"]]})

    def until(self, holds, what):
        for _ in range(600):
            if holds():
                return
            time.sleep(0.1)
        self.fail(f"never: {what}")

    def plans(self):
        """This Home's `ak plan` processes, a check one of them left going among them."""
        found = []
        for process in Path("/proc").glob("[0-9]*"):
            with suppress(OSError):
                if ((process / "cmdline").read_bytes().endswith(b"\0plan\0")
                        and self.home.env["HOME"].encode() in (process / "environ").read_bytes()):
                    found.append(int(process.name))
        return found

    def started(self):
        return len(self.begun.read_text().split()) if self.begun.exists() else 0

    def rows(self):
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            return [gaps for gaps, in db.execute("SELECT gaps FROM done_checks")]

    def ask(self, *command):
        """Ask and leave it waiting: the process, and what it said so far on a stream."""
        proc = self.home.spawn(*(command or ("plan",)), env=SEAT)
        name = f"spawn-{len(self.home._spawned)}"
        return proc, lambda stream="out": self.home.log(f"{name}.{stream}").read_text()

    def cut(self):
        """An `ak plan` ended, as a harness ends it, once its check has begun."""
        proc, _ = self.ask()
        self.until(self.started, "the check begun")
        for pid in below(proc.pid):
            os.kill(pid, signal.SIGKILL)
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()

    def test_who_asks_meanwhile_gets_the_result_of_the_check_going(self):
        self.cut()
        if REAL_TMUX:       # a rename needs the seat's session, and takes its check along
            self.assertEqual(self.home.ak("orch", "rename", "acme", "acme-site").code, 0)
        waiting = [self.ask(), self.ask(), self.ask("orch", "check", "acme")]
        for _, said in waiting:
            self.until(lambda: WAITS in said("err"), "an ask waiting")
        self.go.touch()
        self.assertEqual([proc.wait(60) for proc, _ in waiting], [0, 0, 1])
        for _, said in waiting:
            self.assertIn(ASKED, said())
        self.assertEqual((self.started(), self.rows()), (1, [1]))

    def test_gaps_nobody_was_given_are_the_next_asks_once(self):
        self.cut()
        self.go.touch()
        self.until(lambda: not self.plans(), "the check ended")
        given = self.home.ak("plan", env=SEAT).out
        self.assertIn(ASKED, given)
        self.assertRegex(given, r"found \d{4}-\d\d-\d\d \d\d:\d\d")
        self.assertEqual(self.started(), 1)
        self.checker(gap=False)
        self.assertNotIn(ASKED, self.home.ak("plan", env=SEAT).out)
        self.assertEqual((self.started(), self.rows()), (2, [1, 0]))

    def test_a_check_that_died_holds_nobody_up(self):
        self.cut()
        [check] = self.plans()  # all that is left of the `ak plan` that asked
        waiting, said = self.ask()
        self.until(lambda: WAITS in said("err"), "an ask waiting")
        os.kill(check, signal.SIGKILL)
        self.go.touch()
        self.assertEqual(waiting.wait(60), 0)
        self.assertIn(ASKED, said())
        self.assertEqual((self.started(), self.rows()), (2, [1]))


if __name__ == "__main__":
    unittest.main()

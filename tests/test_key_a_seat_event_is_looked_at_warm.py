"""A seat's event is looked at by a process already warm (`agentkit/looker.py`).

With the warm server up, the hook's look is its looker's fork, on the runs it read: the word is
published with no run.json of a run at rest opened, nor the runs listed again.  A run's step
reaches its seat's bar the same way, from whichever version of ak the run is on.  With none up,
the same event is looked at cold, reading every run.  A looker older than the install takes no
event: it goes cold, or to the looker of the server the install's starts.

Black-box: Claude's hooks as ak's adapter registers them, fired as Claude fires them
(tests/fixtures/hookdrive.py), at a seat of tests/fixtures/akseat.py; the warm server is the
checkout's beside the program `AK_BIN` names, started as the first menu after an install starts
it.  Each Python of the hook's and of the server's writes down what it opens or lists, by an
audit hook, and the hook's waits on no clock for the server (`warm.WAIT`).
"""

import os
from pathlib import Path
import shlex
import shutil
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import ROOT, Hooks
from test_key_a_turn_s_end_is_looked_at_warm import AUDIT, WarmAudit

NAME = "acme"
BOUND = 120       # seconds a look may take on a loaded host
# The looker's fork showing a step, the first call of that name on that path failing: one of `os`,
# or a listed entry's `is_dir`, which asks the disk where the run is a link
FAILED_READ = """
import contextlib, errno, functools, os, sys
sys.path.insert(0, sys.argv[1])
from agentkit import config, looker, menu
records, scan, failed = menu.run_records(cache=False), os.scandir, []
def flaky(call, path, *args, **kw):
    if not failed and str(path) == str(config.RUNS / sys.argv[4]):
        failed.append(path)
        raise OSError(errno.EIO, "failed as a disk may")
    return call(path, *args, **kw)
class Entry:
    def __init__(self, item):
        self.item, self.name, self.path = item, item.name, item.path
    def is_dir(self):
        return flaky(lambda _: self.item.is_dir(), self.path)
if sys.argv[3] == "is_dir":
    os.scandir = lambda path: (contextlib.nullcontext(map(Entry, scan(path)))
                               if str(path) == str(config.RUNS) else scan(path))
else:
    setattr(os, sys.argv[3], functools.partial(flaky, getattr(os, sys.argv[3])))
looker.take(sys.argv[2], "", "publish", "", (), None, None, records)
assert records and failed
"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Warm(WarmAudit, unittest.TestCase):
    def setUp(self):
        self.home = home = Home(tmux_log=False)
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])
        self.hooks = Hooks(home)
        self.seat = Seat(home, NAME)
        self.reads = home.root / "reads"
        self.audit()
        self.state, self.runs = home.path / ".agentkit/state", home.path / ".agentkit/runs"
        ended, written = time.time() - 7200, []
        for number in range(40):            # many runs of another seat, ended hours ago
            run_id = f"20261113-{number:04d}-fix-api"
            written.append(home.write(f".agentkit/runs/{run_id}/run.json", {
                "run_id": run_id, "launched_session": "docs-site", "state": "pass",
                "verdict": "PASS", "finished_at": ended, "handed_back": ended}, ago=7200))
        self.resting = set(map(str, written))
        # A read trusts what it parsed of a file only once its stat is a second old: a
        # filesystem's clock can give two writes in one tick the same times.  As a run long over.
        while time.time_ns() - max(run.stat().st_ctime_ns for run in written) <= 1e9:
            time.sleep(0.05)

    def audit(self, server=""):
        audit = AUDIT if not server else AUDIT.replace("del sys.argv[0]", f"""
if sys.argv[1].endswith("warm.py"):
    sys.path.insert(0, os.path.dirname(os.path.dirname(sys.argv[1])))
    exec({server!r})
del sys.argv[0]""")
        self.home.fake("python3", f"#!/bin/sh\ncase $1 in */agentkit/looker.py|*/agentkit/warm.py) "
                                  f"exec {shlex.quote(sys.executable)} -c {shlex.quote(audit)} \"$@\";; "
                                  f"esac\nexec {shlex.quote(sys.executable)} \"$@\"\n")

    def prompt(self):
        """The owner's prompt, as the seat's harness tells its hook, once the hook and all it
        started have ended and the seat's title says `working`."""
        fired = self.hooks.fire("UserPromptSubmit", {"prompt": "go", "session_id": f"conv-{NAME}"},
                                seat=NAME, pane=self.seat, env={"LOOK_READS": str(self.reads)},
                                finished=True)
        self.assertEqual(fired.code, 0, fired.err)
        deadline = time.monotonic() + BOUND
        while "working" not in self.home.tmux("show-options", "-qv", "-t", f"={NAME}:",
                                              "set-titles-string").out:
            self.assertLess(time.monotonic(), deadline, "the word never came")
            time.sleep(0.05)

    def cold(self):
        """What the hook's clients, and any Python they started, opened."""
        clients = {pid for pid, _, event, _ in self.read() if event == "client"}
        self.assertTrue(clients, "the hook asked for a look")
        return {what for pid, parent, event, what in self.read()
                if event == "open" and {pid, parent} & clients}

    def forks(self, looker):
        """What each fork of the looker opened or listed, once each has ended."""
        forks = {pid for pid, parent, *_ in self.read() if parent == looker}
        deadline = time.monotonic() + BOUND
        while any(os.path.exists(f"/proc/{fork}") for fork in forks):
            self.assertLess(time.monotonic(), deadline, "a look never ended")
            time.sleep(0.05)
        return forks, {(event, what) for pid, _, event, what in self.read() if pid in forks}

    def test_a_looker_up_looks_on_the_runs_it_read(self):
        looker = self.warm()
        self.assertIn(("os.scandir", str(self.runs)), {
            (event, what) for pid, _, event, what in self.read() if pid == looker})
        self.prompt()
        forks, forked = self.forks(looker)
        self.assertTrue(forks, "the looker's fork looked")
        self.assertEqual({what for event, what in forked if event == "open"} & self.resting, set())
        self.assertNotIn(("os.scandir", str(self.runs)), forked, "the runs are listed once")
        self.assertEqual(self.cold(), set(), "nothing looked cold")

    def title(self):
        return self.home.tmux("show-options", "-qv", "-t", f"={NAME}:", "set-titles-string").out

    def step(self):
        self.home.write(".agentkit/runs/20261113-1400-parser/run.json", {
            "run_id": "20261113-1400-parser", "title": "Fix the parser", "launched_session": NAME,
            "state": "running", "step": "reviewer", "started_at": time.time()})

    def test_a_run_s_step_is_shown_on_the_bar_by_the_looker_too(self):
        # Keep the publish fast-path independent of periodic task-bar wakes.
        self.audit("from agentkit import menu; menu.STIR = 3600")
        looker = self.warm()
        self.step()
        # a run is on the version it was launched with, and the looker up is the live install's
        (self.home.path / "agentkit").symlink_to(ROOT)
        pinned = self.home.path / ".agentkit/versions" / ("a" * 40)
        shutil.copytree(ROOT / "agentkit", pinned / "agentkit",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (pinned / "adapters").symlink_to(ROOT / "adapters")
        # the job is the tmux server's, in its environment: its Python writes down what it opens
        self.home.tmux("set-environment", "-g", "LOOK_READS", str(self.reads))
        done = self.home.run("python3", "-c", "import shutil, sys; sys.path.insert(0, sys.argv[1]); "
                             "sys.executable = shutil.which('python3'); "
                             "from agentkit import handback; handback.redress_seat(sys.argv[2])",
                             str(pinned), NAME)
        self.assertEqual(done.code, 0, done.err)
        deadline = time.monotonic() + BOUND
        while "working" not in self.title():
            self.assertLess(time.monotonic(), deadline, "the step never showed")
            time.sleep(0.05)
        forks, forked = self.forks(looker)
        self.assertTrue(forks, "the looker's fork showed it")
        self.assertEqual({what for event, what in forked if event == "open"} & self.resting, set())
        self.assertFalse([what for what in self.cold() if what.startswith(str(self.runs))],
                         "no other process read the runs")

    def shown_past_a_failed(self, call, path):
        """A step's word and squares reach the bar though the looker's read fails there once."""
        self.home.write(f".agentkit/state/plan-{NAME}.md", "- [x] Fix the parser\n")
        self.step()
        done = self.home.run("python3", "-c", FAILED_READ, str(ROOT), NAME, call, path)
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("working", self.title())
        self.assertIn(" 1 ", self.home.tmux("show-options", "-qv", "-t", f"={NAME}:", "@ak_why").out)

    def test_a_listing_of_the_runs_that_fails_the_looker_loses_no_run(self):
        self.shown_past_a_failed("scandir", "")

    def test_a_listed_run_that_fails_the_looker_loses_no_run(self):
        self.shown_past_a_failed("is_dir", "20261113-1400-parser")

    def test_a_record_that_fails_the_looker_loses_no_run(self):
        self.shown_past_a_failed("stat", "20261113-1400-parser/run.json")

    def test_with_no_looker_up_the_event_is_looked_at_cold(self):
        self.prompt()
        self.assertLessEqual(self.resting, self.cold())

    def test_a_looker_of_an_older_install_is_not_asked(self):
        looker = self.warm()
        stamp = self.home.write(".agentkit/state/installed-at", str(time.time()))
        self.prompt()
        self.assertLessEqual({what for _, what in self.forks(looker)[1]}, {str(stamp)})


if __name__ == "__main__":
    unittest.main()

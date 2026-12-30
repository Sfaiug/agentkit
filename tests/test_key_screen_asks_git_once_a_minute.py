"""One open screen over a worktree, a quiet run and a costly process table.

Every read used to ask git about every worktree, walk every file under a quiet run and ask
ps about every process even when that cost a fifth of a second. Watch all three across the
same reads. The program AK_BIN names runs in tmux, with git and ps logging their calls and
the kernel reporting each walk of a directory deep in the quiet run.
"""

import ctypes
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, SYSTEM, Home, owner
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from fixtures.openscreen import BOUND, IN_CLOSE_NOWRITE, IN_OPEN, MINUTE, read_events, row

GIT = shutil.which("git", path=os.pathsep.join(SYSTEM))
PS = shutil.which("ps", path=os.pathsep.join(SYSTEM))
TABLE = "-A -ww -o pid= -o ppid= -o args="
QUIET = 2 * 3600
STEP = 5
WATCHED = 150

# Add the jumps to elapsed time so a costly ps still takes its real 0.3 s, and timeouts work.
CLOCK = """import os, time
real = time.monotonic
time.monotonic = lambda: real() + os.stat({clock!r}).st_size
"""


def under(screen, heading, name):
    """Whether that seat's row is under that project's heading: the last line above it starting at
    the screen's edge, which only the pointed-at row's `›` does besides."""
    lines = screen.splitlines()
    place = next(n for n, line in enumerate(lines) if row(name)(line))
    return [line for line in lines[:place] if re.match(r"[^\s›]", line)][-1].split()[0] == heading


@unittest.skipUnless(REAL_TMUX and GIT and PS, "no tmux, git or ps")
class ScreenReads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus"])
        cls.acme = home.path / "code" / "acme"
        Seat(home, "acme", cwd=cls.acme)
        cls.git("init", "-q")
        cls.git("commit", "-q", "--allow-empty", "-m", "init")
        cls.add("fix-api")
        # A session ak did not start is a seat only while an agent runs in it: the table says.
        assert home.tmux("new-session", "-d", "-s", "notes", "sleep 3600").code == 0
        home.fake("git", f"#!/bin/sh\npwd -P >>{shlex.quote(str(home.log('git')))}\n"
                         f'exec {shlex.quote(GIT)} "$@"\n')
        home.fake("ps", f'#!/bin/sh\necho "$*" >>{shlex.quote(str(home.log("ps")))}\nsleep 0.3\n'
                        f'exec {shlex.quote(PS)} "$@"\n')
        run = ".agentkit/runs/20261022-0000-fix-it"
        left = home.write(f"{run}/sandbox/left/behind.txt", "left\n", ago=QUIET).parent
        home.write(f"{run}/run.json", {
            "run_id": "20261022-0000-fix-it", "title": "fix it", "launched_session": "acme",
            "state": "running", "verdict": None, "merged": False, "step": "executor",
            "repo": str(cls.acme), "started_at": time.time() - QUIET, "finished_at": None,
            **owner(os.getpid())}, ago=QUIET)
        clock = home.write("clock", "")
        hook = home.write("hook/sitecustomize.py", CLOCK.format(clock=str(clock)))
        start = time.monotonic()
        cls.menu = Terminal(home, "--client", env={"PYTHONPATH": str(hook.parent)})
        cls.menu.wait(lambda s: row("acme", "● working")(s) and row("fix-api")(s), bound=BOUND)

        libc = ctypes.CDLL(None, use_errno=True)
        queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        cls.addClassCleanup(os.close, queue)
        assert libc.inotify_add_watch(queue, bytes(left), IN_OPEN | IN_CLOSE_NOWRITE) >= 0
        cls.screens = []
        for elapsed in range(STEP, WATCHED + 1, STEP):
            os.truncate(clock, elapsed)
            cls.screens.append(cls.read(elapsed // STEP % 2 == 0))
        cls.walks = sum(bool(mask & IN_OPEN and not name) for _, mask, name in read_events(queue))
        cls.asks = home.log("git").read_text().splitlines().count(str(cls.acme.parent / "fix-api"))
        cls.tables = home.log("ps").read_text().splitlines().count(TABLE)
        cls.limit = 1 + (WATCHED + time.monotonic() - start) // MINUTE

    @classmethod
    def git(cls, *args):
        done = cls.home.run(GIT, *args, cwd=cls.acme)
        assert done.code == 0, done.err

    @classmethod
    def add(cls, name):
        """A worktree of acme under code/, and a seat in it."""
        where = cls.acme.parent / name
        cls.git("worktree", "add", "-q", "-b", name, str(where))
        Seat(cls.home, name, cwd=where, record={"repo": str(where)})

    @classmethod
    def read(cls, over):
        """A run starts or ends. Its row changing proves the screen read again."""
        cls.home.write(".agentkit/runs/20261102-0001-fix/run.json", {
            "run_id": "20261102-0001-fix", "title": "fix", "launched_session": "fix-api",
            "branch": "ak/fix", "started_at": time.time(), "step": "executor",
            "state": "pass" if over else "running", "verdict": "PASS" if over else None,
            "merged": over, "finished_at": time.time() if over else None,
            "handed_back": time.time() if over else None, "reported": over})
        (cls.home.path / ".agentkit/state/runs-moved").touch()
        # The task count changes on the read itself. The seat word waits for a pane capture.
        working = row("fix-api", "1 task")
        return cls.menu.wait((lambda screen: row("fix-api")(screen) and not working(screen))
                             if over else working, bound=BOUND)

    def test_a_still_screen_asks_git_once_a_minute(self):
        for screen in self.screens:
            self.assertTrue(under(screen, "acme", "fix-api"), screen)
        self.assertTrue(2 <= self.asks <= self.limit, self.asks)

    def test_an_open_screen_reads_a_costly_table_at_most_twice_a_minute(self):
        self.assertTrue(2 <= self.tables <= self.limit, self.tables)

    def test_a_quiet_run_is_walked_once_a_minute(self):
        self.assertTrue(1 <= self.walks <= self.limit, self.walks)

    def test_a_worktree_added_while_it_is_open_is_filed_at_its_first_read(self):
        self.add("fix-web")
        (self.home.path / ".agentkit/state/seats-moved").touch()
        screen = self.menu.wait(row("fix-web"), bound=BOUND)
        self.assertTrue(under(screen, "acme", "fix-web"), screen)
        self.assertTrue(under(screen, "acme", "fix-api"), screen)


if __name__ == "__main__":
    unittest.main()

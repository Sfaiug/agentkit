"""Shared open-screen harnesses and kernel watches for black-box screen answer keys."""

import ctypes
import os
from pathlib import Path
import re
import select
import struct
import time
import unittest

from . import akconfig
from .akbin import AK, REAL_TMUX, Home
from .akseat import PLAN_LINE, Seat
from .akterm import SERVER, Terminal

SEATS = [f"acme-{n:02}" for n in range(30)]
GONE = [f"acme-past-{n:02}" for n in range(60)]
RUNS = 2000
REST_RUNS = 6000
OWN = 100         # runs naming each listed seat, the rest a hundred past seats with no record:
                  # on a host's screen one owns about 55, and half of all runs belong to none
WEEK = 7 * 86400
MINUTE = 60
QUIET = 10        # seconds read at the pace of less than the budget a minute, each for a minute:
                  # its opening is done
BOUND = 600       # its opening reads every run, which a loaded host makes slow
LATE = 300        # five times what a full read may lag, for a loaded host
SAID = " ".join(["The review found nothing left to fix in this round."] * 25)
# a plan as one lies about after a week: what its seat got done, then the line still open
PLAN = "".join(f"- [x] Fix {n} of acme is in · check: `python3 tests/test_acme_{n}.py` · acme · "
               f"written 2026-10-20 09:00 on 0123456789ab · done 89abcdef0123 Fix {n} (#{n})\n"
               for n in range(100)) + PLAN_LINE + "\n"

# A listing opens the directory and closes it: inotify merges an event with the same one before it,
# so the opens of a queue left unread for a minute count only with the closes between them.
IN_OPEN, IN_CLOSE_NOWRITE = 0x20, 0x10
EVENT = struct.Struct("iIII")


def ended(n, seat, now):
    """An ended run's record as it lies about after a week: merged, handed back, its tree swept,
    its rounds summed up."""
    return {"run_id": f"20261022-{n:04}-fix-{n}", "title": f"fix {n}", "launched_session": seat,
            "state": "pass", "verdict": "PASS", "merged": True, "step": "merge",
            "branch": f"ak/fix-{n}", "started_at": now - 7 * 86400 - n,
            "finished_at": now - 7 * 86400 - n + 900, "handed_back": now - 7 * 86400,
            "reported": True, "tree_stopped": [None, None], "round_summaries": [SAID] * 6}


def going(record):
    """That record of a run going."""
    return {**record, "state": "running", "verdict": None, "merged": False, "step": "executor",
            "started_at": time.time(), "finished_at": None}


def row(name, word=""):
    """A test of a screen: that seat has a row, reading `word`."""
    return lambda screen: re.search(rf"^[› ] +\d+ +{re.escape(name)} .*{word}", screen, re.M)


class ScreenClock:
    """Jump ahead between reads. Real elapsed time still counts for slow ps and timeouts."""
    CLOCK = """import os, time
real = time.monotonic
time.monotonic = lambda: real() + os.stat({clock!r}).st_size
"""

    def __init__(self, home):
        self.path = home.write("clock", "")
        hook = home.write("hook/sitecustomize.py", self.CLOCK.format(clock=str(self.path)))
        self.env = {"PYTHONPATH": str(hook.parent)}

    def advance(self, seconds):
        os.truncate(self.path, self.path.stat().st_size + seconds)


def read_events(queue):
    """Watch, mask and name length for each pending inotify event."""
    try:
        events = os.read(queue, 1 << 20)
    except BlockingIOError:
        return
    at = 0
    while at < len(events):
        wd, mask, _, name = EVENT.unpack_from(events, at)
        yield wd, mask, name
        at += EVENT.size + name


def listings(directory, seconds):
    """How often `directory` itself is listed, over that many seconds from its next listing."""
    libc = ctypes.CDLL(None, use_errno=True)
    queue = libc.inotify_init1(os.O_CLOEXEC)
    assert queue >= 0, os.strerror(ctypes.get_errno())
    try:
        watch = libc.inotify_add_watch(queue, os.fsencode(directory), IN_OPEN | IN_CLOSE_NOWRITE)
        assert watch >= 0, os.strerror(ctypes.get_errno())
        assert select.select([queue], [], [], BOUND)[0], "nothing ever listed it"
        time.sleep(seconds)
        return sum(bool(mask & IN_OPEN and not name) for _, mask, name in read_events(queue))
    finally:
        os.close(queue)


@unittest.skipUnless(REAL_TMUX and Path("/proc/self/io").exists(), "no tmux, or no /proc io")
class OpenScreen(unittest.TestCase):
    """A screen open over SEATS and RUNS, once it has settled."""

    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus"])
        now = int(time.time())
        for n, name in enumerate(SEATS):      # a third gone from tmux, every other one planned
            Seat(home, name, cwd=home.path / "code" / "acme", alive=n % 3 != 0,
                 record={"created": now - 7200 + n})
            if n % 2 == 0:
                home.write(f".agentkit/state/plan-{name}.md", PLAN)
        cls.runs = {}
        for n in range(RUNS):
            record = ended(n, SEATS[n % len(SEATS)], now)
            cls.runs[record["launched_session"]] = home.write(
                f".agentkit/runs/{record['run_id']}/run.json", record)
        cls.menu = Terminal(home, "--client", size=(100, 60))
        cls.menu.wait(row(SEATS[-1]), bound=BOUND)
        cls.pid, cls.budget = cls.screen_pid(), cls.held()
        cls.quiet(cls.budget)

    @classmethod
    def quiet(cls, budget):
        """Once the screen has read at a pace of less than `budget` a minute for a minute: done
        with what it found changed."""
        paces, calm, deadline = [cls.read()], 0, time.monotonic() + BOUND
        while calm < MINUTE:
            assert time.monotonic() < deadline, "the screen never went quiet"
            time.sleep(1)
            paces.append(cls.read())
            fast = len(paces) <= QUIET or paces[-1] - paces[-1 - QUIET] >= budget * QUIET / MINUTE
            calm = 0 if fast else calm + 1

    @classmethod
    def screen_pid(cls):
        """The program's own process under the shells its terminal's pane runs: the one started
        as the program, or by the interpreter its first line names."""
        pid = int(cls.home.tmux("display-message", "-p", "-t", cls.menu.pane, "#{pane_pid}",
                                server=SERVER).out)
        while AK not in Path(f"/proc/{pid}/cmdline").read_text().split("\0")[:2]:
            pid = int(Path(f"/proc/{pid}/task/{pid}/children").read_text().split()[0])
        return pid

    @classmethod
    def cpu(cls):
        """Clock ticks the screen has run, and the children it reaped."""
        fields = Path(f"/proc/{cls.pid}/stat").read_text().rpartition(")")[2].split()
        return sum(map(int, fields[11:15]))      # utime, stime, cutime, cstime

    @classmethod
    def read(cls):
        """Bytes the screen has read so far, its children's once it reaped them."""
        io = Path(f"/proc/{cls.pid}/io").read_text()
        return int(re.search(r"^rchar: (\d+)$", io, re.M)[1])

    @classmethod
    def held(cls):
        """Bytes every seat's files, a gone one's too, and every run's hold, not what the screen
        keeps of them.  A `.tmp` is a write the screen still has in flight, renamed over the file it
        replaces, perhaps before its size is read: that file holds the bytes."""
        seat = re.compile(rf".+-(?:{'|'.join([*SEATS, *GONE])})\.\w+$")
        state, runs = cls.home.path / ".agentkit/state", cls.home.path / ".agentkit/runs"
        files = ([path for path in state.iterdir() if seat.match(path.name)]
                 + [path for path in runs.rglob("*") if path.is_file()])
        return sum(path.stat().st_size for path in files if path.suffix != ".tmp")

    def line_up(self, seats=SEATS):
        """Those seats' runs wait in one landing line, and one owing work has a merge of today's
        whose ending nobody has told it; acme-29's run goes last, so its row working is a
        refresh that read them all."""
        now, runs = time.time(), self.home.path / ".agentkit/runs"
        for n, seat in enumerate(SEATS):
            if seat not in seats:
                continue
            waiting = ended(RUNS + 2 + n, seat, now)
            self.home.write(runs / waiting["run_id"] / "run.json", {
                **waiting, "state": "waiting", "merged": False,
                "waiting_on": {"line": ".merge-acme.lock", "joined": now}})
            if n % 2 == 0:
                merged = ended(RUNS + 2 + len(SEATS) + n, seat, now)
                self.home.write(runs / merged["run_id"] / "run.json", {
                    **merged, "started_at": now - 3600, "finished_at": now - 2700,
                    "handed_back": None, "reported": False})
        (self.home.path / ".agentkit/state/runs-moved").touch()
        self.menu.wait(row(SEATS[-1], "● working"), bound=BOUND)


class RestScreen(OpenScreen):
    """A screen over three seats and 6,000 runs at rest."""

    @classmethod
    def setUpClass(cls):
        cls.open()
        cls.fill()

    @classmethod
    def open(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus"])
        repo, now = home.path / "code" / "acme", int(time.time())
        for n, name in enumerate(SEATS[:3]):      # the first gone from tmux
            Seat(home, name, cwd=repo, alive=n != 0, record={"created": now - 7200 + n})
        cls.menu = Terminal(home, "--client", size=(100, 60))
        cls.menu.wait(row(SEATS[2]), bound=BOUND)
        cls.pid = cls.screen_pid()

    @classmethod
    def fill(cls):
        home, now = cls.home, int(time.time())
        repo = home.path / "code" / "acme"
        cls.runs, cls.files = {}, []
        for n in range(REST_RUNS):                # as a home keeps them
            seat = SEATS[n // OWN] if n < 3 * OWN else f"past-{n % 100:02}"
            record = ended(n, seat, now)
            task = home.write(f".agentkit/runs/{record['run_id']}/task.md", "Fix it.\n", ago=WEEK)
            kept = home.write(task.with_name("run.json"),
                              {**record, "task": str(task), "repo": str(repo)}, ago=WEEK)
            cls.runs[seat] = kept
            cls.files.append((kept, task, repo))
        cls.quiet(cls.held())

    def not_working(self, screen):
        return row(SEATS[2])(screen) and not row(SEATS[2], "● working")(screen)

"""An open ak screen at rest costs little across every load, checked in two still minutes.

One open screen runs a still minute on a plain baseline (thirty live seats, half planned, 2,000
runs at rest), then a still minute with every load at once: sixty gone planned seats, ten rename
pointers leading to each of thirty seats, ten of them gone, 6,000 runs at rest (dated a week ago,
with task and repo paths), fifteen gone seats waiting in one landing line, fifteen live planned
seats owed eight endings each (120 owed), and unchanged notices, plans and session records of every
seat, gone ones too.

Meanwhile one live seat's state file is touched every few seconds without changing its bytes,
triggering screen reads as a live seat's own hooks do so unchanged gone seats must stay kept.
Both minutes read fewer bytes (`rchar`) than the seats' and runs' files hold; the loaded minute
lists the runs directory fewer times than the endings owed, opens no unchanged notice, plan or
session file (inotify), and costs less than twice the baseline's CPU (reaped children included); a
changed notice then clears on screen.  Only when the combined CPU check fails does each load get a
still minute of its own on the same screen, naming the load that costs too much beside whatever
else went wrong.
Black-box: the program `AK_BIN` names runs in a person's terminal (tests/fixtures/akterm.py).
"""

import ctypes
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from fixtures.openscreen import (
    BOUND, GONE, IN_CLOSE_NOWRITE, IN_OPEN, MINUTE, PLAN, REST_RUNS, RUNS, SEATS, WEEK,
    OpenScreen, ScreenClock, ended, read_events, row)

IN_CLOSE_WRITE = 0x08
EVERY = 3         # seconds between touches of one live seat's file, each triggering a screen read
ENDINGS = 8       # unhanded-back merges per planned live seat (120 owed across SEATS[::2])
RENAMED = SEATS[:20] + GONE[-10:]     # each led to by ten old names.  Every read follows them all:
                  # with ten for all ninety seats a clean screen cost 2.1 to 2.5 times the baseline
WAITING = 15      # gone seats waiting in one landing line (off page 1: no breathing dots on page 1)


class AnOpenScreenAtRestCostsLittle(OpenScreen):
    """One open screen over thirty live seats, measured plain and then under every load at once."""

    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus"])
        cls.repo, cls.now = home.path / "code" / "acme", int(time.time())
        cls.repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(cls.repo)], check=True)
        for n, name in enumerate(SEATS):
            Seat(home, name, cwd=cls.repo, alive=True,
                 record={"created": cls.now - 7200 + n, "repo": str(cls.repo)})
            if n % 2 == 0:
                home.write(f".agentkit/state/plan-{name}.md", PLAN)
        for n in range(RUNS):
            cls._write_rest_run(n, SEATS[n % len(SEATS)])
        cls.clock = ScreenClock(home)
        cls.menu = Terminal(home, "--client", size=(100, 24), env=cls.clock.env)
        cls.menu.wait(row(SEATS[0]), bound=BOUND)
        cls.pid = cls.screen_pid()
        cls.steady()

    @classmethod
    def _write_rest_run(cls, n, seat):
        record = ended(n, seat, cls.now)
        # as long as a host's: thirty live seats' tmux calls read more than shorter ones hold
        record["round_summaries"] *= 2
        task = cls.home.write(f".agentkit/runs/{record['run_id']}/task.md", "Fix it.\n", ago=WEEK)
        return cls.home.write(
            task.with_name("run.json"),
            {**record, "task": str(task), "repo": str(cls.repo)}, ago=WEEK).parent

    @classmethod
    def steady(cls):
        """Wait for every seat's first record, then a look at them all with warm caches."""
        state = cls.home.path / ".agentkit/state"
        seats = SEATS + [name for name in GONE if (state / f"session-{name}.json").exists()]
        deadline = time.monotonic() + BOUND
        # A file changed in the last second is too young for parsed to keep.
        mark = state / "runs-moved"
        changed = mark if mark.exists() else cls.home.path / ".agentkit/runs"
        while time.time_ns() - changed.stat().st_ctime_ns <= 10**9 or any(
                not (state / f"seat-{name}.json").exists() for name in seats):
            assert time.monotonic() < deadline, "the seats never settled"
            time.sleep(0.05)
        libc = ctypes.CDLL(None, use_errno=True)
        queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            # Each look closes the seat's announcement lock once its word and bar are up.
            pending = {libc.inotify_add_watch(queue, bytes(state / f"seat-{name}.announce"),
                                              IN_CLOSE_WRITE) for name in seats}
            assert -1 not in pending
            # Only a full read moves newly cached runs into the resting set. Make it due
            # before measuring. Both measured minutes run entirely at real speed.
            cls.clock.advance(MINUTE)
            cls.menu.keys("q")     # an unassigned key asks for a fresh look
            while pending:
                left = deadline - time.monotonic()
                assert left > 0 and select.select([queue], [], [], left)[0], "no full look"
                pending.difference_update(wd for wd, _, _ in read_events(queue))
        finally:
            os.close(queue)

    def still_minute(self, *, runs_dir=None, watch_files=()):
        """Watch one real minute while touching one live seat's file every EVERY seconds."""
        libc = ctypes.CDLL(None, use_errno=True)
        queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        self.assertGreaterEqual(queue, 0)
        runs_wd, watches = -1, {}
        if runs_dir is not None:
            runs_wd = libc.inotify_add_watch(queue, os.fsencode(runs_dir),
                                             IN_OPEN | IN_CLOSE_NOWRITE)
            self.assertGreaterEqual(runs_wd, 0)
        for path in watch_files:
            wd = libc.inotify_add_watch(queue, os.fsencode(path), IN_OPEN)
            self.assertGreaterEqual(wd, 0, f"inotify watch failed for {path}")
            watches[wd] = Path(path).name
        touch_path = self.home.path / f".agentkit/state/seat-{SEATS[1]}.json"
        stop = threading.Event()
        writer = threading.Thread(target=lambda: [os.utime(touch_path)
                                                  for _ in iter(lambda: stop.wait(EVERY), True)],
                                  daemon=True)
        writer.start()
        try:
            cpu0, read0 = self.cpu(), self.read()
            time.sleep(MINUTE)
            cpu1, read1 = self.cpu(), self.read()
            listed, opened = 0, set()
            for wd, mask, name in read_events(queue):
                if wd == runs_wd:
                    listed += bool(mask & IN_OPEN and not name)   # a name: child, not dir itself
                elif mask & IN_OPEN and wd in watches:
                    opened.add(watches[wd])
        finally:
            stop.set()
            writer.join()
            os.close(queue)
        return cpu1 - cpu0, read1 - read0, listed, sorted(opened)

    def _gone_seat(self, name):
        """That gone seat's files, none where another load made it."""
        if (self.home.path / f".agentkit/state/session-{name}.json").exists():
            return []
        Seat(self.home, name, cwd=self.repo, alive=False, planned=True,
             record={"created": self.now - 3600 + GONE.index(name), "repo": str(self.repo)})
        self._notice(name, seen=True)
        return [self.home.path / f".agentkit/state/{kind}-{name}.{ext}"
                for kind, ext in (("session", "json"), ("plan", "md"), ("notify", "json"),
                                  ("seat", "json"), ("seat", "lock"))]

    def _add_renames(self):
        return [path for name in RENAMED if name in GONE for path in self._gone_seat(name)] + [
            self.home.write(f".agentkit/state/session-{seat}-was-{k}.json", {"renamed": seat})
            for seat in RENAMED for k in range(10)]

    def _add_gone(self):
        return [path for name in GONE for path in self._gone_seat(name)]

    def _add_runs_at_rest(self):
        return [self._write_rest_run(n, f"past-{n % 100:02}") for n in range(RUNS, REST_RUNS)]

    def _add_waiting(self):
        created, runs_dir = [], self.home.path / ".agentkit/runs"
        for n, seat in enumerate(GONE[:WAITING]):
            created += self._gone_seat(seat)
            rec = ended(REST_RUNS + n, seat, self.now)
            created.append(self.home.write(runs_dir / rec["run_id"] / "run.json", {
                **rec, "state": "waiting", "merged": False, "repo": str(self.repo),
                "waiting_on": {"line": ".merge-acme.lock", "joined": self.now}}).parent)
        return created

    def _add_endings(self):
        created, runs_dir = [], self.home.path / ".agentkit/runs"
        for n, seat in enumerate(SEATS[::2]):
            for k in range(ENDINGS):
                rec = ended(REST_RUNS + 100 + n * ENDINGS + k, seat, self.now)
                created.append(self.home.write(runs_dir / rec["run_id"] / "run.json", {
                    **rec, "started_at": self.now - 3600, "finished_at": self.now - 2700,
                    "handed_back": None, "reported": False, "repo": str(self.repo)}).parent)
        return created

    def _touch_marks(self):
        (self.home.path / ".agentkit/state/runs-moved").touch()
        (self.home.path / ".agentkit/state/seats-moved").touch()

    def _clear(self, paths):
        for path in paths:
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
        self._touch_marks()

    def _notice(self, name, **fields):
        return self.home.write(
            f".agentkit/state/notify-{name}.json",
            {"session": name, "kind": "needs", "text": "Which one?",
             "time": time.time(), **fields})

    def _alone(self, loads, base_cpu):
        """What each of `loads` costs in a still minute of its own, after those costing too much."""
        costs = {}
        for label, add in loads:
            mine = add()
            self._touch_marks()
            self.steady()
            costs[label], *_ = self.still_minute()
            self._clear(mine)
            self.steady()
        ranked = sorted(costs, key=costs.get, reverse=True)
        over = [label for label in ranked if costs[label] >= 2 * base_cpu]
        each = "; ".join(f"{label}={costs[label]} ({costs[label] / max(1, base_cpu):.2f}x)"
                         for label in ranked)
        return f"{', '.join(over) or f'none alone, most {ranked[0]}'} [{each}]"

    def test_an_open_screen_at_rest_costs_little(self):
        wrong = []      # all of it, so what one check finds hides no other's
        budget = self.held()
        base_cpu, read, _, _ = self.still_minute()
        if read >= budget:
            wrong.append(f"idle minute read {read} >= {budget} held")

        loads = (
            ("ten renames", self._add_renames),
            ("gone seats", self._add_gone),
            ("runs at rest", self._add_runs_at_rest),
            ("waiting runs", self._add_waiting),
            ("endings owed", self._add_endings),
        )
        added = [path for _, add in loads for path in add()]
        added += [self._notice(name, seen=name != SEATS[1]) for name in SEATS]
        self._touch_marks()
        self.menu.wait(row(SEATS[1], "needs you"), bound=BOUND)
        self.steady()

        budget, owed = self.held(), ENDINGS * len(SEATS[::2])
        cpu, read, listed, opened = self.still_minute(
            runs_dir=self.home.path / ".agentkit/runs",
            watch_files=[path for files in ("notify-*.json", "plan-*.md", "session-*.json")
                         for path in (self.home.path / ".agentkit/state").glob(files)])
        if read >= budget:
            wrong.append(f"loaded minute read {read} >= {budget} held")
        if listed >= owed:
            wrong.append(f"listed runs {listed} times >= {owed} endings owed")
        if opened:
            wrong.append(f"{len(opened)} unchanged files opened, as {opened[:10]}")

        self._notice(SEATS[1], seen=True)
        try:
            self.menu.wait(lambda s: row(SEATS[1])(s) and not row(SEATS[1], "needs you")(s),
                           bound=BOUND)
        except AssertionError as unchanged:
            wrong.append(str(unchanged))

        if cpu >= 2 * base_cpu:
            self._clear(added)
            self.steady()
            wrong.append(f"loaded minute cost {cpu} ticks >= 2 * {base_cpu} "
                         f"({cpu / max(1, base_cpu):.2f}x): {self._alone(loads, base_cpu)}")
        if wrong:
            self.fail("\n".join(wrong))


if __name__ == "__main__":
    unittest.main()

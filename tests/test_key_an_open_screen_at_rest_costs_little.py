"""An open ak screen at rest costs little across every load, checked in two still minutes.

One open screen runs a still minute on a plain baseline (thirty live seats, half planned, 2,000
runs at rest), then a still minute with every load at once: ten rename pointers leading to each
seat, sixty gone planned seats, 6,000 runs at rest (dated a week ago, with task and repo paths),
fifteen gone seats waiting in one landing line, fifteen live planned seats owed eight endings each
(120 owed), and unchanged notices, plans and session records on disk.

Meanwhile one live seat's state file is touched every few seconds without changing its bytes,
triggering screen reads as a live seat's own hooks do so unchanged gone seats must stay kept.
Both minutes read fewer bytes (`rchar`) than their files hold; the loaded minute lists the runs
directory fewer times than the endings owed, opens no unchanged notice, plan or session file
(inotify), and costs less than twice the baseline's CPU (reaped children included); a changed
notice then clears on screen.  Only when the combined CPU check fails does each load get a still
minute of its own on the same screen, naming the load that costs too much.
Black-box: the program `AK_BIN` names runs in a person's terminal (tests/fixtures/akterm.py).
"""

import ctypes
import os
from pathlib import Path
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
    BOUND, EVENT, GONE, IN_CLOSE_NOWRITE, IN_OPEN, MINUTE, PLAN, REST_RUNS, RUNS, SEATS, WEEK,
    OpenScreen, ended, row)

WINDOW = 10       # seconds: one menu.TICK, so consecutive settle windows see the same cadence
EVERY = 3         # seconds between touches of one live seat's file, each triggering a screen read
ENDINGS = 8       # unhanded-back merges per planned live seat (120 owed across SEATS[::2])
WAITING = 15      # gone seats waiting in one landing line (off page 1: no breathing dots on page 1)


def _read_events(queue):
    try:
        events = os.read(queue, 1 << 20)
    except BlockingIOError:
        return
    at = 0
    while at < len(events):
        wd, mask, _, name = EVENT.unpack_from(events, at)
        yield wd, mask, name
        at += EVENT.size + name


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
        cls.menu = Terminal(home, "--client", size=(100, 24))
        cls.menu.wait(row(SEATS[0]), bound=BOUND)
        cls.pid = cls.screen_pid()
        cls.steady()

    @classmethod
    def _write_rest_run(cls, n, seat):
        record = ended(n, seat, cls.now)
        task = cls.home.write(f".agentkit/runs/{record['run_id']}/task.md", "Fix it.\n", ago=WEEK)
        return cls.home.write(
            task.with_name("run.json"),
            {**record, "task": str(task), "repo": str(cls.repo)}, ago=WEEK).parent

    @classmethod
    def steady(cls):
        """Once two TICK-sized windows of CPU are within a fifth of each other: done settling."""
        deadline, last = time.monotonic() + BOUND, None
        while True:
            assert time.monotonic() < deadline, "the screen never settled"
            start = cls.cpu()
            time.sleep(WINDOW)
            window = cls.cpu() - start
            if last is not None and abs(window - last) * 5 <= max(window, last, 5):
                return
            last = window

    @classmethod
    def held_all(cls):
        """Bytes every non-temporary file under state/ and runs/ holds."""
        return sum(
            path.stat().st_size
            for folder in (cls.home.path / ".agentkit/state", cls.home.path / ".agentkit/runs")
            for path in folder.rglob("*") if path.is_file() and path.suffix != ".tmp")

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
        deadline = time.monotonic() + BOUND
        while not touch_path.exists():
            self.assertLess(time.monotonic(), deadline, f"{touch_path} never appeared")
            time.sleep(0.05)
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
            for wd, mask, name in _read_events(queue):
                if wd == runs_wd:
                    listed += bool(mask & IN_OPEN and not name)   # a name: child, not dir itself
                elif mask & IN_OPEN and wd in watches:
                    opened.add(watches[wd])
        finally:
            stop.set()
            writer.join()
            os.close(queue)
        return cpu1 - cpu0, read1 - read0, listed, sorted(opened)

    def _gone_seat(self, n, name):
        Seat(self.home, name, cwd=self.repo, alive=False,
             record={"created": self.now - 3600 + n, "repo": str(self.repo)}, planned=True)
        return [self.home.path / f".agentkit/state/{kind}-{name}.{ext}"
                for kind, ext in (("session", "json"), ("plan", "md"),
                                  ("seat", "json"), ("seat", "lock"))]

    def _add_renames(self):
        return [self.home.write(f".agentkit/state/session-{seat}-was-{k}.json", {"renamed": seat})
                for seat in SEATS for k in range(10)]

    def _add_gone(self):
        return [path for n, name in enumerate(GONE) for path in self._gone_seat(n, name)]

    def _add_runs_at_rest(self):
        return [self._write_rest_run(n, f"past-{n % 100:02}") for n in range(RUNS, REST_RUNS)]

    def _add_waiting_and_endings(self):
        created, runs_dir = [], self.home.path / ".agentkit/runs"
        for n, seat in enumerate(GONE[:WAITING]):
            if not (self.home.path / f".agentkit/state/session-{seat}.json").exists():
                created += self._gone_seat(n, seat)
            rec = ended(REST_RUNS + n, seat, self.now)
            created.append(self.home.write(runs_dir / rec["run_id"] / "run.json", {
                **rec, "state": "waiting", "merged": False, "repo": str(self.repo),
                "waiting_on": {"line": ".merge-acme.lock", "joined": self.now}}).parent)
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

    def test_an_open_screen_at_rest_costs_little(self):
        budget1 = self.held_all()
        base_cpu, base_read, _, _ = self.still_minute()
        self.assertLess(base_read, budget1, f"idle minute read {base_read} >= {budget1} held")

        loads = (
            ("ten renames", self._add_renames),
            ("gone seats", self._add_gone),
            ("runs at rest", self._add_runs_at_rest),
            ("waiting runs and endings owed", self._add_waiting_and_endings),
        )
        added = [path for _, add in loads for path in add()]
        notices = [self._notice(name, **({"seen": True} if name != SEATS[1] else {}))
                   for name in SEATS]
        added.extend(notices)
        self._touch_marks()
        self.menu.wait(row(SEATS[1], "needs you"), bound=BOUND)
        self.steady()

        watch_files = (notices
                       + [self.home.path / f".agentkit/state/plan-{n}.md" for n in SEATS[::2]]
                       + [self.home.path / f".agentkit/state/session-{n}.json" for n in SEATS])
        budget2 = self.held_all()
        loaded_cpu, loaded_read, listed, opened = self.still_minute(
            runs_dir=self.home.path / ".agentkit/runs", watch_files=watch_files)

        self.assertLess(loaded_read, budget2,
                        f"loaded minute read {loaded_read} >= {budget2} held")
        self.assertLess(listed, ENDINGS * len(SEATS[::2]),
                        f"listed runs {listed} times >= {ENDINGS * len(SEATS[::2])} endings owed")
        self.assertEqual(opened, [], f"unchanged files opened during still minute: {opened[:10]}")

        self._notice(SEATS[1], seen=True)
        self.menu.wait(lambda s: row(SEATS[1])(s) and not row(SEATS[1], "needs you")(s),
                       bound=BOUND)

        if loaded_cpu < 2 * base_cpu:
            return

        # Only on failure: give each load a still minute of its own to name the culprit.
        self._clear(added)
        self.steady()
        scores = []
        for label, add in loads:
            mine = add()
            self._touch_marks()
            self.steady()
            cpu, _, _, _ = self.still_minute()
            scores.append((label, cpu, cpu / max(1, base_cpu)))
            self._clear(mine)
            self.steady()
        scores.sort(key=lambda item: -item[1])
        over = [label for label, cpu, _ in scores if cpu >= 2 * base_cpu]
        culprit = ", ".join(over) if over else f"heaviest: {scores[0][0]}"
        detail = "; ".join(f"{label}={cpu} ({ratio:.2f}x)" for label, cpu, ratio in scores)
        self.fail(f"loaded minute cost {loaded_cpu} ticks >= 2 * {base_cpu} "
                  f"({loaded_cpu / max(1, base_cpu):.2f}x); {culprit} [{detail}]")


if __name__ == "__main__":
    unittest.main()

"""The warm server's reader and looker share one parse of each run (`agentkit/warm.py`).

Both read every run as they start and keep what they read all day.  The reader parses each
run.json before it forks the looker, so both first reads find it parsed, unchanged since, and keep
one copy between them.  A real server, as `test_warm_menu.py` runs one, notes here each run.json it
parses and each read the two keep (`rest_may_lag`), by the module asking: one parse for both, a
replacement read by both, the popup as ever, a looker gone reaped by the reader (and survived when
SIGCHLD is inherited as SIG_IGN), unrelated child statuses preserved, and an orphaned reader after
a slow prime starting no looker.
"""

import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from test_warm_menu import UNHURRIED, Home

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, looker as looker_mod, menu, update, warm

# before the server's own script: a run.json written just now is kept as an archive's is
# (`parsed.FRESH`), and each parse and each read noted, a line each, in ACME_HEARD
PROBE = """import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))))
from agentkit import menu, parsed, record
parsed.FRESH = 0
heard = os.open(os.environ["ACME_HEARD"], os.O_WRONLY | os.O_APPEND)

def note(**event):
    os.write(heard, json.dumps({"pid": os.getpid(), **event}).encode() + b"\\n")

def parse(text, parse=record._parsed):
    state = parse(text)
    note(parsed=state.get("title"))
    return state

def run_records(*, rest_may_lag=False, read=menu.run_records, **kw):
    records = read(rest_may_lag=rest_may_lag, **kw)
    if rest_may_lag:
        note(read=[state.get("title") for _, state in records],
             by=sys._getframe(1).f_globals["__name__"])
    return records

record._parsed, menu.run_records = parse, run_records
"""
# inherits SIGCHLD=SIG_IGN and records each missing child from waitpid before re-raising it
IGN_WAIT = """import signal
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
def _waitpid(pid, flags, real=os.waitpid):
    try:
        return real(pid, flags)
    except ChildProcessError:
        note(missing=pid)
        raise
os.waitpid = _waitpid
"""
READERS = {"agentkit.menu", "agentkit.looker"}   # the reader's `menu.rows`, `looker.serve`


class SharedArchive(unittest.TestCase):
    def _warm_run(self, extra=""):
        home = Home(self)
        log = home.root / "heard"
        log.touch()
        home.env["ACME_HEARD"] = str(log)
        run = home.root / ".agentkit" / "runs" / "20261221-0100-fix-api"
        run.mkdir(parents=True)

        def write(title):       # replaced whole, as ak writes a record
            (run / "next.json").write_text(json.dumps({"state": "pass", "title": title,
                                                       "repo": str(run)}))
            os.replace(run / "next.json", run / "run.json")

        def until(pred):
            while True:
                events = [json.loads(line) for line in log.read_text().splitlines()]
                if pred(events):
                    return events
                time.sleep(0.02)

        def read_by(title, who=READERS):
            return until(lambda es: {e.get("by") for e in es if e.get("read") == [title]} >= who)

        def start():
            proc = subprocess.Popen(
                [sys.executable, "-c", PROBE + extra + UNHURRIED, str(home.warm), "serve"],
                env=home.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
            home.started.append(proc)
            home.up()
            return proc

        return home, write, until, read_by, start

    def _popup_warm(self, home):
        client, master = home.popup()
        # drawn by the server's fork: a cold popup would be `bin/ak` by now
        self.assertIn(str(home.warm).encode(),
                      Path(f"/proc/{client.pid}/cmdline").read_bytes().split(b"\0"))
        os.write(master, b"\x1b")
        self.assertEqual(client.wait(), 0)

    def _look_up(self, home, until=None):
        """The `.look` path once the looker is listening (and past `stat(sock)` where `until` is
        given)."""
        look = home.socket.with_suffix(".look")
        here = os.open(".", os.O_RDONLY)
        os.chdir(home.state)
        try:
            while True:
                with socket.socket(socket.AF_UNIX) as probe:
                    try:
                        probe.connect(look.name)
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(0.02)
        finally:
            os.fchdir(here)
            os.close(here)
        if until is not None:
            until(lambda es: sum(e.get("by") == "agentkit.looker" for e in es) >= 2)
        return look

    def test_one_parse_serves_reader_and_looker_and_a_replacement_reaches_both(self):
        home, write, until, read_by, start = self._warm_run()
        write("first")
        start()
        events = read_by("first")
        self.assertEqual([event["parsed"] for event in events if "parsed" in event], ["first"],
                         "the reader's and the looker's first reads share one parse of the run")

        write("second")
        events = read_by("second")
        self._popup_warm(home)

        looker = next(event["pid"] for event in events if event.get("by") == "agentkit.looker")
        self._look_up(home, until).unlink()     # not its own: it leaves
        while Path(f"/proc/{looker}").exists():
            time.sleep(0.02)                    # a zombie until its parent, the reader, reaps it

    def test_reader_keeps_reading_when_sigchld_is_ignored_and_looker_ends(self):
        home, write, until, read_by, start = self._warm_run(IGN_WAIT)
        write("first")
        server = start()
        events = read_by("first")
        looker = next(event["pid"] for event in events if event.get("by") == "agentkit.looker")
        self._look_up(home, until).unlink()
        while Path(f"/proc/{looker}").exists():
            time.sleep(0.02)                    # auto-reaped under SIG_IGN
        until(lambda es: any(e.get("missing") == looker for e in es))
        self.assertIsNone(server.poll(), "ChildProcessError on waitpid must not stop the server")

        write("second")
        read_by("second", {"agentkit.menu"})
        self._popup_warm(home)
        self.assertIsNone(server.poll())

    def test_looker_retires_when_server_dies_even_with_reader_paused(self):
        hold = """import os, sys, time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[1]))))
from agentkit import menu
root, read_orig = Path(os.environ["HOME"]), menu.run_records
def read(**kw):
    census = root / "census"
    if sys._getframe(1).f_globals["__name__"] == "agentkit.looker" and not census.exists():
        tmp = root / "census.tmp"
        tmp.write_text(f"{os.getpid()} {os.getppid()}")
        tmp.replace(census)
        while not (root / "release").exists():
            time.sleep(0.01)
    return read_orig(**kw)
menu.run_records = read
"""

        def stopped(pid):
            try:
                return "\nState:\tT" in Path(f"/proc/{pid}/status").read_text()
            except OSError:
                return False

        def exited(pid):
            try:
                return "\nState:\tZ" in Path(f"/proc/{pid}/status").read_text()
            except OSError:
                return True

        for during_startup in (True, False):
            with self.subTest(during_startup=during_startup):
                home = Home(self)
                procs = []

                def kill_all(procs=procs):
                    for proc in procs:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait()

                self.addCleanup(kill_all)
                orig = subprocess.Popen(
                    [sys.executable, "-c", hold + UNHURRIED, str(home.warm), "serve"],
                    env=home.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
                procs.append(orig)
                census, release = home.root / "census", home.root / "release"
                while not census.exists():
                    time.sleep(0.01)
                looker_pid, reader_pid = map(int, census.read_text().split())
                if not during_startup:
                    release.touch()
                    self._look_up(home)
                os.kill(reader_pid, signal.SIGSTOP)
                while not stopped(reader_pid):
                    time.sleep(0.01)
                orig.kill()
                orig.wait()
                if during_startup:
                    procs.append(home.serve())
                    look = self._look_up(home)
                    before = look.stat().st_ino
                    release.touch()
                    while not exited(looker_pid):
                        time.sleep(0.01)
                    self.assertEqual(look.stat().st_ino, before)
                else:
                    while not exited(looker_pid):
                        time.sleep(0.01)
                    here = os.open(".", os.O_RDONLY)
                    os.chdir(home.state)
                    try:
                        with socket.socket(socket.AF_UNIX) as conn:
                            self.assertNotEqual(conn.connect_ex(home.socket.stem + ".look"), 0)
                    finally:
                        os.fchdir(here)
                        os.close(here)

    def test_orphaned_reader_starts_no_looker_after_slow_prime(self):
        home = Home(self)
        started = home.root / "looker-started"
        pipes = [os.pipe() for _ in range(3)]
        (priming_r, priming_w), (release_r, release_w), (alive_r, alive_w) = pipes
        lock = os.open(home.lock, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pid = os.fork()
        if pid == 0:
            try:
                for fd in (priming_r, release_w, alive_r):
                    os.close(fd)

                def slow_prime(**_kw):
                    os.write(priming_w, b"p")
                    os.read(release_r, 1)
                    return []

                with patch.dict(os.environ, {"HOME": str(home.root)}), \
                        patch.object(config, "HOME", home.root / ".agentkit"), \
                        patch.object(menu, "run_records", side_effect=slow_prime), \
                        patch.object(looker_mod, "serve",
                                     lambda *_a, **_kw: (started.write_text("1"), os._exit(0))), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(lock)
            finally:
                os._exit(1)
        for fd in (lock, priming_w, release_r, alive_w):
            os.close(fd)
        for fd in (priming_r, release_w, alive_r):
            self.addCleanup(os.close, fd)

        def finish():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

        self.addCleanup(finish)
        self.assertEqual(os.read(priming_r, 1), b"p")
        finish()
        os.write(release_w, b"g")
        self.assertEqual(os.read(alive_r, 1), b"")   # reader (and any looker it started) ended
        self.assertFalse(started.exists(), "orphaned reader started a looker after its slow prime")

    def test_reaping_looker_preserves_unrelated_child_statuses(self):
        home = Home(self)
        res_r, res_w = os.pipe()
        nudge_r, nudge_w = os.pipe()
        os.set_blocking(nudge_r, False)
        os.write(nudge_w, b".")
        pid = os.fork()
        if pid == 0:
            try:
                os.close(res_r)
                os.close(nudge_w)
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                looker = os.fork()
                if looker == 0:
                    os._exit(0)
                other = os.fork()
                if other == 0:
                    os._exit(7)
                for child in (looker, other):
                    while "State:\tZ" not in Path(f"/proc/{child}/status").read_text():
                        time.sleep(0.005)

                def rows(_cfg, **_kw):
                    with self.assertRaises(ChildProcessError):
                        os.waitpid(looker, os.WNOHANG)   # looker reaped on the full check
                    self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(other, 0)[1]), 7)
                    ran = subprocess.run([sys.executable, "-c", "raise SystemExit(9)"])
                    self.assertEqual(ran.returncode, 9)
                    os.write(res_w, b"ok")
                    os._exit(0)

                with patch.dict(os.environ, {"HOME": str(home.root)}), \
                        patch.object(config, "HOME", home.root / ".agentkit"), \
                        patch.object(menu, "rows", side_effect=rows):
                    warm._read(os.open(os.devnull, os.O_WRONLY), server=os.getppid(),
                               nudge=nudge_r, looker=looker)
            finally:
                os._exit(1)
        os.close(res_w)
        os.close(nudge_r)
        os.close(nudge_w)
        self.addCleanup(os.close, res_r)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(os.read(res_r, 4), b"ok")


if __name__ == "__main__":
    unittest.main()

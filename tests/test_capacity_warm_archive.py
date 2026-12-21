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

    def test_one_parse_serves_reader_and_looker_and_a_replacement_reaches_both(self):
        home, write, _until, read_by, start = self._warm_run()
        write("first")
        start()
        events = read_by("first")
        self.assertEqual([event["parsed"] for event in events if "parsed" in event], ["first"],
                         "the reader's and the looker's first reads share one parse of the run")

        write("second")
        events = read_by("second")
        self._popup_warm(home)

        looker = next(event["pid"] for event in events if event.get("by") == "agentkit.looker")
        (home.state / (home.socket.stem + ".look")).unlink()    # not its own: it leaves
        while Path(f"/proc/{looker}").exists():
            time.sleep(0.02)                    # a zombie until its parent, the reader, reaps it

    def test_reader_keeps_reading_when_sigchld_is_ignored_and_looker_ends(self):
        home, write, until, read_by, start = self._warm_run(IGN_WAIT)
        write("first")
        server = start()
        events = read_by("first")
        looker = next(event["pid"] for event in events if event.get("by") == "agentkit.looker")
        (home.state / (home.socket.stem + ".look")).unlink()
        while Path(f"/proc/{looker}").exists():
            time.sleep(0.02)                    # auto-reaped under SIG_IGN
        until(lambda es: any(e.get("missing") == looker for e in es))
        self.assertIsNone(server.poll(), "ChildProcessError on waitpid must not stop the server")

        write("second")
        read_by("second", {"agentkit.menu"})
        self._popup_warm(home)
        self.assertIsNone(server.poll())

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

"""A real warm server shares its first parse, then the reader and looker read independently."""

from contextlib import chdir, suppress
import json
import os
from pathlib import Path
import resource
import runpy
import signal
import socket
import subprocess
import sys
import time
import unittest

from test_warm_menu import REPO, Home
from agentkit import host, warm


def serve():
    """Trace the server and its forks in one append-only log in their own HOME."""
    from agentkit import menu, parsed, record, warm
    root = Path.home()
    log = os.open(root / "events", os.O_WRONLY | os.O_APPEND)
    server = os.getpid()
    parsed.FRESH = 0       # treat the new receipt as an archive's
    warm.WAIT = None
    warm.LIST_EVERY = warm.FULL_EVERY = menu.STIR = 0.1
    signal.signal(signal.SIGCHLD, signal.SIG_IGN if "IGNORE" in os.environ else signal.SIG_DFL)
    if "WIDE" in os.environ:
        _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
        while os.open(os.devnull, os.O_RDONLY) < int(os.environ["WIDE"]):
            pass

    def note(event):
        os.write(log, f"{os.getpid()} {event}\n".encode())
        if event == os.environ.get("PAUSE"):
            os.kill(os.getpid(), signal.SIGSTOP)

    def unlink(event, args):
        if event == "os.remove" and os.fsdecode(args[0]).endswith(".look"):
            note("unlink")

    def listen(sock, *args, original=socket.socket.listen):
        hook = sock.getsockname().endswith(".look")
        if hook:
            note("before listen")
        original(sock, *args)
        if hook:
            note("listening")

    sys.addaudithook(unlink)
    socket.socket.listen = listen

    def parse(text, original=record._parsed):
        state = original(text)
        note(f"parsed {state['title']}")
        return state

    sibling = None

    def census(*, cache=True, rest_may_lag=False, original=menu.run_records):
        nonlocal sibling
        records = original(cache=cache, rest_may_lag=rest_may_lag)
        who = "reader" if cache else "looker"
        if not rest_may_lag:
            who = "prime"
            if cache:
                note("primed with SQLite")
        if who == "prime" and "SIBLING" in os.environ:
            sibling = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
            os.waitid(os.P_PID, sibling.pid, os.WEXITED | os.WNOWAIT)  # leave its status pending
        if who == "looker" and os.environ.get("PAUSE") == "looker second":
            menu.STIR = 3600  # only the queued request wakes the next census
        for _, state in records:
            if sibling and who == "reader" and state["title"] == "second":
                later = subprocess.run([sys.executable, "-c", "raise SystemExit(9)"])
                note(f"statuses {sibling.wait()} {later.returncode}")
                sibling = None
            note(f"{who} {state['title']}")
        return records

    def fork(original=os.fork):
        note("fork")
        pid = original()
        if pid == 0 and os.getppid() == server and (root / "hold-menu").exists():
            note("menu")
            os.kill(os.getpid(), signal.SIGSTOP)  # before it closes any inherited descriptor
        return pid

    def waitpid(pid, flags, original=os.waitpid):
        try:
            result = original(pid, flags)
        except ChildProcessError:
            note(f"missing {pid}")
            raise
        if result[0]:
            note(f"reaped {pid}")
        return result

    record._parsed, menu.run_records = parse, census
    os.fork, os.waitpid = fork, waitpid
    runpy.run_path(str(REPO / "agentkit" / "warm.py"), run_name="__main__")


class WarmProcesses(unittest.TestCase):
    script = __file__          # its `serve` runs the server

    def setUp(self):
        self.home = Home(self)
        self.log = self.home.root / "events"
        self.log.touch()
        self.look = self.home.state / warm.hook_name(self.home.socket.stem)
        self.archive = self.home.root / ".agentkit" / "runs" / "20261221-0100-fix-api"
        self.archive.mkdir(parents=True)
        self.write("first")

    def write(self, title):
        new = self.archive / "next.json"
        new.write_text(json.dumps({"state": "pass", "title": title, "repo": str(self.archive)}))
        new.replace(self.archive / "run.json")

    def start(self, what="serve", **env):
        self.server = subprocess.Popen([sys.executable, self.script, what],
                                       env={**self.home.env, **env}, start_new_session=True,
                                       stdin=subprocess.DEVNULL)
        self.addCleanup(self.stop, self.server)

    def stop(self, server):
        with suppress(ProcessLookupError):
            os.killpg(server.pid, signal.SIGKILL)  # including stopped or orphaned children
        server.wait()

    def until(self, check, what):
        deadline = time.monotonic() + 20
        while not (result := check()):
            if time.monotonic() >= deadline:
                self.fail(f"waiting for {what}, saw {self.log.read_text()[-500:]}")
            time.sleep(0.01)
        return result

    def pids(self, *events):
        entries = (line.split(" ", 1) for line in self.log.read_text().splitlines())
        return [int(pid) for pid, event in entries if event in events]

    def heard(self, event):
        return self.until(lambda: self.pids(event), event)[0]

    def shared(self, **env):
        self.start(**env)
        self.reader = self.heard("reader first")
        self.looker = self.heard("looker first")
        self.assertEqual(self.pids("parsed first"), [self.reader])
        self.assertFalse(self.pids("primed with SQLite"))
        self.assertEqual(host.proc_stat(self.looker).ppid, self.reader)

    def stopped(self, pid):
        self.until(lambda: (stat := host.proc_stat(pid)) and stat.state == "T", f"stop {pid}")

    def exited(self, pid):
        self.until(lambda: not (stat := host.proc_stat(pid)) or stat.exited, f"exit {pid}")

    def listening(self, **env):
        self.shared(**env)
        self.until(lambda: len(self.pids("looker first")) >= 2, "listening looker")

    def check_warm(self):
        """The server hands a menu here its last read, once it has one."""
        subprocess.run([sys.executable, "-c", "import time; from agentkit import menu, warm\n"
                        "while not warm.latest(menu.CODE): time.sleep(0.05)"], env=self.home.env,
                       cwd=REPO, timeout=60, check=True)
        self.assertIsNone(self.server.poll())

    def lose_server(self):
        os.kill(self.reader, signal.SIGSTOP)
        self.stopped(self.reader)
        self.server.kill()
        self.server.wait()


class SharedArchive(WarmProcesses):
    def test_looker_keeps_listening_above_the_select_descriptor_limit(self):
        self.listening(WIDE="1121")

    def test_one_parse_then_both_read_a_replacement_and_a_menu_is_warm(self):
        self.shared()
        self.write("second")
        self.assertEqual(self.heard("reader second"), self.reader)
        self.assertEqual(self.heard("looker second"), self.looker)
        self.check_warm()

    def check_reaping(self, event, **env):
        self.listening(**env)
        self.look.unlink()
        self.assertEqual(self.heard(f"{event} {self.looker}"), self.reader)
        self.assertIsNone(host.proc_stat(self.looker))
        self.write("second")
        self.assertEqual(self.heard("reader second"), self.reader)
        self.assertIsNone(self.server.poll())

    def test_reader_reaps_only_its_looker(self):
        self.check_reaping("reaped", SIBLING="1")
        self.assertEqual(self.pids("statuses 7 9"), [self.reader])

    def test_reader_keeps_reading_when_sigchld_is_ignored_and_looker_ends(self):
        self.check_reaping("missing", IGNORE="1")
        self.check_warm()

    def test_orphaned_reader_starts_no_looker_after_slow_prime(self):
        self.start(PAUSE="prime first")
        reader = self.until(lambda: self.pids("prime first", "reader first", "looker first"),
                            "first census")[0]
        self.assertEqual(self.pids("prime first"), [reader])
        self.stopped(reader)
        self.server.kill()
        self.server.wait()
        os.kill(reader, signal.SIGCONT)
        self.exited(reader)
        self.assertNotIn(reader, self.pids("fork"))

    def test_looker_orphaned_during_startup_leaves_the_new_socket_alone(self):
        self.shared(PAUSE="looker first")
        self.stopped(self.looker)
        self.lose_server()
        with chdir(self.home.state), socket.socket(socket.AF_UNIX) as replacement:
            self.look.unlink()
            replacement.bind(self.look.name)
            replacement.listen()
            inode = self.look.stat().st_ino
            os.kill(self.looker, signal.SIGCONT)
            self.exited(self.looker)
            self.assertEqual(self.look.stat().st_ino, inode)

    def test_looker_retires_even_with_reader_and_new_menu_paused(self):
        self.listening()
        (self.home.root / "hold-menu").touch()
        with chdir(self.home.state), socket.socket(socket.AF_UNIX) as conn:
            conn.connect(self.home.socket.name)
            self.stopped(self.heard("menu"))
            self.lose_server()
            self.exited(self.looker)

    def test_server_lost_during_a_census_starts_no_look_for_a_waiting_client(self):
        self.shared(PAUSE="looker second")
        self.write("second")
        with chdir(self.home.state), socket.socket(socket.AF_UNIX) as conn:
            self.until(lambda: conn.connect_ex(self.look.name) == 0, "look socket")
            self.stopped(self.looker)
            self.lose_server()
            os.kill(self.looker, signal.SIGCONT)
            self.exited(self.looker)
            self.assertNotIn(self.looker, self.pids("fork"))


if __name__ == "__main__":
    if sys.argv[1:] in (["serve"], ["look"]):
        serve()
    unittest.main()

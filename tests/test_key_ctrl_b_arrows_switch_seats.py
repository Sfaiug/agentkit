"""Ctrl-b Up and Ctrl-b Down switch only the pressing client across open seats in menu order.

In main-screen order (`acme`, `fix-api`, `docs` -- distinct from alphabetical and creation order,
with `fix-api` filed via a run vote just as `menu.rows` does), Ctrl-b Down moves the pressing
client to the next open seat, Ctrl-b Up moves to the previous one wrapping at the ends, repeating
the arrow steps again without a second prefix, closed and exited seats are skipped, other clients
and seat panes stay untouched, a single open seat sends no switch, seats named `switch` or `-h`
still work, mid-handoff target close or client detach leaves no error or leftover option, and a
tick installs the bindings on an older server.
Black-box: runs `AK_BIN` from outside through tests/fixtures/akbin.py on Home's isolated tmux.
"""

import os
from pathlib import Path
import shlex
import signal
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal

CONF = ".agentkit/state/tmux.conf"
CLAUDE = "#!/bin/sh\nexec sleep 600\n"


def until(test, what, bound=30):
    deadline = time.monotonic() + bound
    while not (found := test()):
        if time.monotonic() > deadline:
            raise AssertionError(f"never {what}")
        time.sleep(0.05)
    return found


def make_project(home, name):
    path = home.path / "code" / name
    path.mkdir(parents=True, exist_ok=True)
    done = home.run("git", "init", "-q", str(path))
    assert done.code == 0, done.err
    return path


def open_seat(home, name, cwd):
    done = home.ak("orch", name, "--model", "opus", "--workers", "opus", tty=True, cwd=cwd)
    assert done.code == 0, done.err
    return done


def attach_client(case, home, seat):
    term = Terminal(home, "-L", SOCKET, "attach-session", "-t", f"={seat}:", program=REAL_TMUX)
    tty = home.tmux("display-message", "-p", "-t", term.pane, "#{pane_tty}",
                    server=SERVER).out.strip()
    case.addCleanup(until, lambda: tty not in clients(home), f"detach {tty}")
    case.addCleanup(home.tmux, "kill-session", "-t", term.pane, server=SERVER)
    until(lambda: clients(home).get(tty) == seat, f"attach {tty} to {seat}")
    return term, tty


def clients(home):
    listed = home.tmux("list-clients", "-F", "#{client_name}\t#{client_session}").out
    return dict(line.split("\t") for line in listed.splitlines() if "\t" in line)


def pending_options(home):
    return [line for line in home.tmux("show-options", "-s").out.splitlines()
            if line.startswith("@ak_switch_")]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CtrlBArrowsSwitchSeats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home(tmux_log=True)
        cls.addClassCleanup(home.close)
        home.fake("claude", CLAUDE)
        now = int(time.time())
        alpha, beta = make_project(home, "alpha"), make_project(home, "beta")
        open_seat(home, "acme", alpha)
        # Unfiled `fix-api` (repo=None) with a run under `beta`: menu.rows files it under beta.
        cls.fix = Seat(home, "fix-api", cwd=beta,
                       record={"repo": None, "created": now - 200, "launched": now})
        home.write(".agentkit/runs/20261220-0900-fix-api/run.json", {
            "run_id": "20261220-0900-fix-api", "launched_session": "fix-api",
            "repo": str(beta), "state": "queued",
        })
        Seat(home, "ghost-mid", cwd=beta, alive=False,
             record={"repo": str(beta), "created": now - 250})
        cls.docs = Seat(home, "docs", record={"repo": None, "created": now - 900})

    def test_conf_binds_repeatable_prefix_up_and_down_without_shadowing_switch(self):
        lines = (self.home.path / CONF).read_text().splitlines()
        for key in ("Up", "Down"):
            with self.subTest(key=key):
                bound = [line for line in lines if line.startswith(f"bind-key -r {key} ")]
                self.assertEqual(len(bound), 1, lines)
                self.assertIn("switch-client -c", bound[0])
                self.assertIn("client_name", bound[0])
                listed = self.home.tmux("list-keys", "-T", "prefix", key)
                self.assertEqual(listed.code, 0, listed.err)
                self.assertIn("-r", listed.out)
                self.assertNotIn("select-pane", listed.out)
        planned = self.home.ak("orch", "switch", "--dry-run", "--model", "opus", "--workers", "opus")
        self.assertEqual(planned.code, 0, planned.err)
        self.assertTrue(any(line.startswith("session switch in ")
                            for line in planned.out.splitlines()), planned.out)

    def test_down_up_wrap_repeat_skip_closed_and_only_move_pressing_client(self):
        self.assertEqual(self.home.tmux("set-option", "-g", "repeat-time", "10000").code, 0)
        first, mine = attach_client(self, self.home, "acme")
        second, theirs = attach_client(self, self.home, "acme")
        fix_typed, docs_typed = self.fix.typed(), self.docs.typed()

        # Down from acme reconciles fix-api under beta, skips ghost-mid, moves only first.
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "fix-api", "switch first to fix-api")
        self.assertEqual(clients(self.home), {mine: "fix-api", theirs: "acme"})

        # Up steps to acme, bare Up repeat wraps to docs, Down wraps back to acme.
        first.keys("C-b", "Up")
        until(lambda: clients(self.home).get(mine) == "acme", "step first back to acme")
        first.keys("Up")
        until(lambda: clients(self.home).get(mine) == "docs", "repeat Up wrap to docs")
        self.assertEqual(clients(self.home), {mine: "docs", theirs: "acme"})
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "acme", "wrap first to acme")

        # Killing fix-api's pane leaves it exited; Down from acme skips it to docs.
        pid = int(self.home.tmux("display-message", "-p", "-t", self.fix.pane, "#{pane_pid}").out)
        os.kill(pid, signal.SIGKILL)
        until(lambda: self.home.tmux("display-message", "-p", "-t", self.fix.pane,
                                     "#{pane_dead}").out.strip() == "1", "fix-api pane died")
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "docs", "skip exited fix-api to docs")
        self.assertEqual(clients(self.home), {mine: "docs", theirs: "acme"})
        self.assertEqual((self.fix.typed(), self.docs.typed()), (fix_typed, docs_typed))
        self.assertEqual(pending_options(self.home), [])

    def test_single_open_seat_help_named_seat_and_handoff_races(self):
        with Home(tmux_log=True) as home:
            home.fake("claude", CLAUDE)
            open_seat(home, "acme", make_project(home, "alpha"))
            Seat(home, "beta", alive=False)
            client, tty = attach_client(self, home, "acme")
            before = len(home.calls("tmux"))
            for key in ("Down", "Up"):
                seen = sum(1 for c in home.calls("tmux") if "list-panes" in c)
                client.keys("C-b", key)
                until(lambda: sum(1 for c in home.calls("tmux") if "list-panes" in c) > seen,
                      f"handle Ctrl-b {key}")
            calls = home.calls("tmux")[before:]
            self.assertEqual([c for c in calls if "switch-client" in c], [])
            self.assertEqual([c for c in calls if any("@ak_switch_" in w for w in c)], [])
            self.assertEqual(clients(home), {tty: "acme"})

        # Seats named `-h`, with braces, or with leading space switch cleanly both ways.
        with Home() as home:
            home.fake("claude", CLAUDE)
            now = int(time.time())
            open_seat(home, "acme", make_project(home, "alpha"))
            Seat(home, "docs{draft}", record={"repo": None, "created": now - 2})
            Seat(home, "docs", record={"repo": None, "created": now - 1})
            spaced_id = home.tmux("display-message", "-p", "-t", "=docs:", "#{session_id}").out.strip()
            self.assertEqual(home.tmux("rename-session", "-t", spaced_id, " docs").code, 0)
            Seat(home, "-h", record={"repo": None, "created": now})
            term, tty = attach_client(self, home, "acme")
            cid = lambda: dict(l.split("\t") for l in home.tmux(
                "list-clients", "-F", "#{client_name}\t#{session_id}").out.splitlines()).get(tty)
            term.keys("C-b", "Down")
            until(lambda: clients(home).get(tty) == "docs{draft}", "switch to docs{draft}")
            term.keys("C-b", "Down")
            until(lambda: cid() == spaced_id, "switch to leading-space seat")
            term.keys("C-b", "Down")
            until(lambda: clients(home).get(tty) == "-h", "switch from leading-space seat to -h")
            term.keys("C-b", "Down")
            until(lambda: clients(home).get(tty) == "acme", "wrap from -h to acme")
            self.assertNotIn("Syntax error", home.tmux("show-messages").out)

        # A replacement client on the same terminal does not inherit a detached client's target.
        with Home() as home:
            home.fake("claude", CLAUDE)
            now = int(time.time())
            open_seat(home, "acme", make_project(home, "alpha"))
            Seat(home, "fix-api", record={"repo": None, "created": now})
            Seat(home, "docs", record={"repo": None, "created": now + 1})
            sids = dict(line.split("\t") for line in home.tmux(
                "list-sessions", "-F", "#{session_name}\t#{session_id}").out.splitlines())
            tool = home.bin / "tmux"
            wrapped = tool.with_name("tmux-original")
            tool.rename(wrapped)
            home.fake("tmux", (
                f"#!{sys.executable}\nimport os, subprocess, sys, time\nfrom pathlib import Path\n"
                f"root, argv = Path({str(home.root)!r}), [{str(wrapped)!r}, *sys.argv[1:]]\n"
                "wait = lambda n: [time.sleep(0.02) for _ in range(150) if not (root / n).exists()]\n"
                "if not any(a.startswith('@ak_switch_') for a in argv): os.execv(argv[0], argv)\n"
                f"if {sids['fix-api']!r} in argv:\n"
                "  (root / 'old-ready').touch(); wait('release-old')\n"
                "  rc = subprocess.call(argv); (root / 'old-done').touch(); sys.exit(rc)\n"
                f"if {sids['acme']!r} in argv:\n"
                "  rc = subprocess.call(argv); (root / 'new-staged').touch(); wait('release-new'); sys.exit(rc)\n"
                "os.execv(argv[0], argv)\n"
            ))
            attach = shlex.join([REAL_TMUX, "-L", SOCKET, "attach-session", "-t"])
            term = Terminal(home, "-c", f"{attach} '=acme:'; exec {attach} '=docs:'", program="/bin/sh")
            tty = home.tmux("display-message", "-p", "-t", term.pane, "#{pane_tty}", server=SERVER).out.strip()
            self.addCleanup(until, lambda: tty not in clients(home), f"detach {tty}")
            self.addCleanup(home.tmux, "kill-session", "-t", term.pane, server=SERVER)
            until(lambda: clients(home).get(tty) == "acme", "first client attached")
            term.keys("C-b", "Down")
            until((home.root / "old-ready").exists, "first handoff paused")
            self.assertEqual(home.tmux("detach-client", "-t", tty).code, 0)
            until(lambda: clients(home).get(tty) == "docs", "replacement client attached")
            term.keys("C-b", "Down")
            until((home.root / "new-staged").exists, "replacement target staged")
            (home.root / "release-old").touch()
            until((home.root / "old-done").exists, "old handoff finished")
            (home.root / "release-new").touch()
            until(lambda: clients(home).get(tty) == "acme", "replacement client wrapped to acme")
            until(lambda: not pending_options(home), "all staged options cleared")

        # Target closing, renaming (even with name reuse), or client detaching mid-handoff.
        for event in ("close", "detach", "rename"):
            with self.subTest(event=event), Home() as home:
                home.fake("claude", CLAUDE)
                now = int(time.time())
                open_seat(home, "acme", make_project(home, "alpha"))
                Seat(home, "fix-api", record={"repo": None, "created": now})
                if event == "rename":
                    Seat(home, "docs", record={"repo": None, "created": now + 1})
                tool = home.bin / "tmux"
                wrapped = tool.with_name("tmux-original")
                tool.rename(wrapped)
                ready, release, done_flag = (home.root / n for n in ("ready", "release", "done"))
                home.fake("tmux", (
                    f"#!/bin/sh\n{shlex.quote(str(wrapped))} \"$@\"\nrc=$?\n"
                    'for a in "$@"; do case "$a" in @ak_switch_*)\n'
                    f'  touch {shlex.quote(str(ready))}\n'
                    f'  i=0; while [ ! -f {shlex.quote(str(release))} ] && [ "$i" -lt 100 ]; do sleep 0.05; i=$((i+1)); done\n'
                    f'  touch {shlex.quote(str(done_flag))}; break ;; esac; done\nexit "$rc"\n'
                ))
                term, tty = attach_client(self, home, "acme")
                term.keys("C-b", "Down")
                until(ready.exists, "stage target option")
                if event == "close":
                    self.assertEqual(home.tmux("kill-session", "-t", "=fix-api:").code, 0)
                elif event == "rename":
                    self.assertEqual(home.tmux("rename-session", "-t", "=fix-api:", "api-review").code, 0)
                    self.assertEqual(home.tmux("rename-session", "-t", "=docs:", "fix-api").code, 0)
                else:
                    self.assertEqual(home.tmux("detach-client", "-t", tty).code, 0)
                    until(lambda: tty not in clients(home), "client detached")
                release.touch()
                until(done_flag.exists, "handoff resumed")
                until(lambda: not pending_options(home), "staged option cleared")
                if event == "close":
                    self.assertEqual(clients(home).get(tty), "acme")
                    self.assertNotIn("Can't find session: fix-api", home.tmux("show-messages").out)
                elif event == "rename":
                    until(lambda: clients(home).get(tty) == "api-review", "followed renamed seat")


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class TickInstallsArrowBindings(unittest.TestCase):
    def test_tick_replaces_default_prefix_arrows_on_running_server(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            Seat(home, "acme")
            self.assertIn("select-pane", home.tmux("list-keys", "-T", "prefix", "Up").out)
            tick = home.tick()
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            for key in ("Up", "Down"):
                listed = home.tmux("list-keys", "-T", "prefix", key)
                self.assertEqual(listed.code, 0, listed.err)
                self.assertIn("-r", listed.out)
                self.assertNotIn("select-pane", listed.out)


if __name__ == "__main__":
    unittest.main()

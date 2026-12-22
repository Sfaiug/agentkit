"""Ctrl-b Up and Ctrl-b Down switch only the pressing client across open seats in menu order.

In main-screen order (`acme`, `fix-api`, `docs` -- distinct from alphabetical and creation order),
Ctrl-b Down moves the pressing client to the next open seat, Ctrl-b Up moves to the previous one
wrapping at the ends, repeating the arrow steps again without a second prefix, seats closed or
exited since the order was written are skipped, other clients and seat panes stay untouched, a
single open seat keeps its client, seats named `switch` or `-h` still work, and a tick installs
the bindings and the order on an older server.
Black-box: runs `AK_BIN` from outside through tests/fixtures/akbin.py on Home's isolated tmux.
"""

import os
from pathlib import Path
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
    seats = home.tmux("list-sessions", "-F", "<#{s/^.//:session_id}>").out.split()
    until(lambda: all(seat in order(home) for seat in seats), "write the order")
    return term, tty


def order(home):
    return home.tmux("show-options", "-sqv", "@ak_order").out


def clients(home):
    listed = home.tmux("list-clients", "-F", "#{client_name}\t#{client_session}").out
    return dict(line.split("\t") for line in listed.splitlines() if "\t" in line)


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
        cls.fix = Seat(home, "fix-api", cwd=beta,
                       record={"repo": str(beta), "created": now - 200, "launched": now})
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
                self.assertNotIn("bin/ak", bound[0])        # a press waits for no process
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

        # Down from acme skips ghost-mid, moves only first.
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

        # A second press while the first still looks for its seat steps on, and is typed nowhere.
        first.keys("C-b", "Down", "C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "docs", "step first twice to docs")
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "acme", "wrap first to acme again")

        # Killing fix-api's pane leaves it exited; Down from acme skips it to docs.
        pid = int(self.home.tmux("display-message", "-p", "-t", self.fix.pane, "#{pane_pid}").out)
        os.kill(pid, signal.SIGKILL)
        until(lambda: self.home.tmux("display-message", "-p", "-t", self.fix.pane,
                                     "#{pane_dead}").out.strip() == "1", "fix-api pane died")
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "docs", "skip exited fix-api to docs")
        self.assertEqual(clients(self.home), {mine: "docs", theirs: "acme"})
        # So does closing it, before the order is written again.
        self.assertEqual(self.home.tmux("kill-session", "-t", "=fix-api:").code, 0)
        first.keys("C-b", "Up")
        until(lambda: clients(self.home).get(mine) == "acme", "skip closed fix-api to acme")
        self.assertEqual((self.fix.typed(), self.docs.typed()), (fix_typed, docs_typed))

    def test_a_single_open_seat_and_oddly_named_ones(self):
        with Home() as home:
            home.fake("claude", CLAUDE)
            open_seat(home, "acme", make_project(home, "alpha"))
            Seat(home, "beta", alive=False)
            client, tty = attach_client(self, home, "acme")
            home.tmux("set-option", "-g", "assume-paste-time", "0")     # six keys, faster than a hand
            # they are taken in turn, so F9 says where the arrow before it left the client
            home.tmux("bind-key", "-n", "F9", "set-option", "-sF", "@seen", "#{@seen}#{client_session} ")
            client.keys("C-b", "Down", "F9", "C-b", "Up", "F9")
            until(lambda: home.tmux("show-options", "-sqv", "@seen").out.split() == ["acme"] * 2,
                  "stay in the only open seat")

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
            self.assertRegex(order(home), "^<")


if __name__ == "__main__":
    unittest.main()

"""Ctrl-b Up and Ctrl-b Down switch only the pressing client across open seats in menu order.

In main-screen order (`acme`, `fix-api`, `docs` -- distinct from alphabetical and creation order),
Ctrl-b Down moves the pressing client to the next open seat, Ctrl-b Up moves to the previous one
wrapping at the ends, repeating the arrow after the switch steps again without a second prefix,
closed and exited seats in between are skipped, other clients and seat panes stay untouched, and
a single open seat sends no switch.  A tick also installs the bindings on an older server.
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
    """Attach a terminal client to `seat` on ak's server and return `(terminal, client_name)`."""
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
        # Closed ghost seat between acme and fix-api, and oldest projectless seat `docs` last.
        Seat(home, "ghost-mid", cwd=beta, alive=False,
             record={"repo": str(beta), "created": now - 250})
        cls.docs = Seat(home, "docs", record={"created": now - 900})

    def test_conf_binds_repeatable_prefix_up_and_down(self):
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

    def test_down_up_wrap_repeat_skip_closed_and_only_move_pressing_client(self):
        order = self.home.ak("orch", "list").out.splitlines()
        names = [line.split()[0] for line in order
                 if line.split()[:1] in (["acme"], ["fix-api"], ["docs"])]
        self.assertEqual(names, ["acme", "fix-api", "docs"], order)

        # Generous repeat window so host load never expires `bind-key -r` between steps.
        self.assertEqual(self.home.tmux("set-option", "-g", "repeat-time", "10000").code, 0)
        first, mine = attach_client(self, self.home, "acme")
        second, theirs = attach_client(self, self.home, "acme")
        fix_typed, docs_typed = self.fix.typed(), self.docs.typed()

        # Down from acme skips ghost-mid and switches only the pressing client to fix-api.
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "fix-api", "switch first to fix-api")
        self.assertEqual(clients(self.home), {mine: "fix-api", theirs: "acme"})

        # Up from fix-api steps to acme, and a bare Up repeat wraps around to docs.
        first.keys("C-b", "Up")
        until(lambda: clients(self.home).get(mine) == "acme", "step first back to acme")
        first.keys("Up")
        until(lambda: clients(self.home).get(mine) == "docs", "repeat Up wrap to docs")
        self.assertEqual(clients(self.home), {mine: "docs", theirs: "acme"})

        # Down from docs wraps back to acme.
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "acme", "wrap first to acme")

        # Killing fix-api's pane leaves it exited under remain-on-exit; Down from acme skips it.
        pid = int(self.home.tmux("display-message", "-p", "-t", self.fix.pane, "#{pane_pid}").out)
        os.kill(pid, signal.SIGKILL)
        until(lambda: self.home.tmux("display-message", "-p", "-t", self.fix.pane,
                                     "#{pane_dead}").out.strip() == "1", "fix-api pane died")
        first.keys("C-b", "Down")
        until(lambda: clients(self.home).get(mine) == "docs", "skip exited fix-api to docs")
        self.assertEqual(clients(self.home), {mine: "docs", theirs: "acme"})
        self.assertEqual((self.fix.typed(), self.docs.typed()), (fix_typed, docs_typed))
        leftover = [line for line in self.home.tmux("show-options", "-s").out.splitlines()
                    if "@ak_switch_" in line]
        self.assertEqual(leftover, [])

    def test_single_open_seat_sends_no_switch(self):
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


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class TickInstallsArrowBindings(unittest.TestCase):
    def test_tick_replaces_default_prefix_arrows_on_running_server(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            Seat(home, "acme")      # started on /dev/null with tmux's default select-pane arrows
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

"""Removing a past session (`p`, `x`, `Remove`) and opening a machine's page (`c`, Machines, Enter)
each wait through `menu.waited`: the page's title, the doing words beside the spinner (`removing
fix-api` / `reading this one's history`), and the header rule's rainbow gliding past `motion.WAIT`
with its characters unchanged.  Past-session removal keeps the keyboard (`back=False`), drops keys
sent meanwhile, and writes none of its process's own output over the screen; reading a machine's
history returns to Machines on Esc with no page opened.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: `AK_BIN` in a
true-colour terminal (tests/fixtures/akterm.py) with `AK_MOTION_CLOCK` held, each wait held on a
FIFO `.agentkit/runs/<id>/run.json` answered on release.  Judges the screen only at held moments
of the clock.
"""

from contextlib import closing
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_a_machine_s_page_shows_its_work_of_the_last_7_days import DAY, write_history
from test_key_past_sessions_by_day import KEYS as PAST_KEYS, opened as open_past
import test_key_reading_run_history_moves_the_rule as run_wait
from test_key_reading_run_history_moves_the_rule import OFFLINE, lines, settled

PAST_HEAD = "agentkit · past sessions"
MACHINES_HEAD = "agentkit · config · machines"
THIS_ONE = f"{MACHINES_HEAD} · this one"
MACHINE_READY = lambda s: "last 24 hours" in s and "last 7 days" in s and "esc back" in s
ON_MACHINES = lambda s: (bool(re.match(rf"^{re.escape(MACHINES_HEAD)} +\d\d:\d\d$", lines(s)[0]))
                         and "› this one" in s and "+ add a machine" in s)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RemovingAPastSessionOrReadingAMachineMovesTheRule(unittest.TestCase):
    at = run_wait.ReadingRunHistoryMovesTheRule.at
    let_go = run_wait.ReadingRunHistoryMovesTheRule.let_go
    wait_rule = run_wait.ReadingRunHistoryMovesTheRule.wait_rule

    def hold_run(self, home, run_id):
        """A FIFO at `.agentkit/runs/<run_id>/run.json` that blocks `record.read_state`."""
        run_dir = home.path / ".agentkit/runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        receipt = run_dir / "run.json"
        receipt.unlink(missing_ok=True)
        os.mkfifo(receipt)
        return receipt

    def assert_waiting(self, screen, head, doing, *, back):
        shown = lines(screen)
        self.assertRegex(shown[0], rf"^{re.escape(head)} +\d\d:\d\d$")
        self.assertTrue(any(re.search(rf"\S {re.escape(doing)}", line) for line in shown[2:]),
                        screen)
        if back:
            self.assertIn("esc back", screen)
        else:
            self.assertNotIn("esc back", screen)

    def assert_gliding(self, term, clock, head, doing, began, *, back, dropped):
        shown = term.screen()
        self.assert_waiting(shown, head, doing, back=back)
        still = term.screen(colours=True).rstrip("\n").split("\n")[1]
        chars = lines(shown)[1]
        self.assertEqual(chars, "─" * len(chars))
        # past motion.WAIT (0.15 s): two held moments show the rule's colours move, same chars
        self.at(clock, began + 0.5)
        first = self.wait_rule(term, still, "rule did not light past motion.WAIT")
        self.assertEqual(lines(term.screen())[1], chars)
        self.at(clock, began + 1.0)
        rule = self.wait_rule(term, first, "rule colours did not move at next moment")
        self.assertNotEqual(rule, still)
        self.assertEqual(lines(term.screen())[1], chars)
        for offset, key in zip((1.4, 1.8, 2.2), dropped):
            term.keys(key)
            self.at(clock, began + offset)
            rule = self.wait_rule(term, rule, f"wait did not keep moving after {key}")
            self.assert_waiting(term.screen(), head, doing, back=back)
        return rule

    def machine_home(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, ["fable"], extra="[machines.acme-linux]\n[machines.acme-empty]\n")
        now, here = time.time(), socket.gethostname()
        t, shard = now - DAY, "AK_SHARD=1/4 pytest"
        write_history(home, turns=[("h-1", "model-a", t - 300, t, here)],
                      checks=[(shard, here, 0, t, t + 300)])
        with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
            db.execute("CREATE TABLE runs (run_id TEXT, repo TEXT, final_state TEXT, session TEXT, "
                       "started_at REAL, finished_at REAL, slot_wait_seconds REAL)")
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)",
                       ("hold-machine", "acme", "pass", "acme-api", t - 3600, t, 0))
        return home

    def open_machines(self, home, clock=None):
        env = {"COLORTERM": "truecolor", **OFFLINE}
        if clock is not None:
            self.at(clock, 1000.0)
            env["AK_MOTION_CLOCK"] = str(clock)
        term = Terminal(home, "attach", "--overlay", size=(120, 40), env=env)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Machines")
        if clock is not None:
            self.at(clock, 1001.0)
        term.wait(lambda s: "agentkit · config " in s and "Machines" in s)
        term.keys(*(["Down"] * 5))
        term.wait("› Machines")
        term.keys("Enter")
        if clock is not None:
            term.wait("› this one")
            self.at(clock, 1002.0)
        term.wait(ON_MACHINES)
        return term

    def test_removing_a_past_session_moves_the_rule_and_drops_keys(self):
        unheld, plain, _ = open_past(self, COLORTERM="truecolor", **OFFLINE)
        self.addCleanup(unheld.tmux, "respawn-pane", "-k", "-t", plain.pane, "sleep 86400",
                        server=SERVER)
        plain.keys("x")
        plain.wait("› ✓ Keep")
        plain.keys("Down")
        plain.wait("› × Remove")
        plain.keys("Enter")
        expected = settled(plain.wait(lambda s: PAST_KEYS in s and "fix-api" not in s))

        home, term, _ = open_past(self, held=1000.0, COLORTERM="truecolor", **OFFLINE)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        clock = Path(home.env["AK_MOTION_CLOCK"])
        receipt = self.hold_run(home, "hold-remove")
        term.keys("x")
        term.wait("› ✓ Keep")
        term.keys("Down")
        term.wait("› × Remove")
        t = 1010.0
        self.at(clock, t)
        term.keys("Enter")
        # step past motion.LEAVES (0.2 s) in small increments so the wait starts with t near began
        deadline = time.monotonic() + 30
        while True:
            shown = term.screen()
            if lines(shown)[0].startswith(PAST_HEAD) and "removing fix-api" in shown:
                break
            self.assertLess(time.monotonic(), deadline,
                            f"removal did not show wait screen;\n{shown}")
            t += 0.05
            self.at(clock, t)
            time.sleep(0.05)
        self.assert_gliding(term, clock, PAST_HEAD, "removing fix-api", t, back=False,
                            dropped=("Escape", "x", "Enter"))
        self.let_go(receipt)
        term.wait(lambda s: PAST_KEYS in s and "fix-api" not in s)
        self.at(clock, t + 10.0)
        got = term.wait(lambda s: PAST_KEYS in s and "fix-api" not in s)
        self.assertNotIn("removed fix-api", got)
        self.assertEqual(settled(got), expected)

    def test_reading_a_machine_s_history_moves_the_rule_and_esc_goes_back(self):
        unheld = self.machine_home()
        plain = self.open_machines(unheld)
        plain.keys("Enter")
        expected = settled(plain.wait(lambda s: lines(s)[0].startswith(THIS_ONE)
                                      and MACHINE_READY(s)))

        home = self.machine_home()
        clock = home.root / "clock"
        term = self.open_machines(home, clock)
        receipt = self.hold_run(home, "hold-machine")
        self.at(clock, 1005.0)
        term.keys("Enter")
        term.wait(lambda s: lines(s)[0].startswith(THIS_ONE) and "reading this one's history" in s)
        self.assert_gliding(term, clock, THIS_ONE, "reading this one's history", 1005.0,
                            back=True, dropped=("Down", "Space"))
        self.let_go(receipt)
        term.wait(MACHINE_READY)
        self.at(clock, 1015.0)
        got = term.wait(lambda s: lines(s)[0].startswith(THIS_ONE) and MACHINE_READY(s))
        self.assertEqual(settled(got), expected)

        # Esc while held goes back to Machines and opens no page, even once the read finishes
        term.keys("Escape")
        term.wait(ON_MACHINES)
        receipt.unlink()
        os.mkfifo(receipt)
        self.at(clock, 1020.0)
        term.keys("Enter")
        term.wait(lambda s: lines(s)[0].startswith(THIS_ONE) and "reading this one's history" in s)
        still = term.screen(colours=True).rstrip("\n").split("\n")[1]
        self.at(clock, 1020.5)
        self.wait_rule(term, still, "rule did not light before Esc")
        term.keys("Escape")
        back = term.wait(ON_MACHINES)
        self.assertNotIn("last 7 days", back)
        self.assertNotIn("reading this one's history", back)
        self.let_go(receipt)
        term.keys("Down")
        after = term.wait(lambda s: "› acme-linux" in s and "last 7 days" not in s)
        self.assertRegex(lines(after)[0], rf"^{re.escape(MACHINES_HEAD)} +\d\d:\d\d$")


if __name__ == "__main__":
    unittest.main()

"""`Your runs` on `c` waits on the home's run history off the drawing thread: it shows its own
title in the header, `reading what your runs did` beside the spinner under it, and the header
rule's rainbow gliding past `motion.WAIT` with its characters unchanged.  It offers `esc back`,
other keys are let go, and once the read lands the page settles on what a home never held
settles on, with nothing those keys would have done.  `Settings` opens without reading it.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: `AK_BIN` in a
true-colour terminal (tests/fixtures/akterm.py) with `AK_MOTION_CLOCK` held, over an unfinished
run in history.db whose turn's `harness` receipt is a FIFO answered on release.  Judges the
screen only at held moments of the clock.  Fails against `/bin/false`.
"""

from contextlib import closing
import itertools
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import history, run
from test_key_restart_says_restarting import OFFLINE, lines
from test_key_your_runs_screen import your_runs_drawn

NOW = int(time.time())
DOING = "reading what your runs did"
SPINNER = "▖▘▝▗"                # motion.SPINNER: a glyph of it beside what a wait waits on
YOUR_RUNS = "agentkit · config · your runs, last 30 days"


def settled(screen):
    shown = lines(screen)
    return [re.sub(r" +\d\d:\d\d$", "", shown[0]), *shown[1:]]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ReadingRunHistoryMovesTheRule(unittest.TestCase):
    def at(self, clock, seconds):
        new = clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(clock)

    def home(self, held):
        """A home with 20 tasks of its team and one unfinished run whose turn's `harness` receipt
        only the run-history read opens; `held`, a FIFO nothing answers until `let_go`."""
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, ["opus", "astra"], orchestrator="opus", workers=["opus"],
                       reviewers=["astra"])
        turn = home.root / "turn"
        turn.mkdir()
        receipt = turn / "harness"
        os.mkfifo(receipt) if held else receipt.write_text("claude\n")
        team = {"orchestrator": "opus", "orchestrator_effort": "xhigh", "executor": "opus",
                "executor_effort": "xhigh", "reviewer": "astra"}
        history(home, [run(f"fix-{n}", n / 24, **team) for n in range(20)],
                [(f"fix-{n}", 1, "xhigh") for n in range(20)])
        with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
            db.execute("ALTER TABLE runs ADD counted_turns TEXT")
            db.execute("CREATE TABLE turn_usage (run_id TEXT, role TEXT, turn TEXT, account TEXT, "
                       "model TEXT, began REAL, at REAL, input INTEGER, cache_write INTEGER, "
                       "cache_read INTEGER, output INTEGER)")
            db.execute("INSERT INTO runs (run_id, kind, finished_at, counted_turns) "
                       "VALUES (?, ?, ?, ?)",
                       ("fix-api-open", "task", None, json.dumps([str(turn)])))
            db.execute("INSERT INTO turn_usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       ("fix-api-open", "executor", str(turn), "default", "opus",
                        NOW - 3600, NOW - 3600, 100, 0, 0, 0))
        return home, receipt

    def let_go(self, receipt):
        """Answer the held FIFO once its reader has it open, a plain file in its place after."""
        until = time.monotonic() + 30
        while True:
            try:
                fd = os.open(receipt, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError:           # no reader has it open yet
                self.assertLess(time.monotonic(), until, "nothing read the runs' history")
                time.sleep(0.05)
        try:
            tmp = receipt.with_suffix(".tmp")
            tmp.write_text("claude\n")
            os.replace(tmp, receipt)
            os.write(fd, b"claude\n")
        finally:
            os.close(fd)

    def config(self, home, clock=None):
        env = {"COLORTERM": "truecolor", **OFFLINE}
        if clock is not None:
            self.at(clock, 1001.0)
            env["AK_MOTION_CLOCK"] = str(clock)
        term = Terminal(home, size=(100, 30), env=env)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        return term

    def wait_rule(self, term, different_from, why, bound=30):
        deadline = time.monotonic() + bound
        while True:
            rule = term.screen(colours=True).rstrip("\n").split("\n")[1]
            if rule != different_from:
                return rule
            self.assertLess(time.monotonic(), deadline, f"{why}; screen:\n{term.screen(colours=True)!r}")
            time.sleep(0.05)

    def assert_waiting(self, screen, head, doing=DOING):
        shown = lines(screen)
        self.assertRegex(shown[0], rf"^{re.escape(head)} +\d\d:\d\d$")
        self.assertTrue(any(re.fullmatch(rf"  [{SPINNER}] {re.escape(doing)}", line)
                            for line in shown[2:]), screen)
        self.assertEqual("esc back" in screen, head == YOUR_RUNS, screen)

    def verify_page(self, page, head, ready, dropped):
        unheld, _ = self.home(held=False)
        plain = self.config(unheld)
        plain.open(page)
        expected = settled(plain.wait(lambda s: lines(s)[0].startswith(head) and ready(s)))
        home, receipt = self.home(held=True)
        clock = home.root / "clock"
        term = self.config(home, clock)
        term.open(page)
        shown = term.wait(lambda s: lines(s)[0].startswith(head) and DOING in s)
        self.assert_waiting(shown, head)
        still = term.screen(colours=True).rstrip("\n").split("\n")[1]
        chars = lines(shown)[1]
        self.assertEqual(chars, "─" * len(chars))
        # past motion.WAIT (0.15 s): two held moments show the rule's colours move, same chars
        self.at(clock, 1001.5)
        first = self.wait_rule(term, still, "rule did not light past motion.WAIT")
        self.assertEqual(lines(term.screen())[1], chars)
        self.at(clock, 1002.0)
        rule = self.wait_rule(term, first, "rule colours did not move at next moment")
        self.assertNotEqual(rule, still)
        self.assertEqual(lines(term.screen())[1], chars)
        # keys typed during the wait are let go; each later held moment still shows the wait
        for moment, key in zip((1002.4, 1002.8, 1003.2), dropped):
            term.keys(key)
            self.at(clock, moment)
            rule = self.wait_rule(term, rule, f"wait did not keep moving after {key}")
            self.assert_waiting(term.screen(), head)
        self.let_go(receipt)
        term.wait(ready)
        self.at(clock, 1010.0)
        got = term.wait(lambda s: lines(s)[0].startswith(head) and ready(s))
        self.assertEqual(settled(got), expected)
        return term

    def test_your_runs_waits_with_gliding_rule_and_drops_keys(self):
        term = self.verify_page("Your runs", YOUR_RUNS, your_runs_drawn, ("Space", "j"))
        # ↓ and Space, read after any key let through from the wait, unmark the builder, where such a
        # `j` would have them unmark the reviewer; the clock a second on at each look ends whatever
        # motion they start, whenever they are read
        term.keys("j", "Space")
        seconds = itertools.count(1011)
        shown = lines(term.wait(lambda s: self.at(term.home.root / "clock", next(seconds))
                                or any("□" in line for line in lines(s))))
        self.assertEqual([line.split()[:6] for line in shown if "□" in line],
                         [["›", "□", "Opus", "5.5", "xhigh", "20"]])

    def test_settings_opens_while_nothing_can_read_the_history(self):
        term = self.config(self.home(held=True)[0])
        term.open("Settings")
        self.assertIn("● tasks of 251 to 300 lines", term.wait("␣ choose"))


if __name__ == "__main__":
    unittest.main()

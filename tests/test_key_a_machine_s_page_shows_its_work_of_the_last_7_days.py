"""Every machine's page (`c`, Machines), the home's and each listed machine's, shows `last 7 days`
after `last 24 hours` (and before `make this the home`): builds and reviews counted once per turn
from `turn_usage`, and finished `AK_SHARD=` test pieces from `checks` excluding helper failures,
each with its median length, or `no builds or reviews` / `no test pieces`.  Read once as the page
opens; Enter and Space do nothing.
Black-box: AK_BIN under a terminal with history.db populated as ak writes it."""

import os, socket, sqlite3, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

DAY = 86400
ROW = "last 7 days"
TURN_COLS = ("turn", "model", "began", "at", "machine")
CHECK_COLS = ("command", "place", "exit", "started_at", "finished_at")


def write_history(home, turns=(), checks=(), *, turn_cols=TURN_COLS, check_cols=CHECK_COLS):
    """Write history.db atomically with `turns` and `checks` rows."""
    made = home.path / ".agentkit/history.db.new"
    made.unlink(missing_ok=True)
    conn = sqlite3.connect(made)
    try:
        for table, cols, rows in (("turn_usage", turn_cols, turns), ("checks", check_cols, checks)):
            conn.execute(f"CREATE TABLE {table} ({', '.join(cols)})")
            conn.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(cols))})",
                             [row[:len(cols)] for row in rows])
        conn.commit()
    finally:
        conn.close()
    os.replace(made, home.path / ".agentkit/history.db")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachinesPageShowsItsWorkOfTheLast7Days(unittest.TestCase):
    def setUp(self):
        self.home, self.now, self.here = Home(), time.time(), socket.gethostname()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        self.config = akconfig.write(
            self.home, ["fable"], extra="[machines.acme-linux]\n[machines.acme-empty]\n")

    def open_machines(self):
        self.term = Terminal(self.home, "attach", "--overlay", size=(120, 40), env={"NO_COLOR": "1"})
        for wait, keys in (("esc leave", ("c",)),
                           (lambda s: "agentkit · config " in s and "Machines" in s, ("Down",) * 5),
                           ("› Machines", ("Enter",))):
            self.term.wait(wait)
            self.term.keys(*keys)
        self.term.wait(lambda s: "config · machines" in s and "› this one" in s and "esc back" in s)

    def open_page(self, downs, title):
        if downs:
            self.term.keys(*(["Down"] * downs))
            self.term.wait(f"› {title}")
        self.term.keys("Enter")
        screen = self.term.wait(lambda s: f"config · machines · {title}" in s
                                and "last 24 hours" in s and "esc back" in s)
        return " ".join(screen.split())

    def test_home_listed_empty_filters_and_read_once(self):
        t, old, shard = self.now - DAY, self.now - 8 * DAY, "AK_SHARD=1/4 pytest"
        turns = [
            # Home: 3 turns (h-1 has 2 models -> counts once, length 300s; h-2 180s; h-3 no began)
            ("h-1", "model-a", t - 300, t - 10, self.here),
            ("h-1", "model-b", t - 200, t, self.here),
            ("h-2", "model-a", t - 180, t, self.here),
            ("h-3", "model-a", None, t, self.here),
            ("h-old", "model-a", old - 600, old, self.here),          # older than 7 days
            ("h-none", "model-a", t - 600, t, None),                  # no machine named
            # acme-linux: 1 turn with 2 models, length 69s
            ("m-1", "model-a", t - 69, t - 5, "acme-linux"),
            ("m-1", "model-b", t - 30, t, "acme-linux"),
            ("m-old", "model-a", old - 900, old, "acme-linux"),       # older than 7 days
        ]
        checks = [
            # Home: 3 finished pieces (exits 0, 1, 0), lengths 300, 420, 600 -> median 7 min
            (shard, self.here, 0, t, t + 300), (shard, self.here, 1, t, t + 420),
            (shard, self.here, 0, t, t + 600),
            (shard, self.here, 0, old, old + 900),                    # older than 7 days
            (shard, self.here, None, t, None),                        # not finished
            (shard, self.here, 252, t, t + 50),                       # helper.FULL
            (shard, self.here, 255, t, t + 50),                       # helper.LOST
            ("pytest", self.here, 0, t, t + 50),                      # not AK_SHARD=
            # acme-linux: 2 finished pieces, lengths 120, 240 -> median 3 min
            (shard, "acme-linux", 0, t, t + 120), (shard, "acme-linux", 1, t, t + 240),
            (shard, "acme-linux", None, t, None),                     # not finished
            (shard, "acme-linux", 252, t, t + 60),                    # helper.FULL
            (shard, "acme-linux", 0, old, old + 600),                 # older than 7 days
        ]
        write_history(self.home, turns, checks)
        self.open_machines()

        # Home's page: counts, medians, order, read once, and Enter/Space do nothing.
        before = self.config.read_bytes()
        flat = self.open_page(0, "this one")
        want_home = f"{ROW} 3 builds and reviews, typically 4 min · 3 test pieces, typically 7 min"
        self.assertIn(want_home, flat)
        self.assertLess(flat.index("last 24 hours"), flat.index(want_home))
        write_history(self.home, (), ())
        self.term.keys("Down", "Down", "Down", "Down")
        on_row = self.term.wait(f"› {ROW}")
        self.assertIn(want_home, " ".join(on_row.split()))
        keys = next(line for line in reversed(on_row.splitlines()) if line.strip())
        self.assertTrue("⏎" not in keys and "␣" not in keys, keys)
        self.term.keys("Enter", "Space", "Up")
        self.term.wait("› last 24 hours")
        self.assertEqual(self.config.read_bytes(), before)
        self.term.keys("Escape")
        self.term.wait(lambda s: "› this one" in s and ROW not in s)
        self.assertIn(f"{ROW} no builds or reviews · no test pieces", self.open_page(0, "this one"))
        self.term.keys("Escape")
        self.term.wait(lambda s: "› this one" in s and ROW not in s)
        write_history(self.home, turns, checks)

        # Listed machine with work, plus narrow wrap.
        flat = self.open_page(1, "acme-linux")
        want_linux = f"{ROW} 1 build or review, typically 69 s · 2 test pieces, typically 3 min"
        self.assertIn(want_linux, flat)
        self.assertLess(flat.index("last 24 hours"), flat.index(want_linux))
        self.term.resize(40, 30)
        narrow = self.term.wait(lambda s: "─" * 40 in s and ROW in s)
        self.assertTrue(all(len(line) <= 40 for line in narrow.splitlines()))
        self.term.resize(120, 40)
        self.term.wait(lambda s: "─" * 120 in s)
        self.term.keys("Escape")
        self.term.wait(lambda s: "› acme-linux" in s and ROW not in s)

        # Listed machine with nothing recorded, then missing `machine` column leaving turns empty.
        self.assertIn(f"{ROW} no builds or reviews · no test pieces", self.open_page(1, "acme-empty"))
        self.term.keys("Escape")
        self.term.wait(lambda s: "› acme-empty" in s and ROW not in s)
        write_history(self.home, turns, checks, turn_cols=TURN_COLS[:-1])
        self.term.keys("Up")
        self.term.wait("› acme-linux")
        self.assertIn(f"{ROW} no builds or reviews · 2 test pieces, typically 3 min",
                      self.open_page(0, "acme-linux"))
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual((self.term.exit_code(), self.home.calls("ssh")), (0, []))


if __name__ == "__main__":
    unittest.main()

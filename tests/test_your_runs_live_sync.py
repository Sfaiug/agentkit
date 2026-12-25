"""`config · your runs` follows the warm server (`menu._HubWake`): its word draws the page again
over config.toml as it then reads, the last read kept while it will not
read, a mark pressed on the page staying as pressed, every other following what was read, and
the highlight on its model, nothing written; a run moved, history written (its write-ahead log too)
or config.toml read again counts the history again off the drawing thread, keys read meanwhile,
drawn as it lands, a change during that count counted once more after it and nothing counted
where nothing changed, what runs did once the last count rested 19 times its processor time.
In-process, `terminal.read_key` a script of steps, the clock moved by the waits it is given."""

import itertools
import os
from pathlib import Path
import select
import socket
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, history, matrix, menu, own, terminal, warm  # noqa: E402

DOWN, SPACE, ESC = (terminal.Key(name) for name in ("down", "space", "esc"))


class YourRunsLiveSync(Sandbox):
    def setUp(self):
        super().setUp()
        config.save(self.cfg)
        self.ours, self.theirs = socket.socketpair()     # ours: the page's hub closes it
        self.ours.setblocking(False)
        self.addCleanup(self.theirs.close)
        self.frames, self.wakes, self.counts, self.rested, self.now = [], [], [], [], 1000.0
        self.counting, self.gate = threading.Event(), threading.Event()
        self.gate.set()

    def counted(self, _cfg, with_own=False):
        """A count of no team, held at `gate` but the first: its own list, told by identity."""
        self.counts.append([])
        if len(self.counts) > 1:
            self.counting.set()
            self.gate.wait(5)
        return None, None, {}, self.counts[-1], {}

    def opened(self, *steps):
        """The page read off `steps`, each what read_key answers, Esc after."""
        steps = iter([*steps, lambda: ESC])

        def read_key(timeout=None, wake=None):
            self.wakes.append(wake)
            if not timeout:
                return next(steps)()
            self.rested.append(timeout)
            self.now += timeout

        def frame(_title, body=(), *_a, **_kw):
            self.frames.append(list(body))
            return {}
        with patch.object(matrix, "counted", self.counted), \
                patch.object(warm, "subscribe", return_value=self.ours), \
                patch.object(terminal, "read_key", read_key), \
                patch.object(menu, "CLOCK", lambda: self.now), \
                patch.object(terminal, "frame", frame), \
                patch.object(terminal, "on_screen", return_value=[]), \
                patch.object(menu, "blink"), \
                patch.object(own, "by_role", Mock(wraps=own.by_role)) as self.by_role, \
                patch.dict(os.environ, {"COLUMNS": "100", "LINES": "24", "LANG": "C.UTF-8",
                                        "LC_ALL": "C.UTF-8"}):
            menu.your_runs_screen(self.cfg)

    def woken(self, then=lambda: None):
        """A step: `then` done, the server's word sent, the wait ended on it."""
        def step():
            then()
            self.theirs.send(b".")
        return step

    def landed(self):
        """A step: a count held let go, the wait ended on the recount's word once written."""
        self.gate.set()
        self.assertTrue(select.select([self.wakes[-1][1]], [], [], 5)[0], "no recount landed")

    def table(self, frame, heading):
        """The rows under `heading` on `frame` on one line, the highlighted one as `> row`."""
        at = next(n for n, line in enumerate(frame) if line.startswith(heading))
        return ", ".join("> " * row.startswith("\x1b[1m") + terminal.plain(row)
                         for row in frame[at + 1:frame.index("", at)])

    def test_a_selection_changed_elsewhere_redraws_at_once_over_the_marks_pressed_here(self):
        path = config.HOME / config.CONFIG_NAME
        before = path.read_text()
        config.save(self.cfg, {"orchestrator": "opus", "workers": ["fable", "opus", "astra"]})
        marked = path.read_text()
        path.write_text(before)
        # astra unmarked here as a builder; then config.toml will not read; then fable marked in it
        self.opened(lambda: DOWN, lambda: DOWN, lambda: SPACE,
                    self.woken(lambda: path.write_text("[")),
                    self.woken(lambda: path.write_text(marked)))
        self.assertEqual([(self.table(frame, "BUILDER"), self.table(frame, "REVIEWER"))
                          for frame in self.frames[-2:]], [
            ("■ Opus 5.5 xhigh 0, > □ 6 Astra xhigh 0", "■ Opus 5.5 xhigh 0, ■ 6 Astra xhigh 0"),
            ("■ Fable 5.1 xhigh 0, ■ Opus 5.5 xhigh 0, > □ 6 Astra xhigh 0",
             "■ Fable 5.1 xhigh 0, ■ Opus 5.5 xhigh 0, ■ 6 Astra xhigh 0")])
        self.assertEqual(path.read_text(), marked)
        self.assertIs(self.wakes[0][0], self.ours)

    def test_a_count_never_holds_the_keys_and_a_change_during_it_is_counted_after(self):
        target = self.root / "elsewhere" / "history.db"   # history.db a link: SQLite logs beside
        target.parent.mkdir()                              # the file it leads to
        history.path().symlink_to(target)
        wal = Path(f"{target}-wal")
        self.gate.clear()

        def held_down():
            self.assertTrue(self.counting.wait(5), "no recount began")
            return DOWN

        def saved():     # fable comes in over the builder highlighted
            config.save(config.load(), defaults={"orchestrator": "opus",
                                                 "workers": ["fable", "opus", "astra"]})
        self.opened(self.woken(lambda: wal.write_bytes(b"run")), held_down,
                    self.woken(config.runs_moved_path().touch), self.landed, self.landed,
                    self.woken(saved), self.landed, self.woken())
        # opening, the log's, the one owed by the move during it and config.toml's; none for
        # the last word, which draws config.toml's team as its own word and count did
        self.assertEqual(len(self.counts), 4)
        self.assertEqual([self.table(frame, "BUILDER") for frame in self.frames[-3:]],
                         ["■ Fable 5.1 xhigh 0, > ■ Opus 5.5 xhigh 0, ■ 6 Astra xhigh 0"] * 3)
        self.assertIs(self.by_role.call_args.args[0], self.counts[-1])
        # the key read while the count was held moved the highlight onto the first builder
        self.assertEqual(self.table(self.frames[2], "BUILDER"),
                         "> ■ Opus 5.5 xhigh 0, ■ 6 Astra xhigh 0")

    def test_what_runs_did_waits_out_the_last_count_s_rest_and_a_config_read_again_does_not(self):
        def moved():
            with Path(f"{history.path()}-wal").open("ab") as log:
                log.write(b"run")

        def saved():
            moved()
            config.save(config.load(), defaults={"orchestrator": "opus", "workers": ["fable"]})
        with patch.object(menu.time, "thread_time", itertools.count(0, 2).__next__):    # 2 s a count
            self.opened(self.woken(moved), self.landed, self.woken(moved), self.landed,
                        self.woken(saved), self.landed)
        self.assertEqual((self.rested, len(self.counts)), ([38], 4))


if __name__ == "__main__":
    unittest.main()

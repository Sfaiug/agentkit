"""The warm server's reader (`agentkit/warm.py`): the seats read as the main screen reads them
(`menu.rows`), each seat's row kept between reads, again within POLL of news -- a file moved
(`live_sync.ChangeTracker`, every file's stamp each FULL_EVERY) or a feature switch landed -- and
at least each LIST_EVERY, no sooner than its CPU share allows but for a popup's nudge; each read
framed onto the server's pipe.  Nothing forks: the reader runs here on a fake clock and fake CPU
times until its server or its pipe is gone."""

import os
import pickle
import selectors
import sys
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, live_sync, menu, warm

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


class Clock:
    """`time` as the reader sees it: its own sleeps move it, and a read's CPU is `cpu`."""

    def __init__(self):
        self.now, self.cpu = 0.0, 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now = round(self.now + seconds, 6)    # a hundred POLLs make LIST_EVERY, not less
        assert self.now < 60, "the reader outlived its server"

    def times(self):
        return (self.cpu, 0.0, 0.0, 0.0, 0.0)


class Reader(unittest.TestCase):
    def reader(self, news=lambda now, full: False, cost=0.0, fails=(), end=12.0, server=None,
               broken=False, slow={}, nudged=()):
        """`_read` until its server goes at `end`, each read costing `cost` of CPU and those at
        `fails` raising, the tracker's polls answering `news`, those begun at a time `slow` holds
        ending at its value, a popup nudging it at each time `nudged` holds: when it read, with
        what `kept`, when it polled every file, the frames it wrote and when it left."""
        clock, got = Clock(), SimpleNamespace(reads=[], kept=[], full=[], frames=[])
        nudge, nudging = os.pipe()
        for fd in (nudge, nudging):
            os.set_blocking(fd, False)             # as `serve` makes them
            self.addCleanup(os.close, fd)

        class Waits:            # its wait on the nudge, on the clock
            __enter__, __exit__, register = lambda self: self, lambda *_: None, lambda *_: None

            def select(self, timeout):
                clock.sleep(timeout)
                if clock.now in nudged:
                    os.write(nudging, b"!")

        def poll(full=False):
            got.full += [clock.now] if full else []
            clock.now = slow.get(clock.now, clock.now)
            return {"all": True} if news(clock.now, full) else None

        def rows(_cfg, kept):
            got.reads.append(clock.now)
            got.kept.append(kept)
            clock.cpu += cost
            if clock.now in fails:
                raise OSError("busy")
            kept[clock.now] = "row"
            return READ[0], [], READ[1]

        reads, written = os.pipe()
        if broken:
            os.close(reads)                        # the server's end
        with patch.object(warm, "time", clock), patch.object(warm.os, "times", clock.times), \
                patch.object(warm.os, "getppid", lambda: 4242 if clock.now < end else 1), \
                patch.object(warm.os, "nice"), patch.object(config, "load", return_value={}), \
                patch.object(live_sync, "ChangeTracker", lambda: SimpleNamespace(poll=poll)), \
                patch.object(menu, "rows", rows), patch.dict(menu._SWITCHES, clear=True), \
                patch.object(warm.os, "_exit", side_effect=SystemExit) as leave, \
                patch.object(selectors, "DefaultSelector", Waits):
            with self.assertRaises(SystemExit):
                warm._read(written, server, nudge=nudge if nudged else None)
        os.close(written)
        leave.assert_called_once_with(0)
        got.left, heard = clock.now, b""
        if not broken:
            with open(reads, "rb") as pipe:
                heard = pipe.read()
        while heard:
            size = int.from_bytes(heard[:4], "big")
            got.frames.append(pickle.loads(heard[4:4 + size]))
            heard = heard[4 + size:]
        return got

    def test_with_no_news_it_reads_each_list_every_into_the_rows_it_kept(self):
        got = self.reader()
        self.assertEqual(got.reads, [0.0, 5.0, 10.0])
        self.assertTrue(all(kept is got.kept[0] for kept in got.kept))
        self.assertEqual(got.kept[0], {0.0: "row", 5.0: "row", 10.0: "row"})
        self.assertEqual(got.frames, [READ] * 3)
        self.assertEqual(got.frames[0][1][0][1][0].run, "acme-run")   # a task's run comes too
        self.assertEqual(got.left, 12.0)                               # with its server

    def test_a_moved_file_is_read_within_a_poll_and_every_file_is_stat_ed_each_second(self):
        got = self.reader(news=lambda now, full: now == 2.05 or full and now == 3.0, end=4.0)
        self.assertEqual(got.reads, [0.0, 2.05, 3.0])
        self.assertEqual(got.full, [1.0, 2.0, 3.0])

    def test_a_feature_switch_landing_is_read_within_a_poll(self):
        def news(now, _full):
            if now == 1.5:
                menu._SWITCHES["acme"] = {"rows": [], "error": "", "asked": None, "going": False}
            return False
        self.assertEqual(self.reader(news=news, end=4.0).reads, [0.0, 1.5])

    def test_news_in_a_read_s_cooldown_is_read_once_its_share_allows(self):
        got = self.reader(news=lambda now, _full: now == 0.5, cost=2 * warm.DUTY, end=4.0)
        self.assertEqual(got.reads, [0.0, 2.0])    # two seconds of its share, the news kept

    def test_a_nudge_reads_at_once_past_its_share_s_wait(self):
        got = self.reader(news=lambda now, _full: now == 0.5, cost=2 * warm.DUTY, nudged={1.5},
                          end=4.0)
        # not at 2.0, as its share has it, and every file polled with it
        self.assertEqual((got.reads, got.full), ([0.0, 1.5], [1.0, 1.5, 2.5, 3.5]))

    def test_a_read_of_news_that_fails_is_tried_again_once_its_share_allows(self):
        got = self.reader(news=lambda now, _full: now == 2.0, cost=2 * warm.DUTY, fails={2.0},
                          end=6.0)
        self.assertEqual(got.reads, [0.0, 2.0, 4.0])    # not left to the refresh at 5
        self.assertEqual(got.frames, [READ] * 2)

    def test_what_a_slow_poll_took_counts_toward_its_share_and_the_refresh(self):
        self.assertEqual(self.reader(slow={0.0: 5.2}, end=8.0).reads, [5.2])
        self.assertEqual(self.reader(news=lambda now, _full: now == 1.03, slow={1.0: 1.03},
                                     cost=1.02 * warm.DUTY, end=3.0).reads, [0.0, 1.03])
        self.assertEqual(self.reader(slow={4.95: 5.02}, end=6.0).reads, [0.0, 5.02])

    def test_a_reader_whose_server_went_before_it_looked_reads_nothing(self):
        got = self.reader(end=0.0, server=4242)    # its parent already init, as an orphan's is
        self.assertEqual(got.reads, [])

    def test_a_reader_whose_pipe_is_gone_leaves_at_its_first_frame(self):
        got = self.reader(broken=True)
        self.assertEqual((got.reads, got.left, got.frames), ([0.0], 0.0, []))


if __name__ == "__main__":
    unittest.main()

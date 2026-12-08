"""A warm popup's first frame is the reader's last read (`agentkit/warm.py`).

A menu the server forks draws the reader's last read (tests/test_warm_incremental_reader.py) at
once and reads again behind it, in a HOME of its own.
"""

import pickle
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import ANY, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import menu, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


class Primed(Sandbox):
    def test_a_forked_menu_draws_the_last_read_first_and_reads_again_behind_it(self):
        reads = []
        read = lambda _live, look=False, **_kw: reads.append(
            (look, threading.current_thread() is threading.main_thread()))
        with patch.object(warm, "_PRIMED", pickle.loads(pickle.dumps(READ))), \
                patch.object(menu, "STIR", 0.01), patch.object(menu.Live, "read", read):
            live, shown = menu.Live(self.cfg), []
            live.watch(shown)
            self.assertEqual(shown, READ)
            deadline = time.monotonic() + 30
            while not reads:
                self.assertLess(time.monotonic(), deadline, "never read again")
                time.sleep(0.01)
            live.close()
            live.watcher.join(30)
        self.assertEqual(reads[0], (True, False))   # looked at too, off the thread that draws
        again = menu.Live(self.cfg)
        self.addCleanup(again.close)
        again.watcher = object()                    # no thread: its read is this test's
        with patch.object(menu.Live, "read") as read_now:
            again.watch([])                         # the next menu's read is its own, at once
        read_now.assert_called_once_with(look=True, began=ANY)


if __name__ == "__main__":
    unittest.main()

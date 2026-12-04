"""A menu ak answers itself reads `needs you` only once a tick begun after it was first read has ended.

Black-box, a tick run as `test_key_codexs_rate_limit_chooser_is_put_away.py` runs one: a seat
whose screen is Claude's limit menu, in a pane no key changes, first read an hour ago (its
record's `began` set back).  With no tick ended since, or one that began a second before that
reading, it reads `working`; with one that began a second after it, `needs you`; a question no
rule answers reads `needs you` whichever ended.  And the tick whose end makes the menu the
owner's tells it: after one tick, its key sent, the seat's record and title say `needs you`.
"""

import json
from pathlib import Path
import socket
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
FINE = {"mem_total_mb": 16000, "cpus": 8, "load": 0.1, "free_mb": 12000}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersWaitsOutALateTick(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def record(self, name):
        return json.loads((self.home.path / ".agentkit/state" / f"seat-{name}.json").read_text())

    def word(self, name):
        why = self.home.ak("orch", "why", name)
        self.assertEqual(why.code, 0, why.err)
        return why.out.splitlines()[0].split(None, 1)[1]

    def menu(self):
        """Seat acme at that menu, and when it was first read: an hour before its first look."""
        seat = Seat(self.home, "acme", screen="claude-limit-menu-pane.txt")
        self.assertEqual(self.word("acme"), "working")
        record = self.record("acme")
        record["began"] = record["since"] = record["began"] - 3600
        self.home.write(".agentkit/state/seat-acme.json", record)
        return seat, record["began"]

    def test_it_reads_needs_you_only_once_a_tick_begun_after_its_first_reading_has_ended(self):
        _, began = self.menu()
        Seat(self.home, "beta", screen="claude-question-pane.txt")
        for started, word in ((None, "working"), (began - 1, "working"), (began + 1, "needs you")):
            with self.subTest(tick_began=started and started - began):
                if started:
                    self.home.write(".agentkit/state/watch.json", {"tick": {
                        "started_at": started, "ended_at": started + 1,
                        "slowest": {"pass": "seat health", "seconds": 0}}})
                self.assertEqual((self.word("acme"), self.word("beta")), (word, "needs you"))
                self.assertEqual(self.record("acme")["began"], began)

    def test_the_tick_whose_end_makes_the_menu_the_owners_tells_it(self):
        if not boxable():
            self.skipTest("no bwrap able to box a tick here")
        home = self.home
        with socket.socket() as probe:     # a port nobody listens on: the tick reaches no board
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["default"]}})
        fakeadapter.install(home, claude="pass")
        seat, _ = self.menu()
        self.assertEqual(self.word("acme"), "working")
        done = home.ak("watch", boxed=True, env={"AK_HOST_READINGS": json.dumps(FINE)})
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(seat.typed(), "\x1b")
        title = home.tmux("show-options", "-qv", "-t", "=acme:", "set-titles-string")
        self.assertEqual((self.record("acme")["word"], title.out.strip()),
                         ("needs you", "acme · needs you"))


if __name__ == "__main__":
    unittest.main()

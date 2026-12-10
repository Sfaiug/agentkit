"""The main screen draws the warm server's read the moment the server makes one (`menu._HubWake`,
`Live.connect_hub`, `Live.apply_hub`), and its own read, stamped when it began as the server's are,
never over a newer one but on a reloaded config.  No server: `warm.subscribe` hands a socket pair's
end, `warm.latest_stamped` the test's frame; the menu's monotonic clock is the test's."""

import io
import os
from pathlib import Path
import socket
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, orch, warm
from fixtures.sandbox import Sandbox

OWN = [[], [[], []]]                                  # the menu's own read
FIRST = [[{"name": "acme-docs"}], [[], []]]           # a read in hand at the first frame
NEWER = [[{"name": "fix-api"}], [[], []]]             # the server's since


class Pair:
    def pair(self):
        """A subscriber as `warm.subscribe` hands one, and the server's end."""
        ours, theirs = socket.socketpair()
        ours.setblocking(False)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        return ours, theirs


class HubWake(Pair, unittest.TestCase):
    def test_every_word_is_heard_and_the_end_or_an_error_lets_it_go_never_spun_on(self):
        ours, theirs = self.pair()
        with patch.object(warm, "subscribe", return_value=ours) as subscribe, \
                menu._HubWake() as hub:
            theirs.sendall(b"." * 10000)              # more than one recv takes
            self.assertEqual((hub.drain(), hub.drain(), hub.fd), (True, False, ours))
            theirs.send(b".")
            theirs.close()                            # the server left, or let it go
            self.assertEqual((hub.drain(), hub.fd, ours.fileno()), (True, None, -1))
        subscribe.assert_called_once_with(menu.CODE, wait=menu._hub_wait())
        failing = MagicMock(**{"recv.side_effect": ConnectionResetError})
        with patch.object(warm, "subscribe", return_value=failing), \
                patch.object(menu.select, "select"), menu._HubWake() as hub:
            self.assertEqual((hub.drain(), hub.fd, failing.recv.call_count), (False, None, 1))
        failing.close.assert_called_once()

    def test_with_lets_go_and_a_socket_no_wait_could_select_on_is_never_kept(self):
        ours, _ = self.pair()
        with patch.object(warm, "subscribe", return_value=ours), menu._HubWake() as hub:
            self.assertIs(hub.fd, ours)
        self.assertEqual((hub.fd, ours.fileno()), (None, -1))
        # open but past FD_SETSIZE, or gone, where closing it again fails too: let go either way
        for gone, refusal in ((False, ValueError("fd out of range")), (True, menu.select.select)):
            ours, _ = self.pair()
            if gone:
                os.close(ours.fileno())
            with patch.object(warm, "subscribe", return_value=ours), \
                    patch.object(menu.select, "select", side_effect=refusal):
                self.assertFalse(hub.connect())
            self.assertEqual((hub.fd, ours.fileno()), (None, -1))


class LiveHub(Pair, Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(menu._HANDED, clear=True))
        self.clock = SimpleNamespace(now=100.0, monotonic=lambda: self.clock.now)
        self.during, self.frame, self.peers = None, None, []
        for target, name, fake in ((menu, "time", self.clock), (menu, "rows", self.rows),
                                   (warm, "subscribe", self.subscribe),
                                   (warm, "latest_stamped", lambda *_a, **_kw: self.frame)):
            self.stack.enter_context(patch.object(target, name, fake))
        self.stack.enter_context(patch.object(menu.Live, "look", return_value=False))

    def subscribe(self, *_args, **_kw):
        self.peers.append(self.pair())
        return self.peers[-1][0]

    def rows(self, _cfg, _kept=None):
        """The menu's own read: two seconds of its clock, `during()` halfway."""
        self.clock.now += 1
        if self.during:
            self.during()
        self.clock.now += 1
        return OWN[0], [], OWN[1]

    def live(self, primed=None, handed=None, latest=None):
        """A menu up on its first read, `primed`, `handed`, `latest` or its own; no watcher."""
        live, shown = menu.Live(self.cfg), [[], None]
        self.addCleanup(live.close)
        live.watcher = object()
        with patch.object(warm, "primed", return_value=primed), \
                patch.object(warm, "handed", return_value=handed), \
                patch.object(warm, "_last", return_value=latest and (latest, None)):
            live.watch(shown)
        return live, shown

    def test_subscribing_draws_a_read_the_server_made_before_it_but_after_its_own(self):
        for source, caught in (("primed", True), ("latest", True), ("handed", False)):
            with self.subTest(source):
                live, shown = self.live(**{source: FIRST})
                self.frame = (NEWER, live.fresh_at - 1)    # begun before the frame it handed
                live.connect_hub()
                self.assertEqual((shown, live.drain()), (NEWER, True) if caught else (FIRST, False))
                self.frame = (FIRST, live.fresh_at - 1)    # its stamp known since
                self.assertFalse(live.apply_hub(catch_up=True))

    def test_a_popup_gone_cold_never_subscribes(self):
        with patch.dict(os.environ, {warm.COLD: "1"}):
            live, _ = self.live()                          # `latest` takes the mark ...
            self.assertNotIn(warm.COLD, os.environ)
            live.connect_hub()                             # ... and the menu still knows
        self.assertEqual((self.peers, live.wake_fds()), ([], live.reader))

    def test_a_word_draws_the_servers_newer_read_its_switch_rows_handed_on(self):
        live, shown = self.live()
        live.connect_hub()
        ours, theirs = self.peers[0]
        self.assertEqual(live.wake_fds(), (live.reader, ours))
        theirs.send(b".")
        switches = [{"key": "dark-mode", "on": True}]
        self.frame = ([[], [[{"checkout": "/acme", "switches": switches}], []]], 101)
        self.assertTrue(live.drain_hub() and live.apply_hub())
        self.assertEqual((shown, live.fresh_at, menu._HANDED), (*self.frame, {"/acme": switches}))

    def test_none_older_nor_while_away_is_drawn(self):
        live, shown = self.live(primed=FIRST)
        live.read()                                        # its own: the stamp is known since
        for read_at in (live.fresh_at, live.fresh_at - 1):
            self.frame = (NEWER, read_at)
            self.assertFalse(live.apply_hub() or live.apply_hub(catch_up=True))
        live.away()
        self.frame = (NEWER, live.fresh_at + 1)
        self.assertFalse(live.apply_hub())
        self.assertEqual(shown, OWN)

    def test_a_warm_read_begun_during_a_slower_own_one_is_drawn_and_never_under_it(self):
        """Drawn once that one lands or as it reads, that one then not but on a reloaded config."""
        for case, drawn in (("after", NEWER), ("during", NEWER), ("reloaded", OWN)):
            with self.subTest(case):
                live, shown = self.live()
                live.cfg = dict(live.cfg) if case == "reloaded" else live.cfg

                def during():
                    self.frame = (NEWER, self.clock.now)
                    self.assertTrue(case == "after" or live.apply_hub())

                self.during = during
                live.read()
                self.assertEqual((shown, live.apply_hub()), (drawn, case == "after"))
                self.assertEqual(live.fresh_at, self.frame[1])

    def test_away_and_closed_it_lets_the_hub_go(self):
        live, _ = self.live()
        live.connect_hub()
        live.away()
        self.assertEqual((live.hub.fd, self.peers[0][0].fileno(), live.wake_fds()),
                         (None, -1, live.reader))
        live.back()
        live.connect_hub()                                 # back, it subscribes again
        live.close()
        live.back()
        live.connect_hub()                                 # closed, it subscribes no more
        self.assertEqual((len(self.peers), live.hub.fd, self.peers[1][0].fileno()), (2, None, -1))

    def test_the_menus_wait_wakes_on_a_word_and_draws_the_read_at_once_looking_at_nothing(self):
        waits = []

        def moving(_clock, wake=None, **_kw):
            waits.append(wake)
            if len(waits) > 1:
                return ""
            self.peers[0][1].send(b".")                   # the server read again
            self.frame = (NEWER, self.clock.now)

        with patch.object(menu.Live, "watch", lambda live, last: setattr(live, "last", last)), \
                patch.object(menu.Live, "ask", autospec=True) as ask, \
                patch.object(menu, "draw", return_value=(0, 1)) as draw, \
                patch.object(menu.Live, "probe", return_value=False), \
                patch.object(menu, "moving", side_effect=moving), \
                patch.object(menu, "update_first"), \
                patch.object(orch, "job_notices", return_value=[]), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg), 0)
        self.assertIs(waits[0][1], self.peers[0][0])     # beside the probe pipe
        self.assertEqual([call.args[1] for call in draw.call_args_list], [[], NEWER[0]])
        self.assertNotIn(True, [call.kwargs.get("look") for call in ask.call_args_list])


if __name__ == "__main__":
    unittest.main()

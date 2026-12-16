"""The pages over the ak screen follow the warm server (`menu._HubWake`): `p` reads its seats again
on its word, the others, a new session's models among them, draw again on it; an effort saved on
`c` redraws the seat's bar."""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import select
import socket
import sys
import time
import types
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, handback, menu, orch, terminal, warm  # noqa: E402

OPENED = 100.0                     # when `p` opens, on the test's monotonic clock
ALPHA, BETA, GAMMA, DELTA = ({"name": name, "repo": "/x/acme", "path": "/", "closed": 900 - n}
                             for n, name in enumerate(("alpha", "beta", "gamma", "delta")))


def pair(case):
    ours, theirs = socket.socketpair()
    ours.setblocking(False)
    case.addCleanup(ours.close)
    case.addCleanup(theirs.close)
    return ours, theirs


class MatrixKey(unittest.TestCase):
    ROW = ("row", "fix-api")

    def key(self, **kw):
        with patch.object(terminal, "frame", return_value={}), \
                patch.object(terminal, "height", return_value=24):
            return menu.matrix_key("acme", ["  fix-api"], {0: (self.ROW, [])}, [self.ROW],
                                   self.ROW, 0, "", "esc back", **kw)

    def test_its_wait_ends_on_the_hubs_word_and_without_one_reads_as_before(self):
        keys, typed = os.pipe()
        self.addCleanup(os.close, keys)
        self.addCleanup(os.close, typed)
        ours, theirs = pair(self)
        theirs.send(b".")
        polls, real = [], select.select

        def poll(read, write, error, timeout=None):     # never waits: a wake unwatched fails
            polls.append((list(read), real(read, write, error, 0)[0]))
            return polls[-1][1], [], []
        with open(keys, "rb", buffering=0, closefd=False) as stdin, \
                patch.object(sys, "stdin", stdin), patch.object(select, "select", poll):
            self.assertEqual(self.key(timeout=60, wake=ours), (None, self.ROW, None, 0))
        self.assertEqual(polls, [([keys, ours], [ours])])
        clock = types.SimpleNamespace(wait=lambda: 0.5)   # one moving
        with patch.object(terminal, "read_key", return_value=None) as read_key, \
                patch.object(menu, "moving", return_value=None) as moving:
            for wake in (None, ours):        # none: asked as before `wake`, so old fakes fit
                self.key(timeout=menu.STIR, wake=wake)
                self.key(clock=clock, wake=wake)
        self.assertEqual(read_key.call_args_list, [call(menu.STIR), call(menu.STIR, ours)])
        self.assertEqual(moving.call_args_list, [call(clock, timeout=menu.TICK, going=None), call(
            clock, wake=ours, timeout=menu.TICK, going=None)])

    def test_a_tick_is_a_wait_that_ran_out_and_nothing_else(self):
        now, clock = [0.0], types.SimpleNamespace(monotonic=lambda: now[0])

        def read_key(timeout, *_wake):          # waits `spent` seconds, then ends as `end` says
            now[0] += spent
            return end()
        moves = types.SimpleNamespace(wait=lambda: 0.05, clear=Mock(), settle=Mock(), forget=Mock())
        with patch.object(menu, "time", clock), patch.object(terminal, "read_key", read_key), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "whole_in", return_value=menu.TICK), \
                patch.object(terminal, "_ASKED", False), patch.object(terminal, "_STALE", False):
            for moving in (None, moves):    # still, and one moving: read in `moving`, as on `p`
                for spent, end, act in (    # a resize, then a wait run out, a word, the pointer
                        (menu.STIR, lambda: vars(terminal).update(_ASKED=True, _STALE=True), None),
                        (menu.STIR, lambda: None, "tick"), (0.5, lambda: None, None),
                        (menu.STIR, lambda: terminal.Key("point", col=1, row=3), None)):
                    terminal._STALE = False                       # drawn: `frame` is the test's
                    self.assertEqual(self.key(timeout=menu.STIR, ticks=True, clock=moving)[0], act)
            self.assertIsNone(self.key(timeout=menu.STIR)[0])    # not asked: drawn again, as ever


class Past(unittest.TestCase):
    """`p` read with the keys, `matrix_key` a script of steps returning the acts read."""

    def setUp(self):
        self.now, self.frame, self.listed, self.waits = OPENED, None, [], []
        self.ours, self.theirs = pair(self)
        clock = types.SimpleNamespace(**vars(time))
        clock.monotonic = lambda: self.now
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target, name, value in (
                (warm, "subscribe", lambda *_a, **_kw: self.ours),
                (warm, "latest_stamped", Mock(side_effect=lambda *_a, **_kw: self.frame)),
                (orch, "listing", Mock(side_effect=self.listing)), (menu, "time", clock),
                (menu, "matrix_key", self.matrix_key), (menu, "remove_seat", Mock()),
                (menu, "past_said", Mock(return_value=("", ""))),
                (menu, "past_body", Mock(wraps=menu.past_body)),
                (menu, "seat_progress", lambda *_a, **_kw: (0, 0)),
                (orch, "listed", lambda *_a, **_kw: {}),
                (orch, "checkout_of", lambda repo, **_kw: Path(repo))):
            stack.enter_context(patch.object(target, name, value))
        for name, value in (("taken", True), ("away", False), ("unseen", False),
                            ("utf8", True), ("width", 100), ("height", 24)):
            stack.enter_context(patch.object(terminal, name, return_value=value))

    def listing(self):                  # it takes two seconds
        self.now += 2
        if isinstance(self.listed, Exception):
            raise self.listed
        return self.listed

    def matrix_key(self, _title, _body, _places, rows, here, top, *_a, timeout=None, wake=None,
                   ticks=False, **_kw):
        self.assertTrue(ticks)
        self.waits.append(([name for _, name in rows], timeout, wake))
        return next(self.steps)(), here, None, top

    def opened(self, found, *steps):
        self.steps = iter([*steps, lambda: "back"])
        menu.show_past({}, found, keyboard=Mock())
        return [names for names, _, _ in self.waits]

    def read(self, found, read_at, then=lambda: None):
        """The server's word of a read begun at `read_at`: the wait ends on it."""
        def step():
            then()
            self.frame = [found, []], read_at
            self.theirs.send(b".")
        return step

    def test_the_servers_newer_read_shows_a_seat_closed_elsewhere_and_drops_one_removed(self):
        drawn = self.opened([ALPHA, BETA], self.read([dict(BETA, restart="starts fresh"), GAMMA],
                                                     OPENED + 1))
        self.assertEqual(drawn, [["alpha", "beta"], ["beta", "gamma"]])
        self.assertEqual([call.args[0]["name"] for call in menu.past_said.call_args_list],
                         ["alpha", "beta", "beta", "gamma"])       # a seat read changed, again
        self.assertEqual(list(menu.past_body.call_args.args[3]), ["beta", "gamma"])  # alpha gone
        self.assertEqual({wait[1:] for wait in self.waits}, {(None, self.ours)})  # the word alone
        orch.listing.assert_not_called()

    def test_a_read_begun_before_the_one_drawn_ended_is_passed_over_for_the_listing(self):
        self.listed = [ALPHA, DELTA]
        fails = lambda: setattr(self, "listed", OSError("tmux gone"))    # the seats stay
        drawn = self.opened([ALPHA, BETA], self.read([GAMMA], OPENED),   # then the listing's
                            self.read([GAMMA], OPENED + 1, fails))
        self.assertEqual(drawn, [["alpha", "beta"], ["alpha", "delta"], ["alpha", "delta"]])
        self.assertEqual(orch.listing.call_count, 2)

    def test_a_read_begun_before_a_removal_here_ended_never_brings_the_seat_back(self):
        def removing(work, *_a, **_kw):    # the removal takes five seconds
            work()
            self.now += 5
        self.listed = [BETA]
        with patch.object(menu, "asking", lambda *_a: lambda *_q: True), \
                patch.object(menu, "fade_out"), patch.object(menu, "waited", removing):
            drawn = self.opened([ALPHA, BETA], lambda: "x", self.read([ALPHA, BETA], OPENED + 3))
        menu.remove_seat.assert_called_once_with("alpha", False)
        self.assertEqual(drawn, [["alpha", "beta"], ["beta"], ["beta"]])
        orch.listing.assert_called_once_with()

    def test_the_pointer_reads_nothing_with_a_server_or_without(self):
        for server in (self.ours, None):
            with patch.object(warm, "subscribe", return_value=server):
                self.assertEqual(self.opened([ALPHA], lambda: None), [["alpha"], ["alpha"]])
            self.waits.clear()
        orch.listing.assert_not_called()
        warm.latest_stamped.assert_not_called()

    def test_a_server_gone_is_let_go_and_the_listing_read_every_stir_instead(self):
        self.listed = [GAMMA]
        drawn = self.opened([ALPHA], self.theirs.close, lambda: "tick")
        self.assertEqual([wait[1:] for wait in self.waits],
                         [(None, self.ours), (menu.STIR, None), (menu.STIR, None)])
        self.assertEqual((drawn, self.ours.fileno()), ([["alpha"], ["alpha"], ["gamma"]], -1))
        orch.listing.assert_called_once_with()


class Pages(Sandbox):
    def test_c_a_new_session_subscriptions_features_and_a_config_page_draw_again_on_the_word(self):
        acme = Path("/nonexistent/code/acme")
        menu._SWITCHES[str(acme)] = {"rows": [], "error": "", "asked": time.monotonic(),
                                     "going": False, "set": 0, "flips": {}}
        self.addCleanup(menu._SWITCHES.pop, str(acme), None)
        self.stack.enter_context(patch.object(menu, "features_run", return_value=(None, "")))
        for name, screen in (
                ("c", lambda: menu.config_matrix(self.cfg, None, "abc1234")),
                ("new session", lambda: menu.config_matrix(
                    self.cfg, None, "abc1234", born=True, providers={},
                    selected={"orchestrator": "opus", "workers": ["opus"], "reviewers": []})),
                ("subscriptions", lambda: menu.config_subscriptions(self.cfg, None)),
                ("features", lambda: menu.show_features(acme)),
                ("page", lambda: menu.config_page("money", lambda: ([("Currency", "eur", None)],
                                                                    "")))):
            with self.subTest(name):
                ours, theirs = pair(self)
                waits = []

                def matrix_key(_title, _body, _places, _rows, here, top, *_a, wake=None, **_kw):
                    waits.append((wake, bool(select.select([ours], [], [], 0)[0])))
                    if len(waits) > 1:
                        return "back", here, None, top
                    theirs.send(b".")
                    return None, here, None, top
                with patch.object(warm, "subscribe", return_value=ours), \
                        patch.object(menu, "matrix_key", matrix_key), \
                        redirect_stdout(io.StringIO()):
                    screen()
                # the word taken, so it wakes the next wait no more; let go as the page closes
                self.assertEqual((waits, ours.fileno()), ([(ours, False), (ours, False)], -1))

    def test_an_effort_saved_on_c_redraws_the_seats_bar(self):
        config.session_path("fix-api").write_text('{"name": "fix-api"}')
        with patch.object(handback, "redress_seat") as redress:
            self.assertEqual(menu.efforts_saved(self.cfg, "fix-api", {}, []), "")
            config.session_path("acme-docs").write_text("{")     # unreadable: said, not raised
            self.assertIn("acme-docs.json", menu.efforts_saved(self.cfg, "acme-docs", {}, []))
        redress.assert_called_once_with("fix-api")


if __name__ == "__main__":
    unittest.main()

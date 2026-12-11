"""A warm popup's first frame is fresh (`agentkit/warm.py`, `_prime_fresh`): the last read where
nothing it reads moved since it began (`live_sync.quick_stamp`), else the first begun after its
menu saw that, or the last where none lands within FRESH_WAIT.  A server here reads config.toml,
each read past its first held until the test lets it land; its popup's menu writes its first
frame to the terminal it was handed, a pipe."""

import os
from pathlib import Path
import pickle
import runpy
import socket
import sys
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, live_sync, looker, menu, update, warm
from fixtures.sandbox import Sandbox

OLD, NEW = [["# old\n"], []], [["# old\n# newer\n"], []]


class Fresh(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop(warm.COLD, None)            # the Sandbox puts the environment back
        self.conf = config.HOME / config.CONFIG_NAME
        self.conf.write_text("# old\n")

    def test_each_mark_grown_in_place_moves_the_quick_stamp_where_state_s_own_stays(self):
        marks = config.runs_moved_path(), live_sync.seats_moved_path(), self.conf
        for mark in marks[:2]:
            mark.write_text("")
        for mark in marks:
            before = live_sync.quick_stamp()
            with mark.open("a") as file:
                file.write("#")                    # a byte more: no clock's grain hides a size
            after = live_sync.quick_stamp()
            self.assertEqual((after[0], after != before), (before[0], True), mark)
        self.assertIsNone(live_sync.quick_stamp(state_dir="x" * 5000))   # no name that long

    def serve(self, fresh_wait):
        """A server here whose popups wait `fresh_wait` at most, once it holds its first read:
        each read after says it began on `self.began` and lands as `self.gate` lets it; a popup's
        menu says s on `self.heard` as it subscribes and q as it asks for a read."""
        state, base = warm.place(str(config.REPO))
        Path(state).mkdir(parents=True, exist_ok=True)
        self.sock = (state, base + ".sock")
        (gate, self.gate), (self.began, began), (self.heard, heard) = [os.pipe() for _ in "gbh"]
        os.write(self.gate, b".")                  # the first read's

        def rows(_cfg, **_kw):
            words = self.conf.read_text()
            os.write(began, b".")
            os.read(gate, 1)
            return [words], [], []

        def told(word, ask):                       # `ask`, said first: os.write gives 1
            return lambda *args, **kw: os.write(heard, word) and ask(*args, **kw)

        pid = os.fork()
        if pid == 0:
            try:
                with patch.object(menu, "rows", rows), patch.object(warm, "LIST_EVERY", 0), \
                        patch.object(warm, "FRESH_WAIT", fresh_wait), \
                        patch.object(warm, "subscribe", told(b"s", warm.subscribe)), \
                        patch.object(warm, "latest_stamped", told(b"q", warm.latest_stamped)), \
                        patch.object(runpy, "run_path", lambda *_a, **_kw: os.write(
                            1, pickle.dumps(warm._PRIMED))), \
                        patch.object(menu, "STIR", 0.01), patch.object(warm, "WAIT", None), \
                        patch.object(looker, "serve", lambda: os._exit(0)), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(os.open(os.devnull, os.O_RDONLY))   # its lock: none other serves
            finally:
                os._exit(1)
        for theirs, ours in ((gate, self.gate), (began, self.began), (heard, self.heard)):
            os.close(theirs)
            self.addCleanup(os.close, ours)
        self.addCleanup(os.waitpid, pid, 0)
        self.addCleanup(Path(state, self.sock[1]).unlink, missing_ok=True)   # the server leaves
        while warm.latest(menu.CODE) != OLD:
            time.sleep(0.01)

    def popup(self, edit=False, then=lambda: None):
        """`Ctrl-b m`'s client by hand, config.toml grown between its R and its G where `edit`,
        and `then` once it said G: the first frame its menu was primed with."""
        frame, terminal = os.pipe()
        null = os.open(os.devnull, os.O_RDWR)
        data = b"\0".join([os.fsencode(str(config.REPO)), b"0",
                           *(key + b"=" + value for key, value in os.environb.items())])
        with socket.socket(socket.AF_UNIX) as conn, open(frame, "rb") as primed:
            warm._at(conn.connect, *self.sock)
            socket.send_fds(conn, [len(data).to_bytes(4, "big")], [null, terminal, null, null])
            conn.sendall(data)
            os.close(null)
            os.close(terminal)
            self.assertEqual(warm._exactly(conn, 5)[:1], b"R")
            if edit:
                with self.conf.open("a") as conf:
                    conf.write("# newer\n")
            conn.sendall(b"G")
            then()
            first = pickle.loads(primed.read())
            self.assertEqual(conn.recv(1), b"\0")
        return first

    def test_with_nothing_moved_the_last_read_is_drawn_asking_the_server_nothing(self):
        self.serve(fresh_wait=30)
        self.assertEqual(self.popup(), OLD)
        os.set_blocking(self.heard, False)
        self.assertRaises(BlockingIOError, os.read, self.heard, 1)

    def test_an_edit_between_r_and_g_is_drawn_past_a_read_begun_before_it(self):
        self.serve(fresh_wait=30)
        self.assertEqual(os.read(self.began, 1) + os.read(self.began, 1), b"..")   # in flight

        def land():         # once the menu asks for a read begun after the edit, never before
            self.assertEqual(os.read(self.heard, 1) + os.read(self.heard, 1), b"sq")
            os.write(self.gate, b"." * 64)

        self.assertEqual(self.popup(edit=True, then=land), NEW)

    def test_with_no_read_begun_after_it_by_fresh_wait_the_last_read_is_drawn(self):
        self.serve(fresh_wait=0.05)                # every read past the first held throughout
        self.assertEqual((self.popup(edit=True), os.read(self.heard, 1)), (OLD, b"s"))


if __name__ == "__main__":
    unittest.main()

"""Esc or a click leaves Your runs while its first history read finishes on its own."""

from contextlib import redirect_stdout
import copy
import io
import os
from pathlib import Path
import select
import sys
import threading
import tty
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, matrix, menu, terminal, warm
from agentkit.terminal import Key


class FirstYourRunsRead(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"COLUMNS": "100", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(terminal, "height", return_value=40))
        self.stack.enter_context(patch.object(warm, "subscribe", return_value=None))
        self.out = self.stack.enter_context(redirect_stdout(io.StringIO()))

    def held_count(self, fail):
        self.started, self.release = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)
        self.seen = []

        def counted(cfg, **_kw):
            self.reader = threading.current_thread()
            self.started.set()
            if not self.release.wait(10):
                raise TimeoutError("reader never released")
            self.seen.append(cfg["defaults"]["workers"].copy())
            if fail:
                raise OSError("history unavailable")
            return None, None, {}, [], {}
        return patch.object(matrix, "counted", counted)

    def finish_count(self):
        self.release.set()
        self.reader.join(5)
        self.assertFalse(self.reader.is_alive())

    def leave(self, *, click=False, fail=False):
        selected = config.save_session(self.cfg, "acme", "opus", ["fable"])
        workers = self.cfg["defaults"]["workers"]
        before = workers.copy()

        def keys():
            # Step the first builder's effort. Config holds it until its own Esc.
            yield Key("right")
            yield Key("right")
            yield Key("space")
            yield Key("wheel-down", notches=100)
            page, marks = terminal.on_screen()[2:], copy.deepcopy(selected)
            self.assertIn("› Your runs", map(terminal.plain, page))
            yield Key("enter")
            self.assertTrue(self.started.wait(5))
            wait = terminal.on_screen()
            self.assertIn(menu.RUNS_DID, terminal.plain(" ".join(wait)))
            back = terminal.plain(wait[-1], spaced=True)
            self.assertEqual(back.strip(), "esc back")
            yield Key("click", col=back.index("esc") + 1, row=len(wait)) if click else Key("esc")

            self.assertEqual(terminal.named(), "config")
            self.assertEqual(terminal.on_screen()[2:], page)
            self.assertTrue(self.reader.is_alive())
            workers.append("fable")
            written = self.out.tell()
            self.finish_count()
            self.assertEqual(self.out.tell(), written)
            self.assertEqual(selected, marks)
            self.assertEqual(self.cfg["defaults"]["workers"], [*before, "fable"])
            yield Key("esc")

        # Both pages can hold the very same config, e.g. when config.toml cannot be reread.
        with patch.object(config, "load", return_value=self.cfg), \
                self.held_count(fail), patch.object(menu, "blink"), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "read_key", side_effect=keys()), \
                patch.object(menu, "apply_held", return_value="") as apply:
            menu.config_matrix(self.cfg, None, "abc1234", "acme", selected)
        self.assertEqual(self.seen, [before])
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args[2], {("fable", "exec_effort"): ("xhigh", "max")})

    def test_esc_returns_to_config_before_the_read_finishes(self):
        self.leave()

    def test_clicking_back_leaves_a_late_failure_behind(self):
        self.leave(click=True, fail=True)

    def queued(self, action):
        write, read = os.openpty()
        self.addCleanup(os.close, write)
        tty.setraw(read)
        os.set_blocking(write, False)
        read_key, decode, raw = terminal.read_key, terminal._key, os.read
        tables = []
        tail = b""
        wheel = b"\x1b[<65;10;12M" * 32
        sent = left = 0     # wheel groups sent, and bytes of the last one still unread

        def replenish(fd, size):
            nonlocal sent, left
            data = raw(fd, size)
            if fd == read and sent:
                left -= len(data)
                if not left and sent < 256:
                    # The next group arrives as the reader takes the last byte of this one.
                    sent, left = sent + 1, len(wheel)
                    self.assertEqual(os.write(write, wheel), len(wheel))
                    self.assertTrue(select.select([read], [], [], 5)[0])
            return data

        def streaming(fd):
            nonlocal tail
            if tail:
                # The rest of the same report arrives as decoding starts.
                self.assertEqual(os.write(write, tail), len(tail))
                self.assertTrue(select.select([read], [], [], 5)[0])
                tail = b""
            key = decode(fd)
            if action == "stream" and not tables:
                # The terminal replenishes the queue as fast as the wait decodes it.
                self.assertEqual(key, Key("char", "x"), "wait followed the stream")
                os.write(write, b"y")
                self.assertTrue(select.select([read], [], [], 5)[0])
            return key

        def poll(*_args, **_kw):
            nonlocal tail, sent, left
            screen = terminal.on_screen()
            if not any(menu.RUNS_DID in line for line in screen):
                tables.append(terminal.named())
                # The next group arrives as the first ends and belongs to the tables.
                self.assertLessEqual(sent, 2, "the tables waited on wheel sent after the count")
                if sent == 2:
                    self.assertEqual(left, len(wheel))
                return Key("esc")
            if self.release.is_set():
                return read_key(0)
            self.assertTrue(self.started.wait(5))
            self.assertIsNone(read_key(0))
            # The input arrives after the empty poll, before the drawing thread sees the result.
            col = terminal.plain(screen[-1], spaced=True).index("esc back") + 1
            at = f"{col};{len(screen)}"
            click = f"\x1b[<0;{at}M\x1b[<0;{at}m".encode()
            # A terminal can accept the paste and Esc together but report only part of the paste.
            payload = {"click": click, "keys": b"j ", "stream": b"x", "wheel": wheel,
                       "scrolled esc": wheel[:12] * 350 + b"\x1b",       # past what a PTY shows
                       "scrolled keys": wheel[:12] * 350 + b"j ",
                       "moved click": f"\x1b[<35;{at}M".encode() + click,
                       "seat": b"\x1b\x1b1hello\n",
                       "paste": b"x" * 8192 + b"\x1b"}.get(action, b"\x1b")
            if action == "split click":
                payload, tail = click[:-2], click[-2:]
            elif action == "arrow":
                payload, tail = b"\x1b", b"[B"
            self.assertEqual(os.write(write, payload), len(payload))
            if action == "wheel":
                sent, left = 1, len(wheel)
            self.assertTrue(select.select([read], [], [], 5)[0])
            self.finish_count()
            if action == "wheel":     # the wait reads on, a report at a time, and sees it landed
                return read_key(0)

        with os.fdopen(read) as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "_TAKEN", SimpleNamespace(fd=read, again=(None,))), \
                patch.object(terminal, "read_key", poll), patch.object(terminal, "_key", streaming), \
                patch.object(os, "read", replenish), \
                self.held_count(action in ("failure", "scrolled esc")):
            menu.your_runs_screen(self.cfg, None, self.cfg["defaults"], {})
            self.assertFalse(tail)
            if action == "stream":
                self.assertEqual(read_key(0), Key("char", "y"))
            if action == "wheel":     # the tables scroll on with what is still coming
                self.assertEqual(read_key(0).name, "wheel-down")
                self.assertEqual(sent, 256)
            if action == "seat":
                # Leave config, pick seat 1. Its line must still be on the terminal.
                self.assertEqual(read_key(0), Key("esc"))
                self.assertEqual(read_key(0), Key("char", "1"))
                self.assertTrue(select.select([read], [], [], 0)[0])
                self.assertEqual(os.read(read, 1024), b"hello\n")
            self.assertIsNone(read_key(0), "a key typed on the wait was left for the next screen")
        self.assertTrue(self.release.is_set())
        opens = action in ("keys", "stream", "arrow", "wheel", "scrolled keys")
        self.assertEqual(tables, ["config · your runs"] if opens else [])

    def test_input_queued_when_the_count_finishes_belongs_to_the_wait(self):
        for action in ("esc", "click", "failure", "keys", "paste", "stream", "split click",
                       "arrow", "seat", "wheel", "scrolled esc", "scrolled keys", "moved click"):
            with self.subTest(action=action):
                self.queued(action)

    def test_a_completed_read_opens_the_tables(self):
        with patch.object(terminal, "read_key", return_value=Key("esc")):
            menu.your_runs_screen(self.cfg, None, self.cfg["defaults"], {})
        self.assertTrue(any(line.startswith("BUILDER") for line in terminal.on_screen()))


if __name__ == "__main__":
    unittest.main()

"""A screen that waits on ak's own fetch -- a catalog, a provider's list, a reset spent, what each
subscription has left -- says in words what it waits on, a spinner turning beside it.

The owner's pick of 18 Oct 2026, "a spinner for ak's own short waits".  In-process: the frame
drawn and the clock it waits on are read, the fetch is a thread held until the test lets it go,
and nothing reaches a harness or a terminal.
"""

import io
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import termios
import threading
import tty
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, motion, terminal  # noqa: E402


class Spins(unittest.TestCase):
    def wait(self, body=list, utf8=True, rows=24):
        held, shown, clocks = threading.Event(), [], []
        self.addCleanup(held.set)

        def moving(clock, **_kw):
            clocks.append(clock)
            return terminal.Key("esc")

        def frame(title, lines, keys, drawn=None, **_kw):
            shown.append(lines)
            if drawn:
                drawn()

        with patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "utf8", return_value=utf8), \
                patch.object(terminal, "colour_depth", return_value=24), \
                patch.object(terminal, "layout_width", return_value=60), \
                patch.object(terminal, "height", return_value=rows), \
                patch.object(terminal, "frame", frame), \
                patch.object(menu, "moving", moving), self.assertRaises(menu.Back):
            menu.waited(held.wait, "config · models", body,
                        doing="reading the models acme offers")
        return shown[-1], clocks[-1]

    def test_what_it_waits_on_is_said_under_the_rule_a_spinner_turning_beside_it(self):
        lines, clock = self.wait()
        said = terminal.ANSI.sub("", lines[-1])
        self.assertEqual((said[:2], said[2] in motion.SPINNER, said[3:]),
                         ("  ", True, " reading the models acme offers"))
        spinner, until = clock.cells[2 + len(lines), 3]
        self.assertIsNone(until)                     # it turns for as long as it is drawn
        turned = {terminal.ANSI.sub("", spinner(n * motion.SPIN + motion.SPIN / 2))
                  for n in range(len(motion.SPINNER))}      # a turn, from wherever it was
        self.assertEqual(turned, set(motion.SPINNER))

    def test_under_what_the_screen_shows_after_a_blank_and_plain_without_utf8(self):
        lines, clock = self.wait(lambda: ["  picked: acme"], utf8=False)
        said = [terminal.ANSI.sub("", line) for line in lines]
        self.assertEqual(said[:2], ["  picked: acme", ""])
        self.assertRegex(said[2], r"^  [|/\\-] reading the models acme offers$")
        spinner, _ = clock.cells[2 + len(lines), 3]
        self.assertIn(terminal.ANSI.sub("", spinner(0)), "|/-\\")

    def test_left_out_where_the_screen_has_no_room_for_it_so_nothing_scrolls(self):
        body = [f"  row {n}" for n in range(12)]
        lines, clock = self.wait(lambda: body, rows=17)    # 16 lines fit, two more would not
        self.assertEqual(lines, body)
        self.assertEqual({row for row, _ in clock.cells}, {2})     # the rule glides alone
        lines, clock = self.wait(lambda: body, rows=19)
        self.assertEqual(len(lines), len(body) + 2)                 # with room, it is said

    def test_a_save_leaves_its_page_up_only_where_it_fits(self):
        size, held = {"wide": 60, "high": 24}, threading.Event()
        self.addCleanup(held.set)

        def resized_at_once():
            size["wide"] = 50
            held.wait(5)

        with patch.object(terminal, "layout_width", lambda *_: size["wide"]), \
                patch.object(terminal, "height", lambda: size["high"]), \
                patch.object(menu, "_wait_job", lambda *_, body, **_kw: body()), \
                redirect_stdout(io.StringIO()):
            terminal.frame("config · machines", ["  studio", "", "  asking example"], waits=2)
            self.assertEqual(terminal.page_up()(), ["  studio"])     # an earlier wait's words go
            terminal.frame("config · machines", ["  studio", "  example"])
            page = terminal.page_up()
            for high, wide, left in ((7, 60, 2), (6, 60, 0), (24, 50, 0), (24, 60, 2)):
                size.update(high=high, wide=wide)
                self.assertEqual(len(page()), left)
            self.assertEqual(menu._saving(resized_at_once, "saving config"), [])

    def test_back_false_draws_no_key_line_drops_keys_redraws_on_resize_and_waits_past_eof(self):
        held, drawn = threading.Event(), []
        self.addCleanup(held.set)
        events = iter([terminal.Key("esc"), terminal.Key("click", 1, 1), terminal.Key("char", "q"),
                       None, terminal.Key("eof")])

        def moving(clock, **_kw):
            key = next(events)
            if key is not None and key.name == "eof":
                threading.Timer(0.02, held.set).start()
            return key

        def work():
            held.wait(5)
            return "done"

        with patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "colour_depth", return_value=24), \
                patch.object(terminal, "layout_width", return_value=60), \
                patch.object(terminal, "height", return_value=24), \
                patch.object(terminal, "frame",
                             lambda title, lines, keys, **_kw: drawn.append((title, lines, keys)) or {}), \
                patch.object(menu, "moving", moving):
            answer = menu.waited(work, "config · restarting",
                                 doing="restarting acme-fix on 6 Astra", back=False)
        self.assertEqual(answer, "done")
        self.assertEqual(len(drawn), 2)          # initial draw, resize redraw, no draw after eof
        self.assertEqual([keys for _, _, keys in drawn], ["", ""])

    def test_back_false_drains_queued_keys_and_unfinished_click_and_ignores_signals(self):
        # fast fetch finishing before the first frame still drains keys typed while it ran
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        with os.fdopen(read_fd, "r") as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "frame", return_value={}), patch.object(terminal, "over"):
            fetch = menu.Fetch(lambda: os.write(write_fd, b"j\x1b[<0;10;5M"))
            self.assertEqual(fetch.answer(), 11)
            self.assertEqual(menu.waited(fetch, "config · restarting", back=False), 11)
            os.write(write_fd, b"\x1b[<0;10;5m")
            self.assertIsNone(terminal.read_key(0))

        # SIGINT and SIGQUIT arriving during a back=False wait do not abort it
        started = threading.Event()
        done = threading.Event()
        self.addCleanup(done.set)

        def slow():
            started.set()
            done.wait(5)
            return "ok"

        def interrupt():
            started.wait(5)
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGQUIT)
            done.set()

        caller = threading.Thread(target=interrupt, daemon=True)
        caller.start()
        with patch.object(terminal, "taken", return_value=False):
            self.assertEqual(menu.waited(slow, "config · restarting", back=False), "ok")
        caller.join(5)

    def test_back_false_goes_on_on_a_terminal_gone_and_a_kill_waits_for_its_end(self):
        heard, drawn = [], threading.Event()
        self.addCleanup(signal.signal, signal.SIGTERM,
                        signal.signal(signal.SIGTERM, lambda *_: heard.append("killed")))

        def gone(*_a, **_kw):
            drawn.set()
            raise OSError("the terminal is gone")

        def work():         # what it runs is in the foreground too, and gets the same hang-up
            drawn.wait(5)
            os.kill(os.getpid(), signal.SIGTERM)
            return subprocess.check_output(["sh", "-c", "kill -HUP $$; echo on"]), list(heard)

        with open(os.devnull) as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "frame", gone), patch.object(terminal, "over", gone):
            self.assertEqual(menu.waited(work, "restarting", back=False), (b"on\n", []))
            terminal.counting("applying", 1, 3)     # nor does the next of several jobs end there
        self.assertEqual(heard, ["killed"])

    def test_back_false_exits_promptly_under_continuing_input(self):
        worker, release, reads = [], threading.Event(), 0

        def work():
            worker.append(threading.current_thread())
            release.wait(5)
            return "done"

        def next_key(*_a, **_kw):
            nonlocal reads
            reads += 1
            if reads == 1:
                release.set()
                worker[0].join(5)
            return terminal.Key("char", "j") if reads < 100 else None

        with open(os.devnull) as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "frame", return_value={}), \
                patch.object(menu, "moving", next_key):
            self.assertEqual(menu.waited(work, "config · restarting", back=False), "done")
        self.assertEqual(reads, 1)

    def test_esc_as_a_job_s_answer_lands_is_back_and_no_other_key_typed_at_it_goes_on(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        tty.setcbreak(slave)
        with os.fdopen(slave, "r") as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "_TAKEN", SimpleNamespace(fd=slave, again=(None,))), \
                patch.object(terminal, "frame", return_value={}):
            # Of two ^Ds either side of Esc, only the one back on the page ends input.
            for typed, after in (b"\r", None), (b"\x1b\x1b[C", "right"), (b"\x04\x1b\x04", "eof"):
                polled = threading.Event()
                fetch = menu.Fetch(lambda: (polled.wait(5), os.write(master, typed)))
                # the wait's last look at the keyboard finds nothing: what is typed comes after it
                with self.subTest(typed=typed), patch.object(
                        menu, "moving", lambda *_a, **_kw: (polled.set(), fetch.join(5))[1]), \
                        self.assertRaises(menu.Back) if after else nullcontext():
                    menu._wait_job(fetch, "signing in", "checking Acme", back=True)
                key = terminal.read_key(0)
                self.assertEqual(key and key.name, after)

    def test_drop_keys_flushes_large_pty_queue_and_no_control_clears_ixon(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        tty.setcbreak(slave)
        attrs = termios.tcgetattr(slave)
        attrs[0] |= termios.IXON
        attrs[6][termios.VSTOP] = b"\x13"
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        os.set_blocking(master, False)
        with os.fdopen(slave, "r") as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(terminal, "_TAKEN", SimpleNamespace(fd=slave, again=(None,))):
            queued = os.write(master, b"j" * 65536)
            self.assertGreater(queued, 4096)
            terminal.drop_keys()
            self.assertIsNone(terminal.read_key(0))
            with terminal.no_control():
                os.write(master, b"\x13j")
                self.assertTrue(select.select([slave], [], [], 2)[0])
                os.read(slave, 100)
                os.set_blocking(slave, False)
                self.assertGreater(os.write(slave, b"ok"), 0)

        # an unterminated escape sequence on a pipe never reads beyond the queued snapshot
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        os.write(write_fd, b"\x1b]")
        real_select, calls = select.select, 0

        def count_select(*args):
            nonlocal calls
            calls += 1
            return real_select(*args)

        with os.fdopen(read_fd, "r") as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(select, "select", side_effect=count_select):
            terminal.drop_keys()
        self.assertEqual(calls, 0)

    def test_a_word_while_a_still_page_waits_on_a_fetch_ends_its_wait_once(self):
        looks = iter([True] * 3)
        # its wake is readable, before a frame is due however loaded the host is
        with patch.object(menu, "time", SimpleNamespace(monotonic=lambda: 0.0)), \
                patch.object(menu, "wait_key", return_value=None) as waited:
            self.assertIsNone(menu.moving(motion.Clock(), wake=0, going=lambda: next(looks, False)))
        self.assertEqual(waited.call_count, 1)

    def test_default_after_reads_current_motion_frame(self):
        joins, drawn = [], []
        real_join = menu.Fetch.join
        ready = threading.Event()
        self.addCleanup(ready.set)
        done = menu.Fetch(lambda: "ok")
        done.answer()

        def join(fetch, timeout=None):
            if timeout is None:
                return real_join(fetch)
            joins.append(timeout)
            if timeout >= 1:
                ready.set()
                return real_join(fetch, timeout)

        def frame(*args, **kwargs):
            drawn.append(args)
            ready.set()
            return {}

        with open(os.devnull) as keyboard, patch.object(sys, "stdin", keyboard), \
                patch.object(menu.Fetch, "join", join), \
                patch.object(motion, "FRAME", 60.0), \
                patch.object(terminal, "taken", return_value=True), \
                patch.object(terminal, "frame", frame), \
                patch.object(menu, "moving", return_value=terminal.Key("eof")):
            self.assertEqual(menu.waited(lambda: (ready.wait(5), "ok")[1],
                                         "config · limits", back=False), "ok")
            ready.clear()
            self.assertEqual(menu._wait_job(lambda: (ready.wait(5), "ok")[1],
                                            "saving", "saving"), "ok")
            self.assertEqual(menu._wait_job(done, "saving", "saving", after=0), "ok")
        self.assertEqual(joins, [60.0, 60.0, 0])
        self.assertEqual(drawn, [])


if __name__ == "__main__":
    unittest.main()

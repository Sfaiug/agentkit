"""ak's colours fit the terminal they are on, and a usage bar's colour says what is left; offline.

A pty stands in for the terminal: `sense` asks it for its background and its attributes and the
test has answered, or has not, on a clock that stands still while `sense` waits, so only the wait
running out ends it.  tmux is a faked `subprocess.run`; nothing real is asked.
"""

import ctypes
import json
import os
import pty
import select
import subprocess
import sys
import tempfile
import time
import tty
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from fixtures.sandbox import Sandbox
from agentkit import config, guard, menu, terminal, themes

QUERY = b"\033]11;?\033\\\033[c"
WHITE = b"\033]11;rgb:ffff/ffff/ffff\033\\"
ATTRIBUTES = b"\033[?62;22c"   # DA1's answer, which a terminal sends after any answer before it


class Still:
    """`time` as `terminal` sees it, standing still: `sense`'s wait ends only by running out."""

    def monotonic(self):
        return 0.0

    def __getattr__(self, name):
        return getattr(time, name)


class Waits:
    """`select` as `terminal` sees it, each wait going through `select`."""

    def __init__(self, select):
        self.select = select


class Palette(unittest.TestCase):
    def setUp(self):
        self.master, slave = pty.openpty()
        kept = tempfile.TemporaryDirectory()       # where `sense` keeps the answer
        self.addCleanup(kept.cleanup)
        tty.setcbreak(slave)            # as `Keyboard.take` leaves it: no lines, no echo
        stdin, stdout = os.fdopen(slave, "r"), os.fdopen(os.dup(slave), "w")
        for end in (stdin, stdout):
            self.addCleanup(end.close)
        self.addCleanup(os.close, self.master)
        for target, name, value in ((terminal, "_RGB", False), (terminal, "THEME", None),
                                    (terminal, "_KEYED", b""), (sys, "stdin", stdin),
                                    (sys, "stdout", stdout), (config, "STATE", kept.name)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environ = patch.dict(os.environ, {"TERM": "xterm-256color", "LANG": "C.UTF-8"}, clear=True)
        environ.start()
        self.addCleanup(environ.stop)

    def sense(self, *sent):
        """`terminal.sense` on a terminal that has sent `sent` already; whether its wait ran out."""
        for part in sent:
            os.write(self.master, part)
        ready = []

        def waited(*args):
            found = select.select(*args)
            ready.append(found[0])
            return found

        with patch.object(terminal, "select", Waits(waited)), \
                patch.object(terminal, "time", Still()):
            terminal.sense()
        self.assertEqual(os.read(self.master, 64), QUERY)   # what it asked the terminal
        return not all(ready)

    def test_tmux_reporting_rgb_gives_true_colour_with_colorterm_unset(self):
        # on an entry of eight colours: one of 256 is true colour whatever tmux says
        with patch.dict(os.environ, {"TMUX": "/tmp/tmux-1000/default,1,0"}), \
                patch("curses.setupterm"), patch("curses.tigetnum", return_value=8):
            self.assertNotIn("COLORTERM", os.environ)
            self.assertEqual(terminal.colour_depth(), 8)
            for said, depth in (("256,RGB,bpaste,clipboard,title\n", 24), ("256,Tc\n", 24),
                                ("256,bpaste,clipboard,title\n", 8), ("", 8)):
                with self.subTest(features=said), patch.object(
                        terminal.subprocess, "run",
                        return_value=subprocess.CompletedProcess([], 0, said, "")) as tmux:
                    self.sense()
                    self.assertEqual(tmux.call_args.args[0], [guard.real("tmux"), "display",
                                                              "-p", "#{client_termfeatures}"])
                    self.assertEqual(terminal.colour_depth(), depth)
                    self.assertEqual(terminal.styled("working", "working"),
                                     "\033[38;2;77;163;255mworking\033[0m" if depth == 24 else
                                     "\033[36mworking\033[0m")
                    with patch.dict(os.environ, {"NO_COLOR": ""}):
                        self.assertEqual(terminal.colour_depth(), 0)   # whatever tmux says
        # outside tmux nothing is asked of it
        with patch.object(terminal.subprocess, "run", side_effect=AssertionError("tmux")):
            self.sense()
        self.assertFalse(terminal._RGB)

    def test_a_popup_handed_its_clients_features_asks_tmux_nothing(self):
        # what `orch.tmux_conf`'s popup is handed as the key is pressed, read for its first frame
        for said, rgb in (("256,RGB,bpaste,title", True), ("256,bpaste,title", False)):
            with self.subTest(features=said), patch.dict(os.environ, {
                    "TMUX": "/tmp/tmux-1000/default,1,0", terminal.FEATURES_ENV: said}), \
                    patch.object(terminal.subprocess, "run", side_effect=AssertionError("tmux")):
                self.sense()
                self.assertIs(terminal._RGB, rgb)

    def test_a_popup_handed_its_clients_terminal_draws_as_that_one_and_asks_tmux_nothing(self):
        # a seat's tmux says RGB of every terminal (`orch.tmux_conf`), and the popup's own TERM is
        # that tmux's, of 256 colours; a popup a binding handed no name draws as tmux says, and
        # nothing but a popup takes a name
        said, asked = subprocess.CompletedProcess([], 0, "256,RGB\n", ""), []
        for popup, handed, drawn in ((True, "xterm", (8, False, False)),
                                     (True, None, (24, True, True)),
                                     (False, "xterm", (24, True, True))):
            with self.subTest(popup=popup, handed=handed), patch.dict(os.environ, {
                    "TMUX": "/tmp/tmux-1000/default,1,0",
                    **({terminal.TERM_ENV: handed} if handed else {})}), \
                    patch.object(terminal, "_POPUP", popup), \
                    patch("curses.setupterm", side_effect=lambda term: asked.append(term)), \
                    patch("curses.tigetnum", side_effect=lambda _: 256 if asked[-1] ==
                          "xterm-256color" else 8), \
                    patch.object(terminal.subprocess, "run", return_value=said) as tmux:
                self.sense()
                self.assertEqual((terminal.colour_depth(), terminal._RGB, tmux.called), drawn)

    def test_a_popup_takes_no_color_and_colorterm_from_its_clients_process_a_macs_too(self):
        # the popup's own environment is its tmux's, whatever started that server; its client's is
        # read on Linux in /proc and on a Mac in sysctl's KERN_PROCARGS2, faked: the count of
        # arguments, the program's path and padding, the arguments -- one here like a variable --
        # the environment, then the system's own words.  The answer is the $0 of the shell above
        # it that starts a client (orch.attach), here through a wrapper started with an empty
        # environment, whose own $0 is no answer, and found on a Mac through proc_pidinfo, faked
        # too; an answer in an environment is none.  The client says its pid and its wrapper's
        # once execve has set its environment: Popen can return while /proc still shows the
        # parent's or an empty one
        holder = subprocess.Popen(
            ["/bin/sh", "-c", themes.HOLDER, "dark 2e3440",
             "/usr/bin/env", "-i", "/bin/sh", "-c", '"$@"; exit', "light ffffff",
             "/usr/bin/env", "NO_COLOR=", "TERM=xterm", "/bin/sh", "-c", "echo $$ $PPID; read _"],
            env={"AGENTKIT_ANSWER": "light ffffff"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.stdin.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        client, wrapper = map(int, holder.stdout.readline().split())
        started = {client: ([b"tmux", b"NO_COLOR=1"],
                            [b"TERM=xterm", b"COLORTERM=24bit", b"", b"ptr_munge="]),
                   wrapper: ([b"/bin/sh", b"-c", b'"$@"; exit', b"dark 2e3440", b"tmux"],
                             [b"", b"ptr_munge="]),
                   holder.pid: ([b"/bin/sh", b"-c", themes.HOLDER.encode(), b"light ffffff",
                                 b"tmux"], [b"AGENTKIT_ANSWER=dark 2e3440", b"", b"ptr_munge="])}
        parents = {client: wrapper, wrapper: holder.pid}

        def sysctl(mib, length, buffer, size, *_):
            if list(mib)[:2] != [1, 49] or mib[2] not in started or length.value != 3:
                return -1
            arguments, environment = started[mib[2]]
            said = (len(arguments).to_bytes(4, sys.byteorder) + b"/usr/bin/tmux\0\0\0" +
                    b"\0".join([*arguments, *environment]) + b"\0\0\0")
            ctypes.memmove(buffer, said, len(said))
            size._obj.value = len(said)
            return 0

        def proc_pidinfo(pid, flavor, arg, buffer, size):
            if pid not in parents or (flavor, size) != (3, 136):     # PROC_PIDTBSDINFO
                return 0
            ctypes.memmove(buffer, bytes(16) + parents[pid].to_bytes(4, sys.byteorder), 20)
            return 136

        def said(platform, own=None):
            """What the client says on `platform`, and the depth a popup over it draws at whose
            own environment adds `own`."""
            with patch.object(sys, "platform", platform), \
                    patch("ctypes.CDLL", return_value=SimpleNamespace(
                        sysctl=sysctl, proc_pidinfo=proc_pidinfo)), \
                    patch.object(terminal, "_POPUP", True), \
                    patch.dict(os.environ, {terminal.PID_ENV: str(client), **(own or {})}):
                self.assertIsNone(themes.client_said(None))     # a binding that handed none
                return themes.client_said(client), terminal.colour_depth()

        self.assertEqual(said("linux"), (("", True, ["dark", "2e3440"]), 0))
        self.assertEqual(said("darwin", {"NO_COLOR": "1"}),
                         (("24bit", False, ["light", "ffffff"]), 24))
        started[client] = ([b"tmux"], [b"\0" * 64])    # another user's, its environment zeroed
        self.assertEqual(said("darwin", {"COLORTERM": "truecolor", "NO_COLOR": "1"}), (None, 0))
        holder.kill()               # ended, not yet reaped: its environment reads empty
        os.waitid(os.P_PID, holder.pid, os.WEXITED | os.WNOWAIT)
        self.assertIsNone(themes.client_said(holder.pid))
        # its answer gone with the shell that held it, the wrapper left under none: what is kept
        self.assertEqual(themes.client_said(client), ("", True, []))
        holder.wait()
        self.assertIsNone(themes.client_said(holder.pid))       # gone: the popup's own, as before

    def test_an_answer_puts_its_shades_in_force_and_keeps_them_for_none_in_time(self):
        self.assertFalse(self.sense(WHITE, ATTRIBUTES))
        self.assertEqual((terminal.THEME, terminal.kept()), (terminal.WHITE, terminal.WHITE))
        with patch.object(terminal, "colour_depth", return_value=24):
            for kind, rgb in (("accent", "0;103;198"), ("working", "0;103;198"),
                              ("needs you", "142;94;0"), ("done", "0;121;53"),
                              ("FAIL", "197;42;47"), ("dim", "111;117;126")):
                self.assertIn(f"38;2;{rgb}m", terminal.styled("x", kind), kind)
            # its `›` in the accent on the selection, both white's
            self.assertIn("38;2;0;103;198;48;2;220;236;255m›", terminal.highlight(" row"))
        # no answer at all within a second: the shades the answer kept fits, white's
        self.assertTrue(self.sense())
        self.assertEqual((terminal.THEME, terminal.theme()), (None, terminal.WHITE))
        # a dark answer, BEL-ended: black's, kept in place of white's
        self.sense(b"\033]11;rgb:1e1e/1e1e/2e2e\007", ATTRIBUTES)
        self.assertEqual((terminal.THEME, terminal.kept()), (terminal.BLACK, terminal.BLACK))
        with patch.object(terminal, "colour_depth", return_value=24):
            self.assertIn("38;2;215;146;0m", terminal.styled("x", "needs you"))

    def test_attributes_alone_end_the_wait_at_once_and_read_as_dark_with_none_kept(self):
        # tmux, in a popup: no answer to OSC 11, its own to DA1 at once
        terminal.THEME = terminal.WHITE
        self.assertFalse(self.sense(b"\033[?1;2;4c"))
        self.assertEqual((terminal.THEME, terminal.theme()), (None, terminal.BLACK))
        self.assertIsNone(terminal.read_key(0.2))

    def test_a_popup_with_neither_colour_pins_its_fallback_theme_at_start(self):
        # no handed colour and no OSC 11 answer: `sense` fixes the fallback theme so a newer kept
        # answer changes only later popups, never an open one whose border stays in the first theme
        kept = os.path.join(config.STATE, themes.KEPT)
        for before, expected, later in (
            (None, terminal.BLACK, (terminal.WHITE, "e8e4d8")),
            ("dark\n", terminal.BLACK, (terminal.WHITE, "e8e4d8")),
            ("light 808080\n", terminal.WHITE, (terminal.BLACK, "203040")),
        ):
            with self.subTest(before=before), patch.object(terminal, "_POPUP", True):
                if before is None:
                    if os.path.exists(kept):
                        os.unlink(kept)
                else:
                    with open(kept, "w", encoding="utf-8") as file:
                        file.write(before)
                self.assertFalse(self.sense(ATTRIBUTES))
                self.assertEqual((terminal.THEME, terminal.theme(), terminal.LOOK),
                                 (expected, expected, None))
                terminal._keep(*later)
                self.assertEqual(terminal.kept(), later[0])
                self.assertEqual(terminal.theme(), expected)

    def test_a_popup_handed_a_theme_word_uses_it_whatever_is_kept_or_answered(self):
        # Ctrl-b m hands `dark`/`light` when no readable colour was kept, so frame and menu are of
        # that one read even if `kept` changed before `sense` ran or the terminal answers OSC 11
        terminal._keep(terminal.WHITE, "e8e4d8")
        for word, expected in (("dark", terminal.BLACK), ("light", terminal.WHITE)):
            with self.subTest(word=word), patch.object(terminal, "_POPUP", True), \
                    patch.dict(os.environ, {terminal.BACKGROUND_ENV: word}):
                self.assertFalse(self.sense(WHITE, ATTRIBUTES))
                self.assertEqual((terminal.THEME, terminal.theme(), terminal.LOOK,
                                  terminal._BACKGROUND), (expected, expected, None, word))

    def test_the_answer_never_reaches_read_key_as_keys(self):
        # a key typed while the answers were awaited is kept for read_key, the answers are not,
        # and one typed after them is the keyboard's own
        self.sense(b"j", WHITE, b"k", ATTRIBUTES, b"l")
        self.assertEqual(terminal.THEME, terminal.WHITE)
        with patch.object(terminal, "time", Still()):
            for char in "jkl":
                self.assertEqual(terminal.read_key(0.2), terminal.Key("char", char))
            self.assertIsNone(terminal.read_key(0.2))
            # answers come after their second are swallowed whole by read_key
            self.sense()
            self.assertIsNone(terminal.THEME)
            os.write(self.master, WHITE + ATTRIBUTES + b"k")
            self.assertEqual(terminal.read_key(0.5), terminal.Key("char", "k"))
            os.write(self.master, b"\033]11;rgb:ffff/ffff/ffff\007")
            self.assertIsNone(terminal.read_key(0.2))
            # and one cut short by the second is swallowed from where it was cut
            self.sense(WHITE[:9])
            os.write(self.master, WHITE[9:] + ATTRIBUTES + b"q")
            self.assertEqual(terminal.read_key(0.5), terminal.Key("char", "q"))
            self.assertIsNone(terminal.read_key(0.2))


class Bars(Sandbox):
    def test_meters_are_in_the_text_at_rest_and_the_one_pointed_at_on_the_selection(self):
        week = {"name": "weekly", "resets_at": 10000 + 3 * 86400, "window_secs": 604800}
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000, "providers": {
            "anthropic": {"meters": [{**week, "used": 50}]},
            "openai": {"meters": [{**week, "used": 85}]},
            "meta": {"meters": [{**week, "used": 97}]}}}))
        for depth in (24, 8):
            with self.subTest(depth=depth), \
                    patch.object(terminal, "colour_depth", return_value=depth):
                rest = "\n".join(menu.usage_lines(self.cfg, 120))
                # 50% left is five cells of ten, 15% one and a half, 3% a half, none in a colour
                for left in ("━━━━━", "━╸", "╸"):
                    self.assertIn(left + terminal.styled("─" * (10 - len(left)), "border"), rest)
                # the one pointed at is lit as any cell is, every colour in it kept
                lines = menu.usage_lines(self.cfg, 120)
                self.assertEqual(menu.usage_lines(self.cfg, 120, lit=1), [terminal.selected(
                    lines[0], 3, 2 + menu.COLUMN), *lines[1:]])


if __name__ == "__main__":
    unittest.main()

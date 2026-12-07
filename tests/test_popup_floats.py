"""The menu inside a session floats over it.

`Ctrl-b m`'s popup has a rounded border in the border colour with ` agentkit ` set into its top edge
and, but on a phone, a column and a row of padding inside it, a line typed into it included; it
is handed the name of its client's terminal and that client's process, its border plain on one
of fewer than 256 colours, and its client's name, the window a seat picked in it opens in, which
no tmux command hands on; the pane behind it, every client's alike, draws its text dim while it
is up and has exactly its own styles back once the last popup over it is down, however it comes
down -- its menu ending, a crash, a kill, which is what its client going does to it too; every
tmux call on the way is tmux's own, never the shim a seat's PATH starts with; and its content
fades in on the motion clock, a key pressed meanwhile answered at once.

tmux is a fake answering as tmux 3.5a: its version, the one pane's options, kept in a file, and
`display-popup`, which runs the popup's command and returns once it is down, as tmux 3.5a's
does however the popup went (as seen on a real one).  The binding is run the way tmux runs it:
the job its `run-shell -b` starts, with the pane and the client expanded into it.  The popup is
a stand-in saying what it saw, and the menu's fade and padding are `menu.loop` on a pty of its
own with the seats and the time faked: its clock moves only by what it waits -- a sleep, one of
the loop's waits that runs out -- so each frame shows what it would however the host runs it,
and it can be held still until a key comes.  Nothing here starts a tmux server, a seat or a
probe; the only processes signalled are the test's own children.
"""

import fcntl
import itertools
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, motion, orch, terminal, themes, warm

# the fake's home keeps no light answer, so the binding draws black
DIM = f"fg=#{themes.ROLES['dim'][themes.BLACK]}"
BORDER = f"fg=#{themes.ROLES['border'][themes.BLACK]}"
OWN = "fg=red,bg=blue,bold"         # a style a pane may have of its own
STYLES = ("window-style", "window-active-style")   # the active pane draws in the second's colour
# a pane's own styles: none, one or the other, both empty
OWNS = ({}, {"window-style": OWN}, {"window-active-style": OWN}, dict.fromkeys(STYLES, ""))

# tmux as far as this test asks it: `-V`; `set`/`show` on the one pane's options; `wait-for`'s
# locks; and `display-popup`, logged, its command run and waited for.  With no pane it answers
# what tmux answers with no server up.
FAKE_TMUX = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ["-V"]:
    print(os.environ.get("FAKE_TMUX_VERSION", "tmux 3.5a"))
    sys.exit(0)
while args[:1] in (["-L"], ["-S"], ["-f"]):
    args = args[2:]
pane = Path(os.environ.get("FAKE_TMUX_PANE") or "/nonexistent/pane.json")
if not pane.parent.is_dir():
    print(f"no server running on /tmp/tmux-{os.getuid()}/default", file=sys.stderr)
    sys.exit(1)
listed = [[]]
for arg in args:
    listed.append([]) if arg == ";" else listed[-1].append(arg)
for command, *given in listed:
    flags, words, values, rest = "", [], {}, iter(given)
    for arg in rest:
        if arg.startswith("-") and not words:
            flags += arg[1:]
            if arg[-1] in ("bcdehSsTtwxy" if command == "display-popup" else "t"):
                values.setdefault(arg[-1], []).append(next(rest))
        else:
            words.append(arg)
    options = json.loads(pane.read_text()) if pane.exists() else {}
    if command in ("show-options", "show") and "p" in flags:
        for name in words or sorted(options):
            if name in options:
                print(options[name] if "v" in flags else name + " " + (options[name] or "''"))
    elif command in ("set-option", "set") and "p" in flags:
        if "u" in flags:
            options.pop(words[0], None)
        else:
            options[words[0]] = words[1]
        written = pane.with_name(f"pane-{os.getpid()}.json")
        written.write_text(json.dumps(options))
        os.replace(written, pane)       # whole, for whoever reads it meanwhile
    elif command == "wait-for":
        lock = pane.with_name(f"lock-{words[0]}")
        while "L" in flags:
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
                break
            except FileExistsError:
                time.sleep(0.01)        # held: wait, as a second `wait-for -L` does
        if "U" in flags:
            lock.unlink(missing_ok=True)
    elif command == "display-popup":
        with open(os.environ["FAKE_TMUX_POPUPS"], "a") as log:
            log.write(json.dumps(given) + "\n")
        env = dict(os.environ, **dict(value.split("=", 1) for value in values.get("e", [])))
        subprocess.run(words[-1], shell=True, env=env)
    else:
        print(f"unknown command {command}", file=sys.stderr)
        sys.exit(1)
"""

# The popup's command: says what styles the pane under it has once it is dim (it goes dim beside
# the popup coming up), or after 15 seconds, what it was handed and who it is, then ends the way
# STANDIN_END says -- or waits to be killed.
STANDIN = r"""
import json, os, subprocess, sys, time
deadline = time.monotonic() + 15
while True:
    styles = {name: subprocess.run([os.environ["STANDIN_TMUX"], "show-options", "-pv", name],
                                   capture_output=True, text=True).stdout.strip()
              for name in ("window-style", "window-active-style")}
    if set(styles.values()) == {os.environ["STANDIN_DIM"]} or time.monotonic() > deadline:
        break
    time.sleep(0.01)
saw = os.environ["STANDIN_SAW"]
with open(saw + ".part", "w") as out:
    json.dump({"styles": styles, "padding": os.environ.get("AGENTKIT_PADDING"),
               "term": os.environ.get("AGENTKIT_TERM"),
               "client": os.environ.get("AGENTKIT_CLIENT_PID"),
               "background": os.environ.get("AGENTKIT_BACKGROUND"), "pid": os.getpid()}, out)
os.replace(saw + ".part", saw)
end = os.environ["STANDIN_END"]
if end == "crash":
    raise SystemExit(70)
if end == "kill":
    time.sleep(60)
"""

# The overlay: the real loop, draw, clock and key reader; the seats, what opening does and the
# time the menu, its clock and its key reader read faked.
CHILD = r"""
import os, sys, time
sys.path.insert(0, os.environ["FLOATS_REPO"])
from agentkit import config, menu, motion, orch, terminal


class Waited:
    now = 0.0       # as the test counts frames: from a host's clock, three may round short of FADE

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        time.sleep(seconds)
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


menu.time = motion.time = terminal.time = waited = Waited()
held = bool(os.environ.get("FLOATS_HELD"))     # no wait runs out until a key is read


def wait_key(prompt, timeout=None, wake=None, wait=menu.wait_key):
    global held
    timeout, began = None if held else timeout, time.monotonic()
    key = wait(prompt, timeout, wake)
    held = held and key is None
    if key is None and timeout is not None and time.monotonic() >= began + timeout:
        waited.now += timeout       # it ran out: no key, no news
    return key


menu.wait_key = wait_key
orch.listing = lambda reconcile=True: [
    {"name": name, "repo": None, "path": "/", "created": 0} for name in ("seat-a", "seat-b")]
orch.job_notices = lambda: []
menu.seat_row_state = lambda cfg, session, **facts: {"word": "working", "reason": "", "since": None}
menu.usage_lines = lambda cfg, width, **_kw: []
menu.Live.probe = lambda self, now=None: False
menu.usage.collect = lambda cfg, **kwargs: {}
menu.open_session = lambda cfg, session, dry_run, **_kw: print(f"<opened {session['name']}>",
                                                                 flush=True)
terminal.screens(popup=True)      # what `ak attach --overlay` does first
sys.exit(menu.loop(config.load(), dry_run=True, overlay=True))
"""
# A line read inside the popup, the way `r` and `n` read one, and what is written after it.
LINE_CHILD = r"""
import os, sys
sys.path.insert(0, os.environ["FLOATS_REPO"])
from agentkit import terminal

terminal.screens(popup=True)
print(f"<answered {terminal.readline('Name: ')!r}>", flush=True)
"""
TAKEN, DOWN = "\x1b[?1049h", b"\x1b[B"
PAINT = r"(?:\x1b\[[0-9;]*[mJK])*"   # what colours or clears the cells from a place, the padding's
PANE, CLIENT = "%1", "/dev/pts/7"   # what the binding's formats come to in this test's tmux
TERM = "xterm-256color"     # ... and the name of the client's terminal, of 256 colours


def header_tones(text):
    """The colour each frame in `text` fading the header writes it in."""
    return [tuple(map(int, m.groups()))
            for m in re.finditer(r"\x1b\[1;1H\x1b\[38;2;(\d+);(\d+);(\d+)m", text)]


def tone(seconds):
    """That colour `seconds` into the fade: black's text eased up out of its background."""
    return tuple(round(channel * motion.eased(seconds / motion.FADE))
                 for channel in bytes.fromhex(terminal.colour("text")))


def tmux_words(text):
    """A tmux line's words as tmux reads them: adjacent '...' (literal), "..." (backslashes
    taken out) and bare runs join into one word."""
    part = re.compile(r"'([^']*)'|\"((?:\\.|[^\"\\])*)\"|([^'\"\s]+)")
    return ["".join(m[1] if m[1] is not None else re.sub(r"\\(.)", r"\1", m[2])
                    if m[2] is not None else m[3] for m in part.finditer(word))
            for word in re.findall(r"(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|[^'\"\s])+", text)]


def popup_flags(popup):
    """A `display-popup`'s flags, each to its value (True for one that takes none)."""
    flags, words = {}, iter(popup[:-1])
    for word in words:
        flags[word] = True if word in ("-B", "-C", "-E") else next(words)
    return flags


class FakeTmux:
    """A throwaway HOME whose tmux is the fake, agentkit's tmux.conf written into it."""

    def __init__(self, case, version="tmux 3.5a", shim=False, path_entry=None):
        """`shim`: a seat's PATH, ak's tmux shim ahead of tmux, the shim saying it ran."""
        home = tempfile.TemporaryDirectory(prefix="popup-floats-")
        case.addCleanup(home.cleanup)
        self.case, self.root, self.opened, self.term = case, Path(home.name), 0, TERM
        found = re.search(r"(\d+)\.(\d+)", version)
        self.floats = bool(found and (int(found[1]), int(found[2])) >= orch.FLOATS)
        # the client the key is pressed on: a process started with no NO_COLOR or COLORTERM
        client = subprocess.Popen(["sleep", "600"], env={})
        case.addCleanup(client.wait)
        case.addCleanup(client.kill)
        self.client = str(client.pid)
        if path_entry and "current" in path_entry:
            tools = self.root / "install" / "tools"
            tools.mkdir(parents=True)
            (self.root / "current").symlink_to(tools, target_is_directory=True)
            bin_dir = tools.parent / "bin"
            bin_dir.mkdir()
            entry = path_entry.format(root=self.root)
        elif path_entry and "toolchain-" in path_entry:
            (self.root / "tools" / os.fsdecode(b"toolchain-\xe9")).mkdir(parents=True)
            bin_dir = self.root / "tools" / "bin"
            bin_dir.mkdir()
            entry = path_entry.format(root=self.root)
        else:
            bin_dir = self.root / "bin"
            bin_dir.mkdir()
            entry = path_entry or str(bin_dir)
        self.tmux = tmux = bin_dir / "tmux"
        tmux.write_text(FAKE_TMUX)
        tmux.chmod(0o755)
        path = [entry, os.environ.get("PATH", "")]
        self.shimmed = self.root / "shimmed"
        if shim:
            folder = self.root / ".agentkit" / "bin"      # `guard.shim_dir` under this HOME
            folder.mkdir(parents=True)
            (folder / "tmux").write_text(
                f'#!/bin/sh\necho "$*" >> {shlex.quote(str(self.shimmed))}\n'
                f'exec {shlex.quote(str(tmux))} "$@"\n')
            (folder / "tmux").chmod(0o755)
            path.insert(0, str(folder))
        standin = self.root / "standin.py"
        standin.write_text(STANDIN)
        self.pane, self.log = self.root / "pane.json", self.root / "popups.jsonl"
        self.env = {**os.environ, "HOME": str(self.root), "FAKE_TMUX_VERSION": version,
                    "PATH": os.pathsep.join(path), "STANDIN_TMUX": str(tmux), "STANDIN_DIM": DIM,
                    "FAKE_TMUX_PANE": str(self.pane), "FAKE_TMUX_POPUPS": str(self.log)}
        was = Path.cwd()
        if path_entry:
            os.chdir(self.root)
        try:
            with patch.dict(os.environ, self.env), \
                    patch.object(config, "HOME", self.root / ".agentkit"), \
                    patch.object(config, "STATE", self.root / ".agentkit" / "state"), \
                    patch.object(orch, "popup_command",
                                 return_value=shlex.join([sys.executable, str(standin)])):
                for name in ("RUNS", "WT", "SECRETS", "TMP", "ENV", "WORK"):
                    self.case.enterContext(patch.object(config, name, self.root / name.lower()))
                self.lines = orch.tmux_conf().read_text().splitlines()
        finally:
            if path_entry:
                os.chdir(was)

    def branches(self):
        """(phone's, larger screen's) commands the binding runs."""
        bind = tmux_words(next(line for line in self.lines if line.startswith("bind-key m ")))
        self.case.assertEqual(bind[:4], ["bind-key", "m", "if-shell", "-F"])
        return bind[5], bind[6]

    def popups(self):
        """What each `display-popup` so far asked for."""
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def options(self):
        return json.loads(self.pane.read_text()) if self.pane.exists() else {}

    def start(self, small=False, end="exit", cwd=None):
        """`Ctrl-b m` on a client that is a phone (`small`) or not, as tmux runs it: the job its
        `run-shell -b` starts, or on an older tmux the command its `run-shell -C` runs inside
        tmux, with the pane and the client expanded into it, and where the popup will say what it
        saw.  `end` is how the popup comes down: its menu ending (`exit`), a crash (`crash`), or a
        kill (`kill`, at `down`) -- what `display-popup -C` and a client going do to it as well."""
        self.opened += 1
        saw = self.root / f"saw-{self.opened}.json"
        run = tmux_words(self.branches()[0 if small else 1])
        if self.floats:
            self.case.assertEqual(run[:2], ["run-shell", "-b"])
        else:
            self.case.assertEqual(run[:2], ["run-shell", "-C"])

        def expand(match):
            if match[2]:
                return self.term.replace(match[2], re.sub(r"\\(.)", r"\1", match[3]))
            return {"pane_id": PANE, "client_name": CLIENT,
                    "q:client_termname": self.term, "client_pid": self.client}.get(match[1], "#")
        expanded = re.sub(r"##|#\{(pane_id|client_name|q:client_termname|client_pid)\}"
                          r"|#\{s/([^/]+)/([^/]+)/:client_termname\}", expand, run[2])
        argv = (["sh", "-c", expanded] if self.floats
                else [str(self.tmux), *tmux_words(expanded)])
        job = subprocess.Popen(argv, start_new_session=True, cwd=cwd,
                               stderr=subprocess.DEVNULL,       # as `run-shell` has it
                               env={**self.env, "STANDIN_SAW": str(saw), "STANDIN_END": end})
        self.case.addCleanup(lambda: job.poll() is None and os.killpg(job.pid, signal.SIGKILL))
        return job, saw

    def seen(self, saw):
        """What a popup `start` began saw, once it has said."""
        deadline = time.monotonic() + 15
        while not saw.exists():
            self.case.assertLess(time.monotonic(), deadline, "the popup never said what it saw")
            time.sleep(0.02)
        seen = json.loads(saw.read_text())
        self.case.addCleanup(self._gone, seen["pid"])
        return seen

    def open(self, small=False, end="exit", cwd=None):
        job, saw = self.start(small, end, cwd=cwd)
        return job, self.seen(saw)

    @staticmethod
    def _gone(pid):
        try:
            os.kill(pid, signal.SIGKILL)      # a stand-in of this test's, left waiting
        except ProcessLookupError:
            pass

    def down(self, job, seen, end="exit"):
        """The popup `open` began comes down, and its job ends."""
        if end == "kill":
            os.kill(seen["pid"], signal.SIGKILL)
        self.case.assertEqual(job.wait(15), 0)   # nothing for tmux to show over the pane

    def press(self, small=False, end="exit", cwd=None):
        job, seen = self.open(small, end, cwd=cwd)
        self.down(job, seen, end)
        return seen


class TheBinding(unittest.TestCase):
    def test_it_asks_for_a_rounded_border_the_title_and_padding_but_on_a_phone(self):
        tmux = FakeTmux(self)
        tmux.press(small=True)
        tmux.press()
        phone, larger = (popup_flags(popup) for popup in tmux.popups())
        for flags in (phone, larger):
            self.assertEqual(flags["-b"], "rounded")
            self.assertEqual(flags["-S"], BORDER)
            self.assertEqual(flags["-T"], " agentkit ")
            self.assertIs(flags["-E"], True)
            self.assertEqual((flags["-c"], flags["-t"]), (CLIENT, PANE))
        self.assertEqual((phone["-w"], phone["-h"]), ("100%", "100%"))
        handed = [[popup[at + 1] for at, word in enumerate(popup[:-1]) if word == "-e"]
                  for popup in tmux.popups()]
        swaps = [next(e.split("=", 1)[1] for e in env if e.startswith(f"{orch.POPUP_SWAP_ENV}=")) for env in handed]
        self.assertEqual((len(set(swaps)), {Path(p).parent for p in swaps}, any(Path(p).exists() for p in swaps)),
                         (2, {tmux.root / "tmp"}, False))
        names = (f"{terminal.TERM_ENV}={TERM}", f"{terminal.PID_ENV}={tmux.client}",
                 f"{orch.CLIENT_ENV}={CLIENT}", f"{terminal.BACKGROUND_ENV}=dark")
        self.assertEqual(handed, [[*names, f"{orch.POPUP_SWAP_ENV}={swaps[0]}"],
                                  [*names, f"{orch.POPUP_SWAP_ENV}={swaps[1]}", f"{terminal.PAD_ENV}=1"]])
        self.assertNotIn("set-hook", "\n".join(tmux.lines))   # no other session is touched

    def test_its_colours_are_the_shades_kept_as_the_key_is_pressed(self):
        tmux = FakeTmux(self)       # the binding as written before a menu kept a light answer
        (tmux.root / ".agentkit" / "state" / themes.KEPT).write_text("light\n")
        tmux.env["STANDIN_DIM"] = white = f"fg=#{themes.ROLES['dim'][themes.WHITE]}"
        seen = tmux.press()
        self.assertNotEqual(white, DIM)
        self.assertEqual(popup_flags(tmux.popups()[0])["-S"],
                         f"fg=#{themes.ROLES['border'][themes.WHITE]}")
        self.assertEqual(seen["background"], "light")
        self.assertEqual(seen["styles"], dict.fromkeys(STYLES, white))

    def test_below_256_colours_its_border_alone_is_plain(self):
        tmux = FakeTmux(self)       # a menu kept a colour the look reads on
        (tmux.root / ".agentkit" / "state" / themes.KEPT).write_text("dark 203040\n")
        seen = []
        for term in (TERM, "xterm"):        # the second's entry counts eight
            tmux.term = term
            seen.append(tmux.press())
        wide, eight = tmux.popups()
        self.assertEqual([pair for pair in zip(wide, eight) if pair[0] != pair[1]
                          and not pair[0].startswith(f"{orch.POPUP_SWAP_ENV}=")],
                         [(popup_flags(wide)["-S"], "fg=terminal,bg=terminal"),
                          (f"{terminal.TERM_ENV}={TERM}", f"{terminal.TERM_ENV}=xterm")])
        self.assertIn(f"{terminal.BACKGROUND_ENV}=203040", eight)     # what its menu is drawn on
        self.assertEqual([saw["term"] for saw in seen], [TERM, "xterm"])
        self.assertEqual(seen[0]["styles"], seen[1]["styles"])     # the pane, every client's

    def test_its_client_s_name_terminal_and_colour_reach_no_server_a_tmux_command_starts(self):
        handed = {orch.CLIENT_ENV: CLIENT, orch.POPUP_SWAP_ENV: "/tmp/s", orch.POPUP_REATTACH_ENV: "/tmp/r",
                  warm.RELEASE_ENV: "9", terminal.TERM_ENV: TERM, terminal.PID_ENV: "4321",
                  terminal.BACKGROUND_ENV: "203040"}
        with patch.dict(os.environ, {**handed, "TMUX": "/tmp/acme,1,0"}):
            for client in (False, True):
                self.assertFalse(set(handed) & set(orch.tmux_env(client)))

    def test_it_runs_tmux_itself_never_the_shim_a_seat_s_path_starts_with(self):
        tmux = FakeTmux(self, shim=True)
        seen = tmux.press()
        self.assertEqual(seen["styles"], dict.fromkeys(STYLES, DIM))
        self.assertEqual(len(tmux.popups()), 1)
        self.assertEqual(tmux.options(), {})
        self.assertFalse(tmux.shimmed.exists())

    def test_a_tmux_without_them_gets_the_plain_popup_and_no_word_about_it(self):
        tmux = FakeTmux(self, version="tmux 3.2a", shim=True)
        tmux.env["STANDIN_DIM"] = ""
        for small in (True, False):
            seen = tmux.press(small=small)
            self.assertEqual(seen["styles"], dict.fromkeys(STYLES, ""))
            self.assertIsNone(seen["padding"])
            self.assertEqual((seen["term"], seen["client"]), (TERM, tmux.client))
            self.assertEqual(seen["background"], "dark")
        phone, larger = (popup_flags(popup) for popup in tmux.popups())
        for flags in (phone, larger):
            self.assertIs(flags["-E"], True)
            self.assertFalse({"-b", "-S", "-s", "-T", "-e"} & set(flags), flags)
        self.assertEqual((phone["-w"], phone["-h"]), ("100%", "100%"))
        self.assertEqual((larger["-w"], larger["-h"]), ("80%", "70%"))
        kept = tmux.root / ".agentkit" / "state" / themes.KEPT
        kept.write_text("dark 203040\n")
        self.assertEqual(tmux.press()["background"], "203040")
        for text, expected in (("light 808080\n", "light"), ("dark\n", "dark")):
            kept.write_text(text)
            self.assertEqual(tmux.press()["background"], expected)
        self.assertEqual(len(tmux.popups()), 5)
        self.assertEqual(tmux.options(), {})
        self.assertFalse(tmux.shimmed.exists())
        self.assertNotIn("window-style", "\n".join(tmux.lines))
        self.assertNotIn("display-message", "\n".join(tmux.lines))

    def test_a_tmux_before_floats_found_on_a_relative_or_symlinked_path_still_opens(self):
        non_utf8 = "{root}/tools/" + os.fsdecode(b"toolchain-\xe9") + "/../bin"
        for entry in ("bin", "current/../bin", "{root}/current/../bin", non_utf8):
            with self.subTest(entry=entry):
                tmux = FakeTmux(self, version="tmux 3.2a", path_entry=entry)
                tmux.env["STANDIN_DIM"] = ""
                elsewhere = tmux.root / "elsewhere"
                elsewhere.mkdir()
                seen = tmux.press(cwd=elsewhere)
                self.assertEqual((seen["term"], seen["client"]), (TERM, tmux.client))


class ThePaneBehind(unittest.TestCase):
    def test_opening_dims_it_and_closing_puts_its_own_style_back_however_the_popup_goes(self):
        tmux = FakeTmux(self)
        for own in OWNS:
            tmux.pane.write_text(json.dumps(own))
            for small in (False, True):
                for end in ("exit", "crash", "kill"):
                    with self.subTest(own=own, small=small, end=end):
                        seen = tmux.press(small, end)
                        self.assertEqual(seen["styles"], dict.fromkeys(STYLES, DIM))
                        self.assertEqual(seen["padding"], None if small else "1")
                        self.assertEqual(seen["term"], TERM)
                        self.assertEqual(tmux.options(), own)   # exactly: nothing more, nothing less

    def test_it_stays_dim_until_the_last_popup_over_it_is_down_however_they_race(self):
        tmux = FakeTmux(self)
        for own in OWNS:
            tmux.pane.write_text(json.dumps(own))
            with self.subTest(own=own, race="opened in the same instant"):
                started = [tmux.start(end="kill"), tmux.start(small=True, end="kill")]
                first, second = ((job, tmux.seen(saw)) for job, saw in started)
                self.assertEqual(second[1]["styles"], dict.fromkeys(STYLES, DIM))
                # each popup dims it beside coming up, so the dim the second saw may be the
                # first's: both are up once both have counted themselves in
                deadline = time.monotonic() + 15
                while tmux.options().get("@ak_floats") != "2":
                    self.assertLess(time.monotonic(), deadline, "the second never counted in")
                    time.sleep(0.02)
                tmux.down(*first, end="kill")
                for name in STYLES:                             # the second is still up
                    self.assertEqual(tmux.options()[name], DIM)
                tmux.down(*second, end="kill")
                self.assertEqual(tmux.options(), own)
            with self.subTest(own=own, race="closed in the same instant"):
                both = [tmux.open(end="kill"), tmux.open(small=True, end="kill")]
                for _, seen in both:
                    os.kill(seen["pid"], signal.SIGKILL)
                for job, _ in both:
                    self.assertEqual(job.wait(15), 0)
                self.assertEqual(tmux.options(), own)


class Popup:
    """One overlay menu on a pty of its own, and what it wrote."""

    def __init__(self, case, padding=0, rows=30, cols=90, child=CHILD, held=False):
        """`held`: its clock still from its first frame until a key is read."""
        self.case = case
        fake = FakeTmux(case)
        self.master, self.slave = os.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = {key: value for key, value in fake.env.items()
               if key not in ("NO_COLOR", "COLUMNS", "LINES", "TMUX", "FAKE_TMUX_PANE",
                              terminal.PAD_ENV)}
        env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": "C.UTF-8",
                    "LC_ALL": "C.UTF-8", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
                    "FLOATS_REPO": str(REPO)})
        if padding:
            env[terminal.PAD_ENV] = str(padding)
        if held:
            env["FLOATS_HELD"] = "1"
        self.proc = subprocess.Popen([sys.executable, "-c", child], stdin=self.slave,
                                     stdout=self.slave, stderr=self.slave, env=env,
                                     start_new_session=True)
        self.output, self.lock = b"", threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        case.addCleanup(self.close)

    def _read(self):
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                self.output += chunk

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()          # this test's own child, and nothing else
        self.proc.wait(10)
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self.reader.join(5)

    def text(self):
        with self.lock:
            return self.output.decode("utf-8", "replace")

    def until(self, pattern, what, after=0, timeout=15):
        deadline = time.monotonic() + timeout
        while True:
            found = re.compile(pattern, re.S).search(self.text(), after)
            if found:
                return found
            self.case.assertLess(time.monotonic(), deadline,
                                 f"timed out waiting for {what}:\n{self.text()[-3000:]!r}")
            time.sleep(0.002)


class TheContent(unittest.TestCase):
    def test_it_fades_in_from_the_background_over_about_150_ms_and_is_then_as_drawn(self):
        popup = Popup(self)
        up = popup.until(r"\x1b\[1;1Hagentkit", "the header as drawn")
        text = popup.text()[:up.start()]
        # a frame each FRAME of the clock, from the background until FADE has passed and it is
        # as drawn; a draw between two frames shows the one before
        shown = [shown for shown, _ in itertools.groupby(header_tones(text))]
        tones = [tone(n * motion.FRAME) for n in range(math.ceil(motion.FADE / motion.FRAME))]
        # a channel on a half rounds either way as the clock's sum rounds the frame's moment
        self.assertEqual(len(shown), len(tones), shown)
        self.assertTrue(all(abs(got - want) <= 1 for frame, expected in zip(shown, tones)
                            for got, want in zip(frame, expected)), (shown, tones))
        self.assertNotIn("\x1b[Hagentkit", text)             # never first drawn as it is

    def test_a_key_pressed_while_it_fades_in_is_answered_within_100_ms(self):
        popup = Popup(self, held=True)
        popup.until(r"\x1b\[1;1H\x1b\[38;2;", "the first frame coming up")
        mark = len(popup.text())
        os.write(popup.master, DOWN)        # at the first frame's time: the clock is held there
        highlighted = r"›(?:\s|\x1b\[[0-9;]*m)*2(?:\s|\x1b\[[0-9;]*m)+seat-b"
        found = popup.until(highlighted, "seat-b highlighted", after=mark)
        # still coming up after it: the key was pressed during the fade, and did not end it --
        # read as it comes, for the pty may hand the frame over in pieces
        popup.until(r"\x1b\[\d+;1H\x1b\[38;2;", "the fade going on after it", after=found.start())
        # and the frame answering it, the header above, less than 100 ms into the fade
        self.assertLess(header_tones(popup.text()[:found.start()])[-1], tone(0.1))
        os.write(popup.master, b"\x1b")
        self.assertEqual(popup.proc.wait(15), 0, popup.text()[-2000:])

    def test_padded_it_draws_a_row_and_a_column_in_and_reads_a_click_back(self):
        rows, cols = 30, 90
        popup = Popup(self, padding=1, rows=rows, cols=cols)
        up = popup.until(rf"\x1b\[2;2H{PAINT}agentkit", "the header as drawn, a cell in")
        drawn = popup.text()[popup.text().index(TAKEN):up.end()]
        self.assertNotRegex(drawn, r"\x1b\[1;\d+H|\x1b\[\d+;1H")   # nothing on the padding
        seat = popup.until(r"\x1b\[(\d+);2H((?:(?!\x1b\[\d+;\d+H).)*seat-b)", "seat-b's row",
                           after=up.start())
        self.assertLessEqual(terminal.cells(terminal.ANSI.sub("", seat[2])), cols - 2)
        row = int(seat[1])
        os.write(popup.master, f"\x1b[<0;6;{row}M\x1b[<0;6;{row}m".encode())
        popup.until(r"<opened seat-b>", "seat-b opened by its click")
        self.assertEqual(popup.proc.wait(15), 0, popup.text()[-2000:])

    def test_padded_what_follows_a_typed_line_starts_a_column_in(self):
        popup = Popup(self, padding=1, child=LINE_CHILD)
        popup.until(rf"\x1b\[2;2H{PAINT}Name: ", "the question, a cell in")
        os.write(popup.master, b"taken\r")
        # the terminal echoes the Enter back to column 1; what is written next is in again
        popup.until(rf"taken\r\n{PAINT}\r\x1b\[2G{PAINT}<answered 'taken'>",
                    "the answer, a column in")
        self.assertEqual(popup.proc.wait(15), 0, popup.text()[-2000:])


if __name__ == "__main__":
    unittest.main()

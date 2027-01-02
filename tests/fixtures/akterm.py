"""A person's terminal for an answer-key test: ak run in a tmux pane of its own.

tmux is the terminal emulator, so what the pane shows is what a person would see, colours and
all, and keys reach the program as a person's would, through a terminal of the size asked for.
It is a server of its own, never ak's, and the program sees no TMUX variable: to ak it is the
terminal a person started it from.

    from fixtures.akbin import Home
    from fixtures.akterm import Terminal
    with Home() as home:
        menu = Terminal(home, size=(100, 40))
        menu.wait("esc leave")
        menu.keys("q")
"""

import re
import shlex
import sys
import tempfile
import time
from pathlib import Path

from .akbin import AK, REPO

SERVER = "agentkit-term"
TABS = {"Models": 0, "Machines": 1, "Settings": 2, "Notifications": 2}      # a row's tab too
KEPT = ".agentkit/state/background"     # where a menu keeps its terminal's answer, light or dark
# Every row is the program's.  The server outlives its last terminal, so the next one never
# meets it on its way out ("server exited unexpectedly"); the Home's close ends it.
CONF = "set -g status off\nset -g default-terminal xterm-256color\nset -g exit-empty off\n"
# The program's exit status goes to a file, and the pane then stays as the program left it:
# tmux's own `remain-on-exit` scrolls the screen a line to say the pane is dead.  The shell
# outlives a Ctrl-C that ends the program, whose SIGINT stays its default; the program gets ak's
# colours, which the Home's NO_COLOR turns off for its piped runs.
KEEP = 'trap : INT; env -u TMUX -u TMUX_PANE -u NO_COLOR "$@"; echo $? >"$0"; exec sleep 86400'
# A page of Python ak's menu by itself, as the menu runs one: painted, on a keyboard it has taken.
PAGE = """import inspect, sys
sys.path.insert(0, {repo!r})
from contextlib import closing
from agentkit import config, menu, terminal
terminal.screens()
with closing(terminal.Keyboard()) as keyboard:
    if keyboard.take():
        terminal.sense()
    show = getattr(menu, {page!r})
    show(config.load(), *([keyboard] if "keyboard" in inspect.signature(show).parameters else ()))
"""


def forget(home):
    """Nothing kept of any terminal's background, as where no menu has asked yet: black."""
    (home.path / KEPT).unlink(missing_ok=True)


class Terminal:
    """`args` run after `program`, by default the one `AK_BIN` names; `env` adds to its
    environment.  `page` names a page of ak's menu (agentkit/menu.py) to run by itself instead,
    over the Home's config: one no row opens."""

    def __init__(self, home, *args, size=(100, 40), env=None, program=AK, page=None):
        if page:
            program, args = sys.executable, ("-c", PAGE.format(repo=str(REPO), page=page))
        self.home = home
        conf = home.root / "terminal.conf"
        conf.write_text(CONF)
        self.status = Path(tempfile.mkdtemp("-terminal", dir=home.root)) / "status"   # its own
        command = shlex.join(["sh", "-c", KEEP, str(self.status),
                              *(f"{key}={value}" for key, value in (env or {}).items()),
                              program, *args])
        done = home.tmux("-f", str(conf), "new-session", "-d", "-x", str(size[0]),
                         "-y", str(size[1]), "-c", str(home.path), "-P", "-F", "#{pane_id}",
                         command, server=SERVER)
        assert done.code == 0, done.err
        self.pane = done.out.strip()

    def keys(self, *keys):
        """Press keys by tmux's names for them: `Down`, `Enter`, `Escape`, `C-c`, `q`."""
        self._ask("send-keys", "-t", self.pane, *keys)

    def type(self, text):
        """Type text as it is, a character at a time."""
        self._ask("send-keys", "-t", self.pane, "-l", text)

    def open(self, page):
        """Open `page` from the main screen by its row on `c`: the wheel to its tab's last row,
        then ↑ to the page of that name.  The terminal has room for a line under the lit one."""
        def last(screen):        # no row under it, nor a count of those below, nor a folded
            if "esc back" in screen:      # model's own lines, which may fill the page over both
                row, under = lit(screen), r"^  (?!Version)([A-Z]|(. \d+ more  )?[↓v] \d+ more|  orchestrates )"
                # Settings says none of these where a short screen cuts it, its last row its page's
                if row and (row[1] == page if page in TABS else
                            not re.search(under, screen[row.end():], re.M)):
                    return row
                self.type("\033[<65;4;5M" * 50)

        def moved(screen):       # another row lit, or one whose label is above the page: none,
            now = name(screen)   # as part way through a draw, so that one is read twice
            return now != at and (now or screen == self.screen())

        lit = lambda screen: re.search(r"^[›>] (.+?)(?:  .*)?$", screen, re.M)
        name = lambda screen: (row := lit(screen)) and row[1]
        self.wait("esc leave")
        self.keys("c", *["Tab"] * TABS.get(page, 0))
        if page in TABS and page != "Notifications":
            return
        at = name(self.wait(last))
        while at != page:
            self.keys("Up")
            at = name(self.wait(moved))
        self.keys("Enter")

    def drop(self, harness):
        """On `c`, a click on `harness`'s name, and the screen once its models' list is open."""
        heads = lambda screen: [row.rstrip(" ›>") for row in screen.splitlines()]
        at = self.wait(lambda screen: harness in heads(screen))
        self.type("\033[<0;1;{0}M\033[<0;1;{0}m".format(heads(at).index(harness) + 1))
        return self.wait("⏎ close the list")

    def press(self, seat, option):
        """Click `option` of the row of `seat` on the main screen: a row pointed at shows its."""
        row_of = re.compile(rf"[›> ] +\d+ [■# ] {re.escape(seat)}")
        def shown(screen):
            at, row = next(((at, row) for at, row in enumerate(screen.splitlines(), 1)
                            if row_of.match(row)), (0, ""))
            if at and option not in row:
                self.type(f"\033[<35;9;{at}M")
            return option in row

        rows = self.wait(shown).splitlines()
        at = next(at for at, row in enumerate(rows) if row_of.match(row))
        place = f"{rows[at].index(option) + 1};{at + 1}"
        self.type(f"\033[<0;{place}M\033[<0;{place}m")

    def tick(self, *words):
        """Opens the list of the effort the keys are on, turns each of `words` in it and closes it,
        each key once the last is drawn: one typed at a long save is let go (menu._saving)."""
        def listed(screen):         # [mark, word] a row, once the box is drawn to its end
            return "└" in screen and [re.sub(r"[][]", " ", line.split("│")[1]).split()
                                      for line in screen.split("\n") if line.count("│") == 2]
        self.keys("Space")
        rows = listed(self.wait(listed))
        at = next(n for n, (mark, _) in enumerate(rows) if mark in "■●")     # the first on is lit
        for word in words:
            to = [name for _, name in rows].index(word)
            self.keys(*["Down" if to > at else "Up"] * abs(to - at), "Space")
            rows, at = listed(self.wait(lambda screen: listed(screen) not in (False, rows))), to
        self.keys("Escape")
        self.wait(lambda screen: "│" not in screen)

    def offers(self):
        """What `+` on `Subscriptions` offers, its first lit."""
        self.keys("+")
        shown = self.wait(find := re.compile(r"^[›>] Add(  .*?)\n *\n", re.M | re.S).search)
        return re.split(r"\s{2,}", re.sub(r"[][]", " ", find(shown)[1]).strip())

    def add(self, name):
        """Picks `name` of what `+` on `Subscriptions` offers, whichever a failed one left lit."""
        offered = self.offers()
        self.keys(*["Right"] * offered.index(name), "Enter")

    def resize(self, width, height):
        self._ask("resize-window", "-t", self.pane, "-x", str(width), "-y", str(height))

    def screen(self, colours=False, copied=False, blank=False):
        """What the terminal shows now; `colours` keeps the escape sequences that draw them,
        `copied` reads it as a person's selection copies it, a line the terminal wrapped whole,
        and `blank` keeps the blank cells at each line's end."""
        return self._ask("capture-pane", "-p", *(["-e"] if colours else []),
                         *(["-J"] if copied else []), *(["-N"] if blank else []), "-t", self.pane)

    def wait(self, shown, bound=30):
        """The screen once it shows that text, or that test of it holds; the program draws when
        it is ready, and a test that reads earlier reads nothing.  tmux may be read part way
        through a draw, so what a test asserts of the screen belongs in the test it waits for."""
        test = shown if callable(shown) else (lambda screen: shown in screen)
        deadline = time.monotonic() + bound
        while True:
            screen = self.screen()
            if test(screen):
                return screen
            if time.monotonic() > deadline:
                raise AssertionError(f"the terminal never showed {shown!r}; it shows:\n{screen}")
            time.sleep(0.05)

    def program(self):
        """The program's pid, one through a restart: the child of the terminal's shell that waits
        on it."""
        for proc in Path("/proc").iterdir():
            try:
                parent = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1])
                argv = (Path("/proc") / str(parent) / "cmdline").read_bytes().split(b"\0")
            except (ValueError, OSError, IndexError):
                continue
            if argv[2:3] == [KEEP.encode()] and argv[3:4] == [str(self.status).encode()]:
                return int(proc.name)
        raise AssertionError(f"no program runs in {self.pane}")

    def exit_code(self, bound=30):
        """The program's exit status once it has ended."""
        deadline = time.monotonic() + bound
        while True:
            status = self.status.read_text() if self.status.exists() else ""
            if status.endswith("\n"):
                return int(status)
            if time.monotonic() > deadline:
                raise AssertionError(f"still running after {bound} s:\n{self.screen()}")
            time.sleep(0.05)

    def _ask(self, *args):
        done = self.home.tmux(*args, server=SERVER)
        assert done.code == 0, done.err
        return done.out


def models_page(case, home, seat, size=(100, 30), env=None, menu="esc leave"):
    """The main screen's terminal, `models` pressed on the row of `seat` once it shows `menu`
    (`Terminal.wait`'s `shown`), ended at `case`'s cleanup."""
    term = Terminal(home, size=size, env=env)
    case.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
    term.wait(menu)
    term.press(seat, "models")
    return term

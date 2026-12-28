"""`n` makes the new seat's row, where its name is typed, and Tab there shows the selectors;
Enter takes each default.

Each test runs `menu.loop` in a child process on a pty of its own, with the seat listing, the
usage rows, the meters and the probe faked, and the create step reduced to a line saying what
it was handed.  The dry run keeps all of those real, the tmux listing and the usage collection
too, over a usage cache every provider was asked for just now; only the launch, the harness's
command and whether its program is installed are faked.  No real tmux or adapter is asked anything -- a `tmux` on PATH
writes down each call, and the adapters are an empty directory -- and nothing starts a session;
the only process signalled is the test's own child.  `NewRow` draws the row in this process.
"""

import copy
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from tests.fixtures.draws import draws
from agentkit import config, menu, staffing, terminal, worker

SHIPPED = tomllib.loads((REPO / "config.default.toml").read_text())
CHILD = r"""
import json, os, sys
sys.path.insert(0, os.environ["SCREEN_REPO"])
from agentkit import config, menu, motion, orch
motion.FADE = 0     # each page as drawn from its first frame: test_page_comes_up.py's
motion.Clock.light = lambda clock, now, moves: None    # nothing fading: test_highlight_glows.py's

def refused(*args, **kwargs):
    raise AssertionError("refused: nothing here launches")

def create(cfg, name, cwd, *args, selection=None, **kwargs):
    model, _, workers, reviewers = selection[1][:4]
    config.save_session(cfg, name, model, workers, {"reviewers": reviewers})
    print(f"<created {name} {model} {','.join(workers)} {','.join(reviewers)}>", flush=True)
    return ["fake"]

def open_session(cfg, session, dry_run, **_kw):
    print(f"<opened {session['name']}>", flush=True)

orch.launch = refused
orch.CHARACTERS = ("new",)          # a seat nobody named is `new` here
orch.fresh_command = lambda cfg, name, seat=None, account=None, **_kw: (["harness"], None)
config.harness_present = lambda harness, *_a, **_kw: True   # whatever programs the host has
dry_run = os.environ["SCREEN_DRY_RUN"] == "1"
if not dry_run:     # a dry run keeps the real listing, rows, probe, notices, create and open
    orch.sessions = lambda: []
    orch.held_names = lambda: set()
    menu.usage.collect = lambda cfg, **kwargs: json.loads(os.environ["SCREEN_PROVIDERS"])
    orch.job_notices = lambda: []
    orch.listing = lambda reconcile=True: []
    menu.usage_lines = lambda cfg, width, **_kw: []
    menu.Live.probe = lambda self, now=None: False
    orch.create, menu.open_session = create, open_session
sys.exit(menu.loop(config.load(), dry_run=dry_run))
"""
RIGHT, LEFT = b"\x1b[C", b"\x1b[D"
UP, DOWN, ENTER, ESC, SPACE, TAB = b"\x1b[A", b"\x1b[B", b"\r", b"\x1b", b" ", b"\t"
SPENT = {"anthropic": {"meters": [{"name": "weekly_all", "used": 100, "exhausted": True,
                                   "resets_at": time.time() + 3 * 86400}]}}
# every provider at 100%, openai's week with no reset anybody knows
EVERYTHING_SPENT = {**{name: {"meters": [{"name": "weekly_all", "used": 100,
                                          "resets_at": time.time() + 86400}]}
                       for name in ("anthropic", "meta", "xai", "google", "mimo")},
                    "openai": {"meters": [{"name": "weekly_all", "used": 100}]}}


class Screen:
    """One child menu on a pty: what it wrote so far, and keys sent to it."""

    def __init__(self, case, providers=None, dry_run=False, rows=40, cols=100, models="", reviewers=None):
        self.case = case
        home = tempfile.TemporaryDirectory(prefix="new-session-screen-")
        case.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.tmux_calls = self.home / "tmux-calls"
        tmux = self.home / "bin" / "tmux"
        tmux.parent.mkdir()
        # each call ended by a NUL, as a format's own newline does not end one
        tmux.write_text(f'#!/bin/sh\nprintf "%s\\0" "$*" >> {shlex.quote(str(self.tmux_calls))}\n'
                        'exit 1\n')
        tmux.chmod(0o755)
        (self.home / "adapters").mkdir()
        (self.home / ".agentkit" / "state").mkdir(parents=True)
        text = (REPO / "config.default.toml").read_text() + "\n" + models
        if reviewers is not None:
            text = text.replace("\n[defaults]\n", "\n[defaults]\nreviewers = "
                                + json.dumps(reviewers) + "\n")
        (self.home / ".agentkit" / "config.toml").write_text(text)
        if dry_run:     # every provider asked just now, so neither a read nor a probe asks again
            now, state = time.time(), self.home / ".agentkit" / "state"
            for name in EVERYTHING_SPENT:
                (state / f"{name}-probe.lock").write_text(repr(now))
            self.meters(providers or {})
        self.master, self.slave = os.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = {key: value for key, value in os.environ.items()
               if key not in ("NO_COLOR", "COLORTERM", "COLUMNS", "LINES", "TMUX")}
        env.update({"HOME": home.name, "PATH": f"{tmux.parent}:{os.environ['PATH']}",
                    "TERM": "xterm-256color", "LANG": "C.UTF-8",
                    "LC_ALL": "C.UTF-8", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
                    "AGENTKIT_ADAPTER_DIR": str(self.home / "adapters"),
                    "SCREEN_REPO": str(REPO), "SCREEN_PROVIDERS": json.dumps(providers or {}),
                    "SCREEN_DRY_RUN": "1" if dry_run else "0"})
        self.proc = subprocess.Popen([sys.executable, "-c", CHILD], stdin=self.slave,
                                     stdout=self.slave, stderr=self.slave, env=env,
                                     start_new_session=True)
        self.output, self.lock = b"", threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        case.addCleanup(self.close)

    def meters(self, providers):
        """The usage cache as read just now: `providers`' readings, no meters for the rest."""
        cache = self.home / ".agentkit" / "state" / "usage.json"
        cache.with_suffix(".new").write_text(json.dumps({"fetched_at": time.time(), "providers": {
            name: {"meters": [], **providers.get(name, {}), "resets": 0}
            for name in EVERYTHING_SPENT}}))
        cache.with_suffix(".new").replace(cache)

    def _read(self):
        while True:
            try:
                chunk = os.read(self.master, 4096)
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

    def until(self, ready, what, timeout=15):
        deadline = time.monotonic() + timeout
        while True:
            found = ready(self.text())
            if found:
                return found
            self.case.assertLess(time.monotonic(), deadline,
                                 f"timed out waiting for {what}:\n{self.text()[-3000:]!r}")
            time.sleep(0.02)

    def saw(self, *texts):
        return self.until(lambda text: all(t in text for t in texts) and text, " & ".join(texts))

    def drawn(self, marker, where=None, after=0):
        """The lines of the last whole screen drawn with `marker` on it; row 1 first."""
        def ready(text):
            for part in draws(text, after):
                if "\x1b[J" not in part:
                    continue                  # still being written, or a frame printed once
                lines = [terminal.ANSI.sub("", line).rstrip("\r")
                         for line in part.split("\x1b[J")[0].split("\n")[:-1]]
                if any(marker in line for line in lines):
                    return lines if where is None or where(lines) else None
            return None
        return self.until(ready, f"a screen with {marker!r}")

    def picker(self, where=None, after=0):
        # its title, and the marks under it
        return self.drawn("agentkit · new session", lambda lines: any(map(marks, lines))
                          and (where is None or where(lines)), after)

    def menu(self, after=0):
        return self.drawn("esc leave", after=after)

    def born(self, after=0):
        return self.drawn("tab models", after=after)

    def models(self):
        self.send(b"n")
        self.born()
        self.send(TAB)

    def start(self):
        """Enter starts the seat with the marks shown."""
        self.send(ENTER)

    def send(self, keys):
        os.write(self.master, keys)

    def leave(self):
        self.send(b"\x1b")
        self.case.assertEqual(self.proc.wait(15), 0, self.text()[-3000:])


def highlighted(lines):
    return next(line for line in lines if line.startswith("›"))


def models(lines):
    return [line for line in lines if any(mark in line for mark in "●○■□")]


def marks(line):
    return "".join(char for char in line if char in "●○■□")


def full(name):
    """The name a shipped model's row shows it by (config.model_name)."""
    return config.model_name(SHIPPED, name)


class NewSessionScreen(unittest.TestCase):
    def test_n_then_enter_starts_a_session_with_the_defaults(self):
        screen = Screen(self)
        screen.menu()
        screen.models()
        lines = screen.picker()
        self.assertTrue(lines[0].startswith("agentkit · new session"), lines)
        self.assertIn(full("fable"), highlighted(lines))          # the cursor starts on the first
        self.assertEqual(lines[2].split(), ["orchestrates", "builds", "reviews"])
        self.assertEqual(len(models(lines)), 7)
        self.assertEqual(marks(next(line for line in lines if full("opus") in line)), "●■■")
        self.assertEqual([row[2:].split("  ")[0] for row in models(lines) if marks(row)[1] == "■"],
                         [full("opus"), full("astra")])
        self.assertEqual([line for line in lines[3:-2]
                          if line and not line.startswith((" ", "›"))],
                         ["Claude Code", "Codex", "Muse Code", "Grok Build", "Antigravity", "OpenCode"])
        self.assertTrue(lines[-1].startswith("  ↑↓←→ move   ␣ mark   ⏎ start   esc back"))
        screen.start()
        screen.saw("<created new opus opus,astra opus,astra>", "<opened new>")
        screen.menu(after=screen.text().index("<opened new>"))
        screen.leave()

    def test_down_and_space_change_the_orchestrator(self):
        screen = Screen(self)
        screen.menu()
        screen.models()
        screen.picker()
        screen.send(DOWN * 2)
        screen.picker(lambda lines: full("astra") in highlighted(lines))
        screen.send(SPACE)
        lines = screen.picker(lambda lines: full("astra") in highlighted(lines)
                              and marks(highlighted(lines))[0] == "●")
        self.assertEqual([row for row in models(lines) if "●" in row],
                         [highlighted(lines)])                         # one choice, moved
        screen.start()
        screen.saw("<created new astra opus,astra opus,astra>")
        screen.leave()

    def test_all_workers_may_be_toggled_off(self):
        screen = Screen(self)
        screen.menu()
        screen.models()
        screen.picker()
        screen.send(DOWN + RIGHT * 2 + SPACE)  # past Opus's orch effort, its executor mark
        screen.picker(lambda lines: marks(highlighted(lines)) == "●□■")
        mark = len(screen.text())
        screen.send(DOWN + SPACE)              # Astra, the last executor, may go too
        lines = screen.picker(lambda lines: marks(highlighted(lines)) == "○□■",
                              after=mark)
        self.assertEqual(marks(next(line for line in lines if full("opus") in line)), "●□■")
        # A click chooses Spark's executor mark even with the cursor in the orch column.
        screen.send(LEFT)
        row = next(number for number, line in enumerate(lines, 1) if full("spark") in line)
        col = lines[2].index("builds") + 2
        screen.send(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode())
        screen.picker(lambda lines: full("spark") in highlighted(lines)
                      and marks(highlighted(lines))[1] == "■")
        screen.start()
        screen.saw("<created new opus spark opus,astra>")
        screen.leave()

    def test_a_spent_model_reads_dim_and_keeps_all_its_marks(self):
        screen = Screen(self, providers=SPENT)
        screen.menu()
        mark = len(screen.text())
        screen.models()
        lines = screen.picker()
        opus = [row for row in lines if full("opus") in row]
        self.assertEqual(len(opus), 1)
        self.assertEqual(marks(opus[0]), "●■■")
        self.assertRegex(screen.text()[mark:], r"\x1b\[[0-9;]*m" + re.escape(full("opus")))
        self.assertEqual(marks(next(line for line in lines if full("astra") in line)), "○■■")
        # Opus stays marked alongside Astra so the new session and [defaults] keep both.
        screen.start()
        screen.saw("<created new opus opus,astra opus,astra>")
        screen.leave()

    def test_with_everything_spent_the_row_keeps_its_marks_and_marks_move_it(self):
        screen = Screen(self, providers=EVERYTHING_SPENT)
        screen.menu()
        screen.models()
        lines = screen.picker()
        # the row's crew, as it would launch: every marked model stays marked
        self.assertEqual([marks(row) for row in lines if "●" in row or "■" in row], ["●■■", "○■■"])
        # a week at 100% whose reset nobody knows is spent all the same, only with no time
        self.assertRegex(screen.text(), r"\x1b\[[0-9;]*m" + re.escape(full("astra")))
        screen.send(SPACE)                         # Fable, the first, orchestrates
        screen.send(RIGHT * 2 + DOWN + SPACE)      # Opus no longer builds
        screen.send(DOWN + SPACE)                  # Astra no longer builds
        screen.send(RIGHT + UP + SPACE)            # Opus no longer reviews
        screen.picker(lambda lines: full("opus") in highlighted(lines)
                      and marks(highlighted(lines)) == "○□□")
        screen.start()
        screen.saw("<created new fable  astra>")
        self.assertEqual(json.loads((screen.home / ".agentkit/state/session-new.json")
                                    .read_text())["workers"], [])
        screen.leave()
        self.assertEqual(screen.text().count("<created"), 1)

    def test_a_long_model_name_is_cut_and_every_line_fits_a_phone(self):
        long = "m" * 40       # the model's id, the name its row shows
        screen = Screen(self, providers=SPENT, cols=40, models='[models.long]\nharness = "codex"\n'
                        f'model = "{long}"\neffort = "xhigh"\nprovider = "openai"\n')
        screen.menu()
        screen.models()
        lines = screen.picker()
        self.assertEqual(len([line for line in lines if "mmm…" in line]), 1)
        self.assertEqual([line for line in lines if terminal.cells(line) > 40], [])
        mark = len(screen.text())
        screen.send(ESC)
        screen.born(after=mark)               # back on the row, its name as typed
        mark = len(screen.text())
        screen.send(ESC)
        screen.menu(after=mark)
        screen.leave()

    def test_esc_goes_back_and_creates_nothing(self):
        screen = Screen(self)
        screen.menu()
        screen.models()
        screen.picker()
        mark = len(screen.text())
        screen.send(ESC)
        screen.born(after=mark)
        mark = len(screen.text())
        screen.send(ESC)
        screen.menu(after=mark)
        screen.leave()
        self.assertNotIn("<created", screen.text())

    def test_the_dry_run_shows_the_same_screen_and_creates_no_session(self):
        screen = Screen(self, providers=SPENT, dry_run=True)
        screen.menu()
        screen.models()
        lines = screen.picker()
        self.assertTrue(lines[0].startswith("agentkit · new session"), lines)
        self.assertEqual(marks(next(line for line in lines if full("opus") in line)), "●■■")
        self.assertEqual(marks(next(line for line in lines if full("astra") in line)), "○■■")
        screen.send(DOWN * 2 + RIGHT * 4 + DOWN + SPACE)
        screen.start()
        text = screen.saw("would attach new")
        screen.menu(after=text.index("would attach new"))
        screen.leave()
        self.assertEqual(list(screen.home.rglob("session-*.json")), [])
        calls = screen.tmux_calls.read_text().split("\0")[:-1]
        self.assertTrue(calls)                      # the real listing asked, and only listed
        self.assertEqual([call for call in calls if "list-sessions" not in call.split()], [])
        self.assertIn("would start new: opus, workers opus astra", screen.text())
        self.assertNotIn("Traceback", screen.text())

    def test_the_new_row_reads_out_of_usage_as_the_meters_over_it_do(self):
        # its probe held: a read in the background would write over the meters put here
        with patch(__name__ + ".CHILD", CHILD.replace(
                "sys.exit(", "menu.Live.probe = lambda self, now=None: False\nsys.exit(")):
            screen = Screen(self, providers=SPENT, dry_run=True, cols=40)
        screen.menu()
        screen.send(b"n")
        def said(lines):        # on a phone under its row
            return lines[lines.index(highlighted(lines)) + 1].strip()
        self.assertEqual(said(screen.born()), "○ out of usage")
        for used, state in ((40, "new"), (100, "○ out of usage")):
            mark = len(screen.text())
            screen.meters({"anthropic": {"meters": [{"name": "weekly_all", "used": used}]}})
            screen.send(b"x")             # typed into its name, so it is drawn again
            screen.drawn("tab models", lambda lines: said(lines) == state, mark)
        screen.start()
        screen.saw("would start xx: opus")
        screen.leave()


def week(used, **extra):
    """A login's reading: its shared week `used`% spent, with whatever else it holds."""
    return {"meters": [{"name": "weekly_all", "used": used, "resets_at": 20000}], **extra}


class NewRow(Sandbox):
    """The row `n` makes, drawn at 10000 seconds (`Sandbox`) off the readings handed in."""

    def setUp(self):
        super().setUp()
        for patched in (patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}),
                        patch.object(config, "harness_present", return_value=True),
                        patch.object(worker, "auth_ok", side_effect=AssertionError("asked"))):
            self.stack.enter_context(patched)
        self.born = {"cfg": copy.deepcopy(self.cfg), "typed": "", "name": "fives",
                     "taken": {"fix-api"}, "providers": {},
                     "selected": {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}}

    def reads(self, spent, reading):
        with patch.object(staffing, "_cached_providers", return_value={"anthropic": reading}), \
                patch.multiple(terminal, width=lambda: 100, height=lambda: 40), \
                patch.object(terminal, "written") as written:
            menu.draw(self.cfg, [], menu.BORN_KEYS, cursor=menu.BORN, drawn={}, look=False,
                      groups=menu.born_groups(([], [], 0, {}), self.born))
        lines = [terminal.ANSI.sub("", line).rstrip() for line in written.call_args.args[0]]
        self.assertRegex(highlighted(lines), "  ○ out of usage$" if spent else "  new$")

    def test_it_is_out_of_usage_where_each_login_is_known_to_be(self):
        cap = {"name": "weekly_scoped", "scope": "Fable", "used": 100, "resets_at": 20000}
        capped = {"meters": [*week(40)["meters"], cap]}
        both = ["default", "second"]
        for what, spent, reading, logins in (
                ("spent", True, week(100), None),
                ("no reset known", True, {"meters": [{"name": "weekly_all", "used": 100}]}, None),
                ("its window over", False,
                 {"meters": [{"name": "weekly_all", "used": 100, "resets_at": 9999}]}, None),
                ("credits left", False, week(100, credits=5), None),
                ("refused", True, week(40, exhausted_until=20000), None),
                ("refused till a moment ago", False, week(40, exhausted_until=9999), None),
                ("its plan over", True, {"meters": [], "none": True, "expired": True}, None),
                ("another model's cap", False, capped, None),
                ("another model refused", False, {**capped, "exhausted_until": 20000,
                 "exhausted_meters": [["weekly_scoped", "Fable"]]}, None),
                ("never read", False, None, None),
                ("no table", False, [week(100)], None),
                ("no list of meters", False, {"meters": 5, "exhausted_until": 20000}, None),
                ("both spent", True, {"accounts": dict.fromkeys(both, week(100))}, both),
                ("one with room", False,
                 {"accounts": {"default": week(100), "second": week(40)}}, both),
                ("one never read", False, {"accounts": {"default": week(100)}}, both)):
            with self.subTest(what):
                self.cfg["providers"]["anthropic"].pop("accounts", None)
                if logins:
                    self.cfg["providers"]["anthropic"]["accounts"] = logins
                self.reads(spent, reading)

    def test_it_follows_config_toml_and_the_readings_while_it_is_open(self):
        reading = {"accounts": {"default": week(100), "second": week(40)}}
        self.reads(True, reading)
        self.cfg["providers"]["anthropic"]["accounts"] = ["default", "second"]
        self.reads(False, reading)
        self.cfg["providers"]["anthropic"]["accounts"] = ["default"]
        self.reads(True, reading)
        del self.cfg["models"]["opus"]
        self.reads(True, reading)
        self.reads(True, week(40, exhausted_until=20000, exhausted_meters=[["weekly_all", None]]))
        del self.cfg["models"]["fable"], self.cfg["providers"]["anthropic"]
        self.reads(True, reading)          # by the login the row opened with
        self.cfg = copy.deepcopy(self.born["cfg"])
        for cfg in (self.cfg, self.born["cfg"]):
            cfg["providers"]["anthropic"]["mode"] = "free"       # no cell of the grid
        self.reads(True, {"meters": [], "exhausted_until": 20000})
        self.reads(False, {"meters": []})


if __name__ == "__main__":
    unittest.main(verbosity=2)

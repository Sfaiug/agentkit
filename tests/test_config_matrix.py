"""`c` is a matrix of models moved through with the keys: a session's mark flipped is saved to
its record at once, there is always one orchestrator, an effort steps only within
its model's own list, a click flips a mark, and the rows under the models run their steps.

Each test runs `menu.show_config` with a real `terminal.Keyboard` in a child process on a pty of
its own, the way tests/test_close_and_info.py runs the menu, in a temporary HOME whose
config.toml is the shipped default plus a Haiku, for the seat `fix-api` whose record the child
writes first.  The harness catalog is faked -- Haiku takes only `none`, Opus low to max -- and
so are agentkit's build under the rows, the Notifications step itself, the meters, and the
orchestrator switch, which only writes the record, asking nothing; a harness's version is never
asked.
Nothing here reads or writes the owner's ~/.agentkit, and the only process signalled is the
test's own child.
"""

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tomllib
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tests.fixtures import meters
from tests.fixtures.akscreen import ENV
from tests.fixtures.akterm import SERVER, Terminal
from tests.fixtures.draws import draws
from tests.test_key_models_own_tables import home_of
from agentkit import menu, over, terminal

# The child: the real screen, key reader and saver; fakes for the catalog, versions and steps.
CHILD = r"""
import json, os, sys
sys.path.insert(0, os.environ["MATRIX_REPO"])
from contextlib import closing
from agentkit import config, menu, orch, terminal, update, usage

EFFORTS = {"claude-haiku-4-5": ["none"],
           "claude-opus-5-5": ["low", "medium", "high", "xhigh", "max"]}
config.catalog = lambda harness, cfg=None: [{"id": model, "label": model, "efforts": efforts}
                                  for model, efforts in EFFORTS.items() if harness == "claude"]
update.version = lambda harness: print("<harness version>", flush=True)
update.agentkit_version = lambda: "2816 · 2026-09-29"
menu.settings_page.notifications_page.show = lambda: print("<notifications step>", flush=True)
session = os.environ["MATRIX_SESSION"] or None
if session:     # the seat whose roles the marks are, with no reviewers of its own
    config.save_session(config.load(), session, "opus", json.loads(os.environ["MATRIX_WORKERS"]),
                        {"cwd": "/", "created": 0})
usage.collect = lambda cfg, **kwargs: usage.Readings({})
orch.switch_orchestrator = lambda cfg, name, model, providers=None, effort=None, **_kw: (
    config.update_session(name, orchestrator=model), effort and config.change_efforts(
        name, lambda data: config.orchestrating_at(cfg["models"], data, model, effort)), "")[-1]
with closing(terminal.Keyboard()) as keyboard:
    menu.show_config(False, keyboard, session)
print("<left>", flush=True)
"""


def down(model, child=CHILD):
    """`child` with `model` logged out: a crew left only it to build, or to review, cannot run."""
    return child.replace("with closing(", "usage.unready = lambda cfg, name, providers: "
                         f"'not logged in' if name == {model!r} else None\nwith closing(", 1)
# A terminal's answer, to the child: no key (terminal.read_key), read only once the child is done
# with every key before it; and private OSC marks bracketing a non-leavable wait (`menu.waited`),
# so `Screen.frame` ignores wait frames at any terminal width without hiding keyless config draws.
PROBE, WAIT_IN, WAIT_OUT = b"\x1b]\x07", b"\x1b]99;1\x07", b"\x1b]99;0\x07"
# Run before every child's own code: each page as drawn from its first frame, nothing fading, so
# the frame read after a key is the page it drew, not the menu's next idle redraw or a fade; and
# PROBE, as its own bytes are read, said back after what the child drew (Screen.through).
FADELESS = """
import os, sys
sys.path.insert(0, os.environ["MATRIX_REPO"])
from agentkit import menu, motion, terminal
with open(os.path.join(os.environ["HOME"], ".utf8"), "w") as _f:
    _f.write("1" if terminal.utf8() else "0")
motion.FADE = 0
motion.Clock.light = lambda clock, now, moves: None
def _probed(fd, size, read=os.read, probe=%r, seen=[b""]):
    got = read(fd, size)
    if fd == sys.stdin.fileno():
        seen[0] = (seen[0] + got)[-len(probe):]
        if seen[0] == probe:        # never another answer, as a terminal's late one to `sense`
            sys.stdout.flush()
            os.write(sys.stdout.fileno(), probe)
    return got
os.read = _probed
def _marked_wait(*args, waited=menu.waited, depth=[0], **kwargs):
    if kwargs.get("back", args[6] if len(args) > 6 else True):
        return waited(*args, **kwargs)
    depth[0] += 1
    if depth[0] == 1:
        sys.stdout.flush()
        os.write(sys.stdout.fileno(), %r)
    try:
        return waited(*args, **kwargs)
    finally:
        depth[0] -= 1
        if depth[0] == 0:
            sys.stdout.flush()
            os.write(sys.stdout.fileno(), %r)
menu.waited = _marked_wait
""" % (PROBE, WAIT_IN, WAIT_OUT)
HAIKU = """
[models.haiku]
harness = "claude"
model = "claude-haiku-4-5"
effort = "xhigh"
provider = "anthropic"
"""
ESC, UP, DOWN, RIGHT, LEFT, ENTER, SPACE = (b"\x1b", b"\x1b[A", b"\x1b[B", b"\x1b[C", b"\x1b[D",
                                            b"\r", b" ")
TAB = b"\t"
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"   # on a mark
NEW_KEYS = ("  ↑↓←→ move   tab next tab   ␣ main   w ▒ continue with   a apply to current sessions"
            "   esc back")   # new seats'
# What a worker's own run leaves in the environment; nothing here may act on that run.
INHERITED = ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG", "AGENTKIT_JOB_DIR", "AK_RUN_ROLE",
             "AGENTKIT_SESSION", "TMUX", "NO_COLOR", "COLORTERM", "COLUMNS", "LINES")


class Lines(list):
    """A drawn screen's lines as they show, and `lit`: (the line, its last word) of what stands
    on the selection, or None: the one place the screen says which cell is at hand."""
    lit = None


# what a draw puts on the selection, in the true colour the child's terminal of 256 takes
SELECTED = re.compile(r"\x1b\[48;2;\d+;\d+;\d+m(.*?)\x1b\[49m")


class Screen:
    """One child `c` screen on a pty: what it wrote so far, keys sent to it, the file it saves;
    `env` over the child's own environment."""

    def __init__(self, case, workers=("opus", "astra"), rows=40, cols=100, child=CHILD, text=None,
                 session="fix-api", env=None, metered=True):
        self.case = case
        home = tempfile.TemporaryDirectory(prefix="config-matrix-")
        case.addCleanup(home.cleanup)
        self.path = Path(home.name) / ".agentkit" / "config.toml"
        self.path.parent.mkdir()
        self.mode = Path(home.name) / ".utf8"
        self.session = Path(home.name) / ".agentkit" / "state" / f"session-{session}.json"
        if text is None:
            text = (REPO / "config.default.toml").read_text() + HAIKU
        self.path.write_text(text)
        if metered:
            self.session.parent.mkdir()
            meters.read(self.session.parent,
                        ("anthropic", "openai", "meta", "xai", "google", "mimo"))
        self.master, self.slave = os.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        child_env = {key: value for key, value in os.environ.items() if key not in INHERITED}
        child_env.update({"HOME": home.name, "TERM": "xterm-256color", "LANG": "C.UTF-8",
                          "LC_ALL": "C.UTF-8", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
                          "MATRIX_REPO": str(REPO), "MATRIX_SESSION": session or "",
                          "MATRIX_WORKERS": json.dumps(list(workers)), **(env or {})})
        self.proc = subprocess.Popen([sys.executable, "-c", FADELESS + child], stdin=self.slave,
                                     stdout=self.slave, stderr=self.slave, env=child_env,
                                     start_new_session=True)
        self.output, self.lock = b"", threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        case.addCleanup(self.close)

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

    def saw(self, text, after=0):
        return self.until(lambda seen: text in seen[after:], text)

    def frame(self, where=None, after=0):
        """The lines of the last whole screen written over in place, as the screen shows them,
        row 1 first; the first one `where` accepts."""
        start, stop = WAIT_IN.decode(), WAIT_OUT.decode()

        def ready(text):
            end = text.rfind("\x1b[?2026l")
            if (text.rfind(start) > text.rfind(stop)
                    or end != -1 and text.rfind(start, 0, end) > text.rfind(stop, 0, end)):
                return None
            for part in draws(text, after):
                if "\x1b[J" not in part:
                    continue                  # still being written
                raw = part.split("\x1b[J")[0].split("\n")[:-1]
                # a row's band ends in blanks, which show as none
                lines = Lines(terminal.ANSI.sub("", line).rstrip() for line in raw)
                lines.lit = next(((number, (terminal.ANSI.sub("", found[1]).split() or [""])[-1])
                                  for number, line in [*enumerate(raw)][::-1]   # not the open tab
                                  for found in [SELECTED.search(line)] if found), None)
                mode = self.mode.read_text() if self.mode.exists() else None
                if mode == "1":
                    if lines and lines[0].startswith("agentkit ·"):    # a narrow one sheds `config`
                        return lines if where is None or where(lines) else None
                elif mode == "0":
                    if lines and lines[0].startswith("agentkit -"):
                        return lines if where is None or where(lines) else None
            return None
        return self.until(ready, "the config screen")

    def press(self, keys, where=None):
        """Keys, then the screen they drew."""
        mark, quiet = len(self.text()), time.monotonic() + .5     # no change, no write
        os.write(self.master, keys)
        while where is None and "\x1b[?2026h" not in self.text()[mark:] and time.monotonic() < quiet:
            time.sleep(.01)
        return self.frame(where, after=mark if "\x1b[?2026h" in self.text()[mark:] else 0)

    def through(self, keys):
        """Keys, then the screen once the child is done with them, however slow it is to draw and
        whatever they drew: nothing, at the end of a list.  Keys alone: a pointer's move is
        answered after what follows it is read."""
        mark = len(self.text())
        os.write(self.master, keys + PROBE)
        self.saw(PROBE.decode(), after=mark)
        return self.frame()

    def click(self, col, row, where=None):
        """The left button down and up at `col`, `row`, as a terminal in mode 1006 reports it."""
        return self.press(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode(), where)

    def saved(self):
        return tomllib.loads(self.path.read_text())

    def record(self):
        return json.loads(self.session.read_text())

    def effort(self, name):
        """`name`'s effort as the seat's record holds it, where a step on its `c` is saved."""
        return self.record()["efforts"][name]["effort"]

    def runs_at(self, effort):
        """Another window takes the seat's orchestrator, Opus, to `effort`, its builds left."""
        record, swap = self.record(), self.session.with_suffix(".swap")
        was = record["efforts"]["opus"]["effort"]
        record["efforts"]["opus"] = {"effort": effort, "exec_effort": was, "review_effort": was}
        swap.write_text(json.dumps(record))
        swap.replace(self.session)

    def leave(self):
        mark = len(self.text())
        os.write(self.master, ESC)
        self.saw("<left>", after=mark)
        self.case.assertEqual(self.proc.wait(15), 0, self.text()[-3000:])


# Each model by the full name its row shows (config.model_name): the shipped catalog's label, else
# its name and number off its id.
FULL = {"fable": "Fable 5.1", "opus": "Opus 5.5", "haiku": "Haiku 4.5", "astra": "6 Astra",
        "spark": "Spark 1.3 Contributor", "grok": "Grok 4.7", "gemini": "4 Hydrogen",
        "mimo": "MiMo V2.6 Pro"}


def row(lines, name):
    """(the terminal row, the line) of `name`'s model row, drawn by its full name -- cut, `…`
    last, where the screen is narrow."""
    def drawn(line):
        label = line[2:].split("  ")[0]
        return label == FULL[name] or label.endswith("…") and FULL[name].startswith(label[:-1])
    return next((number, line) for number, line in enumerate(lines, 1) if drawn(line))


def effort(lines, name):
    """The first effort `name`'s model row shows, beside its first marked role: its word."""
    return next(word for word in row(lines, name)[1].split() if word in menu.EFFORT_RANK)


def lit(lines, name):
    """The text of the cell the keys light on `name`'s model row, an effort's word, or None."""
    return lines.lit[1] if lines.lit and lines.lit[0] + 1 == row(lines, name)[0] else None


def meter(lines):
    """The name of the meter the keys are on, off the line that says when it resets."""
    return next(line for line in lines if " resets " in line).split()[0]


def on_effort(lines, name):
    return lit(lines, name) in menu.EFFORT_RANK


def on_mark(lines, name):
    """Whether the keys' highlight is on one of `name`'s role marks."""
    return lit(lines, name) in ("●", "■", "□", "○")


def highlighted(lines):         # a harness's name, flush left, has its mark after it
    return next(line for line in lines if line.startswith("›") or line.endswith(" ›"))


def headings(lines):
    """Where the column headings are: under the meters, over the models."""
    return next(number for number, line in enumerate(lines) if line.split()[:1] == ["orchestrates"])


class Matrix(unittest.TestCase):
    def test_the_screen_is_the_models_under_their_providers_then_four_rows(self):
        screen = Screen(self, session=None)
        lines = screen.frame()
        self.assertTrue(lines[0].startswith("agentkit · config "), lines[0])
        self.assertEqual(lines[headings(lines)].split(), ["orchestrates", "builds", "reviews"])
        # each subscription's meter over the models, as on the main screen, once
        meters = " ".join(" ".join(lines[2:headings(lines)]).split())
        for name in ("Claude", "ChatGPT", "Muse", "Grok", "Gemini", "MiMo"):
            self.assertEqual(len(re.findall(rf"\b{name} [━╸─]+ 60% left\b", meters)), 1, meters)
        self.assertEqual(lines[headings(lines) - 1], "")
        body = "\n".join(lines)
        for heading in ("Claude Code", "Codex", "Muse Code", "Grok Build", "Antigravity",
                        "OpenCode"):           # each model under its harness
            self.assertIn(f"\n{heading}\n", body)
        self.assertEqual(row(lines, "fable")[1].split(), ["›", "Fable", "5.1", "□", "□", "□"])
        self.assertEqual(row(lines, "opus")[1].split(), ["Opus", "5.5", *("■", "xhigh") * 3])
        self.assertEqual(row(lines, "haiku")[0], row(lines, "opus")[0] + 1)   # under Claude
        tail = [line.strip() for line in lines]
        # the rows under the models end the page, nothing said of the highlighted model
        self.assertRegex("\n".join(tail), r"\n\nYour runs\nSubscriptions +6 logins\n\n"
                         + re.escape(NEW_KEYS.strip()) + r"\Z")
        screen.leave()
        self.assertIn("\x1b[?1049l", screen.text())       # the terminal given back
        self.assertNotIn("<harness version>", screen.text())

    def test_without_a_session_the_marks_are_new_seats(self):
        screen = Screen(self, session=None)
        before = screen.path.read_bytes()
        lines = screen.frame()
        self.assertEqual(row(lines, "opus")[1].split()[2::2], ["■", "■", "■"])
        self.assertEqual(lines[-1], NEW_KEYS)
        lines = screen.press(DOWN + RIGHT, lambda lines: on_effort(lines, "opus"))
        self.assertEqual(screen.path.read_bytes(), before)
        screen.press(SPACE + DOWN + SPACE, lambda lines: "xhigh, max" in row(lines, "opus")[1])
        was = tomllib.loads(before.decode())
        self.assertEqual(screen.saved(), {**was, "defaults": {
            **was["defaults"], "role_choices": {"orchestrator": {"opus": ["xhigh", "max"]}}}})
        screen.through(ESC)
        screen.leave()

    def test_moving_to_a_worker_and_flipping_it_is_saved_to_the_record(self):
        screen = Screen(self)
        screen.frame()
        defaults = screen.saved()["defaults"]
        lines = screen.press(RIGHT + SPACE, lambda lines: "■" in row(lines, "fable")[1])
        self.assertEqual(screen.record()["workers"], ["opus", "astra", "fable"])
        lines = screen.press(DOWN + b" ", lambda lines: "□" in row(lines, "opus")[1])
        self.assertIn("Opus 5.5", highlighted(lines))
        self.assertEqual(screen.record()["workers"], ["astra", "fable"])
        screen.leave()
        self.assertEqual(screen.record()["orchestrator"], "opus")
        self.assertEqual(screen.saved()["defaults"], defaults)    # no screen edits them

    def test_there_is_always_exactly_one_orchestrator(self):
        screen = Screen(self)
        marks = lambda lines: "\n".join(lines).count("●")
        lines = screen.frame()
        self.assertEqual(marks(lines), 1)
        # another model's mark moves the seat (the switch, its question with it, faked)
        lines = screen.press(SPACE, lambda lines: "●" in row(lines, "fable")[1])
        self.assertEqual(marks(lines), 1)
        self.assertEqual(screen.record()["orchestrator"], "fable")
        before = screen.session.read_bytes()
        lines = screen.through(b" ")                      # the one there is cannot be unmarked
        self.assertIn("●", row(lines, "fable")[1])
        self.assertEqual(screen.session.read_bytes(), before)
        lines = screen.press(DOWN * 3 + SPACE, lambda lines: "●" in row(lines, "astra")[1])
        self.assertEqual(marks(lines), 1)
        self.assertEqual(screen.record()["orchestrator"], "astra")
        screen.leave()

    def test_the_last_worker_may_go_and_the_orchestrator_builds(self):
        done = ('flip = menu.flip_mark\n'
                'menu.flip_mark = lambda *a, **kw: (flip(*a, **kw),'
                ' print("<flipped>", flush=True))[0]\nusage.collect =')
        screen = Screen(self, workers=["opus"], child=CHILD.replace("usage.collect =", done))
        screen.frame()
        screen.press(DOWN + RIGHT * 2, lambda lines: lit(lines, "opus") == "■")
        mark = len(screen.text())
        os.write(screen.master, SPACE)
        screen.saw("<flipped>", after=mark)
        lines = screen.through(b"")
        self.assertEqual(screen.record()["workers"], [])
        self.assertIn("■", row(lines, "opus")[1])     # the orchestrator's own mark: it builds
        self.assertEqual(screen.record()["reviewers"], ["opus"])
        lines = screen.press(UP + SPACE, lambda lines: "■" in row(lines, "fable")[1])
        self.assertEqual(screen.record()["workers"], ["fable"])
        lines = screen.press(DOWN, lambda lines: highlighted(lines).startswith("› Opus")
                             and "□" in row(lines, "opus")[1])
        screen.leave()

    def test_arrows_move_through_every_column_the_effort_s_too(self):
        screen = Screen(self)
        screen.frame()
        before = screen.session.read_bytes()
        # → through opus's marks and the efforts beside them reaches its last, and past it nothing;
        # a key at a time, as each key draws a frame and every other cell is an `xhigh`
        screen.press(DOWN, lambda lines: lit(lines, "opus") == "●")
        for cell in ("xhigh", "■", "xhigh", "■", "xhigh"):
            lines = screen.press(RIGHT, lambda lines: lit(lines, "opus") == cell)
        self.assertIn("Opus 5.5", highlighted(lines))
        lines = screen.through(RIGHT)
        self.assertTrue(on_effort(lines, "opus"), lines.lit)
        self.assertEqual(screen.session.read_bytes(), before)    # no arrow steps an effort
        # ← comes back to the reviewer mark, which Space flips
        lines = screen.press(LEFT, lambda lines: on_mark(lines, "opus"))
        screen.press(SPACE, lambda lines: "□" in row(lines, "opus")[1])
        self.assertEqual(screen.record()["reviewers"], ["astra"])
        self.assertEqual(screen.saved()["models"]["opus"]["effort"], "xhigh")
        screen.leave()

    def test_up_and_down_keep_to_their_side_between_the_models_and_the_meters(self):
        for session, over, keys, back in ("fix-api", 1, b"", "MiMo"), (None, 3, RIGHT * 2, "Gemini"):
            with self.subTest(session=session):
                screen = Screen(self, session=session)
                screen.frame()
                self.assertEqual(meter(screen.through(keys + UP * over + RIGHT)), "MiMo")
                screen.through(DOWN * over + SPACE)     # the mark under it: `reviews`
                screen.frame(lambda lines: row(lines, "fable")[1].split()[-2:] == ["■", "xhigh"])
                self.assertEqual(meter(screen.through(UP * over)), back)    # on `c` off the open tab
                lines = screen.through(DOWN * (over + 3))       # further down, the pointer on a meter
                line = next(n for n, text in enumerate(lines, 1) if "MiMo" in text)
                screen.press(b"\x1b[<35;%d;%dM" % (lines[line - 1].index("MiMo") + 1, line),
                             lambda lines: re.search("MiMo .* resets ", "\n".join(lines)))
                self.assertIn(lit(screen.through(DOWN * over), "fable"), ("■", "□"))    # past no row
                screen.leave()

    def test_down_from_a_meter_turns_no_page(self):
        rows = [("row", n) for n in range(40)]
        places, head = {n: (row, [(1, 80, None)]) for n, row in enumerate(rows)}, over.Over(dict)
        head.at = at = "usage", 0
        with mock.patch.multiple(terminal, OVER=head, width=lambda: 80, height=lambda: 24,
                                 frame=lambda *_a, **_kw: {},
                                 read_key=lambda *_a, **_kw: terminal.Key("down")), \
                mock.patch.object(menu, "config_meters", return_value=(["m"], {0: (None, [(1, 9, at, at)])})):
            self.assertEqual(menu.matrix_key("acme", [f"row {n}" for n in range(40)], places, rows,
                                             rows[16], 10, "", "  esc back"), (None, rows[10], None, 10))

    def test_up_and_down_go_by_what_is_drawn_not_by_its_column_or_its_clicks(self):
        screen = Screen(self, cols=80)      # only the padding of `orchestrates` is under MiMo
        screen.frame()
        self.assertEqual(meter(screen.through(UP + RIGHT)), "MiMo")
        self.assertEqual(lit(screen.through(DOWN), "fable"), "□")
        screen.leave()
        # a model's only effort takes no click
        text = (REPO / "config.default.toml").read_text().replace(
            "[models.fable]", HAIKU.replace("xhigh", "none") + "\n[models.fable]")
        screen = Screen(self, cols=120, workers=["haiku"], text=text)
        screen.frame()
        self.assertEqual(lit(screen.through(RIGHT * 4), "haiku"), "none")
        self.assertEqual(meter(screen.through(UP)), "MiMo")
        self.assertEqual(lit(screen.through(DOWN), "haiku"), "none")
        screen.leave()

    def test_space_opens_an_effort_s_list_and_picks_or_ticks_in_it(self):
        screen = Screen(self, workers=["opus", "haiku"])
        screen.frame()
        given, record = screen.path.read_bytes(), screen.session.read_bytes()
        screen.through(DOWN + RIGHT + SPACE)
        screen.press(DOWN + SPACE, lambda lines: effort(lines, "opus") == "max")
        screen.press(UP * 4 + SPACE, lambda lines: effort(lines, "opus") == "low")
        screen.press(DOWN + b" ", lambda lines: effort(lines, "opus") == "medium")
        self.assertEqual(screen.session.read_bytes(), record)     # held till the page closes
        screen.through(ESC)
        built = lambda lines: row(lines, "haiku")[1].split()[-4:-2] == ["■", "none"]
        screen.press(DOWN + RIGHT * 2 + SPACE + UP + SPACE,
                     lambda lines: "none" in row(lines, "haiku")[1])
        screen.press(DOWN + SPACE, built)
        lines = screen.through(ESC + SPACE)
        self.assertTrue(built(lines), row(lines, "haiku")[1])
        self.assertNotIn("│", "".join(lines))
        screen.leave()
        self.assertEqual(screen.effort("opus"), "medium")
        self.assertEqual(screen.record()["role_choices"]["executor"]["haiku"], ["none"])
        self.assertEqual(screen.path.read_bytes(), given)     # the seat's, not new seats'

    def test_a_press_on_new_seats_moves_the_effort_its_cell_shows(self):
        marks = '"haiku"]\n[defaults.continue_with]\nworkers = ["fable"]'
        text = (REPO / "config.default.toml").read_text().replace('"astra"]', marks) + HAIKU
        tick = '[defaults.role_choices.{}]\nopus=["{}"]\nhaiku=["none"]\nfable=["low"]\n'.format
        ticked = lambda *efforts: text + "".join(map(tick, menu.config.ROLE_EFFORTS, efforts))
        screen = Screen(self, session=None, text=ticked("max", "high", "high"))
        number, line = row(screen.frame(), "opus")
        # A save can discard a probe queued behind Space. Wait for the new effort itself.
        for keys in (DOWN + RIGHT + SPACE + UP * 3, DOWN * 3, ESC + RIGHT * 2 + SPACE + DOWN, UP,
                     ESC + UP + SPACE + DOWN, ESC + DOWN + RIGHT * 2 + SPACE + DOWN, UP):
            mark = screen.through(keys).lit[1]
            screen.press(SPACE, lambda lines: lines.lit and lines.lit[1] != mark)
        lines = screen.through(ESC + DOWN + SPACE)
        self.assertEqual((lit(lines, "haiku"), "efforts" in lines[-1]), ("none", False))
        screen.click(line.index("max") + 1, number + 1)   # nor a click: that is its one effort
        screen.leave()
        text = text.replace("[models.fable]", '[models.fable]\nexec_effort = "max"')  # a fallback
        self.assertEqual(screen.saved(), tomllib.loads(ticked("medium", "xhigh", "xhigh")))

    def test_a_mark_flips_as_drawn_whatever_another_window_saved_as_the_page_applied(self):
        racing = ("apply = menu.apply_held\nmenu.apply_held = lambda cfg, seat, held, *rest: ("
                  "held and config.update_session(seat[0], workers=['opus', 'astra']),"
                  " apply(cfg, seat, held, *rest))[1]\nusage.collect =")   # Astra drawn unmarked
        screen = Screen(self, workers=["opus"], child=CHILD.replace("usage.collect =", racing))
        screen.frame()
        screen.press(DOWN * 2 + RIGHT + b"w", lambda lines: "▒" in row(lines, "haiku")[1])
        screen.through(RIGHT + SPACE + UP + SPACE + ESC)        # Haiku's build effort, held
        screen.press(DOWN + SPACE, lambda lines: not any("┌" in line for line in lines)
                     and "■" in row(lines, "astra")[1])     # the list, while open, covers Astra
        screen.leave()
        self.assertEqual(screen.record()["workers"], ["opus", "astra"])

    def test_an_effort_shrinking_off_the_pointer_takes_its_row_s_highlight(self):
        screen = Screen(self)
        lines = screen.frame()
        number, line = row(lines, "opus")
        word = line.index("xhigh") + 1                  # its last letter, blank once it is max
        point = lambda column: f"\x1b[<35;{column};{number}M".encode()
        screen.press(point(word + 4), lambda lines: lit(lines, "opus") == "xhigh")
        mark = len(screen.text())
        screen.runs_at("max")
        short = lambda lines: lines[number - 1][word - 1:].startswith("max ")
        screen.frame(short, after=mark)
        screen.press(point(word + 3), short)            # and on, still past max
        self.assertNotIn("›", screen.text()[mark:])    # no frame drawn it, not even at first
        screen.leave()

    def test_tab_changes_nothing(self):
        screen = Screen(self)
        screen.frame()
        before = screen.path.read_bytes()
        lines = screen.through(TAB)                       # on fable's orchestrator mark
        self.assertEqual(lines[-1], KEYS)
        self.assertEqual(screen.path.read_bytes(), before)
        screen.press(SPACE,                               # still that mark: it moves the seat
                     lambda lines: "●" in row(lines, "fable")[1])
        screen.press(DOWN + RIGHT * 2, lambda lines: on_effort(lines, "opus"))  # its build's
        before = screen.path.read_bytes()
        lines = screen.through(TAB)                       # on opus's effort
        self.assertTrue(on_effort(lines, "opus"), lines.lit)
        self.assertIn("Opus 5.5", highlighted(lines))
        self.assertEqual(screen.path.read_bytes(), before)
        self.assertIn("│ ■ xhigh", "\n".join(screen.through(SPACE)))        # still the effort
        screen.through(ESC)
        screen.leave()

    def test_a_click_flips_a_mark(self):
        screen = Screen(self)
        lines = screen.frame()
        number, line = row(lines, "astra")
        lines = screen.click(line.index("■") + 1, number,
                             lambda lines: "□" in row(lines, "astra")[1])
        self.assertIn("6 Astra", highlighted(lines))
        self.assertEqual(screen.record()["workers"], ["opus"])
        number, line = row(lines, "spark")
        lines = screen.click(line.index("○") + 1, number,  # moves the seat, as the key does
                             lambda lines: "●" in row(lines, "spark")[1])
        self.assertEqual(screen.record()["orchestrator"], "spark")
        column = lines[-1].index("esc back") + 3      # and one on `esc back` leaves
        os.write(screen.master, f"\x1b[<0;{column};{len(lines)}M\x1b[<0;{column};{len(lines)}m"
                 .encode())
        screen.saw("<left>")
        self.assertEqual(screen.proc.wait(15), 0)

    def test_a_row_whose_keys_wrap_stays_under_the_pointer_for_the_click(self):
        screen = Screen(self, cols=74, rows=19, session=None)
        screen.frame()
        lines = screen.through(UP)
        number = next(n for n, line in enumerate(lines, 1) if line.startswith("  Spark 1.3 Contributor"))
        self.assertRegex(lines[number], "^  ↓ [0-9]+ more$")
        column = lines[number - 1].index("□", 30) + 1       # its builder mark
        below = lines[number].strip()
        lines = screen.press(f"\x1b[<35;{column};{number}M".encode(),
                             lambda lines: lines[number - 1].startswith("› Spark 1.3 Contributor"))
        self.assertEqual(lines[number].strip(), below)      # room for them kept, the count stays
        screen.click(column, number, lambda lines: lines[number - 1][column - 1] == "■")
        screen.leave()
        self.assertIn("spark", screen.saved()["defaults"]["workers"])

    def test_a_click_on_a_folded_role_acts_on_that_role(self):
        screen = Screen(self, rows=100, cols=32)      # every row
        lines = screen.frame()
        self.assertTrue(all(terminal.cells(line) <= 32 for line in lines), lines)
        number, _ = row(lines, "opus")
        orch, builds, reviews = lines[number:number + 3]    # the lines under the label, from 0
        self.assertEqual(builds.split()[0], "builds")
        lines = screen.click(builds.index("■") + 1, number + 2,
                             lambda lines: "□" in lines[row(lines, "opus")[0] + 1])
        number, _ = row(lines, "opus")
        self.assertEqual((lines[number], lines[number + 2]), (orch, reviews))
        self.assertIn("Opus 5.5", highlighted(lines))
        screen.leave()
        self.assertEqual(screen.record()["workers"], ["astra"])

    def test_what_is_wider_than_its_line_wraps_at_its_words(self):
        said = [[(text, "muted")] for text in ("76% merged", "0.9 h of work and €0.24 a merged task")]
        lines, _ = menu.page_body([("row", "Your runs", said)], room=40)
        self.assertEqual([terminal.plain(line, spaced=True) for line in lines], [
            "  Your runs", "    76% merged", "    0.9 h of work and €0.24 a merged", "    task"])

    def test_a_models_name_at_a_pages_foot_its_marks_under_the_page_takes_no_click(self):
        screen = Screen(self, rows=16, cols=20, metered=False)
        before = screen.frame()
        number = before.index("  Opus 5.5") + 1
        self.assertRegex(before[number], "^  ↓ [0-9]+ more$", "Opus 5.5's marks are on the page")
        # the blank after its name, as on no row
        after = screen.through(f"\x1b[<0;18;{number}M\x1b[<0;18;{number}m".encode())
        self.assertEqual(after[1:], before[1:])
        screen.leave()

    def test_a_resize_putting_a_models_name_under_the_still_pointer_puts_its_light_out(self):
        screen = Screen(self, rows=14, cols=20, metered=False)
        screen.frame()
        lines = screen.through(DOWN * 30)
        self.assertTrue(lines[4].startswith("    b…"), lines)       # the last model's
        col = lines[4].index("□") + 1
        # Move off first so moving onto its `□` visibly lights it, proving the pointer landed
        # before SIGWINCH arrives.
        screen.press(b"\x1b[<35;1;1M", lambda lines: lines.lit is None)
        self.assertIsNotNone(screen.press(f"\x1b[<35;{col};5M".encode(),
                                          lambda lines: lines.lit is not None).lit)
        screen.through(b"")     # that drawn, the page waits again
        mark = len(screen.text())
        fcntl.ioctl(screen.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 15, 20, 0, 0))
        screen.proc.send_signal(signal.SIGWINCH)
        # its name comes under the pointer, which is as on blank space: nothing lit, no `›`
        screen.frame(lambda lines: lines[4] == "  MiMo V2.6 Pro" and lines.lit is None
                     and not any(line.startswith("›") for line in lines), after=mark)
        screen.leave()

    def test_enter_on_notifications_runs_its_step_and_version_is_no_stop(self):
        screen = Screen(self, session=None)
        lines = screen.frame()
        # the last stop of the tab Settings: the build under it is read, and never highlighted
        lines = screen.press(TAB * 2 + DOWN * 30, lambda lines: re.search(
            r"\n› Notifications .*\n\n  Version 2816 · 2026-09-29\n", "\n".join(lines)))
        self.assertEqual(lines[-1], "  ↑↓←→ move   tab next tab   ⏎ open   esc back")
        mark = len(screen.text())
        screen.through(ENTER)                             # the step, then the screen again
        screen.saw("<notifications step>", after=mark)
        self.assertNotIn("\x1b[?1049l", screen.text()[mark:])   # typed on the matrix's keys
        screen.leave()
        self.assertEqual(screen.text().count("<notifications step>"), 1)

    def test_settings_tab_grown_list_and_new_session_list_keep_their_room(self):
        under = lambda ls: [(i, l) for i, l in enumerate(ls)
                            if l.strip().startswith(("Notifications", "Version"))]
        for rows in (37, 39):
            screen = Screen(self, session=None, cols=32, rows=rows, metered=False)
            screen.frame()
            at = [under(screen.through(key)) for key in (TAB * 2, UP, DOWN)]
            self.assertEqual(at[0], at[1], rows)
            self.assertEqual(at[1], at[2], rows)
            screen.leave()
        screen = Screen(self, cols=100, rows=12, metered=False)
        screen.frame()
        before = screen.through(DOWN + RIGHT + SPACE)
        fcntl.ioctl(screen.slave, termios.TIOCSWINSZ, struct.pack("HHHH", 16, 100, 0, 0))
        screen.proc.send_signal(signal.SIGWINCH)
        after = "\n".join(screen.frame(lambda ls: len(ls) > len(before)))
        self.assertTrue("┌" in after and "└" in after, after)
        screen.through(ESC)
        screen.leave()
        born = CHILD.replace("menu.show_config(False, keyboard, session)",
                             "keyboard.take() and menu.config_matrix(config.load(), keyboard, "
                             "None, dict(config.load()['defaults']), {}, born=True)", 1)
        screen = Screen(self, cols=30, rows=24, metered=False, child=born, session=None,
                        env={"LC_ALL": "C"})
        screen.frame()
        before = screen.through(DOWN * 4 + RIGHT)
        after = screen.through(SPACE)
        self.assertEqual(before.index(""), after.index(""))
        screen.through(ESC)
        screen.leave()
        screen = Screen(self, cols=40, rows=13, metered=False, session=None,
                        child=CHILD.replace("claude-haiku-4-5", "claude-fable-5-1"),
                        text=(REPO / "config.default.toml").read_text())
        screen.frame()
        screen.through(UP + ENTER)
        listed = "\n".join(screen.frame(lambda ls: sum("│" in line for line in ls) == 2))
        self.assertTrue("┌" in listed and "└" in listed and "more" not in listed, listed)
        screen.through(ESC)
        screen.leave()

    def test_a_save_refused_on_settings_is_said_in_the_version_s_place(self):
        refuse = "config.save = lambda *_a, **_kw: (_ for _ in ()).throw(OSError('disk full'))\n"
        child = CHILD.replace("with closing(", refuse + "with closing(", 1)
        screen = Screen(self, session=None, child=child)
        screen.frame()
        screen.through(TAB * 2 + SPACE + UP)        # onto the rows, and off the one in force
        drawn = screen.frame(lambda lines: "  Version 2816 · 2026-09-29" in lines)
        lines = screen.press(SPACE, lambda lines: "  config: disk full" in lines)
        self.assertEqual(lines[1:], [line.replace("Version 2816 · 2026-09-29", "config: disk full")
                                     for line in drawn[1:]])
        screen.through(ESC)         # off the row, to its sentence
        screen.leave()

    def test_a_phone_draws_it_in_forty_columns(self):
        screen = Screen(self, rows=24, cols=40, session=None, child=down("astra"))
        lines = screen.frame()      # on the first page
        self.assertLessEqual(len(lines), 23)
        for line in lines:
            self.assertLessEqual(terminal.cells(line), 40, line)
        at = row(lines, "fable")[0]
        self.assertEqual([line.split()[0] for line in lines[at:at + 3]], ["orchestrates", "builds", "reviews"])
        # what a key could not do has lines of its own, however little room the rows leave:
        # Astra's review off, then Opus's build, leaving Astra, which cannot run, refused
        screen.press(DOWN * 12 + SPACE,      # past Codex, a line each: Astra is under the first page
                     lambda lines: "› 6 Astra" in "\n".join(lines)
                     and "□" in lines[row(lines, "astra")[0] + 2])
        self.assertEqual(screen.saved()["defaults"]["reviewers"], ["opus"])
        before = screen.path.read_bytes()
        lines = screen.press(UP * 8 + SPACE, lambda lines:
                             "6 Astra cannot build: not logged in" in "\n".join(lines))
        self.assertEqual(screen.path.read_bytes(), before)
        self.assertLessEqual(len(lines), 23)
        self.assertTrue(highlighted(lines).startswith("› Opus 5.5"), lines)
        lines = screen.press(DOWN * 40,
                             lambda lines: highlighted(lines).startswith("› Subscr"))
        self.assertLessEqual(len(lines), 23)
        self.assertNotIn("6 Astra cannot build: not logged in", "\n".join(lines))  # till a key
        # Wait for selection: the row is already visible on the first Up redraw.
        lines = screen.press(UP, lambda lines: highlighted(lines) == "› Your runs")
        self.assertLessEqual(len(lines), 23)
        screen.leave()

    def test_a_short_screen_has_no_meters_over_its_page(self):
        # six of them on 40 by 20 would leave it no lines for a question (over.KEEPS): in words
        for rows, usage in (20, 2), (12, 0), (16, 0):
            screen = Screen(self, workers=["opus"], rows=rows, cols=40)
            lines = screen.frame()
            self.assertLessEqual(len(lines), rows, lines)
            self.assertTrue(highlighted(lines).startswith("› Fable"), lines)
            self.assertIn("reviews", lines[row(lines, "fable")[0] + 2], lines)
            self.assertTrue(lines[-1].endswith("esc back"), lines)
            self.assertEqual(sum("60% · " in line for line in lines), usage, lines)
            screen.leave()
        self.assertIn("Claude Code", lines)               # the harness over the highlight
        # An unread login is left out of the short screen's words, as on the ak screen.
        cfg = {"providers": {"anthropic": {"mode": "subscription", "accounts": ["default", "b", "c"]},
                             "openai": {"mode": "subscription"}, "google": {"mode": "subscription"}}}
        grid = menu.usage_rows(cfg)[:-1]
        with mock.patch.object(terminal, "width", return_value=40), \
                mock.patch.object(terminal, "height", return_value=20), \
                mock.patch.object(menu, "grid_rows", return_value=grid), \
                mock.patch.object(menu, "config_meters", return_value=(["m"] * 5, {})), \
                mock.patch.object(menu, "usage_cells", side_effect=lambda c, rows=None, **_: [
                    (n, label, 60, "60% left") for n, (_, label, *_) in enumerate(rows or menu.usage_rows(c))]):
            self.assertEqual(over.Over(lambda: cfg).drawn()[0],
                             [*menu.usage_summary(cfg, 40, rows=grid), ""])

    def test_a_short_page_counts_what_it_hides_under_its_model_s_name(self):
        # a worker token 8 days from its end, whose note stands under the page
        noted = CHILD.replace("with closing(", """import time
from agentkit import watch
block = sorted(watch.token_files(shown=True).items())[0][1]
path = config.SECRETS / block["file"]
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text("x")
now = time.time()
os.utime(path, (now, 2 * now - watch.token_ends(now) + 8.5 * 86400))
with closing(""", 1)
        folds = CHILD.replace("with closing(", "menu.subscriptions_value = menu.your_runs_page."
                              'value = lambda *_: "a value " * 6\nwith closing(', 1)
        for rows, cols, session, child, presses, lit in (
                (14, 40, "fix-api", CHILD, 0, "› Fable"),
                (16, 40, "fix-api", CHILD, 0, "› Fable"),
                (12, 40, "fix-api", noted, 3, "› Opus"),
                (15, 40, None, noted, 3, "› Opus"),
                (12, 46, None, folds, 32, f"› {menu.CONFIG_ROWS[-1]}"),     # a value on two lines
                (15, 44, None, folds, 32, f"› {menu.CONFIG_ROWS[-1]}")):
            with self.subTest(rows=rows, cols=cols, lit=lit):
                screen = Screen(self, workers=["opus"], rows=rows, cols=cols, session=session,
                                child=child)
                lines = screen.frame()
                lines = screen.through(DOWN * presses) if presses else lines
                self.assertLess(len(lines), rows, lines)      # each ends in a newline
                self.assertTrue(highlighted(lines).startswith(lit), lines)
                self.assertRegex("\n".join(lines), "[↑↓] [0-9]+ more")
                self.assertEqual("worker token expires" in "\n".join(lines), child is noted)
                screen.leave()

    def test_a_page_of_one_line_has_its_mark_and_the_rule_its_name_and_the_counts(self):
        for rows, cols, said in ((8, 40, "── Fable 5.1  ↑ 1 more  ↓ 8 more ─"),
                                 (7, 40, "── Fable 5.1  ↑ 1 more  ↓ 8 more ─"),
                                 (6, 80, "── ↓ 7 more ─")):
            with self.subTest(rows=rows, cols=cols):
                screen = Screen(self, workers=["opus"], rows=rows, cols=cols)
                screen.frame()
                lines = screen.through(DOWN if cols == 40 else RIGHT)
                self.assertLess(len(lines), rows, lines)      # each ends in a newline
                self.assertTrue(lines[1].startswith(said), lines)
                screen.through(SPACE)
                self.assertEqual(screen.record()["workers"], ["opus", "fable"])
                screen.click(lines[2].index("□") + 1, 3, lambda lines: "■" not in lines[2])
                screen.until(lambda _: screen.record()["workers"] == ["opus"], "the click saved")
                screen.frame()      # an Esc sent while it saves is let go
                screen.leave()

    def test_a_card_over_a_short_page_is_clicked_where_the_terminal_shows_it(self):
        child = CHILD.replace("with closing(", """orch.switch_orchestrator = (
    lambda cfg, name, model, asked=None, **_kw: print(f"<restart {asked(False)}>", flush=True) or "")
with closing(""", 1)
        for rows, cols in ((13, 80), (12, 80), (13, 40), (14, 40)):
            with self.subTest(rows=rows, cols=cols):
                screen = Screen(self, workers=["opus"], rows=rows, cols=cols, child=child)
                screen.frame()
                lines = screen.press(SPACE, lambda lines: any("Restart fix-api" in line for line in lines))
                self.assertLess(len(lines), rows, lines)      # each ends in a newline
                screen.click(5, next(n for n, line in enumerate(lines, 1) if line.strip() == "× Restart"))
                screen.until(lambda text: "<restart True>" in text, "the restart clicked")
                screen.leave()

    def test_a_short_screen_s_page_holds_the_cell_the_highlight_is_on(self):
        # as a role on Apply's panel, one cell of several on its line (terminal.under)
        places = {5: (None, [(3, 35, ("usage", 6), ("usage", 6))]), 9: (("model", "fable"), [])}
        with mock.patch.object(terminal, "height", return_value=8):
            top, room = menu.matrix_page([""] * 10, places, ("usage", 6), 9, [], "")
        self.assertLessEqual(top, 5)
        self.assertLess(5, top + room)

    def test_one_effort_cell_stays_visible_when_folded_and_opens_if_catalog_now_grows(self):
        base = (REPO / "config.default.toml").read_text().replace(
            'workers = ["opus", "astra"]', 'workers = ["opus", "haiku"]')
        haiku_none = HAIKU.replace('effort = "xhigh"', 'effort = "none"')
        folded = Screen(self, text=base.replace('orchestrator = "opus"', 'orchestrator = "haiku"')
                        + haiku_none, session=None, rows=12, cols=26)
        folded.through(DOWN * 6)      # a line a press: Fable's three, Opus's, then Haiku's first
        after = folded.through(RIGHT)
        self.assertTrue(any(line.strip().startswith("orch") and "■ none" in line for line in after))
        self.assertEqual(after.lit[1], "none")
        folded.leave()
        child = CHILD.replace('["none"]', '["low", "high"]').replace("update.version =",
            'config.catalog_now = lambda *_: setattr(config, "catalog_held", config.catalog)\nupdate.version =')
        screen = Screen(self, text=base + haiku_none, session=None, child=child)
        self.assertEqual(screen.through(DOWN * 2 + RIGHT * 2).lit[1], "none")
        box = [line.split("│")[1].split() for line in screen.through(SPACE) if line.count("│") == 2]
        self.assertEqual(box, [["□", "low"], ["□", "high"], ["■", "none"]])
        screen.through(ESC)
        screen.leave()

    def test_arrows_reach_a_role_with_no_click_and_the_wheel_still_takes_a_model(self):
        child = CHILD.replace("usage.collect =", """
config.update_session(session, orchestrator="haiku", efforts={"haiku": {"effort": "none"}})
usage.collect =""")
        screen = Screen(self, cols=40, child=child)
        screen.frame()
        self.assertEqual(screen.through(DOWN * 6).lit[1], "●")
        self.assertEqual(screen.through(RIGHT * 2).lit[1], "none")
        self.assertEqual(screen.through(DOWN + UP).lit[1], "●")
        for wheel, model in ((b"\x1b[<64;5;5M", "Opus 5.5"), (b"\x1b[<65;5;5M", "Haiku 4.5")):
            lines = screen.through(wheel)
            self.assertEqual(highlighted(lines), "› " + model)
            self.assertEqual(lines[lines.lit[0]].split()[0], "orchestrates")
        screen.leave()

    def test_many_notches_page_a_tall_row_before_moving_to_the_next_row(self):
        rows = [("row", "before"), ("model", "acme"), ("row", "after")]
        body = [""] * 15
        places = {0: (rows[0], []), **{line: (rows[1], []) for line in range(1, 14)},
                  14: (rows[2], [])}
        for direction, start, last, next_row in (("down", 0, 13, rows[2]),
                                                ("up", 10, 1, rows[0])):
            with self.subTest(direction=direction), \
                    mock.patch.object(terminal, "height", return_value=11), \
                    mock.patch.object(terminal, "frame", return_value={}), \
                    mock.patch.object(terminal, "read_key", return_value=terminal.Key(
                        f"wheel-{direction}", notches=300)):
                _, here, _, top = menu.matrix_key(
                    "config", body, places, rows, rows[1], start, "", "esc back")
                self.assertEqual(here, rows[1])
                self.assertNotEqual(top, start)
                _, room = menu.matrix_page(body, places, here, top, [], "esc back")
                self.assertLessEqual(top, last)
                self.assertLess(last, top + room)
                # Only the next swipe can leave the row, then further swipes stay at the end.
                for _ in range(2):
                    _, here, _, top = menu.matrix_key(
                        "config", body, places, rows, here, top, "", "esc back")
                    self.assertEqual(here, next_row)


class AsTheRecordStands(unittest.TestCase):
    """`w` decides on the seat's record as it stands when the key is read: Fable 5.1's mark,
    drawn off, made main by another window's save as `w` is read, is refused as that mark is,
    the list as it was (Astra logged out)."""

    def pressed(self, column, since):
        hook = f"""
def read_key(*args, read=terminal.read_key, **kwargs):
    key = read(*args, **kwargs)
    if key and key.name == "char" and key.char == "w":
        config.update_session(session, **{since!r})
    return key
terminal.read_key = read_key
mark = menu.continue_mark
menu.continue_mark = lambda *a, **kw: (mark(*a, **kw), print("<marked>", flush=True))[0]
with closing("""
        screen = Screen(self, child=down("astra").replace("with closing(", hook, 1))
        screen.frame()
        mark = len(screen.text())
        os.write(screen.master, RIGHT * column + b"w")
        screen.saw("<marked>", after=mark)
        shown = screen.through(b"")
        self.assertEqual({key: screen.record()[key] for key in since}, since)
        self.assertNotIn("continue_with", screen.record())
        return [line.strip() for line in shown]

    def test_the_orchestrator_made_main_is_refused_unsaid(self):
        last, *under = self.pressed(0, {"orchestrator": "fable"})[-3:]
        self.assertTrue(last.startswith("MiMo V2.6 Pro "), last)
        self.assertEqual(under, ["", "↑↓←→ move   esc back"])

    def test_a_builder_made_main_taking_off_leaves_no_pair_so_refused(self):
        self.assertIn("6 Astra cannot build: not logged in",
                      self.pressed(1, {"workers": ["fable", "astra"], "reviewers": ["opus"]}))


class RowsSayWhatTheirPagesHold(unittest.TestCase):
    def test_your_runs_says_its_pages_first_line_once_it_was_counted(self):
        for tasks, live, said in ((44, 23, "52% merged  2.9 h of work a merged task"), (12, 6, "12 tasks")):
            home = home_of([("now", tasks, live, {})])
            self.addCleanup(home.close)
            term = Terminal(home, size=(100, 40), env=ENV)
            self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                            server=SERVER)
            of = lambda text: re.compile(rf"(?m)^[ ›] Your runs{text}$").search
            term.wait("esc leave")
            term.keys("c")
            term.wait(of(" *"))         # nothing is counted for the row
            term.keys("Escape")
            term.open("Your runs")
            term.wait(f"Your team   {tasks} tasks")
            term.keys("Escape")
            term.wait(of(f" +{said} *"))
        # mark a second builder with no tasks, break the count and unmark Bolt: the figures stay
        screen = term.screen().split("\n")
        bolt, col = next((n, line.index("■ max") + 1) for n, line in enumerate(screen, 1)
                         if "■ max" in line)
        crux = next(n for n, line in enumerate(screen, 1) if "Crux 2[" in line)
        term.type(f"\x1b[<0;{col};{crux}M\x1b[<0;{col};{crux}m")
        term.wait(lambda s: re.search(r"Crux 2\[ +□ +\[?■", s))
        count = home.path / ".agentkit/state/your-runs.json"
        raw = json.loads(count.read_bytes())
        for role, key, lit in (("executor", "Up", "› Bolt 3"), ("reviewer", "Down", "› Crux 2[")):
            bad = json.loads(json.dumps(raw))
            bad["teams"][0][role].pop("effort")
            count.write_text(json.dumps(bad))
            term.keys(key)
            term.wait(lambda s, lit=lit: lit in s and of(f" +{said} *")(s))
        count.write_text(count.read_text()[:500])
        term.type(f"\x1b[<0;{col};{bolt}M\x1b[<0;{col};{bolt}m")
        term.wait(lambda s: re.search(r"Bolt 3 +□ +\[?□", s) and of(f" +{said} *")(s))


if __name__ == "__main__":
    unittest.main()

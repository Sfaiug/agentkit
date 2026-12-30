"""Finding 7: every phone menu action stays reachable within the screen; offline.

A typo in the picker is asked again rather than closing the connection, twelve seats and a
dozen runs are paged by the terminal's height with the row numbers kept, and a seat's status
bar says the row's own words with the one key beside them.  Fake adapters stand in for every
harness, the seats
live on the agentkit-test socket in a private socket directory, and the phone is a second
tmux server beside it whose pane runs the real `ak attach --client` at 40x24 and 120x30.  No
model is called and nothing of the owner's is read or written.

Set PHONE_MENU_CAPTURES=<dir> to keep every screen the walk reads, named by terminal size and
step, for a reviewer to attach to the PR.
"""

from contextlib import ExitStack, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, look, menu, notify, orch, run, statusbar, terminal, watch
from agentkit import record as run_record
from fixtures import meters
from fixtures.clock import Clock
from fixtures.sandbox import menu_input

REAL_TMUX = shutil.which("tmux")
SOCKET = "agentkit-test"
LONG_NAME = "zz-very-long-session-name-for-a-narrow-p"    # NAME_CAP characters; sorts last
STAND_IN = "stand-in harness: no model call"
# What each seat here asks the owner: a seat with nothing asked rests, `idle`, with no reason
# under its word, and these pages are laid out for rows that carry one.
ASKED = "waiting for you"
# A guard against a hung tmux screen, never a claim about speed.
HANG = 180
LONG_REASON = ("reviewer astra died on API/transport errors 3 times and no eligible reviewer is "
               "left on another provider; waiting for review. See {}/round-1-reviewer*/stderr.log "
               "and the round summaries in result.md before deciding whether to resume")
NUMBERED = re.compile(r"^\s*[›>]?\s*(\d+) {2,}\S")    # a seat or run row, highlighted or not, in a box or not
MARKED = re.compile(r"^\s*[›>] +(\d+) {2,}\S")    # the highlighted seat row, and its number (in a box, padded)


class Sandbox(unittest.TestCase):
    """Temporary state under the repo, private socket directories, fake adapters, no network."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-phone-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        # the socket directories are the system temp's: a unix socket path is capped near 108
        # bytes, which a worktree's path plus `tmux-<uid>/agentkit-test` is already past
        sockets = tempfile.TemporaryDirectory(prefix="phone-tmux-")
        self.addCleanup(sockets.cleanup)
        self.seats_dir = Path(sockets.name) / "seats"
        self.phone_dir = Path(sockets.name) / "phone"
        for path in (self.seats_dir, self.phone_dir, self.root / "bin", self.root / "adapters",
                     self.home / ".agentkit" / "state"):
            path.mkdir(mode=0o700, parents=True)
        real_git = shutil.which("git")
        # nothing on the menu path pulls the checkout any more, and a `git pull` from here
        # would still not reach the network; everything else git is asked stays answered
        self.script(self.root / "bin" / "git", '#!/bin/sh\ncase " $* " in *" pull "*) exit 1 ;; esac\n'
                    f'exec {shlex.quote(real_git)} "$@"\n')
        for executable in ("gh", "claude", "codex", "muse", "curl", "ssh"):
            self.script(self.root / "bin" / executable,
                        f'#!/bin/sh\necho "{executable}: external call forbidden" >&2\nexit 97\n')
        command = shlex.join(["sh", "-c", f"echo {shlex.quote(STAND_IN)}; exec sleep 600"])
        for harness in ("claude", "codex", "muse"):
            # a Codex or Muse TUI takes no conversation id, and their adapters say so with 3
            refuse = '[ "${5:-}" = new ] && exit 3; ' if harness != "claude" else ""
            self.script(self.root / "adapters" / f"{harness}.sh", '#!/usr/bin/env bash\n'
                        'case "${1:-}" in\n'
                        '  usage) printf \'%s\\n\' \'{"meters":[],"error":"unknown: fake"}\' ;;\n'
                        f'  interactive) {refuse}printf \'%s\\n\' {shlex.quote(command)} ;;\n'
                        'esac\nexit 0\n')
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("TMUX", "COLUMNS", "LINES", "NO_COLOR")}
        self.env.update({
            "HOME": str(self.home), "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_PARENT_RUN": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_TMUX_SOCKET": SOCKET,
            "TMUX_TMPDIR": str(self.seats_dir), config.ADAPTER_DIR_ENV: str(self.root / "adapters"),
            "GIT_CONFIG_GLOBAL": os.devnull, "PYTHONDONTWRITEBYTECODE": "1",
            # The assertions pin Unicode glyphs, page arrows included.
            "TERM": "xterm-256color", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # a menu leaves its reads and looks going: they end before this HOME goes
        threads = set(threading.enumerate())

        def settle():
            for thread in set(threading.enumerate()) - threads:
                # enumerate includes threads whose start() is still waiting for bootstrap.
                self.assertTrue(thread._started.wait(15), f"{thread.name} did not start")
                thread.join(15)

        self.addCleanup(settle)
        self.stack.enter_context(patch.dict(os.environ, self.env, clear=True))
        self.stack.enter_context(patch.object(config, "HOME", self.home / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        self.stack.enter_context(patch.object(config, "CODE", self.home / "code"))
        self.stack.enter_context(patch.object(terminal, "height", return_value=24))
        config.ensure_dirs()
        self.cfg = config.load()
        meters.read(config.STATE, self.cfg["providers"])

    def script(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def runs(self, count, reason=LONG_REASON):
        """`count` runs the `r` list offers: mostly finished, two to recover, one still going."""
        now = time.time()
        for n in range(1, count + 1):
            directory = config.RUNS / f"20260911-{n:02d}-audit-run"
            directory.mkdir()
            state = {"run_id": directory.name, "state": "pass", "verdict": "PASS",
                     "title": f"Audit a phone menu with a long task title {n}",
                     "launched_session": "phone-audit" if n % 2 else None, "scratch": True,
                     "executor": "opus", "reviewer": "astra", "rounds": 3,
                     "round_summaries": [{}], "started_at": now - 600, "finished_at": now - 60}
            if n in (3, 8):
                # told already: a notice typed into the seat would change the screen under test
                state.update(state="interrupted", interrupted_at=now - 30, recovery_pending=True,
                             recovery_notified="needs",
                             interruption_reason="Run process exited or its identity changed "
                                                 "before the loop recorded a verdict.")
                state.pop("finished_at")
            if n == 3:
                # a review that ran out of providers, with the diagnostic the loop really writes
                state.update(state="exhausted", error=reason.format(directory))
            elif n == count:
                state.update(state="running", finished_at=None, **run_record.process_owner())
            run_record.save_state(directory, state)


# --- offline: the picker, the pages and the bar -----------------------------


class Picker(Sandbox):
    def test_a_typo_is_asked_again_and_what_was_answered_stands(self):
        answers, prompts = iter(["z", "8", ""]), []

        def typed(prompt):
            prompts.append(prompt)
            sys.stdout.write(prompt)
            return next(answers)
        with patch.object(terminal, "readline", side_effect=typed), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.prompt_orchestrator(self.cfg, "opus", {}, ""), "opus")
        text = out.getvalue()
        for typo in ("'z'", "'8'"):
            self.assertIn(f"not a choice: {typo}", text)
        self.assertEqual(prompts.count("Orchestrator [opus]: "), 3)
        # the choices are drawn again under each typo: on a phone they scroll off
        self.assertEqual(text.count("  1 fable · 2 opus · 3 astra · 4 spark · 5 grok · 6 gemini · 7 mimo"), 3)
        # end of input takes the default, so a script -- or a phone that hung up -- never loops
        with patch.object(terminal, "readline", return_value=None), redirect_stdout(io.StringIO()):
            self.assertEqual(orch.prompt_orchestrator(self.cfg, "astra", {}, ""), "astra")
        # the menu's `n` asks the name first, then the same orchestrator question from a pipe
        answers = iter(["", "3", "all"])
        with patch.object(terminal, "readline", side_effect=lambda prompt:
                          (sys.stdout.write(prompt), next(answers))[1]), \
                patch.object(orch, "sessions", return_value=[]), \
                patch.object(orch.usage, "collect", return_value={}), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(orch, "launch"), patch.object(menu, "open_session"), \
                patch.object(orch, "CHARACTERS", ("new",)), redirect_stdout(io.StringIO()):
            self.assertEqual(menu.new_session(self.cfg, dry_run=False), "new")
        record = json.loads(config.session_path("new").read_text())
        self.assertEqual(record["orchestrator"], "astra")
        self.assertEqual(record["workers"], config.offered(self.cfg))

    def test_model_lines_fit_forty_columns_without_splitting_an_id(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["models"]["spark"]["model"] = "muse-spark-1.3-contributor-extended-context-preview-2026-09"
        with patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "readline", side_effect=[""]), \
                redirect_stdout(io.StringIO()) as out:
            orch.prompt_orchestrator(cfg, "fable", {}, "")
            lines = [line for line in out.getvalue().splitlines() if line.strip()]
            self.assertEqual(lines, ["  1 fable · 2 opus · 3 astra · 4 spark · 5 grok · 6 gemini · 7 mimo"])
            self.assertNotIn("claude-fable-5-1", "\n".join(lines))
            self.assertNotIn("extended-context", "\n".join(lines))
        # long names wrap between entries at forty columns, every name whole
        names = ["Company-Website-Redesign", "customer-portal-web-app", "newsletter-tool"]
        with patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "readline", side_effect=[""]), \
                redirect_stdout(io.StringIO()) as out:
            terminal.ask("Project", "none", names, zero="none", allow=lambda answer: None)
        lines = [line for line in out.getvalue().splitlines() if line.strip()]
        self.assertTrue(len(lines) > 1, lines)
        for line in lines:
            self.assertTrue(line.startswith("  "), line)
            self.assertLessEqual(terminal.cells(line), 40, line)
        for name in names + ["0 none"]:
            self.assertIn(name, out.getvalue())

    def test_the_workers_prompt_wraps_on_a_phone(self):
        seen = []

        def typed(prompt=""):
            seen.append(prompt)
            return ""

        cfg = copy.deepcopy(self.cfg)
        cfg["defaults"]["workers"] = config.offered(cfg)   # seven names: the prompt has to wrap
        with patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "readline", side_effect=typed), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.prompt_workers(cfg), config.offered(cfg))
        lines = [line for line in out.getvalue().splitlines() + seen if line.strip()]
        self.assertTrue(lines)
        for line in lines:
            self.assertLessEqual(terminal.cells(line), 40, line)
        self.assertTrue(seen[-1].rstrip().endswith("mimo]:"), seen)
        self.assertIn("Workers", out.getvalue())


class Pages(Sandbox):
    def seats(self, count):
        names = [f"seat-{n:02d}" if n < count else LONG_NAME for n in range(1, count + 1)]
        for name in names:
            notify.record(name, "needs", ASKED)
        return [{"name": name, "created": time.time() - 5, "attached": False, "exited": False,
                 "legacy": False, "resumable": False} for name in names]

    def draw(self, seats, width, height, page=0, keys=menu.KEYS):
        with patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=height), \
                redirect_stdout(io.StringIO()) as out:
            drawn = menu.draw(self.cfg, seats, keys, page)
        return out.getvalue().splitlines(), drawn

    @staticmethod
    def numbers(lines):
        return {int(m.group(1)) for line in lines for m in [NUMBERED.match(line)] if m}

    def test_pages_fit_the_height_and_rows_keep_their_numbers(self):
        seats = self.seats(12)
        usage = re.compile(r"^  Claude +[—━╸─\d]", re.M)   # its grid, or its one line
        # Every page keeps the usage and the keys: the whole block where it fits with a few rows
        # under it, else its one line; a screen too short for that drops the frame as well.
        for width, height, keys in (
                (40, 24, menu.KEYS), (100, 30, menu.KEYS), (40, 12, menu.KEYS),
                (30, 14, menu.KEYS), (78, 19, menu.KEYS), (38, 22, menu.KEYS),
                (38, 10, menu.KEYS)):
            with self.subTest(width=width, height=height):
                seen, pages = [], None
                for page in range(20):
                    lines, (drawn, pages) = self.draw(seats, width, height, page, keys)
                    if page >= pages:
                        self.assertEqual(drawn, pages - 1)     # asked past the end: the last page
                        break
                    self.assertEqual(drawn, page)
                    text = "\n".join(lines)
                    # the whole page, the prompt and the answer's line are within the height
                    self.assertLessEqual(len(lines) + 2, height, text)
                    self.assertTrue(all(terminal.cells(line) <= width for line in lines))
                    self.assertRegex(text, usage)
                    # no page without a seat on it, and the numbers run on from page to page
                    numbers = sorted(self.numbers(lines))
                    self.assertTrue(numbers, text)
                    self.assertEqual(numbers, list(range(len(seen) + 1, len(seen) + len(numbers) + 1)))
                    seen += numbers
                    for key in ("j more", "k previous"):    # on one key line, or on two
                        self.assertEqual(any(key in line for line in lines), pages > 1, key)
                    if pages > 1:     # where the owner is, on the key line
                        self.assertTrue(any(line.startswith(f"  {page + 1} / {pages}")
                                            for line in lines), text)
                self.assertEqual(seen, list(range(1, 13)))
        # a screen that holds every seat and what each asks keeps the whole block, on one page
        lines, drawn = self.draw(seats, 100, 45)
        self.assertEqual(drawn, (0, 1))
        self.assertIn("60% left", "\n".join(lines))          # the grid, not its readings
        # a small screen, one seat listed: the usage keeps every reading, the frame
        # giving way first
        lines, drawn = self.draw(self.seats(1), 38, 14)
        self.assertEqual(drawn, (0, 1))
        self.assertLessEqual(len(lines) + 2, 14, "\n".join(lines))
        self.assertRegex("\n".join(lines), usage)
        self.assertIn("ChatGPT", "\n".join(lines))
        # one page draws exactly what it always drew: no page keys and no range
        lines, drawn = self.draw(self.seats(3), 40, 24)
        self.assertEqual(drawn, (0, 1))
        self.assertNotIn("j more", "\n".join(lines))
        self.assertEqual(self.draw(self.seats(3), 40, 24, page=7)[1], (0, 1))

    def test_the_loop_turns_pages_and_answers_a_number_from_any_page(self):
        seats = self.seats(12)
        opened = []
        # short enough to page: the loop turns whole seat blocks and answers a
        # number from whichever page is up
        with patch.object(menu.orch, "listing", return_value=seats), \
                patch.object(menu.orch, "job_notices", return_value=[]), \
                menu_input(side_effect=["j", "k", "j", "j", "j", "12", "3", ""]), \
                patch.object(menu, "open_session",
                             side_effect=lambda cfg, s, dry, **_kw: opened.append(s["name"])), \
                patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "height", return_value=17), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(menu.loop(self.cfg), 0)
        marks = re.findall(r"(?m)^  (\d+) / 3\b", out.getvalue())
        # three pages of five seats, the last turning to the first: the usage keeps its row
        self.assertEqual(marks, ["1", "2", "1", "2", "3", "1", "1", "1"])
        self.assertEqual(opened, [LONG_NAME, "seat-03"])   # 12 answered from the first page

    def test_the_menu_has_no_runs_list(self):
        self.assertFalse(hasattr(menu, "runs_listing"))
        self.assertFalse(hasattr(menu, "runs"))
        self.assertFalse(hasattr(menu, "watch_run"))
        self.assertNotIn("r runs", menu.KEYS)
        with patch.object(menu.orch, "listing", return_value=[]), \
                patch.object(menu.orch, "job_notices", return_value=[]), \
                patch.object(menu, "draw", return_value=(0, 1)), \
                menu_input(side_effect=["r", ""]), \
                patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(menu.loop({}), 0)
        self.assertIn("not a key: 'r'", out.getvalue())


class Recovery(Sandbox):
    def test_the_menu_has_no_recovery_screen(self):
        self.assertFalse(hasattr(menu, "recover_run"))
        self.assertFalse(hasattr(menu, "RECOVER"))
        self.assertFalse(hasattr(menu, "watch_run"))
        self.assertFalse(hasattr(menu, "page"))
        self.assertFalse(hasattr(menu, "Feed"))


class Bar(Sandbox):
    def test_the_bar_is_the_row_s_values_and_the_one_key(self):
        top, why, key, title = statusbar.lines("herdr", "working", "tasks x 2/5")
        self.assertIn(terminal.state_text("working"), top)
        self.assertTrue(top.endswith("   tasks x 2/5"), top)
        self.assertEqual(why, "")
        self.assertTrue(key.startswith("#[fg=#868d97]Ctrl-b m#["), key)
        self.assertEqual(title, "herdr · working")
        for hint in ("Ctrl-b d", "back to menu", "menu here"):
            self.assertNotIn(hint, top + why + key)

    def test_reviewed_text_is_pinned_independently_of_the_renderer(self):
        # Smoke compares the installed tmux options with these same literal expectations.
        env = {**os.environ, "TERM": "xterm-256color", "LC_ALL": "C.UTF-8"}
        env.pop("NO_COLOR", None)
        key = "#[fg=#868d97]Ctrl-b m#[fg=#acb4bd]  menu #[default]"
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(statusbar.lines("herdr", "working", "tasks x 2/5"),
                             (" #[fg=#000000,bg=#4da3ff] ● working #[default]        #[bold]herdr#[nobold]   tasks x 2/5",
                              "", key, "herdr · working"))
            self.assertEqual(statusbar.lines("herdr"),
                             (" #[bold]herdr#[nobold]", "", key, "herdr"))


# --- the phone: real tmux at 40x24 and 120x30 -------------------------------


def run_tmux(env, *args):
    return subprocess.run(["tmux", "-L", SOCKET, *args], env=env, text=True,
                          capture_output=True, timeout=HANG)


class Terminal:
    """A phone-sized tmux client of its own, on a socket directory beside the seats'.

    Its pane runs the real menu, and what the pane shows is what the phone would: the menu,
    then the seat the menu attaches with its status bar, then the menu again.  Nested on
    purpose -- the outer server is the terminal and the inner one is agentkit's -- and both
    are `agentkit-test` in directories of this test's own.
    """

    def __init__(self, case, width, height):
        self.case, self.width, self.height, self.shots = case, width, height, 0
        self.label = f"{width}x{height}"       # the walk's size; a resize is named in the shot
        self.env = {**case.env, "TMUX_TMPDIR": str(case.phone_dir)}
        self.captures = os.environ.get("PHONE_MENU_CAPTURES")
        conf = case.root / "phone.conf"
        conf.write_text("set -g remain-on-exit on\n")   # a menu that exits leaves its last screen
        ak = shlex.join([sys.executable, str(REPO / "bin" / "ak"), "attach", "--client"])
        command = f"env -u TMUX TMUX_TMPDIR={shlex.quote(str(case.seats_dir))} {ak}"
        self.tmux("-f", str(conf), "new-session", "-d", "-s", "phone",
                  "-x", str(width), "-y", str(height), command)

    def tmux(self, *args, check=True):
        proc = run_tmux(self.env, *args)
        if check:
            self.case.assertEqual(proc.returncode, 0, (args, proc.stdout, proc.stderr))
        return proc.stdout

    def screen(self):
        return [line.rstrip() for line in
                self.tmux("capture-pane", "-p", "-t", "phone").rstrip("\n").split("\n")]

    def dead(self):
        return self.tmux("display-message", "-p", "-t", "phone", "#{pane_dead}").strip() == "1"

    def shot(self, what, screen):
        self.shots += 1
        if self.captures:
            slug = re.sub(r"[^a-z0-9]+", "-", what.lower()).strip("-")[:40]
            size = f"{self.width}x{self.height}"
            at = "" if size == self.label else f"at-{size}-"
            path = Path(self.captures) / f"{self.label}-{self.shots:02d}-{at}{slug}.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(screen).rstrip() + "\n")

    def wait(self, ready, what, timeout=HANG):
        deadline = time.monotonic() + timeout
        while True:
            screen = self.screen()
            if ready(screen):
                self.shot(what, screen)
                return screen
            self.case.assertFalse(self.dead(), f"the menu exited before {what}:\n" + "\n".join(screen))
            self.case.assertLess(time.monotonic(), deadline,
                                 f"timed out waiting for {what}:\n" + "\n".join(screen))
            time.sleep(0.1)

    def until(self, *texts, absent=(), prompt=None, timeout=HANG, drawn=lambda screen: True):
        """The screen once every text is on it, none of `absent` is, `prompt` ends it and it is
        `drawn`."""
        def ready(screen):
            joined = "\n".join(screen)
            last = next((line for line in reversed(screen) if line.strip()), "")
            return (all(text in joined for text in texts) and not any(a in joined for a in absent)
                    and (prompt is None or last.endswith(prompt)) and drawn(screen))
        return self.wait(ready, " & ".join(texts) or f"prompt {prompt!r}", timeout)

    def type(self, text):
        """A line, answered with Enter: what a question under the menu reads."""
        if text:
            self.tmux("send-keys", "-t", "phone", "-l", text)
        self.tmux("send-keys", "-t", "phone", "Enter")

    def press(self, text):
        """Keys and no Enter: the menu acts on each the moment it is pressed."""
        self.tmux("send-keys", "-t", "phone", "-l", text)

    def keys(self, *keys):
        self.tmux("send-keys", "-t", "phone", *keys)

    def menu(self, *texts):
        """Back to the menu from the seat."""
        self.keys("C-b", "m")
        return self.until("esc leave", *texts, prompt="esc leave")

    def resize(self, width, height):
        self.width, self.height = width, height
        self.tmux("resize-window", "-t", "phone", "-x", str(width), "-y", str(height))

    def redraw(self, *texts, prompt="esc leave"):
        """Wait for the resize's SIGWINCH to draw at the new size. A key sent before the pty
        has resized can draw at the old size. The full frame's header and rule must have the
        new width, and every frame ends two lines above the bottom, its keys last."""
        def drawn(screen):
            return (len(screen) == self.height - 2
                    and all(terminal.cells(line) <= self.width for line in screen)
                    and (not screen[0].startswith("agentkit")
                         or terminal.cells(screen[0]) == self.width
                         and screen[1] == "─" * self.width))
        return self.until(*texts, prompt=prompt, drawn=drawn)


class Synchronization(Sandbox):
    def test_a_resize_waits_for_the_new_frame_without_sending_keys(self):
        def frame(width):
            return [f"{'agentkit':<{width - 5}}12:34", "─" * width,
                    *[""] * 25, "  esc leave"]

        old, new = frame(40), frame(100)
        # Both fit the new terminal's bounds; the header can arrive before the rule.
        partial = [new[0], *old[1:]]
        phone = Terminal.__new__(Terminal)
        phone.case, phone.width, phone.height = self, 100, 30
        with patch.object(phone, "screen", side_effect=[old, partial, new]), \
                patch.object(phone, "dead", return_value=False), \
                patch.object(phone, "shot"), patch.object(phone, "keys") as keys, \
                patch(f"{__name__}.time", Clock(lambda _: None)):
            self.assertEqual(phone.redraw("esc leave"), new)
        keys.assert_not_called()


@unittest.skipUnless(REAL_TMUX, "tmux not installed")
class Phone(Sandbox):
    def setUp(self):
        super().setUp()
        for directory in (self.phone_dir, self.seats_dir):
            self.addCleanup(self.stop_server, directory)

    def stop_server(self, directory):
        # kill-server returns before the session-closed hooks finish touching STATE.
        # The server itself waits for them.
        env = {**self.env, "TMUX_TMPDIR": str(directory)}
        pid = run_tmux(env, "display-message", "-p", "#{pid}").stdout
        if pid:
            fd = os.pidfd_open(int(pid))
            try:
                run_tmux(env, "kill-server").check_returncode()
                self.assertTrue(select.select([fd], [], [], HANG)[0], f"tmux still up in {directory}")
            finally:
                os.close(fd)

    def seat(self, name, orchestrator="astra", made=None):
        """A seat on the seats server the way `ak orch` starts one, holding a stand-in that asks
        the owner something; first launched at `made`, or now."""
        config.save_session(self.cfg, name, orchestrator, ["opus"],
                            {"cwd": str(self.home), "created": made or time.time()})
        orch.start(name, self.home, ["sh", "-c", f"echo {shlex.quote(STAND_IN)}; exec sleep 600"])
        notify.record(name, "needs", ASKED)

    def has_seat(self, name):
        return run_tmux(self.env, "has-session", "-t", f"={name}").returncode == 0

    def retain(self, name):
        # The pane must stay dead. Its reopen job can outlive the server and write during cleanup.
        with patch.object(orch, "hook_options", return_value={**orch.hook_options(), "pane-died": ""}):
            orch.start(name, self.home, ["sh", "-c", "exit 0"])
        deadline = time.monotonic() + HANG
        while run_tmux(self.env, "display-message", "-p", "-t", f"={name}:",
                       "#{pane_dead}").stdout.strip() != "1":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def exited(self, *names):
        for name in names:
            config.save_session(self.cfg, name, "astra", ["opus"],
                                {"cwd": str(self.home), "created": time.time()})
            self.retain(name)
        rows = {s["name"]: s for s in orch.listing(reconcile=False)}
        self.assertTrue(all(rows[name]["exited"] for name in names))
        return [rows[name] for name in names]

    def option(self, name, option):
        result = run_tmux(self.env, "show-options", "-v", "-t", f"={name}:", option)
        result.check_returncode()
        return result.stdout.strip()

    def published(self, name, word):
        self.assertEqual(watch.seat_read(name)["word"], word)
        self.assertEqual(self.option(name, "set-titles-string"), f"{name} · {word}")

    def fits(self, screen, width, height):
        self.assertLessEqual(len(screen), height)
        for line in screen:
            self.assertLessEqual(terminal.cells(line), width, line)

    def whole_page(self, screen, width, height):
        """A drawn page: title on the first line, the keys on the last, nothing scrolled off."""
        self.fits(screen, width, height)
        self.assertTrue(screen[0].startswith("agentkit"), "\n".join(screen))
        self.assertTrue(next(line for line in reversed(screen) if line.strip()).endswith("esc leave"),
                        "\n".join(screen))

    @staticmethod
    def numbers(lines):
        return {int(m.group(1)) for line in lines for m in [NUMBERED.match(line)] if m}

    @staticmethod
    def marked(lines):
        """The number of the highlighted seat, or None where no row is highlighted."""
        return next((int(m.group(1)) for line in lines for m in [MARKED.match(line)] if m), None)

    def moved(self, phone, key, lines):
        """The screen once `key` has moved the highlight one row on from the seat it is on in
        `lines`: on those rows under the same place on the key line, or past them under the next
        page's.

        Pages split the rows the same way wherever the highlight is, and a frame reaches the
        pane in pieces from the top: a capture inside one has the new rows over the old place,
        or over none where its line is cleared, however long the rest takes to come.
        """
        at, rows, place = self.marked(lines), self.numbers(lines), self.place(lines)
        step = {"Up": -1, "k": -1, "Down": 1, "j": 1}[key]
        stays = at + step in rows
        number, _, pages = place.partition(" / ")
        want = place if stays else f"{int(number) + step} / {pages}"
        phone.keys(key)

        def ready(screen):
            last = next((line for line in reversed(screen) if line.strip()), "")
            return (self.marked(screen) == at + step and self.place(screen) == want
                    and (self.numbers(screen) == rows) == stays and last.endswith("esc leave"))
        return phone.wait(ready, f"the highlight moved by {key} off {at}")

    def turned(self, phone, before):
        """The runs screen once an m/k press has taken effect: its rows changed.

        The frame title, the key line and the prompt are the same on every
        page, so waiting for them alone returns the page that is already up
        and the next press skips one; the row numbers move on every turn.
        """
        def ready(screen):
            joined = "\n".join(screen)
            last = next((line for line in reversed(screen) if line.strip()), "")
            return ("agentkit · runs" in joined and self.numbers(screen) != before
                    and last.endswith("q back:"))
        return phone.wait(ready, "the turned runs page")

    def every_page(self, phone, screen, of):
        """Move the highlight to the top seat and down to the last, collecting the row numbers
        each page shows: the page up is the one the highlight is on, so a row below a page's
        last turns it, and a row above its first turns it back.  Every seat here is in the same
        state, so the rows run in their numbers' order and the top one is 1.
        """
        while self.marked(screen) != 1:
            screen = self.moved(phone, "k", screen)
        seen, headings = set(), []
        for _ in range(of):
            seen |= self.numbers(screen)
            # with the keyboard the key line starts with the page's place
            heading = self.place(screen)
            self.assertRegex(heading, r"^\d+ / \d+$")
            self.assertNotIn("j more", "\n".join(screen))
            if heading not in headings:
                headings.append(heading)
            if self.marked(screen) == of:
                break
            screen = self.moved(phone, "Down", screen)
        self.assertEqual(seen, set(range(1, of + 1)), headings)
        self.assertGreater(len(headings), 1)
        for _ in range(of):
            screen = self.moved(phone, "Up", screen)
            heading = self.place(screen)
            if heading != headings[-1]:
                break
        self.assertEqual(heading, headings[-2])
        return headings

    @staticmethod
    def place(lines):
        """The page up, `2 / 3`, as the key line's mark says it."""
        return next((m.group(1) for line in lines
                     for m in [re.search(r"←\s+(\d+ / \d+)\s+→", line)] if m), "")

    def stop_answered(self, phone):
        """`Stop` picked on the question `stop` asks under a row: Down onto it, then Enter."""
        phone.keys("Down")
        phone.wait(lambda screen: any(re.fullmatch(r"[›>] [×x] Stop", line.strip())
                                      for line in screen), "Stop highlighted")
        phone.keys("Enter")

    @staticmethod
    def row_marks(screen, at):
        """A model's three marks, beside its name or folded under it on a phone."""
        row = screen[at]
        for role, line in zip(orch.ROLE_HEADS, screen[at + 1:]):
            if not line.lstrip().startswith(role + " "):
                break
            row += line
        return "".join(char for char in row if char in "●○■□")

    def picked(self, phone, title, want):
        """Wait for the named model's own marks so the next press follows the last one's effect."""
        def ready(screen):
            joined = "\n".join(screen)
            last = next((line for line in reversed(screen) if line.strip()), "")
            return (any(title in line and self.row_marks(screen, at) == want
                        for at, line in enumerate(screen))
                    and "agentkit · new session" in joined
                    and last.endswith("esc back"))
        return phone.wait(ready, f"{title} marked {want}")

    def walk(self, width, height):
        narrow = width < 60
        phone = Terminal(self, width, height)
        screen = phone.until("no sessions; n starts one", "esc leave", prompt="esc leave")
        self.whole_page(screen, width, height)
        # n adds the new seat's row, and Tab its models on one screen that fits: astra below
        # opus and every worker added
        phone.press("n")
        phone.until("tab models", prompt="esc back")
        phone.keys("Tab")
        screen = phone.until("agentkit · new session", "orchestrates", "builds", "reviews",
                             prompt="esc back")
        self.fits(screen, width, height)
        # a phone gives each role a line of its own, which Up and Down take one by one
        lines, builds = (3, ("Down",)) if narrow else (1, ("Right", "Right"))
        phone.keys(*("Down",) * 2 * lines, "Space")  # astra orchestrates, two below fable, the first
        screen = self.picked(phone, "6 Astra", "●■■")
        phone.keys(*builds)                  # to the executor's mark, then every worker added
        # each by its full name, as much of it as a phone's screen holds
        for title, steps, want in (("Fable", ("Up", "Up"), "○■□"),
                                   ("Spark", ("Down",) * 3, "○■□"), ("Grok", ("Down",), "○■□"),
                                   ("4 Hyd", ("Down",), "○■□"), ("MiMo", ("Down",), "○■□")):
            phone.keys(*steps * lines, "Space")
            screen = self.picked(phone, title, want)   # executing, not reviewing
        self.fits(screen, width, height)
        phone.keys("Escape")                 # the picks back on the row, where Enter starts
        phone.until("tab models", prompt="esc back")
        phone.keys("Enter")
        # the unnamed seat opens in this terminal by a character's name, and its bar keeps the key
        screen = phone.until(STAND_IN, "↓  menu")
        self.fits(screen, width, height)
        bar = screen[-1]
        self.assertTrue(bar.endswith("↓  menu"), bar)
        first, = (name for name in orch.CHARACTERS if self.has_seat(name))
        # renamed the way an owner does, outside the menu; then back to the menu, on its row's
        # options: `models` opens its models and Esc comes back; n starts a second seat and opens
        # it; a number opens the other; `stop` stops the one left last
        with redirect_stdout(io.StringIO()):
            self.assertEqual(orch.main(["rename", first, "Phone Audit"]), 0)
        phone.menu("1   phone-au", "models")
        phone.keys("Right", "Right", "Enter")
        screen = phone.until("phone-audit", "esc back", prompt="esc back")
        self.fits(screen, width, height)
        phone.keys("Escape")
        screen = phone.until("esc leave", "1   phone-au", prompt="esc leave")
        record = json.loads(config.session_path("phone-audit").read_text())
        self.assertEqual((record["orchestrator"], record["workers"]),
                         ("astra", ["opus", "astra", "fable", "spark", "grok", "gemini", "mimo"]))
        phone.press("n")
        phone.until("tab models", prompt="esc back")
        phone.keys("acme", "Enter")          # the row's crew, as the last creation's: astra
        phone.until("acme", "↓  menu", absent=["esc leave"])
        self.assertTrue(self.has_seat("acme"))
        phone.menu("1   phone-au", "2   acme")     # in the order they were made
        phone.press("1")
        phone.until("   phone-a", absent=["esc leave"])   # its bar: line one cut on a phone
        phone.menu("2   acme")
        phone.press("2")
        phone.until("acme", absent=["esc leave"])
        phone.menu("stop")
        phone.keys(*["Right"] * 4, "Enter")
        phone.until("Stop acme and everything it runs?", "Keep", prompt="esc back")
        self.stop_answered(phone)
        # the stopped seat is off its project and on the past screen, numbered from 1 there, where
        # `x` asks first
        screen = phone.until("1   phone-au", "p past", absent=["acme"], prompt="esc leave")
        self.whole_page(screen, width, height)
        self.assertFalse(self.has_seat("acme"))
        self.assertEqual(self.marked(screen), 1)
        phone.press("p")
        screen = phone.until("past sessions", "1  acme", "x remove", prompt="esc back")
        self.fits(screen, width, height)
        self.assertEqual(self.marked(screen), 1)
        phone.press("x")
        phone.keys("Down", "Enter")       # Remove, on the card it asks on
        screen = phone.until("1   phone-au", "esc leave", absent=["acme", "p past"],
                             prompt="esc leave")
        self.whole_page(screen, width, height)
        # eleven more seats, one named at the cap: ten first launched before phone-audit, as
        # seats reopened from their records are, and one after. A laptop holds all twelve on
        # one page, the reason beside the word; a phone puts each reason on its own line,
        # so the same twelve page. The capped name is cut, never wrapped. The highlight stays
        # on phone-audit, now eleventh, and the page up is the one it is on.
        notify.record("phone-audit", "needs", ASKED)
        for n in range(2, 12):
            self.seat(f"audit-seat-{n:02d}", made=time.time() - 3600 + n)
        self.seat(LONG_NAME)
        phone.keys("F5")                     # a key that does nothing: a draw, and no more

        def announced(_screen):
            # A record alone can put a row on screen before its seat even starts. Opening
            # one suspends menu reads, so wait for all twelve bars to get their words first.
            titles = run_tmux(self.env, "list-sessions", "-F", "#{set-titles-string}")
            titles.check_returncode()
            return titles.stdout.count(" · needs you") == 12

        phone.wait(announced, "all twelve seats announced needs you")
        if narrow:
            # all twelve read: a read from before the last seat came lists eleven, and 12
            # pressed on those opens nothing. The twelfth row is up, or on a page after the
            # eleventh's, which is then not the last
            def twelve(screen):
                last = next((line for line in reversed(screen) if line.strip()), "")
                place = self.place(screen).split(" / ")
                return ("11   phone-au" in "\n".join(screen) and last.endswith("esc leave")
                        and (12 in self.numbers(screen) or len(place) == 2 and place[0] != place[1]))
            screen = phone.wait(twelve, "all twelve seats read")
            self.whole_page(screen, width, height)
            # every seat on the one page, or a page of them and where it is
            self.assertTrue(self.numbers(screen) == set(range(1, 13))
                            or re.fullmatch(r"\d+ / \d+", self.place(screen)), screen)
        else:
            screen = phone.until("esc leave", "12   zz-very-long-session-", prompt="esc leave")
            self.whole_page(screen, width, height)
            self.assertEqual(self.numbers(screen), set(range(1, 13)))
        self.assertEqual(self.marked(screen), 11)
        self.assertNotIn("j more", "\n".join(screen))
        # a number is answered from whichever page is up: 12 opens the twelfth seat, its two
        # digits inside half a second, and its bar says the row's own words; past the width
        # the other seats fold into a count before line one is cut with one ellipsis, and line
        # two keeps the one key whole
        phone.press("12")
        if narrow:
            screen = phone.until(STAND_IN, "↓  menu",
                                 f"! needs you    {LONG_NAME[:7]}… ! 11 need you")
        else:
            screen = phone.until(STAND_IN, "↓  menu", f"! needs you       {LONG_NAME}")
        top, bar = screen[-2:]
        self.fits(screen, width, height)
        if narrow:
            self.assertTrue(top.endswith(f"    {LONG_NAME[:7]}… ! 11 need you"), top)
        else:
            # the word the row shows opens the bar, then the name
            self.assertIn(f"! needs you       {LONG_NAME}", top)
        self.assertTrue(bar.endswith("↓  menu"), bar)
        phone.keys("C-b", "d")
        screen = phone.until("esc leave", prompt="esc leave")

        def full(screen):
            self.whole_page(screen, phone.width, phone.height)
            return screen
        # every number is answered where it stands, on one page or across them
        screen = full(screen)
        if not narrow:
            self.assertEqual(self.numbers(screen), set(range(1, 13)))
            self.assertNotIn("j more", "\n".join(screen))
        # back from a seat, the page up is the one its row is on
        phone.press("11")                    # phone-audit, made after the ten
        phone.until(STAND_IN, "   phone-a")
        screen = phone.menu()
        self.assertEqual(self.marked(screen), 11)
        if narrow:
            self.every_page(phone, screen, 12)
        # `c` lists the config, `i` and `r` are no keys and say nothing; its title, as a phone's
        # first page of rows ends over the highlighted model's line, before `Models`
        phone.press("c")
        phone.until("agentkit · config", "esc back")
        phone.keys("Escape")
        phone.until("esc leave", prompt="esc leave")
        phone.press("i")
        phone.until("esc leave", absent=["not a key"], prompt="esc leave")
        phone.press("r")
        screen = phone.until("esc leave", absent=["not a key"], prompt="esc leave")
        # the terminal turned, then held short: the layout follows on the next redraw
        phone.resize(100, 30)
        screen = phone.redraw("12   zz-very-long-session-", "esc leave")
        self.whole_page(screen, 100, 30)
        self.assertNotIn("j more", "\n".join(screen))
        phone.resize(40, 12)
        screen = phone.redraw("esc leave", "/")
        # held short the frame goes compact: heading, rows, keys and prompt only
        self.fits(screen, 40, 12)
        self.assertNotIn("no reading yet", "\n".join(screen))
        self.every_page(phone, screen, 12)
        phone.press("11")
        phone.until(STAND_IN, "   phone-a")
        self.assertEqual(self.marked(phone.menu(" / ")), 11)
        phone.resize(width, height)
        # the frame is back at the new size, on the page the highlight is on
        screen = phone.redraw("agentkit", "esc leave")
        self.whole_page(screen, width, height)
        # the twelfth seat's `stop` stops it once `Stop` answers the question under its row, on
        # whichever page it is; Esc leaves without a word of error
        screen = self.moved(phone, "j", screen)          # from phone-audit, eleventh, to twelfth
        self.assertEqual(self.marked(screen), 12)
        phone.press("12")
        phone.until(STAND_IN, absent=["esc leave"])
        phone.menu("stop")
        phone.keys(*["Right"] * 4, "Enter")
        screen = "\n".join(phone.until("everything it runs?", "Keep", prompt="esc back"))
        if narrow:   # the name is wider than the question's room, so it breaks where it must
            self.assertIn(LONG_NAME[:30], screen)
        else:
            self.assertIn(f"Stop {LONG_NAME} and everything it runs?", screen)
        self.stop_answered(phone)
        # stopped, the seat is on the past screen with its number, and x there removes it
        screen = phone.until("esc leave", "p past", absent=[LONG_NAME[:20]], prompt="esc leave")
        phone.press("p")
        screen = phone.until("past sessions", f"1  {LONG_NAME[:10]}", prompt="esc back")
        self.fits(screen, width, height)
        phone.press("x")
        phone.keys("Down", "Enter")       # Remove, on the card it asks on
        screen = phone.until("esc leave", absent=[LONG_NAME[:20], "p past"], prompt="esc leave")
        self.whole_page(screen, width, height)
        self.assertFalse(self.has_seat(LONG_NAME))
        self.assertTrue(self.has_seat("phone-audit"))
        phone.keys("Escape")
        deadline = time.monotonic() + HANG
        while not phone.dead():
            self.assertLess(time.monotonic(), deadline, "\n".join(phone.screen()))
            time.sleep(0.1)
        self.assertEqual(phone.tmux("display-message", "-p", "-t", "phone",
                                    "#{pane_dead_status}").strip(), "0")

    def test_forty_columns_by_twenty_four_rows(self):
        self.walk(40, 24)

    def test_a_hundred_and_twenty_columns_by_thirty_rows(self):
        self.walk(120, 30)

    def test_a_delayed_look_shares_the_listing_after_respawn_and_replacement(self):
        names = ["acme", "acme-api", "acme-docs", "acme-site"]
        old = self.exited(*names)
        run_tmux(self.env, "new-session", "-d", "-s", "shell", "sleep 600").check_returncode()
        with look.one_look():
            look.once("listed, for the bars", statusbar.sessions)
            with look.aside():
                for name in names:
                    if name == "acme":
                        run_tmux(self.env, "respawn-pane", "-t", "=acme:", "sleep 600").check_returncode()
                        notify.record(name, "needs", ASKED)
                    else:
                        run_tmux(self.env, "kill-session", "-t", f"={name}").check_returncode()
                        self.seat(name)
                    menu.seat_row_state(self.cfg, orch.own_seat(name))
                    self.published(name, "needs you")
            with patch.object(statusbar, "sessions", wraps=statusbar.sessions) as listing, \
                    patch.object(orch, "live_panes", wraps=orch.live_panes) as panes:
                menu.v5o_groups(self.cfg, old, [], looked={})
            for name in names:
                self.published(name, "needs you")
                self.assertEqual(watch.seat_read(name)["reason"], ASKED)
            listing.assert_called_once()
            panes.assert_called_once()

    def test_a_task_write_during_the_look_expires_the_shared_bar_listing(self):
        idle, working = "acme-idle", "acme-work"
        old = self.exited(idle, working)
        now = time.time()

        def job(run_id, **changes):
            directory = config.RUNS / run_id
            directory.mkdir(exist_ok=True)
            state = dict(run_id=run_id, title=run_id, launched_session=working,
                         state="running", started_at=now, **run_record.process_owner())
            run_record.save_state(directory, {**state, **changes})

        def check_tasks():
            tasks = menu.seat_tasks(working)
            counts.append(len(tasks))
            self.assertTrue(statusbar.told_tasks(self.option(working, statusbar.TOLD), tasks))
            self.assertEqual(self.option(working, statusbar.WHY), menu.squares(tasks, tmux=True))

        def during_look(session, **kw):
            if session["name"] == working:
                job("second")
                statusbar.reconcile_tasks({working: menu.seat_tasks(working)}, menu.seat_tasks)
                check_tasks()
                job("second", state="pass", merged=True, finished_at=now)
            return capture(session, **kw)

        capture, looked, counts = watch.look_at, {}, []
        job("first")
        with patch.object(time, "time", return_value=now):
            menu.v5o_groups(self.cfg, old, [], looked=looked)
            self.published(idle, "idle")
            self.published(working, "working")
            with patch.object(statusbar, "sessions", wraps=statusbar.sessions) as listing:
                menu.v5o_groups(self.cfg, old, [], looked=looked)
            listing.assert_called_once()
            check_tasks()

            run_tmux(self.env, "respawn-pane", "-t", f"={working}:", "sleep 600").check_returncode()
            menu.seat_row_state(self.cfg, orch.own_seat(working))
            with patch.object(watch, "look_at", during_look):
                menu.v5o_groups(self.cfg, old, [], looked=looked)
            self.published(working, "working")
            self.assertEqual(watch.seat_read(working)["reason"], "1 running · first")
            check_tasks()
            self.assertEqual(counts, [1, 2, 1])

    def test_stale_record_only_row_cannot_close_an_open_seat(self):
        config.save_session(self.cfg, LONG_NAME, "astra", ["opus"],
                            {"cwd": str(self.home), "created": time.time()})
        listing = lambda: next(s for s in orch.listing(reconcile=False) if s["name"] == LONG_NAME)
        old = listing()
        self.assertTrue(old.get("restart") and not old.get("exited"))
        orch.start(LONG_NAME, self.home, ["sh", "-c", f"echo {shlex.quote(STAND_IN)}; exec sleep 600"])
        notify.record(LONG_NAME, "needs", ASKED)
        draw = lambda s: menu.seat_row_state(self.cfg, s, look=True, records=[], number=12)

        # Even before any fresh draw and inside a look whose earlier statusbar listing missed it,
        # the stale record-only row sees the live seat, records it and draws its bar.
        with look.one_look({"listed, for the bars": None}):
            first = draw(old)
        self.assertEqual((first["word"], first["reason"]), ("needs you", ASKED))
        self.assertEqual((watch.seat_read(LONG_NAME).get("word"),
                          watch.seat_read(LONG_NAME).get("reason")), ("needs you", ASKED))
        opts = run_tmux(self.env, "show-options", "-t", LONG_NAME)
        self.assertEqual(opts.returncode, 0)
        self.assertIn("needs you", opts.stdout)
        self.assertNotIn("session closed", opts.stdout)

        current = listing()
        self.assertFalse(any(current.get(k) for k in orch.CLOSED))
        with patch.object(orch, "open_seat", wraps=orch.open_seat) as probed:
            expected = draw(current)
        probed.assert_not_called()        # normal live rows do no extra lookup

        # Stale restart and resumable rows both agree with the live seat, directly and in a stale look.
        for candidate, cache in ((old, None),
                                 (old, {"listed, for the bars": [("$99", "other", "1", "", "")]}),
                                 ({**old, "resumable": True, "restart": None}, None)):
            with (look.one_look(cache) if cache is not None else ExitStack()):
                observed = draw(candidate)
            state = watch.seat_read(LONG_NAME)
            opts = run_tmux(self.env, "show-options", "-t", LONG_NAME)
            self.assertEqual((observed["word"], observed["reason"]),
                             (expected["word"], expected["reason"]))
            self.assertEqual((state.get("word"), state.get("reason")),
                             (expected["word"], expected["reason"]))
            self.assertNotIn("session closed", opts.stdout)

        # Menu read-only path (look=False) neither queries tmux nor writes seat state.
        before = config.seat_state_path(LONG_NAME).read_bytes()
        with patch.object(orch, "open_seat", side_effect=AssertionError("read-only probed")):
            readonly = menu.seat_row_state(self.cfg, old, look=False, records=[], number=12)
        self.assertIn("session closed", readonly["reason"])
        self.assertEqual(config.seat_state_path(LONG_NAME).read_bytes(), before)

        # Legacy rows, exited rows and owner stops stay closed without probing open_seat.
        for special in ({**old, "legacy": True}, {**old, "exited": True}):
            with patch.object(orch, "open_seat", side_effect=AssertionError("should not probe")):
                item = watch.announce_state(special, cfg=self.cfg, look=True, records=[], number=12)
            self.assertIn("session closed", item["reason"])
        orch.mark_owner_closed(LONG_NAME)
        with patch.object(orch, "open_seat", side_effect=AssertionError("owner stop probed")):
            stopped = draw(old)
        self.assertEqual(stopped["word"], "idle")
        self.assertIn(watch.OWNER_CLOSED_REASON, stopped["reason"])

    def test_missing_exact_name_dead_uncertain_and_many_closed_rows(self):
        # Prefix-matching live seat ("acme-extra") never satisfies record-only "acme".
        self.seat("acme-extra")
        config.save_session(self.cfg, "acme", "astra", ["opus"],
                            {"cwd": str(self.home), "created": time.time()})
        notify.record("acme", "needs", ASKED)
        old = next(s for s in orch.listing(reconcile=False) if s["name"] == "acme")
        item = menu.seat_row_state(self.cfg, old, look=True, records=[], number=12)
        self.assertIn("session closed", item["reason"])
        self.assertIn("12", item["reason"])
        self.assertTrue(self.has_seat("acme-extra") and not self.has_seat("acme"))

        # An exited seat on AK's server (all panes dead) is not treated as open.
        config.save_session(self.cfg, "dead-seat", "astra", ["opus"],
                            {"cwd": str(self.home), "created": time.time()})
        dead_old = next(s for s in orch.listing(reconcile=False) if s["name"] == "dead-seat")
        self.retain("dead-seat")
        dead_row = orch.own_seat("dead-seat")
        self.assertIsNotNone(dead_row)
        self.assertTrue(dead_row["exited"])
        self.assertIsNone(orch.open_seat("dead-seat"))
        notify.record("dead-seat", "needs", ASKED)
        self.assertIn("session closed", menu.seat_row_state(
            self.cfg, dead_old, look=True, records=[], number=5)["reason"])

        # Uncertain tmux reads stay conservative.
        for bad in ((124, "tmux did not answer"), (0, ""), (0, "malformed"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t0"),
                    (0, f"other\t/\t1\t0\t1\t$0\t{self.home}\t123\t0"),
                    (0, f"acme\t/\t1\t0\t1\tbad\t{self.home}\t123\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t?"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\tbad\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t0\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t4294967295\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t{'9' * 4301}\t0"),
                    (0, "acme\t/\t1\t0\t1\t$0\t/foreign/home\t123\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t0\n"
                        f"acme\t/\t1\t0\t1\t$1\t{self.home}\t124\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t0\n"
                        f"acme\t/\t1\t0\t1\t$0\t{self.home}\tbad\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t1\n"
                        f"acme\t/other\t1\t0\t1\t$0\t{self.home}\t124\t0"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t1\n"
                        f"acme\t/\t2\t0\t1\t$0\t{self.home}\t124\t1"),
                    (0, f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t1\n"
                        f"acme\t/\t1\t1\t1\t$0\t{self.home}\t124\t0")):
            with patch.object(orch, "tmux_out", return_value=bad):
                self.assertIsNone(orch.own_seat("acme"))
                self.assertIsNone(orch.open_seat("acme"))

        # A menu full of closed sessions never runs a server listing per record.
        closed_rows = []
        for idx in range(5):
            sname = f"closed-{idx}"
            config.save_session(self.cfg, sname, "astra", ["opus"],
                                {"cwd": str(self.home), "created": time.time() - idx})
            closed_rows.append({"name": sname, "path": str(self.home), "created": time.time(),
                                "attached": False, "exited": False, "legacy": False,
                                "resumable": False, "restart": "starts fresh", "closed": None})
        calls = []
        real_tmux = orch.tmux_out

        def spy(*args, **kw):
            calls.append(args[0] if args else "")
            return real_tmux(*args, **kw)

        with patch.object(orch, "tmux_out", side_effect=spy), \
                patch.object(orch, "find", side_effect=AssertionError("called orch.find")), \
                patch.object(orch, "sessions", side_effect=AssertionError("called orch.sessions")):
            menu.v5o_groups(self.cfg, closed_rows, records=[], look=True)
        self.assertLessEqual(calls.count("list-sessions"), 1, calls)

    def test_stale_row_in_c_locale_and_after_reopening_on_another_harness(self):
        # Under LC_ALL=C, tmux must keep tab delimiters intact so open_seat sees the live seat.
        self.seat("c-seat")
        with patch.dict(os.environ, {"LANG": "C", "LC_ALL": "C"}):
            row = next(s for s in orch.listing(reconcile=False) if s["name"] == "c-seat")
            result = menu.seat_row_state(self.cfg, row, look=True, records=[], number=3)
        self.assertEqual((result["reason"], watch.seat_read("c-seat").get("reason")), (ASKED, ASKED))
        bar = run_tmux(self.env, "show-options", "-t", "=c-seat:")
        bar.check_returncode()
        self.assertNotIn("session closed", bar.stdout)

        # A lost seat reopened on another harness during a pass reads its fresh record, not the
        # pass's cached session file.
        name = "switched"
        config.save_session(self.cfg, name, "astra", ["opus"],
                            {"cwd": str(self.home), "created": time.time()})
        with look.one_look():
            old = next(s for s in orch.listing(reconcile=False) if s["name"] == name)
            self.assertEqual(watch.seat_model(self.cfg, name)[0], "codex")
            look.once("listed, for the bars", statusbar.sessions)
            with look.aside():
                config.update_session(name, orchestrator="opus", workers=["astra"])
                orch.start(name, self.home,
                           ["sh", "-c", 'cat "$1"; exec sleep 600', "sh",
                            str(REPO / "tests/fixtures/claude-question-pane.txt")])
                current = orch.find(name)
                deadline = time.monotonic() + HANG
                while "Esc to cancel" not in watch.pane_text(current):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)
                expected = menu.seat_row_state(self.cfg, current, look=True, records=[], number=1)
            actual = menu.seat_row_state(self.cfg, old, look=True, records=[], number=1)
        self.assertEqual((actual["word"], actual["reason"]),
                         (expected["word"], expected["reason"]))
        self.assertEqual((watch.seat_read(name)["word"], watch.seat_read(name)["reason"]),
                         (expected["word"], expected["reason"]))
        self.assertNotIn("idle", run_tmux(self.env, "show-options", "-t", f"={name}:").stdout)

    def test_open_seat_confines_the_unmarked_check_to_the_exact_session(self):
        agent = self.root / "agents" / "claude"
        agent.parent.mkdir(exist_ok=True)
        agent.write_text("import pathlib, sys, time\n"
                         "if len(sys.argv) > 1: pathlib.Path(sys.argv[1]).write_text('ok')\n"
                         "time.sleep(600)\n")
        agent_cmd = (sys.executable, str(agent))

        def wait_for(check):
            deadline = time.monotonic() + HANG
            while not check():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)

        self.seat("acme-shell-extra")
        run_tmux(self.env, "new-session", "-d", "-s", "acme-shell",
                 "sh", "-c", "exec sleep 600").check_returncode()
        run_tmux(self.env, "new-session", "-d", "-s", "acme-tagged",
                 "-e", "AK_TMUX_OWNER=acme-shell-extra", *agent_cmd).check_returncode()
        run_tmux(self.env, "new-session", "-d", "-s", "acme-recorded",
                 "sh", "-c", "exec sleep 600").check_returncode()

        calls, real_tmux = [], orch.tmux_out

        def spy(*args, **kw):
            calls.append(args)
            return real_tmux(*args, **kw)

        def assert_exact(target):
            self.assertFalse(any(a[:2] == ("list-panes", "-a") or a[:1] == ("list-sessions",)
                                 for a in calls), calls)
            panes = [a for a in calls if a[:1] == ("list-panes",)]
            self.assertEqual(len(panes), 1, calls)
            self.assertEqual(panes[0][:4], ("list-panes", "-s", "-t", f"={target}:"))
            calls.clear()

        with patch.object(orch, "tmux_out", side_effect=spy), \
                patch.object(orch, "live_panes", side_effect=AssertionError("scanned server")):
            # Unmarked shell with no record stays absent and never scans every pane.
            self.assertIsNone(orch.open_seat("acme-shell"))
            assert_exact("acme-shell")
            self.assertIsNone(orch.own_seat("acme-shell"))
            assert_exact("acme-shell")

            # Prefix of live seats never matches an absent exact name.
            self.assertIsNone(orch.own_seat("acme-she"))
            assert_exact("acme-she")

            # Tagged side session running a harness is excluded via its own session id only.
            self.assertIsNone(orch.open_seat("acme-tagged"))
            assert_exact("acme-tagged")

            # Saved session record admits an unmarked shell even inside a stale look.
            with look.one_look():
                self.assertNotIn("acme-recorded", config.session_records())
                config.save_session(self.cfg, "acme-recorded", "astra", ["opus"],
                                    {"cwd": str(self.home), "created": time.time()})
                row = orch.open_seat("acme-recorded")
            self.assertTrue(row and row["name"] == "acme-recorded" and not row["exited"])
            assert_exact("acme-recorded")

            # A newly opened hand-made harness refreshes a held process reading from its own PID.
            hand_ready = self.root / "agents" / "hand.ready"
            with orch.one_reading():
                orch.processes()
                run_tmux(self.env, "new-session", "-d", "-s", "acme-hand",
                         *agent_cmd, str(hand_ready)).check_returncode()
                wait_for(hand_ready.exists)
                hand = orch.open_seat("acme-hand")
            self.assertTrue(hand and hand["name"] == "acme-hand" and not hand["exited"])
            assert_exact("acme-hand")

            # Process-table failure preserves server listing semantics: untagged stays a seat,
            # tagged stays excluded.
            with patch.object(orch, "processes", return_value=None):
                fallback = orch.open_seat("acme-shell")
                self.assertTrue(fallback and fallback["name"] == "acme-shell" and not fallback["exited"])
                assert_exact("acme-shell")
                self.assertIsNone(orch.open_seat("acme-tagged"))
                assert_exact("acme-tagged")

            # Multiple panes: a dead pane plus a live shell is still agentless; adding a live
            # harness pane turns it into a live seat without scanning the server.
            run_tmux(self.env, "new-session", "-d", "-s", "acme-multi",
                     "sh", "-c", "exec sleep 600").check_returncode()
            run_tmux(self.env, "set-option", "-t", "=acme-multi:", "remain-on-exit",
                     "on").check_returncode()
            run_tmux(self.env, "respawn-pane", "-k", "-t", "=acme-multi:",
                     "sh", "-c", "exit 0").check_returncode()
            wait_for(lambda: run_tmux(self.env, "display-message", "-p", "-t", "=acme-multi:",
                                      "#{pane_dead}").stdout.strip() == "1")
            run_tmux(self.env, "split-window", "-d", "-t", "=acme-multi:",
                     "sh", "-c", "exec sleep 600").check_returncode()
            self.assertIsNone(orch.open_seat("acme-multi"))
            assert_exact("acme-multi")
            multi_ready = self.root / "agents" / "multi.ready"
            run_tmux(self.env, "split-window", "-d", "-t", "=acme-multi:",
                     *agent_cmd, str(multi_ready)).check_returncode()
            wait_for(multi_ready.exists)
            multi = orch.open_seat("acme-multi")
            self.assertTrue(multi and multi["name"] == "acme-multi" and not multi["exited"])
            assert_exact("acme-multi")

            # A real marked seat with a retained dead pane is confirmed exited by own_seat
            # and not live by open_seat.
            config.save_session(self.cfg, "retained-dead", "astra", ["opus"],
                                {"cwd": str(self.home), "created": time.time()})
            self.retain("retained-dead")
            calls.clear()
            dead = orch.own_seat("retained-dead")
            self.assertTrue(dead and dead["name"] == "retained-dead" and dead["exited"])
            assert_exact("retained-dead")
            self.assertIsNone(orch.open_seat("retained-dead"))
            assert_exact("retained-dead")

        # A tagged side session closing between list-panes and its owner check stays absent,
        # even when a held process table still holds its harness PID.
        side_ready = self.root / "agents" / "side.ready"
        run_tmux(self.env, "new-session", "-d", "-s", "acme-closing",
                 "-e", "AK_TMUX_OWNER=acme-shell-extra", *agent_cmd,
                 str(side_ready)).check_returncode()
        wait_for(side_ready.exists)

        def close_before_tag(*args, **kw):
            if args[:1] == ("source-file",):
                run_tmux(self.env, "kill-session", "-t", "=acme-closing").check_returncode()
            return real_tmux(*args, **kw)

        with orch.one_reading():
            orch.processes()
            self.assertIsNone(orch.open_seat("acme-closing"))
            with patch.object(orch, "tmux_out", side_effect=close_before_tag):
                self.assertIsNone(orch.open_seat("acme-closing"))

        # Hidden owner tags still exclude a side harness, while an unrelated multiline variable
        # containing an AK_TMUX_OWNER= line never hides a real hand-started harness.
        run_tmux(self.env, "set-environment", "-h", "-t", "=acme-hand:",
                 "AK_TMUX_OWNER", "acme-shell-extra").check_returncode()
        self.assertIsNone(orch.open_seat("acme-hand"))
        run_tmux(self.env, "set-environment", "-u", "-t", "=acme-hand:",
                 "AK_TMUX_OWNER").check_returncode()
        run_tmux(self.env, "set-environment", "-t", "=acme-hand:", "LAUNCH_SCRIPT",
                 "#!/bin/sh\nAK_TMUX_OWNER=acme-shell-extra\nexec claude").check_returncode()
        still_hand = orch.open_seat("acme-hand")
        self.assertTrue(still_hand and still_hand["name"] == "acme-hand" and not still_hand["exited"])

        # Dead pane with empty PID is accepted; paired with a live pane it is live.
        dead_line = f"acme\t/\t1\t0\t1\t$0\t{self.home}\t\t1"
        live_line = f"acme\t/\t1\t0\t1\t$0\t{self.home}\t123\t0"
        with patch.object(orch, "tmux_out", return_value=(0, dead_line)):
            dead_only = orch.own_seat("acme")
            self.assertTrue(dead_only and dead_only["exited"])
            self.assertIsNone(orch.open_seat("acme"))
        with patch.object(orch, "tmux_out", return_value=(0, f"{dead_line}\n{live_line}")):
            mixed = orch.open_seat("acme")
            self.assertTrue(mixed and not mixed["exited"])


if __name__ == "__main__":
    unittest.main()

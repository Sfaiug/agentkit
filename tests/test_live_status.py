"""A seat's tmux bar and its menu row say the same thing, within two seconds.

A hook event has the seat looked at again at once, off the harness's path, and the word goes to
the seat's record and its bar through the one writer; an open menu draws again within two
seconds of a record's word moving, off an mtime and never a pane capture.  The bar's text is
whole and tmux cuts it on each client.  Offline: a fake tmux (a callable in-process, a
script on PATH for the hook's own process), fake captures and a throwaway HOME; no tmux server is
ever started.
"""

from contextlib import ExitStack, redirect_stdout
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import queue
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agentkit import config, looker, menu, orch, record, run, statusbar, terminal, turn_end, watch  # noqa: E402
from agentkit.guard import commands  # noqa: E402

# The hook's own process asks tmux through PATH, so this stands in for the server: one marked
# seat on the suite's socket, which lives at /fake/agentkit-test, whose pane is %7, a capture held
# while $FAKE_TMUX_GATE is named and absent, and every option it is told to set written down as
# `option<TAB>value`.
FAKE_TMUX = r"""#!/bin/bash
socket=
if [[ $1 = -L ]]; then socket=$2; shift 2; fi
case $1 in
  list-sessions) [[ $socket = agentkit-test ]] || exit 1
                 printf 'herdr\t%s\t1\t0\t1\t$0\n' "$HOME" ;;
  list-panes) printf 'herdr\t0\n' ;;
  display-message) [[ $4 = %7 ]] && printf '/fake/agentkit-test\therdr\n' ;;
  capture-pane) [[ -n $FAKE_TMUX_GATE ]] && until [[ -e $FAKE_TMUX_GATE ]]; do sleep 0.05; done
                printf '$ \n' ;;
  set-option) while (( $# )); do   # each command of a list, as tmux runs them
                [[ $1 = set-option && $2 != -u ]] && printf '%s\t%s\n' "$4" "$5" >>"$FAKE_TMUX_LOG"
                while (( $# )) && [[ $1 != ";" ]]; do shift; done
                (( $# )) && shift
              done ;;
esac
exit 0
"""


def drawn(value):
    """A bar option's text as tmux draws it: no styles, `#` single again."""
    return re.sub(r"#\[[^\]]*\]", "", value).replace("##", "#")


def menu_row(out):
    """Take herdr's row from the frame just drawn."""
    row, = (line for line in out.getvalue().splitlines() if " herdr " in line)
    out.seek(0)
    out.truncate()
    return terminal.plain(row)


def looks(home):
    """The processes running with `home` as their HOME, this one aside (Linux; none elsewhere)."""
    mark = f"HOME={home}".encode()
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if int(proc.name) != os.getpid() and mark in (proc / "environ").read_bytes().split(b"\0"):
                found.append(int(proc.name))
        except (OSError, ValueError):
            continue
    return found


NO_PLAN = "   ──────────────────────── no plan yet"     # a working seat's line with no plan yet


class LiveStatus(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="live-status-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # a menu leaves its reads and looks going: they end before this HOME goes
        threads = set(threading.enumerate())

        def settle():
            for thread in set(threading.enumerate()) - threads:
                # enumerate includes threads whose start() is still waiting for bootstrap.
                self.assertTrue(thread._started.wait(15), f"{thread.name} did not start")
                thread.join(15)
            # ... and so do the hook's looks, detached in sessions of their own: every process
            # whose HOME is this one, from the moment the hook forks it
            deadline = time.monotonic() + 30
            while looks(self.root) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(looks(self.root), [], "a hook's look outlived its test")

        self.addCleanup(settle)
        # laid out the way a process whose HOME this is lays it out, so the hook's own
        # process and this one read and write the same files
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "NO_COLOR": "1", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "TMUX": "/fake/agentkit-test,1,0", "TMUX_PANE": "%7"}))   # the seat's own pane
        for key in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(key, None)    # the tick and the hook's look are no run of the caller's
        home = self.root / ".agentkit"
        self.stack.enter_context(patch.object(config, "HOME", home))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name, home / name.lower()))
        self.stack.enter_context(patch.object(config, "CODE", self.root / "code"))
        self.stack.enter_context(patch.object(terminal, "width", return_value=100))
        self.stack.enter_context(patch.object(terminal, "height", return_value=24))
        self.cfg = config.load()
        config.ensure_dirs()
        (config.CODE / "atoll" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "atoll")
        self.seat = {"name": "herdr", "path": self.repo, "created": time.time() - 600,
                     "attached": False, "exited": False, "legacy": False, "resumable": False}
        config.save_session(self.cfg, "herdr", "opus", ["opus", "astra"],
                            {"repo": self.repo, "cwd": self.repo, "session_title": self.seat["name"]})
        self.options = {}
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(orch, "sessions",
                                              side_effect=lambda: [dict(self.seat)]))
        self.pane = self.stack.enter_context(patch.object(watch, "pane_text",
                                                          return_value="$ "))

    def tmux(self, *args, **kwargs):
        if args[0] == "display-message":
            if args[args.index("-t") + 1] != "%7":
                return 1, "no such pane"
            seat, owner = self.seat, f"/fake/agentkit-test\t{self.seat['name']}"
            if not args[-1].startswith("#{socket_path}\t#{session_name}\t"):
                return 0, owner
            # the seat's own facts asked with its owner (`orch.live_seat`): an exited seat's
            # pane is dead
            return 0, (f"{owner}\t{seat['path']}\t{int(seat['created'])}\t"
                       f"{int(seat['attached'])}\t{int(seat['exited'])}")
        for command in commands(args):
            if command[0] == "set-option" and "-u" not in command:
                self.options[command[command.index("-t") + 2]] = command[-1]
        return 0, ""

    def hook(self, event, kind=""):
        """What hooks/seat-state.sh writes down for that event."""
        config.hook_facts_path("herdr").write_text(json.dumps(
            {"session": "herdr", "event": event, "kind": kind, "text": "", "at": time.time()}))

    def plan(self, done, total):
        config.plan_path("herdr").write_text(
            "".join(["- [x] done\n"] * done + ["- [ ] todo\n"] * (total - done)))

    def row(self):
        """The seat's row as the menu's next draw would put it, and its values."""
        info = menu.v5o_seat_info(self.cfg, 1, dict(self.seat, repo=self.repo),
                                  menu.run_records(), {}, {}, time.time())
        return info, terminal.plain(menu.v5o_seat_blocks([info], 100)[0][0])

    def menu_rounds(self, *seats):
        """Advance the menu watcher's actual wait one round at a time."""
        live = menu.Live(self.cfg)
        advance = threading.Semaphore(0)
        waits, results = queue.Queue(), queue.Queue()
        poll = live.poll

        def wait(timeout):
            waits.put(timeout)
            advance.acquire()
            return live.asked.is_set()

        def polled():
            changed = poll()
            results.put(changed)
            return changed

        def step():
            self.assertLess(waits.get(timeout=30), 2)
            advance.release()
            return results.get(timeout=30)

        self.addCleanup(advance.release)   # let the watcher see that the menu closed
        self.addCleanup(live.close)
        live.asked.wait = wait
        live.poll = polled
        self.stack.enter_context(patch.object(menu, "Live", return_value=live))
        self.stack.enter_context(patch.object(live, "probe", return_value=False))
        self.stack.enter_context(patch.object(orch, "job_notices", return_value=[]))
        seats = seats or (dict(self.seat, repo=self.repo),)
        self.stack.enter_context(patch.object(orch, "listing",
                                              side_effect=lambda **_kw: [dict(s) for s in seats]))
        return live, step

    # --- one answer, fast --------------------------------------------------------

    def test_a_hook_event_rewrites_the_bar_with_no_menu_open(self):
        if not shutil.which("jq"):
            self.skipTest("the hook needs jq")
        fake = self.root / "bin" / "tmux"
        fake.parent.mkdir()
        fake.write_text(FAKE_TMUX)
        fake.chmod(0o755)
        log, gate = self.root / "tmux.log", self.root / "gate"
        env = {key: value for key, value in os.environ.items()
               if key not in ("AK_RUN_ROLE", "NO_COLOR")}
        env.update({"PATH": f"{fake.parent}:{os.environ['PATH']}", "AGENTKIT_SESSION": "herdr",
                    "FAKE_TMUX_LOG": str(log), "FAKE_TMUX_GATE": str(gate)})

        def hook(payload):
            subprocess.run(["bash", str(REPO / "hooks/seat-state.sh")], input=json.dumps(payload),
                           env=env, text=True, capture_output=True, timeout=30, check=True)

        def stop(payload):
            """hooks/orchestrator-stop.sh judging that Stop, as Claude Code runs it beside it."""
            subprocess.run(["bash", str(REPO / "hooks/orchestrator-stop.sh")],
                           input=json.dumps(payload), env=env, text=True, capture_output=True,
                           timeout=30, check=True)

        def sets():
            # whole lines only: the look may be in the middle of writing the last one
            text = log.read_text(encoding="utf-8") if log.exists() else ""
            return [line.split("\t", 1) for line in text.split("\n")[:-1]]

        def published(word):
            """The bar, once the look has published that word on it."""
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                options = dict(sets())
                if options.get("set-titles-string") == f"herdr · {word}":
                    return options
                time.sleep(0.05)
            self.fail(f"the bar never said {word!r}: {sets()}")

        # a turn begins: the hook returns while its look's capture is held, the bar not yet moved
        hook({"hook_event_name": "UserPromptSubmit", "prompt": "go"})
        self.assertNotIn(["set-titles-string", "herdr · working"], sets())
        gate.touch()
        options = published("working")
        self.assertEqual(drawn(options[statusbar.TOP]), "  ● working         herdr" + NO_PLAN)
        self.assertEqual(watch.seat_read("herdr")["word"], "working")
        # Claude's Stop is written down by hooks/orchestrator-stop.sh, beside this hook, in
        # whichever order the two finish, and that one looks at the seat once its word is down:
        # that one first ...
        stop({"hook_event_name": "Stop", "background_tasks": []})
        hook({"hook_event_name": "Stop", "background_tasks": []})
        published("idle")
        hook({"hook_event_name": "UserPromptSubmit", "prompt": "go"})
        published("working")
        # ... or this one first: the seat is as it was until that one's word lands, then it moves
        hook({"hook_event_name": "Stop", "background_tasks": []})
        time.sleep(1)
        self.assertEqual(dict(sets())["set-titles-string"], "herdr · working")
        stop({"hook_event_name": "Stop", "background_tasks": []})
        options = published("idle")
        self.assertEqual(drawn(options[statusbar.TOP]), "  ○ idle            herdr")
        self.assertEqual(watch.seat_read("herdr")["word"], "idle")

    def test_a_hook_outside_the_seat_s_own_pane_moves_no_bar(self):
        # a harness under some other tmux, or a sandbox that borrowed a seat's name, is not
        # that seat, and its facts are not the seat's either -- a pane with the seat's own id on
        # another server included
        self.hook("UserPromptSubmit")
        for outside in ({"TMUX_PANE": ""}, {"TMUX_PANE": "%8"}, {"TMUX": ""},
                        {"TMUX": "/tmp/tmux-1000/default,4242,0"}):
            with self.subTest(outside=outside), patch.dict(os.environ, outside):
                self.assertIsNone(watch.hook_look("herdr"))
        self.assertEqual(self.options, {})
        self.assertEqual(watch.seat_read("herdr"), {})
        self.assertEqual(watch.hook_look("herdr")["word"], "working")   # ... and from its own
        self.assertIn("● working", self.options[statusbar.TOP])

    # The word follows the real change within about 2 seconds, on every harness.
    # [14, 20 Oct 2026]
    def test_an_open_menu_draws_again_within_two_seconds_of_a_record_changing(self):
        # The menu's watcher makes a round every LOOK_EVERY: each change below is drawn by the
        # next round, which the test lets through, each answer a draw.
        self.hook("Stop")
        watch.hook_look("herdr")                       # at its prompt, and recorded so
        live, step = self.menu_rounds()
        rows, woken, out = [], [], io.StringIO()

        def answers():
            def captured():
                live.looker.join()                     # any look a round started, over
                return self.pane.call_count

            live.looker.join()                         # the first frame's own look ...
            self.assertTrue(step())                    # ... drawn by the round it asked for
            first = captured()
            yield None
            # another process's look: the seat's record and its bar move under the open menu, a
            # round between its two writes, what it saw and then its word
            self.hook("UserPromptSubmit")
            write = watch.seat_write

            def seen(name, **fields):
                written = write(name, **fields)
                if "word" not in fields:
                    self.assertTrue(step())
                return written
            with patch.object(watch, "seat_write", seen):
                watch.hook_look("herdr")
            yield None
            self.assertTrue(step())                    # the round after its word
            yield None
            # ... or its record changes where no row looks
            watch.seat_write("herdr", evidence="something new on its screen")
            self.assertTrue(step())
            yield None
            self.assertFalse(step())                   # nothing changed
            # the flip's own look captured the one pane; the rounds, none
            self.assertEqual(captured(), first + 1)
            yield ""

        steps = answers()

        def wait_key(prompt, timeout=None, wake=None):
            self.assertEqual(timeout, menu.TICK)
            rows.append(menu_row(out))
            answer = next(steps)
            # the draws its rounds asked for: whether this wait would wake, and on how many bytes,
            # left unread for the menu's own drain
            woken.append((bool(select.select([wake], [], [], 0)[0]),
                          struct.unpack("i", fcntl.ioctl(wake, termios.FIONREAD, bytes(4)))[0]))
            return answer

        with patch.object(menu, "wait_key", side_effect=wait_key), redirect_stdout(out):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        self.assertEqual(woken, [(True, 1)] * 4 + [(False, 0)])
        self.assertEqual(len(rows), 5)
        for row, word in zip(rows, ["○ idle", "○ idle", "○ idle", "● working", "● working"]):
            self.assertIn(word, row)    # the recorded word: a round amid a look draws the old one

    def test_an_open_menu_is_woken_within_two_seconds_of_a_run_s_step(self):
        # the seat stays `working` while its run goes from building to review: the menu reads it
        # again at once, though the seat's word, reason and since stay as they were -- a legacy
        # seat's as well, whose bar no tmux job of ak's ever writes
        self.seat["legacy"] = True
        self.plan(4, 8)
        self.hook("UserPromptSubmit")
        watch.hook_look("herdr")
        run_dir = config.RUNS / "20260101-0900-gh2-going"
        run_dir.mkdir(parents=True)
        state = {"run_id": run_dir.name, "title": "gh2", "state": "running", "step": "executor",
                 "step_at": time.time(), "started_at": time.time(), "rounds": 3,
                 "launched_session": "herdr", "task_file": str(self.root / "gh2-going.md"),
                 "executor": "opus", "reviewer": "astra"}
        record.save_state(run_dir, state)
        live, step = self.menu_rounds()
        rows, out = [], io.StringIO()

        def review(wake):
            live.looker.join()
            self.assertTrue(step())
            self.assertTrue(live.drain())               # only the run's step can wake the next draw
            record.save_state(run_dir, dict(state, step="reviewer", step_at=time.time()))
            run.redress_seat("herdr")                   # what the run's step does, and no more
            self.assertTrue(step())
            self.assertEqual(select.select([wake], [], [], 0)[0], [wake])
            return None

        answers = iter([review, lambda wake: ""])

        def wait_key(prompt, timeout=None, wake=None):
            rows.append(menu_row(out))
            return next(answers)(wake)

        with patch.object(menu, "wait_key", side_effect=wait_key), redirect_stdout(out):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        building, reviewing = rows
        self.assertIn("● working", reviewing)
        # the row's line is how much of the plan is done, which a step does not change
        self.assertIn(" 4 of 8", building)
        self.assertIn(" 4 of 8", reviewing)
        self.assertEqual(menu.seat_tasks("herdr"), [(1, "moving")])

    def test_an_older_look_never_lands_on_the_bar_after_a_newer_one(self):
        # a menu's look decides on what it read; the turn ends and the seat's own hook publishes
        # that; the menu's older answer must not reach the bar after it
        self.hook("UserPromptSubmit")
        decided, release, real = threading.Event(), threading.Event(), statusbar.redress

        def redress(session, answer, **kwargs):
            if not decided.is_set():
                decided.set()
                release.wait(5)
            return real(session, answer, **kwargs)

        with patch.object(statusbar, "redress", side_effect=redress):
            older = threading.Thread(target=menu.seat_row_state,
                                     args=(self.cfg, dict(self.seat, repo=self.repo)))
            older.start()
            self.assertTrue(decided.wait(5))            # `working`, not on the bar yet
            self.hook("Stop")
            newer = threading.Thread(target=watch.hook_look, args=("herdr",))
            newer.start()
            newer.join(0.5)
            self.assertTrue(newer.is_alive())           # it waits for the older one to finish
            release.set()
            older.join(5)
            newer.join(5)
        self.assertEqual(watch.seat_read("herdr")["word"], "idle")
        self.assertIn("○ idle", self.options[statusbar.TOP])
        self.assertEqual(self.options["set-titles-string"], "herdr · idle")

    def test_the_tick_s_older_look_never_lands_after_the_hook_s(self):
        # the tick reads the seat mid-turn; the turn ends and the seat's own hook publishes that
        # before the tick has written down what it read
        self.hook("UserPromptSubmit")
        decided, release, real = threading.Event(), threading.Event(), watch.classify

        def classify(*args, **kwargs):
            found = real(*args, **kwargs)
            if threading.current_thread().name == "tick" and not decided.is_set():
                decided.set()
                release.wait(5)
            return found

        # Real usage probes can leave a CLI's service running under this test's HOME.
        with patch.object(watch.usage, "collect", return_value={}), \
                patch.object(watch, "classify", side_effect=classify), \
                patch.object(watch, "seat_model", return_value=("claude", "anthropic")), \
                patch.object(watch, "type_into", return_value=True), \
                patch.object(watch.notify, "shaped", return_value=0), \
                patch.object(watch, "window_ends", return_value=None):
            tick = threading.Thread(target=watch.health, name="tick", daemon=True,
                                    args=(self.cfg, watch.load_state(), False, lambda _line: None))
            tick.start()
            self.assertTrue(decided.wait(5))            # `working`, not written down yet
            self.hook("Stop")
            hook = threading.Thread(target=watch.hook_look, args=("herdr",), daemon=True)
            hook.start()
            hook.join(0.5)
            self.assertTrue(hook.is_alive())            # it waits for the tick's look to land
            release.set()
            tick.join(10)
            hook.join(10)
        self.assertEqual(watch.seat_read("herdr")["word"], "idle")
        self.assertEqual(self.options["set-titles-string"], "herdr · idle")

    def test_a_capture_that_hangs_holds_up_no_draw(self):
        # a second seat whose screen takes its time: the menu still draws at once, and draws
        # again within two seconds of the first seat's word moving, with the look at it going on
        config.save_session(self.cfg, "tern", "opus", ["astra"],
                            {"repo": self.repo, "cwd": self.repo})
        live, step = self.menu_rounds(dict(self.seat, repo=self.repo),
                                      dict(self.seat, name="tern", repo=self.repo))
        started, release, finished = (threading.Event() for _ in range(3))
        self.addCleanup(release.set)

        def capture(session):
            if session["name"] == "tern":
                self.assertIsNot(threading.current_thread(), threading.main_thread(),
                                 "the draw captured tern synchronously")
                started.set()
                release.wait(10)       # a draw that joins this look must reach its assertion
                finished.set()
            return "$ "

        self.pane.side_effect = capture
        self.hook("Stop")
        rows, out = [], io.StringIO()

        def wait_key(prompt, timeout=None, wake=None):
            rows.append(menu_row(out))
            self.assertTrue(started.wait(30), "tern's capture never started")
            self.assertFalse(finished.is_set(), f"draw {len(rows)} waited for tern's capture")
            if len(rows) == 2:
                release.set()
                return ""
            self.assertTrue(step())                     # herdr's first look already recorded idle
            self.assertTrue(live.drain())
            self.hook("UserPromptSubmit")
            watch.hook_look("herdr")
            self.assertTrue(step())                     # first round after the hook published
            self.assertEqual(select.select([wake], [], [], 0)[0], [wake])
            return None

        with patch.object(menu, "wait_key", side_effect=wait_key), redirect_stdout(out):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        first, second = rows
        self.assertIn("○ idle", first)
        self.assertIn("● working", second)

    def test_the_menu_s_looks_use_the_config_the_c_screen_saved(self):
        # a model added on `c` and a seat started with it: the next background look resolves
        # that model, and keeps the seat's word and its workers on the record and the bar
        live, step = self.menu_rounds()
        captures = []

        def add(wake):
            live.looker.join()
            cfg = config.load()
            cfg["models"]["sonnet"] = dict(cfg["models"]["opus"])
            config.save(cfg)
            return "c"

        def start(wake):
            config.save_session(config.load(), "herdr", "sonnet", ["sonnet", "astra"],
                                {"repo": self.repo, "cwd": self.repo})
            self.hook("UserPromptSubmit")
            self.assertEqual(watch.hook_look("herdr")["word"], "working")
            self.assertTrue(step())                     # the look asked for after c
            live.looker.join()
            self.assertTrue(step())                     # the record's news has landed ...
            self.assertTrue(live.drain())               # ... and is taken, so the clock looks
            captures.append(self.pane.call_count)
            return None

        def leave(wake):
            self.assertTrue(step())
            live.looker.join()                          # the clock's look, off the draw
            captures.append(self.pane.call_count)
            return ""

        answers = iter([add, start, leave])
        with patch.object(menu, "wait_key",
                          side_effect=lambda prompt, timeout=None, wake=None: next(answers)(wake)), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        self.assertEqual(watch.seat_read("herdr")["word"], "working")
        self.assertEqual(drawn(self.options[statusbar.TOP]), "  ● working         herdr" + NO_PLAN)
        self.assertEqual(self.options["set-titles-string"], "herdr · working")
        self.assertEqual(captures[1], captures[0] + 1)  # the background look came round

    def test_a_renamed_seat_s_own_hooks_still_move_its_row_and_bar(self):
        # the harness keeps the name it was launched with; the seat's records moved with it
        if not shutil.which("jq"):
            self.skipTest("the hook needs jq")
        config.rename_session("herdr", "tern")
        self.seat["name"] = "tern"
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root), "AGENTKIT_SESSION": "herdr",
               "AK_RUN_ROLE": "orchestrator"}

        def hook(script, payload):
            subprocess.run(["bash", str(REPO / "hooks" / script)], input=json.dumps(payload),
                           env=env, text=True, capture_output=True, timeout=30, check=True)

        hook("seat-state.sh", {"hook_event_name": "UserPromptSubmit", "prompt": "go"})
        self.assertEqual(watch.hook_facts("tern")["event"], "UserPromptSubmit")
        self.assertEqual(watch.hook_look("herdr")["word"], "working")
        hook("orchestrator-stop.sh", {"hook_event_name": "Stop", "background_tasks": []})
        self.assertEqual(watch.hook_facts("tern")["event"], "Stop")
        self.assertEqual(watch.hook_look("herdr")["word"], "idle")
        self.assertIn("○ idle            tern", drawn(self.options[statusbar.TOP]))

    def test_a_rename_waits_for_the_report_a_hook_is_writing_and_takes_it_along(self):
        config.rename_session("herdr", "tern")
        write = config._write_json

        def written(path, *args, **kwargs):
            with self.assertRaises(config.RecordBusy), \
                    config._record_lock(config.session_path("tern"), wait=False):
                pass
            write(path, *args, **kwargs)
        with patch.object(config, "_write_json", written):
            config.record_hook_fact("herdr", {"session": "herdr", "event": "UserPromptSubmit",
                                              "kind": "", "text": "go", "at": time.time()})
        self.assertEqual(watch.hook_facts("tern")["event"], "UserPromptSubmit")

    def test_a_renamed_seat_with_a_damaged_record_still_saves_its_turn_endings(self):
        if not shutil.which("jq"):
            self.skipTest("the hook needs jq")
        write = config._write_json
        cases = (
            ("bare Stop", "{", False),
            ("StopFailure", "{", False),
            ("judged Stop", "{", False),
            ("bare Stop", json.dumps({"renamed": ""}), False),
            ("StopFailure", json.dumps({"renamed": "fix/api"}), False),
            ("judged Stop", json.dumps({"renamed": ""}), True),
        )
        for i, (case, damaged, back) in enumerate(cases):
            with self.subTest(case=case, damaged=damaged, back=back):
                old, new = f"acme{i}", f"build{i}"
                config.session_path(old).write_text(json.dumps({
                    "orchestrator": "opus", "workers": ["opus"]}))
                config.record_hook_fact(old, {"session": old, "event": "UserPromptSubmit",
                                              "at": 1.0})
                config.rename_session(old, new)
                at = config.heard_at(old) if case == "judged Stop" else None
                if back:
                    config.rename_session(new, old)
                    new = old
                target = config.session_path(new)
                selection = target.read_bytes()
                target.write_text(damaged)
                payload = {"hook_event_name": "Stop"}
                if case == "judged Stop":
                    locked = []

                    def written(path, *args, **kwargs):
                        with self.assertRaises(config.RecordBusy), \
                                config._record_lock(target, wait=False):
                            pass
                        locked.append(path)
                        write(path, *args, **kwargs)

                    with patch.object(config, "_write_json", written):
                        turn_end.written(old, {**payload, "background_tasks": []}, False, at)
                    self.assertEqual(locked, [config.hook_facts_path(new)])
                else:
                    if case == "StopFailure":
                        payload = {"hook_event_name": case, "background_tasks": [],
                                   "error": "billing_error",
                                   "last_assistant_message": "Payment failed"}
                    env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                           "AGENTKIT_SESSION": old, "AK_RUN_ROLE": "orchestrator"}
                    subprocess.run(["bash", str(REPO / "hooks/seat-state.sh")],
                                   input=json.dumps(payload), env=env, text=True,
                                   capture_output=True, timeout=30, check=True)
                target.write_bytes(selection)
                fact = watch.hook_facts(new)
                state = watch.classify("claude", "$ ", fact, None, {}, time.time())["state"]
                self.assertEqual(state, "at_prompt")
                self.assertEqual(fact["event"], payload["hook_event_name"])
                self.assertEqual(fact.get("error"), payload.get("error"))

    def test_a_failed_alias_read_leaves_no_stale_prompt_across_rename_back(self):
        config.save_session(self.cfg, "acme", "opus", ["opus"])
        config.rename_session("acme", "build")
        read = config.read_regular

        def flaky(path, *args, **kwargs):
            if path == config.session_path("acme") and config.stop_path("acme").exists():
                raise OSError(errno.EIO, "temporary read error")
            return read(path, *args, **kwargs)

        with patch.object(config, "read_regular", flaky), self.assertRaises(config.Error):
            looker.prompted("acme", "go", "", "", "", json.dumps({"prompt": "go"}), lambda *_: None)
        self.assertEqual(watch.hook_facts("acme"), {})
        turn_end.written("acme", {"hook_event_name": "Stop", "background_tasks": []}, False)
        before = watch.hook_facts("build")
        self.assertEqual(before["event"], "Stop")
        config.rename_session("build", "acme")
        after = watch.hook_facts("acme")
        self.assertEqual(after, before)
        self.assertEqual(watch.classify("claude", "$ ", after, None, {}, time.time())["state"],
                         "at_prompt")

        # Even if a stale prompt was written under a former name while its alias was damaged,
        # returning to that name keeps the newer Stop.
        config.rename_session("acme", "build")
        at = config.heard_at("acme")
        alias = config.session_path("acme")
        pointer = alias.read_bytes()
        alias.write_text("{")
        config.record_hook_fact("acme", {"session": "acme", "event": "UserPromptSubmit",
                                         "kind": "", "text": "go", "at": at})
        self.assertEqual(watch.hook_facts("acme")["event"], "UserPromptSubmit")
        alias.write_bytes(pointer)
        turn_end.written("acme", {"hook_event_name": "Stop", "background_tasks": []}, False)
        before = watch.hook_facts("build")
        self.assertEqual(before["event"], "Stop")
        config.rename_session("build", "acme")
        after = watch.hook_facts("acme")
        self.assertEqual(after, before)
        self.assertEqual(watch.hook_facts("build"), {})
        self.assertEqual(watch.classify("claude", "$ ", after, None, {}, time.time())["state"],
                         "at_prompt")

    def test_the_row_and_the_bar_say_the_same_after_a_flip(self):
        self.plan(4, 8)
        # already sent back for what its screen says, so a Stop leaves it the owner's
        watch.seat_write("herdr", stop_nudged=watch.progress_output(
            "claude", watch.pane_tail(self.pane.return_value)))
        for event, word in (("UserPromptSubmit", "working"), ("Stop", "needs you"),
                            ("UserPromptSubmit", "working")):
            with self.subTest(event=event):
                self.hook(event)
                watch.hook_look("herdr")                # the flip, from the seat's own hook
                top = self.options[statusbar.TOP]
                info, row = self.row()                  # ... and the menu's next draw
                self.assertEqual(info["word"], word)
                self.assertEqual(watch.seat_read("herdr")["word"], word)
                self.assertIn(terminal.state_text(word), row)
                # the bar is the row's own values, word and last column alike
                self.assertEqual(top, statusbar.lines(
                    "herdr", info["word"],
                    menu.last_column(info["word"], *info["bar"],
                                     statusbar.CELLS, tmux=True))[0])
                self.assertEqual(self.options["set-titles-string"], f"herdr · {word}")

    def test_line_two_is_whole_and_each_client_cuts_it(self):
        # two cells a glyph, so a cut at an odd column would halve one, and `#`s that tmux
        # reads doubled and shows once: the option holds it all, and tmux cuts it by cells
        reason = "#1 漢字" * 40
        why = statusbar.whys({"word": "needs you", "sentence": reason, "tasks": []})[0]
        self.assertEqual(statusbar.lines("herdr", "needs you", "", why)[1],
                         "  " + reason.replace("#", "##"))
        self.assertIn("/…:" + statusbar.WHY, statusbar._left())
        statusbar.dress("herdr")
        self.assertNotIn("status-left-length", self.options)


if __name__ == "__main__":
    unittest.main(verbosity=2)

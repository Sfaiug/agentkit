"""Another model's orchestrator mark on the `c` screen asks before it moves the seat; the
builds and reviews marks save at once, asking nothing.

The owner (24 Oct): "when pressing a different orch, it should ask me to confirm. As this
restarts the session. for exec and review should be instant."  Space on that mark asks on the
card `x` asks on (terminal.confirm). Esc keeps the seat and `Restart` moves it
(menu.session_mark, orch.switch_orchestrator). A refusal comes before `Restart`.
For a move in place, see tests/test_a_switch_inside_the_conversation_asks_first.py.

Offline: a throwaway HOME, the keys fed in, the question card the real one with each ask
recorded, and the switch real from its plan on: the plan, the new harness's command and its
launch faked.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.sandbox import Sandbox
from agentkit import config, menu, orch, terminal, usage, watch
from agentkit.terminal import Key


class Keyboard:
    def take(self):
        return True


class OrchestratorMarkAsksFirst(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, "fix-api", "opus", ["opus", "astra"],
                            {"reviewers": ["astra"], "cwd": "/", "created": 0})
        self.asked, self.launched, self.refusal = [], [], ""
        confirm = terminal.confirm

        def ask(question, meaning, *args, **kw):
            # what stood as the question was up
            self.asked.append((question, meaning, self.orchestrator(), list(self.launched)))
            return confirm(question, meaning, *args, **kw)
        for target, name, value in (
                (terminal, "confirm", ask),
                (terminal, "read_key", lambda *_a, **_kw: Key("eof")),
                (orch, "_switch_plan", lambda *_a, **_kw: (self.refusal, None)),
                (orch, "sessions", lambda *_a, **_kw: []),
                (orch, "fresh_command", lambda *_a, **_kw: (["harness"], None)),
                (orch, "launch", lambda name, model, *_a, **_kw: self.launched.append(model)),
                (usage, "collect", lambda *_a, **_kw: usage.Readings({}))):
            self.stack.enter_context(patch.object(target, name, side_effect=value))
        # the terminal taken, as Keyboard says: the card's wait reads keys, not lines (menu.moving)
        self.stack.enter_context(patch.object(terminal, "_TAKEN", Keyboard()))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def orchestrator(self):
        return config.load_session(self.cfg, "fix-api")["orchestrator"]

    def screen(self, *keys):
        # `waited` polls `read_key` if a restart outlasts one frame; while it waits, join the
        # fetch and report no key so queued keys stay for `c` and its question card.
        waiting, queued, waited = [], iter([*keys, Key("esc")]), menu.waited

        def wait(work, *args, **kw):
            waiting.append(work)
            try:
                return waited(work, *args, **kw)
            finally:
                waiting.pop()

        def read(timeout=None, *_a, **_kw):
            if waiting:
                if isinstance(waiting[-1], menu.Fetch):
                    waiting[-1].join(timeout)
                return None
            key = next(queued)
            return key() if callable(key) else key

        with patch.object(menu, "waited", side_effect=wait), \
                patch.object(terminal, "read_key", side_effect=read), \
                redirect_stdout(io.StringIO()):
            menu.show_config(False, Keyboard(), "fix-api")

    def test_the_mark_asks_esc_keeps_the_seat_and_move_moves_it(self):
        # the highlight opens on the first model's orchestrator mark: fable's, the seat on opus
        self.screen(Key("space"), Key("esc"))
        self.assertEqual(self.asked, [("Restart fix-api on Fable 5.1?",
                                       "It starts a new conversation, handed the one it had.",
                                       "opus", [])])
        self.assertEqual((self.orchestrator(), self.launched), ("opus", []))
        self.screen(Key("space"), Key("down"), Key("enter"))
        self.assertEqual(len(self.asked), 2)
        self.assertEqual((self.orchestrator(), self.launched), ("fable", ["fable"]))

    def test_the_card_uses_the_effort_saved_when_opencode_is_checked(self):
        cfg, lines = self.cfg, orch.switch_lines
        cfg["models"]["opus"] = dict(cfg["models"]["mimo"], model="mimo/old")
        variants = {"provider": {"mimo": {"models": {"new": {"variants": {"none": {}}}}}}}
        reply = SimpleNamespace(returncode=0, stdout=json.dumps(variants))

        def save(effort):
            config.change_efforts("fix-api", lambda record: config.orchestrating_at(
                cfg["models"], record, "mimo", effort))

        def check(*args, **kw):
            save(current)
            return lines(*args, **kw)

        changes = [("none", "high", "Switch"), ("high", "none", "Restart")]
        with patch.object(orch, "sessions", return_value=[{"name": "fix-api"}]), \
                patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(orch, "tmux_out", return_value=(0, "0")), \
                patch.object(config, "run_adapter", return_value=reply), \
                patch.object(orch, "switch_lines", check):
            for before, current, expected in changes:
                save(before)
                selected = config.load_session(cfg, "fix-api")
                asked = []
                menu.session_mark(cfg, "fix-api", selected, "mimo", 0, {},
                                  lambda _q, _m, action: asked.append(action))
                self.assertEqual((asked, self.orchestrator()), ([expected], "opus"))

    def test_a_malformed_effort_saved_as_the_pane_check_starts_is_refused(self):
        path, lines = config.session_path("fix-api"), orch.switch_lines
        selected = config.load_session(self.cfg, "fix-api")
        before = path.read_text()

        def check(*args, **kw):
            config.change_efforts("fix-api", lambda _: {"fable": entry})
            try:
                return lines(*args, **kw)
            finally:
                path.write_text(before)    # repaired before the menu handles the error

        with patch.object(orch, "sessions", return_value=[{"name": "fix-api"}]), \
                patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(orch, "tmux_out", return_value=(0, "0")), \
                patch.object(orch, "switch_lines", check):
            for entry in ("high", {}):
                note = menu.session_mark(self.cfg, "fix-api", selected, "fable", 0, {},
                                         lambda question, *_: self.fail(question))
                self.assertIn("efforts must give each model its effort", note)
                self.assertEqual((path.read_text(), selected["orchestrator"]), (before, "opus"))
                self.assertFalse(watch.seat_read("fix-api").get("owed_lines"))

    def test_a_move_in_place_reads_an_unanswered_screen_again_and_never_takes_it_as_clear(self):
        covered = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text()
        for screens, why in (([None, covered], "close its side chat first"),
                             ([None, None], "its screen could not be read")):
            with patch.object(orch, "switch_lines", return_value=[{"line": "/model", "pane": "%7"}]), \
                    patch.object(watch, "screen_of", side_effect=screens):
                self.assertEqual(orch.switch_in_place(self.cfg, "fix-api", {
                    "orchestrator": "astra", "account": None}, None), f"fix-api stays on opus: {why}")
            self.assertEqual(self.orchestrator(), "opus")
            self.assertFalse(watch.seat_read("fix-api").get("owed_lines"))

    def test_a_slow_pane_check_shows_the_switching_wait_before_restart(self):
        shown, frame = threading.Event(), terminal.frame

        def framed(title, body=(), *args, **kw):
            if any("switching fix-api to Fable 5.1" in line for line in body):
                shown.set()
            return frame(title, body, *args, **kw)

        def no_lines(*_args, **_kw):
            self.assertTrue(shown.wait(5))
            return None

        with patch.object(orch, "sessions", return_value=[{"name": "fix-api"}]), \
                patch.object(terminal, "frame", side_effect=framed), \
                patch.object(orch, "switch_lines", side_effect=no_lines):
            self.screen(Key("space"), Key("esc"))
        self.assertEqual([question for question, *_ in self.asked], ["Restart fix-api on Fable 5.1?"])

    def test_an_absent_seat_skips_the_pane_read_and_an_unlisted_live_one_asks(self):
        selected, asked = config.load_session(self.cfg, "fix-api"), []
        with patch.object(orch, "tmux_out", return_value=(0, "other")), \
                patch.object(orch, "launch_pane", side_effect=AssertionError("pane read")), \
                patch.object(orch, "switch_orchestrator", return_value=""):
            menu.session_mark(self.cfg, "fix-api", selected, "fable", 0, {},
                              lambda _q, _m, action: asked.append(action))
        self.assertEqual(asked, [])
        for reply in ((0, "other\nfix-api"), (1, "no server"), (124, "timed out"), (127, "eagain")):
            selected, asked = config.load_session(self.cfg, "fix-api"), []
            tmux = lambda *args, r=reply, **_kw: r if args[0] == "list-sessions" else (0, "0")
            with patch.object(orch, "tmux_out", side_effect=tmux), \
                    patch.object(orch, "launch_pane", return_value="%7"):
                menu.session_mark(self.cfg, "fix-api", selected, "fable", 0, {},
                                  lambda _q, _m, action: asked.append(action))
            self.assertEqual((asked, self.orchestrator()), (["Switch"], "opus"))

    def test_a_slow_restart_waits_without_spending_the_next_key(self):
        # Hold the restart past one frame so `waited` enters its `read_key` loop; release on an
        # error too so one inside `waited` never deadlocks `switch_waited`'s `fetch.join()`, but
        # not as the wait before the card ends, which would let the restart outrun its frame.
        release, shown, frame, waited = threading.Event(), [], terminal.frame, menu.waited

        def framed(title, *args, **kw):
            if "restarting" in title:
                shown.append(title)
                release.set()
            return frame(title, *args, **kw)

        def unwound(*args, **kw):
            try:
                return waited(*args, **kw)
            except BaseException:
                release.set()
                raise

        def slow_launch(_name, model, *_a, **_kw):
            release.wait()
            self.launched.append(model)

        with patch.object(menu, "waited", side_effect=unwound), \
                patch.object(terminal, "frame", side_effect=framed), \
                patch.object(orch, "launch", side_effect=slow_launch):
            self.screen(Key("space"), Key("down"), Key("enter"))
        self.assertTrue(shown)
        self.assertEqual((self.orchestrator(), self.launched), ("fable", ["fable"]))

    def test_the_question_s_screen_is_laid_out_anew_on_a_resize(self):
        size, drawn, frame = [100], [], terminal.frame

        def resized():          # the terminal narrows while the question is up
            size[0] = 40

        def framed(title, body=(), *args, **kw):
            drawn.append((size[0], list(body)))
            return frame(title, body, *args, **kw)
        with patch.object(terminal, "width", side_effect=lambda: size[0]), \
                patch.object(terminal, "frame", side_effect=framed):
            self.screen(Key("space"), resized, Key("esc"))
        self.assertEqual(len(self.asked), 1)
        narrow = [line for width, body in drawn if width == 40 for line in body]
        self.assertTrue(narrow)
        self.assertLessEqual(max(map(terminal.cells, narrow)), 40, narrow)

    def test_the_seat_s_own_mark_and_a_refused_move_ask_nothing(self):
        self.refusal = "fable: claude is not installed"
        self.screen(Key("space"))
        self.refusal = ""
        self.screen(Key("down"), Key("space"))      # opus's mark: the seat is on it
        self.assertEqual((self.asked, self.launched, self.orchestrator()), ([], [], "opus"))

    def test_a_builds_mark_saves_at_once_asking_nothing(self):
        self.screen(Key("right"), Key("space"))
        self.assertEqual(self.asked, [])
        self.assertEqual(config.load_session(self.cfg, "fix-api")["workers"],
                         ["opus", "astra", "fable"])

    def test_a_release_listed_during_restart_stops_the_mark_but_not_a_held_effort(self):
        listing = config._kept("claude") / f"{config.DEFAULT_ACCOUNT}.json"
        listing.parent.mkdir(parents=True)

        def confirm(question, meaning, action):
            self.assertEqual(action, "Restart")
            listing.write_text('{"models": [{"id": "claude-fable-5-2"}]}')
            return True

        for column in (0, 1, 2):
            with self.subTest(column=column), patch.object(orch, "tmux_out", return_value=(0, "other")):
                listing.unlink(missing_ok=True)
                self.launched.clear()
                selected = config.save_session(self.cfg, "fix-api", "opus", ["opus"],
                                               {"reviewers": ["astra"]})
                path = config.session_path("fix-api")
                before = path.read_bytes()
                held = {("opus", "effort"): ("xhigh", "max")} if column else {}
                note = menu.flip_mark(self.cfg, "fix-api", selected, held, "fable", column, {}, confirm)
                self.assertEqual(note, "Fable 5.2 is out: no new mark here")
                saved = config.load_session(self.cfg, "fix-api")
                self.assertEqual(saved["orchestrator"], "opus")
                self.assertEqual(self.launched, ["opus"] if column else [])
                if column:
                    self.assertEqual(saved["efforts"]["opus"]["effort"], "max")
                    self.assertEqual((saved["workers"], saved["reviewers"]), (["opus"], ["astra"]))
                else:
                    self.assertEqual(path.read_bytes(), before)

    def test_a_model_id_filled_in_during_restart_leaves_the_build_mark_open(self):
        cfg = config.load()
        del cfg["models"]["fable"]["model"]
        config.save(cfg)
        selected = config.load_session(cfg, "fix-api")
        held = {("opus", "effort"): ("xhigh", "max")}

        def confirm(question, meaning, action):
            config.save(self.cfg)
            return True

        with patch.object(orch, "tmux_out", return_value=(0, "other")), \
                patch.object(menu, "_held", (cfg, menu.config_mark())):
            note = menu.flip_mark(cfg, "fix-api", selected, held, "fable", 1, {}, confirm)
        saved = config.load_session(config.load(), "fix-api")
        self.assertEqual((note, saved["workers"]), (menu.CHANGED, ["opus", "astra"]))
        self.assertEqual(saved["efforts"]["opus"]["effort"], "max")

    def test_card_failure_answers_false_so_the_switch_thread_ends(self):
        answers = []

        def switch(_cfg, _name, _model, asked=None, **_kw):
            answers.append(asked(False))
            return None

        def broken(*_card):
            raise RuntimeError("card ended")

        with patch.object(orch, "switch_orchestrator", side_effect=switch):
            with self.assertRaisesRegex(RuntimeError, "card ended"):
                menu.switch_waited(self.cfg, "fix-api", "fable", providers={}, ask=broken)
        self.assertEqual(answers, [False])

    def test_interrupt_before_card_opens_still_answers_false_and_joins_worker(self):
        class InterruptedReady(threading.Event):
            def wait(self, timeout=None):
                super().wait()
                raise KeyboardInterrupt

        events = iter([InterruptedReady(), threading.Event()])
        replies, workers = [], []

        def switch(_cfg, _name, _model, asked=None, **_kw):
            workers.append(threading.current_thread())
            replies.append(asked(False))
            return None

        with patch.object(menu, "threading", SimpleNamespace(Event=lambda: next(events))), \
                patch.object(orch, "switch_orchestrator", side_effect=switch):
            with self.assertRaises(KeyboardInterrupt):
                menu.switch_waited(self.cfg, "fix-api", "fable", providers={}, ask=lambda *_: True)
        self.assertEqual(replies, [False])
        self.assertFalse(workers[0].is_alive())

    def test_interrupt_during_fetch_start_still_answers_false_and_ends_worker(self):
        ready, answered = threading.Event(), threading.Event()
        events = iter([ready, answered])
        replies, workers = [], []

        class InterruptedFetch(menu.Fetch):
            def start(self):
                super().start()
                ready.wait()
                raise KeyboardInterrupt

        def switch(_cfg, _name, _model, asked=None, **_kw):
            workers.append(threading.current_thread())
            replies.append(asked(False))
            return None

        with patch.object(menu, "threading", SimpleNamespace(Event=lambda: next(events))), \
                patch.object(menu, "Fetch", InterruptedFetch), \
                patch.object(orch, "switch_orchestrator", side_effect=switch):
            with self.assertRaises(KeyboardInterrupt):
                menu.switch_waited(self.cfg, "fix-api", "fable", providers={}, ask=lambda *_: False)
        workers[0].join()
        self.assertEqual(replies, [False])
        self.assertFalse(workers[0].is_alive())

    def test_worker_writes_nothing_to_taken_terminal_stderr(self):
        err = io.StringIO()
        with patch.object(watch, "_write_state", side_effect=OSError("disk full")), \
                patch.object(watch, "_seat_put", side_effect=OSError("disk full")), \
                redirect_stderr(err):
            watch.seat_write("fix-api", usage_wait=None)
            watch.forget("fix-api", acknowledge=False)
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()

"""Another model's orchestrator mark on the `c` screen asks before it moves the seat; the
builds and reviews marks save at once, asking nothing.

The owner (24 Oct): "when pressing a different orch, it should ask me to confirm. As this
restarts the session. for exec and review should be instant."  Space on that mark asks on the
card `x` asks on (terminal.confirm), nothing moved yet; Esc keeps the seat, and `Move` moves
it (menu.session_mark, orch.switch_orchestrator).  A move ak refuses (orch._switch_plan) is
said with no question, and one its running harness takes in place (orch.switch_lines) is made
with none: tests/test_key_seat_switches_in_place.py.

Offline: a throwaway HOME, the keys fed in, the question card the real one with each ask
recorded, and the switch real from its plan on: the plan, the new harness's command and its
launch faked.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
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
from agentkit import config, menu, orch, terminal, update, usage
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
                (orch, "_switch_plan", lambda *_a, **_kw: (self.refusal, None)),
                (orch, "sessions", lambda *_a, **_kw: []),
                (orch, "fresh_command", lambda *_a, **_kw: (["harness"], None)),
                (orch, "launch", lambda name, model, *_a, **_kw: self.launched.append(model)),
                (update, "agentkit_version", lambda: "abc1234"),
                (usage, "collect", lambda *_a, **_kw: usage.Readings({}))):
            self.stack.enter_context(patch.object(target, name, side_effect=value))
        # the terminal taken, as Keyboard says: the card's wait reads keys, not lines (menu.moving)
        self.stack.enter_context(patch.object(terminal, "_TAKEN", Keyboard()))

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
            return next(queued)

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

    def test_a_slow_restart_waits_without_spending_the_next_key(self):
        # Hold the restart past one frame so `waited` enters its `read_key` loop; release on
        # exit too so an error inside `waited` never deadlocks `switch_waited`'s `fetch.join()`.
        release, shown, frame, waited = threading.Event(), [], terminal.frame, menu.waited

        def framed(title, *args, **kw):
            if "restarting" in title:
                shown.append(title)
                release.set()
            return frame(title, *args, **kw)

        def unwound(*args, **kw):
            try:
                return waited(*args, **kw)
            finally:
                release.set()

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
        keys = iter([Key("space"), resized, Key("esc"), Key("esc")])

        def read(*_a, **_kw):
            key = next(keys)
            return key() if callable(key) else key

        def framed(title, body=(), *args, **kw):
            drawn.append((size[0], list(body)))
            return frame(title, body, *args, **kw)
        with patch.object(terminal, "width", side_effect=lambda: size[0]), \
                patch.object(terminal, "frame", side_effect=framed), \
                patch.object(terminal, "read_key", side_effect=read), \
                redirect_stdout(io.StringIO()):
            menu.show_config(False, Keyboard(), "fix-api")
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
        from agentkit import watch
        err = io.StringIO()
        with patch.object(watch, "_write_state", side_effect=OSError("disk full")), \
                patch.object(watch, "_seat_put", side_effect=OSError("disk full")), \
                redirect_stderr(err):
            watch.seat_write("fix-api", usage_wait=None)
            watch.forget("fix-api", acknowledge=False)
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()

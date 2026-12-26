"""Apply's restart notice names its destination on an ASCII terminal as the roster does, and Enter
moves the seat to the model and effort as config.toml spells them."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from test_apply_defaults_live_sync import GRID  # noqa: E402
from agentkit import config, handback, menu, orch, terminal, usage  # noqa: E402

LABEL, EFFORT = "Fable Édition", "élevé"
LINES = orch.switch_lines
ASCII = {"LC_ALL": "C", "PYTHONIOENCODING": "ascii"}
UTF8 = {"LC_ALL": "C.UTF-8", "PYTHONIOENCODING": "utf-8"}


class ApplyRestartText(Sandbox):
    def setUp(self):
        super().setUp()
        self.switch = Mock(return_value=None)
        for target, name, value in (
                (orch, "listing", lambda reconcile=True: [{"name": "fix-api", "closed": False}]),
                (orch, "switch_orchestrator", self.switch),
                (orch, "switch_lines", Mock(return_value=None)),
                (handback, "redress_seat", Mock()), (usage, "held", Mock(return_value={})),
                (terminal, "counting", Mock())):
            self.stack.enter_context(patch.object(target, name, value))
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {"created": 1, "cwd": "/x/acme"})
        self.default(LABEL, EFFORT)

    def default(self, label, effort, name="fable"):
        """New seats' orchestrator is now `name`, called `label`, at `effort`."""
        cfg = config.load()
        cfg["models"][name] = {**cfg["models"]["fable"], "label": label, "effort": effort}
        config.save(cfg, {**cfg["defaults"], "orchestrator": name})

    def apply(self, env, width, *keys):
        """The frames Apply prints, each read with one of `keys`: (what happens first, the key)."""
        encoding, keys, ends = env["PYTHONIOENCODING"], iter(keys), [0]
        out = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="strict", write_through=True)

        def read_key(*_args, **_kw):
            ends.append(out.buffer.tell())
            before, key = next(keys)
            if before:
                before()
            return terminal.Key(key)

        with patch.dict(os.environ, env), patch.object(terminal, "width", return_value=width), \
                patch.object(menu, "_held", (self.cfg, menu.NOT_READ)), \
                patch.object(terminal, "read_key", read_key), \
                patch.object(menu, "moving", read_key), redirect_stdout(out):
            self.assertEqual(menu.apply_defaults(self.cfg, GRID, roles=("orchestrator",)), {})
        self.assertEqual(list(keys), [])
        printed = out.buffer.getvalue()
        frames = [printed[a:b].decode(encoding) for a, b in zip(ends, ends[1:])]
        for line in "".join(frames).splitlines():
            self.assertLessEqual(terminal.cells(line), width, line)
        return [" ".join(frame.split()) for frame in frames]

    def test_the_destination_reads_and_esc_writes_nothing(self):
        def files():
            return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

        before = files()
        for env, said in ((ASCII, r"Fable \xc9dition at \xe9lev\xe9."),
                          (UTF8, f"{LABEL} at {EFFORT}.")):
            for width in (40, 80):
                with self.subTest(env=env, width=width):
                    frame, _ = self.apply(env, width, (None, "esc"), (None, "esc"))
                    self.assertIn(f"fix-api restarts on {said}", frame)
        self.assertEqual(files(), before)
        self.switch.assert_not_called()

    def test_one_question_a_server_tells_which_of_many_sessions_restart(self):
        names, asked = [f"seat-{n}" for n in range(9)], []
        for name in names:
            config.save_session(self.cfg, name, "opus", ["opus"], {"created": 1, "cwd": "/x/acme"})

        def tmux(command, *_args, socket=None, **_kw):
            asked.append(command)
            return (1, "no server running on x") if socket == "" else (0, "\n".join(
                names if command == "list-sessions" else
                [f"{name}\t%{n}\t%{n}\t{int(name == 'seat-4')}" for n, name in enumerate(names)]))

        with patch.object(orch, "tmux_out", tmux), patch.object(orch, "switch_lines", LINES), \
                patch.object(orch, "listing", return_value=[{"name": name} for name in names]):
            frame, _ = self.apply(UTF8, 80, (None, "esc"), (None, "esc"))
        self.assertIn(f"■ seat-8 9 sessions Opus 5.5 xhigh → {LABEL} {EFFORT} "
                      f"seat-4 restarts on {LABEL} at {EFFORT}.", frame)
        self.assertEqual((asked.count("list-panes"), set(asked)), (2, {"list-sessions", "list-panes"}))

    def moved(self):
        """The model, label and effort of the one move asked for."""
        (cfg, name, model, _), kw = self.switch.call_args
        self.switch.assert_called_once()
        self.assertEqual(name, "fix-api")
        return model, cfg["models"][model]["label"], kw["effort"]

    def test_enter_moves_to_the_original_model_and_effort(self):
        for width in (40, 80):
            with self.subTest(width=width):
                self.switch.reset_mock()
                self.apply(ASCII, width, (None, "enter"), (None, "esc"), (None, "esc"))
                self.assertEqual(self.moved(), ("fable", LABEL, EFFORT))

    def test_a_stale_enter_never_approves_an_effort_that_looks_the_same(self):
        # the last two notices read the same though the label and the effort both changed
        for was, now in (((LABEL, EFFORT), (LABEL, r"\xe9lev\xe9")),
                         ((r"Fable \xc9dition", "preview at high"), (f"{LABEL} at preview", "high")),
                         (("Fable", "preview at high"), ("Fable at preview", "high"))):
            with self.subTest(was=was, now=now), patch.object(
                    config, "model_label", lambda _harness, model, said="": said or model):
                self.switch.reset_mock()
                self.default(*was)
                first, second, *_ = self.apply(ASCII, 80, (lambda: self.default(*now), "enter"),
                                               (self.switch.assert_not_called, "enter"),
                                               (None, "esc"), (None, "esc"))
                # but for the change named above the notice
                self.assertEqual(*(re.sub("1 session .*(?= fix-api restarts)", "", frame)
                                   for frame in (first, second)))
                self.assertEqual(self.moved(), ("fable", *now))

    def test_a_stale_enter_never_approves_a_model_that_looks_the_same(self):
        escaped = r"Fable \xc9dition"
        first, second, *_ = self.apply(
            ASCII, 80, (lambda: self.default(escaped, EFFORT, "late"), "enter"),
            (self.switch.assert_not_called, "enter"), (None, "esc"), (None, "esc"))
        self.assertIn(f"restarts on {escaped} at", first)
        self.assertIn(f"restarts on {escaped} [late, ", second)
        self.assertEqual(self.moved(), ("late", escaped, EFFORT))


if __name__ == "__main__":
    unittest.main()

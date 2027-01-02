"""The `c` screen edits the config; nobody edits a file. Offline.

A temporary HOME holds config.toml and the secrets.  The matrix is driven in-process with
`terminal.read_key` fed its keys and a keyboard that is always taken (tests/test_config_matrix.py
drives it on a real pty), and the meters are an empty reading.  What is pinned is the round
trip: a mark writes the seat `fix-api`'s record and never `[defaults]`, efforts are ticked off its
model's own words, a harness's list ticks a whole block in, and Version asks no harness
anything.
"""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, terminal, update, usage

OWN = """max_runs = 0

[tiers]
A = ["solo"]
B = ["solo"]

[models.solo]
harness = "claude"
model = "m"
effort = ""
provider = "anthropic"

[providers.anthropic]
mode = "subscription"
"""


class Taken:
    """The menu's keyboard, taken for good: the keys come from the patched `read_key`."""

    def take(self):
        return True

    def give(self, **_kw):
        pass


class Editor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".config-editor-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"HOME": str(self.home), "NO_COLOR": "1",
                                                         "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(config, "HOME", self.home))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.home / name.lower()))
        self.stack.enter_context(patch.object(terminal, "width", return_value=100))
        self.stack.enter_context(patch.object(terminal, "height", return_value=36))
        # The build under `c`'s rows is a git call; it is pinned, not the checkout.
        self.stack.enter_context(patch.object(update, "agentkit_version",
                                              return_value="2816 · 2026-09-29"))
        # ... and waited for, so every draw has it
        self.stack.enter_context(patch.object(menu.Fetch, "is_alive", menu.Fetch.join))
        self.path = self.home / "config.toml"
        self.path.write_text((REPO / "config.default.toml").read_text())
        config.ensure_dirs()
        config.save_session(config.load(), "fix-api", "opus", ["opus", "astra"])

    @staticmethod
    def drive(*keys, session=None):
        """The `c` screen, on `session` when one is named, against `keys`, then Esc; (the config
        it left, everything it printed)."""
        keys = [terminal.Key(*key) if isinstance(key, tuple) else terminal.Key(key)
                for key in (*keys, "esc")]
        out = io.StringIO()
        with patch.object(terminal, "read_key", side_effect=keys), \
                patch.object(usage, "collect", return_value=usage.Readings({})), \
                redirect_stdout(out):
            left = menu.show_config(False, Taken(), session)
        return left, out.getvalue()

    def record(self):
        return config.load_session(config.load(), "fix-api")

    def test_toggling_a_sessions_workers_writes_its_record_and_not_the_defaults(self):
        # fable in, astra out: the list keeps its order and the new one goes last
        before = self.path.read_bytes()
        self.drive("right", "space", "down", "down", "space", session="fix-api")
        self.assertEqual(self.record()["workers"], ["opus", "fable"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_the_last_worker_may_go_and_its_reviewer_stays(self):
        self.path.write_text(OWN)
        config.save_session(config.load(), "fix-api", "solo", ["solo"])
        before = self.path.read_bytes()
        _, screen = self.drive("right", "right", "space", session="fix-api")
        self.assertNotIn("at least one model reviews", screen)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((self.record()["workers"], self.record()["reviewers"]), ([], ["solo"]))

    def test_an_old_tiers_file_is_written_in_the_new_shape_by_the_first_save(self):
        self.path.write_text(OWN)
        self.drive("down")
        self.assertEqual(self.path.read_text(), OWN)      # nothing changed: nothing to save
        self.drive("right", "space", "up", "space", "esc")
        saved = tomllib.loads(self.path.read_text())
        self.assertNotIn("tiers", saved)
        self.assertEqual(saved["defaults"], {"orchestrator": "solo", "workers": ["solo"],
                                             "role_choices": {"orchestrator": {"solo": ["max"]}}})
        self.assertEqual(saved["models"]["solo"]["effort"], "")

    def test_ticking_efforts_writes_new_seats_choice_and_leaves_the_model_s_own(self):
        levels = [{"id": "claude-opus-5-5", "label": "Opus 5.5",
                   "efforts": ["low", "medium", "high", "xhigh", "max"]}]
        with patch.object(config, "catalog", return_value=levels):
            for keys, want in ((("down", "space"), {"xhigh", "max"}), (("space",), {"max"}),
                               (("up", "up", "space", "down", "space"), {"high", "xhigh", "max"})):
                with self.subTest(want=want):
                    self.drive("down", "right", "space", *keys, "esc")
                    saved = tomllib.loads(self.path.read_text())
                    self.assertCountEqual(saved["defaults"]["role_choices"]["orchestrator"]["opus"], want)
                    self.assertEqual(saved["models"]["opus"]["effort"], "xhigh")

    def test_add_model_writes_complete_entry(self):
        # Codex's name, and its one model, over astra, which it does not list, at astra's
        # effort as near as it goes: nothing typed
        levels = [{"id": "gpt-x", "label": "GPT-X", "efforts": ["low", "high"]}]
        with patch.object(config, "catalog", return_value=levels), \
                patch.object(config, "catalog_held", return_value=levels), \
                patch.object(menu, "read") as read:
            self.drive("down", "down", "enter", "up", "space", "esc")
        self.assertEqual(read.call_count, 0)
        models = tomllib.loads(self.path.read_text())["models"]
        self.assertEqual(models["gpt-x"], {"harness": "codex", "model": "gpt-x",
                                           "effort": "high", "provider": "openai"})
        # offered both ways at once, and in neither default until it is chosen there
        left = config.load()
        self.assertIn("gpt-x", config.offered(left))
        self.assertEqual(left["defaults"], {"orchestrator": "opus", "workers": ["opus", "astra"]})
        _, screen = self.drive()
        self.assertRegex(screen, r"(?m)^  X +□")    # named off its id, GPT's word left out

    def test_add_cancel_writes_nothing(self):
        before = self.path.read_bytes()
        levels = [{"id": "gpt-x", "label": "GPT-X", "efforts": ["low", "high"]}]
        with patch.object(config, "catalog", return_value=levels):
            self.drive(*["down"] * 7, "enter", "enter", "esc", "esc")
        self.assertEqual(self.path.read_bytes(), before)

    def test_unknown_keys_survive_a_write(self):
        text = self.path.read_text()
        text = "mystery = 7\n\n" + text.replace('[models.fable]\nharness = "claude"',
                                                '[models.fable]\nnickname = "f"\nharness = "claude"')
        text += '\n[extra]\nanswer = 42\n\n[extra.nested]\ndeep = true\n'
        self.path.write_text(text)
        levels = [{"id": "claude-opus-5-5", "label": "Opus 5.5",
                   "efforts": ["low", "medium", "high", "xhigh", "max"]}]
        with patch.object(config, "catalog", return_value=levels):
            self.drive("down", "right", "space", "down", "space", "esc")
        again = tomllib.loads(self.path.read_text())
        self.assertEqual(again["mystery"], 7)
        self.assertEqual(again["models"]["fable"]["nickname"], "f")
        self.assertEqual(again["extra"], {"answer": 42, "nested": {"deep": True}})
        self.assertEqual(again["defaults"]["role_choices"], {"orchestrator": {"opus": ["xhigh", "max"]}})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_the_version_is_read_once_per_visit_and_no_harness_is_asked(self):
        # One git call a visit, no matter how often the screen redraws underneath it, and no
        # harness binary or network at all: a slow one must not freeze the screen.
        with patch.object(update, "version") as versions, \
                patch.object(update, "agentkit_version", return_value="abc1234") as build, \
                patch.object(update, "behind") as asked:
            self.drive("tab", "tab", "down")      # Settings, three draws of it
            self.drive("tab", "tab", "x")         # a key that does nothing: two draws
            self.drive("x", session="fix-api")    # a session's models ask nothing
        self.assertEqual((versions.call_count, build.call_count, asked.call_count), (0, 2, 0))

    def test_a_failed_save_changes_nothing_and_says_why_on_a_phone(self):
        levels = [{"id": "claude-fable-5-1", "label": "Fable 5.1",
                   "efforts": ["low", "medium", "high", "xhigh", "max"]}]
        before = self.path.read_bytes()
        with patch.object(config, "save", side_effect=OSError("disk full")), \
                patch.object(config, "catalog", return_value=levels), \
                patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "height", return_value=24):
            for keys in (("space",), ("right", "space"), ("right", "right", "space"),
                         ("down", "right", "space")):
                with self.subTest(keys=keys):
                    left, screen = self.drive(*keys)
                    self.assertEqual(left["defaults"], {"orchestrator": "opus",
                                                        "workers": ["opus", "astra"]})
                    self.assertEqual(left["models"]["fable"]["effort"], "xhigh")
                    said = [frame.splitlines() for frame in screen.split("agentkit · config")
                            if "config: disk full" in frame]
                    self.assertTrue(said, screen)
                    self.assertLessEqual(len(said[0]), 23)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_model_called_like_a_row_is_a_model(self):
        self.path.write_text(self.path.read_text() + '\n[models.Subscriptions]\nharness = "claude"\n'
                             'model = "m"\neffort = "high"\nprovider = "anthropic"\n')
        with patch.object(menu, "config_subscriptions") as step:
            # fable, opus, then Subscriptions, a Claude
            self.drive("down", "down", "right", "space", session="fix-api")
        self.assertEqual(step.call_count, 0)
        self.assertEqual(self.record()["workers"], ["opus", "astra", "Subscriptions"])

    def test_notifications_opens_over_a_config_changed_since_as_it_saves_nothing(self):
        with patch.object(menu, "_stale", return_value=True), \
                patch.object(menu.settings_page.notifications_page, "show") as step:
            self.drive("tab", "tab", *["down"] * 30, "space", "enter")
        self.assertEqual(step.call_count, 1)

    def test_main_screen_lists_values(self):
        _, screen = self.drive()
        self.assertTrue(screen.startswith("agentkit · config "), screen)
        for bit in ("orchestrates", "Claude", "■", "□", "xhigh", "Your runs", "Subscriptions",
                    "esc back"):
            self.assertIn(bit, screen)
        opus = config.model_name(config.load(), "opus")      # by its full name, orchestrating
        self.assertTrue(any(line.startswith(f"  {opus} ") and "■" in line
                            for line in screen.splitlines()), screen)
        self.assertNotIn("Update", screen)
        self.assertNotIn("harnesses", screen)


if __name__ == "__main__":
    unittest.main()

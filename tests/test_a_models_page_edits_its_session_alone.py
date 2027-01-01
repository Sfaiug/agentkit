"""A session's models page names it and changes it alone, whatever it is called, as `c` changes
new seats' ([defaults], test_new_seats_marks), asking nothing.
Offline: a throwaway HOME, the keys fed in, the switch faked as test_switch_orchestrator proves.
"""

from contextlib import redirect_stdout
import io
import re
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, orch, terminal, update, usage  # noqa: E402
from agentkit.terminal import Key  # noqa: E402

SEATS = ("fix-api", "acme")


class EditsAlone(Sandbox):
    def setUp(self):
        super().setUp()
        for name in SEATS:
            config.save_session(self.cfg, name, "opus", ["opus", "astra"],
                                {"reviewers": ["astra"], "cwd": "/", "created": 0})
        self.moved = []

        def switch(cfg, name, model, providers=None, **_kw):
            self.moved.append((name, model))
            config.update_session(name, orchestrator=model)
            return ""
        for target, name, value in ((orch, "switch_orchestrator", switch),
                                    (terminal, "confirm", AssertionError),     # nothing asks
                                    (update, "agentkit_version", lambda: "abc1234"),
                                    (usage, "collect", lambda *_a, **_k: usage.Readings({}))):
            self.stack.enter_context(patch.object(target, name, side_effect=value))

    def typed(self, keys, session):
        for key in (*keys, "esc"):
            if key == "gone":       # its record deleted while the page is open
                config.session_path(session).unlink()
            else:
                yield Key(key)

    def screen(self, *keys, session=None):
        """What the page opened for `session` was headed, as it changed, as it read `keys`."""
        drawn, keyboard = io.StringIO(), type("Keyboard", (), dict.fromkeys(("take", "give"), lambda _: True))()
        with patch.object(terminal, "read_key", side_effect=self.typed(keys, session)), \
                redirect_stdout(drawn):
            menu.show_config(False, keyboard, session)
        heads = re.findall(r"agentkit · (.*?) \d\d:\d\d ", terminal.plain(drawn.getvalue()))
        return [head for at, head in enumerate(heads) if not at or head != heads[at - 1]]

    def test_a_flip_is_for_whom_the_page_is_headed_asking_nothing(self):
        self.assertEqual(self.screen("space"), ["config"])               # new seats': fable
        self.assertEqual((config.load()["defaults"]["orchestrator"], self.moved), ("fable", []))
        self.assertEqual(self.screen("space", session="acme"), ["acme · models"])
        self.assertEqual(self.moved, [("acme", "fable")])

    def test_a_session_whose_name_is_no_slug_is_edited_alone(self):
        config.save(self.cfg)
        config.save_session(self.cfg, "new-seats", "opus", ["opus"])    # its name's slug
        others = config.session_path("new-seats"), config.HOME / config.CONFIG_NAME
        before, name = [path.read_bytes() for path in others], "new seats"
        for keys in (("right", "space"), ("down", *["right"] * 3, "space", "down", "space")):
            for gone in ([], ["gone"]):
                with self.subTest(keys=keys, gone=gone):
                    was = config.save_session(self.cfg, name, "opus", ["opus"])
                    # a second Esc where an effort not saved keeps the page open, saying so
                    self.assertEqual(self.screen(*keys[:-1], *gone, "space", "esc", session=name),
                                     [f"{name} · models"])
                    self.assertEqual([path.read_bytes() for path in others], before)
                    now = config.load_session(self.cfg, name, required=False)
                    self.assertTrue(now is None if gone else now != was, now)

    def test_a_session_with_no_record_changes_no_other_session(self):
        config.save(self.cfg)
        before = config.session_path("fix-api").read_bytes()    # the name its spaces' slug leads to
        with patch.object(menu, "pause"):
            self.assertEqual(self.screen("right", "space", session="fix api"), [])
        self.assertEqual(config.session_path("fix-api").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

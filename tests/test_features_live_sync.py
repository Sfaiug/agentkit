"""A hub wake asks for fresh switches before the next tick, unless a local flip is pending."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu


class FeaturesLiveSync(unittest.TestCase):
    def setUp(self):
        self.acme = Path("/nonexistent/code/acme")
        entry = {"rows": [{"id": "export"}], "error": "", "asked": 100.0,
                 "going": False, "set": 0, "flips": {}}
        self.enterContext(patch.dict(menu._SWITCHES, {str(self.acme): entry}))
        self.enterContext(patch.object(menu.motion, "moment", return_value=100.0))
        self.thread = self.enterContext(patch.object(menu.threading, "Thread"))
        self.hub = Mock(fd=None)

    def test_a_wake_starts_one_list_and_the_screen_draws_its_answer(self):
        self.hub.drain.side_effect = [False, True, True, False]
        rows = [{"id": "export", "you": True}]
        starts, shown = [], []

        def matrix_key(_title, body, _places, _rows, here, top, *_a, **_kw):
            starts.append(self.thread.return_value.start.call_count)
            shown.append("●" in body[1])
            if len(shown) == 4:                 # let the list answer after the second wake
                self.assertEqual(starts, [0, 0, 1, 1])
                work = self.thread.call_args.kwargs
                work["target"](*work["args"])
            return "back" if len(shown) == 5 else None, here, None, top

        with patch.object(menu.terminal, "utf8", return_value=True), \
                patch.object(menu, "matrix_key", matrix_key), \
                patch.object(menu, "features_run", return_value=(rows, "")) as run:
            menu._features(self.acme, False, self.hub)
        run.assert_called_once_with(self.acme, "list")
        self.assertEqual(shown, [False] * 4 + [True])

    def test_a_wake_during_a_flip_is_drained_without_starting_a_list(self):
        keys = iter(("space", None, "back"))
        self.hub.drain.return_value = True
        with patch.object(menu, "Fetch", return_value=Mock(began=100.0)) as flip, \
                patch.object(menu, "matrix_key", lambda _title, _body, _places, _rows, here, top,
                             *_a, **_kw: (next(keys), here, None, top)):
            menu._features(self.acme, False, self.hub)
        flip.assert_called_once()
        self.hub.drain.assert_called_once_with()
        self.thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()

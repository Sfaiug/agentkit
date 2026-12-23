"""A menu drawing another process's read first (`agentkit/warm.py`) keeps each project's feature
rows until its own `list` answers: its read behind that frame hides no count of hidden features.
They are its heading's alone: the features screen has no row of them for Space to flip."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import menu, warm
from fixtures.sandbox import Sandbox


class Handed(Sandbox):
    def setUp(self):
        super().setUp()
        self.acme, self.rows = self.root / "acme", [{"id": "export", "everyone": False}]
        read = [[], ([dict(name="acme", checkout=self.acme, seats=[], switches=self.rows)],
                     [], 0, {})]
        live, self.listed = menu.Live(self.cfg), menu._list_switches
        self.addCleanup(live.close)
        live.watcher = object()                 # no thread: nothing reads behind this frame
        self.stack.enter_context(patch.dict(menu._SWITCHES, clear=True))
        self.stack.enter_context(patch.dict(menu._HANDED, clear=True))
        # a list not yet answered
        self.stack.enter_context(patch.object(menu, "_list_switches", lambda *_: None))
        with patch.object(warm, "latest", return_value=read):
            live.watch([])

    def test_the_first_frames_feature_rows_stay_until_this_menus_list_answers(self):
        self.assertEqual(menu.switches(self.acme), self.rows)
        with patch.object(menu, "features_run", return_value=([], "")):
            self.listed(self.acme, menu._SWITCHES[str(self.acme)])
        self.assertEqual(menu.switches(self.acme), [])   # its own answer, of none, is the one drawn

    def test_a_later_frame_drawing_none_hands_none(self):
        menu.switches_handed([[dict(name="acme", checkout=self.acme, seats=[], switches=[])]])
        self.assertEqual(menu.switches(self.acme), [])

    def test_space_on_the_features_screen_before_that_list_answers_sets_nothing(self):
        keys, fetch = iter(("space", "back")), menu.Fetch

        def landed(work):                       # what Space asks has answered by the next key
            flip = fetch(work)
            flip.join()
            return flip
        with patch.object(menu, "matrix_key", lambda _title, _body, _places, _rows, here, top,
                          *_, **_kw: (next(keys), here, None, top)), \
                patch.object(menu, "Fetch", landed), \
                patch.object(menu, "features_run", return_value=(None, "")) as asked:
            menu.show_features(self.acme)
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()

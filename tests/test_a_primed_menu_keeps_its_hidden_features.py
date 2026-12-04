"""A menu drawing another process's read first (`agentkit/warm.py`) keeps each project's feature
rows until its own `list` answers: its read behind that frame hides no count of hidden features."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import menu, warm
from fixtures.sandbox import Sandbox


class Handed(Sandbox):
    def test_the_first_frames_feature_rows_stay_until_this_menus_list_answers(self):
        acme, rows = self.root / "acme", [{"id": "export", "everyone": False}]
        read = [[], ([dict(name="acme", checkout=acme, seats=[], switches=rows)], [], 0, {})]
        live, listed = menu.Live(self.cfg), menu._list_switches
        self.addCleanup(live.close)
        live.watcher = object()                 # no thread: nothing reads behind this frame
        with patch.object(warm, "_PRIMED", read), patch.dict(menu._SWITCHES, clear=True), \
                patch.object(menu, "_list_switches", lambda *_: None):   # a list not yet answered
            live.watch([])
            self.assertEqual(menu.switches(acme), rows)
            with patch.object(menu, "features_run", return_value=([], "")):
                listed(acme, menu._SWITCHES[str(acme)])
            self.assertEqual(menu.switches(acme), [])    # its own answer, of none, is the one drawn


if __name__ == "__main__":
    unittest.main()

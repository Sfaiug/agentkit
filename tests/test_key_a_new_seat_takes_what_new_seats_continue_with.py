"""A new seat's record takes what new seats continue with.

The owner, 1 Dec 2026: "I want the following main models, but if out of usage, then continue
with the following model/s".  config.toml's [defaults.continue_with] continues builders with
acme-two and reviewers with nothing.  `ak orch` makes a seat plainly, then one with `--model` and
`--workers`: each record's `continue_with` is that table, and its efforts are those of the models
it runs alone, so acme-two runs at its entry's when continued with.  The second seat's creation
writes config.toml again, as new seats' marks changed, and it still holds the table as staged,
an empty list included.  Black-box, as tests/test_key_config_defaults.py opens a seat.
"""

import json
import sys
from pathlib import Path
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home

TABLE = {"workers": ["acme-two"], "reviewers": []}
STAGED = '[defaults.continue_with]\nworkers = ["acme-two"]\nreviewers = []\n'


def record(home, seat):
    return json.loads((home.path / ".agentkit" / "state" / f"session-{seat}.json").read_text())


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NewSeats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        cls.config = akconfig.write(home, {"acme-one": "claude", "acme-two": {
            "harness": "claude", "effort": "medium"}, "acme-three": "claude"},
                                    workers=["acme-one"], extra=STAGED)
        fakeadapter.install(home, claude="pass")
        # Enter takes the orchestrator and the workers offered
        cls.done = [home.ak("orch", "fix-api", tty=True, input="\r\r"),
                    home.ak("orch", "fix-ui", "--model", "acme-three", "--workers", "acme-three",
                            tty=True)]

    def test_each_seat_opens(self):
        for done in self.done:
            self.assertEqual(done.code, 0, done.out + done.err)

    def test_each_record_continues_with_the_table_holding_only_its_own_models_efforts(self):
        for seat, model in (("fix-api", "acme-one"), ("fix-ui", "acme-three")):
            with self.subTest(seat):
                held = record(self.home, seat)
                self.assertEqual((held["orchestrator"], held["workers"]), (model, [model]))
                self.assertEqual(held["continue_with"], TABLE)
                self.assertEqual(held["efforts"], {model: {"effort": "high"}})

    def test_config_toml_keeps_the_table_as_staged(self):
        text = self.config.read_text()
        self.assertIn("[defaults.continue_with]", text.splitlines())
        written = tomllib.loads(text)
        self.assertEqual(written["defaults"]["continue_with"], TABLE)
        self.assertEqual(written["defaults"]["orchestrator"], "acme-three")


if __name__ == "__main__":
    unittest.main()

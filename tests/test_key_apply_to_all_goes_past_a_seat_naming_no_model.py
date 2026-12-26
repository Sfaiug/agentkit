"""Enter on `a` goes on past a seat whose record holds no model's name as its orchestrator.

A hand-edited record's orchestrator, a list where ak writes a name, once ended the menu with a
TypeError before the seats listed after it took anything.  That seat takes [defaults]'s executors
and reviewers as any other does, its move refused under the rows for the record that does not read,
and the seat after it takes them too.  Black-box: `AK_BIN`, in a person's terminal
(tests/fixtures/akterm.py) over two seats as ak leaves them (tests/fixtures/akseat.py), their
harnesses fakes (tests/fixtures/fakeadapter.py), judged by the seats' records and the note under
the rows; this test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_defaults_apply_to_all import CALM, KEYS, MODELS, key_line, lines

ROLES = ("orchestrator", "workers", "reviewers")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyGoesPastASeatNamingNoModel(unittest.TestCase):
    def test_the_seats_listed_after_it_take_the_defaults(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS, workers=["fable"], reviewers=["astra"])
        # made at once, so listed by name: the bad record first
        Seat(home, "acme-a", model="fable",
             record={**CALM, "created": 123, "orchestrator": ["fable"]})
        Seat(home, "acme-b", model="fable", record={**CALM, "created": 123})
        term = Terminal(home, size=(100, 30), env={"NO_COLOR": "1"})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("c config")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS)
        term.keys("Right", "Right", "Enter", "Escape", "a")
        term.wait("⏎ apply to 1")
        term.keys("Enter")
        screen = term.wait(lambda screen: "✓ 1 session updated" in screen and "  acme-a: " in screen)
        self.assertIn("orchestrator must be a model name",
                      " ".join(line.strip() for line in lines(screen)))

        def roles(name):
            record = json.loads((home.path / f".agentkit/state/session-{name}.json").read_text())
            return {role: record.get(role) for role in ROLES}
        self.assertEqual(roles("acme-a"),
                         {"orchestrator": ["fable"], "workers": ["opus"], "reviewers": ["opus"]})
        self.assertEqual(roles("acme-b"),
                         {"orchestrator": "fable", "workers": ["opus", "fable"], "reviewers": ["opus"]})


if __name__ == "__main__":
    unittest.main()

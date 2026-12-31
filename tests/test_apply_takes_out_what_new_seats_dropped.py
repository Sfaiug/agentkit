"""Apply takes out of a session what new seats' settings gave it and hold no more, however long before
`a` they dropped it; what was marked on the session's own page stays.

The owner, 26 Dec 2026, after taking builders' and reviewers' efforts out on `c`: "I applied to all, it
even says when I want to apply again 'Already up to date'", and a session's page still had them all.
Black-box: `AK_BIN` in a person's terminal over `Sessions`
(tests/test_key_apply_to_all_lists_its_sessions.py); fails on main, where they stay.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import Sessions
from test_key_defaults_apply_to_all import MODELS, key_line, lines

# as new seats started: Opus builds at two efforts, Fable and Astra too, and Opus reviews beside Astra
OLD = {"workers": ["opus", "fable", "astra"], "reviewers": ["astra", "opus"],
       "role_choices": {"executor": {"opus": ["high", "xhigh"]}}, "efforts": {"fable": {"effort": "xhigh"}},
       "continue_with": {"orchestrator": [], "workers": ["fable"]}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyTakesOutWhatNewSeatsDropped(Sessions):
    def setUp(self):
        super().setUp()     # new seats' settings, changed since: Opus builds at xhigh, Astra reviews
        self.config = akconfig.write(self.home, MODELS, workers=["opus"], reviewers=["astra"])

    def marks(self):
        return {name: (record["workers"], record["reviewers"], (record["role_choices"] or {}).get("executor"))
                for name, record in self.records().items()}

    def mark(self, model, mark, nth, ticked):
        """Click the `nth` `mark` of `model`, until the page shows `ticked` on: a key typed while it still
        saves is let go, however early the file has the change."""
        self.click(model, mark, nth)
        self.term.wait(lambda s: [n.count("■") for n in lines(s) if n[2:].startswith(model)] == [ticked])

    def apply(self, then):
        """`a` with builds and reviews ticked and Enter, until nothing is left to change; back on `c`."""
        self.term.keys("a")
        self.term.wait("Apply to current sessions")
        for role in ("orchestrates", "builds", "reviews"):
            if (f"■ {role}" in self.term.screen()) == (role == "orchestrates"):
                self.click("Apply to current sessions", role)
                self.term.wait(f"{'□' if role == 'orchestrates' else '■'} {role}")
        self.term.wait(lambda s: "⏎ apply to 2" in key_line(s))
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        self.term.keys("Left")
        self.term.wait(then)
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")

    def test_what_c_dropped_leaves_every_session_and_a_mark_of_its_own_stays(self):
        self.up({name: {"model": "fable", "record": OLD} for name in ("acme-api", "acme-web")}, own=False)
        self.apply("Already up to date")
        kept = (["opus"], ["astra"], None)      # no list of efforts: Opus at its own, xhigh, alone
        self.assertEqual(self.marks(), {"acme-api": kept, "acme-web": kept})

        self.term.keys("Escape")                                # Fable marked on acme-web's own page
        self.term.wait("c config")
        self.term.press("acme-web", "models")
        self.term.wait("esc back")
        self.mark("Fable 5.1", "□", 0, 1)
        self.assertEqual(self.marks()["acme-web"][0], ["opus", "fable"])
        self.term.keys("Escape")
        self.term.wait("c config")
        self.term.keys("c")
        self.term.wait("a apply to current sessions")

        for press in (("□", 1, 2), ("■", 0, 1)):        # Astra builds for new seats, then not
            self.mark("6 Astra", *press)
            self.apply("Up to date except builds marked in acme-web")
        self.assertEqual({name: marks[0] for name, marks in self.marks().items()},
                         {"acme-api": ["opus"], "acme-web": ["opus", "fable"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)

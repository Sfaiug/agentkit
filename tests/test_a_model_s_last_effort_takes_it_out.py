"""Unticking a model's last effort takes it out of that role, as Space on its mark does, and an
orchestrator that has to stay says so: on new seats' `c`, in Apply and on a seat's page.
In a person's terminal over seats as ak leaves them (Sessions), in a temporary HOME.  Offline."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig  # noqa: E402
from fixtures.akbin import REAL_TMUX  # noqa: E402
from fixtures.akterm import models_page  # noqa: E402
from test_tick_one_effort import _cfg  # noqa: E402
from test_key_apply_to_all_lists_its_sessions import Sessions  # noqa: E402
from test_key_defaults_apply_to_all import CALM, MODELS, key_line  # noqa: E402
from agentkit import menu  # noqa: E402

KEEP = "Keep an orchestrator selected."
# Opus builds and reviews in both
SEATS = {name: {"model": "fable", "record": CALM} for name in ("acme-api", "acme-web")}
AT_HIGH = {**MODELS, "opus": {"harness": "claude", "effort": "high"}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LastEffort(Sessions):
    def start(self, extra="", **kwargs):
        self.config = akconfig.write(self.home, AT_HIGH, workers=["opus"], reviewers=["astra"],
                                     extra=extra)
        self.given = self.config.read_text()
        self.up(SEATS, **kwargs)

    def builders(self):
        return akconfig.read(self.home)["defaults"]["workers"]

    def crews(self):
        return {name: (record["workers"], record["reviewers"])
                for name, record in self.records().items()}

    def closed(self, mark):     # no list open, the highlight on Opus's `mark`
        self.term.wait(lambda s: "□ low" not in s and any(
            "Opus 5.5" in line and f"[{mark}]" in line for line in s.split("\n")))

    def test_a_builders_only_effort_takes_it_out_and_space_puts_it_back(self):
        self.start()
        self.term.keys("Down", "Right", "Enter")
        self.assertIn("␣ mark", key_line(self.term.wait("[■]high")))
        self.term.keys("Space")
        self.closed("□")
        self.assertEqual(self.builders(), [])
        self.term.keys("Space")
        self.closed("■")
        self.assertEqual(self.builders(), ["opus"])

    def test_one_builds_continue_with_too_is_left_on_its_mark(self):
        self.start('[defaults.continue_with]\nworkers = ["opus"]')
        models = akconfig.read(self.home)["models"]
        self.term.keys("Down", "Right", "Right", "Enter")
        self.term.wait("[■]high")
        self.term.keys("Space")
        self.closed("▒")
        self.assertEqual(self.builders(), [])
        self.term.keys("Space")
        self.closed("■")
        self.assertEqual((self.builders(), akconfig.read(self.home)["models"]), (["opus"], models))

    def test_by_a_click_at_40_columns(self):
        self.start(size=(40, 50))
        self.click("Opus 5.5", "high")
        self.term.wait("□ medium")
        self.click("□ xhigh", "■")
        self.closed("□")
        self.assertEqual(self.builders(), [])
        self.click("Fable", "■")            # the last orchestrator's mark
        self.term.wait(KEEP)

    def test_of_two_efforts_the_first_leaves_the_other_and_the_second_takes_it_out(self):
        self.start('[defaults.role_choices]\nexecutor = { opus = ["high", "xhigh"] }')
        self.term.keys("Down", "Right", "Enter")
        self.term.wait("[■]high")
        self.term.keys("Space")
        self.term.wait("[□]high")
        kept = akconfig.read(self.home)["defaults"]
        self.assertEqual((kept["workers"], kept["role_choices"]["executor"]),
                         (["opus"], {"opus": ["xhigh"]}))
        self.term.keys("Right", "Space")
        self.closed("□")
        self.assertEqual(self.builders(), [])

    def test_in_apply_the_draft_alone_changes_until_enter(self):
        self.start()
        before = self.crews()
        self.term.keys("a")
        self.term.wait("Choose sessions")
        self.click("Opus 5.5", "high")
        self.term.wait("[■]high")
        self.term.keys("Space")
        self.closed("□")
        self.term.wait("⏎ apply to 2")
        self.assertEqual((self.config.read_text(), self.crews()), (self.given, before))
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        self.assertEqual(self.crews(), dict.fromkeys(SEATS, ([], ["opus"])))
        self.assertEqual(self.config.read_text(), self.given)

    def test_on_a_seats_page_a_reviewer_leaves_that_seat_alone(self):
        self.start()
        self.term = models_page(self, self.home, "acme-api", env={"NO_COLOR": "1"})
        self.term.wait("acme-api · models")
        self.term.keys("Down", *["Right"] * 3, "Enter")
        self.term.wait("[■]high")
        self.term.keys("Space")
        self.closed("□")
        self.assertEqual(self.crews(), {"acme-api": (["opus"], []), "acme-web": (["opus"], ["opus"])})
        self.assertEqual(self.config.read_text(), self.given)

    def test_the_last_orchestrator_stays_and_says_so(self):
        self.start()
        before = self.records()

        def stays(shown):       # said once, still ticked, and gone at the next key
            self.term.keys("Space")
            screen = self.term.wait(lambda s: KEEP in s and shown in s)
            self.assertEqual(screen.count(KEEP), 1)
            self.assertNotIn("␣", key_line(screen))
            self.term.keys("Right")
            self.term.wait(lambda s: KEEP not in s)

        stays("[■]")                        # its mark
        self.term.keys("Enter")
        self.term.wait("[■]xhigh")
        stays("[■]xhigh")                   # its effort
        self.term.keys("Escape", "a")
        self.term.wait("Choose sessions")
        self.click("Fable 5.1", "xhigh")
        self.term.wait("[■]xhigh")
        stays("[■]xhigh")
        self.term.keys("Escape", "Left")
        self.term.wait(lambda s: "[■]" in s and "□ low" not in s)
        stays("[■]")
        self.assertEqual((self.config.read_text(), self.records()), (self.given, before))


class SeatsOrchestrator(unittest.TestCase):
    def test_the_effort_of_the_one_a_seat_runs_stays_and_says_so(self):
        """Its page opens no list there: the rule holds for whatever calls it."""
        cfg, seat = _cfg(), {"orchestrator": "acme", "workers": ["acme"]}
        with patch.object(menu, "effort_levels", return_value=["low", "medium"]), \
                patch.object(menu, "roles_saved", side_effect=AssertionError("saved")):
            self.assertEqual(menu.tick_effort(cfg, "fix-api", seat, {}, "acme", 3, "medium",
                                              {}, None, False, None), menu.KEEP_ORCHESTRATOR)


if __name__ == "__main__":
    unittest.main()

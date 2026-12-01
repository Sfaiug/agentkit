"""A refusal naming how long until it resets (`resets in <length>.`) parks its login until then.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): an Antigravity seat on a meterless provider with
one login resting on `Resets in 30h0m0s.` has `exhausted_until` in `.agentkit/state/usage.json`
bracketed by `before` and `after` the tick plus 30 h; without that sentence it is parked earlier.
"""

from datetime import datetime, timezone
import json, subprocess, sys, time, unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, Seat

REFUSAL = "Individual quota reached. Please upgrade your subscription to increase your limits."
THIRTY_HOURS, AT = 30 * 3600, 1796120000.0
ISO_MOMENT = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp()


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ARefusalNamingHowLongUntilItResets(unittest.TestCase):
    def after_tick(self, refusal):
        home = Home()
        self.addCleanup(home.close)
        now = time.time()
        akconfig.write(home, ["gemini"])
        fakeadapter.install(home, antigravity="pass")
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"google": {"provider": "google", "meters": [], "none": True,
                                     "none_reason": "no meter", "resets": 0}}})
        screen = (FIXTURES / "antigravity-stall-pane.txt").read_text(encoding="utf-8").replace(
            "You have exhausted your quota on this model.", refusal, 1)
        Seat(home, "acme", model="gemini", screen=screen)
        before = time.time()
        tick = home.tick()
        after = time.time()
        self.assertEqual(tick.code, 0, tick.out + tick.err)
        path = home.path / ".agentkit/state/usage.json"
        return json.loads(path.read_text())["providers"]["google"], before, after

    def test_refusal_naming_length_parks_login_for_that_length(self):
        google, before, after = self.after_tick(f"{REFUSAL} Resets in 30h0m0s.")
        until = google.get("exhausted_until")
        self.assertIsNotNone(until, google)
        self.assertGreaterEqual(until, before + THIRTY_HOURS, google)
        self.assertLessEqual(until, after + THIRTY_HOURS, google)

    def test_refusal_without_length_parks_login_earlier(self):
        google, before, _ = self.after_tick(REFUSAL)
        until = google.get("exhausted_until")
        self.assertIsNotNone(until, google)
        self.assertLess(until, before + THIRTY_HOURS, google)


class TryAgainAtLength(unittest.TestCase):
    def test_exact_shape_and_boundaries(self):
        zeros = "0" * 4300
        cases = [
            (f"{REFUSAL} Resets in 51m38s.", AT + 51 * 60 + 38),
            ("\u2026 Resets in 8m16s.", AT + 8 * 60 + 16),
            ("Resets in 2h5m0s.", AT + 2 * 3600 + 5 * 60), ("Resets in 45s.", AT + 45),
            ("Resets in 3h.", AT + 3 * 3600),
            ("RESETS IN 0002H05M01S.", AT + 2 * 3600 + 5 * 60 + 1),
            ("Resets in 2h. 5m more.", AT + 2 * 3600),
            ("quotaResets in 45s. Resets in 500s.", AT + 45),
            (f"Resets in {zeros}1h.", AT + 3600), (f"Resets in {zeros}0h1m.", AT + 60),
            ("Resets in 45s: later.", None), ("Resets in 2h 5m.", None),
            ("resets in 2 hours.", None), ("Resets in 1.5s.", None),
            ("Resets in 0s.", None), ("Resets in 0m0s.", None),
            ("Resets \u0130N 45s.", None), ("Resets in 4\x1b[1C5s.", None),
            ("Resets in 45s.\x1b[1C later", None), (f"Resets in {'9' * 400}h.", None),
            ("Resets in 999999999999h.", None),
            ("Usage resets at 2026-12-01T10:00:00Z. Resets in 5m0s.", ISO_MOMENT),
        ]
        probe = (
            "import json, sys, types; from agentkit import turns; "
            "turns.time = types.SimpleNamespace(time=lambda: float(sys.argv[1])); "
            "print(json.dumps([turns.try_again_at(text) for text in json.loads(sys.argv[2])]))"
        )
        done = subprocess.run(
            [sys.executable, "-c", probe, str(AT), json.dumps([text for text, _ in cases])],
            cwd=TESTS.parent, capture_output=True, text=True, check=True)
        for (text, want), actual in zip(cases, json.loads(done.stdout)):
            with self.subTest(text=text[:40]):
                self.assertEqual(actual, want)


if __name__ == "__main__":
    unittest.main()

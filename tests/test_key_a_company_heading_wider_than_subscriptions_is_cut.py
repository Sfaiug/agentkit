"""A company heading wider than `Subscriptions` is cut to the page's width (`terminal.cut(...,
spaced=True)`), keeping its own spacing, so it holds one row ending in `…` and its first login
stands on the row under it; a company heading that fits is drawn as configured.

The owner, 10 Nov 2026: "Make sure every screen feels and is operated in the same sort of way."
Black-box: `AK_BIN`'s menu in a 50-column terminal (tests/fixtures/akterm.py) in a temporary HOME,
its harness faked (tests/fixtures/fakeadapter.py), Subscriptions at rest.  This test fails against
`/bin/false`.
"""

import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import look, plain, settled
from fixtures.akterm import SERVER, Terminal
from test_key_subscriptions_page import PAGE, body, lines, title

WIDTH = 50
WIDE = "Nuage Pro International Research and Cloud Model Subscription"
WIDE_CUT = "Nuage Pro International Research and Cloud Model…"
SPACED = "Boreal  Cloud Research and Distributed Systems Lab Subscription"
SPACED_CUT = "Boreal  Cloud Research and Distributed Systems…"
EXACT = "Harbor Cloud Platform International Systems Group!"
SHORT = "Acme  Cloud"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CompanyHeadingWiderThanSubscriptionsIsCut(unittest.TestCase):
    def test_wide_headings_are_cut_to_one_row_and_fitting_headings_stay_as_configured(self):
        self.assertEqual(len(EXACT), WIDTH)
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, {
            "nuage-m": {"harness": "claude", "provider": "nuage"},
            "boreal-m": {"harness": "claude", "provider": "boreal"},
            "harbor-m": {"harness": "claude", "provider": "harbor"},
            "acme-m": {"harness": "claude", "provider": "acme"},
        }, providers={
            "nuage": {"mode": "subscription", "name": WIDE},
            "boreal": {"mode": "subscription", "name": SPACED},
            "harbor": {"mode": "subscription", "name": EXACT},
            "acme": {"mode": "subscription", "name": SHORT},
        })
        now = time.time()
        meter = {"meters": [{"name": "weekly", "used": 20, "window_secs": 604800}],
                 "error": None, "probed_at": now}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {
            name: meter for name in ("nuage", "boreal", "harbor", "acme")}})
        term = Terminal(home, size=(WIDTH, 40))
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait(lambda screen: "c config" in screen and "esc leave" in screen)
        term.keys("c")
        term.wait("Subscriptions")
        for _ in range(20):
            screen = term.wait(lambda s: "Subscriptions" in s
                               and sum(line.startswith("› ") for line in lines(s)) == 1)
            if any(line.startswith("› Subscriptions") for line in lines(screen)):
                break
            shown = lines(screen)
            now_row = next(n for n, line in enumerate(shown) if line.startswith("› "))
            term.keys("Down")
            term.wait(lambda s, at=now_row, was=shown[now_row]: lines(s)[at] != was)
        else:
            self.fail("the highlight never reached Subscriptions")
        term.keys("Enter")
        rows = settled(term, lambda s: title(s) == PAGE and "+ add a subscription" in s)
        self.assertEqual(lines(term.screen(copied=True)), lines(term.screen()))
        page = "\n".join(plain(row).rstrip() for row in rows)
        shown = body(page)

        self.assertEqual(len(shown), 11, shown)
        # wide company: heading cut to one row ending in …, first login directly under it
        self.assertEqual(shown[0], WIDE_CUT, shown)
        self.assertTrue(shown[0].endswith("…") and len(shown[0]) <= WIDTH)
        self.assertIn("1", look(rows, WIDE_CUT))
        self.assertTrue(shown[1].startswith("› Nuage Pro…  ") and "80% left" in shown[1], shown)
        self.assertEqual(shown[2], "    − remove", shown)

        # wide company with its own double space: spacing kept when cut, login directly under it
        self.assertEqual(shown[3], SPACED_CUT, shown)
        self.assertTrue(shown[3].endswith("…") and len(shown[3]) <= WIDTH)
        self.assertIn("1", look(rows, SPACED_CUT))
        self.assertTrue(shown[4].startswith("  Boreal Clou…  ") and "80% left" in shown[4], shown)

        # exact page width and shorter companies: headings as configured, logins directly under them
        self.assertEqual(shown[5], EXACT, shown)
        self.assertIn("1", look(rows, EXACT))
        self.assertTrue(shown[6].startswith("  Harbor Clou…  ") and "80% left" in shown[6], shown)

        self.assertEqual(shown[7], SHORT, shown)
        self.assertIn("1", look(rows, SHORT))
        self.assertTrue(shown[8].startswith("  Acme Cloud  ") and "80% left" in shown[8], shown)
        self.assertEqual(shown[9:], ["", "  + add a subscription"], shown)

        # moving down redraws cleanly with every heading still on one row
        term.keys("Down")
        moved = settled(term, lambda s: any(line.startswith("› Boreal Clou…") for line in lines(s)))
        self.assertEqual(lines(term.screen(copied=True)), lines(term.screen()))
        after = body("\n".join(plain(row).rstrip() for row in moved))
        self.assertEqual(len(after), 11, after)
        self.assertEqual(after[0], WIDE_CUT, after)
        self.assertTrue(after[1].startswith("  Nuage Pro…  ") and "80% left" in after[1], after)
        self.assertEqual(after[2], SPACED_CUT, after)
        self.assertTrue(after[3].startswith("› Boreal Clou…  ") and "80% left" in after[3], after)
        self.assertEqual(after[4], "    − remove", after)


if __name__ == "__main__":
    unittest.main(verbosity=2)

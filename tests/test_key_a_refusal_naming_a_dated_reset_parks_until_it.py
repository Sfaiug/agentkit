"""A seat's refusal naming a dated reset parks its login until the meter that resets then.

Claude Code refuses a turn with `You've hit your weekly limit · resets Dec 12, 1pm
(Europe/Berlin)`.  When the shared week was last read with room (60%), no meter shows the
refusal, so without matching the named reset to a meter the login would only be parked for
`DRY_FOR` (one hour).  Matching the named month, day, hour and minute in that zone against a
future meter's `resets_at` rounded to the nearest minute parks the login until that meter's own
`resets_at`, and falls back to `DRY_FOR` when no meter resets then.

Black-box: the program `AK_BIN` names runs one `ak watch` tick over a Claude seat
(tests/fixtures/akseat.py) in a temporary HOME on one login whose injected reading holds the
shared week at 60%, and whose conversation ends on Claude Code's synthetic refusal entry; no
real login or meter is reached.
"""

from datetime import datetime
import json
from pathlib import Path
import sys
import time
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

OPUS = "claude-opus-5-5"
FINE = {"mem_total_mb": 16000, "cpus": 8, "load": 0.1, "free_mb": 12000}
DRY_FOR = 3600     # usage.DRY_FOR
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
try:
    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:  # missing or corrupt tzdata can raise ZoneInfoNotFoundError, struct.error, etc.
    BERLIN = None


def refusal_words(when):
    """Claude Code's weekly refusal line for `when` read in Europe/Berlin (`Dec 12, 1pm`)."""
    at = datetime.fromtimestamp(when, BERLIN)
    hour = at.hour % 12 or 12
    half = "pm" if at.hour >= 12 else "am"
    minute = f":{at.minute:02d}" if at.minute else ""
    return (f"You've hit your weekly limit · resets "
            f"{MONTHS[at.month - 1]} {at.day}, {hour}{minute}{half} (Europe/Berlin)")


def two_days_hour():
    """A whole hour two days ahead of now, as an epoch."""
    return float((int(time.time()) // 3600 + 49) * 3600)


def refused(case, resets_at, named_at):
    """`(pick_order, provider)` from `ak usage --json` after one watcher tick over a Claude seat
    whose shared week is at 60% resetting at `resets_at` and whose conversation ends on a
    refusal naming `named_at` in Europe/Berlin."""
    with Home() as home:
        akconfig.write(home, {OPUS: "claude"})
        fake = fakeadapter.install(home, claude="pass")["claude"]
        now = time.time()
        home.write(".agentkit/state/gc.json", {"started_at": now})
        reading = {"provider": "anthropic", "resets": 0, "probed_at": now, "meters": [
            {"name": "weekly_all", "used": 60, "window_secs": 604800, "resets_at": resets_at}]}
        fake.answer("usage", json.dumps(reading))
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": reading}})
        seat = Seat(home, "acme", model=OPUS)
        said = [
            {"type": "user", "message": {"role": "user", "content": "go"}},
            {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
             "message": {"role": "assistant", "model": "<synthetic>",
                         "content": [{"type": "text", "text": refusal_words(named_at)}]}},
        ]
        path = conversation(home, seat)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(entry) + "\n" for entry in said))
        tick = home.tick(env={"AK_HOST_READINGS": json.dumps(FINE)})
        case.assertEqual(tick.code, 0, tick.out + tick.err)
        read = home.ak("usage", "--json")
        case.assertEqual(read.code, 0, read.out + read.err)
        blob = json.loads(read.out)
        return blob["pick_order"], blob["providers"]["anthropic"]


@unittest.skipUnless(REAL_TMUX and boxable() and BERLIN is not None,
                     "no tmux, no bwrap able to box a tick here, or no Europe/Berlin tzdata")
class RefusalNamingADatedResetParksUntilIt(unittest.TestCase):
    def test_whole_hour_two_days_ahead_parks_until_that_moment(self):
        hour = two_days_hour()
        order, prov = refused(self, hour, hour)
        self.assertEqual(order, [])
        self.assertTrue(prov["exhausted"])
        self.assertEqual(prov["exhausted_until"], hour)

    def test_one_second_before_the_hour_parks_until_the_week_s_own_reset(self):
        hour = two_days_hour()
        order, prov = refused(self, hour - 1, hour)
        self.assertEqual(order, [])
        self.assertTrue(prov["exhausted"])
        self.assertEqual(prov["exhausted_until"], hour - 1)

    def test_a_day_later_than_any_meter_parks_no_longer_than_dry_for(self):
        hour = two_days_hour()
        order, prov = refused(self, hour, hour + 86400)
        self.assertEqual(order, [])
        self.assertTrue(prov["exhausted"])
        parked_for = prov["exhausted_until"] - prov["exhausted_at"]
        self.assertGreater(parked_for, 0)
        self.assertLessEqual(parked_for, DRY_FOR)
        self.assertLess(prov["exhausted_until"], hour)


if __name__ == "__main__":
    unittest.main()

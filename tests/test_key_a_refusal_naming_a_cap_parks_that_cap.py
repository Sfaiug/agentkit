"""A seat's refusal whose words name a cap's scope parks that cap alone.

After an in-place move whose `/model` line its harness has not yet taken, a Claude seat recorded
on Opus can still run on Fable.  When Fable's own cap refuses that turn ("You've hit your Fable
limit · resets …"), ak books the refusal on the meters carrying that scope rather than on Opus's
shared week, leaving Opus pickable on that login while parking Fable; a refusal naming no cap
scope ("You've hit your weekly limit · resets …") still parks the whole login.  When Fable's cap
is full, that cap shows the refusal and a fresh window on it frees Fable.

Black-box: the program `AK_BIN` names runs one `ak watch` tick over a Claude seat recorded on the
Opus entry (tests/fixtures/akseat.py) in a temporary HOME on one login whose injected reading
holds the shared week at 60% and a weekly cap scoped to Fable, two workers naming no `meter`, and
a conversation ending on Claude Code's synthetic refusal entry; no real login or meter is reached.
"""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

OPUS, FABLE = "claude-opus-5-5", "claude-fable-5-2"
FINE = {"mem_total_mb": 16000, "cpus": 8, "load": 0.1, "free_mb": 12000}
FABLE_LIMIT = "You've hit your Fable limit · resets Dec 3, 7pm (Europe/Berlin)"
WEEKLY_LIMIT = "You've hit your weekly limit · resets Dec 10, 7pm (Europe/Berlin)"


def refused(case, words, *, fable=90, then=None):
    """`(pick_order, exhausted)` from `ak usage --json` after one watcher tick over a Claude seat
    recorded on `OPUS` whose conversation ends on `words`, with the shared week at 60% and
    Fable's cap at `fable`%; when `then` is given, also after `then` updates the reading."""
    with Home() as home:
        akconfig.write(home, {OPUS: "claude", FABLE: "claude"})
        assert not any("meter" in entry for entry in akconfig.read(home)["models"].values())
        fake = fakeadapter.install(home, claude="pass")["claude"]
        now = time.time()
        home.write(".agentkit/state/gc.json", {"started_at": now})
        week = {"used": 60, "window_secs": 604800, "resets_at": now + 3 * 86400}
        reading = {"provider": "anthropic", "resets": 0, "probed_at": now, "meters": [
            {"name": "weekly_all", **week},
            {"name": "weekly_scoped", **week, "used": fable, "scope": "Fable"}]}
        fake.answer("usage", json.dumps(reading))
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": reading}})
        seat = Seat(home, "acme", model=OPUS)
        said = [
            {"type": "user", "message": {"role": "user", "content": "go"}},
            {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
             "message": {"role": "assistant", "model": "<synthetic>",
                         "content": [{"type": "text", "text": words}]}},
        ]
        path = conversation(home, seat)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(entry) + "\n" for entry in said))
        tick = home.tick(env={"AK_HOST_READINGS": json.dumps(FINE)})
        case.assertEqual(tick.code, 0, tick.out + tick.err)
        read = home.ak("usage", "--json")
        case.assertEqual(read.code, 0, read.out + read.err)
        blob = json.loads(read.out)
        first = blob["pick_order"], blob["providers"]["anthropic"]["exhausted"]
        if not then:
            return first
        cache = json.loads((home.path / ".agentkit/state/usage.json").read_text())
        then(cache["providers"]["anthropic"], time.time())
        fake.answer("usage", json.dumps({**reading,
                                         "meters": cache["providers"]["anthropic"]["meters"]}))
        home.write(".agentkit/state/usage.json", cache)
        again = home.ak("usage", "--json")
        case.assertEqual(again.code, 0, again.out + again.err)
        blob = json.loads(again.out)
        return first, (sorted(blob["pick_order"]), blob["providers"]["anthropic"]["exhausted"])


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class RefusalNamingACapParksThatCap(unittest.TestCase):
    def test_fable_limit_at_90_parks_fable_and_leaves_opus_pickable(self):
        self.assertEqual(refused(self, FABLE_LIMIT, fable=90), ([OPUS], False))

    def test_weekly_limit_at_90_parks_both(self):
        self.assertEqual(refused(self, WEEKLY_LIMIT, fable=90), ([], True))

    def test_full_fable_cap_parks_fable_leaves_opus_and_shows_on_fable_s_cap(self):
        def fresh_fable(record, now):
            record["meters"][1]["used"] = 10
            record["meters"][1]["resets_at"] = now + 7 * 86400

        first, after = refused(self, FABLE_LIMIT, fable=100, then=fresh_fable)
        self.assertEqual(first[0], [OPUS])
        self.assertEqual(after, (sorted([OPUS, FABLE]), False))


if __name__ == "__main__":
    unittest.main()

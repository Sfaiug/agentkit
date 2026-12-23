"""A cap its provider names for one model gates that model alone.

The owner (11 Nov 2026) saw a Claude login shown empty while its own page read `This week 82%
used` and `Fable 100% used`: Fable's full cap stopped Opus too.  Anthropic's usage endpoint says
whose cap a limit is, `adapters/claude.sh usage` keeps that name as the meter's `scope`, and
the pick reads it: a scoped meter gates only a model whose id or name holds each of its words,
with no model in config.toml claiming the meter.  A meter naming no scope gates every model.
What a cap has left keeps none of the shared week from another model: from 27 Nov to 23 Dec 2026
ak held that part back, and runs marked Opus stood still beside logins with 18 to 38% left.

Black-box: the program `AK_BIN` names runs `ak usage` from outside through
tests/fixtures/akbin.py, its Claude adapter over a fake `curl` answering the endpoint's shared
week and a second weekly limit as on 11 Nov 2026, both resetting in three days.
This test fails against `/bin/false`.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home

OPUS, FABLE = "claude-opus-5-5", "claude-fable-5-2"
FABLE_ONLY = {"model": {"id": None, "display_name": "Fable"}, "surface": None}
SCHEMA = ("CREATE TABLE meter_readings (provider TEXT, account TEXT, meter TEXT, used REAL, "
          "resets_at REAL, window_secs REAL, at REAL, source TEXT, plan TEXT, scope TEXT, "
          "PRIMARY KEY (provider, account, meter, at))")


def _home(case, week, cap, scope=FABLE_ONLY, kept=()):
    """A fresh home over one Claude login whose shared week reads `week`% used beside a second
    weekly limit at `cap`% in `scope`, two workers naming no `meter`; `kept` is what ak read of
    the two before, (hours ago, week, cap) each."""
    made = Home()
    case.addCleanup(made.close)
    akconfig.write(made, {OPUS: "claude", FABLE: "claude"})
    assert not any("meter" in entry for entry in akconfig.read(made)["models"].values())
    now = time.time()
    resets = time.strftime("%Y-%m-%dT%H:%M:%S.667575+00:00", time.gmtime(now + 3 * 86400))
    limits = [{"kind": "weekly_all", "group": "weekly", "percent": week, "severity": "warning",
               "resets_at": resets, "scope": None, "is_active": False},
              {"kind": "weekly_scoped", "group": "weekly", "percent": cap, "severity": "critical",
               "resets_at": resets, "scope": scope, "is_active": True}]
    made.write(".agentkit/secrets/claude_oauth_token", "tok-acme")
    answer = made.write("answer.json", {"limits": limits})
    made.write(".agentkit/state/logins.json", {"anthropic": {"default": {"plan": "Max"}}})
    with closing(sqlite3.connect(made.path / ".agentkit/history.db")) as db, db:
        db.execute(SCHEMA)
        db.executemany("INSERT INTO meter_readings VALUES ('anthropic', 'default', ?, ?, ?, 604800, "
                       "?, 'probe', 'Max', ?)", [
            (name, used, now + 3 * 86400, now - hours * 3600, named)
            for hours, *read in kept
            for name, used, named in zip(("weekly_all", "weekly_scoped"), read, (None, "Fable"))])
    made.fake("curl", f"#!/bin/sh\ncat '{answer}'\nprintf '\\n200'\n")
    made.fake("security", "#!/bin/sh\nexit 1\n")     # no Keychain login on any host
    return made


def pick_order(case, week, cap, scope=FABLE_ONLY, kept=()):
    """`ak usage --json`'s pick order for `_home`."""
    done = _home(case, week, cap, scope, kept).ak("usage", "--json")
    case.assertEqual(done.code, 0, done.out + done.err)
    return sorted(json.loads(done.out)["pick_order"])


class NamedCap(unittest.TestCase):
    def test_a_full_fable_cap_leaves_opus_the_shared_week(self):
        self.assertEqual(pick_order(self, 82, 100), [OPUS])

    def test_a_full_shared_week_stops_both(self):
        self.assertEqual(pick_order(self, 100, 10), [])

    def test_room_in_both_picks_both(self):
        self.assertEqual(pick_order(self, 40, 10), sorted([OPUS, FABLE]))

    def test_a_cap_with_room_keeps_none_of_the_shared_week_from_opus(self):
        # Fable's cap took 4 of the week for 11 of its own: it could still use far more than 1%
        made = _home(self, 99, 0, kept=((30, 0, 0), (20, 4, 11)))
        done = made.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        data = json.loads(done.out)
        self.assertEqual(sorted(data["pick_order"]), sorted([OPUS, FABLE]))
        self.assertFalse(any("held" in m for m in data["providers"]["anthropic"]["meters"]))
        shown = made.ak("usage")
        self.assertEqual(shown.code, 0, shown.out + shown.err)
        self.assertNotIn("kept for", shown.out)
        # A state/usage.json written by an older ak may still carry `held`: read as ignored.
        path = made.path / ".agentkit/state/usage.json"
        cached = json.loads(path.read_text())
        for meter in cached["providers"]["anthropic"]["meters"]:
            if meter.get("scope"):
                meter["used"], meter["held"] = 20, 40
            else:
                meter["used"] = 60
        path.write_text(json.dumps(cached))
        legacy = made.ak("usage", "--json")
        self.assertEqual(legacy.code, 0, legacy.out + legacy.err)
        self.assertEqual(sorted(json.loads(legacy.out)["pick_order"]), sorted([OPUS, FABLE]))
        shown = made.ak("usage")
        self.assertEqual(shown.code, 0, shown.out + shown.err)
        self.assertIn("40%", shown.out)
        self.assertNotIn("kept for", shown.out)

    def test_a_full_cap_naming_no_scope_stops_both(self):
        self.assertEqual(pick_order(self, 82, 100, scope=None), [])


if __name__ == "__main__":
    unittest.main()

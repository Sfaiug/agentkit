"""A spent 5-hour window never hides the week.

A Muse refusal -- a refused turn's quota record, or the probe's own 429 -- names only the
window it hit.  The week the last reading held still stands beside it, so the usage row keeps
its bar and says when the 5-hour window opens again, and `ak usage` reads the same week.

Fake adapters in a temporary HOME: the `usage` verb answers out of a file this test writes,
so nothing here reaches a real usage endpoint or a real credential.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, terminal, usage

NOW = 1000000.0
WEEK = 604800
FIVE = 18000

CONFIG = """
[tiers]
A = ["acme"]
B = ["acme"]

[models.acme]
harness = "muse"
model = "m-acme"
effort = "high"
provider = "meta"

[providers.meta]
mode = "subscription"
"""

ADAPTER = """#!/usr/bin/env bash
case "${1:-}" in
usage) cat "$FAKE/usage.json" ;;
*) exit 2 ;;
esac
"""


class RefusalKeepsWeek(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-refusal-week-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = self.root / "fake"
        self.fake.mkdir()
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, self.root / name.lower()))
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "NO_COLOR": "1", "FAKE": str(self.fake),
            config.ADAPTER_DIR_ENV: str(self.fake)}))
        config.ensure_dirs()
        (config.HOME / config.CONFIG_NAME).write_text(CONFIG)
        script = self.fake / "muse.sh"
        script.write_text(ADAPTER)
        script.chmod(0o755)
        (self.fake / "muse.toml").write_text("[usage]\n")
        self.now = [NOW]
        stack.enter_context(patch.object(usage.time, "time", side_effect=lambda: self.now[0]))
        self.cfg = config.load()
        # the last whole reading: the 5-hour window nearly spent, 36% of the week left
        self.five_ends = NOW + 2 * 3600
        self.week_ends = NOW + 4 * 86400
        self.answer([{"name": "window", "used": 99, "resets_at": self.five_ends,
                      "window_secs": FIVE},
                     {"name": "weekly", "used": 64, "resets_at": self.week_ends,
                      "window_secs": WEEK}])
        usage.collect(self.cfg)
        # the refusal comes an hour on: it measures its own window and not the week
        self.now[0] += 3600

    def answer(self, meters, error=None):
        (self.fake / "usage.json").write_text(
            json.dumps({"provider": "meta", "meters": meters, "error": error}))

    def spent(self, name):
        return [{"name": name, "used": 100, "resets_at": self.five_ends, "window_secs": FIVE}]

    def record_quota(self, end):
        quota = [{**self.spent("quota")[0], "resets_at": end}]
        record = config.STATE / "usage-meta.json"
        record.write_text(json.dumps({"meters": quota}))
        os.utime(record, (self.now[0], self.now[0]))
        self.answer(quota)

    def row(self):
        """Muse's share as its cell on the grid says it, then the rest as the line under it does."""
        cells = menu.usage_cells(self.cfg)
        number = next(n for n, (_, label, _, _) in enumerate(cells, 1)
                      if terminal.plain(label) == "Muse")
        rest = terminal.plain(menu.usage_detail(self.cfg, number, 120), True).split("  ", 1)[1]
        return f"{cells[number - 1][3]} · {rest}"

    def assert_week_kept(self):
        five = usage.reset_when({"resets_at": self.five_ends}, self.now[0]).split()[-1]
        self.assertEqual(self.row(),
                         f"—  no weekly meter · no weekly meter · 5h spent until {five}")
        prov = usage.collect(self.cfg)["meta"]
        self.assertTrue(prov["exhausted"])
        self.assertEqual({m["name"]: m["used"] for m in prov["meters"]}["weekly"], 64)

    def test_a_refused_turn_s_quota_record_keeps_the_week(self):
        # a turn was refused: its plugin wrote the quota record, and the adapter answers it alone
        self.record_quota(self.five_ends)
        usage.collect(self.cfg, refresh=True)
        self.assert_week_kept()

    def sign_in(self, meters, error=None):
        self.now[0] += 1
        self.answer(meters, error)
        return usage.signed_in(self.cfg, "meta", "default", self.now[0])

    def pick(self):
        return usage.pick_order(self.cfg, usage.held(self.cfg), ["acme"], quiet=True)

    def test_a_quota_refusal_ends_when_the_new_login_has_room_on_that_meter(self):
        # A week near its end can have just as little time left as a session.
        window = {"name": "window", "used": 10, "resets_at": self.five_ends, "window_secs": FIVE}
        week = {"name": "weekly", "used": 10, "resets_at": self.week_ends, "window_secs": WEEK}
        for hit, other in ((week, window), ({**week, "resets_at": self.five_ends}, window),
                           (window, week)):
            with self.subTest(hit=hit):
                self.now[0] += usage.CACHE_TTL + 1
                self.answer([{**hit, "name": "quota", "used": 100}])
                usage.mark_exhausted(self.cfg, "meta", until=hit["resets_at"], model="acme")
                reading = self.sign_in([other])
                self.assertEqual(reading.get("exhausted_until"), hit["resets_at"])

                self.now[0] += usage.PROBE_EVERY + 1
                self.answer([hit, other])
                usage._probe_gently(self.cfg, "meta")
                self.assertNotIn("exhausted_until", usage._cached_provider("meta"))
                self.assertEqual(self.pick(), ["acme"])

    def test_a_weekly_reset_inside_five_hours_identifies_the_refused_meter(self):
        end = self.now[0] + 1800
        week = {"name": "weekly", "used": 98, "resets_at": end, "window_secs": WEEK}
        window = {**self.spent("window")[0], "used": 25}
        self.answer([window, week])
        usage.collect(self.cfg)
        # muse.sh sees only the reset and reports five hours for either limit this close.
        self.record_quota(end)
        self.now[0] += usage.CACHE_TTL + 1
        usage.mark_exhausted(self.cfg, "meta", until=end, model="acme")
        self.assertEqual({m["name"] for m in usage.held(self.cfg)["meta"]["meters"]},
                         {"quota", "window"})
        reading = self.sign_in([window])
        self.assertEqual(reading.get("exhausted_until"), end)
        self.now[0] += usage.PROBE_EVERY + 1
        self.answer([{**week, "used": 10}])
        usage._probe_gently(self.cfg, "meta")
        self.assertEqual(self.pick(), ["acme"])

    def test_reading_the_same_refusal_twice_keeps_the_week_even_at_a_shared_reset(self):
        week = {"name": "weekly", "used": 64, "resets_at": self.five_ends, "window_secs": WEEK}
        self.answer([{**self.spent("window")[0], "used": 99}, week])
        usage.collect(self.cfg)
        self.now[0] += usage.CACHE_TTL + 1
        self.record_quota(self.five_ends)
        usage.mark_exhausted(self.cfg, "meta", until=self.five_ends, model="acme")
        self.assert_week_kept()
        self.sign_in([week])
        self.assertEqual(self.pick(), [])

    def test_an_old_quota_mark_knows_the_week_by_its_reset_unless_shared(self):
        end = self.now[0] + 1800
        week = {"name": "weekly", "used": 98, "resets_at": end, "window_secs": WEEK}
        cache = config.STATE / "usage.json"
        original = cache.read_text()
        for mark, name, session_end, picked in (
                ("quota", "window", self.five_ends, ["acme"]), ("quota", "window", end, []),
                ("quota", "quota", end, []), ("window", "quota", end, [])):
            with self.subTest(mark=mark, name=name, session_end=session_end):
                blob = json.loads(original)
                blob["providers"]["meta"].update(
                    meters=[{**self.spent(name)[0], "used": 100 if name == "quota" else 25,
                             "resets_at": session_end}, week],
                    exhausted_by=[mark, None], exhausted_until=end, exhausted_at=self.now[0],
                    exhausted_ends={mark: end, "weekly": end},
                    exhausted_used={mark: 100, "weekly": 98})
                cache.write_text(json.dumps(blob))
                self.sign_in([{**week, "used": 10}])
                self.assertEqual(self.pick(), picked)

    def test_an_old_probe_refusal_can_outlast_a_session_without_a_saved_length(self):
        end = self.now[0] + 400000
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        blob["providers"]["meta"].update(
            exhausted_by=["window", None], exhausted_until=end, exhausted_at=self.now[0],
            exhausted_ends={"window": end}, exhausted_used={"window": 100})
        cache.write_text(json.dumps(blob))
        self.sign_in([{"name": "weekly", "used": 10, "resets_at": end, "window_secs": WEEK}])
        self.assertEqual(self.pick(), ["acme"])

    def test_a_weekly_probe_refusal_and_the_session_it_keeps_are_both_named_window(self):
        end = self.now[0] + FIVE + 60
        self.answer([{"name": "window", "used": 100, "resets_at": end, "window_secs": WEEK}])
        usage.collect(self.cfg)
        # By the time the refusal is booked, the time left fits either meter.
        self.now[0] += 120
        usage.mark_exhausted(self.cfg, "meta", until=end, model="acme")
        self.sign_in([{"name": "weekly", "used": 10, "resets_at": end, "window_secs": WEEK}])
        self.assertEqual(self.pick(), ["acme"])

    def test_a_weekly_probe_refusal_before_and_inside_the_last_five_hours(self):
        for left, length, turn in ((FIVE + 60, WEEK, False), (FIVE + 60, WEEK, True),
                                   (1800, FIVE, False), (1800, FIVE, True)):
            with self.subTest(left=left, turn=turn):
                self.now[0] += usage.CACHE_TTL + 1
                end = self.now[0] + usage.CACHE_TTL + 1 + left
                week = {"name": "weekly", "used": 98, "resets_at": end, "window_secs": WEEK}
                self.answer([week])
                usage.collect(self.cfg)
                self.now[0] += usage.CACHE_TTL + 1
                self.answer([{"name": "window", "used": 100, "resets_at": end, "window_secs": length}])
                usage.collect(self.cfg)
                self.now[0] += 120
                if turn:
                    self.record_quota(end)
                usage.mark_exhausted(self.cfg, "meta", until=end, model="acme")
                self.sign_in([{**week, "used": 10}])
                self.assertEqual(self.pick(), ["acme"])

    def test_a_weekly_probe_does_not_redate_the_session_it_kept(self):
        end = self.now[0] + 1800
        week = {"name": "weekly", "used": 98, "resets_at": end, "window_secs": WEEK}
        self.answer([{**self.spent("window")[0], "used": 25}, week])
        usage.collect(self.cfg)
        self.now[0] += 1
        self.record_quota(self.five_ends)
        usage.mark_exhausted(self.cfg, "meta", until=self.five_ends, model="acme")
        # A probe calls the refused week "window", the same name as the session it keeps.
        self.sign_in([{**self.spent("window")[0], "resets_at": end}])
        self.sign_in([{**week, "used": 10}])
        self.assertEqual(self.pick(), [])

    def test_failed_probe_cannot_lift_a_quota_refusal_with_a_cached_later_reset(self):
        usage.collect(self.cfg)
        end = self.now[0] + 1800
        self.record_quota(end)
        self.now[0] += 1
        usage.mark_exhausted(self.cfg, "meta", until=end, model="acme")
        reading = self.sign_in([], "unknown: HTTP 503")
        self.assertEqual(reading.get("exhausted_until"), end)

    def test_the_probe_s_own_429_keeps_the_week(self):
        # no turn was refused; the probe itself was, and the 429 named only the window it hit
        self.answer(self.spent("window"))
        usage.collect(self.cfg, refresh=True)
        self.assert_week_kept()

    def test_a_reading_with_room_is_whole_again(self):
        self.answer(self.spent("window"))
        usage.collect(self.cfg, refresh=True)
        # the window opened again: the reading that says so replaces the refusal's
        self.now[0] = self.five_ends + usage.PROBE_EVERY
        self.answer([{"name": "window", "used": 5, "resets_at": self.five_ends + FIVE,
                      "window_secs": FIVE},
                     {"name": "weekly", "used": 70, "resets_at": self.week_ends,
                      "window_secs": WEEK}])
        usage.collect(self.cfg, refresh=True)
        self.assertRegex(self.row(), r"30% left · resets .* · 5h 95% left$")


if __name__ == "__main__":
    unittest.main()

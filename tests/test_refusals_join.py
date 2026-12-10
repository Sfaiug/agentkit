"""Each refusal on a login parks the models it can have been meant for until it ends itself.

Turns already running refuse one after another.  A refused Opus turn parks every model of the
login, and a Fable turn refused after it frees none of them; a refusal marked without a model
parks every model, whatever was marked before.  Each refusal ends at its own deadline or at a
fresh window on the meter that showed it, and neither ends another: Fable's refusals alone, or
Fable's and Nova's, leave Opus to its own meters, however often a reading holds Fable's cap.
A refusal recorded before marks named a meter's scope parks every model its names can mean.
Caps of one name and two scopes are two meters: a refusal of Fable's ends on Fable's alone, a
turn's ask of Opus's is none of Fable's while its ask of Fable's is, a probe's ask of Opus's
outlives a turn reading Fable's, and a turn reading Fable's leaves Opus's as it was, as it does
a cap whose name is Fable's name and scope.  A refusal recorded before marks named the cap that
showed it by scope ends on its name's fresh window where one cap of the reading has that name,
and beside two at its deadline alone, whatever `exhausted_meters` names.
A reset the owner spends lifts a refusal made before it, however late that is written, a probe's
reading written in between included; one made after the reset stays.  A reset of one cap
(`Fable`) lifts only a refusal that can have come from that cap, whatever it reads back: one
naming that cap by name alone is lifted, one naming only the week stays, and a reset of the
login spent before it still lifts every refusal made before that.

Fake meters in a temporary HOME: nothing here reaches a real usage endpoint or a real
credential.
"""

from contextlib import ExitStack
from datetime import datetime, timezone
from itertools import product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, turns, usage

NOW = 1_800_000_000.0
WEEK = 604800

CONFIG = """
[models.opus]
harness = "fake"
model = "acme-opus-5-5"
effort = "high"
provider = "acme"

[models.fable]
harness = "fake"
model = "acme-fable-5-2"
effort = "high"
provider = "acme"

[models.nova]
harness = "fake"
model = "acme-nova-1"
effort = "high"
provider = "acme"

[providers.acme]
mode = "subscription"
"""


def week(name, used, **keys):
    return {"name": name, "used": used, "window_secs": WEEK, "resets_at": NOW + 3 * 86400, **keys}


BACK = [week("weekly_all", 5), week("weekly_scoped", 5, scope="Fable"),
        week("weekly_nova", 5, scope="Nova")]     # the week a reset hands back


class RefusalsJoin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-refusals-join-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, root / name.lower()))
        stack.enter_context(patch.dict(os.environ, {"HOME": str(root)}))
        config.ensure_dirs()
        (config.HOME / config.CONFIG_NAME).write_text(CONFIG)
        self.now = NOW
        stack.enter_context(patch.object(usage.time, "time", side_effect=lambda: self.now))
        stack.enter_context(patch.object(usage, "_probe_gently",
                                         side_effect=AssertionError("the cache is fresh")))
        self.cfg = config.load()
        self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                  week("weekly_nova", 10, scope="Nova"))

    def read(self, *meters):
        (config.STATE / "usage.json").write_text(json.dumps({
            "fetched_at": self.now, "providers": {"acme": {"resets": 0, "meters": list(meters)}}}))

    def reads(self, *meters):
        """The login's reading holding `meters` alone from now on, its marks as they stand."""
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        blob["providers"]["acme"]["meters"] = list(meters)
        cache.write_text(json.dumps(blob))

    def refused(self, *models, until=NOW + 7200):
        for model in models:
            usage.mark_exhausted(self.cfg, "acme", until, model=model)

    def refused_while(self, model, *meanwhile, meters=None):
        """`model` refused a second on, its refusal written once each of `meanwhile` has run,
        naming `meters` where given, as one made before marks named scopes does."""
        real = usage._patch

        def stalled(provider, prov, account=None, **kw):
            if kw.get("mark"):
                for step in meanwhile:
                    step()
                if meters is not None:
                    kw["mark"]["exhausted_meters"] = meters
            return real(provider, prov, account, **kw)

        self.now += 1
        with patch.object(usage, "_patch", side_effect=stalled):
            usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model=model)

    def spends_a_reset(self, kind=None, back=BACK):
        """The owner spends the login's one reset of `kind` a second on, and it reads `back`."""
        self.now += 1
        adapters = config.HOME / "adapters"
        adapters.mkdir(exist_ok=True)
        (adapters / "fake.toml").write_text("[usage]\nreset = true\n")
        reading = json.loads((config.STATE / "usage.json").read_text())["providers"]["acme"]
        with patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}), \
                patch.object(usage, "_probe_gently", return_value={
                    **reading, "harness": "fake", "resets": 1}), \
                patch.object(usage, "_adapter_json", return_value={
                    "code": "reset", "available": 0, "meters": back}):
            self.assertEqual(usage.replenish(self.cfg, "acme", kind=kind), (True, 0.0))

    def probed(self):
        """A probe's reading of the week the reset handed back, written a second on."""
        self.now += 1
        usage._patch("acme", {"resets": 0, "meters": BACK})

    def parked(self):
        """(the models parked, whether the login reads exhausted)."""
        providers = usage.collect(self.cfg)
        return (sorted(name for name in self.cfg["models"]
                       if usage.model_exhausted(self.cfg, name, providers)[0]),
                providers["acme"]["exhausted"])

    def test_a_fable_refusal_after_an_opus_one_frees_no_model(self):
        self.refused("opus", "fable")
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_a_refusal_marked_without_a_model_parks_every_model(self):
        self.refused("fable", None)
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_fable_refusals_alone_leave_the_others_their_own_meters(self):
        self.refused("fable", "fable")
        self.assertEqual(self.parked(), (["fable"], False))

    def test_refusals_of_two_private_caps_leave_opus_its_own_meters(self):
        self.refused("fable", "nova")
        self.assertEqual(self.parked(), (["fable", "nova"], False))

    def test_each_refusal_ends_at_its_own_deadline(self):
        self.refused("opus", until=NOW + 60)
        self.refused("fable")
        self.now = NOW + 120
        self.assertEqual(self.parked(), (["fable"], False))
        self.refused("opus")
        self.refused("fable", until=NOW + 180)
        self.now = NOW + 240
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_a_fresh_window_on_one_cap_ends_only_the_refusal_it_showed(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 100, scope="Fable"))
        self.refused("opus", "fable")
        self.now += 1
        usage.record_turn_meters(self.cfg, "acme", [
            week("weekly_scoped", 10, scope="Fable", resets_at=NOW + WEEK)], now=self.now)
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_a_refusal_naming_a_meter_gone_since_parks_every_model_beside_a_later_one(self):
        self.refused("fable")
        self.reads(week("weekly_scoped", 90, scope="Fable"))
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))
        self.refused("fable")
        self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_a_refusal_naming_meters_by_name_alone_parks_what_those_names_say(self):
        self.refused("fable")
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        mark = blob["providers"]["acme"]
        mark["exhausted_meters"] = [name for name, _scope in mark["exhausted_meters"]]
        cache.write_text(json.dumps(blob))
        self.assertEqual(self.parked(), (["fable"], False))
        self.reads(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                   week("weekly_scoped", 30, scope="Opus"))
        self.assertEqual(self.parked(), (["fable", "opus"], False))

    def test_a_refusal_of_a_cap_read_twice_parks_only_its_model(self):
        fable = week("weekly_scoped", 90, scope="Fable")
        self.reads(week("weekly_all", 60), fable, fable, week("weekly_scoped", 30, scope="Opus"))
        self.refused("fable")
        self.assertEqual(self.parked(), (["fable"], False))

    def fable_refused_beside_opus(self):
        """The login's record once Fable is refused at 100, Opus's cap of the same name at 30."""
        self.read(week("weekly_all", 60), week("weekly_scoped", 100, scope="Fable"),
                  week("weekly_scoped", 30, scope="Opus"))
        self.refused("fable")
        return json.loads((config.STATE / "usage.json").read_text())["providers"]["acme"]

    def test_a_new_window_on_another_scope_keeps_the_refusal(self):
        prov = self.fable_refused_beside_opus()
        mark = usage._marks(prov)[0]
        prov["meters"][2]["resets_at"] += 86400
        self.assertEqual(usage._in_force(prov, [mark], NOW), [mark])

    def test_an_asked_fall_of_the_refused_cap_ends_it_beside_another_scope(self):
        prov = self.fable_refused_beside_opus()
        mark = usage._marks(prov)[0]
        prov["meters"][1]["used"] = 90
        prov["probed_meters"] = {"weekly_scoped": NOW + 1}
        self.assertEqual(usage._in_force(prov, [mark], NOW + 1), [])

    def test_a_turn_reading_one_scope_keeps_the_other(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                  week("weekly_scoped", 30, scope="Opus"))
        self.now += 1
        usage.record_turn_meters(self.cfg, "acme", [week("weekly_scoped", 95, scope="Fable")],
                                 now=self.now)
        meters = usage.collect(self.cfg)["acme"]["meters"]
        self.assertEqual(sorted((m["scope"], m["used"]) for m in meters
                                if m["name"] == "weekly_scoped"), [("Fable", 95), ("Opus", 30)])

    def test_a_turn_s_ask_is_of_the_caps_it_read_alone(self):
        self.fable_refused_beside_opus()
        for used, scope, asked, parked in ((90, "Fable", False, ["fable"]),
                                           (31, "Opus", True, ["fable"]),
                                           (90, "Fable", True, [])):
            self.now += 1
            usage.record_turn_meters(self.cfg, "acme", [week("weekly_scoped", used, scope=scope)],
                                     now=self.now, asked=asked)
            self.assertEqual(self.parked(), (parked, False))

    def test_a_probe_s_ask_of_opus_s_cap_outlives_a_turn_reading_fable_s(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                  week("weekly_scoped", 100, scope="Opus"))
        self.refused("opus")
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        blob["providers"]["acme"]["meters"][2]["used"] = 90
        blob["providers"]["acme"]["probed_meters"] = {"weekly_scoped": NOW + 1}
        cache.write_text(json.dumps(blob))
        self.now += 2
        usage.record_turn_meters(self.cfg, "acme", [week("weekly_scoped", 91, scope="Fable")],
                                 now=self.now)
        self.assertEqual(self.parked(), ([], False))

    def test_a_cap_named_as_fable_s_name_and_scope_is_a_cap_of_its_own(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 100, scope="Fable"),
                  week("weekly_scoped Fable", 30))
        self.refused("fable")
        self.now += 1
        usage.record_turn_meters(self.cfg, "acme", [week("weekly_scoped", 95, scope="Fable")],
                                 now=self.now, asked=True)
        self.assertEqual(self.parked(), ([], False))
        self.assertEqual([(m["name"], m.get("scope"), m["used"])
                          for m in usage.collect(self.cfg)["acme"]["meters"]],
                         [("weekly_all", None, 60), ("weekly_scoped", "Fable", 95),
                          ("weekly_scoped Fable", None, 30)])

    def test_a_mark_naming_its_cap_by_name_alone_ends_on_that_name_s_fresh_window(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 100, scope="Fable"))
        self.refused("fable")
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        mark = blob["providers"]["acme"]
        mark["exhausted_by"] = "weekly_scoped"
        mark["exhausted_meters"] = ["weekly_scoped"]
        mark["exhausted_used"] = {"weekly_all": 60, "weekly_scoped": 100}
        cache.write_text(json.dumps(blob))
        self.now += 1
        usage.record_turn_meters(self.cfg, "acme", [
            week("weekly_scoped", 10, scope="Fable", resets_at=NOW + WEEK)], now=self.now)
        self.assertEqual(self.parked(), ([], False))

    def inherited_fable_mark(self):
        """A mark in the format written before `exhausted_by` carried a scope: `exhausted_meters`
        names Fable's cap, while `exhausted_used` holds Opus's overwritten level."""
        prov = self.fable_refused_beside_opus()
        mark = usage._marks(prov)[0]
        mark["exhausted_by"] = "weekly_scoped"
        mark["exhausted_meters"] = [["weekly_scoped", "Fable"]]
        mark["exhausted_used"] = {"weekly_all": 60, "weekly_scoped": 30}
        mark["exhausted_ends"] = {"weekly_all": NOW + 3 * 86400,
                                  "weekly_scoped": NOW + 3 * 86400}
        return prov, mark

    def test_a_name_keyed_refusal_beside_two_caps_of_its_name_ends_at_its_deadline(self):
        reset, fall = {"used": 0, "resets_at": NOW + 4 * 86400}, {"used": 10}
        for recorded in ([["weekly_scoped", "Fable"]], ["weekly_scoped"]):
            for fable, opus in ((reset, {}), ({}, reset), (fall, {}), ({}, fall), (fall, fall)):
                prov, mark = self.inherited_fable_mark()
                mark["exhausted_meters"] = recorded
                prov["meters"][1].update(fable)
                prov["meters"][2].update(opus)
                prov["probed_meters"] = {"weekly_scoped": NOW + 1}
                self.assertEqual(usage._in_force(prov, [mark], NOW + 1), [mark])
                self.assertEqual(usage._in_force(prov, [mark], mark["exhausted_until"] + 1), [])

    def test_a_reset_lifts_a_refusal_made_before_it_written_after_a_probe(self):
        self.refused_while("fable", self.spends_a_reset, self.probed)
        self.assertEqual(self.parked(), ([], False))

    def test_a_refusal_made_after_a_reset_stays(self):
        self.spends_a_reset()
        self.refused_while("fable", self.probed)
        self.assertEqual(self.parked(), (["fable"], False))

    def fable_reset_after(self, model, meters, fable=90):
        """`model` refused naming `meters`, Fable's cap at `fable`, then a Fable reset spent,
        its refusal written before it and after it, the reset reading back every meter and
        none: the models parked each time."""
        parked = {}
        for after, back in product((False, True), (BACK, [])):
            self.now = NOW
            self.read(week("weekly_all", 60), week("weekly_scoped", fable, scope="Fable"),
                      week("weekly_nova", 10, scope="Nova"))
            spend = lambda: self.spends_a_reset("Fable", back)  # noqa: E731
            self.refused_while(model, *[spend] * after, meters=meters)
            if not after:
                spend()
            parked[after, bool(back)] = self.parked()[0]
        return parked

    def test_a_cap_s_reset_lifts_a_refusal_naming_that_cap_by_name_alone(self):
        for fable in (100, 90):
            parked = self.fable_reset_after("fable", ["weekly_scoped"], fable)
            self.assertFalse([how for how, models in parked.items() if "fable" in models],
                             (fable, parked))

    def test_a_cap_s_reset_keeps_a_refusal_of_the_week(self):
        parked = self.fable_reset_after("opus", ["weekly_all"])
        self.assertFalse([how for how, models in parked.items() if "opus" not in models], parked)

    def test_a_login_s_reset_lifts_a_refusal_made_before_it_however_late_a_cap_s_follows(self):
        for back in (BACK, []):
            self.now = NOW
            self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"))
            self.refused_while("opus", lambda: self.spends_a_reset("weekly", back),
                               lambda: self.spends_a_reset("Fable", back))
            self.assertNotIn("opus", self.parked()[0], back)

    def test_refusal_words_naming_one_scope_park_only_that_scope(self):
        for words in ("You've hit your Fable limit · resets Dec 3, 7pm",
                      "you've reached your fable   limit."):
            with self.subTest(words=words):
                self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                          week("weekly_nova", 10, scope="Nova"))
                usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model="opus", words=words)
                self.assertEqual(self.parked(), (["fable"], False))

    def test_refusal_words_naming_one_scope_without_a_model_park_only_that_scope(self):
        usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model=None,
                             words="You've hit your Fable limit · resets Dec 3, 7pm")
        self.assertEqual(self.parked(), (["fable"], False))

    def test_refusal_words_naming_no_single_scope_fall_back_to_model(self):
        for words in ("You've hit your weekly limit · resets Dec 10, 7pm",
                      "You've hit your Fable limit and your Nova limit",
                      "You've hit your unFable limit",
                      "You've hit your claude-fable limit",
                      "You've hit your Fable limits"):
            with self.subTest(words=words):
                self.read(week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                          week("weekly_nova", 10, scope="Nova"))
                usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model="opus", words=words)
                self.assertEqual(self.parked(), (["fable", "nova", "opus"], True))

    def test_refusal_words_naming_a_full_cap_show_on_that_cap(self):
        self.read(week("weekly_all", 60), week("weekly_scoped", 100, scope="Fable"))
        usage.mark_exhausted(self.cfg, "acme", model="opus",
                             words="You've hit your Fable limit · resets Dec 3, 7pm")
        prov = usage.collect(self.cfg)["acme"]
        self.assertEqual(prov["exhausted_by"], ["weekly_scoped", "Fable"])
        self.assertEqual(prov["exhausted_meters"], [["weekly_scoped", "Fable"]])
        self.assertEqual(self.parked()[0], ["fable"])
        self.now += 1
        usage.record_turn_meters(self.cfg, "acme", [
            week("weekly_scoped", 10, scope="Fable", resets_at=NOW + WEEK)], now=self.now)
        self.assertEqual(self.parked(), ([], False))

    def test_shorter_scope_inside_longer_scope_is_one_mention(self):
        self.cfg["models"]["team-fable"] = {
            **self.cfg["models"]["fable"], "model": "acme-team-fable-1"}
        config.save(self.cfg)
        meters = (week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable"),
                  week("weekly_team_fable", 90, scope="Team Fable"))
        self.read(*meters)
        usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model="opus",
                             words="You've hit your Team Fable limit.")
        self.assertEqual(usage.collect(self.cfg)["acme"]["exhausted_meters"],
                         [["weekly_team_fable", "Team Fable"]])
        self.assertEqual(self.parked(), (["team-fable"], False))
        # Mentioning both separately still counts as two scopes and falls back to model.
        self.read(*meters)
        usage.mark_exhausted(self.cfg, "acme", NOW + 7200, model="opus",
                             words="You've hit your Team Fable limit and your Fable limit.")
        self.assertEqual(usage.collect(self.cfg)["acme"]["exhausted_meters"],
                         [["weekly_all", None]])
        self.assertEqual(self.parked(), (["fable", "nova", "opus", "team-fable"], True))

    def test_dated_reset_books_matching_meter_and_latest_of_several(self):
        # 2026-12-10 02:00:00 UTC -> week resets 2026-12-12 12:00:00 UTC (12pm UTC).
        self.now = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc).timestamp()
        noon = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).timestamp()
        midnight = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc).timestamp()
        half = datetime(2026, 12, 12, 19, 30, tzinfo=timezone.utc).timestamp()
        cases = (
            (noon, "You've hit your weekly limit · resets Dec 12, 12pm (UTC)", noon),
            (noon, "resets Dec. 12, 12:00 PM (UTC)", noon),
            (noon, "\x1b[1mresets December 12, 12pm (UTC)\x1b[0m", noon),
            (midnight, "resets Dec 13, 12am (UTC)", midnight),
            (half, "resets Dec 12, 7:30pm (UTC)", half),
            (noon - 1, "resets Dec 12, 12pm (UTC)", noon - 1),
            (noon + 1, "resets Dec 12, 12pm (UTC)", noon + 1),
            (noon - 31, "resets Dec 12, 12pm (UTC)", self.now + usage.DRY_FOR),
        )
        for resets_at, words, expected in cases:
            with self.subTest(resets_at=resets_at, words=words):
                self.read(week("weekly_all", 60, resets_at=resets_at))
                got = usage.mark_exhausted(self.cfg, "acme", model="opus", words=words)
                self.assertEqual(got, expected)
                self.assertEqual(usage.collect(self.cfg)["acme"]["exhausted_until"], expected)
        # Fable week at 11:59:59 UTC beside shared week at 12:00:00 UTC -> latest of matching.
        self.read(week("weekly_scoped", 90, scope="Fable", resets_at=noon - 1),
                  week("weekly_all", 60, resets_at=noon))
        got = usage.mark_exhausted(self.cfg, "acme", model="opus",
                                   words="You've hit your weekly limit · resets Dec 12, 12pm (UTC)")
        self.assertEqual(got, noon)

    def test_dated_reset_respects_future_until_and_ignores_past_meters(self):
        self.now = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc).timestamp()
        noon = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).timestamp()
        words = "You've hit your weekly limit · resets Dec 12, 12pm (UTC)"
        # Future `until` still to come wins over words.
        self.read(week("weekly_all", 60, resets_at=noon))
        self.assertEqual(
            usage.mark_exhausted(self.cfg, "acme", until=self.now + 7200, model="opus",
                                 words=words),
            self.now + 7200)
        # Past `until` does not block matching a future meter.
        self.read(week("weekly_all", 60, resets_at=noon))
        self.assertEqual(
            usage.mark_exhausted(self.cfg, "acme", until=self.now - 60, model="opus",
                                 words=words),
            noon)
        # A meter whose `resets_at` is already past is never matched, even if rounding reaches >now.
        past_now = noon - 0.5
        planned = usage.with_refusal(
            self.cfg, "acme", {"resets": 0, "meters": [week("weekly_all", 60, resets_at=noon - 1)]},
            model="opus", words=words, now=past_now)
        self.assertEqual(planned["exhausted_until"], past_now + usage.DRY_FOR)

    def test_dated_reset_falls_back_on_bad_zone_and_keeps_try_again_at_unchanged(self):
        self.now = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc).timestamp()
        noon = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).timestamp()
        self.assertIsNone(
            turns.try_again_at("You've hit your weekly limit · resets Dec 12, 12pm (UTC)"))
        for words in ("resets Dec 12, 12pm (Mars/Olympus)",
                      "resets Dec 12, 12pm (../etc/passwd)",
                      "resets Dec 12, 12pm ()",
                      "resets Dec 12, 12pm",
                      "resets Foo 12, 12pm (UTC)",
                      "resets Dec 12, 13pm (UTC)",
                      "resets Dec 12, 0am (UTC)",
                      "resets Dec 12, 12:60pm (UTC)"):
            with self.subTest(words=words):
                self.read(week("weekly_all", 60, resets_at=noon))
                self.assertEqual(
                    usage.mark_exhausted(self.cfg, "acme", model="opus", words=words),
                    self.now + usage.DRY_FOR)
        # Unreadable tz database falls back to DRY_FOR.
        self.read(week("weekly_all", 60, resets_at=noon))
        with patch.object(turns, "ZoneInfo", side_effect=ZoneInfoNotFoundError("no tzdata")):
            self.assertEqual(
                usage.mark_exhausted(self.cfg, "acme", model="opus",
                                     words="resets Dec 12, 12pm (UTC)"),
                self.now + usage.DRY_FOR)

    def test_dated_reset_year_boundary_dst_fallback_and_with_refusal(self):
        # Year boundary: Dec 30 -> Jan 2 next year, no year in words.
        self.now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc).timestamp()
        jan2 = datetime(2027, 1, 2, 18, 0, tzinfo=timezone.utc).timestamp()
        words = "You've hit your weekly limit · resets Jan 2, 6pm (UTC)"
        reading = {"resets": 0, "meters": [week("weekly_all", 60, resets_at=jan2)]}
        planned = usage.with_refusal(self.cfg, "acme", reading, model="opus",
                                     words=words, now=self.now)
        self.assertEqual(planned["exhausted_until"], jan2)
        self.read(*reading["meters"])
        self.assertEqual(usage.mark_exhausted(self.cfg, "acme", model="opus", words=words), jan2)
        # DST fall-back repeated hour: meter's own epoch disambiguates fold 0 vs fold 1.
        try:
            berlin = ZoneInfo("Europe/Berlin")
        except (ZoneInfoNotFoundError, ValueError, OSError):
            berlin = None
        if berlin is not None:
            self.now = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc).timestamp()
            fold0 = datetime(2026, 10, 25, 2, 0, tzinfo=berlin, fold=0).timestamp()
            fold1 = datetime(2026, 10, 25, 2, 0, tzinfo=berlin, fold=1).timestamp()
            self.assertNotEqual(fold0, fold1)
            dst_words = "You've hit your weekly limit · resets Oct 25, 2am (Europe/Berlin)"
            for expected in (fold0, fold1):
                self.read(week("weekly_all", 60, resets_at=expected))
                self.assertEqual(
                    usage.mark_exhausted(self.cfg, "acme", model="opus", words=dst_words),
                    expected)
            self.read(week("weekly_scoped", 60, scope="Fable", resets_at=fold0),
                      week("weekly_all", 60, resets_at=fold1))
            self.assertEqual(
                usage.mark_exhausted(self.cfg, "acme", model="opus", words=dst_words), fold1)

    def test_dated_reset_books_as_said_and_preserves_scope_and_lifting(self):
        self.now = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc).timestamp()
        noon = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc).timestamp()
        # Spent 5h session must not show a weekly refusal whose dated reset outlasts SESSION_SECS.
        session = {"name": "session", "used": 100, "window_secs": usage.SESSION_SECS,
                   "resets_at": self.now + 7200}
        self.read(session, week("weekly_all", 60, resets_at=noon))
        self.assertEqual(
            usage.mark_exhausted(
                self.cfg, "acme", model="opus",
                words="You've hit your weekly limit · resets Dec 12, 12pm (UTC)"),
            noon)
        prov = usage.collect(self.cfg)["acme"]
        self.assertIsNone(prov["exhausted_by"])
        self.assertEqual(prov["exhausted_until"], noon)
        # Scoped refusal with dated reset parks only that scope until that reset.
        self.read(week("weekly_all", 60, resets_at=noon),
                  week("weekly_scoped", 90, scope="Fable", resets_at=noon - 1))
        self.assertEqual(
            usage.mark_exhausted(
                self.cfg, "acme", model="opus",
                words="You've hit your Fable limit · resets Dec 12, 12pm (UTC)"),
            noon)
        self.assertEqual(self.parked(), (["fable"], False))


if __name__ == "__main__":
    unittest.main()

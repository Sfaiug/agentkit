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
A seat reads a refusal as it was made (`usage.spent_now`): the models it parked then are the
models spent there once a window it names has rolled over and no read keeps it, where a pick
parks every model -- another model's cap or bucket, one of a name or a scope two models
share, the 5h window.  One that kept no meters, as each made before marks kept any, it reads
as a pick does.

Fake meters in a temporary HOME: nothing here reaches a real usage endpoint or a real
credential.
"""

from contextlib import ExitStack
from itertools import product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, usage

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

    def spent(self):
        """(the models a seat on the login reads as spent, the meters its reading holds)."""
        reading = usage.collect(self.cfg)["acme"]
        return (sorted(name for name in self.cfg["models"]
                       if usage.spent_now(self.cfg, name, reading)),
                [usage._identity(meter) for meter in reading["meters"]])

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

    def test_a_seat_reads_a_refusal_as_it_was_made_whatever_window_has_rolled_over_since(self):
        soon = {"resets_at": NOW + 60}
        session = week("session", 40, window_secs=usage.SESSION_SECS, **soon)
        own = {name: f"{name}_week" for name in self.cfg["models"]}     # each model its `meter`
        for claims, meters, model, spent in (      # the first meter rolls over
                # Fable's cap showed it
                ({}, [week("weekly_scoped", 100, scope="Fable", **soon), week("weekly_all", 60)],
                 "fable", ["fable"]),
                # each model's bucket its own, of no scope and of one they share: Fable's showed it
                (own, [week("fable_week", 100, **soon), week("nova_week", 35)],
                 "fable", ["fable"]),
                (own, [week("fable_week", 100, scope="Acme", **soon),
                       week("nova_week", 35, scope="Acme")], "fable", ["fable"]),
                # no meter showed it: Fable's bucket beside Nova's cap of its name,
                ({"fable": "fable_week"},
                 [week("fable_week", 80, **soon), week("fable_week", 35, scope="Nova")],
                 "fable", ["fable"]),
                # the 5h window beside the week and Fable's cap
                ({}, [session, week("weekly_all", 60), week("weekly_scoped", 90, scope="Fable")],
                 "fable", ["fable"]),
                # the 5h window showed it: every model's, one naming a `meter` of its own too
                ({"fable": "fable_week"}, [{**session, "used": 100}, week("fable_week", 50)],
                 "opus", ["fable", "nova", "opus"])):
            with self.subTest(claims=claims, meters=meters, model=model):
                self.now = NOW
                for name, entry in self.cfg["models"].items():
                    entry.pop("meter", None)
                    entry.update({"meter": claims[name]} if name in claims else {})
                config.save(self.cfg)
                self.read(*meters)
                self.refused(model)
                held = [usage._identity(meter) for meter in meters]
                self.assertEqual(self.spent(), (spent, held))
                self.now = NOW + 90     # its adapter was asked a moment ago: the cache answers
                with patch.object(usage, "_probe_gently", side_effect=config.Error("too soon")):
                    self.assertEqual(self.spent(), (spent, held[1:]))

    def test_a_seat_reads_a_refusal_that_kept_no_meters_as_a_pick_reads_it(self):
        self.refused("fable")
        cache = config.STATE / "usage.json"
        blob = json.loads(cache.read_text())
        del blob["providers"]["acme"]["exhausted_gates"]    # as one made before marks kept any
        cache.write_text(json.dumps(blob))
        self.assertEqual((self.spent()[0], self.parked()[0]), (["fable"], ["fable"]))
        self.reads(week("weekly_all", 60))      # Fable's cap gone: whose it was, nobody knows
        self.assertEqual((self.spent()[0], self.parked()[0]), (["fable", "nova", "opus"],) * 2)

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


if __name__ == "__main__":
    unittest.main()

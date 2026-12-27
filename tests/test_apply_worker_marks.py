"""Applying proposed builder and reviewer changes sparsely to session records.
Offline: uses `Sandbox`'s throwaway HOME, synthetic configs, and kept catalogs."""

from contextlib import ExitStack
import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, current_roles, role_choices, usage

FIELD = role_choices.FIELD
FORBIDDEN = ((config, "catalog"), (config, "catalog_held"), (config, "load"),
             (config, "save"), (config, "save_session"), (config, "update_session"),
             (config, "session_records"), (usage, "collect"), (usage, "held"))


class ApplyWorkerMarks(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg["models"]["neon"] = {**self.cfg["models"]["gemini"], "model": "gemini-4-neon", "effort": "high"}
        self.original = {"orchestrator": "opus", "workers": ["opus", "astra"]}

    def seat(self, name, orchestrator="opus", workers=("opus", "astra"), **extra):
        # new seats' settings gave it nothing: all it holds was marked on its own page
        return config.new_session(self.cfg, name, orchestrator, list(workers), {"given": [], **extra})

    def apply_pure(self, cfg, session, change):
        before = copy.deepcopy((cfg, session, change))
        with ExitStack() as stack:
            for mod, attr in FORBIDDEN:
                stack.enter_context(patch.object(mod, attr, side_effect=AssertionError(attr)))
            result = change.with_workers(cfg, session)
        self.assertEqual((cfg, session, change), before)
        return result

    def apply_diff(self, seat, draft, selected, original=None):
        change = current_roles.changes(self.cfg, seat, self.original if original is None else original, draft, selected)
        return self.apply_pure(self.cfg, seat, change)

    def test_batch_on_sixteen_sessions_applies_to_thirteen_and_has_no_repeat_changes(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["defaults"][FIELD] = {"orchestrator": {"astra": ["low"]}, "reviewer": {"fable": ["low"]}}
        draft = {**self.original, "workers": ["opus", "astra", "neon"]}
        continued = {"orchestrator": ["astra"], "workers": ["grok"]}
        rich_choices = {"orchestrator": {"opus": ["high", "xhigh"]},
                        "executor": {"opus": ["high", "xhigh"], "fable": ["low"]}}
        acme_04 = {**self.seat("acme-04", workers=["opus", "astra", "spark"], reviewers=["fable"],
                               continue_with=continued, note="keep"), FIELD: copy.deepcopy(rich_choices)}
        legacy = self.seat("acme-05")
        legacy["efforts"]["opus"]["review_effort"] = "low"
        records = {
            "acme-01": self.seat("acme-01", workers=["opus", "astra", "neon"]),
            "acme-02": self.seat("acme-02", workers=["neon", "astra", "opus"]),
            "acme-03": self.seat("acme-03", workers=["opus", "astra", "neon", "spark"]),
            "acme-04": acme_04, "acme-05": legacy,
            **{f"acme-{i:02d}": self.seat(f"acme-{i:02d}") for i in range(6, 17)},
        }
        proposed, refused = current_roles.batch(cfg, records, set(records), self.original, draft, ("executor",))
        self.assertEqual((len(records), len(proposed), refused, list(proposed)),
                         (16, 13, [], [f"acme-{i:02d}" for i in range(4, 17)]))
        updated = {n: (self.apply_pure(cfg, rec, proposed[n]) if n in proposed else rec)
                   for n, rec in records.items()}
        self.assertEqual(current_roles.batch(cfg, updated, set(updated), self.original, draft, ("executor",)), ({}, []))
        self.assertIs(self.apply_pure(cfg, updated["acme-04"], proposed["acme-04"]), updated["acme-04"])
        rich, kept = updated["acme-04"], updated["acme-05"]
        self.assertEqual((role_choices.marked(cfg, rich, "executor"), rich[FIELD],
                          rich["reviewers"], rich["continue_with"], rich["note"]),
                         ({"opus": ["high", "xhigh"], "astra": ["xhigh"], "spark": ["xhigh"], "neon": ["high"]},
                          rich_choices, ["fable"], continued, "keep"))
        self.assertEqual((FIELD in kept, kept["reviewers"], role_choices.marked(cfg, kept, "reviewer")),
                         (False, ["opus", "astra"], {"opus": ["low"], "astra": ["xhigh"]}))

    def test_builder_only_reviewer_only_noop_and_mixed_selection(self):
        add_neon = {**self.original, "workers": ["opus", "astra", "neon"]}
        applied_empty = self.apply_diff(self.seat("acme-empty", reviewers=[]), add_neon, ("executor",))
        self.assertEqual((applied_empty["workers"], applied_empty["reviewers"], FIELD in applied_empty),
                         (["opus", "astra", "neon"], [], False))

        # Effort-only edits on builder or reviewer stay independent of membership and keep implicit reviewers.
        legacy = self.seat("acme-legacy")
        for role in ("executor", "reviewer"):
            applied = self.apply_diff(legacy, {**self.original, FIELD: {role: {"opus": ["xhigh", "high"]}}}, (role,))
            self.assertEqual(("reviewers" in applied, applied["workers"], applied[FIELD]),
                             (False, ["opus", "astra"], {role: {"opus": ["xhigh", "high"]}}))

        applied_rev = self.apply_diff(legacy, {**self.original, "reviewers": ["opus", "fable"]}, ("reviewer",))
        self.assertEqual((applied_rev["workers"], applied_rev["reviewers"], FIELD in applied_rev),
                         (["opus", "astra"], ["opus", "fable"], False))

        # No-ops return the exact input record unchanged.
        only_orch = current_roles.SessionChanges(switch_orchestrator=True)
        for noop in (current_roles.SessionChanges({}), only_orch):
            self.assertIs(self.apply_pure(self.cfg, legacy, noop), legacy)

        # Mixed selection updates only workers and leaves orchestrator choice/switch untouched.
        mixed_seat = self.seat("acme-mixed", orchestrator="fable", back_to="opus",
                               **{FIELD: {"orchestrator": {"opus": ["xhigh"]}}})
        mixed_draft = {"orchestrator": "astra", "workers": ["opus", "astra", "neon"]}
        mixed = current_roles.changes(self.cfg, mixed_seat, self.original, mixed_draft, ("orchestrator", "executor"))
        workers_only = self.apply_pure(self.cfg, mixed_seat, mixed)
        self.assertEqual((mixed.switch_orchestrator, workers_only["orchestrator"], workers_only["back_to"],
                          workers_only[FIELD], workers_only["workers"], workers_only["reviewers"]),
                         (True, "fable", "opus", {"orchestrator": {"opus": ["xhigh"]}},
                          ["opus", "astra", "neon"], ["opus", "astra"]))
        left = current_roles.changes(self.cfg, workers_only, self.original, mixed_draft, ("orchestrator", "executor"))
        self.assertEqual((left.roles, left.switch_orchestrator, self.apply_pure(self.cfg, workers_only, left) is workers_only),
                         ({}, True, True))

        # Adding a model whose held effort differs from cfg writes role_choices so marked matches the proposal.
        held_neon = self.seat("acme-held", orchestrator="neon")
        held_neon["efforts"]["neon"]["effort"] = "low"
        applied_held = self.apply_diff(held_neon, add_neon, ("executor",))
        self.assertEqual((role_choices.marked(self.cfg, applied_held, "executor")["neon"],
                          applied_held["efforts"]["neon"]["effort"], applied_held[FIELD]),
                         (["high"], "low", {"executor": {"neon": ["high"]}}))

    def test_removed_pairs_keep_extras_and_clear_superseded_efforts(self):
        # Dropping a model whole removes it even at extra efforts; dropping one effort keeps extras.
        custom = self.seat("acme-custom", workers=["opus", "astra", "spark"],
                           **{FIELD: {"executor": {"opus": ["xhigh", "high"]}}})
        dropped = self.apply_diff(custom, {**self.original, "workers": ["astra"]}, ("executor",))
        self.assertEqual((dropped["workers"], dropped["reviewers"],
                          role_choices.marked(self.cfg, dropped, "executor")),
                         (["astra", "spark"], ["opus", "astra", "spark"],
                          {"astra": ["xhigh"], "spark": ["xhigh"]}))
        kept_high = self.apply_diff(custom, {**self.original, FIELD: {"executor": {"opus": ["low"]}}}, ("executor",))
        self.assertEqual(("reviewers" in kept_high, kept_high["workers"], kept_high[FIELD],
                          role_choices.marked(self.cfg, kept_high, "executor")),
                         (False, ["opus", "astra", "spark"], {"executor": {"opus": ["high", "low"]}},
                          {"opus": ["low", "high"], "astra": ["xhigh"], "spark": ["xhigh"]}))

        # Turning off the extra effort restores sparse scalar storage with no superseded effort active.
        orig_two = {**self.original, FIELD: {"executor": {"opus": ["xhigh", "high"]}}}
        back_to_scalar = self.apply_diff(custom, self.original, ("executor",), original=orig_two)
        self.assertEqual((FIELD in back_to_scalar, role_choices.marked(self.cfg, back_to_scalar, "executor")),
                         (False, {"opus": ["xhigh"], "astra": ["xhigh"], "spark": ["xhigh"]}))

        # Adding a model clears a stale dormant entry so its old effort cannot reactivate.
        dormant = {**self.seat("acme-dormant", reviewers=["opus", "astra"]), FIELD: {"executor": {"neon": ["low"]}}}
        fresh_neon = self.apply_diff(dormant, {**self.original, "workers": ["opus", "astra", "neon"]}, ("executor",))
        self.assertEqual((FIELD in fresh_neon, role_choices.marked(self.cfg, fresh_neon, "executor")["neon"]),
                         (False, ["high"]))

        # Emptying both workers and reviewers on a legacy implicit seat makes reviewers explicit empty.
        emptied = self.apply_diff(
            self.seat("acme-none"), {**self.original, "workers": [], "reviewers": []}, ("executor", "reviewer"))
        self.assertEqual((emptied["workers"], emptied["reviewers"]), ([], []))

    def test_change_session_round_trip_preserves_legacy_scalars_held_levels_and_validation(self):
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))
        marks = {"orchestrator": "one", "workers": ["one", "two"]}
        cfg = {"defaults": {**marks, FIELD: {"reviewer": {"two": ["high", "xhigh"]}}}, "providers": {"acme": {}},
               "models": {n: dict(harness="echo", model=f"acme-{n}", effort="high", provider="acme")
                          for n in ("one", "two", "three", "gone")}}
        listing = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        listing.parent.mkdir(parents=True)
        def write_catalog(levels):
            listing.write_text(json.dumps({"models": [{"id": f"acme-{n}", "efforts": levels}
                                                      for n in ("one", "two", "three", "next")]}))

        def make_legacy(name, **efforts):
            seat_path = config.session_path(name)
            raw = json.loads(seat_path.read_text())
            raw.pop("reviewers", None)
            raw["efforts"]["one"].update(efforts)
            raw["given"] = []
            seat_path.write_text(json.dumps(raw, indent=2) + "\n")
            return seat_path

        write_catalog(["high", "xhigh", "legacy"])
        config.save(cfg)
        cfg = config.load()
        config.save_session(cfg, "fix-api", "one", ["one", "three"], {
            "continue_with": {"workers": ["three"]}, "note": "keep",
            FIELD: {"executor": {"one": ["high", "legacy"], "three": ["xhigh"]}}})
        config.update_session("fix-api", workers=["one"])
        path = make_legacy("fix-api", review_effort="legacy")
        for name, raw_workers in (("implicit", ["one"]), ("fallback", ["gone"])):
            config.save_session(cfg, name, "one", raw_workers)
            make_legacy(name, exec_effort="legacy", review_effort="legacy")
        config.save(cfg | {"models": {k: v for k, v in cfg["models"].items() if k != "gone"}})
        cfg = config.load()
        write_catalog(["high", "xhigh"])
        orig, add_two = {"orchestrator": "one", "workers": ["one"]}, {"orchestrator": "one", "workers": ["one", "two"]}
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            config.change_session("fix-api", lambda rec, now: current_roles.changes(
                now, rec, orig, add_two, ("executor",)).with_workers(now, rec))
        reopened, on_disk = config.load_session(cfg, "fix-api"), json.loads(path.read_text())
        self.assertEqual((role_choices.marked(cfg, reopened, "executor"), role_choices.marked(cfg, reopened, "reviewer"),
                          on_disk[FIELD], reopened["continue_with"], reopened["note"]),
                         ({"one": ["legacy", "high"], "two": ["high"]}, {"one": ["legacy"]},
                          {"executor": {"one": ["high", "legacy"], "three": ["xhigh"]}},
                          {"workers": ["three"]}, "keep"))

        # Adding an offered effort alongside a held legacy scalar (direct or fallback) keeps raw membership untouched.
        for name, raw_workers in (("implicit", ["one"]), ("fallback", ["gone"])):
            for role in ("executor", "reviewer"):
                add_xhigh = {**orig, FIELD: {role: {"one": ["legacy", "xhigh"]}}}
                config.change_session(name, lambda rec, now, d=add_xhigh, r=role: current_roles.changes(
                    now, rec, orig, d, (r,)).with_workers(now, rec))
                disk = json.loads(config.session_path(name).read_text())
                self.assertEqual(("reviewers" in disk, disk["workers"],
                                  role_choices.marked(cfg, config.load_session(cfg, name), role)),
                                 (False, raw_workers, {"one": ["legacy", "xhigh"]}))

        # Existing validation still refuses unknown efforts on seat and replacement-model default saves.
        before_bytes = path.read_bytes()
        bad = current_roles.SessionChanges({"executor": {"one": ["high", "legacy"], "two": ["high", "xhgih"]}})
        with self.assertRaisesRegex(config.Error, "xhgih"):
            config.change_session("fix-api", lambda rec, now: bad.with_workers(now, rec))
        self.assertEqual(path.read_bytes(), before_bytes)
        bad_cfg = cfg | {"models": {**cfg["models"], "one": {**cfg["models"]["one"], "model": "acme-next", "effort": "xhgih"}}}
        with self.assertRaisesRegex(config.Error, "xhgih"):
            config.save(bad_cfg, marks | {FIELD: {"executor": {"one": ["xhgih", "xhigh"]}}})


if __name__ == "__main__":
    unittest.main(verbosity=2)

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
        return config.new_session(self.cfg, name, orchestrator, list(workers), extra)

    def apply_pure(self, cfg, session, change):
        before = copy.deepcopy((cfg, session, change))
        with ExitStack() as stack:
            for mod, attr in FORBIDDEN:
                stack.enter_context(patch.object(mod, attr, side_effect=AssertionError(attr)))
            result = change.with_workers(cfg, session)
        self.assertEqual((cfg, session, change), before)
        return result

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
        self.assertEqual((len(records), len(proposed), refused), (16, 13, []))
        self.assertEqual(list(proposed), [f"acme-{i:02d}" for i in range(4, 17)])
        updated = {n: (self.apply_pure(cfg, rec, proposed[n]) if n in proposed else rec)
                   for n, rec in records.items()}
        self.assertEqual(current_roles.batch(cfg, updated, set(updated), self.original, draft, ("executor",)), ({}, []))
        self.assertIs(self.apply_pure(cfg, updated["acme-04"], proposed["acme-04"]), updated["acme-04"])
        rich, kept = updated["acme-04"], updated["acme-05"]
        self.assertEqual(role_choices.marked(cfg, rich, "executor"),
                         {"opus": ["high", "xhigh"], "astra": ["xhigh"], "spark": ["xhigh"], "neon": ["high"]})
        self.assertEqual((rich[FIELD], rich["reviewers"], rich["continue_with"], rich["note"]),
                         (rich_choices, ["fable"], continued, "keep"))
        self.assertNotIn(FIELD, kept)
        self.assertEqual((kept["reviewers"], role_choices.marked(cfg, kept, "reviewer")),
                         (["opus", "astra"], {"opus": ["low"], "astra": ["xhigh"]}))

    def test_builder_only_reviewer_only_noop_and_mixed_selection(self):
        add_neon = {**self.original, "workers": ["opus", "astra", "neon"]}
        empty_rev = self.seat("acme-empty", reviewers=[])
        applied_empty = self.apply_pure(
            self.cfg, empty_rev, current_roles.changes(self.cfg, empty_rev, self.original, add_neon, ("executor",)))
        self.assertEqual((applied_empty["workers"], applied_empty["reviewers"]), (["opus", "astra", "neon"], []))
        self.assertNotIn(FIELD, applied_empty)

        # Effort-only edits on builder or reviewer stay independent of membership and keep implicit reviewers.
        legacy = self.seat("acme-legacy")
        for role in ("executor", "reviewer"):
            draft = {**self.original, FIELD: {role: {"opus": ["xhigh", "high"]}}}
            applied = self.apply_pure(self.cfg, legacy, current_roles.changes(self.cfg, legacy, self.original, draft, (role,)))
            self.assertNotIn("reviewers", applied)
            self.assertEqual((applied["workers"], applied[FIELD]), (["opus", "astra"], {role: {"opus": ["xhigh", "high"]}}))

        rev_draft = {**self.original, "reviewers": ["opus", "fable"]}
        applied_rev = self.apply_pure(
            self.cfg, legacy, current_roles.changes(self.cfg, legacy, self.original, rev_draft, ("reviewer",)))
        self.assertEqual((applied_rev["workers"], applied_rev["reviewers"]), (["opus", "astra"], ["opus", "fable"]))
        self.assertNotIn(FIELD, applied_rev)

        # No-ops return the exact input record unchanged.
        only_orch = current_roles.SessionChanges({"orchestrator": {"astra": ["xhigh"]}}, switch_orchestrator=True)
        for noop in (current_roles.SessionChanges({}), only_orch):
            self.assertIs(self.apply_pure(self.cfg, legacy, noop), legacy)

        # Mixed selection updates only workers and leaves orchestrator choice/switch untouched.
        mixed_seat = self.seat("acme-mixed", orchestrator="fable", back_to="opus",
                               **{FIELD: {"orchestrator": {"opus": ["xhigh"]}}})
        mixed_draft = {"orchestrator": "astra", "workers": ["opus", "astra", "neon"]}
        mixed = current_roles.changes(self.cfg, mixed_seat, self.original, mixed_draft, ("orchestrator", "executor"))
        self.assertTrue(mixed.switch_orchestrator)
        workers_only = self.apply_pure(self.cfg, mixed_seat, mixed)
        self.assertEqual((workers_only["orchestrator"], workers_only["back_to"], workers_only[FIELD],
                          workers_only["workers"], workers_only["reviewers"]),
                         ("fable", "opus", {"orchestrator": {"opus": ["xhigh"]}},
                          ["opus", "astra", "neon"], ["opus", "astra"]))
        left = current_roles.changes(self.cfg, workers_only, self.original, mixed_draft, ("orchestrator", "executor"))
        self.assertEqual(list(left.roles), ["orchestrator"])
        self.assertIs(self.apply_pure(self.cfg, workers_only, left), workers_only)

        # Adding a model whose held effort differs from cfg writes role_choices so marked matches the proposal.
        held_neon = self.seat("acme-held", orchestrator="neon")
        held_neon["efforts"]["neon"]["effort"] = "low"
        applied_held = self.apply_pure(
            self.cfg, held_neon, current_roles.changes(self.cfg, held_neon, self.original, add_neon, ("executor",)))
        self.assertEqual((role_choices.marked(self.cfg, applied_held, "executor")["neon"],
                          applied_held["efforts"]["neon"]["effort"], applied_held[FIELD]),
                         (["high"], "low", {"executor": {"neon": ["high"]}}))

    def test_removed_pairs_keep_extras_and_clear_superseded_efforts(self):
        # Turning off scalar xhigh keeps session-specific high and spark without leaving xhigh active.
        custom = self.seat("acme-custom", workers=["opus", "astra", "spark"],
                           **{FIELD: {"executor": {"opus": ["xhigh", "high"]}}})
        untick_xhigh = current_roles.changes(self.cfg, custom, self.original,
                                             {**self.original, "workers": ["astra"]}, ("executor",))
        kept_high = self.apply_pure(self.cfg, custom, untick_xhigh)
        self.assertNotIn("reviewers", kept_high)
        self.assertEqual((kept_high["workers"], kept_high[FIELD], role_choices.marked(self.cfg, kept_high, "executor")),
                         (["opus", "astra", "spark"], {"executor": {"opus": ["high"]}},
                          {"opus": ["high"], "astra": ["xhigh"], "spark": ["xhigh"]}))

        # Turning off the extra effort restores sparse scalar storage with no superseded effort active.
        orig_two = {**self.original, FIELD: {"executor": {"opus": ["xhigh", "high"]}}}
        back_to_scalar = self.apply_pure(
            self.cfg, custom, current_roles.changes(self.cfg, custom, orig_two, self.original, ("executor",)))
        self.assertNotIn(FIELD, back_to_scalar)
        self.assertEqual(role_choices.marked(self.cfg, back_to_scalar, "executor"),
                         {"opus": ["xhigh"], "astra": ["xhigh"], "spark": ["xhigh"]})

        # Adding a model clears a stale dormant entry so its old effort cannot reactivate.
        dormant = {**self.seat("acme-dormant", reviewers=["opus", "astra"]), FIELD: {"executor": {"neon": ["low"]}}}
        fresh_neon = self.apply_pure(self.cfg, dormant, current_roles.changes(
            self.cfg, dormant, self.original, {**self.original, "workers": ["opus", "astra", "neon"]}, ("executor",)))
        self.assertNotIn(FIELD, fresh_neon)
        self.assertEqual(role_choices.marked(self.cfg, fresh_neon, "executor")["neon"], ["high"])

        # Emptying both workers and reviewers on a legacy implicit seat makes reviewers explicit empty.
        legacy = self.seat("acme-none")
        emptied = self.apply_pure(self.cfg, legacy, current_roles.changes(
            self.cfg, legacy, self.original, {**self.original, "workers": [], "reviewers": []},
            ("executor", "reviewer")))
        self.assertEqual((emptied["workers"], emptied["reviewers"]), ([], []))

    def test_change_session_round_trip_preserves_legacy_scalars_held_levels_and_validation(self):
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))
        marks = {"orchestrator": "one", "workers": ["one", "two"]}
        cfg = {"defaults": {**marks, FIELD: {"reviewer": {"two": ["high", "xhigh"]}}}, "providers": {"acme": {}},
               "models": {n: dict(harness="echo", model=f"acme-{n}", effort="high", provider="acme")
                          for n in ("one", "two", "three")}}
        listing = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        listing.parent.mkdir(parents=True)
        listing.write_text(json.dumps({"models": [
            {"id": f"acme-{n}", "efforts": ["high", "xhigh", "legacy"]} for n in ("one", "two", "three")]}))
        config.save(cfg)
        cfg = config.load()

        # Legacy implicit-reviewer seat with a held executor level, dormant choice and legacy review scalar.
        config.save_session(cfg, "fix-api", "one", ["one", "three"], {
            "continue_with": {"workers": ["three"]}, "note": "keep",
            FIELD: {"executor": {"one": ["high", "legacy"], "three": ["xhigh"]}}})
        config.update_session("fix-api", workers=["one"])
        path = config.session_path("fix-api")
        raw = json.loads(path.read_text())
        raw["efforts"]["one"]["review_effort"] = "legacy"
        raw.pop("reviewers", None)
        path.write_text(json.dumps(raw, indent=2) + "\n")

        # Drop "legacy" from kept catalog; untouched held/scalar levels still need no catalog check.
        listing.write_text(json.dumps({"models": [
            {"id": f"acme-{n}", "efforts": ["high", "xhigh"]} for n in ("one", "two", "three")]}))
        orig, add_two = {"orchestrator": "one", "workers": ["one"]}, {"orchestrator": "one", "workers": ["one", "two"]}
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            config.change_session("fix-api", lambda rec, now: current_roles.changes(
                now, rec, orig, add_two, ("executor",)).with_workers(now, rec))
        reopened, on_disk = config.load_session(cfg, "fix-api"), json.loads(path.read_text())
        self.assertEqual((role_choices.marked(cfg, reopened, "executor"), role_choices.marked(cfg, reopened, "reviewer")),
                         ({"one": ["high", "legacy"], "two": ["high"]}, {"one": ["legacy"]}))
        self.assertEqual((on_disk[FIELD], reopened["continue_with"], reopened["note"]),
                         ({"executor": {"one": ["high", "legacy"], "three": ["xhigh"]}},
                          {"workers": ["three"]}, "keep"))

        # Effort-only edit on a legacy implicit seat leaves reviewers omitted on disk.
        config.save_session(cfg, "implicit", "one", ["one"])
        imp_path = config.session_path("implicit")
        imp_path.write_text(json.dumps({k: v for k, v in json.loads(imp_path.read_text()).items()
                                        if k != "reviewers"}, indent=2) + "\n")
        add_xhigh = {**orig, FIELD: {"executor": {"one": ["high", "xhigh"]}}}
        config.change_session("implicit", lambda rec, now: current_roles.changes(
            now, rec, orig, add_xhigh, ("executor",)).with_workers(now, rec))
        self.assertNotIn("reviewers", json.loads(imp_path.read_text()))
        self.assertEqual(role_choices.marked(cfg, config.load_session(cfg, "implicit"), "executor"),
                         {"one": ["high", "xhigh"]})

        # Existing validation still refuses an unknown added effort and leaves the file untouched.
        before_bytes = path.read_bytes()
        bad = current_roles.SessionChanges({"executor": {"one": ["high", "legacy"], "two": ["high", "xhgih"]}})
        with self.assertRaisesRegex(config.Error, "xhgih"):
            config.change_session("fix-api", lambda rec, now: bad.with_workers(now, rec))
        self.assertEqual(path.read_bytes(), before_bytes)


if __name__ == "__main__":
    unittest.main(verbosity=2)

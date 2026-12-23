"""Role-change calculation for applying selected draft roles to current sessions, and
saving it.  Offline: uses `Sandbox`'s throwaway HOME, shipped config models or an echo
listing, and no catalog/provider calls or live seats."""

from contextlib import ExitStack
import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, current_roles, orch, role_choices, usage

FIELD = role_choices.FIELD
FORBIDDEN = ((config, "catalog"), (config, "catalog_held"), (config, "load"),
             (config, "save"), (config, "save_session"), (config, "update_session"),
             (config, "session_records"), (usage, "collect"), (usage, "held"))


class CurrentRoleChanges(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg["models"]["neon"] = {**self.cfg["models"]["gemini"], "model": "gemini-4-neon", "effort": "high"}
        self.original = {"orchestrator": "opus", "workers": ["opus", "astra"]}

    def seat(self, name, orchestrator="opus", workers=("opus", "astra"), **extra):
        return config.new_session(self.cfg, name, orchestrator, list(workers), extra)

    def pure(self, call, *args):
        before = copy.deepcopy(args)
        with ExitStack() as stack:
            for mod, attr in FORBIDDEN:
                stack.enter_context(patch.object(mod, attr, side_effect=AssertionError(attr)))
            result = call(*args)
        self.assertEqual(args, before)
        return result

    def diff(self, session, original, draft, selected):
        return self.pure(current_roles.changes, self.cfg, session, original, draft, selected)

    def saved(self, change, session):
        return self.pure(current_roles.SessionChanges.applied, change, self.cfg, session)

    def test_sixteen_sessions_add_neon_and_retain_session_specific_choices(self):
        draft = {**self.original, "workers": ["opus", "astra", "neon"]}
        continued = {"orchestrator": ["astra"], "workers": ["grok"]}
        sessions = {
            "acme-01": self.seat("acme-01", workers=["opus", "astra", "neon"]),
            "acme-02": self.seat("acme-02", workers=["neon", "astra", "opus"]),
            "acme-03": self.seat("acme-03", workers=["opus", "astra", "neon", "spark"]),
            "acme-04": self.seat("acme-04", workers=["opus", "astra", "spark"],
                                 reviewers=["fable"], continue_with=continued,
                                 **{FIELD: {"executor": {"opus": ["xhigh", "high"]}}}),
            **{f"acme-{i:02d}": self.seat(f"acme-{i:02d}") for i in range(5, 17)},
        }
        results = {n: self.diff(rec, self.original, draft, ("executor",)) for n, rec in sessions.items()}
        self.assertEqual((len(sessions), sum(bool(r) for r in results.values())), (16, 13))
        for name in ("acme-01", "acme-02", "acme-03"):
            self.assertEqual((bool(results[name]), results[name]), (False, current_roles.SessionChanges({})))
        rich = results["acme-04"]
        self.assertEqual((rich.roles, rich.switch_orchestrator, rich.preserve_reviewers),
                         ({"executor": {"opus": ["xhigh", "high"], "astra": ["xhigh"],
                                        "spark": ["xhigh"], "neon": ["high"]}}, False, None))
        updated = {n: results[n].with_workers(self.cfg, rec) for n, rec in sessions.items()}
        self.assertEqual(sum(bool(self.diff(rec, self.original, draft, ("executor",)))
                             for rec in updated.values()), 0)
        applied = updated["acme-04"]
        self.assertEqual((applied["continue_with"], applied["reviewers"]), (continued, ["fable"]))
        self.assertFalse(self.diff(applied, draft, draft, ("executor",)))

    def test_untick_legacy_reviewers_order_noop_and_independent_reviewer_edit(self):
        legacy = self.seat("acme-legacy")
        self.assertNotIn("reviewers", legacy)
        legacy["efforts"]["opus"]["review_effort"] = "low"
        add_neon = {**self.original, "workers": ["opus", "astra", "neon"]}
        exec_only = self.diff(legacy, self.original, add_neon, ("executor",))
        self.assertEqual((list(exec_only.roles), exec_only.preserve_reviewers),
                         (["executor"], {"opus": ["low"], "astra": ["xhigh"]}))
        applied_legacy = exec_only.with_workers(self.cfg, legacy)
        self.assertEqual(role_choices.marked(self.cfg, applied_legacy, "reviewer"),
                         {"opus": ["low"], "astra": ["xhigh"]})
        self.assertFalse(self.diff(applied_legacy, self.original, add_neon, ("executor",)))

        # Legacy explicit empty reviewers stay empty on executor and reviewer edits alike.
        empty_rev = self.seat("acme-empty", reviewers=[])
        res_empty = self.diff(empty_rev, self.original, add_neon, ("executor",))
        self.assertEqual((list(res_empty.roles), res_empty.preserve_reviewers), (["executor"], None))
        self.assertEqual(res_empty.with_workers(self.cfg, empty_rev)["reviewers"], [])
        self.assertFalse(self.diff(empty_rev, self.original, {**self.original, "reviewers": []}, ("reviewer",)))

        # Explicit untick removes only that (model, effort) pair, keeping extra effort and builder.
        custom = self.seat("acme-custom", workers=["opus", "astra", "spark"], reviewers=["fable"],
                           **{FIELD: {"executor": {"opus": ["xhigh", "high"]}}})
        untick_opus = {**self.original, "workers": ["astra"]}
        unticked = self.diff(custom, self.original, untick_opus, ("executor",))
        self.assertEqual(unticked.roles, {"executor": {"opus": ["high"], "astra": ["xhigh"], "spark": ["xhigh"]}})
        self.assertFalse(self.diff(unticked.with_workers(self.cfg, custom), self.original, untick_opus, ("executor",)))

        # Reviewer-only edit is independent of executor and orchestrator, keeping session effort.
        rev_draft = {**self.original, "workers": ["opus", "astra", "neon"], "reviewers": ["opus", "fable"]}
        rev_only = self.diff(legacy, self.original, rev_draft, ("reviewer",))
        self.assertEqual(rev_only.roles, {"reviewer": {"opus": ["low", "xhigh"], "fable": ["xhigh"]}})
        self.assertEqual((rev_only.switch_orchestrator, rev_only.preserve_reviewers), (False, None))

        # Selecting both roles when only workers change still freezes legacy implicit reviewers.
        both_draft = {**self.original, "workers": ["opus", "astra", "neon"], "reviewers": ["opus", "astra"]}
        both_res = self.diff(self.seat("acme-both"), self.original, both_draft, ("executor", "reviewer"))
        self.assertEqual((list(both_res.roles), both_res.preserve_reviewers),
                         (["executor"], {"opus": ["xhigh"], "astra": ["xhigh"]}))

        # Order-only differences are no-ops.
        reordered = self.seat("acme-order", workers=["astra", "opus"],
                              **{FIELD: {"executor": {"opus": ["high", "xhigh"]}}})
        orig_two = {**self.original, FIELD: {"executor": {"opus": ["xhigh", "high"]}}}
        self.assertFalse(self.diff(reordered, orig_two, orig_two, ("executor",)))

    def test_legacy_scalars_survive_alone_and_beside_new_efforts(self):
        for role, key, eff_key in (("executor", "workers", "exec_effort"),
                                   ("reviewer", "reviewers", "review_effort")):
            orig_a = {**self.original, key: ["astra"]}
            blank = self.seat("acme-blank", reviewers=["opus", "astra"])
            blank["efforts"]["opus"][eff_key] = ""
            d_opus = {**orig_a, key: ["astra", "opus"]}
            nonblank = self.seat("acme-nb", reviewers=["astra", "opus"], workers=["astra", "opus"])
            for added, want in ((["astra", "opus"], {"opus": ["", "xhigh"], "astra": ["xhigh"]}),
                                (["astra", "neon"], {"opus": [""], "astra": ["xhigh"], "neon": ["high"]})):
                res = self.diff(blank, orig_a, {**orig_a, key: added}, (role,))
                # In-memory drafts keep legacy blank scalars; stored session reads refuse blank role_choices.
                applied = config.own_efforts(self.cfg["models"], "acme-blank", res.with_workers(self.cfg, blank))
                self.assertEqual((res.roles, role_choices.marked(self.cfg, applied, role)), ({role: want}, want))
                self.assertFalse(self.diff(applied, orig_a, {**orig_a, key: added}, (role,)))
            sp = self.seat("acme-sp", reviewers=["opus", "astra"])
            sp["efforts"]["opus"][eff_key] = " "
            for seat, draft, want in ((sp, d_opus, {"opus": [" ", "xhigh"], "astra": ["xhigh"]}),
                                      *((nonblank, {**d_opus, "efforts": {"opus": {"effort": "xhigh", eff_key: e}}},
                                         {"astra": ["xhigh"], "opus": ["xhigh", e]}) for e in ("", " "))):
                res = self.diff(seat, orig_a, draft, (role,))
                applied = config.own_efforts(self.cfg["models"], "acme-sp", res.with_workers(self.cfg, seat))
                self.assertEqual((res.roles, role_choices.marked(self.cfg, applied, role)), ({role: want}, want))
                self.assertFalse(self.diff(applied, orig_a, draft, (role,)))

    def test_orchestrator_switch_pool_expansion_and_exclusions(self):
        orig = {"orchestrator": "fable", "workers": ["opus", "astra"]}
        to_astra = {"orchestrator": "astra", "workers": ["opus", "astra"]}
        fable_seat = self.seat("acme-fable", orchestrator="fable", workers=["opus", "astra", "spark"])
        moved = self.diff(fable_seat, orig, to_astra, ("orchestrator", "executor", "reviewer"))
        self.assertEqual((moved.roles, moved.switch_orchestrator, moved.preserve_reviewers),
                         ({"orchestrator": {"astra": ["xhigh"]}}, True, None))
        self.assertRaises(config.Error, self.saved, moved, fable_seat)
        switched = {**fable_seat, "orchestrator": "astra"}    # as a switch at astra's own effort records it
        self.assertFalse(self.diff(self.saved(moved, switched), orig, to_astra,
                                   ("orchestrator", "executor", "reviewer")))

        # Adding another effort to the orchestrator pool keeps the already-running pair running.
        opus_seat = self.seat("acme-opus", orchestrator="opus")
        pool_draft = {**self.original, FIELD: {"orchestrator": {"opus": ["high", "xhigh"]}}}
        expanded = self.diff(opus_seat, self.original, pool_draft, ("orchestrator",))
        self.assertEqual((expanded.roles, expanded.switch_orchestrator),
                         ({"orchestrator": {"opus": ["high", "xhigh"]}}, False))
        self.assertFalse(self.diff(self.saved(expanded, opus_seat), self.original,
                                   {**self.original, FIELD: {"orchestrator": {"opus": ["xhigh", "high"]}}},
                                   ("orchestrator",)))

        # Running outside the pool (back_to or effort mismatch) requires a switch without drawing.
        fallen = {**opus_seat, "orchestrator": "fable", "back_to": "opus"}
        for outside in (fallen, {**opus_seat, "efforts": {"opus": {"effort": "high"}}}):
            need = self.diff(outside, orig, self.original, ("orchestrator",))
            self.assertEqual((need.roles, need.switch_orchestrator), ({"orchestrator": {"opus": ["xhigh"]}}, True))
            self.assertRaises(config.Error, self.saved, need, outside)
        # A main an automatic return would run outside the pool goes, even when only its effort is
        # outside; an unreadable one goes too.
        narrowed = current_roles.SessionChanges({"orchestrator": {"fable": ["xhigh"], "opus": ["high"]}})
        for main in ("opus", ["opus"]):
            self.assertNotIn("back_to", self.saved(narrowed, {**fallen, "back_to": main}))
        held_high = {**fallen, "efforts": {**fallen["efforts"], "opus": {"effort": "high"}}}
        self.assertEqual(self.saved(narrowed, held_high)["back_to"], "opus")
        # A worker-only proposal leaves the orchestrator and its fallback alone.
        builders = self.diff(fallen, orig, {**orig, "workers": ["opus", "astra", "neon"]}, ("executor",))
        kept = self.saved(builders, fallen)
        self.assertEqual((kept["orchestrator"], kept["back_to"], FIELD in kept, kept["workers"]),
                         ("fable", "opus", False, ["opus", "astra", "neon"]))

        # Empty selected orchestrator pool is refused; excluded incomplete roles are ignored.
        incomplete = {"orchestrator": "", "workers": ["opus", "astra", "neon"]}
        for bad_draft, bad_sel in ((incomplete, ("orchestrator",)), (self.original, ("workers",)),
                                   (self.original, "executor")):
            self.assertRaises(config.Error, self.diff, opus_seat, self.original, bad_draft, bad_sel)
        self.assertEqual(self.diff(opus_seat, self.original, incomplete, ("executor",)).roles,
                         {"executor": {"opus": ["xhigh"], "astra": ["xhigh"], "neon": ["high"]}})

    def test_save_running_pool(self):
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))
        names = ("fable", "astra", "opus")
        listing = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        listing.parent.mkdir(parents=True)
        listing.write_text(json.dumps({"models": [{"id": f"acme-{n}", "efforts": ["high", "xhigh"]} for n in names]}))
        original = {"orchestrator": "fable", "workers": ["fable", "astra"]}
        config.save({"defaults": original, "providers": {"acme": {}}, "models": {
            n: dict(harness="echo", model=f"acme-{n}", effort="xhigh", provider="acme") for n in names}})
        cfg = config.load()
        # Ticks moved acme-1 off opus and acme-2 off astra: both run fable at xhigh.
        for name, main in (("acme-1", "opus"), ("acme-2", "astra")):
            config.save_session(cfg, name, "fable", ["fable", "astra"],
                                {"back_to": main, "continue_with": {"orchestrator": ["fable"]}, "note": "keep"})

        def proposals(draft, selected):
            return current_roles.batch(cfg, config.session_records(), {"acme-1", "acme-2"}, original, draft, selected)

        def save(name, change):
            return config.change_session(name, lambda rec, now: change.applied(now, rec))

        # Adding astra beside the running fable needs no restart and drops only a main outside the pool.
        grow = {**original, FIELD: {"orchestrator": {"fable": ["xhigh"], "astra": ["high", "xhigh"]}}}
        proposed, refused = proposals(grow, ("orchestrator",))
        self.assertEqual(({n: c.switch_orchestrator for n, c in proposed.items()}, refused),
                         ({"acme-1": False, "acme-2": False}, []))
        before = config.session_records()
        for name, change in proposed.items():
            save(name, change)
        self.assertEqual(config.session_records(), {
            "acme-1": {**{k: v for k, v in before["acme-1"].items() if k != "back_to"}, FIELD: grow[FIELD]},
            "acme-2": {**before["acme-2"], FIELD: grow[FIELD]}})
        self.assertEqual(proposals(grow, ("orchestrator",)), ({}, []))

        # Excluding fable asks for a switch: saving before one refuses and leaves each file as it was.
        move = {"orchestrator": "astra", "workers": ["fable", "astra", "opus"],
                FIELD: {"orchestrator": {"astra": ["high", "xhigh"]}}}
        both = ("executor", "orchestrator")
        proposed, _ = proposals(move, both)
        self.assertEqual({n: (sorted(c.roles), c.switch_orchestrator) for n, c in proposed.items()},
                         {n: (list(both), True) for n in ("acme-1", "acme-2")})
        files = {n: config.session_path(n).read_bytes() for n in proposed}
        for name, change in proposed.items():
            self.assertRaises(config.Error, save, name, change)
        self.assertEqual({n: config.session_path(n).read_bytes() for n in proposed}, files)

        # After the switch records each new pair, the same change saves both roles beside it.
        for name, effort in (("acme-1", "high"), ("acme-2", "xhigh")):
            orch.take_move(cfg, name, "astra", effort, {"orchestrator": "astra", "back_to": None})
            save(name, proposed[name])
        self.assertEqual(proposals(move, both), ({}, []))
        self.assertEqual({n: (r["orchestrator"], r["efforts"]["astra"]["effort"], "back_to" in r, r[FIELD],
                              role_choices.marked(cfg, r, "executor"), r["continue_with"], r["note"])
                          for n, r in config.session_records().items()},
                         {n: ("astra", effort, False, move[FIELD], dict.fromkeys(names, ["xhigh"]),
                              {"orchestrator": ["fable"]}, "keep")
                          for n, effort in (("acme-1", "high"), ("acme-2", "xhigh"))})

    def test_a_ticked_role_carries_its_continue_with(self):
        original = {**self.original, "continue_with": {"workers": ["spark"], "reviewers": ["spark"]}}
        draft = {**self.original, "continue_with": {"orchestrator": ["astra"], "workers": ["neon", "opus"]}}
        own = {"orchestrator": ["fable"], "workers": ["fable", "spark"], "reviewers": ["spark"]}
        seat = self.seat("acme-api", continue_with=own)
        for role, key, names in (("executor", "workers", ["fable", "neon", "opus"]),
                                 ("orchestrator", "orchestrator", ["fable", "astra"])):
            change = self.diff(seat, original, draft, (role,))
            self.assertEqual((change.roles, change.switch_orchestrator), ({}, False))
            saved = self.saved(change, seat)
            self.assertEqual(saved, {**seat, "continue_with": {**own, key: names}})
            self.assertFalse(self.diff(saved, original, draft, (role,)))
        # The orchestrator's list waits for the move its pool asks for.
        moving = self.diff(seat, original, {**draft, "orchestrator": "fable"}, ("orchestrator",))
        self.assertRaises(config.Error, self.saved, moving, seat)

    def test_latest_session_marks_differing_at_commit_versus_draft_time(self):
        draft = {**self.original, "workers": ["opus", "astra", "neon"]}
        self.assertTrue(self.diff(self.seat("acme-live"), self.original, draft, ("executor",)))
        self.assertFalse(self.diff(self.seat("acme-live", workers=["opus", "astra", "neon"]),
                                   self.original, draft, ("executor",)))
        self.assertEqual(self.diff(self.seat("acme-live", workers=["opus", "astra", "spark"]),
                                   self.original, draft, ("executor",)).roles,
                         {"executor": {"opus": ["xhigh"], "astra": ["xhigh"], "spark": ["xhigh"], "neon": ["high"]}})
        self.assertFalse(self.diff(self.seat("acme-live", orchestrator="astra"),
                                   {"orchestrator": "fable", "workers": ["opus", "astra"]},
                                   {"orchestrator": "astra", "workers": ["opus", "astra"]}, ("orchestrator",)))


if __name__ == "__main__":
    unittest.main(verbosity=2)

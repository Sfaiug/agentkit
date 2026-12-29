"""Role-change calculation for applying selected draft roles to current sessions, and
saving it.  Offline: uses `Sandbox`'s throwaway HOME, shipped config models or an echo
listing, and no catalog/provider calls or live seats."""

from contextlib import ExitStack
import copy
import itertools
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, current_roles, role_choices, usage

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
        # new seats' settings gave it nothing: all it holds was marked on its own page
        return config.new_session(self.cfg, name, orchestrator, list(workers), {"given": [], **extra})

    def page(self, record, **marks):
        """`record` with `marks` made on its own page."""
        return current_roles.noted(self.cfg, record, {**record, **marks})

    def started(self):
        """A session as new seats' settings started it."""
        return config.new_session(self.cfg, "acme-api", "opus", ["opus", "astra", "neon"],
                                  {"reviewers": ["opus"], "continue_with": {"workers": ["spark", "grok"]}})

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
                         ({"executor": {"opus": ["high", "xhigh"], "astra": ["xhigh"],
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

        # Dropping a model whole removes it at every effort; dropping one effort keeps extra efforts.
        custom = self.seat("acme-custom", workers=["opus", "astra", "spark"], reviewers=["fable"],
                           **{FIELD: {"executor": {"opus": ["xhigh", "high"]}}})
        untick_opus = {**self.original, "workers": ["astra"]}
        unticked = self.diff(custom, self.original, untick_opus, ("executor",))
        self.assertEqual(unticked.roles, {"executor": {"astra": ["xhigh"], "spark": ["xhigh"]}})
        self.assertFalse(self.diff(unticked.with_workers(self.cfg, custom), self.original, untick_opus, ("executor",)))
        drop_one = {**self.original, FIELD: {"executor": {"opus": ["low"]}}}
        kept_extra = self.diff(custom, self.original, drop_one, ("executor",))
        self.assertEqual(kept_extra.roles, {"executor": {"opus": ["high", "low"], "astra": ["xhigh"], "spark": ["xhigh"]}})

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
                self.assertEqual((res.roles, role_choices.marked(self.cfg, applied, role)),
                                 ({role: want}, {name: sorted(levels) for name, levels in want.items()}))
                self.assertFalse(self.diff(applied, orig_a, draft, (role,)))

    def test_orchestrator_switch_pool_expansion_and_exclusions(self):
        orig = {"orchestrator": "fable", "workers": ["opus", "astra"]}
        to_astra = {"orchestrator": "astra", "workers": ["opus", "astra"]}
        fable_seat = self.seat("acme-fable", orchestrator="fable", workers=["opus", "astra", "spark"])
        moved = self.diff(fable_seat, orig, to_astra, ("orchestrator", "executor", "reviewer"))
        self.assertEqual(moved, current_roles.SessionChanges(switch_orchestrator=True))
        self.assertFalse(self.diff({**fable_seat, "orchestrator": "astra"}, orig, to_astra,
                                   ("orchestrator", "executor", "reviewer")))

        # Adding another effort to the orchestrator pool keeps the already-running pair running.
        opus_seat = self.seat("acme-opus", orchestrator="opus")
        pool_draft = {**self.original, FIELD: {"orchestrator": {"opus": ["high", "xhigh"]}}}
        self.assertFalse(self.diff(opus_seat, self.original, pool_draft, ("orchestrator",)))

        # Fallback: ticked main stays alone; ticked running drops back_to; neither moves.
        fallen = {**opus_seat, "orchestrator": "fable", "back_to": "opus"}
        keep_fb = self.diff(fallen, orig, orig, ("orchestrator",))
        self.assertEqual((bool(self.diff(fallen, orig, self.original, ("orchestrator",))),
                          keep_fb, "back_to" in keep_fb.with_workers(self.cfg, fallen)),
                         (False, current_roles.SessionChanges(drop_back_to=True), False))
        for outside, draft in ((fallen, to_astra),
                               ({**opus_seat, "efforts": {"opus": {"effort": "high"}}}, self.original)):
            self.assertEqual(self.diff(outside, orig, draft, ("orchestrator",)),
                             current_roles.SessionChanges(switch_orchestrator=True))
        # A worker-only proposal leaves the orchestrator and its fallback alone.
        builders = self.diff(fallen, orig, {**orig, "workers": ["opus", "astra", "neon"]}, ("executor",))
        kept = builders.with_workers(self.cfg, fallen)
        self.assertEqual((kept["orchestrator"], kept["back_to"], FIELD in kept, kept["workers"]),
                         ("fable", "opus", False, ["opus", "astra", "neon"]))

        # Empty selected orchestrator pool is refused; excluded incomplete roles are ignored.
        incomplete = {"orchestrator": "", "workers": ["opus", "astra", "neon"]}
        for bad_draft, bad_sel in ((incomplete, ("orchestrator",)), (self.original, ("workers",)),
                                   (self.original, "executor")):
            self.assertRaises(config.Error, self.diff, opus_seat, self.original, bad_draft, bad_sel)
        self.assertEqual(self.diff(opus_seat, self.original, incomplete, ("executor",)).roles,
                         {"executor": {"opus": ["xhigh"], "astra": ["xhigh"], "neon": ["high"]}})

    def test_a_ticked_role_carries_its_continue_with(self):
        original = {**self.original, "continue_with": {"workers": ["spark"], "reviewers": ["spark"]}}
        draft = {**self.original, "continue_with": {"orchestrator": ["astra"], "workers": ["neon", "opus"]}}
        own = {"orchestrator": ["fable"], "workers": ["fable", "spark"], "reviewers": ["spark"]}
        seat = self.seat("acme-api", continue_with=own)
        for role, key, names in (("executor", "workers", ["fable", "neon", "opus"]),
                                 ("orchestrator", "orchestrator", ["fable", "astra"])):
            change = self.diff(seat, original, draft, (role,))
            self.assertEqual((change.roles, change.switch_orchestrator), ({}, False))
            saved = change.with_workers(self.cfg, seat)
            self.assertEqual(saved, {**seat, "continue_with": {**own, key: names}, "given": saved["given"]})
            self.assertFalse(self.diff(saved, original, draft, (role,)))
        moving = self.diff(seat, original, {**draft, "orchestrator": "fable"}, ("orchestrator",))
        self.assertEqual((moving.switch_orchestrator, self.diff(
            moving.with_workers(self.cfg, seat), original, {**draft, "orchestrator": "fable"},
            ("orchestrator",))), (True, current_roles.SessionChanges(switch_orchestrator=True)))

    def test_a_record_notes_what_its_own_page_marked(self):
        start, page = self.started(), self.page
        held = [["executor", "opus", "xhigh"], ["executor", "astra", "xhigh"], ["reviewer", "opus", "xhigh"]]
        out = [["executor", "neon", "high"], ["executor", "spark"], ["executor", "grok"]]
        own = page(start, workers=[*start["workers"], "fable"], continue_with={"workers": ["spark", "grok", "sol"]})
        self.assertCountEqual(own["given"], held + out)     # not Fable nor Sol, its own
        self.assertEqual(page(start), start)
        less = page(start, workers=["opus", "astra"], continue_with={})
        again = page(less, workers=start["workers"], continue_with=start["continue_with"])
        self.assertEqual((less["given"], again["given"]), (held, held))     # nor what it took out and put back

    def test_what_new_seats_gave_and_dropped_leaves_and_its_own_page_s_marks_stay(self):
        start, page = self.started(), self.page
        own = page(start, workers=[*start["workers"], "fable"], continue_with={"workers": ["spark", "grok", "sol"]})
        again = page(page(start, workers=["opus", "astra"], continue_with={}),
                     workers=start["workers"], continue_with=start["continue_with"])
        new = {**self.original, "continue_with": {"workers": ["grok"]}}
        for seat, builders, continued in ((start, ["opus", "astra"], ["grok"]),
                                          (own, ["opus", "astra", "fable"], ["grok", "sol"]),
                                          (again, ["opus", "astra", "neon"], ["spark", "grok"])):
            saved = self.diff(seat, new, new, ("executor",)).with_workers(self.cfg, seat)
            self.assertEqual((saved["workers"], saved["continue_with"]["workers"]), (builders, continued))
            self.assertFalse(self.diff(saved, new, new, ("executor",)))
        # Neon, given at high and marked at low on its own page: high alone leaves, until a press takes it out.
        low = page(start, role_choices={"executor": {"neon": ["low", "high"]}})
        saved = self.diff(low, new, new, ("executor",)).with_workers(self.cfg, low)
        self.assertEqual(role_choices.marked(self.cfg, saved, "executor")["neon"], ["low"])
        pressed = self.diff(low, {**new, "workers": start["workers"]}, new, ("executor",)).with_workers(self.cfg, low)
        self.assertEqual(pressed["workers"], ["opus", "astra"])
        # Fable, given by an Apply that found it there, is new seats' settings' own from then on.
        given = self.diff(own, new, {**new, "workers": ["opus", "astra", "fable"]}, ("executor",)).with_workers(self.cfg, own)
        saved = self.diff(given, new, new, ("executor",)).with_workers(self.cfg, given)
        self.assertEqual((given["workers"], saved["workers"], saved["reviewers"]),
                         (["opus", "astra", "fable"], ["opus", "astra"], ["opus"]))

    def applied(self, *builders, **extra):
        """acme-api's builders once an Apply of these, all that new seats' settings hold, is saved."""
        new = {"orchestrator": "opus", "workers": list(builders), **extra}
        config.change_session("acme-api", lambda record, now: current_roles.changes(
            now, record, new, new, ("executor",)).with_workers(now, record))
        return role_choices.marked(config.load(), config.load_session(config.load(), "acme-api"), "executor")

    def test_a_save_while_a_model_is_gone_from_config_notes_it_and_its_stand_in(self):
        page = lambda role, **ticks: config.change_session("acme-api", lambda record, _: {**record, FIELD: {role: ticks}})
        saves = (lambda: page("reviewer", opus=["low"]),
                 lambda: self.applied("opus", continue_with={"workers": ["fable"]}))
        for noted, bare, save in itertools.product((False, True), (False, True), saves):
            with self.subTest(noted=noted, bare=bare, page=save is saves[0]):
                config.save(self.cfg)
                record = config.save_session(self.cfg, "acme-api", "opus", ["opus", "astra"], {"reviewers": ["opus"]})
                if bare:        # as records were before they held efforts
                    config.session_path("acme-api").write_text(json.dumps({**record, "efforts": {}}))
                if noted:
                    page("reviewer", opus=["high"])
                config.save(config.remove_model(config.load(), "astra"))
                save()
                config.add_model(config.load(), self.cfg["models"]["astra"], "Astra")
                self.assertEqual(config.load_session(config.load(), "acme-api")["workers"], ["opus", "astra"])
                self.assertEqual(self.applied("opus"), {"opus": ["xhigh"]})
        config.save_session(self.cfg, "acme-api", "opus", ["astra"], {"reviewers": ["opus"]})
        config.save(config.remove_model(config.load(), "astra"))    # Fable stands in for its one builder
        self.applied("fable", role_choices={"executor": {"fable": ["high", "xhigh"]}})
        self.assertEqual(self.applied("fable"), {"fable": ["xhigh"]})
        page("executor", fable=["low"])                             # marked by hand, so it stays
        self.assertEqual(self.applied("opus"), {"fable": ["low"], "opus": ["xhigh"]})

    def test_a_damaged_note_holds_up_no_session(self):
        draft = {**self.original, "workers": ["opus", "astra", "neon"]}
        for given in ([[]], [None], [[[]]], "damaged"):
            seats = {"acme-api": self.seat("acme-api"), "acme-web": self.seat("acme-web", given=given)}
            proposed, refused = current_roles.batch(self.cfg, seats, seats, self.original, draft, ("executor",))
            self.assertEqual((list(proposed), refused), (list(seats), []))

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

    def test_an_orchestrator_put_back_is_owed_only_where_no_owner_picked_since(self):
        def owed(now, *enters):     # each Enter: new seats' orchestrator, and the session's before and after
            marks = {}
            for new, before, after in enters:
                self.cfg["defaults"] = {**self.original, "orchestrator": new}
                marks = self.pure(current_roles.remembered, self.cfg, "orchestrator",
                                  self.seat("acme-api", before), self.seat("acme-api", after), marks)
            self.cfg["defaults"] = self.original        # Opus again, as the visit began
            return self.pure(current_roles.owed, self.cfg, "orchestrator", self.seat("acme-api", now), marks)
        given = "astra", "opus", "astra"
        for now, enters, want in (
                ("astra", [given], True),
                ("astra", [given, ("opus", "astra", "astra")], True),       # an Enter could not move it
                ("neon", [given], False),
                ("neon", [given, ("neon", "neon", "neon")], False),         # an Enter found it there already
                ("astra", [given, ("opus", "astra", "opus")], False),
                ("neon", [("astra", "opus", "neon")], False)):              # from Apply's own draft
            with self.subTest(now=now, enters=enters):
                self.assertEqual(owed(now, *enters), want)


if __name__ == "__main__":
    unittest.main(verbosity=2)

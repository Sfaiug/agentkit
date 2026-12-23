"""New seats take their own copy of the selected defaults, offline."""

import json
import unittest
from unittest.mock import patch

from test_direct_session_efforts import DirectSessionEfforts, OTHER, PAIR
from agentkit import audit, config, menu
from agentkit.role_choices import FIELD, marked, set_choices

POOL = PAIR | OTHER
TEAM = {"executor": PAIR, "reviewer": PAIR}
ALL = {"orchestrator": POOL, **TEAM}


class RoleChoices(DirectSessionEfforts):
    def selected(self, table=ALL, **fields):
        config.save(self.cfg, {**self.marks, FIELD: table, **fields})
        self.list_models(["high"])
        return config.load()

    def test_preview_save_and_reopen_keep_its_team_and_the_one_pair_it_runs(self):
        later = {"orchestrator": ["three"], "workers": ["two"]}
        cfg = self.selected(continue_with=later)
        extra = {"efforts": {"two": {"effort": "medium"}}, "note": "keep"}
        args = cfg, "fix-api", "two", ["one"], extra
        with patch.object(config, "catalog_held", side_effect=AssertionError), \
                patch.object(config, "load", side_effect=AssertionError):
            preview = config.new_session(*args)
            self.assertFalse(self.seat.exists())
            saved = config.save_session(*args)
            reopened = config.load_session(cfg, "fix-api")
        for record in (preview, saved, reopened):
            self.assertEqual({r: marked(cfg, record, r) for r in config.ROLE_EFFORTS},
                             {"orchestrator": {"two": ["medium"]}, **TEAM})
            self.assertNotIn("reviewers", record)
            self.assertEqual((record["orchestrator"], config.at_efforts(cfg, record)["models"]["two"]["effort"]),
                             ("two", "medium"))
            self.assertEqual((record["continue_with"], record["note"]), (later, "keep"))
        preview[FIELD]["executor"]["one"].clear()
        saved[FIELD]["reviewer"]["one"].clear()
        self.assertEqual((cfg["defaults"][FIELD], reopened[FIELD], json.loads(self.seat.read_text())[FIELD]),
                         (ALL, TEAM, TEAM))

    def test_changes_stay_with_their_seat_or_defaults(self):
        cfg = self.selected()
        config.save_session(cfg, "fix-api", "three", ["one"])
        set_choices("executor", {})
        self.assertEqual(config.load_session(config.load(), "fix-api")[FIELD], TEAM)
        self.assertEqual(config.new_session(cfg, "next", "three", ["one"])[FIELD], TEAM)
        config.update_session("fix-api", role_choices={"reviewer": {}})
        current = config.load()
        self.assertEqual(current["defaults"][FIELD], {"orchestrator": POOL, "reviewer": PAIR})
        self.assertEqual(config.load_session(current, "fix-api")[FIELD], {"executor": PAIR})

    def test_inherit_only_marked_members_of_each_group(self):
        cfg = self.selected({**ALL, "executor": POOL}, reviewers=["one"])
        seat = config.save_session(cfg, "fix-api", "three", ["two", "three"])
        self.assertEqual(seat[FIELD], {"executor": OTHER, "reviewer": PAIR})
        self.assertEqual(marked(cfg, seat, "executor"), {**OTHER, "three": ["high"]})
        self.assertEqual((seat["orchestrator"], marked(cfg, seat, "orchestrator")),
                         ("three", {"three": ["high"]}))
        empty = config.new_session(cfg, "empty", "three", [], {"reviewers": []})
        self.assertEqual((empty["workers"], empty["reviewers"], empty.get(FIELD)), ([], [], None))
        del cfg["models"]["two"]
        limited = config.new_session(cfg, "limited", "three", ["one"])
        self.assertEqual(limited[FIELD], TEAM)

    def test_explicit_roles_replace_only_those_roles_and_require_the_current_listing(self):
        cfg = self.selected()
        args = cfg, "fix-api", "two", ["one"]
        held = {"one": {"effort": "medium", "review_effort": "low"}}
        extra = {"efforts": held, FIELD: {"executor": {"one": ["high"]}, "reviewer": {}}}
        seat = config.save_session(*args, extra)
        # one effort is its plain one, as a run and a step on its page read it
        self.assertEqual((FIELD in seat, seat["efforts"]["one"]), (False, {**held["one"], "exec_effort": "high"}))
        self.assertEqual(marked(cfg, seat, "reviewer"), {"one": ["low"]})
        config.change_session("fix-api", lambda record, _now: {**record, FIELD: {"reviewer": {"one": ["high"]}}})
        self.assertEqual(config.load_session(cfg, "fix-api")["efforts"]["one"]["review_effort"], "high")
        for table in ([], {"executor": PAIR}, {"reviewer": OTHER}, {"orchestrator": None}):
            with self.subTest(table=table):
                self.refused(config.save_session, *args, {**extra, FIELD: table})

    def test_an_older_records_one_tick_is_what_runs_until_a_newer_choice(self):
        config.save(self.cfg)
        config.save_session(self.cfg, "fix-api", "one", ["one"])
        old = {**json.loads(self.seat.read_text()), FIELD: {"executor": {"one": ["low"]}}}
        self.seat.write_text(json.dumps(old))
        cfg = config.load()

        def runs_and_shows(effort):
            seat = config.load_session(cfg, "fix-api")
            self.assertEqual((config.launched_effort(config.run_marks(cfg, seat), "one", "executor"),
                              menu.seat_crew(cfg, seat)[0][0]), (effort, f"Acme One {effort}"))
        runs_and_shows("low")
        self.assertEqual(menu.efforts_saved(cfg, "fix-api", None, [("one", "exec_effort", "medium")]), "")
        runs_and_shows("medium")
        config.change_session("fix-api", lambda record, _now: {**record, "workers": ["one", "two"]})
        runs_and_shows("medium")
        config.update_session("fix-api", role_choices={"executor": {"one": ["xhigh"]}})
        runs_and_shows("xhigh")
        self.assertNotIn(FIELD, json.loads(self.seat.read_text()))

    def test_a_record_holding_no_efforts_keeps_a_step_over_its_one_tick(self):
        cfg = self.selected({"executor": {"one": ["high"]}})
        self.list_models(["high", "xhigh"])
        self.save_seat(workers=["one"])
        old = {**json.loads(self.seat.read_text()), FIELD: {"executor": {"one": ["low"]}}}
        del old["efforts"]
        self.seat.write_text(json.dumps(old))
        config.save_session(cfg, audit.NAME, "one", ["one"])      # own_efforts gives it none
        for name in ("fix-api", audit.NAME):
            with self.subTest(seat=name):
                self.assertEqual(menu.efforts_saved(cfg, name, None, [("one", "exec_effort", "xhigh")]), "")
                self.assertEqual(config.load_session(cfg, name)["efforts"]["one"],
                                 {"effort": "high", "exec_effort": "xhigh"})

    def test_legacy_seats_and_scalar_efforts_stay_sparse(self):
        config.save(self.cfg)
        held = {"one": {"effort": "medium", "exec_effort": "low"}}
        old = config.save_session(self.cfg, "fix-api", "one", ["one"], {"efforts": held})
        self.assertNotIn(FIELD, old)
        cfg = self.selected({"executor": PAIR})
        self.assertEqual(config.load_session(cfg, "fix-api"), old)
        self.assertEqual(marked(cfg, old, "executor"), {"one": ["low"]})
        new = config.new_session(cfg, "next", "one", ["one"], {"efforts": held})
        self.assertEqual((new[FIELD], new["efforts"]), ({"executor": PAIR}, held))
        self.assertEqual(marked(cfg, new, "reviewer"), {"one": ["medium"]})
        self.assertNotIn(FIELD, config.new_session(cfg, "other", "two", ["two"]))


if __name__ == "__main__":
    unittest.main()

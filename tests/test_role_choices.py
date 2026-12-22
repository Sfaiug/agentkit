"""New seats take their own copy of the selected defaults, offline."""

import json
import unittest
from unittest.mock import patch

from test_direct_session_efforts import DirectSessionEfforts, OTHER, PAIR
from agentkit import config
from agentkit.role_choices import FIELD, marked, set_choices

POOL = PAIR | OTHER
ALL = {"orchestrator": POOL, "executor": PAIR, "reviewer": PAIR}


class RoleChoices(DirectSessionEfforts):
    def selected(self, table=ALL, **fields):
        config.save(self.cfg, {**self.marks, FIELD: table, **fields})
        self.list_models(["high"])
        return config.load()

    def test_preview_save_and_reopen_keep_the_pool_and_running_pair_separate(self):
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
            self.assertEqual({r: marked(cfg, record, r) for r in config.ROLE_EFFORTS}, ALL)
            self.assertNotIn("reviewers", record)
            self.assertEqual((record["orchestrator"], config.at_efforts(cfg, record)["models"]["two"]["effort"]),
                             ("two", "medium"))
            self.assertEqual((record["continue_with"], record["note"]), (later, "keep"))
        preview[FIELD]["executor"]["one"].clear()
        saved[FIELD]["orchestrator"]["two"].clear()
        self.assertEqual((cfg["defaults"][FIELD], reopened[FIELD], json.loads(self.seat.read_text())[FIELD]),
                         (ALL, ALL, ALL))

    def test_changes_stay_with_their_seat_or_defaults(self):
        cfg = self.selected()
        config.save_session(cfg, "fix-api", "three", ["one"])
        set_choices("executor", {})
        self.assertEqual(config.load_session(config.load(), "fix-api")[FIELD], ALL)
        self.assertEqual(config.new_session(cfg, "next", "three", ["one"])[FIELD], ALL)
        config.update_session("fix-api", role_choices={"reviewer": {}})
        current = config.load()
        self.assertEqual(current["defaults"][FIELD], {"orchestrator": POOL, "reviewer": PAIR})
        self.assertEqual(config.load_session(current, "fix-api")[FIELD], {"orchestrator": POOL, "executor": PAIR})

    def test_inherit_only_marked_members_of_each_group(self):
        cfg = self.selected({**ALL, "executor": POOL}, reviewers=["one"])
        seat = config.save_session(cfg, "fix-api", "three", ["two", "three"])
        self.assertEqual(seat[FIELD], {"executor": OTHER, "reviewer": PAIR, "orchestrator": POOL})
        self.assertEqual(marked(cfg, seat, "executor"), {**OTHER, "three": ["high"]})
        self.assertEqual((seat["orchestrator"], marked(cfg, seat, "orchestrator")), ("three", POOL))
        empty = config.new_session(cfg, "empty", "three", [], {"reviewers": []})
        self.assertEqual((empty["workers"], empty["reviewers"], empty[FIELD]), ([], [], {"orchestrator": POOL}))
        del cfg["models"]["two"]
        limited = config.new_session(cfg, "limited", "three", ["one"])
        self.assertEqual(limited[FIELD], {**ALL, "orchestrator": PAIR})

    def test_explicit_roles_replace_only_those_roles_and_require_the_current_listing(self):
        cfg = self.selected()
        args = cfg, "fix-api", "two", ["one"]
        held = {"one": {"effort": "medium", "review_effort": "low"}}
        extra = {"efforts": held, FIELD: {"executor": {"one": ["high"]}, "reviewer": {}}}
        seat = config.save_session(*args, extra)
        self.assertEqual(seat[FIELD], {"orchestrator": POOL, "executor": {"one": ["high"]}})
        self.assertEqual((seat["efforts"]["one"], marked(cfg, seat, "reviewer")), (held["one"], {"one": ["low"]}))
        for table in ([], {"executor": PAIR}, {"reviewer": OTHER}, {"orchestrator": None}):
            with self.subTest(table=table):
                self.refused(config.save_session, *args, {**extra, FIELD: table})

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

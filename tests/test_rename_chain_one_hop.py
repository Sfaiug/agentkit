"""A seat renamed any number of times keeps resolving to the name it goes by now.

`ak orch rename` leaves a pointer at the old name, and a seat's title renames it as its
conversation moves on.  Every older name points straight at the newest, so no chain grows
past the renames `config.resolve_session` follows.

Offline: tests/fixtures/sandbox.py's throwaway HOME.
"""

import json
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import config, look, orch


class RenameChainOneHop(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {"cwd": str(self.root)})

    def pointer(self, name):
        return json.loads(config.session_path(name).read_text())

    def test_a_seat_renamed_more_often_than_a_walk_follows_still_resolves(self):
        names = ["fix-api", *(f"fix-api-{n}" for n in range(1, config.RENAME_HOPS + 3))]
        for old, new in zip(names, names[1:]):
            config.rename_session(old, new)
        for name in names[:-1]:
            with self.subTest(name=name):
                self.assertEqual(config.resolve_session(name), names[-1])
                self.assertEqual(self.pointer(name), {"renamed": names[-1]})
        self.assertNotIn("renamed", self.pointer(names[-1]))

    def test_renamed_back_to_its_launch_name_every_other_name_leads_there(self):
        for old, new in (("fix-api", "ship-api"), ("ship-api", "deploy-api"),
                         ("deploy-api", "fix-api")):
            config.rename_session(old, new)
        self.assertNotIn("renamed", self.pointer("fix-api"))
        for name in ("ship-api", "deploy-api"):
            with self.subTest(name=name):
                self.assertEqual(self.pointer(name), {"renamed": "fix-api"})

    def test_a_chain_left_deeper_than_a_walk_follows_recovers_at_the_next_rename(self):
        # what rename_session wrote before this: each old name pointing at the next
        names = ["fix-api", *(f"fix-api-{n}" for n in range(1, config.RENAME_HOPS + 2))]
        config.rename_session("fix-api", names[-1])
        for old, new in zip(names, names[1:]):
            config.session_path(old).write_text(json.dumps({"renamed": new}))
        with self.assertRaises(config.Error):
            config.resolve_session("fix-api")
        config.rename_session(names[-1], "fix-api-next")
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(self.pointer(name), {"renamed": "fix-api-next"})

    def test_another_seats_pointers_stay_as_they_are(self):
        config.save_session(self.cfg, "other-api", "opus", ["opus"], {"cwd": str(self.root)})
        config.rename_session("other-api", "other-api-2")
        config.rename_session("fix-api", "fix-api-2")
        config.rename_session("fix-api-2", "fix-api-3")
        self.assertEqual(self.pointer("other-api"), {"renamed": "other-api-2"})
        self.assertEqual(self.pointer("fix-api"), {"renamed": "fix-api-3"})

    def test_a_historical_name_still_resolves_when_its_record_is_damaged(self):
        config.rename_session("fix-api", "ship-api")
        for damaged in ("null", "[]", '{"renamed":"other-api","created":1}'):
            with self.subTest(damaged=damaged):
                config.session_path("ship-api").write_text(damaged)
                self.assertEqual(config.resolve_session("fix-api"), "ship-api")
                self.assertIn("fix-api", orch.alias_names({"other-api"}))
                with self.assertRaises(config.Error):
                    config.followed_session("fix-api")

    def test_a_repaired_pointer_gives_the_same_name_to_readers_in_a_pass(self):
        config.rename_session("fix-api", "ship-api")
        pointer = config.session_path("fix-api")
        pointer.write_text('{"renamed":"ship-api","created":1}')
        with look.one_look():
            self.assertIsNone(config.session_record("fix-api"))
            pointer.write_text('{"renamed":"ship-api"}')
            self.assertEqual(config.resolve_session("fix-api"), "ship-api")
            self.assertEqual(config.followed_session("fix-api")[0], "ship-api")

    def test_a_mixed_record_can_neither_supply_models_nor_be_rewritten_as_a_pointer(self):
        mixed = {**self.pointer("fix-api"), "renamed": "other-api"}
        config.session_path("fix-api").write_text(json.dumps(mixed))
        with self.assertRaises(config.Error):
            config.load_session(self.cfg, "fix-api", required=False)
        plan = config.plan_path("fix-api-2")
        plan.write_text("- [ ] Send receipts\n")
        with self.assertRaises(config.Error):
            config.rename_session("fix-api", "fix-api-2")
        self.assertTrue(plan.is_file())
        config.rename_session("other-api", "other-api-2")
        self.assertEqual(self.pointer("fix-api"), mixed)


if __name__ == "__main__":
    unittest.main()

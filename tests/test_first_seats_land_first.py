"""`land.line` takes changes launched under a name marked first ahead of the others."""

from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, land, record, update

MEMBERS = {"fix-docs": {}, "mine-red-twice": {"landing_reds": 2}, "mine-red-once": {"landing_reds": 1},
           "mine": {}, "repair-main": {"repair": {"target": "main"}}, "green": {}}


class ANameMarkedFirst(Sandbox):
    def join(self, joined, run, wait, **extra):
        directory = config.RUNS / run
        directory.mkdir()
        record.save_state(directory, {
            "run_id": run, "launched_session": "acme" if run.startswith("mine") else "fix-api",
            "state": "waiting", "waiting_on": {"line": "line", "joined": joined, **wait}, **extra})

    def test_its_changes_go_ahead_of_the_others_not_yet_green(self):
        config.save_session(self.cfg, "acme", "opus", ["opus"])
        for joined, (run, extra) in enumerate(MEMBERS.items()):
            self.join(joined, run, {"land": "tree"} if run == "green" else {}, **extra)

        def order():
            return [directory.name for directory, _ in land.line(Path("line"))]

        self.assertEqual(order(), ["green", "repair-main", *list(MEMBERS)[:4]])
        config.set_seat_first("acme", True)
        config.rename_session("acme", "build")
        first = ["green", "repair-main", "mine-red-once", "mine", "fix-docs", "mine-red-twice"]
        self.assertEqual(order(), first)

        read, renames = config._session_read, [("build", "ship")]

        def renamed_once_read(path):
            found = read(path)
            if renames and path == config.session_path("build"):
                config.rename_session(*renames.pop())
            return found

        # `first_place` follows the name too: the rename must meet the mark's own read
        with patch.object(update, "first_place", return_value=False), \
                patch.object(config, "_session_read", renamed_once_read):
            self.assertEqual(order(), first)
        self.assertFalse(renames)

    def test_its_green_changes_merge_ahead_of_the_others_but_behind_what_they_were_tested_on(self):
        config.save_session(self.cfg, "acme", "opus", ["opus"])
        for joined, (run, after) in enumerate({"docs": {}, "docs-on-it": {"docs": "tree"},
                                               "mine-on-it": {"docs": "tree"}, "mine": {}}.items()):
            self.join(joined, run, {"land": "tree", "after": after})
        for first, order in ((False, ["docs", "mine", "docs-on-it", "mine-on-it"]),
                             (True, ["mine", "docs", "mine-on-it", "docs-on-it"])):
            config.set_seat_first("acme", first)
            self.assertEqual([directory.name for directory, _ in land.line(Path("line"))], order)


if __name__ == "__main__":
    unittest.main()

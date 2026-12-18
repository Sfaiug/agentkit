"""A shared edit can add one early test with the time left after the usual choices."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_delivery_past_edits import BEFORE, NOW, SINCE, blame
from fixtures.live_runs import LiveRuns
from agentkit import deliver, history, land, round_tests, suite_times

LINE = "sh suite.sh"


class EarlyTestLinks(LiveRuns):
    def setUp(self):
        super().setUp()
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {LINE}\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "declare suite")
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.wt = self.run_on("edit", NOW)
        self.edit(self.wt, "api.py", 1, "changed", commit=True)
        self.enterContext(patch.object(round_tests, "_now", return_value=NOW))

    def landed(self, run, *tests, at=SINCE, paths=("api.py",), repo=None):
        history.start_run(run, repo=repo or self.repo, task_files=json.dumps(paths))
        history.update_run(run, merge_sha=run, finished_at=at)
        blame(run, *tests, at=at)

    def chosen(self, times, red=(), **state):
        for name in times:
            (self.wt / name.partition("::")[0]).touch()
        lp = SimpleNamespace(wt=self.wt, scratch=False, upstream="origin/main", base_sha=self.base,
                             state=dict(self.state("edit"), target_sha=self.base, **state))
        with (patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(times))),
              patch.object(land, "red_tests", return_value=red)):
            return round_tests.chosen(lp)

    def test_one_more_by_distinct_merges_then_time_skipping_the_target_red(self):
        self.edit(self.wt, "other.py", 1, "edited test", commit=True)
        self.landed("recent", "recent.py", at=BEFORE)
        self.landed("first", "held.py", "fast.py::a", "costly.py", "cheap.py::a", "cheap.py::b")
        self.landed("second", "held.py", "fast.py::b", "costly.py")
        self.landed("third", "held.py")
        times = {"other.py::case": 1, "recent.py": 2, "held.py": 1, "fast.py": 3,
                 "costly.py": 4, "cheap.py": 1, "limit.py": 20}
        self.assertEqual(self.chosen(times, red=["held.py::case"]),
                         (LINE, ["other.py", "recent.py", "fast.py"]))

    def test_remaining_time_only_even_when_the_older_test_stopped_more_merges(self):
        self.landed("recent", "recent.py", at=BEFORE)
        self.landed("first", "over.py", "fits.py::case")
        self.landed("second", "over.py")
        times = {"limit.py": 40.3, "recent.py": 10.1, "over.py": 30.3, "fits.py::case": 30.2}
        self.assertEqual(self.chosen(times), (LINE, ["recent.py", "fits.py::case"]))
        self.assertEqual(self.chosen({**times, "recent.py": 10.2}), (LINE, ["recent.py"]))

    def test_a_link_and_its_target_are_distinct_runner_names(self):
        (self.wt / "link.py").symlink_to("real.py")
        self.landed("recent", "real.py", at=BEFORE)
        self.landed("older", "link.py")
        times = {"real.py": 1, "link.py": 1, "limit.py": 2}
        self.assertEqual(self.chosen(times), (LINE, ["real.py", "link.py"]))
        self.assertEqual(self.chosen(times, red=["real.py"]), (LINE, ["link.py"]))

    def test_no_repeat_or_replacement_of_a_chosen_file_or_case(self):
        self.landed("recent", "whole.py", "part.py::a", at=BEFORE)
        self.landed("older", "whole.py::b", "part.py::a", "part.py::b", "extra.py")
        times = {"whole.py": 1, "whole.py::b": 1, "part.py::a": 1, "part.py": 1,
                 "extra.py": 3, "limit.py": 5}
        self.assertEqual(self.chosen(times), (LINE, ["part.py::a", "whole.py", "extra.py"]))

    def test_a_shared_test_edit_or_different_spelling_is_no_link(self):
        self.edit(self.wt, "other.py", 1, "edited test", commit=True)
        self.landed("older", "extra.py", paths=("other.py", "./api.py"))
        self.landed("mismatch", "./extra.py", "extra.py#1")
        for file in ("other.py", "./other.py"):
            times = {f"{file}::case": 1, "extra.py": 2}
            self.assertEqual(self.chosen(times), (LINE, [file]))
            self.assertIsNone(self.chosen(times, red=[file]))

    def test_an_untimed_failure_identifies_a_test_only_edit(self):
        self.edit(self.wt, "other.py", 1, "edited test", commit=True)
        self.landed("older", "extra.py", paths=("other.py",))
        times = {"extra.py": 1}
        self.assertEqual(self.chosen(times), (LINE, ["extra.py"]))
        self.assertIsNone(self.chosen(times, red=["other.py::case"]))
        self.landed("recent", "other.py::case", at=BEFORE)
        self.assertIsNone(self.chosen(times))

    def test_a_literal_renamed_path_does_not_cover_a_separate_runner_file(self):
        self.git(self.wt, "mv", "other.py", "smoke.sh::extra")
        self.git(self.wt, "commit", "-qm", "move test")
        times = {"other.py": 1, "smoke.sh": 1}
        self.landed("stop", "smoke.sh", at=BEFORE)
        expected = (LINE, ["smoke.sh::extra", "smoke.sh"])
        self.assertEqual(self.chosen(times), expected)
        with patch.object(round_tests, "_now", return_value=NOW + round_tests.WINDOW):
            self.assertEqual(self.chosen(times), expected)

    def test_moved_test_stays_under_its_new_name_even_with_a_compatibility_link(self):
        self.git(self.wt, "mv", "other.py", "new.py")
        self.git(self.wt, "commit", "-qm", "move test")
        (self.wt / "other.py").symlink_to("new.py")
        self.landed("test-only", "unrelated.py", paths=("new.py",))
        self.landed("older", "other.py", "extra.py")
        times = {"unrelated.py": 1, "other.py": 1, "extra.py": 2}
        self.assertEqual(self.chosen(times), (LINE, ["new.py", "extra.py"]))

    def test_checkout_spelling_for_history(self):
        self.edit(self.wt, "other.py", 1, "edited test", commit=True)
        # `acmé` as the C locale decodes it and the root, recorded as the empty name, then a
        # folder with no UTF-8 spelling, whose writer records no name, and a lossy decode of it.
        # Each failed tests of its own, so a selection shows whose history it read.
        projects = {"escaped": self.root / "acmé".encode().decode("ascii", "surrogateescape"),
                    "root": "/", "unnamed": self.root / "beta\udcff",
                    "replaced": self.root / "acme\ufffd"}
        times = {"other.py": 1, "limit.py": 3}
        for name, repo in projects.items():
            self.landed(f"{name}-recent", f"{name}_recent.py", at=BEFORE, repo=repo)
            self.landed(f"{name}-older", f"{name}_older.py", repo=repo)
            times.update({f"{name}_recent.py": 1, f"{name}_older.py": 1})
        for name in ("escaped", "root"):
            self.assertEqual(self.chosen(times, repo=str(projects[name])),
                             (LINE, ["other.py", f"{name}_recent.py", f"{name}_older.py"]))
        unspelled = str(self.root / "acme\udcff")
        self.assertEqual(self.chosen(times, repo=unspelled), (LINE, ["other.py"]))
        self.assertIsNone(self.chosen(times, red=["other.py"], repo=unspelled))
        # An origin names the delivery lock, never the project whose history is read.
        self.git(self.repo, "remote", "add", "origin", "https://example.invalid/acme.git")
        self.assertEqual(self.chosen(times, repo=str(projects["escaped"])),
                         (LINE, ["other.py", "escaped_recent.py", "escaped_older.py"]))

    def test_escaped_checkout_without_origin_shares_utf8_lock_for_target_reds(self):
        self.edit(self.wt, "other.py", 1, "edited test", commit=True)
        escaped = self.root / "acmé".encode().decode("ascii", "surrogateescape")
        utf8_lock = deliver.merge_lock_path(str(self.root / "acmé"), "origin/main")
        lp = SimpleNamespace(wt=self.wt, scratch=False, upstream="origin/main", base_sha=self.base,
                             state=dict(self.state("edit"), target_sha=self.base, repo=str(escaped)))
        self.assertEqual(deliver.turn_path(lp, "origin/main"), utf8_lock)
        self.assertNotEqual(
            deliver.merge_lock_path(str(self.root / "acme\udcff"), "origin/main"),
            deliver.merge_lock_path(str(self.root / "acme\ufffd"), "origin/main"),
        )
        tree = self.git(self.wt, "rev-parse", f"{self.base}^{{tree}}")
        land.note(utf8_lock, (), "leader", red={tree: {"tests": ["other.py"]}})
        with patch.object(suite_times, "snapshot", return_value=("acme", json.dumps({"other.py": 1}))):
            self.assertIsNone(round_tests.chosen(lp))


if __name__ == "__main__":
    unittest.main()

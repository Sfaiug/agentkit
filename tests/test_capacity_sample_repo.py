"""Memory admission checks the saved checkout without reopening stable branch receipts."""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox, parses
from agentkit import gate, history, look, parsed, record

REAL = "/home/fixture/projects/acme"
SUITE = "/home/.agentkit/tmp/qa/acme"


class CapacitySampleRepo(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))

    def measured(self, name, peak, repo=REAL, state="pass"):
        # Legacy suite rows have the same checkout name as real work.
        history.start_run(name, repo="acme")
        history.finish_run(name, final_state=state, peak_rss_mb=peak)
        return self.ended(name, state=state, repo=repo, branch=f"ak/{name}") / "run.json"

    def sample(self, expected, *opened):
        with parses() as names, patch.object(record, "run_paths", side_effect=AssertionError):
            self.assertEqual(history.recent_peak_rss_mb(), expected)
        self.assertCountEqual(names, opened)

    def test_warm_samples_skip_run_directory_path_objects(self):
        from test_capacity_select_paths import count_paths
        from agentkit import config

        self.measured("one", 200)
        self.measured("two", 400, SUITE)
        with gate.admission(), parses() as opened:
            with count_paths() as made:
                self.assertFalse(history.suite_run("one", "acme"))
                self.assertTrue(history.suite_run("two", "acme"))
            self.assertFalse(any(path.parent == config.RUNS for path in made))
            self.assertTrue(history.suite_run("./two/", "acme"))
            self.assertEqual(opened, [])

    def test_only_possible_suite_paths_need_parsing(self):
        self.measured("done", 200)
        self.measured("failed", 400, state="fail")
        self.measured("nested", 900, SUITE)
        self.measured("smoke", 900, f"./build/{history.SANDBOX_REPO}/")
        with patch.object(history, "Path", wraps=Path) as paths:
            self.sample(300, "done", "failed", "nested", "smoke")
        self.assertFalse({"acme", REAL} & {call.args[0] for call in paths.call_args_list})

    def test_suite_names_still_match_whole_path_components(self):
        for name in (f"{history.SANDBOX_REPO}-copy", f"{history.SANDBOX_REPO}/child",
                     ".agentkit/tmp", "other.agentkit/tmp/acme", ".agentkit/tmp2/acme"):
            self.assertFalse(history.sandbox(name), name)
        for name in (Path(SUITE), Path(history.SANDBOX_REPO), ".agentkit//./tmp/acme"):
            self.assertTrue(history.sandbox(name), name)

    def test_branch_reservation_saves_every_open_and_keeps_the_same_median(self):
        self.measured("done", 200)
        self.measured("failed", 400, state="fail")
        self.measured("suite", 900, SUITE)
        self.ended("unmeasured")
        self.sample(300, "done", "failed", "suite")
        self.assertEqual(record.branches(REAL), {"ak/done", "ak/failed"})
        self.sample(300)
        self.sample(300)

    def test_admission_reuses_whole_receipts_under_the_slot_lock(self):
        self.measured("done", 200)
        path = self.measured("suite", 800, SUITE)
        with gate.admission():
            self.sample(200)
        self.assertEqual(record.branches(REAL), {"ak/done"})
        with gate.admission():
            self.sample(200)
            self.replace(path, SUITE, REAL)
            self.sample(500, "suite")

    def test_unreadable_or_missing_repo_does_not_exclude_a_measurement(self):
        self.measured("broken", 200).write_text("{")
        self.measured("absent", 400).write_text("{}")
        self.measured("invalid", 800, repo=["acme"])
        record.branches(REAL)
        self.sample(400)

    def replace(self, path, before, after):
        # A writer outside this look restores the timestamp.
        stamp = path.stat()
        other = path.with_suffix(".tmp")
        other.write_text(path.read_text().replace(before, after))
        self.assertEqual(other.stat().st_size, stamp.st_size)
        os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        other.replace(path)

    def test_only_the_replaced_receipt_reopens_and_a_lost_receipt_counts_again(self):
        self.measured("stable", 200)
        path = self.measured("moving", 800)
        record.branches(REAL)
        self.replace(path, REAL, SUITE)
        self.sample(200, "moving")
        self.sample(200)
        path.unlink()
        self.sample(500)

    def test_a_transient_read_failure_retries_the_replacement(self):
        path = self.measured("moving", 800)
        record.branches(REAL)
        self.replace(path, REAL, SUITE)
        with patch.object(Path, "open", side_effect=OSError):
            self.sample(800, "moving")
        self.sample(None, "moving")
        self.sample(None)

    def test_the_first_read_in_a_look_keeps_the_whole_sandbox_receipt(self):
        path = self.measured("suite", 900, SUITE)
        original = json.loads(path.read_text())
        record.branches(REAL)
        with look.one_look():
            self.sample(None, "suite")
            self.replace(path, SUITE, REAL)
            self.assertEqual(record.saved(path.parent), original)
            self.sample(None)
        with look.one_look():
            self.sample(900, "suite")


if __name__ == "__main__":
    unittest.main()

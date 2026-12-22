"""A nightly fix seeds its `AK_ONLY` command's CPU and memory from the suite under the same
resolved launch checkout before launch, leaving other fields, stores and differing `# once`
main checkouts alone."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, nightly, record, run, task as taskfile

SUITE = 'cat "$AK_ONLY"'
FALLBACK = (gate.HEAVY_CPUS, gate.HEAVY_MEM_MB)


class NightlyFixCost(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.make_repo("acme", SUITE)
        self.linked = self.root / "linked"
        gitcall.git(self.repo, "worktree", "add", "-q", "-b", "side", str(self.linked), "HEAD")

    def make_repo(self, name, tests):
        origin = self.root / f"{name}.git"
        repo = self.root / name
        gitcall.git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        gitcall.git(self.root, "init", "-q", "-b", "main", str(repo))
        (repo / "AGENTS.md").write_text(f"---\ntests: {tests}\nhealth: none\n---\n# {name}\n")
        gitcall.git(repo, "add", "AGENTS.md")
        gitcall.git(repo, "commit", "-qm", "base", env=gitcall.STAMP)
        gitcall.git(repo, "remote", "add", "origin", str(origin))
        gitcall.git(repo, "push", "-q", "-u", "origin", "main")
        gitcall.git(repo, "remote", "set-head", "origin", "main")
        return repo

    def set_tests(self, repo, tests):
        (repo / "AGENTS.md").write_text(f"---\ntests: {tests}\nhealth: none\n---\n# acme\n")
        gitcall.git(repo, "commit", "-aqm", "tests", env=gitcall.STAMP)
        gitcall.git(repo, "push", "-q", "origin", "main")

    def cost_path(self, command, checkout):
        return gate._suite_cost_path(command, Path(checkout).resolve())

    def task_command(self, checkout, started, names, tests):
        task = nightly._write_task(checkout, started, names, tests)
        _, body, _ = taskfile.parse_task(task)
        return taskfile.split_once(taskfile.done_when(body, task)[0])[0]

    def launch(self, checkout, tests=SUITE, started="night-1", names=("tests/a.py::t1",)):
        seen = {}

        def spawn(run_dir, argv):
            _, body, _ = taskfile.parse_task(run_dir / "task.md")
            cmd, once = taskfile.split_once(taskfile.done_when(body, run_dir / "task.md")[0])
            seen.update(run_dir=run_dir, cmd=cmd, once=once,
                        at_launch=gate.suite_cost(cmd, checkout, run_dir)[1:],
                        landing=gate.suite_cost(cmd, checkout, None)[1:])

        with patch.object(run, "spawn_bg", side_effect=spawn), \
                patch.object(run, "preset_models", return_value=("opus", "astra")):
            nightly._start(checkout, started, list(names), tests)
        return seen

    def test_first_check_and_borrowed_tip_see_measured_cost_only(self):
        source = {"cpus": 1.52, "mem_mb": 957, "quiet": [11, 22],
                  "green_seconds": 300, "green_cpus": 1.4, "green_source": "src"}
        src_path = self.cost_path(SUITE, self.repo)
        gate.write_suite_cost(src_path, source)
        link = self.root / "acme-link"
        link.symlink_to(self.repo)
        seen = self.launch(link)
        self.assertEqual(seen["at_launch"], (1.52, 957))
        borrowed = self.root / "borrowed"
        gitcall.clone_borrowing(self.repo, borrowed)
        self.assertEqual(gate.suite_cost(seen["cmd"], borrowed, seen["run_dir"])[1:], (1.52, 957))
        self.assertEqual(gate.read_suite_cost(self.cost_path(seen["cmd"], self.repo)),
                         {"cpus": 1.52, "mem_mb": 957})
        self.assertEqual(gate.read_suite_cost(src_path), source)

    def test_single_present_measurement_fills_only_that_field(self):
        cases = (
            ("night-cpu", {"cpus": 1.52, "mem_mb": "bad"}, (1.52, gate.HEAVY_MEM_MB), {"cpus": 1.52}),
            ("night-mem", {"cpus": 0, "mem_mb": 957}, (gate.HEAVY_CPUS, 957), {"mem_mb": 957}),
        )
        for started, source, expected, stored in cases:
            with self.subTest(started=started):
                src_path = self.cost_path(SUITE, self.repo)
                src_path.unlink(missing_ok=True)
                gate.write_suite_cost(src_path, source)
                seen = self.launch(self.repo, started=started)
                self.assertEqual(seen["at_launch"], expected)
                self.assertEqual(gate.read_suite_cost(self.cost_path(seen["cmd"], self.repo)), stored)

    def test_existing_destination_prices_and_extra_fields_stay_intact(self):
        gate.write_suite_cost(self.cost_path(SUITE, self.repo),
                              {"cpus": 1.52, "mem_mb": 957, "quiet": [99], "green_seconds": 500})
        cmd = self.task_command(self.repo, "night-keep", ["tests/a.py::t1"], SUITE)
        dest = self.cost_path(cmd, self.repo)
        gate.write_suite_cost(dest, {"cpus": 2.4, "mem_mb": -5, "quiet": [7], "green_seconds": 42})
        seen = self.launch(self.repo, started="night-keep")
        self.assertEqual(seen["at_launch"], (2.4, 957))
        self.assertEqual(gate.read_suite_cost(dest),
                         {"cpus": 2.4, "mem_mb": 957, "quiet": [7], "green_seconds": 42})
        cmd2 = self.task_command(self.repo, "night-both", ["tests/a.py::t1"], SUITE)
        dest2 = self.cost_path(cmd2, self.repo)
        gate.write_suite_cost(dest2, {"cpus": 2.4, "mem_mb": 1200, "quiet": [3]})
        with patch.object(gate, "write_suite_cost", side_effect=AssertionError("unexpected write")):
            seen2 = self.launch(self.repo, started="night-both")
        self.assertEqual(seen2["at_launch"], (2.4, 1200))

    def test_once_seeds_main_checkout_and_skips_when_main_differs(self):
        tests = f"{SUITE} # once"
        self.set_tests(self.repo, tests)
        gate.write_suite_cost(self.cost_path(tests, self.repo), {"cpus": 1.52, "mem_mb": 957})
        gate.write_suite_cost(self.cost_path(tests, self.linked), {"cpus": 1.9, "mem_mb": 800})
        on_main = self.launch(self.repo, tests=tests, started="night-main-once")
        self.assertTrue(on_main["once"])
        self.assertEqual(on_main["landing"], (1.52, 957))
        on_linked = self.launch(self.linked, tests=tests, started="night-linked-once")
        self.assertTrue(on_linked["once"])
        self.assertEqual(on_linked["at_launch"], FALLBACK)
        self.assertEqual(on_linked["landing"], FALLBACK)
        self.assertFalse(self.cost_path(on_linked["cmd"], self.linked).exists())
        self.assertFalse(self.cost_path(on_linked["cmd"], self.repo).exists())

    def test_linked_worktree_uses_only_its_own_price_never_its_parents(self):
        parent_cost = {"cpus": 3.1, "mem_mb": 1800, "quiet": [5]}
        parent_path = self.cost_path(SUITE, self.repo)
        gate.write_suite_cost(parent_path, parent_cost)
        unpriced = self.launch(self.linked, started="night-linked-empty")
        self.assertEqual(unpriced["at_launch"], FALLBACK)
        self.assertFalse(self.cost_path(unpriced["cmd"], self.linked).exists())
        gate.write_suite_cost(self.cost_path(SUITE, self.linked), {"cpus": 1.52, "mem_mb": 957})
        priced = self.launch(self.linked, started="night-linked-own")
        self.assertEqual(priced["at_launch"], (1.52, 957))
        borrowed = self.root / "borrowed-linked"
        gitcall.clone_borrowing(self.linked, borrowed)
        self.assertEqual(gate.suite_cost(priced["cmd"], borrowed, priced["run_dir"])[1:], (1.52, 957))
        self.assertEqual(gate.read_suite_cost(parent_path), parent_cost)
        self.assertFalse(self.cost_path(priced["cmd"], self.repo).exists())

    def test_refusal_write_failure_unknown_inputs_and_stops(self):
        gate.write_suite_cost(self.cost_path(SUITE, self.repo), {"cpus": 1.52, "mem_mb": 957})
        cmd = self.task_command(self.repo, "night-refused", ["tests/a.py::t1"], SUITE)
        with patch.object(run, "launch_refusal", return_value="refused"), \
                self.assertRaises(config.Error):
            self.launch(self.repo, started="night-refused")
        self.assertFalse(self.cost_path(cmd, self.repo).exists())

        with patch.object(gate, "write_suite_cost", side_effect=OSError("disk full")):
            failed = self.launch(self.repo, started="night-io")
        self.assertEqual(failed["at_launch"], FALLBACK)

        loop = self.root / "loop"
        loop.symlink_to(loop)
        for args in ((None, SUITE, self.repo), (SUITE, "", self.repo),
                     ("other", SUITE, None), ("other", SUITE, ""), ("other", SUITE, loop)):
            gate.inherit_suite_cost(*args, exact=True)

        with patch.object(gate, "write_suite_cost", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            self.launch(self.repo, started="night-stop")

        tests = f"{SUITE} # once"
        self.set_tests(self.repo, tests)
        with patch.object(gitcall, "common_dir", side_effect=gitcall.Stopped("timed out")), \
                self.assertRaises(gitcall.Stopped):
            self.launch(self.repo, tests=tests, started="night-git-stop")


if __name__ == "__main__":
    unittest.main()

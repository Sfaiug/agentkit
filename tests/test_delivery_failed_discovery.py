"""A failed checkout lookup cannot grant scratch work, even if the next lookup would succeed."""

from contextlib import chdir
import os
import unittest
from unittest.mock import patch

from test_delivery_project_match import ProjectMatchFixture, SEAT
from agentkit import config, gitcall, job as jobs, record, run


class FailedDiscovery(ProjectMatchFixture):
    def setUp(self):
        super().setUp()
        src = self.alpha / "src"
        src.mkdir()
        self.stack.enter_context(chdir(src))
        self.task = self.write_task("implicit.md", None)
        self.git_config = self.alpha / ".git" / "config"

    def test_repair_after_first_failure_cannot_admit_a_run_or_job(self):
        original = self.git_config.read_bytes()

        def repair(cmd, **kwargs):
            result = gitcall.tool_run(cmd, **kwargs)
            if cmd == ["git", "rev-parse", "--show-toplevel"]:
                lookups.append(result[0])
                self.git_config.write_bytes(original)
            return result

        self.stack.enter_context(patch.object(run, "tool_run", repair))
        for seat in (SEAT, ""):
            os.environ[config.SESSION_ENV] = seat
            for extra in ([], [str(self.o_md), "--in-order"]):
                with self.subTest(seat=seat, job=bool(extra)):
                    self.clear()
                    self.git_config.write_text("[broken\n")
                    lookups = []
                    with self.assertRaisesRegex(config.Error, "repo: none"):
                        run.main([str(self.task), *extra, "--bg"])
                    self.assertEqual(len(lookups), 1)
                    self.assertGreater(lookups[0], 0)
                    self.assertEqual((record.run_dirs(), jobs.job_dirs()), ([], []))
                    run.spawn_bg.assert_not_called()
                    jobs.spawn_job_bg.assert_not_called()

    def test_scratch_is_available_by_choice_or_outside_the_discovery_ceiling(self):
        scratch = self.write_task("scratch.md", "none")
        self.git_config.write_text("[broken\n")
        with self.assertRaisesRegex(config.Error, "repo: none"):
            run.task_repo({}, self.task)
        with patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.alpha)}):
            self.assertIsNone(run.task_repo({}, self.task))
        self.assertEqual(run.main([str(scratch), "--bg"]), 0)
        directory, = record.run_dirs()
        self.assertTrue(record.read_state(directory)["scratch"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

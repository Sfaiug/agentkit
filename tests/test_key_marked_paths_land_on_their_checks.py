"""A change touching only paths its target marks `ak-checks-only` lands on its checks, unreviewed.

Black-box against AK_BIN, fakeadapter's passing reviewer and a bare GitHub origin whose main
marks `shadow/**`: the mark is read on the target, so a change marking its own paths, or one
from a branch marking them for main, is reviewed.
"""

import contextlib
import json
from pathlib import Path
import shlex
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig


CARE = {"run": "parent", "care": "f" * 64, "text": "preserve coverage"}
MARKED_CHANGE = {"write": {"shadow/port.py": "x = 2\n"}, "sh": "git rm -q shadow/old.py"}


class MarkedPaths(unittest.TestCase):
    def stage(self, change, *, from_dev=False, receipt=None):
        home = Home()
        self.addCleanup(home.close)
        home.env.update(AK_NOTIFY_SINK=None,
                        AK_HOST_READINGS=json.dumps({"cpus": 4, "load": 0, "free_mb": 16000}))
        akconfig.write(home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        mark = {".gitattributes": "shadow/** ak-checks-only\n"}
        rig = Rig(home, "widgets", files={**({} if from_dev else mark), "api.py": "x = 1\n",
                                          "shadow/old.py": "x = 1\n"})
        if from_dev:
            rig.branch("dev", mark)
        gh = GitHub(home)
        gh.grant(rig.slug, "WRITE")
        work = {**change, "commit": "the change", "final": "## Summary\nchanged it", "hand_in": [["done"]]}
        fakes = fakeadapter.install(home, claude=work, codex="pass")
        front = {"base": "dev", "target": "main"} if from_dev else None
        run_dir = home.path / ".agentkit/runs/20261217-1200-marked-followup"
        checks = ["true"]
        if receipt and receipt["followup"].get("care"):
            # A care follow-up proves its regression: the change's file is absent on main.
            probe = run_dir / "regression/regression.sh"
            probe.parent.mkdir(parents=True)
            probe.write_text("test -f shadow/port.py\n")
            checks = [f"bash {shlex.quote(str(probe))}"]
        task = taskfile.write(home, rig.path, done_when=checks, front=front)
        if receipt is None:
            done = home.ak("run", str(task), timeout=300)
        else:
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "task.md").write_text(task.read_text())
            (run_dir / "log.txt").touch()
            home.write(run_dir.relative_to(home.path) / "run.json", {
                "run_id": run_dir.name, "state": "interrupted",
                "launch_opts": {"--no-merge": False},
                "workers": ["opus"], "reviewers": ["astra"], **receipt})
            done = home.ak("run", "resume", run_dir.name, timeout=300)
        directory = taskfile.only_run(home)
        state = json.loads((directory / "run.json").read_text())
        return home, gh, fakes, done, directory, state

    def launch(self, change, *, from_dev=False, receipt=None):
        home, gh, fakes, done, directory, state = self.stage(
            change, from_dev=from_dev, receipt=receipt)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertTrue(state["merged"])
        with contextlib.closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db:
            no_review, = db.execute("SELECT no_review FROM runs WHERE run_id=?", (directory.name,)).fetchone()
        if no_review == 0:
            self.assertNotIn("checks_only", state)
        return fakes["codex"].n, no_review, (directory / "result.md").read_text().splitlines(), gh.pr(1)["body"]

    def test_only_marked_paths_merge_with_no_reviewer_turn(self):
        reviews, no_review, result, body = self.launch(MARKED_CHANGE)
        self.assertEqual((reviews, no_review), (0, 1))
        self.assertIn("no review", result)
        self.assertIn("- no review", body.splitlines())

    def test_care_followup_on_marked_paths_gets_reviewed_while_older_followup_uses_checks(self):
        reviews, no_review, result, body = self.launch(
            MARKED_CHANGE, receipt={"followup": CARE, "checks_only": True})
        self.assertEqual((reviews, no_review), (1, 0))
        self.assertIn("rounds: 1 of 3", result)
        self.assertNotIn("- no review", body.splitlines())

        reviews, no_review, result, body = self.launch(
            MARKED_CHANGE, receipt={"followup": {"run": "parent", "text": "fix it"}})
        self.assertEqual((reviews, no_review), (0, 1))
        self.assertIn("no review", result)
        self.assertIn("- no review", body.splitlines())

    def test_care_followup_visibly_refuses_when_review_is_off_even_after_retry(self):
        for name, extra in (("missing_reviewers", {"reviewers": []}),
                            ("no_review_policy", {"policy": {"review_rounds": 0}, "reviewers": ["astra"]})):
            with self.subTest(case=name):
                home, _, fakes, done, directory, state = self.stage(
                    MARKED_CHANGE, receipt={"followup": CARE, "checks_only": True, **extra})
                self.assertNotEqual(done.code, 0)
                self.assertEqual((state["state"], state["verdict"], state["merged"], state["reviewer"]),
                                 ("blocked", "BLOCKED", False, None))
                self.assertNotIn("checks_only", state)
                self.assertEqual(fakes["codex"].n, 0)
                self.assertIn("## Blocked", (directory / "result.md").read_text())
                retry = home.ak("run", "resume", directory.name, timeout=60)
                self.assertNotEqual(retry.code, 0)
                self.assertEqual(fakes["codex"].n, 0)

    def test_a_path_unmarked_on_the_target_gets_its_review(self):
        for change, from_dev in (({"write": {"shadow/port.py": "x = 2\n", "api.py": "x = 2\n"}}, False),
                                 ({"sh": "git mv api.py shadow/api.py"}, False),
                                 ({"write": {" shadow/port.py": "x = 2\n"}}, False),
                                 ({"write": {".gitattributes": "* ak-checks-only\n", "notes.txt": "x\n"}}, False),
                                 ({"write": {"shadow/port.py": "x = 2\n"}}, True)):
            with self.subTest(change=change, from_dev=from_dev):
                reviews, no_review, result, body = self.launch(change, from_dev=from_dev)
                self.assertEqual((reviews, no_review), (1, 0))
                self.assertIn("rounds: 1 of 3", result)
                self.assertNotIn("- no review", body.splitlines())


if __name__ == "__main__":
    unittest.main()

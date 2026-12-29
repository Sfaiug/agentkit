"""A fix run's review starts no further fix runs: follow-ups go one level deep.

The install advances during the first turn. Its merge starts a fix run on the new install,
leaving the seat's plan alone. The fix run itself merges with a follow-up, recorded in its
result without starting another run.
A chain of fix runs, each starting more, would keep a seat's work from ever ending.
Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, from a
seat of akseat.py, against the origin of gitrig.py and the GitHub of fakegh.py, with scripted
harnesses from fakeadapter.py; this test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import REAL_TMUX, Home, rerun_boxed
from fixtures.akinstall import Install
from fixtures.akseat import PLAN_LINE, Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

from test_key_a_follow_up_is_no_plan_line import CHECK, REVIEW, SeatWithExecutors, alive, held, state
from test_key_run_keeps_its_version import AK, notes, wait_for

# failing on the fix run's base and on its commit alike: beside the fix, not caused by it
AGAIN = "grep -qx tight gears.txt"
FIX_REVIEW = {"final": "Another defect beside the fix.", "hand_in": [
    ["follow-up", "gears.txt:1", "loose gear", "it rattles", "--run", AGAIN], ["done"]]}
FIX = {"write": {"sturdy.txt": "ok\n"}, "commit": "make the widget sturdy",
       "final": "## Summary\nsturdy", "hand_in": [["done"]]}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AFixRunStartsNoFixRuns(SeatWithExecutors, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = cls.home = cls.enterClassContext(Home())
        # As in test_key_run_keeps_its_version, each ak logs its commit and arguments.
        install = Install(home)
        cls.noted = home.root / "adapters/noted"
        ak = install.seed / "bin/ak"
        ak.rename(ak.with_name("program"))
        ak.write_text(AK.format(noted=str(cls.noted)))
        ak.chmod(0o755)
        first = install._push("note each step's ak version")
        install.git("fetch", "-q", "origin")
        install.git("reset", "--hard", first)
        cls.rig = Rig(cls.home, "widgets", files={"gears.txt": "loose\n"})
        GitHub(cls.home).grant(cls.rig.slug, "WRITE")
        akconfig.write(cls.home, ["opus", "astra"])
        Seat(cls.home, "acme", cwd=cls.rig.path, record={"reviewers": ["astra"]}, planned=True)
        plan = home.path / ".agentkit/state/plan-acme.md"
        cls.before = plan.read_text()
        moved, go = (home.root / "adapters" / name for name in ("moved", "go"))
        fakes = fakeadapter.install(home, claude=[held(moved, fakeadapter.WORK), held(go, FIX)],
                                    codex=[REVIEW, FIX_REVIEW, "pass"])
        task = taskfile.write(home, cls.rig.path)
        cls.done = home.run(install.ak, "run", task, "--bg", env={"AGENTKIT_SESSION": "acme"},
                            timeout=300)
        assert cls.done.code == 0, cls.done.out + cls.done.err
        cls.addClassCleanup(cls.settle)
        cls.parent_dir = taskfile.only_run(home)
        wait_for(lambda: fakes["claude"].n == 1)
        cls.second = install.advance()
        tick = home.run(install.ak, "watch", timeout=300)
        assert tick.code == 0, tick.out + tick.err
        assert install.head() == cls.second
        moved.touch()
        wait_for(lambda: state(cls.parent_dir).get("finished_at")
                 and not alive(state(cls.parent_dir).get("pid")))
        fix, = state(cls.parent_dir)["followup_runs"]
        cls.fix_dir = cls.parent_dir.parent / fix
        cls.at_merge = plan.read_text()
        cls.started = state(cls.fix_dir)
        go.touch()
        # Only after the process exits have all the runs it might start started.
        cls.ended = wait_for(lambda: state(cls.fix_dir).get("finished_at")
                             and not alive(state(cls.fix_dir).get("pid")))

    def test_a_fix_run_its_merge_starts_launches_on_the_install_moved_since_admission(self):
        launches = [note[0] for note in notes(self.noted)
                    if note[1:] == ["run", str(self.fix_dir / "task.md")]]
        self.assertTrue(launches, notes(self.noted))
        self.assertEqual(set(launches), {self.second}, json.dumps(notes(self.noted), indent=1))

    @classmethod
    def settle(cls):
        # A run still going would outlive this Home, so it ends before the Home goes.
        for run in taskfile.runs(cls.home):
            if alive(state(run).get("pid")):
                cls.home.ak("run", "stop", run.name)

    @classmethod
    def plan(cls):
        """The seat's plan past PLAN_LINE, the line its own launch needed."""
        text = (cls.home.path / ".agentkit/state/plan-acme.md").read_text()
        return text.replace(PLAN_LINE + "\n", "", 1)

    def test_the_task_s_follow_up_gets_its_fix_run(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        parent = state(self.parent_dir)
        self.assertEqual((parent["state"], parent["merged"]), ("pass", True))
        self.assertIsNotNone(self.fix_dir, taskfile.runs(self.home))
        self.assertEqual(parent.get("followup_runs"), [self.fix_dir.name])
        self.assertIn(f"## Done when\n```bash\n{CHECK}\n```",
                      (self.fix_dir / "task.md").read_text())

    def test_the_fix_run_merges_with_its_review_s_follow_up(self):
        self.assertTrue(self.ended, state(self.fix_dir) if self.fix_dir else None)
        fix = state(self.fix_dir)
        self.assertEqual((fix["state"], fix["merged"]), ("pass", True))
        self.assertEqual([item.split(" - ")[0] for item in fix.get("followups") or []],
                         ["gears.txt:1"])
        self.assertIn("sturdy.txt", self.rig.files())

    def test_its_follow_up_writes_no_plan_line_and_starts_no_run(self):
        self.assertTrue(self.ended, state(self.fix_dir) if self.fix_dir else None)
        self.assertEqual(self.plan(), "")
        self.assertEqual(taskfile.runs(self.home), sorted([self.parent_dir, self.fix_dir]))
        self.assertFalse(state(self.fix_dir).get("followup_runs"))

    def test_the_fix_run_s_result_lists_it_and_says_it_starts_no_run(self):
        self.assertTrue(self.ended, state(self.fix_dir) if self.fix_dir else None)
        result = (self.fix_dir / "result.md").read_text()
        listed = result[result.index("## Follow-ups"):]
        self.assertIn("- gears.txt:1 - loose gear - it rattles", listed)
        self.assertIn("A fix run's follow-ups start no run", listed)
        self.assertNotIn("## Fix runs", result)


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()

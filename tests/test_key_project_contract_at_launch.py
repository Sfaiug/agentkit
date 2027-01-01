"""A discovered suite can verify a task while its live check is still missing.

Black-box through AK_BIN: the default tip holds the contract, `none` runs no
command, and a PR can repair an incomplete contract without launching a task.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

NONE = "---\ntests: none\nhealth: none\n---\n# widgets\n"


class ProjectContract(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        fakeadapter.install(self.home, claude="work", codex="pass")

    def project(self, rules):
        rig = Rig(self.home, "widgets", files={"AGENTS.md": rules})
        rig.git("remote", "set-head", "origin", "--auto")
        return rig

    def launch(self, repo, *flags):
        task = taskfile.write(self.home, repo)
        return self.home.ak("run", str(task), *flags, timeout=300)

    def refused(self, done, *keys):
        self.assertEqual(done.code, 2, done.out + done.err)
        self.assertEqual(taskfile.runs(self.home), [])
        self.assertIn("AGENTS.md", done.err)
        for key in keys:
            self.assertIn(f"{key}:", done.err)
        self.assertIn("command", done.err)
        self.assertIn("none", done.err)

    def test_missing_health_is_refused_before_a_run_exists(self):
        rig = self.project("---\ntests: none\n---\n# widgets\n")
        self.refused(self.launch(rig.path), "health")

    def test_only_discovery_can_defer_health(self):
        rig = self.project(NONE)
        script = "#!/bin/sh\ntest -f .keep\n"
        for line in ("tests: none", "tests: sh test.sh", "tests:"):
            rig.commit({"test.sh": script, "AGENTS.md": f"---\n{line}\n---\n"})
            self.refused(self.launch(rig.path), "health")
        rig.commit({"AGENTS.md": None, "scripts/test.sh": script})
        self.refused(self.launch(rig.path), "tests", "health")

    def first_change(self, permission, *, broken=False):
        self.home.env.pop("AK_NOTIFY_SINK")  # keep check history
        self.home.env.pop("AK_MAX_RUNS")
        self.home.env["AK_HOST_READINGS"] = json.dumps({"cpus": 4, "load": 0, "free_mb": 16000})
        rig = self.project(NONE)
        tip = rig.commit({"AGENTS.md": None, "scripts/test.sh": "#!/bin/sh\ntest ! -f broken.txt\n"})
        gh = GitHub(self.home)
        gh.grant(rig.slug, permission)
        edits = {"broken.txt": "bad\n"} if broken else {"AGENTS.md": NONE}
        edits.update(fakeadapter.WORK["write"])
        fakes = fakeadapter.install(self.home, claude=[{**fakeadapter.WORK, "write": edits}, "blocked"],
                                    codex="pass")
        done = self.launch(rig.path)
        self.assertEqual(done.code, 1, done.out + done.err)
        directory = taskfile.only_run(self.home)
        state = json.loads((directory / "run.json").read_text())
        self.assertEqual(state["round_summaries"][0]["verdict"], "PASS")
        self.assertEqual(state["state"], "blocked")
        self.assertFalse(any(state.get(k) for k in ("pr", "pushed", "merged", "live_at", "deployed")))
        self.assertEqual((rig.branches(), rig.head(), gh.prs()), (["main"], tip, []))
        self.assertFalse(any(args[:2] == ["repo", "fork"] for _, args in gh.asked()))
        suite = "sh scripts/test.sh"
        if permission == "WRITE":
            with closing(sqlite3.connect(directory.parent.parent / "history.db")) as db:
                exits = db.execute("SELECT exit FROM checks WHERE run_id=? AND kind='landing' AND command=?",
                                   (directory.name, suite))
                self.assertIn((int(broken),), list(exits))
        else:
            self.assertIn(f"$ {suite}\n[exit 0]", (directory / "final-check.log").read_text())
        if broken:
            self.assertEqual([call["role"] for call in fakes["claude"].runs()], ["executor", "fixer"])
            return
        checked = state["final_check"]
        self.assertEqual((checked["where"], checked["suite"], checked["outcome"]), ("landing", suite, "passed"))
        self.assertIn("health:", state["error"])
        self.assertIn("final check: passed at landing", (directory / "result.md").read_text())

    def test_discovered_suite_passes_before_a_push_is_blocked(self):
        self.first_change("WRITE")

    def test_discovered_suite_passes_before_a_fork_is_blocked(self):
        self.first_change("READ")

    def test_broken_first_change_goes_to_the_landing_fixer(self):
        self.first_change("WRITE", broken=True)

    def release(self, permission):
        rules = "---\ntests: true\nusers: none\n---\nSuite-Passed-Tree\n"
        rig = self.project(rules)
        rig.git("push", "origin", "main:release")
        main = rig.commit({"AGENTS.md": NONE})
        gh = GitHub(self.home, login="beta")
        gh.grant(rig.slug, permission)
        task = taskfile.write(self.home, rig.path, front={"base": "release", "target": "release"})
        done = self.home.ak("run", str(task), timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        state = json.loads((taskfile.only_run(self.home) / "run.json").read_text())
        self.assertEqual((state["state"], state["merged"]), ("pass", permission == "WRITE"))
        self.assertEqual(rig.head(), main)
        self.assertEqual([pr["baseRefName"] for pr in gh.prs()], ["release"])
        self.assertEqual("retry.txt" in rig.files("release"), permission == "WRITE")

    def test_a_release_predating_the_health_declaration_can_merge(self):
        self.release("WRITE")

    def test_a_release_predating_the_health_declaration_can_receive_a_fork_pr(self):
        self.release("READ")

    def test_missing_tests_is_refused_even_with_anyway(self):
        rig = self.project("---\nhealth: none\n---\n# widgets\n")
        self.refused(self.launch(rig.path, "--anyway", "--bg"), "tests")

    def test_a_job_refuses_before_allocating_any_of_its_runs(self):
        rig = self.project("---\ntests: none\n---\n")
        tasks = [taskfile.write(self.home, rig.path, name=name) for name in ("api", "web")]
        done = self.home.ak("run", *map(str, tasks), "--bg")
        self.refused(done, "health")

    def test_missing_agents_is_refused(self):
        rig = self.project(NONE)
        rig.git("rm", "AGENTS.md")
        rig.commit({}, "remove rules")
        self.refused(self.launch(rig.path), "tests", "health")

    def test_body_lines_and_empty_values_do_not_declare_commands(self):
        rig = self.project("---\ntests: \nhealth: \n---\ntests: none\nhealth: none\n")
        self.refused(self.launch(rig.path), "tests", "health")

    def test_local_rules_do_not_supply_a_line_missing_on_the_default_tip(self):
        rig = self.project("---\ntests: none\n---\n# widgets\n")
        rig.git("checkout", "-qb", "local")
        rig.commit({"AGENTS.md": NONE}, push=False)
        rig.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.refused(self.launch(rig.path), "health")

    def test_none_merges_without_a_suite_or_a_health_command(self):
        rig = self.project(NONE)
        GitHub(self.home)
        self.home.fake("none", '#!/bin/sh\ntouch "$HOME/none-ran"\nexit 23\n')
        # The checkout cannot replace the target's explicit absence of a suite.
        (rig.path / "AGENTS.md").write_text("---\ntests: false\nhealth: false\n---\n")
        done = self.launch(rig.path)
        self.assertEqual(done.code, 0, done.out + done.err)
        state = json.loads((taskfile.only_run(self.home) / "run.json").read_text())
        self.assertEqual((state.get("verdict"), state.get("merged")), ("PASS", True))
        self.assertIn("retry.txt", rig.files())
        self.assertFalse((state.get("health") or {}).get("command"))
        self.assertFalse((self.home.path / "none-ran").exists())
        checked = state["final_check"]
        self.assertEqual((checked["outcome"], checked["suite"]), ("passed", None))
        self.assertEqual(rig.origin("log", "-1", "--format=%b", "main"), "* add retry.txt")

    def test_uncached_default_is_resolved_for_tasks_and_jobs(self):
        rig = self.project(NONE)
        for count in (1, 2):
            with self.subTest(tasks=count):
                rig.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
                tasks = [taskfile.write(self.home, rig.path, name=f"task-{count}-{n}")
                         for n in range(count)]
                done = self.home.ak("run", *map(str, tasks), "--no-merge", timeout=300)
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertEqual(rig.git("symbolic-ref", "refs/remotes/origin/HEAD"),
                                 "refs/remotes/origin/main")

    def test_uncached_default_applies_the_round_budget_before_launch(self):
        akconfig.write(self.home, ["opus", "astra"], settings={"review_rounds": 5})
        rig = self.project("---\ntests: none\nhealth: none\nreview_rounds: 2\n---\n")
        for flags, front in ((("--rounds", "3"), {}), ((), {"rounds": 3})):
            for count in (1, 2):
                with self.subTest(flags=flags, tasks=count):
                    rig.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
                    tasks = [taskfile.write(self.home, rig.path, name=f"limit-{n}", front=front)
                             for n in range(count)]
                    done = self.home.ak("run", *map(str, tasks), *flags, "--no-merge", "--bg", timeout=30)
                    self.assertEqual(done.code, 2, done.out + done.err)
                    self.assertEqual(taskfile.runs(self.home), [])

    def test_a_review_pr_can_add_the_missing_line(self):
        rig = self.project("---\ntests: none\n---\n# widgets\n")
        gh = GitHub(self.home)
        rig.branch("add-health", {"AGENTS.md": NONE})
        url = gh.open_pr(rig, "add-health", author="other-dev")
        done = self.home.ak("run", "--review-pr", url, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        state = json.loads((taskfile.only_run(self.home) / "run.json").read_text())
        self.assertEqual((state.get("verdict"), state.get("review_posted")), ("PASS", True))

    def test_a_scratch_task_has_no_project_contract(self):
        done = self.launch("none")
        self.assertEqual(done.code, 0, done.out + done.err)
        state = json.loads((taskfile.only_run(self.home) / "run.json").read_text())
        self.assertEqual((state.get("verdict"), state.get("scratch")), ("PASS", True))


if __name__ == "__main__":
    unittest.main()

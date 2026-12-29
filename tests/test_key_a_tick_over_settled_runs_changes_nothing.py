"""A tick over a home whose runs are all settled leaves every run, seat and checkout as it was.

A live Claude seat at its prompt, its plan with nothing open, has a checkout of a repository its
GitHub account owns, with no pull request open, and five run records, each
ended and handed back: one passed and merged, one failed with its rounds spent, one the owner
stopped, one ended not needed and one passed with `--no-merge`.  After each of three ticks: the
tick exited 0; every run's record and result.md are as they were, byte for byte, but for what
the first tick keeps on a record once (`kept`); nothing was typed into the seat; no run, review
or seat started; GitHub's state stayed the same and every gh call exited 0; and the checkout
keeps its refs and work tree.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, each tick in the box `home.tick()` builds, on a project from gitrig.py
with the GitHub of fakegh.py, the seat of akseat.py and harnesses of fakeadapter.py.
"""

import json
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

SEAT = {"AGENTKIT_SESSION": "acme"}

# A refused or interrupted call can leave GitHub unchanged: null records its start.
GH_EXITS = """#!/bin/sh
printf 'null\\n' >>{log}
(
{delegate}
)
code=$?
printf '%s\\n' "$code" >>{log}
exit "$code"
"""


def settled(case, title, state, file=None, **fields):
    """Keep local worktrees for the failed and unmerged work, just as a run does."""
    run = f"20261104-1000-{title}"
    now = time.time()
    record = {"run_id": run, "title": title, "state": state, "repo": str(case.rig.path),
              "launched_session": case.seat.name, "started_at": now - 600, "finished_at": now,
              "pid": 99999999, "process_identity": None, "reported": True,
              "silence_minutes": 20, "ceiling_hours": 6, "handed_back": now, **fields}
    if file:
        branch = f"ak/{title}"
        head = case.rig.branch(branch, {f"{file}.txt": file}, push=bool(fields.get("merged")))
        record.update(branch=branch, verdict=state.upper(), executor="opus", reviewer="astra",
                      review=case.rig.review(head, state.upper()),
                      round_summaries=[{"round": n + 1, "verdict": state.upper()}
                                       for n in range(fields.get("rounds", 1))])
        if fields.get("merged"):
            url = case.gh.open_pr(case.rig, branch)
            done = case.home.run("gh", "pr", "merge", url, "--squash", "--delete-branch", cwd=case.rig.path)
            assert done.code == 0, done.out + done.err
            case.rig.git("branch", "-D", branch)
            record.update(pr=url, health={}, deployed=None)
        else:
            tree = case.home.path / ".agentkit/wt" / run
            case.rig.git("worktree", "add", "-q", str(tree), branch)
            record.update(worktree=str(tree))
    case.home.write(f".agentkit/runs/{run}/run.json", record)
    case.home.write(f".agentkit/runs/{run}/result.md", f"# {title}\n\n{state}\n")
    return run


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class SettledRuns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home(outside_tmp=True)
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus", "astra"])
        cls.fakes = fakeadapter.install(home, claude="work", codex="pass")
        cls.gh = GitHub(home)
        cls.rig = Rig(home, "app")
        cls.seat = Seat(home, "acme", cwd=cls.rig.path, record={"workers": ["opus", "astra"]},
                        planned=("true",))
        cls.seat_says("orch", "project", str(cls.rig.path))
        settled(cls, "add-retry-file", "fail", "retry", rounds=3)
        settled(cls, "fix-the-docs", "not_needed")
        settled(cls, "add-web-file", "pass", "web", no_merge=True)
        settled(cls, "hold-it", "stopped")
        home.write(".agentkit/state/plan-acme.md", "")
        cls.seat_says("plan", "add", "the api file is in", "--check", "test -f api.txt")
        settled(cls, "add-api-file", "pass", "api", merged=True)
        # the seat's plan, read, ticks its one line: the merge proved it
        cls.seat_says("plan")
        # the checkout has fetched since, which forgot the merged branch origin deleted
        cls.rig.git("fetch", "-q", "--prune")
        delegate = (home.bin / "gh").read_text().split("\n", 1)[1]
        home.fake("gh", GH_EXITS.format(delegate=delegate,
                                        log=shlex.quote(str(home.log("gh-exits")))))
        cls.before, cls.ticks, cls.worlds = cls.world(), [], []
        for _ in range(3):
            cls.ticks.append(home.tick())
            cls.worlds.append(cls.world())

    @classmethod
    def seat_says(cls, *args):
        done = cls.home.ak(*args, env=SEAT, cwd=cls.rig.path)
        assert done.code == 0, done.out + done.err

    @classmethod
    def world(cls):
        home, rig = cls.home, cls.rig
        return {
            "runs": {run.name: {name: (run / name).read_bytes()
                                for name in ("run.json", "result.md")}
                     for run in taskfile.runs(home)},
            "typed": cls.seat.typed(),
            "turns": {harness: fake.n for harness, fake in cls.fakes.items()},
            "seats": home.tmux("list-sessions", "-F", "#{session_name}").out.split(),
            "github": json.loads(cls.gh.file.read_text()),
            "gh-exits": home.calls("gh-exits"),
            "branches": [where("for-each-ref", "--format=%(refname) %(objectname)")
                         for where in (rig.git, rig.origin)],
            "tree": (rig.git("rev-parse", "HEAD"), rig.git("status", "--porcelain", "-uall"),
                     rig.git("worktree", "list", "--porcelain")),
        }

    def test_every_tick_exits_0(self):
        for done in self.ticks:
            self.assertEqual(done.code, 0, done.out + done.err)

    def test_the_runs_are_the_five_endings(self):
        states = sorted((json.loads(files["run.json"])["state"], name.split("-", 2)[2])
                        for name, files in self.before["runs"].items())
        self.assertEqual(states, [("fail", "add-retry-file"), ("not_needed", "fix-the-docs"),
                                  ("pass", "add-api-file"), ("pass", "add-web-file"),
                                  ("stopped", "hold-it")])
        self.assertEqual(("api.txt" in self.rig.files(), "web.txt" in self.rig.files()),
                         (True, False))

    def test_every_run_s_record_and_result_stay_byte_for_byte(self):
        first = self.worlds[0]["runs"]
        self.assertEqual(first.keys(), self.before["runs"].keys())
        for name, files in self.before["runs"].items():
            record = json.loads(files["run.json"])
            kept = self.kept(dict(record))
            self.assertEqual(json.loads(first[name]["run.json"]), kept, name)
            if kept == record:
                self.assertEqual(first[name]["run.json"], files["run.json"], name)
            self.assertEqual(first[name]["result.md"], files["result.md"], name)
        for tick, world in enumerate(self.worlds[1:], 2):
            self.assertEqual(world["runs"], first, f"tick {tick}")

    def kept(self, record):
        """What the first tick keeps on a run's record, once, as Python's does: a merged run's
        merge commit, and on a run that passed or failed, the loop it swept for what that loop
        left running, where the loop did not."""
        if record.get("merged"):
            record["merge_sha"] = self.rig.head()
        if record["state"] in ("pass", "fail"):
            record.setdefault("tree_stopped", [record["pid"], record["process_identity"]])
        return record

    def test_nothing_is_typed_and_no_run_review_or_seat_starts(self):
        for tick, world in enumerate(self.worlds, 1):
            for part in ("typed", "turns", "seats"):
                self.assertEqual(world[part], self.before[part], f"{part}, tick {tick}")

    def test_github_stays_the_same_and_refuses_no_call(self):
        self.assertTrue(self.worlds[-1]["gh-exits"], "no tick asked GitHub anything")
        for tick, world in enumerate(self.worlds, 1):
            self.assertEqual(world["github"], self.before["github"], f"tick {tick}")
            calls = world["gh-exits"]
            # Every start needs a zero exit, in any order for concurrent calls.
            self.assertCountEqual(calls, [None, 0] * calls.count(None), f"tick {tick}")

    def test_the_checkout_keeps_its_branches_and_work_tree(self):
        for tick, world in enumerate(self.worlds, 1):
            for part in ("branches", "tree"):
                self.assertEqual(world[part], self.before[part], f"{part}, tick {tick}")


if __name__ == "__main__":
    unittest.main()

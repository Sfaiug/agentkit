"""A seat's own pull request under review, offline.

A real repository with the PR branch and a bare remote the run pushes to, which is what
GitHub reports as the PR's head; GitHub itself, the reviewer, the fixer, seats and processes
are fakes.  The fixer adopts the next of the commits prepared on the PR branch, so each fix is
a known head; a test that wants another fix overrides `fix`.
"""

from contextlib import ExitStack, nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from fixtures.akseat import plan_line
from fixtures.hand_in import submitting
from fixtures.landing import landing
from fixtures.sandbox import SHM
from agentkit import (box, config, deliver, gate, gc, gitcall, hand_in, handback, host, orch, plan,
                      run, status, turns, watch, worker)
from agentkit import record

URL = "https://github.com/acme/widget/pull/7"
BRANCH = "fix-api"


def end_runs_going():
    """Every run not ended yet ends, as a launch beside one going on the PR is refused: in
    error, not stopped, as a test may go on to review the fixture's own run."""
    for earlier in record.run_dirs():
        if (record.read_state(earlier) or {"state": "pass"})["state"] not in record.ENDED:
            with record.record(earlier) as state:
                state["state"] = "error"


class OwnPr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Build the bare remote and prepared commits once per class; each test gets an isolated copy.
        tpl = tempfile.TemporaryDirectory(prefix=".ak-test-own-pr-tpl-", dir=SHM)
        cls.addClassCleanup(tpl.cleanup)
        root = Path(tpl.name)
        cls._template_remote = root / "origin.git"
        cls._template_repo = root / "acme"
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main",
                        str(cls._template_remote)], check=True, env=env)
        cls._template_repo.mkdir()
        def git(*args):
            return subprocess.run(["git", "-C", str(cls._template_repo), *args], check=True,
                                  capture_output=True, text=True, env=env).stdout.strip()
        git("init", "-q", "-b", "main")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@localhost")
        git("remote", "add", "origin", str(cls._template_remote))
        (cls._template_repo / "AGENTS.md").write_text(
            "---\nusers: real\ntests: test -f fence.txt\nhealth: none\n---\nSuite-Passed-Tree\n# acme\n")
        (cls._template_repo / "fence.txt").write_text("base\n")
        git("add", ".")
        git("commit", "-qm", "Base")
        git("push", "-q", "origin", "main")
        git("symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        git("checkout", "-qb", BRANCH)
        cls._template_heads = []
        for n in range(1, 5):
            (cls._template_repo / "fence.txt").write_text(f"fix {n}\n" * (5000 if n > 1 else 1))
            git("commit", "-qam", f"Fix {n}")
            cls._template_heads.append(git("rev-parse", "HEAD"))
        git("push", "-q", "origin", f"{cls._template_heads[0]}:refs/heads/{BRANCH}")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-own-pr-", dir=SHM)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "fix-api",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_DISCORD_WEBHOOK": "off",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "NO_COLOR": "1",
            "AK_PICK_DRAW": ""}))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        config.ensure_dirs()
        self.cfg = config.load()
        config.save_session(self.cfg, "fix-api", "opus", ["opus", "astra"])
        self.remote = self.root / "origin.git"
        self.repo = self.root / "acme"
        shutil.copytree(self._template_remote, self.remote)
        shutil.copytree(self._template_repo, self.repo)
        cfg_path = self.repo / ".git/config"
        cfg_path.write_text(cfg_path.read_text().replace(
            str(self._template_remote), str(self.remote)))
        self.heads = list(self._template_heads)
        self.pr = {"state": "OPEN", "title": "Mend the fence", "author": "owner",
                   "baseRefName": "main", "body": "Fix the fence"}
        self.run_dir = config.RUNS / "own-pr-rounds"
        self.run_dir.mkdir()
        (self.run_dir / "log.txt").touch()
        # Seats are fakes here: never spawn tmux to refresh a nonexistent bar.
        self.stack.enter_context(patch.object(handback, "redress_seat"))
        self.stack.enter_context(patch.object(run, "redress_seat"))
        run.capture_launch(self.run_dir, {"--review-pr": URL})
        self.prompts, self.fixes, self.notices, self.events, self.merges = [], [], [], [], []
        self.reviewers, self.fix_names, self.sessions = [], [], []
        self.fix_summary = "## Summary\nFixed."
        self.verdicts = []
        for name, value in (("viewer_login", "owner"), ("checkout_for", self.repo),
                            ("fetch", (0, "")),
                            ("collect_usage", {}), ("checks", (True, "")),
                            ("process_active", True), ("scope_alive", None),
                            ("host_status_line", "fixture host")):
            self.stack.enter_context(patch.object(record if name == "process_active" else
                                                gate if name == "host_status_line" else
                                                status if name == "scope_alive" else run,
                                                name, return_value=value))
        self.stack.enter_context(patch.object(gc, "disk_pressure", return_value=False))
        self.stack.enter_context(patch.object(run, "pr_view", side_effect=self.view))
        self.stack.enter_context(patch.object(run, "gh_json", side_effect=self.gh_json))
        self.stack.enter_context(patch.object(deliver, "gh_json", side_effect=self.gh_json))
        self.stack.enter_context(patch.object(deliver, "checks", return_value=(True, "")))
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=self.gh))
        self.stack.enter_context(patch.object(deliver, "join_line", side_effect=lambda lp, _upstream, deliver:
                                             landing(lp, deliver=deliver)))
        self.stack.enter_context(patch.object(deliver, "merge_lock", side_effect=lambda *a, **k: nullcontext()))
        self.stack.enter_context(patch.object(worker, "call", side_effect=submitting(self.reviewer)))
        self.stack.enter_context(patch.object(run, "execute", side_effect=self.fixer))
        self.stack.enter_context(patch.object(handback, "launcher_world", side_effect=lambda *a, **k: nullcontext(True)))
        self.stack.enter_context(patch.object(orch, "find", return_value={"name": "fix-api"}))
        self.stack.enter_context(patch.object(watch, "type_at_prompt", side_effect=self.tell))
        self.stack.enter_context(patch.object(host, "frozen_cgroup", return_value=None))
        self.stack.enter_context(patch.object(watch, "step_for_run", return_value=("none", "no child", None, [])))
        self.kill = self.stack.enter_context(patch.object(watch, "kill_tree"))
        self.resume = self.stack.enter_context(patch.object(watch, "launch_resume"))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def remote_head(self):
        """The PR's head as GitHub would report it: what the remote branch holds."""
        ref = self.remote / "refs/heads" / BRANCH
        if ref.is_file():
            sha = ref.read_text().strip()
            if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha):
                return sha
        return subprocess.run(["git", "-C", str(self.remote), "rev-parse", BRANCH], check=True,
                              capture_output=True, text=True).stdout.strip()

    def hand_push(self, n):
        """The seat pushes one of the prepared commits by hand."""
        self.git("push", "-q", "--force", "origin", f"{self.heads[n]}:refs/heads/{BRANCH}")

    def view(self, _url, **_kw):
        return {**self.pr, "headRefOid": self.remote_head()}

    def gh(self, cwd, *args, **_kw):
        if args[:2] == ("pr", "merge"):
            self.merges.append(args)
        if args[0] == "api":
            self.events.append(args[args.index("-f") + 3])
        return 0, ""

    def gh_json(self, _cwd, *args, **_kw):
        if args[:4] == ("api", "--hostname", "github.com", "repos/acme/widget/pulls/7"):
            return {"state": self.pr["state"].lower(), "merged": self.pr["state"] == "MERGED",
                    "body": self.pr["body"],
                    "head": {"sha": self.remote_head(), "ref": BRANCH,
                             "repo": {"clone_url": str(self.remote)}},
                    "base": {"ref": "main"}}, ""
        return self.view(URL), ""

    def tell(self, seat, line, *args, **_kw):
        self.notices.append(line)
        return True

    def reviewer(self, cfg, name, body, workspace, out_dir, role, session, **_kw):
        self.prompts.append(body)
        self.reviewers.append(name)
        self.sessions.append(session)
        n = len(self.prompts)
        self.assertLessEqual(n, len(self.verdicts), "reviewed a head twice")
        self.assertEqual(run.git(workspace, "rev-parse", "HEAD"), self.remote_head())
        verdict = self.verdicts[n - 1]
        text = (f"## Findings\n- fence.txt:1 - defect {n} - wrong edge outcome\n"
                if verdict == "FAIL" else "## Findings\n- none\n") + f"VERDICT: {verdict}\n"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "final.md").write_text(text)
        return 0, text, f"review-{n}", False

    def fix(self, lp):
        """What the fixer leaves in the checkout: the next prepared commit, by default, on the
        reviewed head it was given."""
        self.assertEqual(run.git(lp.wt, "rev-parse", "HEAD"), lp.state["head_sha"])
        run.git(lp.wt, "reset", "--hard", self.heads[len(self.fixes)])

    def fixer(self, lp, role, text, name):
        """The turn as execute() records it: its directory opened before the work, closed after."""
        self.assertEqual(role, "fixer")
        self.assertEqual(record.read_state(self.run_dir)["state"], "running")
        self.fix_names.append(name)
        out = turns.free_dir(lp, name)
        out.mkdir(parents=True)
        (out / hand_in.FILE).write_text(json.dumps(
            {"kind": "turn", "workspace": str(lp.wt), "role": role, "findings": []}) + "\n")
        self.fixes.append(text)
        self.fix(lp)                    # may raise: the host cut the turn off
        with (out / hand_in.FILE).open("a") as handle:
            handle.write(json.dumps({"kind": "done"}) + "\n")
        (out / "final.md").write_text(self.fix_summary)
        return self.fix_summary

    def review(self, verdicts):
        self.verdicts = verdicts
        return run.review_pr(self.cfg, self.run_dir, URL,
                             {"--review": None, "--review-pr": URL}, lambda _: None)

    def launch(self):
        """(the refusal, how many background runs started, the new run's record)."""
        end_runs_going()
        before = set(config.RUNS.iterdir())
        with patch.object(run, "spawn_bg", return_value=0) as spawned, \
                patch.object(gate, "wait_for_slot", side_effect=AssertionError("waited for a slot")):
            try:
                run.review_pr_main(self.cfg, {"--review-pr": URL, "--review": None},
                                   {"--bg": True}, ["--review-pr", URL, "--bg"], None)
                why = None
            except config.Error as refused:
                why = str(refused)
        launched = (set(config.RUNS.iterdir()) - before).pop()
        return why, spawned.call_count, record.read_state(launched)


class FullHost(OwnPr):
    """The host's one slot taken by the fixture's own review run, alive and on another PR, as
    one going on this PR would refuse a review launch itself; the seat's plan has the line its
    tasks' check names."""
    def setUp(self):
        super().setUp()
        self.assertEqual(record.read_state(self.run_dir)["state"], "running")
        with record.record(self.run_dir) as held:
            held["review_pr"] = URL.replace("/pull/7", "/pull/8")
        self.stack.enter_context(patch.dict(os.environ, {"AK_MAX_RUNS": "1"}))
        self.stack.enter_context(patch.object(box, "check"))
        plan.write("fix-api", [plan_line("test -f fence.txt")])

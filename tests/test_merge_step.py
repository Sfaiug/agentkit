"""The merge step never ends a run that passed review.  Entirely offline.

Real throwaway git repos under a temp dir with a bare `origin`; no network, no real
harness.  Fixers are stubs that either resolve the conflict and finish the rebase or do
nothing at all, the reviewer is a stub verdict, and `gh` is a stub that can lose the race
to a merge to the target.
"""

from contextlib import ExitStack, contextmanager, nullcontext
import json
import os
import resource
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.akbin import rerun_on_tmpfs
from fixtures.hand_in import submitting
from fixtures.landing import landing
from agentkit import config, deliver as delivery, gate, gc, gitcall, handback, host, land, notify, roundloop, run, transitions, usage, watch
from agentkit import turns as model_turns     # `turns` is a list in the tests below
from agentkit import record

REAL_DONE_WHEN = gate.run_done_when
URL = "https://github.com/fixture/repo/pull/7"
BASE_RACE = ("GraphQL: Base branch was modified. Review and try the merge again. "
             "(mergePullRequest)")
HEAD_RACE = ("GraphQL: Head branch was modified. Review and try the merge again. "
             "(mergePullRequest)")
NOT_YET = "GraphQL: Pull Request is not mergeable (mergePullRequest)"
GITHUB_504 = ('non-200 OK status code: 504 Gateway Timeout body: "{\\"message\\": \\"We '
              "couldn't respond to your request in time. Sorry about that. Please try "
              'resubmitting your request and contact us if the problem persists.\\"}"')
IN_PROGRESS = "GraphQL: Merge already in progress (mergePullRequest)"


def on_github(repo, state="open", head="f" * 40, base="main", mergeable=True):
    """GitHub's REST answer for the fixture PR, `state` open, closed or merged: an open one's
    head is what git reads off ak/test in `repo`, a closed one's the `head` GitHub kept."""
    return json.dumps({"state": "open" if state == "open" else "closed", "merged": state == "merged",
                       "mergeable": mergeable, "base": {"ref": base},
                       "head": {"sha": head, "ref": "ak/test", "repo": {"clone_url": str(repo)}}})


def make_repos(root, name="origin.git"):
    """A bare origin, an owner clone that moves it, and a work clone on ak/test."""
    remote = root / name
    remote.parent.mkdir(parents=True, exist_ok=True)
    run.git(root, "init", "--bare", "--initial-branch=main", str(remote))
    owner = root / "owner"
    run.git(root, "clone", str(remote), str(owner))
    for cwd in (owner,):
        run.git(cwd, "config", "user.name", "fixture")
        run.git(cwd, "config", "user.email", "fixture@localhost")
    (owner / "base.txt").write_text("base\n")
    (owner / "AGENTS.md").write_text("---\ntests: none\nhealth: none\n---\n")
    run.git(owner, "add", ".")
    run.git(owner, "commit", "-m", "base")
    run.git(owner, "push", "origin", "main")
    wt = root / "wt"
    run.git(root, "clone", str(remote), str(wt))
    run.git(wt, "config", "user.name", "fixture")
    run.git(wt, "config", "user.email", "fixture@localhost")
    run.git(wt, "checkout", "-b", "ak/test")
    (wt / "work.txt").write_text("work\n")
    run.git(wt, "add", ".")
    run.git(wt, "commit", "-m", "work")
    return remote, owner, wt


def conflict(owner, wt):
    """`shared` changed on both sides, so the next rebase of ak/test stops on it."""
    (wt / "shared").write_text("branch intent\n")
    run.git(wt, "add", ".")
    run.git(wt, "commit", "-m", "branch shared")
    (owner / "shared").write_text("base\n")
    run.git(owner, "add", ".")
    run.git(owner, "commit", "-m", "base shared")
    run.git(owner, "push", "origin", "main")
    (owner / "shared").write_text("target intent\n")
    run.git(owner, "add", ".")
    run.git(owner, "commit", "-m", "target intent")
    run.git(owner, "push", "origin", "main")


def resolve(wt):
    """What a conflict fixer does: keep both sides' intent and finish the rebase."""
    (wt / "shared").write_text("both intents\n")
    run.git(wt, "add", "shared")
    subprocess.check_call(["git", "-C", wt, "-c", "core.editor=true", "rebase", "--continue"])
    return "## Summary\nResolved both sides."


def make_loop(root, wt, rounds=3, spent=1, cfg=None):
    """A run that passed review on its last recorded round, `spent` of `rounds`."""
    run_dir = root / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "log.txt").touch()
    head = run.git(wt, "rev-parse", "HEAD")
    tree = run.git(wt, "rev-parse", "HEAD^{tree}")
    base_sha = run.git(wt, "rev-parse", "origin/main^{commit}")
    lines = []

    def log(msg):
        line = f"[00:00:00] {msg}"
        lines.append(line)
        print(line, flush=True)
        with (run_dir / "log.txt").open("a") as fh:
            fh.write(line + "\n")

    cfg = cfg or config.load()
    executor_provider, reviewer_provider = run.review_providers(cfg, "opus", "astra")
    state = {
        "run_id": "merge-step-test", "title": "merge step", "state": "running",
        "verdict": "PASS",
        "review": {"executor": "opus", "executor_provider": executor_provider, "reviewer": "astra",
                   "reviewer_provider": reviewer_provider, "returncode": 0, "verdict": "PASS",
                   "done_when": True, "head_sha": head, "tree_sha": tree},
        "round_summaries": [{"round": n, "verdict": "PASS", "done_when": True,
                             "summary": "work", "head_sha": head, "tree_sha": tree}
                            for n in range(1, spent + 1)],
        "rounds": rounds, "base": "origin/main", "target": "origin/main",
        "base_sha": base_sha, "branch": "ak/test", "worktree": str(wt),
        "repo": str(wt), "executor": "opus", "reviewer": "astra",
        "merge_method": "squash", "merged": False, "merge_failed": False,
        "merge_note": None, "findings": "", "delivery_sha": head,
    }
    record.save_state(run_dir, state)
    lp = run.Loop(cfg, run_dir, state, {}, log, wt, "body", ["true"], "context")
    return lp, run_dir, lines


class MergeStep(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-merge-step-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "AGENTKIT_SESSION": "",
            "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "",
            "AGENTKIT_TMUX_SOCKET": "agentkit-test"}))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        config.ensure_dirs()
        self.stack.enter_context(patch.object(land, "start_line"))
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        def checks(cmds, wt, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            return True, "$ true\n[exit 0]\n"

        self.stack.enter_context(patch.object(gate, "run_done_when", side_effect=checks))
        self.stack.enter_context(patch.object(model_turns, "call_retrying", side_effect=submitting(self.review_call)))
        # every failing gate here is the branch's own: the target is green, so the
        # red-target probe never parks (tests/test_red_target.py covers a red tip)
        self.stack.enter_context(patch.object(roundloop, "target_fails", return_value=False))

    def review_call(self, cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
        self.assertIn(role, ("reviewer", "reviewer-pr"))
        answer = "VERDICT: PASS\n\n## Findings\n- none\n"
        out.mkdir(parents=True)
        (out / "final.md").write_text(answer)
        return 0, answer, session, False

    def log_text(self, run_dir):
        return (run_dir / "log.txt").read_text()

    def test_linked_merge_in_a_utf8_repo_under_the_c_locale(self):
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        repo = wt.rename(self.root / os.fsdecode(b"acme-\xc3\xa9"))
        run.git(repo, "fetch", "origin")
        linked = self.root / "linked"
        run.git(repo, "worktree", "add", "--detach", str(linked), "HEAD")
        self.assertEqual(run.git_out(linked, "merge", "origin/main")[0], 1)
        run.git(linked, "rev-parse", "--verify", "MERGE_HEAD")
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        subprocess.run([sys.executable, "-B", "-c", """
import sys
from agentkit import gitcall
assert sys.getfilesystemencoding() == "ascii"
assert gitcall.in_progress(sys.argv[1], "merge")
assert not gitcall.in_progress(sys.argv[2], "merge")
""", linked, repo], cwd=REPO, env=env, check=True)

    def test_a_conflict_round_does_not_consume_the_budget(self):
        # a run that passed at 2 of 2 -- the round budget is spent by the task's own
        # rounds -- meets a conflicted rebase at the merge: the conflict round runs
        # anyway and none of it is spent from a budget that is not its own
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=2, spent=2)

        def fixer(lp2, role, text, name):
            return resolve(wt)

        with patch.object(roundloop, "execute", side_effect=fixer):
            self.assertTrue(run.integrate(lp, "origin/main"))
        state = record.read_state(run_dir)
        self.assertEqual(len(state["round_summaries"]), 2)   # still 2 of 2
        self.assertEqual(state["rounds"], 2)
        self.assertTrue(roundloop.current_review(lp))
        self.assertNotIn("round budget", self.log_text(run_dir))

    def test_three_conflict_rounds_park_waiting(self):
        # no fixer finishes the conflicted rebase: three conflict rounds work it, and
        # the run parks `waiting` with the reason rather than ending FAIL -- the tick
        # retries it after the next merge to the branch it waits on
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(self.root, wt)
        turns = []

        def fixer(lp2, role, text, name):
            turns.append(name)
            return "## Summary\nCould not resolve."

        with patch.object(roundloop, "execute", side_effect=fixer):
            self.assertFalse(run.integrate(lp, "origin/main"))
        self.assertEqual(turns, ["rebase-fixer"] * 3)
        state = record.read_state(run_dir)
        self.assertEqual(state["state"], "waiting")
        self.assertNotEqual(state["verdict"], "FAIL")
        self.assertEqual(state["waiting_on"]["ref"], "origin/main")
        self.assertTrue(state["waiting_on"]["sha"])
        self.assertIn("did not finish the rebase of origin/main", state["merge_note"])
        self.assertFalse(state["merge_failed"])
        self.assertEqual(len(state["round_summaries"]), 1)   # no conflict round counted
        self.assertFalse(gitcall.in_progress(wt, "rebase"))

    def test_final_check_runs_and_reuses_the_linked_checkout_under_a_sibling_pin(self):
        _, owner, sibling = make_repos(self.root)
        wt = self.root / "linked"
        run.git(sibling, "branch", "-m", "other")
        run.git(sibling, "worktree", "add", "-b", "ak/test", str(wt))
        run.git(wt, "commit", "--allow-empty", "-qm", "reviewed")
        lp, directory, _ = make_loop(self.root, wt)
        head = lp.state["review"]["head_sha"]
        parent = run.git(sibling, "rev-parse", "HEAD")
        run.git(wt, "replace", head, parent)
        (owner / "extra").write_text("alternate\n")
        blob = run.git(owner, "hash-object", "-w", "extra")
        (owner / "base.txt").write_text("advance\n")
        run.git(owner, "commit", "-am", "advance")
        run.git(owner, "push", "origin", "main")
        run.git(wt, "fetch", "origin")
        tip = run.git(wt, "rev-parse", "origin/main")
        run.git(wt, "replace", tip, lp.base_sha)
        lp.every = ["echo light-$(git rev-parse HEAD)"]
        lp.once = ["echo heavy-$(git rev-parse HEAD)-$(git rev-parse HEAD^) && git config acme.check "
                   f"&& git cat-file blob {blob} && git -C ../owner rev-parse --show-toplevel"]
        with patch.dict(os.environ, GIT_DIR=str(sibling / ".git"), GIT_WORK_TREE=str(sibling),
                        GIT_ALTERNATE_OBJECT_DIRECTORIES=str(owner / ".git/objects"),
                        GIT_INDEX_FILE=str(owner / ".git/index"), GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0="acme.check", GIT_CONFIG_VALUE_0="kept"), \
                patch.object(delivery, "prioritize"):
            before = dict(os.environ)
            with patch.object(gate, "run_done_when", REAL_DONE_WHEN):
                self.assertTrue(roundloop.final_check(lp, "origin/main"))
            self.assertTrue(roundloop.final_check(lp, "origin/main"))
            gate.run_done_when.assert_not_called()
            graft = sibling / ".git/info/grafts"
            graft.write_text(f"{head} {tip}\n")
            self.assertRaisesRegex(config.Error, "grafts", roundloop.integrate, lp, "origin/main")
            graft.unlink()
            self.assertTrue(roundloop.integrate(lp, "origin/main"))
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(gitcall.tool_env()["GIT_DIR"], before["GIT_DIR"])
        self.assertTrue(roundloop.integrated(wt, tip))
        self.assertEqual((wt / "base.txt").read_text(), "advance\n")
        self.assertEqual((sibling / "base.txt").read_text(), "base\n")
        passed = record.read_state(directory)["final_check"]
        self.assertEqual((passed["outcome"], passed["sha"]), ("passed", head))
        (sibling / ".git/info/grafts").write_text(head + "\n")
        with self.assertRaisesRegex(config.Error, "grafts"):
            roundloop.final_check(lp, "origin/main")
        (sibling / ".git/info/grafts").unlink()
        (gitcall.git_dir(wt) / "gitdir").write_text(f"{sibling}/.git\n")
        with self.assertRaisesRegex(config.Error, "not registered"):
            roundloop.final_check(lp, "origin/main")
        self.assertEqual(run.git(sibling, "rev-parse", "HEAD"), parent)
        log = (directory / "final-check.log").read_text().splitlines()
        self.assertIn(f"light-{head}", log)
        self.assertEqual(log[-4:], [f"heavy-{head}-{parent}", "kept", "alternate", str(owner)])

    def test_final_check_stops_when_git_loses_the_root(self):
        _, _, wt = make_repos(self.root)
        lp, directory, _ = make_loop(self.root, wt)
        lp.every = ['git config core.worktree "$PWD/../owner"']
        lp.once = ["touch heavy"]
        with patch.dict(os.environ, GIT_DIR=".git", GIT_WORK_TREE="."), \
                patch.object(gate, "run_done_when", REAL_DONE_WHEN):
            with self.assertRaisesRegex(config.Error, "core.worktree"):
                roundloop.final_check(lp, "origin/main")
            self.assertFalse((wt / "heavy").exists())
            with patch.object(gate, "run_done_when") as check:
                with self.assertRaisesRegex(config.Error, "core.worktree"):
                    roundloop.final_check(lp, "origin/main")
                check.assert_not_called()
        self.assertFalse(record.read_state(directory).get("final_check"))

    def test_final_check_verifies_the_root_again_at_worker_launch(self):
        _, owner, wt = make_repos(self.root)
        lp, _, _ = make_loop(self.root, wt)
        lp.every, lp.once = ["touch light"], ["true"]

        def redirect(message):
            if message.startswith("check runs here:"):
                run.git(wt, "config", "core.worktree", str(owner))

        with patch.object(lp, "log", redirect), patch.object(gate, "run_done_when", REAL_DONE_WHEN):
            with self.assertRaisesRegex(config.Error, "core.worktree"):
                roundloop.final_check(lp, "origin/main")
        self.assertFalse((wt / "light").exists())

    def test_final_check_cannot_save_a_pass_after_a_late_edit(self):
        _, _, wt = make_repos(self.root)
        lp, directory, _ = make_loop(self.root, wt)
        lp.once = ["true"]

        def edit(message):
            if message == "final check: all passed":
                (wt / "work.txt").write_text("other work\n")

        with patch.object(lp, "log", edit), self.assertRaisesRegex(config.Error, "Checkout changed"):
            roundloop.final_check(lp, "origin/main")
        self.assertFalse(record.read_state(directory).get("final_check"))

    def test_final_check_refuses_a_graft_added_while_waiting_to_publish(self):
        _, _, wt = make_repos(self.root)
        lp, directory, _ = make_loop(self.root, wt)
        lp.once = ["true"]
        acquire = record.recovery_lock

        @contextmanager
        def lock(*args, **kw):
            with acquire(*args, **kw):
                if (lp.state.get("final_check") or {}).get("outcome") == "passed":
                    (wt / ".git/info/grafts").write_text(lp.state["review"]["head_sha"] + "\n")
                yield

        with patch.object(record, "recovery_lock", lock), self.assertRaisesRegex(config.Error, "grafts"):
            roundloop.final_check(lp, "origin/main")
        for state in (lp.state, record.read_state(directory)):
            self.assertFalse(state.get("final_check"))
            self.assertNotIn("passed_head_sha", state["review"])

    def test_final_check_stops_when_shared_history_becomes_shallow(self):
        _, _, sibling = make_repos(self.root)
        wt = self.root / "linked"
        run.git(sibling, "worktree", "add", "--detach", str(wt))
        lp, directory, _ = make_loop(self.root, wt)
        lp.every, lp.once = ["git fetch --depth=1 . HEAD"], ["touch heavy"]
        with patch.object(gate, "run_done_when", REAL_DONE_WHEN), \
                self.assertRaisesRegex(config.Error, "Git checkout changed"):
            roundloop.final_check(lp, "origin/main")
        self.assertTrue((sibling / ".git/shallow").is_file())
        self.assertFalse((wt / "heavy").exists())
        self.assertFalse(record.read_state(directory).get("final_check"))

    def test_final_check_rejects_tracked_and_index_edits_at_every_boundary(self):
        hide = "git update-index --assume-unchanged work.txt && echo debug > work.txt"
        index_only = "echo debug > work.txt && git add work.txt && git show HEAD:work.txt > work.txt"
        cases = (
            ("light-undone-by-heavy", "echo debug > work.txt",
             "touch ran_heavy && grep -x debug work.txt && git restore work.txt", False, False),
            ("hidden-before", "touch ran_light && grep -x debug work.txt",
             "touch ran_heavy && grep -x debug work.txt", False, False),
            ("hidden-between", hide, "touch ran_heavy && grep -x debug work.txt", False, False),
            ("mode-between", "git config core.fileMode false && chmod +x work.txt",
             "touch ran_heavy && test -x work.txt", False, False),
            ("index-between", index_only,
             "touch ran_heavy && git show :work.txt | grep -x debug", False, False),
            ("skip-between", "git update-index --skip-worktree work.txt && rm work.txt",
             "touch ran_heavy && test ! -e work.txt", False, False),
            ("ita-between", "touch generated.txt && git add -N generated.txt && rm generated.txt",
             "git ls-files --error-unmatch generated.txt && touch ran_heavy", False, False),
            ("ita-empty-between", "git rm -q --cached py.typed && git add -N py.typed",
             "test -z \"$(git ls-tree $(git write-tree) -- py.typed)\" && touch ran_heavy",
             False, False),
            ("hook-between", "printf local > work.txt",
             "grep -qx local work.txt && touch ran_heavy", False, False),
            ("stat-cache-between", "cp -p test.cfg work.txt",
             "grep -qx test work.txt && touch ran_heavy", False, False),
            ("sparse-later", "git sparse-checkout set --no-cone '!*'",
             "touch ran_heavy && test ! -e work.txt", False, False),
            ("hidden-after", "grep -x work work.txt", hide, True, False),
            ("index-after", "grep -x work work.txt", index_only, True, False),
            ("dirty-reuse", "grep -x work work.txt", "grep -x work work.txt", False, True),
        )
        for name, light, heavy, runs_heavy, reused in cases:
            with self.subTest(case=name):
                case_root = self.root / name
                _, _, wt = make_repos(case_root)
                if name == "sparse-later":
                    (wt / "omit").mkdir()
                    (wt / "omit/thing").write_text("sparse\n")
                    run.git(wt, "add", "omit/thing")
                    run.git(wt, "commit", "-qm", "add omitted")
                    run.git(wt, "sparse-checkout", "set", "--cone", "sub")
                    self.assertFalse((wt / "omit/thing").exists())
                if name == "ita-empty-between":
                    (wt / "py.typed").touch()
                    run.git(wt, "add", "py.typed")
                    run.git(wt, "commit", "-qm", "add empty marker")
                if name == "hook-between":
                    hook = wt / ".git/hooks/post-index-change"
                    hook.write_text("#!/bin/sh\nif test \"$1\" = 1 && ! git ls-files -v work.txt "
                                    "| grep -q '^S '; then git update-index --skip-worktree "
                                    "work.txt; fi\n")
                    hook.chmod(0o755)
                if name == "stat-cache-between":
                    run.git(wt, "config", "core.trustctime", "false")
                    (wt / "test.cfg").write_text("test\n")
                    for file in ("work.txt", "test.cfg"):
                        os.utime(wt / file, (1600000000, 1600000000))
                    run.git(wt, "update-index", "--refresh")
                lp, run_dir, _ = make_loop(case_root, wt)
                lp.every, lp.once = [light], [heavy]
                with patch.object(gate, "run_done_when", REAL_DONE_WHEN), \
                        patch.object(roundloop, "fix_final_check", return_value=False), \
                        patch.object(delivery, "prioritize"), \
                        patch.object(delivery, "restore_weight"):
                    if reused:
                        self.assertTrue(roundloop.final_check(lp, "origin/main"))
                        lp.every, lp.once = ["touch ran_light"], ["touch ran_heavy"]
                    if name in ("hidden-before", "dirty-reuse"):
                        run.git(wt, "update-index", "--assume-unchanged", "work.txt")
                        (wt / "work.txt").write_text("debug\n")
                    self.assertFalse(roundloop.final_check(lp, "origin/main"))
                receipt = record.read_state(run_dir).get("final_check") or {}
                self.assertEqual(receipt.get("outcome"), "failed")
                self.assertIn("Checkout changed during the final check",
                              (run_dir / "final-check.log").read_text())
                if not runs_heavy:
                    self.assertFalse((wt / "ran_heavy").exists())
                if name in ("hidden-before", "dirty-reuse"):
                    self.assertFalse((wt / "ran_light").exists())

        # An edit during suite retiming must also be rejected before accepting a pass.
        retime_root = self.root / "edit-during-retiming"
        _, _, wt = make_repos(retime_root)
        lp, run_dir, _ = make_loop(retime_root, wt)
        lp.every, lp.once = [], ["sh checks.sh"]

        def edit_while_timing(*_args, **_kw):
            (wt / "work.txt").write_text("pending\n")
            return ""

        with patch.object(roundloop.suite_times, "refusal", side_effect=edit_while_timing), \
                patch.object(roundloop, "fix_final_check", return_value=False), \
                patch.object(delivery, "restore_weight"):
            self.assertFalse(roundloop.final_check(lp, "origin/main"))
        self.assertEqual(record.read_state(run_dir)["final_check"]["outcome"], "failed")

        # Rejecting a dirty sparse-index submodule must preserve its staged-only index entry.
        sub_root = self.root / "sparse-sub-staged"
        _, owner, wt = make_repos(sub_root)
        for folder in ("src", "docs"):
            (owner / folder).mkdir()
            (owner / folder / "data").write_text("v1\n")
        run.git(owner, "add", ".")
        run.git(owner, "commit", "-qm", "add package")
        run.git(wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(owner), "lib")
        run.git(wt, "commit", "-qm", "lib")
        sub = wt / "lib"
        run.git(sub, "sparse-checkout", "set", "--cone", "--sparse-index", "src")
        (sub / "src/data").write_text("staged only\n")
        run.git(sub, "add", "src/data")
        (sub / "src/data").write_text("v1\n")
        (sub / "src/new").touch()
        run.git(sub, "add", "-N", "src/new")
        lp, _, _ = make_loop(sub_root, wt)
        lp.once = ["true"]
        with patch.object(roundloop, "fix_final_check", return_value=False), \
                patch.object(delivery, "restore_weight"):
            self.assertFalse(roundloop.final_check(lp, "origin/main"))
        self.assertEqual(run.git_out(sub, "show", ":src/data"), (0, "staged only"))

    def test_final_check_allows_clean_sparse_separate_ignored_and_recovers(self):
        for kind in ("clean", "sparse", "linked", "separate-git-dir", "gitfile", "symlink", "ignored"):
            with self.subTest(kind=kind):
                case_root = self.root / kind
                remote, _, base_wt = make_repos(case_root)
                wt = base_wt
                if kind == "sparse":
                    (wt / "omit").mkdir()
                    (wt / "omit/thing").write_text("sparse\n")
                    run.git(wt, "add", "omit/thing")
                    run.git(wt, "commit", "-qm", "add omitted")
                    run.git(wt, "sparse-checkout", "set", "--cone", "sub")
                    self.assertFalse((wt / "omit/thing").exists())
                elif kind == "linked":
                    wt = case_root / "linked"
                    run.git(base_wt, "worktree", "add", "--detach", str(wt), "HEAD")
                elif kind in ("gitfile", "symlink"):
                    storage = case_root / "acme.git"
                    run.git(wt, "init", "--separate-git-dir", str(storage))
                    if kind == "symlink":
                        (wt / ".git").unlink()
                        (wt / ".git").symlink_to(storage)
                elif kind == "separate-git-dir":
                    wt = case_root / "separate"
                    run.git(case_root, "clone", "--separate-git-dir", str(case_root / "sep.git"),
                            str(remote), str(wt))
                    run.git(wt, "checkout", "-q", "-b", "ak/test")
                    (wt / "work.txt").write_text("work\n")
                    run.git(wt, "add", "work.txt")
                    run.git(wt, "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                            "commit", "-qm", "work")
                lp, run_dir, _ = make_loop(case_root, wt)
                if kind == "ignored":
                    lp.every, lp.once = ["echo build > unrelated"], ["test -s unrelated"]
                else:
                    lp.every, lp.once = ["grep -x work work.txt"], ["grep -x work work.txt"]
                with patch.object(gate, "run_done_when", REAL_DONE_WHEN), \
                        patch.object(delivery, "prioritize"), \
                        patch.object(delivery, "restore_weight"):
                    self.assertTrue(roundloop.final_check(lp, "origin/main"))
                with patch.object(gate, "run_done_when", side_effect=AssertionError("re-ran")):
                    self.assertTrue(roundloop.final_check(lp, "origin/main"))
                self.assertEqual(record.read_state(run_dir)["final_check"]["outcome"], "passed")

        # Normal failure recovery: a light edit stops heavy, then the fixer cleans up and passes.
        rec_root = self.root / "recover"
        _, _, wt = make_repos(rec_root)
        lp, run_dir, _ = make_loop(rec_root, wt)
        lp.every = ["test -f cleaned.txt || echo debug > work.txt"]
        lp.once = ["touch ran_heavy && grep -x work work.txt"]

        def fixer(lp2, role, text, name):
            self.assertEqual(name, "final-fixer")
            self.assertIn("Checkout changed during the final check", text)
            self.assertFalse((wt / "ran_heavy").exists())
            lp2.round_dir.mkdir(parents=True, exist_ok=True)
            run.git(wt, "restore", "work.txt")
            run.git(wt, "merge", "--ff-only", "origin/main")  # a repair can still commit after a merge
            (wt / "cleaned.txt").write_text("ok\n")
            run.git(wt, "add", "cleaned.txt")
            run.git(wt, "commit", "-qm", "stop editing tracked file")
            return "## Summary\nRestored work.txt."

        with patch.object(gate, "run_done_when", REAL_DONE_WHEN), \
                patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(delivery, "prioritize"), \
                patch.object(delivery, "restore_weight"):
            self.assertTrue(roundloop.final_check(lp, "origin/main"))
        self.assertTrue((wt / "ran_heavy").exists())
        self.assertEqual(record.read_state(run_dir)["final_check"]["outcome"], "passed")

    def test_final_check_noop_skips_index_scan_and_propagates_stopped(self):
        _, _, wt = make_repos(self.root)
        lp, _, _ = make_loop(self.root, wt)
        lp.once = []
        with patch.object(land, "_absent_sparse", side_effect=AssertionError("scanned index")), \
                patch.object(land, "_clean_checkout", side_effect=AssertionError("checked clean")):
            self.assertTrue(roundloop.final_check(lp, "origin/main"))

        lp.state["target_sha"] = lp.base_sha
        with patch.object(gitcall, "git", side_effect=gitcall.Stopped("git timed out")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(lp, "origin/main")
        lp.once = ["true"]
        with patch.object(land, "_absent_sparse", side_effect=gitcall.Stopped("ls-files stopped")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(lp, "origin/main")
        with patch.object(land, "_clean_checkout", side_effect=gitcall.Stopped("diff stopped")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(lp, "origin/main")
        lp.state["final_check"] = {"outcome": "passed", "where": "landing",
                                   "sha": lp.state["review"]["head_sha"], "suite": None}
        with patch.object(roundloop, "current_review", side_effect=gitcall.Stopped("review stopped")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(lp, "origin/main")
        with patch.object(land, "_clean_checkout", side_effect=gitcall.Stopped("reuse diff stopped")):
            with self.assertRaises(gitcall.Stopped):
                roundloop.final_check(lp, "origin/main")

    def test_a_failing_final_check_spends_no_task_round_and_parks_waiting(self):
        # every review passed and the budget is spent; the once suite keeps failing on the
        # account, not the work: three fixer rounds of its own, re-reviewed but never counted
        # as task rounds, then a wait the tick retries -- never a FAIL, never `--rounds`
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=3)
        lp.once = ["bash tests/smoke.sh"]
        suites, turns = [], []

        def checks(cmds, cwd, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            if "bash tests/smoke.sh" not in cmds:
                return True, "$ true\n[exit 0]\n"
            suites.append(1)
            return False, ("$ true\n[exit 0]\n\n$ bash tests/smoke.sh\n[exit 1]\n"
                           "PASS  3 the menu draws\nFAIL  4 ak run: no delete_repo scope\n"
                           f"acceptance: FAILED (see /tmp/smoke-{len(suites)})")

        def fixer(lp2, role, text, name):
            self.assertEqual(self.log_text(run_dir).count("no delete_repo scope"), len(suites))
            turns.append((name, lp2.rnd))
            (wt / f"try{len(turns)}.txt").write_text("tried\n")
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "try the final check")
            return "## Summary\nTried."

        with patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "execute", side_effect=fixer):
            self.assertFalse(run.final_check(lp, "origin/main"))
        self.assertEqual(turns, [("final-fixer", 3)] * 3)
        self.assertEqual(len(suites), 4)
        state = record.read_state(run_dir)
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["verdict"], "PASS")
        self.assertFalse(state["merge_failed"])
        self.assertEqual(len(state["round_summaries"]), 3)   # still 3 of 3
        self.assertEqual(state["waiting_on"], {"ref": "origin/main",
                                               "sha": run.git(owner, "rev-parse", "HEAD")})
        # one line, however the suite spaced it
        self.assertEqual(state["merge_note"], "the final check still fails after 3 fixer "
                         "rounds: `bash tests/smoke.sh` — FAIL 4 ak run: no delete_repo scope")
        self.assertNotIn("round budget", self.log_text(run_dir))

    def test_a_member_of_the_landing_line_gets_the_rounds_it_has_left(self):
        self.test_a_final_check_re_review_fail_with_rounds_left_runs_a_fixer(in_line=True)

    def test_a_line_members_round_goes_on_after_its_fixer_was_cut_off(self):
        self.test_a_final_check_re_review_fail_with_rounds_left_runs_a_fixer(in_line=True, cut="fixer")

    def test_a_line_members_round_goes_on_after_its_review_was_cut_off(self):
        self.test_a_final_check_re_review_fail_with_rounds_left_runs_a_fixer(in_line=True, cut="review")

    def test_a_line_member_resumed_without_a_round_left_leaves_the_line(self):
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=1, spent=1)
        lp.state.update(policy={**config.policy(), "extra_rounds": 0}, verdict="FAIL",
                        waiting_on={"line": ".merge-acme.lock", "joined": 7, "fix": {}})
        run.rounds(lp)
        self.assertFalse(delivery.land_from_line(lp, "origin/main", self.fail))
        state = record.read_state(run_dir)
        self.assertEqual((state["verdict"], "waiting_on" in state), ("FAIL", False))

    def test_a_final_check_re_review_fail_with_rounds_left_runs_a_fixer(self, in_line=False, cut=None):
        # the re-review after a final-check fix FAILs with rounds left: a fixer round on its
        # findings spends a task round, the final-check fixer round before it none
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=1)
        lp.once = ["bash tests/smoke.sh"]
        suite = iter([False, True])
        turns = []

        def checks(cmds, cwd, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            if "bash tests/smoke.sh" in cmds and not next(suite):
                return False, "$ bash tests/smoke.sh\n[exit 1]\nFAIL  2 the gate"
            return True, "$ true\n[exit 0]\n"

        def fixer(lp2, role, text, name):
            turns.append((name, lp2.rnd, text))
            lp2.state.update(verdict=None, review=None)     # as execute() clears before a fixer
            if name == "rebase-fixer":
                return resolve(wt)
            if cut == "fixer" and len(turns) == 2:
                raise model_turns.QuotaDry("out of usage")
            (wt / f"fix{len(turns)}.txt").write_text("fixed\n")
            (wt / "fix1.txt").write_text(f"fixed {len(turns)}\n")   # the cited file changes too
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "fix")
            if in_line and name == "executor" and cut != "review":
                conflict(owner, wt)     # the target moves against the round it now gets
            return "## Summary\nFixed."

        verdicts = iter(["FAIL", "PASS"])
        bodies = []

        def fake_review(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            bodies.append(body)
            if cut == "review" and len(bodies) == 2:
                conflict(owner, wt)     # the target moves before the resume
                raise model_turns.Killed("killed")
            verdict = next(verdicts)
            answer = (f"VERDICT: {verdict}\n\n## Findings\n"
                      + ("- fix1.txt:1 - the fix skips the gate\n" if verdict == "FAIL"
                         else "- none\n"))
            out.mkdir(parents=True)
            (out / "final.md").write_text(answer)
            return 0, answer, session, False

        with patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(model_turns, "call_retrying", side_effect=submitting(fake_review)):
            if in_line:     # the lander's own check of it failed
                red = run_dir / "lander.log"
                red.write_text("$ bash tests/smoke.sh\n[exit 1]\nFAIL  2 the gate")
                lp.state["waiting_on"] = {"line": ".merge-acme.lock", "joined": 7,
                                          "fix": {"line": "FAIL  2 the gate", "log": str(red)}}
                if cut:
                    with self.assertRaises((model_turns.QuotaDry, model_turns.Killed)):
                        delivery.land_from_line(lp, "origin/main", self.fail)
                    lp = run.Loop(lp.cfg, run_dir, record.read_state(run_dir), {}, lp.log, wt,
                                  "body", ["true"], "context")
                    run.rounds(lp)
                self.assertFalse(delivery.land_from_line(lp, "origin/main", self.fail))
            else:
                self.assertTrue(run.final_check(lp, "origin/main"))
        self.assertEqual([(name, rnd) for name, rnd, _ in turns],
                         [("final-fixer", 1), *[("executor", 2)] * (1 + (cut == "fixer")),
                          *[("rebase-fixer", 2)] * in_line])
        for _, _, text in turns[1:2 + (cut == "fixer")]:
            self.assertIn("## Reviewer findings to fix", text)
            self.assertIn("fix1.txt:1 - the fix skips the gate", text)
        # the round after the landing re-review stands on the commit it judged, or on the whole
        # change where the target conflicted meanwhile
        self.assertIn("## Diff" if in_line else "## Fix delta", bodies[-1])
        self.assertIn("fix1.txt:1 - the fix skips the gate - fixed (the proof passes now)", bodies[-1])
        state = record.read_state(run_dir)
        self.assertEqual([entry["round"] for entry in state["round_summaries"]], [1, 2])
        if in_line:
            self.assertEqual((state["state"], state["verdict"], state["waiting_on"]["joined"], "fix" in
                              state["waiting_on"]), ("waiting", "PASS", 7, False))
        else:
            self.assertEqual(state["final_check"]["outcome"], "passed")
        self.assertTrue(roundloop.current_review(lp))

    def test_a_final_check_re_review_fail_at_the_budget_is_a_review_fail(self):
        # the re-review after a final-check fix FAILs with the budget spent: no fixer is
        # left to run, and the run hands back a review FAIL with its findings, never a wait.
        # The fixer changed nothing, so the last round's PASS judged this very commit: the
        # resume must still take the FAIL to a fixer round, never put that PASS back
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=3)
        lp.state["policy"] = {**config.policy(), "extra_rounds": 0}     # the one finding buys none
        lp.once = ["bash tests/smoke.sh"]
        turns = []

        def checks(cmds, cwd, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            if "bash tests/smoke.sh" in cmds:
                return False, "$ bash tests/smoke.sh\n[exit 1]\nFAIL  2 the gate"
            return True, "$ true\n[exit 0]\n"

        def fixer(lp2, role, text, name):
            turns.append((name, lp2.rnd))
            return "## Summary\nNothing to change."

        def fake_review(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            answer = "VERDICT: FAIL\n\n## Findings\n- work.txt:1 - the gate is skipped\n"
            out.mkdir(parents=True)
            (out / "final.md").write_text(answer)
            return 0, answer, session, False

        with patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(model_turns, "call_retrying", side_effect=submitting(fake_review)):
            self.assertFalse(run.final_check(lp, "origin/main"))
        self.assertEqual(turns, [("final-fixer", 3)])
        state = record.read_state(run_dir)
        self.assertNotEqual(state["state"], "waiting")
        self.assertNotIn("waiting_on", state)
        self.assertEqual(state["verdict"], "FAIL")
        self.assertEqual(state["merge_note"],
                         "done-when or review after the final check did not pass")
        self.assertEqual(len(state["round_summaries"]), 3)   # the re-review spent none
        self.assertEqual(state["review"]["head_sha"], state["round_summaries"][-1]["head_sha"])
        state["state"] = "fail"         # what the run makes of a FAIL the merge step left
        record.save_state(run_dir, state)
        self.assertTrue(handback.handback_reason(state).startswith("after 3 rounds, open findings: "
                        "- work.txt:1 - the gate is skipped - fixture defect"))
        self.assertFalse(run.integration_note(state, run_dir))
        self.assertTrue(run.failed_at_budget(state))

    def test_a_pass_the_loop_overrode_at_the_budget_says_why(self):
        # the reviewer printed PASS after the final-check fix, then exited 1: the loop's FAIL
        # at the budget hands back why, not "no reason was recorded"
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=1, spent=1)
        lp.once = ["bash tests/smoke.sh"]

        def checks(cmds, cwd, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            if "bash tests/smoke.sh" in cmds:
                return False, "$ bash tests/smoke.sh\n[exit 1]\nFAIL  2 the gate"
            return True, "$ true\n[exit 0]\n"

        def fake_review(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            answer = "VERDICT: PASS\n\n## Findings\n- none\n"
            out.mkdir(parents=True)
            (out / "final.md").write_text(answer)
            return 1, answer, session, False

        with patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "execute", return_value="## Summary\nTried."), \
                patch.object(model_turns, "call_retrying", side_effect=submitting(fake_review)):
            self.assertFalse(run.final_check(lp, "origin/main"))
        state = record.read_state(run_dir)
        self.assertEqual(state["review"]["overridden"], "the reviewer said PASS but exited 1")
        state["state"] = "fail"
        self.assertEqual(handback.handback_reason(state),
                         "after 1 round, the reviewer said PASS but exited 1; the final "
                         "check failed at landing: `bash tests/smoke.sh` — FAIL  2 the gate")

    def test_a_gate_overridden_final_check_review_gets_a_fixer_on_the_gate(self):
        # after a final-check fix a done-when command fails and the reviewer still says PASS:
        # with rounds left a fixer round works from the failing output, never a wait
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=1)
        lp.once = ["bash tests/smoke.sh"]
        suites, gates, turns = [], [], []

        def checks(cmds, cwd, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            if "bash tests/smoke.sh" in cmds:
                suites.append(1)
                if len(suites) == 1:
                    return False, "$ bash tests/smoke.sh\n[exit 1]\nFAIL  2 the gate"
                return True, "$ bash tests/smoke.sh\n[exit 0]\n"
            gates.append(1)
            if len(gates) == 2:
                return False, "$ true\n[exit 1]\nlint: fix1.txt:1 trailing space"
            return True, "$ true\n[exit 0]\n"

        def fixer(lp2, role, text, name):
            turns.append((name, lp2.rnd, text))
            (wt / f"fix{len(turns)}.txt").write_text("fixed\n")
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "fix")
            return "## Summary\nFixed."

        with patch.object(gate, "run_done_when", side_effect=checks), \
                patch.object(roundloop, "execute", side_effect=fixer):
            self.assertTrue(run.final_check(lp, "origin/main"))
        self.assertEqual([(name, rnd) for name, rnd, _ in turns],
                         [("final-fixer", 1), ("executor", 2)])
        self.assertIn("## The done-when commands failed.", turns[1][2])
        self.assertIn("lint: fix1.txt:1 trailing space", turns[1][2])
        state = record.read_state(run_dir)
        self.assertNotEqual(state["state"], "waiting")
        self.assertEqual([entry["round"] for entry in state["round_summaries"]], [1, 2])
        self.assertEqual(state["final_check"]["outcome"], "passed")

    def test_a_conflict_re_review_fail_at_the_budget_is_a_review_fail(self):
        # a rebase or merge conflict resolved with the budget spent, and its re-review FAILs:
        # a review FAIL handed back with its findings, never a wait
        for how in ("rebase", "merge"):
            with self.subTest(how=how):
                root = self.root / how
                root.mkdir()
                _, owner, wt = make_repos(root)
                conflict(owner, wt)
                lp, run_dir, _ = make_loop(root, wt, rounds=2, spent=2)
                if how == "merge":
                    lp.state["merge_method"] = "merge"

                def fixer(lp2, role, text, name):
                    self.assertEqual(name, f"{how}-fixer")
                    if how == "rebase":
                        return resolve(wt)
                    (wt / "shared").write_text("both intents\n")
                    run.git(wt, "add", "shared")
                    run.git(wt, "commit", "--no-edit")
                    return "## Summary\nResolved both sides."

                def fake_review(cfg, name, body, workspace, out, role, session, log,
                                limit=None, **kwargs):
                    answer = "VERDICT: FAIL\n\n## Findings\n- shared:1 - drops the target side\n"
                    out.mkdir(parents=True)
                    (out / "final.md").write_text(answer)
                    return 0, answer, session, False

                with patch.object(roundloop, "execute", side_effect=fixer), \
                        patch.object(model_turns, "call_retrying", side_effect=submitting(fake_review)):
                    self.assertFalse(run.integrate(lp, "origin/main"))
                state = record.read_state(run_dir)
                self.assertNotEqual(state["state"], "waiting")
                self.assertNotIn("waiting_on", state)
                self.assertEqual(state["verdict"], "FAIL")
                self.assertEqual(state["merge_note"],
                                 f"done-when or review after the {how} of origin/main did not pass")
                self.assertEqual(len(state["round_summaries"]), 2)
                state["state"] = "fail"
                self.assertTrue(handback.handback_reason(state).startswith("after 2 rounds, open findings: "
                                "- shared:1 - drops the target side - fixture defect"))


    def test_a_post_rebase_review_fail_with_rounds_left_runs_a_fixer(self):
        # the re-review after the merge-time rebase FAILs with rounds left: a fixer
        # round carries its findings like any failed review, then review again
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=1)
        turns = []

        def fixer(lp2, role, text, name):
            turns.append((name, text))
            if name == "rebase-fixer":
                return resolve(wt)
            (wt / "shared").write_text("both intents, mended\n")      # the fix changes the cited file
            return "## Summary\nFixed the findings."

        verdicts = iter(["FAIL", "PASS"])

        def fake_review(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            verdict = next(verdicts)
            answer = (f"VERDICT: {verdict}\n\n## Findings\n"
                      + ("- shared:1 - the merged tree breaks\n" if verdict == "FAIL"
                         else "- none\n"))
            out.mkdir(parents=True)
            (out / "final.md").write_text(answer)
            return 0, answer, session, False

        with patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(model_turns, "call_retrying", side_effect=submitting(fake_review)):
            self.assertTrue(run.integrate(lp, "origin/main"))
        findings = [text for name, text in turns if name == "executor"]
        self.assertEqual(len(findings), 1)
        self.assertIn("## Reviewer findings to fix", findings[0])
        self.assertIn("shared:1 - the merged tree breaks", findings[0])
        self.assertEqual(lp.rnd, 2)                          # the fixer round spent one
        state = record.read_state(run_dir)
        self.assertEqual(state["verdict"], "PASS")
        self.assertEqual([entry["round"] for entry in state["round_summaries"]], [1, 2])
        self.assertNotEqual(state["state"], "fail")

    def test_a_merge_goes_on_while_another_session_writes_the_store_s_settings(self):
        _, owner, wt = make_repos(self.root)
        lp, *_ = make_loop(self.root, wt)
        look, left = gitcall._read_git, [2, 1, 0]

        def written_meanwhile(*args):
            if left:
                with (wt / ".git/config").open("a") as config_file:
                    config_file.write(f'[branch "other-{left.pop()}"]\n\tremote = origin\n')
            return look(*args)

        with patch.object(gitcall, "_read_git", side_effect=written_meanwhile):
            self.assertTrue(run.integrate(lp, "origin/main"))
        self.assertFalse(left)

    def test_a_merge_ends_where_a_branch_switch_wrote_the_settings(self):
        # Git writes a tracking branch's settings before HEAD: both within a look, or one each side
        _, _, wt = make_repos(self.root)
        lp, *_ = make_loop(self.root, wt)
        identity = gitcall._integration_identity
        for moves in ({2: ("switch", "-c", "other", "--track", "ak/test")},
                      {2: ("branch", "--track", "other", "ak/test"), 3: ("switch", "other")}):
            calls = []

            def switched_meanwhile(*args):
                found = identity(*args)
                calls.append(args)
                if move := moves.get(len(calls)):
                    subprocess.check_call(["git", "-C", wt, *move])
                return found

            with self.subTest(moves=moves):
                with patch.object(gitcall, "_integration_identity", switched_meanwhile), \
                        self.assertRaisesRegex(config.Error, "changed during integration"):
                    run.integrate(lp, "origin/main")
                run.git(wt, "switch", "ak/test")
                run.git(wt, "branch", "-D", "other")

    def test_a_dry_provider_on_a_conflict_fixer_hands_over(self):
        # the conflict fixer's provider is dry: the turn goes to the next eligible
        # worker exactly as an executor turn does, with the handover note and all
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(self.root, wt, cfg=config.load())
        asked = []

        def call(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            if role == "reviewer":
                return self.review_call(cfg, name, body, workspace, out, role, session, log, limit)
            asked.append((name, body))
            if len(asked) == 1:
                resolve(wt)
                raise model_turns.RanDry(name, "quota", 1, "", session, None,
                                 "usage limit reached", True)
            gitcall.check_integration()
            return 0, "## Summary\nFinished.", session, False

        def picked(cfg, providers, workers=None, **_kw):
            # a fixed order, of the names the pick is handed alone, as the real pick keeps to them
            return [name for name in ("opus", "astra", "spark") if workers is None or name in workers]

        with patch.object(model_turns, "call_retrying", side_effect=submitting(call)), \
                patch.object(usage, "collect", return_value={}), \
                patch.object(usage, "pick_order", side_effect=picked):
            self.assertTrue(run.integrate(lp, "origin/main"))
        self.assertEqual([name for name, _ in asked], ["opus", lp.executor])
        self.assertNotEqual(lp.executor, "opus")              # handed over
        self.assertIn("Another model started this round", asked[1][1])
        self.assertIn(f"handing executor to {lp.executor}", self.log_text(run_dir))

    def assert_stopped_conflict_fixer_resumes(self, stop, parked, how="rebase"):
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(config.RUNS, wt, rounds=3, spent=3)
        history = [dict(entry) for entry in lp.state["round_summaries"]]
        head = run.git(wt, "rev-parse", "HEAD")
        tip = run.git(owner, "rev-parse", "HEAD")
        lp.state["state"] = "exhausted"
        if how == "merge":
            lp.state["merge_method"] = "merge"
        lp.save()
        (run_dir / "task.md").write_text(
            f"---\nrepo: {wt}\nrounds: 3\n---\n# Conflict retry\n\n"
            "## Done when\n```bash\ntrue\n```\n")
        binaries = self.root / "bin"
        binaries.mkdir()
        tmux = binaries / "tmux"
        tmux.write_text("#!/bin/sh\nexit 1\n")
        tmux.chmod(0o755)
        turns = []

        def fixer(lp, role, text, name, **_kw):
            self.assertEqual((role, name), ("fixer", f"{how}-fixer"))
            turns.append(lp.rnd)
            if how == "rebase":
                return resolve(wt)
            (wt / "shared").write_text("both intents\n")
            run.git(wt, "add", "shared")
            run.git(wt, "commit", "--no-edit")
            return "## Summary\nResolved both sides."

        def deliver(lp, **_kw):
            if run.integrate(lp, "origin/main"):
                self.assertTrue(roundloop.current_review(lp))
                self.assertTrue(roundloop.integrated(wt, tip))
                lp.state["merged"] = True

        with patch.dict(os.environ, {"PATH": f"{binaries}:{os.environ['PATH']}",
                                     "AGENTKIT_DISCORD_WEBHOOK": "off"}), \
                patch.object(usage, "collect", return_value={}), \
                patch.object(usage, "pick_order", return_value=["opus", "astra"]), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(handback, "launcher_world", return_value=nullcontext(True)), \
                patch.object(handback, "hand_back", return_value=True), \
                patch.object(notify, "shaped", side_effect=AssertionError("notification")), \
                patch.object(run, "stop_run_tree"), \
                patch.object(run.history, "Sampler"), \
                patch.object(run.history, "sample_rss", return_value=None), \
                patch.object(run, "merge", side_effect=deliver), \
                patch.object(roundloop, "execute", side_effect=fixer):
            with patch.object(roundloop, "execute", side_effect=stop):
                self.assertEqual(run.cmd_resume([run_dir.name]), 1)
            saved = record.read_state(run_dir)
            self.assertEqual(saved["state"], parked)
            self.assertEqual(run.git(wt, "rev-parse", "HEAD"), head)
            self.assertFalse(gitcall.in_progress(wt, how))
            code = run.cmd_resume([run_dir.name])
        state = record.read_state(run_dir)
        print(f"{type(stop).__name__} ({how}): stopped={saved['state']} "
              f"review_pending={saved.get('review_pending')}; resumed={code} "
              f"state={state['state']} merged={state['merged']}", flush=True)
        self.assertEqual(code, 0)
        self.assertEqual(saved["review_pending"]["round"], 3)
        self.assertIs(saved["review_pending"]["record"], False)
        self.assertEqual(turns, [3])
        self.assertEqual(state["round_summaries"], history)
        self.assertEqual(state["rounds"], 3)
        self.assertEqual(state["state"], "pass")
        self.assertTrue(state["merged"])
        self.assertNotIn("review_pending", state)

    def test_an_exhausted_conflict_fixer_keeps_the_last_round_resumable(self):
        self.assert_stopped_conflict_fixer_resumes(run.QuotaDry("provider spent"), "exhausted")

    def test_a_review_rebase_aborts_with_the_fixers_unfinished_revert(self):
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, _, _ = make_loop(self.root, wt)
        head = run.git(wt, "rev-parse", "HEAD")

        def fixer(lp, text, name):
            run.git(wt, "checkout", "--ours", ".")
            run.git(wt, "add", "-A")
            run.git(wt, "revert", "--no-commit", "HEAD")
            raise run.QuotaDry("out of usage")

        with patch.object(roundloop, "landing_fixer", fixer), self.assertRaises(run.QuotaDry):
            roundloop.rebase_for_review(lp)
        self.assertFalse(gitcall.in_progress(wt, "rebase", "revert"))
        self.assertEqual(gitcall.head_branch(wt), "refs/heads/ak/test")
        self.assertEqual(run.git(wt, "rev-parse", "HEAD"), head)
        self.assertEqual(run.git(wt, "status", "--short"), "")

    def test_an_expired_login_on_a_conflict_fixer_keeps_the_last_round_resumable(self):
        self.assert_stopped_conflict_fixer_resumes(
            run.worker.LoginExpired("claude", "sign in again"), "waiting_login")

    def test_a_killed_conflict_fixer_keeps_the_last_round_resumable(self):
        self.assert_stopped_conflict_fixer_resumes(run.Killed("signal 15"), "interrupted")

    def test_an_expired_login_on_a_merge_conflict_fixer_keeps_the_last_round_resumable(self):
        self.assert_stopped_conflict_fixer_resumes(
            run.worker.LoginExpired("claude", "sign in again"), "waiting_login", how="merge")

    def test_a_killed_merge_conflict_fixer_keeps_the_last_round_resumable(self):
        self.assert_stopped_conflict_fixer_resumes(
            run.Killed("signal 15"), "interrupted", how="merge")

    def test_a_clean_rebase_failed_gate_spends_no_task_round(self):
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=3, spent=3)
        # The work already spent its task budget; a failed landing gate gets a
        # fixer before any reviewer, and both stay on the last task round.
        (owner / "other.txt").write_text("other\n")
        run.git(owner, "add", ".")
        run.git(owner, "commit", "-m", "other work on main")
        run.git(owner, "push", "origin", "main")
        gates = iter([False, True])
        turns, reviews = [], []
        failure = "$ check\n[exit 1]\nThe integrated tree still needs fixed.txt.\n"

        def checks(cmds, wt, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            ok = next(gates)
            return (True, "$ check\n[exit 0]\n") if ok else (False, failure)

        def review_call(cfg, name, body, workspace, out, role, session, log, limit=None, **kwargs):
            self.assertTrue((wt / "fixed.txt").exists(), "reviewed a failing gate")
            reviews.append(out.parent.name)
            return self.review_call(cfg, name, body, workspace, out, role, session, log,
                                    limit, **kwargs)

        def fixer(lp2, role, text, name):
            turns.append((lp2.rnd, role, text))
            (wt / "fixed.txt").write_text("fixed\n")
            run.git(wt, "add", ".")
            run.git(wt, "commit", "-m", "fix findings")
            return "## Summary\nFixed the findings."

        with patch.object(roundloop, "execute", side_effect=fixer), \
                patch.object(model_turns, "call_retrying", side_effect=submitting(review_call)), \
                patch.object(gate, "run_done_when", side_effect=checks):
            self.assertTrue(run.integrate(lp, "origin/main"))
        self.assertEqual([(rnd, role) for rnd, role, _ in turns], [(3, "fixer")])
        self.assertIn(failure, turns[0][2])
        self.assertEqual(reviews, ["round-3"])
        self.assertEqual([entry["round"] for entry in lp.state["round_summaries"]],
                         [1, 2, 3])
        self.assertTrue(roundloop.current_review(lp))

    def test_an_interrupted_conflict_review_resumes_without_spending_a_round(self):
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(self.root, wt, rounds=2, spent=2)
        with patch.object(roundloop, "execute", side_effect=lambda *a: resolve(wt)), \
                patch.object(model_turns, "call_retrying", side_effect=run.QuotaDry("reviewer dry")), \
                patch.object(usage, "collect", return_value={}), \
                patch.object(usage, "pick_order", return_value=[]):
            with self.assertRaises(run.Exhausted):
                run.integrate(lp, "origin/main")
        saved = record.read_state(run_dir)
        self.assertFalse(saved["review_pending"]["record"])
        resumed = run.Loop(lp.cfg, run_dir, saved, {}, lp.log, wt, "body", ["true"], "context")
        with patch.object(roundloop, "execute", side_effect=AssertionError("unexpected fixer")):
            run.rounds(resumed)
        self.assertEqual(len(resumed.state["round_summaries"]), 2)
        self.assertTrue(roundloop.current_review(resumed))

    def test_cmd_merge_keeps_a_conflict_waiting(self):
        _, owner, wt = make_repos(self.root)
        conflict(owner, wt)
        lp, run_dir, _ = make_loop(config.RUNS, wt, rounds=1, spent=1)
        lp.state.update(state="pass", pr=URL)
        lp.save()
        (run_dir / "task.md").write_text("# Merge fixture\n\n## Done when\n```bash\ntrue\n```\n")
        info = {"headRefOid": lp.state["delivery_sha"], "baseRefName": "main", "state": "OPEN"}
        with patch.object(run, "pr_view", return_value=info), \
                patch.object(roundloop, "execute", return_value="## Summary\nUnresolved."), \
                patch.object(run, "stop_run_tree"), \
                patch.object(run, "rights", return_value=("acme/widget", "WRITE")):
            self.assertEqual(run.cmd_merge([run_dir.name]), 1)
        self.assertEqual(record.read_state(run_dir)["state"], "waiting")
        self.assertEqual(record.read_state(run_dir)["waiting_on"]["ref"], "origin/main")
        self.assertTrue((run_dir / "result.md").read_text().startswith("# WAITING:"))

    def test_cmd_merge_finding_the_pr_merged_records_the_health_it_declared(self):
        _, owner, wt = make_repos(self.root)
        (wt / "AGENTS.md").write_text("---\nhealth: curl -fsS https://acme.test/ok\n---\n# Widget\n")
        run.git(wt, "add", "AGENTS.md")
        run.git(wt, "commit", "-m", "declare health")
        lp, run_dir, _ = make_loop(config.RUNS, wt, rounds=1, spent=1)
        lp.state.update(state="pass", pr=URL)
        lp.save()
        (run_dir / "task.md").write_text("# Merge fixture\n\n## Done when\n```bash\ntrue\n```\n")
        info = {"headRefOid": lp.state["delivery_sha"], "baseRefName": "main", "state": "MERGED"}
        with patch.object(run, "pr_view", return_value=info), \
                patch.object(run, "stop_run_tree"), \
                patch.object(run, "rights", return_value=("acme/widget", "WRITE")):
            self.assertEqual(run.cmd_merge([run_dir.name]), 0)
        state = record.read_state(run_dir)
        self.assertTrue(state["merged"])
        self.assertEqual(state["health"], {"command": "curl -fsS https://acme.test/ok"})

    def test_a_base_race_verifies_and_pushes_the_new_head_before_retrying(self):
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        lp.state["pr"] = URL
        old = lp.state["delivery_sha"]
        events = []

        def fake_gh(cwd, *args, **kwargs):
            if args[:2] == ("pr", "merge"):
                events.append(("merge", args[-1]))
                if len(events) == 1:
                    (owner / "moved.txt").write_text("main moved\n")
                    run.git(owner, "add", ".")
                    run.git(owner, "commit", "-m", "main moved")
                    run.git(owner, "push", "origin", "main")
                    return 1, BASE_RACE
                self.assertTrue(roundloop.current_review(lp))
                self.assertNotEqual(args[-1], old)
                self.assertEqual(events[-2], ("checks", args[-1]))
                return 0, ""
            if args[:3] == ("api", "--hostname", "github.com") and len(args) == 4:
                events.append(("view", old))
                return 0, on_github(wt)
            if args[:5] == ("api", "--hostname", "github.com", "-X", "PATCH"):
                self.assertEqual(args[5:7], ("repos/fixture/repo/pulls/7", "-F"))
                self.assertEqual(Path(args[7].removeprefix("body=@")).read_text(),
                                 delivery.pr_body(lp.state))
                return 0, ""
            raise AssertionError(args)

        def checks(lp2, url):
            head = lp2.state["delivery_sha"]
            self.assertEqual(run.git(wt, "rev-parse", "origin/ak/test"), head)
            events.append(("checks", head))
            return True

        def deliver():
            if run.git(wt, "rev-parse", "HEAD") != lp.state["delivery_sha"]:
                if not (run.push(lp) and checks(lp, URL) and delivery.refresh_pr_body(lp)):
                    return False
            return run.do_merge(lp, URL, "origin/main")

        with patch.object(gitcall, "gh", side_effect=fake_gh), \
                patch.object(run, "wait_checks", side_effect=checks), patch.object(delivery, "wait_checks", side_effect=checks), \
                patch.object(run.time, "sleep"):
            self.assertFalse(landing(lp, deliver))
            place = lp.state["waiting_on"]["joined"]
            self.assertTrue(landing(lp, deliver))
            self.assertTrue(place)
        self.assertTrue(lp.state["merged"])
        # the last read follows the merge that succeeded, for its revert line
        self.assertEqual([name for name, _ in events], ["merge", "view", "checks", "merge", "view"])

    def test_a_failed_fetch_after_a_base_race_hides_even_a_truncated_inline_setting(self):
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        self.assertTrue(run.integrate(lp, "origin/main"))
        private = "acme-unavailable-" * 40
        with patch.object(gitcall, "gh", return_value=(1, BASE_RACE)), \
                patch.object(delivery, "_wait_out"), \
                patch.dict(os.environ, GIT_CONFIG_PARAMETERS=f"'remote.origin.uploadpack={private}'"):
            self.assertFalse(run.do_merge(lp, URL, "origin/main"))
        state = record.read_state(run_dir)
        self.assertTrue(state["merge_failed"])
        self.assertIn("git fetch origin failed", state["merge_note"])
        self.assertNotIn("acme-unavailable-", state["merge_note"])
        self.assertNotIn("acme-unavailable-", self.log_text(run_dir))

    def test_a_merge_that_loses_the_base_race_retries_then_parks_waiting(self):
        # `gh pr merge` answering `Base branch was modified` is a race, not an ending:
        # re-fetch, re-check the PR is still mergeable, try again -- three times, with a
        # growing wait -- and only then park `waiting` with the reason
        _, owner, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        merges = []

        def fake_gh(cwd, *args, **kwargs):
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                return 1, BASE_RACE
            if args[0] == "api":
                return 0, on_github(wt)
            raise AssertionError(f"unexpected gh: {args[:4]}")

        with patch.object(gitcall, "gh", side_effect=fake_gh), \
                patch.object(run.time, "sleep") as slept:
            self.assertFalse(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(len(merges), 4)                      # the first try and three retries
        # subprocess may also sleep briefly while reaping the fixture's git calls.
        self.assertEqual([call.args[0] for call in slept.call_args_list if call.args[0] >= 60],
                         [60, 300, 900])
        state = record.read_state(run_dir)
        self.assertEqual(state["state"], "waiting")
        self.assertNotEqual(state["verdict"], "FAIL")
        self.assertIn("base branch was modified", state["merge_note"])
        self.assertEqual(state["waiting_on"]["line"], delivery.turn_path(lp, "origin/main").name)

    def test_a_same_named_tag_cannot_stall_a_parked_merge_wait(self):
        # A tag named `origin/main` at an older commit or at the baseline must not hide the
        # remote-tracking branch when parking after merge retries or when watching for movement.
        _, owner, wt = make_repos(self.root)
        old = run.git(owner, "rev-parse", "HEAD")

        def advance():
            run.git(owner, "commit", "--allow-empty", "-m", "advance")
            run.git(owner, "push", "origin", "main")
            return run.git(owner, "rev-parse", "HEAD")

        base = advance()
        run.git(wt, "fetch", "origin")
        run.git(wt, "rebase", base)
        lp, _, _ = make_loop(self.root, wt)
        ref = "origin/main"
        attempts = []

        def fake_gh(cwd, *args, **kwargs):
            if args[:2] == ("pr", "merge"):
                attempts.append(1)
                if len(attempts) == delivery.GITHUB_RETRIES + 1:
                    run.git(wt, "tag", ref, old)
                return 1, BASE_RACE
            self.assertEqual(args[0], "api")
            return 0, on_github(wt, head=lp.state["delivery_sha"])

        with patch.object(gitcall, "gh", side_effect=fake_gh), \
                patch.object(delivery, "_wait_out"):
            self.assertFalse(delivery.do_merge(lp, URL, ref))
        self.assertEqual(lp.state["waiting_on"]["sha"], base)
        newer = advance()
        self.assertEqual(transitions.upstream_sha(wt, ref), newer)
        run.git(wt, "tag", "-f", ref, base)
        newest = advance()
        self.assertEqual(transitions.upstream_sha(wt, ref), newest)

    def test_upstream_sha_can_read_more_config_files_than_open_descriptors(self):
        origin, _, wt = make_repos(self.root)
        expected = run.git(origin, "rev-parse", "HEAD")
        with (wt / ".git/config").open("a") as out:
            print("[include]", file=out)
            for i in range(65):
                path = wt / ".git" / f"team-{i}.config"
                path.write_text(f'[remote "team{i}"]\n    url = ../team{i}.git\n')
                print(f"    path = {path.name}", file=out)
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, limits)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, limits[1]))
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

    def test_origin_change_while_finishing_the_last_config_read_invalidates_the_tip(self):
        origin, owner, wt = make_repos(self.root)
        mirror = self.root / "mirror.git"
        run.git(self.root, "clone", "--bare", str(origin), str(mirror))
        old = transitions.origin_branch_sha(wt, "origin/main")
        run.git(owner, "commit", "--allow-empty", "-m", "advance main")
        run.git(owner, "push", "origin", "main")
        self.assertNotEqual(transitions.origin_branch_sha(wt, "origin/main"), old)

        paths = transitions._top_level_configs
        reads = 0

        def redirect(*args, **kwargs):
            nonlocal reads
            reads += 1
            if reads == 2:
                run.git(wt, "remote", "set-url", "origin", str(mirror))
            return paths(*args, **kwargs)

        with patch.object(transitions, "_top_level_configs", redirect):
            with self.assertRaises(config.Error):
                transitions.origin_branch_sha(wt, "origin/main")
        self.assertEqual(transitions.origin_branch_sha(wt, "origin/main"), old)

    def test_non_file_origin_change_while_finishing_last_config_read_invalidates_tip(self):
        origin, owner, wt = make_repos(self.root)
        mirror = self.root / "mirror.git"
        run.git(self.root, "clone", "--bare", str(origin), str(mirror))
        old = transitions.origin_branch_sha(wt, "origin/main")
        run.git(owner, "commit", "--allow-empty", "-m", "advance main")
        run.git(owner, "push", "origin", "main")
        self.assertNotEqual(transitions.origin_branch_sha(wt, "origin/main"), old)

        def check(repo, mutate):
            real = gitcall.run_capped
            calls = []

            def hook(cmd, *args, **kwargs):
                if cmd[3:] == ["var", "GIT_CONFIG_SYSTEM"]:
                    calls.append(1)
                    if len(calls) == 2:
                        mutate()
                return real(cmd, *args, **kwargs)

            with patch.object(gitcall, "run_capped", hook):
                with self.assertRaises(config.Error):
                    transitions.origin_branch_sha(repo, "origin/main")
            self.assertGreaterEqual(len(calls), 2)
            self.assertEqual(transitions.origin_branch_sha(repo, "origin/main"), old)

        # onbranch HEAD switch (files and reftable ref storage) during git var GIT_CONFIG_SYSTEM.
        m_cfg = self.root / "mirror.cfg"
        run.git(wt, "config", "--file", str(m_cfg), f"url.{mirror}.insteadOf", str(origin))
        run.git(wt, "config", "includeIf.onbranch:alt.path", str(m_cfg))
        run.git(wt, "branch", "alt")
        check(wt, lambda: run.git(wt, "symbolic-ref", "HEAD", "refs/heads/alt"))

        rt = self.root / "reftable-wt"
        run.git(self.root, "init", "--ref-format=reftable", "-b", "main", str(rt))
        run.git(rt, "commit", "--allow-empty", "-m", "rt", env=gitcall.STAMP)
        run.git(rt, "branch", "alt")
        run.git(rt, "remote", "add", "origin", str(origin))
        run.git(rt, "config", "includeIf.onbranch:alt.path", str(m_cfg))
        check(rt, lambda: run.git(rt, "symbolic-ref", "HEAD", "refs/heads/alt"))

        # In-place overwrite (including >1 MiB mmap with unchanged timestamps) of a reftable table.
        import mmap
        import shutil
        rt_in, rt_alt = self.root / "reftable-inplace", self.root / "reftable-alt"
        run.git(self.root, "init", "--ref-format=reftable", "-b", "main", str(rt_in))
        run.git(rt_in, "config", "core.logAllRefUpdates", "false")
        run.git(rt_in, "remote", "add", "origin", str(origin))
        run.git(rt_in, "fetch", "origin")
        tip = run.git(origin, "rev-parse", "HEAD")
        run.git(rt_in, "branch", "main", tip)
        run.git(rt_in, "branch", "test", tip)
        subprocess.run(["git", "-C", str(rt_in), "update-ref", "--stdin"],
                       input="".join(f"create refs/tags/v{i:05} {tip}\n" for i in range(45000)),
                       text=True, check=True)
        run.git(rt_in, "config", "includeIf.onbranch:test.path", str(m_cfg))
        shutil.copytree(rt_in, rt_alt)
        run.git(rt_alt, "symbolic-ref", "HEAD", "refs/heads/test")
        for target in (rt_in, rt_alt):
            run.git(target, "pack-refs", "--all")
        (rt_in_name,) = (rt_in / ".git/reftable/tables.list").read_text().splitlines()
        (rt_alt_name,) = (rt_alt / ".git/reftable/tables.list").read_text().splitlines()
        rt_in_table = rt_in / ".git/reftable" / rt_in_name
        rt_alt_bytes = (rt_alt / ".git/reftable" / rt_alt_name).read_bytes()
        self.assertGreater(rt_in_table.stat().st_size, gitcall.METADATA_CAP)
        self.assertEqual(rt_in_table.stat().st_size, len(rt_alt_bytes))
        with rt_in_table.open("r+b") as fh, mmap.mmap(fh.fileno(), 0) as table:
            check(rt_in, lambda: table.__setitem__(slice(None), rt_alt_bytes))

        # Linked worktree .git and commondir swaps during git var GIT_CONFIG_SYSTEM and git_dir.
        other = self.root / "other"
        run.git(self.root, "clone", str(mirror), str(other))
        l1, l2, l3, d2 = (self.root / n for n in ("l1", "l2", "l3", "d2"))
        run.git(wt, "config", "--unset-all", "includeIf.onbranch:alt.path")
        for target, branch in ((l1, "t1"), (l2, "t2"), (l3, "t3")):
            run.git(wt, "worktree", "add", "-b", branch, str(target))
        run.git(other, "worktree", "add", "-b", "d2", str(d2))
        decoy_dotgit = (d2 / ".git").read_bytes()

        def swap(path, data):
            tmp = path.parent / f".{path.name}.new"
            tmp.write_bytes(data)
            tmp.replace(path)

        check(l1, lambda: swap(l1 / ".git", decoy_dotgit))
        own2 = gitcall.git_dir(l2)
        check(l2, lambda: swap(own2 / "commondir", f"{other / '.git'}\n".encode()))
        run.git(wt, "config", "extensions.worktreeConfig", "true")
        real_git_dir = gitcall.git_dir
        gd_calls = []

        def swap_after_git_dir(*args, **kwargs):
            result = real_git_dir(*args, **kwargs)
            gd_calls.append(1)
            if len(gd_calls) == 2:
                swap(l3 / ".git", decoy_dotgit)
            return result

        with patch.object(gitcall, "git_dir", swap_after_git_dir):
            with self.assertRaises(config.Error):
                transitions.origin_branch_sha(l3, "origin/main")
        self.assertGreaterEqual(len(gd_calls), 2)
        self.assertEqual(transitions.origin_branch_sha(l3, "origin/main"), old)

    def test_upstream_sha_reads_exact_origin_advertisement_in_narrow_clone(self):
        origin, owner, _ = make_repos(self.root)
        run.git(owner, "push", "origin", "HEAD:refs/heads/dev")
        narrow = self.root / "narrow"
        run.git(self.root, "clone", "--single-branch", "-b", "dev", str(origin), str(narrow))
        self.assertEqual(run.fetch_branches(narrow)[0], 0)
        stale_main = run.git(narrow, "rev-parse", "refs/remotes/origin/main")

        run.git(owner, "commit", "--allow-empty", "-m", "advance main")
        run.git(owner, "push", "origin", "main", "main:refs/heads/release/api")
        run.git(owner, "branch", "refs/heads/release")
        run.git(owner, "push", "origin", "refs/heads/refs/heads/release")
        run.git(owner, "tag", "only-tag")
        run.git(owner, "push", "origin", "refs/tags/only-tag")
        moved = run.git(owner, "rev-parse", "HEAD")
        self.assertNotEqual(stale_main, moved)

        run.git(narrow, "tag", "origin/main", stale_main)
        sibling = self.root / "sibling"
        run.git(self.root, "clone", str(origin), str(sibling))
        run.git(sibling, "remote", "set-url", "origin", str(self.root / "missing"))

        with patch.object(gitcall, "fetch", side_effect=AssertionError("no fetch")):
            with patch.dict(os.environ, GIT_DIR=str(sibling / ".git"), GIT_TRACE="1",
                            GIT_TRACE2="1", GIT_TRACE_PERFORMANCE="1"):
                self.assertEqual(transitions.upstream_sha(narrow, "origin/main"), moved)
                self.assertEqual(transitions.upstream_sha(narrow, "origin/release/api"), moved)
                self.assertIsNone(transitions.upstream_sha(narrow, "origin/release"))
                self.assertIsNone(transitions.upstream_sha(narrow, "origin/only-tag"))
            self.assertEqual(run.git(narrow, "rev-parse", "refs/remotes/origin/main"), stale_main)

            run.git(narrow, "remote", "set-url", "origin", f"shortcut:{origin.name}")
            with patch.dict(os.environ, GIT_DIR=str(sibling / ".git"), GIT_CONFIG_COUNT="1",
                            GIT_CONFIG_KEY_0=f"url.{self.root}/.insteadOf",
                            GIT_CONFIG_VALUE_0="shortcut:"):
                self.assertEqual(transitions.upstream_sha(narrow, "origin/main"), moved)

        run.git(narrow, "remote", "set-url", "origin", str(origin))
        run.git(narrow, "update-ref", "refs/remotes/origin/release/api", stale_main)
        run.git(owner, "push", "origin", ":refs/heads/release/api")
        self.assertIsNone(transitions.upstream_sha(narrow, "origin/release/api"))
        run.git(narrow, "remote", "set-url", "origin", str(self.root / "missing"))
        self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))

        # A nested ./origin is a valid remote only with an explicit URL.
        run.git(narrow, "remote", "remove", "origin")
        nested = narrow / "origin"
        run.git(narrow, "init", "-b", "main", "origin")
        run.git(nested, "commit", "--allow-empty", "-m", "unrelated", env=gitcall.STAMP)
        self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))
        with patch.dict(os.environ, GIT_DIR=str(owner / ".git")):
            self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))

        # A slashless URL (including an empty one) would turn on this mirror.
        rules = self.root / "mirror.config"
        run.git(narrow, "config", "--file", str(rules), f"url.{nested}.insteadOf", str(origin))
        run.git(narrow, "config", "includeIf.hasconfig:remote.*.url:*.path", str(rules))
        real_run = gitcall.run_capped

        # Both URL checks see the project even if the whole advertisement
        # falls between a script's unset-all and add of the URL or its include.
        def between_writes(cmd, *args, **kwargs):
            if "ls-remote" not in cmd:
                return real_run(cmd, *args, **kwargs)
            run.git(narrow, "config", "--unset-all", key)
            try:
                return real_run(cmd, *args, **kwargs)
            finally:
                run.git(narrow, "config", "--add", key, value)

        urls = str(self.root / "remotes.config")
        run.git(narrow, "config", "--file", urls, "remote.origin.url", str(origin))
        run.git(narrow, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        for key, value in (("remote.origin.url", str(origin)), ("include.path", urls)):
            run.git(narrow, "config", "--add", key, value)
            self.assertEqual(transitions.upstream_sha(narrow, "origin/main"), moved)
            with patch.object(gitcall, "run_capped", side_effect=between_writes):
                self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"), key)
            self.assertEqual(transitions.upstream_sha(narrow, "origin/main"), moved)
            run.git(narrow, "config", "--unset-all", key)

        run.git(narrow, "remote", "set-url", "origin", "origin")
        fetch = run.git(narrow, "config", "--get", "remote.origin.fetch")
        self.assertEqual(transitions.upstream_sha(narrow, "origin/main"),
                         run.git(nested, "rev-parse", "HEAD"))
        remote_tip = delivery.remote_tip

        def lose_url(*args, **kwargs):
            reply = remote_tip(*args, **kwargs)
            run.git(narrow, "config", "--unset-all", "remote.origin.url")
            return reply

        with patch.object(delivery, "remote_tip", side_effect=lose_url) as read:
            self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))
            read.assert_called_once()
        with patch.object(delivery, "remote_tip", side_effect=AssertionError("no URL")):
            self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))
            run.git(narrow, "config", "remote.origin.url", "")
            self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))
        self.assertEqual(run.git(narrow, "config", "--get", "remote.origin.fetch"), fetch)

        def change_on_timeout(cmd, *args, **kwargs):
            if "ls-remote" in cmd:
                attempts.append(cmd)
                if len(attempts) == 1:
                    run.git(narrow, *change)
                    raise subprocess.TimeoutExpired(cmd, 60)
            return real_run(cmd, *args, **kwargs)

        for url, change in (("origin", ("config", "--unset-all", "remote.origin.url")),
                            (str(self.root / "missing"), ("remote", "rename", "origin", "retired"))):
            run.git(narrow, "config", "remote.origin.url", url)
            attempts = []
            with patch.object(gitcall, "run_capped", side_effect=change_on_timeout), \
                    patch.object(gitcall.time, "sleep"):
                self.assertIsNone(transitions.upstream_sha(narrow, "origin/main"))
            self.assertEqual(len(attempts), 1, change)

    def test_upstream_sha_refuses_branch_switch_under_onbranch_config(self):
        project, wt = self.root / "team", self.root / "work"
        nested = wt / "origin"
        for repo in (project, wt, nested):
            run.git(self.root, "init", "-b", "main", str(repo))
            run.git(repo, "commit", "--allow-empty", "-m", repo.name, env=gitcall.STAMP)
        expected, other = (run.git(r, "rev-parse", "HEAD") for r in (project, nested))
        self.assertNotEqual(expected, other)
        run.git(wt, "branch", "topic")
        run.git(wt, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        rules = str(self.root / "main.config")
        run.git(wt, "config", "--file", rules, "remote.origin.url", str(project))
        run.git(wt, "config", "includeIf.onbranch:main.path", rules)
        real_run = gitcall.run_capped

        def around(hide, restore=None, repo=wt):
            def intercept(cmd, *args, **kwargs):
                if "ls-remote" not in cmd:
                    return real_run(cmd, *args, **kwargs)
                hide(repo)
                try:
                    return real_run(cmd, *args, **kwargs)
                finally:
                    if restore:
                        restore(repo)
            return intercept

        def refused(hide, restore, repo=wt):
            with patch.object(gitcall, "run_capped", side_effect=around(hide, restore, repo)):
                self.assertIsNone(transitions.upstream_sha(repo, "origin/main"))

        def touch_status(repo):
            lock = gitcall.git_dir(repo) / "index.lock"
            lock.write_bytes(b"")
            lock.unlink()
            run.git(repo, "status")

        # Background status / index locks in .git must not block a stable onbranch query.
        with patch.object(gitcall, "run_capped", side_effect=around(touch_status)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        detach = lambda r: run.git(r, "switch", "--detach")
        attach = lambda r: run.git(r, "switch", "main")
        # Ordinary, symlink+packed (ordinary and symlinked refs/heads), and alias switches are refused.
        for setup, hide, restore in (
            (lambda: None, detach, attach),
            (lambda: (run.git(wt, "config", "core.preferSymlinkRefs", "true"), detach(wt), attach(wt),
                      run.git(wt, "pack-refs", "--all")), detach, attach),
            (lambda: (run.git(wt, "config", "core.preferSymlinkRefs", "false"),
                      run.git(wt, "symbolic-ref", "refs/heads/current", "refs/heads/main"),
                      run.git(wt, "symbolic-ref", "HEAD", "refs/heads/current")),
             lambda r: run.git(r, "symbolic-ref", "refs/heads/current", "refs/heads/topic"),
             lambda r: run.git(r, "symbolic-ref", "refs/heads/current", "refs/heads/main")),
        ):
            setup()
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            refused(hide, restore)

        # Relocated (loose and packed), directory-swapped, chained, and dangling refs/heads.
        import shutil
        run.git(wt, "symbolic-ref", "HEAD", "refs/heads/main")
        (wt / ".git/refs/heads/main").write_text(run.git(wt, "rev-parse", "HEAD") + "\n")
        heads = wt / ".git/refs/heads"
        live, backup, offline, original = (
            self.root / n for n in ("live-heads", "bak-heads", "alt-heads", "orig-heads"))
        heads.rename(live)
        heads.symlink_to(live, target_is_directory=True)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        shutil.copytree(live, backup)
        run.git(wt, "symbolic-ref", "refs/heads/main", "refs/heads/topic")
        live.rename(offline)
        backup.rename(live)
        refused(lambda _r: (live.rename(backup), offline.rename(live)),
                lambda _r: (live.rename(offline), backup.rename(live)))
        run.git(wt, "pack-refs", "--all")
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        live.rename(backup)
        self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))  # dangling refs/heads link
        original.mkdir()
        def select_heads(folder):
            tmp = self.root / "next-heads"
            tmp.symlink_to(folder, target_is_directory=True)
            tmp.replace(live)
        select_heads(original)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(lambda _r: select_heads(offline), lambda _r: select_heads(original))
        heads.unlink()
        original.rename(heads)

        # Rewrite, corrupt loose ref, URL reset, and unmatched onbranch are refused.
        run.git(wt, "config", "--file", rules, "--unset-all", "remote.origin.url")
        run.git(wt, "config", "remote.origin.url", "./origin")
        run.git(wt, "config", "--file", rules, f"url.{project}.insteadOf", "./origin")
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(detach, attach)

        main_ref = wt / ".git/refs/heads/main"
        main_ref.write_text(run.git(wt, "rev-parse", "HEAD") + "\n")
        saved = main_ref.read_bytes()
        for broken in (b"", saved[:10]):
            main_ref.write_bytes(broken)
            self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))
        main_ref.write_bytes(saved)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        run.git(wt, "config", "--file", rules, "--unset-all", f"url.{project}.insteadOf")
        run.git(wt, "config", "--file", rules, "--add", "remote.origin.url", "")
        run.git(wt, "config", "--file", rules, "--add", "remote.origin.url", str(project))
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(detach, attach)

        run.git(wt, "config", "--unset-all", "includeIf.onbranch:main.path")
        run.git(wt, "config", "remote.origin.url", str(project))
        topic_rules = str(self.root / "topic.config")
        run.git(wt, "config", "--file", topic_rules, f"url.{nested}.insteadOf", str(project))
        run.git(wt, "config", "includeIf.onbranch:topic.path", topic_rules)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(lambda r: run.git(r, "switch", "topic"), attach)

        # A branch switch before a timeout retry aborts before the second attempt.
        attempts = []
        def switch_on_timeout(cmd, *args, **kwargs):
            if "ls-remote" in cmd:
                attempts.append(cmd)
                run.git(wt, "switch", "topic")
                raise subprocess.TimeoutExpired(cmd, 60)
            return real_run(cmd, *args, **kwargs)
        with patch.object(gitcall, "run_capped", side_effect=switch_on_timeout), patch.object(gitcall.time, "sleep"):
            self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))
        self.assertEqual(len(attempts), 1)

        # A cyclic symref chain fails safely instead of walking forever.
        run.git(wt, "symbolic-ref", "refs/heads/loop_a", "refs/heads/loop_b")
        run.git(wt, "symbolic-ref", "refs/heads/loop_b", "refs/heads/loop_a")
        run.git(wt, "symbolic-ref", "HEAD", "refs/heads/loop_a")
        self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))

        # A partially written or removed includeIf file never leaks its path in errors.
        secret = "tok_cfg_secret_789"
        for name in (f"{secret}.cfg", f"askpass_{secret}.cfg"):
            priv = self.root / "priv"
            if priv.exists():
                shutil.rmtree(priv)
            run.git(self.root, "init", "-b", "main", str(priv))
            run.git(priv, "commit", "--allow-empty", "-m", "priv", env=gitcall.STAMP)
            secret_rules = self.root / name
            run.git(priv, "config", "includeIf.onbranch:main.path", str(secret_rules))
            for step in ("get-url", "config", "stat", "ls-remote"):
                secret_rules.write_text('[remote "origin"]\n url = .\n')

                def corrupt(cmd, *args, _step=step, _rules=secret_rules, **kwargs):
                    if _step in cmd:
                        _rules.write_text("[remote\n")
                    result = real_run(cmd, *args, **kwargs)
                    if _step == "stat" and "--show-origin" in cmd:
                        _rules.unlink()
                    return result

                with patch.object(gitcall, "run_capped", side_effect=corrupt):
                    with self.assertRaises(gitcall.Stopped if name.startswith("askpass_") and step != "stat"
                                           else config.Error) as err:
                        transitions.origin_branch_sha(priv, "origin/main")
                self.assertNotIn(secret, str(err.exception))
                self.assertIsNone(err.exception.__cause__)

        # Reftable repositories (main and linked worktree) watch their reftable stacks.
        rt, rt_wt = self.root / "reftable-work", self.root / "reftable-wt"
        run.git(self.root, "init", "--ref-format=reftable", "-b", "main", str(rt))
        run.git(rt, "commit", "--allow-empty", "-m", "rt", env=gitcall.STAMP)
        run.git(rt, "branch", "topic")
        run.git(rt, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        rt_rules = str(self.root / "rt.config")
        run.git(rt, "config", "--file", rt_rules, "remote.origin.url", str(project))
        run.git(rt, "config", "includeIf.onbranch:main.path", rt_rules)
        run.git(rt, "config", "includeIf.onbranch:wtb.path", rt_rules)
        with patch.object(gitcall, "run_capped", side_effect=around(touch_status, repo=rt)), \
                patch.dict(os.environ, GIT_TRACE="1", GIT_TRACE2="1"):
            self.assertEqual(transitions.upstream_sha(rt, "origin/main"), expected)
        refused(detach, attach, repo=rt)
        run.git(rt, "worktree", "add", "-b", "wtb", str(rt_wt))
        run.git(rt_wt, "symbolic-ref", "refs/heads/rt_cur", "refs/heads/wtb")
        run.git(rt_wt, "symbolic-ref", "HEAD", "refs/heads/rt_cur")
        self.assertEqual(transitions.upstream_sha(rt_wt, "origin/main"), expected)
        refused(lambda _r: run.git(rt, "symbolic-ref", "refs/heads/rt_cur", "refs/heads/topic"),
                lambda _r: run.git(rt, "symbolic-ref", "refs/heads/rt_cur", "refs/heads/wtb"),
                repo=rt_wt)
        rt_store = rt / ".git/reftable"
        rt_live, rt_bak, rt_alt = (self.root / n for n in ("rt-live", "rt-bak", "rt-alt"))
        rt_store.rename(rt_live)
        rt_store.symlink_to(rt_live, target_is_directory=True)
        shutil.copytree(rt_live, rt_bak)
        run.git(rt, "symbolic-ref", "HEAD", "refs/heads/topic")
        rt_live.rename(rt_alt)
        rt_bak.rename(rt_live)
        self.assertEqual(transitions.upstream_sha(rt, "origin/main"), expected)
        refused(lambda _r: (rt_live.rename(rt_bak), rt_alt.rename(rt_live)),
                lambda _r: (rt_live.rename(rt_alt), rt_bak.rename(rt_live)), repo=rt)

    def test_upstream_sha_refuses_worktree_and_empty_include_overrides(self):
        project, wt = self.root / "team", self.root / "work"
        nested = wt / "origin"
        for repo in (project, wt, nested):
            run.git(self.root, "init", "-b", "main", str(repo))
            run.git(repo, "commit", "--allow-empty", "-m", repo.name, env=gitcall.STAMP)
        expected, other = (run.git(r, "rev-parse", "HEAD") for r in (project, nested))
        self.assertNotEqual(expected, other)
        run.git(wt, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        run.git(wt, "config", "remote.origin.url", "../team")
        real_run = gitcall.run_capped

        def around(hide, restore=None, repo=wt):
            def intercept(cmd, *args, **kwargs):
                if "ls-remote" not in cmd:
                    return real_run(cmd, *args, **kwargs)
                hide(repo)
                try:
                    return real_run(cmd, *args, **kwargs)
                finally:
                    if restore:
                        restore(repo)
            return intercept

        def refused(hide, restore, repo=wt):
            with patch.object(gitcall, "run_capped", side_effect=around(hide, restore, repo)):
                self.assertIsNone(transitions.upstream_sha(repo, "origin/main"))

        def status_lock(repo):
            lock = gitcall.git_dir(repo) / "index.lock"
            lock.write_bytes(b"")
            lock.unlink()
            run.git(repo, "status", "--short", env={"GIT_OPTIONAL_LOCKS": "1"})

        # Ordinary projects without worktreeConfig enabled never ask git_dir and tolerate status locks.
        for enabled in (None, "false"):
            if enabled is not None:
                run.git(wt, "config", "extensions.worktreeConfig", enabled)
            with patch.object(gitcall, "run_capped", side_effect=around(status_lock)):
                self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            with patch.object(gitcall, "git_dir", side_effect=AssertionError("no git_dir")):
                self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        run.git(wt, "config", "extensions.worktreeConfig", "true")
        with patch.object(gitcall, "run_capped", side_effect=around(status_lock)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        # Transient worktree override: first when config.worktree is absent, then when it exists empty.
        add_empty = lambda r: run.git(r, "config", "--worktree", "--add", "remote.origin.url", "")
        unset_wt = lambda r: run.git(r, "config", "--worktree", "--unset-all", "remote.origin.url")
        refused(add_empty, unset_wt)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(add_empty, unset_wt)

        # Initially empty included files (absolute, relative, %(prefix)/, tilde) modified and emptied.
        own = gitcall.git_dir(wt)
        profiles, rel_inc, prefix_inc, home_inc = (
            self.root / "default", own / "local.cfg", self.root / "prefix.cfg", self.root / "home.cfg")
        for f in (profiles, rel_inc, prefix_inc, home_inc):
            f.touch()
        def refused_file(target_file, repo=wt):
            refused(lambda _r: run.git(repo, "config", "--file", str(target_file), "remote.origin.url", ""),
                    lambda _r: run.git(repo, "config", "--file", str(target_file), "--unset-all", "remote.origin.url"),
                    repo=repo)
        git_prefix = run.git(wt, "config", "--file", os.devnull, "--path", "--default", "%(prefix)/", "--get", "a.b")
        for target_file, setting in ((profiles, str(profiles)), (rel_inc, "local.cfg"),
                                     (prefix_inc, "%(prefix)/" + os.path.relpath(prefix_inc, git_prefix))):
            run.git(wt, "config", "--worktree", "include.path", setting)
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            refused_file(target_file)
            run.git(wt, "config", "--worktree", "--unset-all", "include.path")
        run.git(wt, "config", "--worktree", "include.path", "~/home.cfg")
        with patch.dict(os.environ, HOME=str(self.root)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            refused_file(home_inc)
        run.git(wt, "config", "--worktree", "--unset-all", "include.path")

        # Relinked config.worktree (direct and chained) and edited symlink target are refused.
        offline = self.root / "offline"
        run.git(wt, "config", "--file", str(offline), "remote.origin.url", "")
        worktree, mid = own / "config.worktree", self.root / "mid"
        def select(link, target):
            tmp = link.parent / f".{link.name}.new"
            tmp.symlink_to(target)
            tmp.replace(link)
        select(worktree, profiles)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(lambda _r: select(worktree, offline), lambda _r: select(worktree, profiles))
        refused_file(profiles)
        select(mid, profiles)
        select(worktree, mid)
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        refused(lambda _r: select(mid, offline), lambda _r: select(mid, profiles))
        worktree.unlink()

        # Timeout retry aborts before the second ls-remote if config.worktree changed.
        attempts = []
        def write_on_timeout(cmd, *args, **kwargs):
            if "ls-remote" in cmd:
                attempts.append(cmd)
                add_empty(wt)
                unset_wt(wt)
                raise subprocess.TimeoutExpired(cmd, 60)
            return real_run(cmd, *args, **kwargs)
        with patch.object(gitcall, "run_capped", side_effect=write_on_timeout), patch.object(gitcall.time, "sleep"):
            self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))
        self.assertEqual(len(attempts), 1)

        # Inactive includeIf symlink cycle does not block a stable checkout.
        loop_a, loop_b = self.root / "loop-a", self.root / "loop-b"
        loop_a.symlink_to(loop_b.name)
        loop_b.symlink_to(loop_a.name)
        run.git(wt, "config", "--worktree", "includeIf.gitdir:/other-projects/.path", str(loop_a))
        self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        # Linked worktree tolerates status locks and refuses worktree/include/.git/alias swaps.
        linked, decoy = self.root / "linked", self.root / "decoy"
        run.git(wt, "worktree", "add", "-b", "topic", str(linked))
        run.git(wt, "worktree", "add", "-b", "decoy", str(decoy))
        (linked / "origin").symlink_to(nested)
        with patch.object(gitcall, "run_capped", side_effect=around(status_lock, repo=linked)):
            self.assertEqual(transitions.upstream_sha(linked, "origin/main"), expected)
        refused(add_empty, unset_wt, repo=linked)
        linked_own, decoy_own = gitcall.git_dir(linked), gitcall.git_dir(decoy)
        linked_rel = linked_own / "extra.cfg"
        linked_rel.touch()
        run.git(linked, "config", "--worktree", "include.path", "extra.cfg")
        self.assertEqual(transitions.upstream_sha(linked, "origin/main"), expected)
        refused_file(linked_rel, repo=linked)
        run.git(decoy, "config", "--worktree", "remote.origin.url", "")
        saved_dotgit, decoy_dotgit = (linked / ".git").read_bytes(), (decoy / ".git").read_bytes()
        def write_dotgit(data):
            tmp = linked / ".git.new"
            tmp.write_bytes(data)
            tmp.replace(linked / ".git")
        refused(lambda _r: write_dotgit(decoy_dotgit), lambda _r: write_dotgit(saved_dotgit), repo=linked)
        alias = self.root / "active-wt"
        select(alias, linked_own)
        write_dotgit(f"gitdir: {alias}\n".encode())
        self.assertEqual(transitions.upstream_sha(linked, "origin/main"), expected)
        refused(lambda _r: select(alias, decoy_own), lambda _r: select(alias, linked_own), repo=linked)
        for ptr in (linked / ".git", linked_own / "commondir"):
            saved_ptr = ptr.read_bytes()
            ptr.write_bytes(saved_ptr.rstrip(b"\n") + b"\0\n")
            self.assertEqual(transitions.upstream_sha(linked, "origin/main"), expected)
            ptr.write_bytes(saved_ptr)

    def test_upstream_sha_refuses_empty_top_level_config_overrides(self):
        source, wt, mirror = self.root / "source", self.root / "work", self.root / "mirror"
        for repo in (source, mirror):
            run.git(self.root, "init", "-b", "main", str(repo))
            run.git(repo, "commit", "--allow-empty", "-m", repo.name, env=gitcall.STAMP)
        run.git(self.root, "clone", str(source), str(wt))
        expected, other = (run.git(r, "rev-parse", "HEAD") for r in (source, mirror))
        self.assertNotEqual(expected, other)
        key = f"url.{mirror}.insteadOf"
        real_run = gitcall.run_capped

        def clean_env(**extra):
            env = {k: v for k, v in os.environ.items()
                   if k not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                                "GIT_CONFIG_NOSYSTEM", "XDG_CONFIG_HOME")}
            env.update(extra)
            return patch.dict(os.environ, env, clear=True)

        def transient_rewrite(target_file, repo=wt):
            def intercept(cmd, *args, **kwargs):
                if "ls-remote" not in cmd:
                    return real_run(cmd, *args, **kwargs)
                run.git(repo, "config", "--file", str(target_file), key, str(source))
                try:
                    return real_run(cmd, *args, **kwargs)
                finally:
                    run.git(repo, "config", "--file", str(target_file), "--unset-all", key)
            return intercept

        def check_refused(target_file, env_vars, repo=wt):
            with clean_env(**env_vars):
                self.assertEqual(transitions.upstream_sha(repo, "origin/main"), expected)
                with patch.object(gitcall, "run_capped", side_effect=transient_rewrite(target_file, repo)):
                    self.assertIsNone(transitions.upstream_sha(repo, "origin/main"))

        # GIT_CONFIG_GLOBAL: absent, empty, relative, and symlinked.
        global_cfg = self.root / "global.cfg"
        check_refused(global_cfg, {"GIT_CONFIG_GLOBAL": str(global_cfg), "GIT_CONFIG_NOSYSTEM": "1"})
        check_refused(global_cfg, {"GIT_CONFIG_GLOBAL": str(global_cfg), "GIT_CONFIG_NOSYSTEM": "1"})
        rel_cfg = wt / "rel.gitconfig"
        rel_cfg.touch()
        check_refused(rel_cfg, {"GIT_CONFIG_GLOBAL": "rel.gitconfig", "GIT_CONFIG_NOSYSTEM": "1"})
        link_cfg = self.root / "link.gitconfig"
        link_cfg.symlink_to(global_cfg)
        mirror_cfg = self.root / "mirror.gitconfig"
        run.git(wt, "config", "--file", str(mirror_cfg), key, str(source))

        def swap_link(cmd, *args, **kwargs):
            if "ls-remote" not in cmd:
                return real_run(cmd, *args, **kwargs)
            saved = link_cfg.readlink()
            tmp = self.root / ".link.new"
            tmp.symlink_to(mirror_cfg)
            tmp.replace(link_cfg)
            try:
                return real_run(cmd, *args, **kwargs)
            finally:
                tmp.symlink_to(saved)
                tmp.replace(link_cfg)

        with clean_env(GIT_CONFIG_GLOBAL=str(link_cfg), GIT_CONFIG_NOSYSTEM="1"):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            with patch.object(gitcall, "run_capped", side_effect=swap_link):
                self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))

        # Default global files: $HOME/.gitconfig, $HOME/.config/git/config, and $XDG_CONFIG_HOME/git/config.
        home = self.root / "home"
        xdg = self.root / "xdg"
        home_cfg = home / ".gitconfig"
        default_xdg_cfg = home / ".config/git/config"
        custom_xdg_cfg = xdg / "git/config"
        for cfg_file in (home_cfg, default_xdg_cfg, custom_xdg_cfg):
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.touch()
        check_refused(home_cfg, {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"})
        check_refused(default_xdg_cfg, {"HOME": str(home), "XDG_CONFIG_HOME": "", "GIT_CONFIG_NOSYSTEM": "1"})
        check_refused(custom_xdg_cfg, {"HOME": str(home), "XDG_CONFIG_HOME": str(xdg), "GIT_CONFIG_NOSYSTEM": "1"})
        # Disabled global config ignores unrelated edits to $HOME/.gitconfig.
        with clean_env(HOME=str(home), GIT_CONFIG_GLOBAL="", GIT_CONFIG_NOSYSTEM="1"), \
                patch.object(gitcall, "run_capped", side_effect=transient_rewrite(home_cfg)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        # GIT_CONFIG_SYSTEM: active when NOSYSTEM is unset/falsy, ignored when NOSYSTEM is truthy.
        sys_cfg = self.root / "system.cfg"
        sys_cfg.touch()
        # Binary literals depend on the host's Git and C library.
        zeros = ["", "0", "00"]
        if gitcall.tool_run(["git", "-C", str(wt), "config", "--list"],
                            env={"GIT_CONFIG_NOSYSTEM": "0b0", "GIT_CONFIG_SYSTEM": str(sys_cfg)})[0] == 0:
            zeros.append("0b0")
        for nosys in zeros:
            check_refused(sys_cfg, {"GIT_CONFIG_SYSTEM": str(sys_cfg), "GIT_CONFIG_NOSYSTEM": nosys,
                                    "GIT_CONFIG_GLOBAL": ""})
        for nosys in ("1", "010"):
            with clean_env(GIT_CONFIG_SYSTEM=str(sys_cfg), GIT_CONFIG_NOSYSTEM=nosys, GIT_CONFIG_GLOBAL=""), \
                    patch.object(gitcall, "run_capped", side_effect=transient_rewrite(sys_cfg)):
                self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        # Empty local config is never accepted without a repo-configured origin; linked worktrees
        # still refuse transient global overrides.
        linked = self.root / "linked-top"
        run.git(wt, "worktree", "add", "-b", "topic", str(linked))
        check_refused(global_cfg, {"GIT_CONFIG_GLOBAL": str(global_cfg), "GIT_CONFIG_NOSYSTEM": "1"},
                      repo=linked)
        # An active GIT_CONFIG_GLOBAL override ignores unrelated edits to $HOME/.gitconfig.
        with clean_env(HOME=str(home), GIT_CONFIG_GLOBAL=str(global_cfg), GIT_CONFIG_NOSYSTEM="1"), \
                patch.object(gitcall, "run_capped", side_effect=transient_rewrite(home_cfg)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        # Timeout retry aborts before the second ls-remote if an empty global config changed.
        attempts = []

        def rewrite_on_timeout(cmd, *args, **kwargs):
            if "ls-remote" in cmd:
                attempts.append(cmd)
                run.git(wt, "config", "--file", str(global_cfg), key, str(source))
                run.git(wt, "config", "--file", str(global_cfg), "--unset-all", key)
                raise subprocess.TimeoutExpired(cmd, 60)
            return real_run(cmd, *args, **kwargs)

        with clean_env(GIT_CONFIG_GLOBAL=str(global_cfg), GIT_CONFIG_NOSYSTEM="1"), \
                patch.object(gitcall, "run_capped", side_effect=rewrite_on_timeout), \
                patch.object(gitcall.time, "sleep"):
            self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))
        self.assertEqual(len(attempts), 1)

        # Selected Git's real system config: a symlinked git ignores a sibling etc/gitconfig,
        # while a wrapper's active system config is watched and a wrapper disabling system config works.
        import shutil
        real_git = shutil.which("git")
        tools = self.root / "tools"
        (tools / "bin").mkdir(parents=True)
        (tools / "etc").mkdir()
        tools_git = tools / "bin/git"
        tools_cfg = tools / "etc/gitconfig"
        tools_cfg.touch()
        tools_git.symlink_to(real_git)
        tools_path = f"{tools / 'bin'}:{os.environ.get('PATH', '')}"
        with clean_env(HOME=str(home), GIT_CONFIG_GLOBAL="", PATH=tools_path), \
                patch.object(gitcall, "run_capped", side_effect=transient_rewrite(tools_cfg)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        tools_git.unlink()
        other_sys = self.root / "other-system.cfg"
        other_sys.touch()
        # A wrapper overrides the caller's profile with a relative symlink for this repo's GIT_DIR.
        tools_git.write_text(
            f'#!/bin/sh\ncase "$GIT_DIR" in\n  "{self.root}"/*) export GIT_CONFIG_SYSTEM="../{link_cfg.name}" ;;\n'
            f'  *) export GIT_CONFIG_SYSTEM="{other_sys}" ;;\nesac\nexec "{real_git}" "$@"\n'
        )
        tools_git.chmod(0o755)
        profile = dict(HOME=str(home), GIT_CONFIG_GLOBAL="", PATH=tools_path)
        override = dict(profile, GIT_CONFIG_SYSTEM=str(other_sys), GIT_CONFIG_NOSYSTEM=zeros[-1])
        for caller in (profile, override):
            check_refused(link_cfg, caller)
            with clean_env(**caller), \
                    patch.object(gitcall, "run_capped", side_effect=transient_rewrite(other_sys)):
                self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
        # Older Git (< 2.42) exits 129 on `git var GIT_CONFIG_SYSTEM`.
        def older_git(during):
            def intercept(cmd, *args, **kwargs):
                if cmd[-2:] == ["var", "GIT_CONFIG_SYSTEM"]:
                    return real_run([*cmd[:-1], "UNKNOWN_VARIABLE"], *args, **kwargs)
                return during(cmd, *args, **kwargs)
            return patch.object(gitcall, "run_capped", side_effect=intercept)

        def check_legacy_link(caller):
            with clean_env(**caller), older_git(real_run):
                self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)
            with clean_env(**caller), older_git(swap_link):
                self.assertIsNone(transitions.upstream_sha(wt, "origin/main"))

        check_legacy_link(profile)
        check_legacy_link(override)
        # Even with no resolvable editor argument, the wrapper's link can select a mirror.
        link_cfg.unlink()
        link_cfg.symlink_to("unmounted/system")
        check_legacy_link(profile)

        # Git removes current/.. before following symlinks. The wrapper's editor must stay closed.
        (self.root / "versions/v1").mkdir(parents=True)
        (self.root / "current").symlink_to("versions/v1")
        editor = self.root / "editor"
        editor.write_text(f'#!/bin/sh\ntouch "{self.root}/opened"\n')
        editor.chmod(0o755)
        tools_git.write_text(
            f'#!/bin/sh\nexport GIT_EDITOR="{editor}" GIT_CONFIG_SYSTEM="{self.root}/current/../{link_cfg.name}"\n'
            f'exec "{real_git}" "$@"\n'
        )
        link_cfg.unlink()
        link_cfg.symlink_to(global_cfg)
        check_legacy_link(profile)
        self.assertFalse((self.root / "opened").exists())

        tools_git.write_text(
            f'#!/bin/sh\nexport GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_SYSTEM="{tools_cfg}"\nexec "{real_git}" "$@"\n'
        )
        with clean_env(**profile, GIT_TRACE="1"):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

        with clean_env(**profile), older_git(transient_rewrite(tools_cfg)):
            self.assertEqual(transitions.upstream_sha(wt, "origin/main"), expected)

    def test_a_base_race_waits_for_known_mergeability_before_retrying(self):
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        seen = []

        def fake_gh(cwd, *args, **kwargs):
            seen.append(args[0])
            if args[:2] == ("pr", "merge"):
                return (1, BASE_RACE) if len(seen) == 1 else (0, "merged")
            if args[0] == "api":
                return 0, on_github(wt, mergeable=seen.count("api") > 1 or None)
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep") as slept:
            self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(seen, ["pr", "api", "api", "pr", "api"])
        self.assertEqual([call.args[0] for call in slept.call_args_list if call.args[0] >= 60],
                         [60, 300])

    def test_a_github_5xx_on_the_merge_is_rechecked_and_a_merge_it_made_counts(self):
        # GitHub's own 504 may have merged anyway: the re-check finds it merged, and the run
        # lands rather than ending with a CLEAN PR left open
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        seen = []

        def fake_gh(cwd, *args, **kwargs):
            seen.append(args[0])
            if args[:2] == ("pr", "merge"):
                return 1, GITHUB_504
            if args[0] == "api":
                return 0, on_github(wt, "merged", lp.state["delivery_sha"], mergeable=None)
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep") as slept:
            self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(seen, ["pr", "api"])
        self.assertTrue(record.read_state(run_dir)["merged"])
        self.assertEqual([call.args[0] for call in slept.call_args_list if call.args[0] >= 60],
                         [60])
        self.assertIn(f"WARN gh pr merge exited 1, yet GitHub merged the PR: {GITHUB_504[-400:]}",
                      self.log_text(run_dir))

    def test_a_github_5xx_on_the_merge_is_tried_again(self):
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        seen = []

        def fake_gh(cwd, *args, **kwargs):
            seen.append(args[0])
            if args[:2] == ("pr", "merge"):
                return (1, GITHUB_504) if len(seen) == 1 else (0, "merged")
            if args[0] == "api":
                return 0, on_github(wt)
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep") as slept:
            self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(seen, ["pr", "api", "pr", "api"])
        self.assertTrue(record.read_state(run_dir)["merged"])

    def test_a_merge_github_is_still_making_is_tried_again_while_the_pr_is_open(self):
        # GitHub may still be making the merge a 5xx answered: it is waited for and the PR read
        # again, and one still open is asked to merge again within the same retries
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        seen = []

        def fake_gh(cwd, *args, **kwargs):
            seen.append(args[0])
            if args[:2] == ("pr", "merge"):
                return (1, IN_PROGRESS) if len(seen) == 1 else (0, "merged")
            if args[0] == "api":
                return 0, on_github(wt)
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep") as slept:
            self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(seen, ["pr", "api", "pr", "api"])
        self.assertTrue(record.read_state(run_dir)["merged"])
        self.assertEqual([call.args[0] for call in slept.call_args_list if call.args[0] >= 60],
                         [60])

    def test_a_merge_github_refused_before_it_saw_the_pushed_head_is_tried_again(self):
        # GitHub can answer `Pull Request is not mergeable` for a head pushed seconds before,
        # while it has not yet worked out whether it merges: it is asked again while it says
        # UNKNOWN, a bounded number of times, and a PR it calls CLEAN is merged on a second
        # try; one it calls BLOCKED, or never works out, still ends the run as before
        unknown = ["UNKNOWN"] * (delivery.GITHUB_RETRIES + 1)
        for answers, merged in ((["CLEAN"], True), (["UNKNOWN", "UNKNOWN", "CLEAN"], True),
                                (unknown, False), (["BLOCKED"], False)):
            with self.subTest(answers=answers):
                root = self.root / f"{len(answers)}-{answers[-1].lower()}"
                root.mkdir()
                _, _, wt = make_repos(root)
                lp, run_dir, _ = make_loop(root, wt)
                seen, asked = [], iter(answers)

                def fake_gh(cwd, *args, **kwargs):
                    seen.append(args[1])
                    if args[:2] == ("pr", "merge"):
                        return (1, NOT_YET) if seen.count("merge") == 1 else (0, "merged")
                    if args[:2] == ("pr", "view") and "mergeStateStatus" in args:
                        return 0, next(asked)
                    if args[0] == "api":
                        return 0, on_github(wt)
                    raise AssertionError(args)

                with patch.object(gitcall, "gh", side_effect=fake_gh), \
                        patch.object(run.time, "sleep") as slept:
                    self.assertEqual(bool(landing(lp, lambda: run.do_merge(lp, URL, "origin/main"))),
                                     merged)
                state = record.read_state(run_dir)
                self.assertEqual(bool(state.get("merged")), merged)
                self.assertEqual(seen.count("merge"), 2 if merged else 1)
                self.assertEqual(next(asked, None), None)       # every answer was asked for
                self.assertEqual([call.args[0] for call in slept.call_args_list
                                  if call.args[0] == delivery.CHECKS_POLL], [delivery.CHECKS_POLL] * (len(answers) - 1))
                if not merged:
                    self.assertIn(f"with the PR {answers[-1]}", state["merge_note"])

    def test_a_merge_racing_its_own_push_is_tried_again_unless_the_head_moved(self):
        # GitHub can answer `Head branch was modified` for a head it has not yet taken in from
        # the delivery's own push: the re-check finds the pushed head and the merge goes
        # through; a head that really is another commit still ends the run
        for head, merged in (("delivered", True), ("0" * 40, False)):
            with self.subTest(head=head):
                root = self.root / head[:4]
                root.mkdir()
                _, owner, wt = make_repos(root)
                lp, run_dir, _ = make_loop(root, wt)
                run.git(owner, "branch", "ak/test")         # another commit than the delivery
                seen = []

                def fake_gh(cwd, *args, **kwargs):
                    seen.append(args[0])
                    if args[:2] == ("pr", "merge"):
                        return (1, HEAD_RACE) if len(seen) == 1 else (0, "merged")
                    if args[0] == "api":
                        return 0, on_github(wt if merged else owner)
                    raise AssertionError(args)

                with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep"):
                    self.assertEqual(bool(landing(lp, lambda: run.do_merge(lp, URL, "origin/main"))),
                                     merged)
                self.assertEqual(seen, ["pr", "api", "pr", "api"] if merged else ["pr", "api"])
                state = record.read_state(run_dir)
                self.assertEqual(bool(state.get("merged")), merged)
                if not merged:
                    self.assertIn("PR head or target changed since PASS", state["merge_note"])

    def test_the_revert_line_is_asked_for_once_whatever_github_answers(self):
        # the merge is done: a read or update after it that times out, or fails while the
        # allowance is spent, is logged, never asked again or waited out
        real = gitcall.run_capped
        spent = json.dumps({"resources": {name: {"remaining": 0, "reset": 2_000_000_000}
                                          for name in ("core", "graphql")}})
        for failing in ("read", "update"):
            for answer in ("timeout", "spent"):
                with self.subTest(failing=failing, answer=answer):
                    root = self.root / f"{failing}-{answer}"
                    root.mkdir()
                    origin, _, wt = make_repos(root, "fixture/repo.git")
                    lp, run_dir, _ = make_loop(root, wt)
                    lp.state["delivery_origin"] = str(origin)
                    asked = []

                    def run_capped(cmd, **kwargs):
                        if cmd[0] != "gh":
                            return real(cmd, **kwargs)
                        asked.append(cmd[1:6] if "-X" in cmd else cmd[1:5] if "--hostname" in cmd else cmd[1:3])
                        if cmd[1:3] == ["pr", "merge"]:
                            return subprocess.CompletedProcess(cmd, 0, "", "")
                        if cmd[1:5] == ["api", "--hostname", "github.com", "graphql"]:
                            return subprocess.CompletedProcess(
                                cmd, 0, json.dumps({"data": {"updateRefs": {"clientMutationId": None}}}), "")
                        if cmd[1:] == ["api", "rate_limit"]:
                            return subprocess.CompletedProcess(cmd, 0, spent, "")
                        if ("PATCH" in cmd) == (failing == "update"):
                            if answer == "timeout":
                                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
                            return subprocess.CompletedProcess(cmd, 1, "", "API rate limit exceeded")
                        repo = {"full_name": "fixture/repo", "clone_url": str(origin), "node_id": "R_fixture"}
                        return subprocess.CompletedProcess(cmd, 0, json.dumps(
                            {"number": 7, "state": "closed", "merged": True, "merge_commit_sha": "a" * 40,
                             "body": "b", "base": {"ref": "main", "repo": repo},
                             "head": {"sha": lp.state["delivery_sha"], "ref": "ak/test", "repo": repo}}), "")

                    with patch.object(gitcall, "run_capped", side_effect=run_capped), \
                            patch.object(gitcall._RUN_CONTEXT, "state", {"run_id": run_dir.name},
                                         create=True), \
                            patch.object(model_turns, "run_wait", side_effect=AssertionError("waited")):
                        self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
                    self.assertEqual(asked, [["pr", "merge"], ["api", "--hostname", "github.com", "repos/fixture/repo/pulls/7"],
                                             *([] if failing == "read" else
                                               [["api", "--hostname", "github.com", "-X", "PATCH"],
                                                ["api", "--hostname", "github.com", "graphql"]])])
                    self.assertTrue(record.read_state(run_dir)["merged"])
                    self.assertIn(f"WARN could not add how to revert it to {URL}" if failing == "update" else
                                  f"WARN left the description and head branch of {URL}", self.log_text(run_dir))

    def test_an_own_pr_merge_asks_again_after_a_github_5xx(self):
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        lp.state["own_orchestrator"] = "opus"
        merges = []

        def fake_gh(cwd, *args, **kwargs):
            if args[:4] == ("api", "--hostname", "github.com", "repos/fixture/repo/pulls/7"):
                return 0, on_github(wt)
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                return (1, GITHUB_504) if len(merges) == 1 else (0, "merged")
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), \
                patch.object(delivery, "checks", return_value=(True, "")), \
                patch.object(delivery, "join_line", side_effect=lambda lp, _upstream, deliver:
                             landing(lp, deliver=deliver)), patch.object(delivery, "merge_lock", lambda lp, upstream: nullcontext()), \
                patch.object(run.time, "sleep") as slept:
            self.assertTrue(run.merge_own_pr(lp, URL))
        self.assertEqual(len(merges), 2)
        self.assertTrue(record.read_state(run_dir)["merged"])
        self.assertEqual([call.args[0] for call in slept.call_args_list if call.args[0] >= 60],
                         [60])

    def test_an_own_pr_shows_landing_squares_through_merge_retries(self):
        from agentkit import menu
        for path in ("woken", "after_review", "after_conflict"):
            with self.subTest(path=path):
                root = Path(tempfile.mkdtemp(dir=self.root))
                origin, owner, wt = make_repos(root)
                if path == "after_conflict":
                    conflict(owner, wt)
                run.git(wt, "push", "origin", "ak/test")
                lp, run_dir, _ = make_loop(root, wt)
                head = lp.state["delivery_sha"]
                line = delivery.turn_path(lp, "origin/main").name
                lp.state.update(own_pr=True, review_pr=URL, own_orchestrator="opus",
                                step="reviewer", head_sha=head, **record.process_owner())
                if path == "woken":
                    lp.state["waiting_on"] = {"line": line, "land": lp.state["review"]["tree_sha"],
                                              "joined": 1}
                lp.write()
                merges, seen, during_integrate = [], [], []

                def fake_gh(cwd, *args, **kwargs):
                    if args[:2] == ("pr", "merge"):
                        merges.append(args)
                        return (1, GITHUB_504) if len(merges) == 1 else (0, "merged")
                    if args[:4] == ("api", "--hostname", "github.com", "repos/fixture/repo/pulls/7"):
                        return 0, on_github(origin, head=lp.state["delivery_sha"])
                    if "graphql" in args:
                        return 0, json.dumps("default body")
                    raise AssertionError(args)

                def pause(seconds):
                    saved = record.read_state(run_dir)
                    seen.extend(menu.own_tasks([(run_dir, saved)], now=at) for at in (410, 460))

                real_integrate = roundloop.integrate

                def observe_integrate(*args, **kwargs):
                    during_integrate.append(record.read_state(run_dir).get("step"))
                    return real_integrate(*args, **kwargs)

                with patch.object(gitcall, "gh", side_effect=fake_gh), \
                        patch.object(delivery, "checks", return_value=(True, "")), \
                        patch.object(delivery, "_merges_ahead", return_value=(True, "")), \
                        patch.object(roundloop, "integrate", side_effect=observe_integrate), \
                        patch.object(roundloop, "execute", side_effect=lambda *a: resolve(wt)), \
                        patch.object(delivery, "time", wraps=delivery.time) as clock, \
                        patch.object(model_turns, "time", clock):
                    clock.time.return_value = 400
                    clock.sleep.side_effect = pause
                    self.assertTrue(delivery.merge_own_pr(lp, URL))
                self.assertEqual(seen, [[(2, "waiting")], [(2, "moving")]])
                self.assertEqual(record.read_state(run_dir)["step"], "merge")
                self.assertTrue(record.read_state(run_dir)["merged"])
                if path != "woken":
                    self.assertEqual(during_integrate, ["merge"])

    def test_a_merge_github_made_on_the_last_5xx_counts(self):
        # every attempt answers 504 and GitHub merged on the last one: no re-check followed
        # that attempt inside the loop, so the one before parking finds it merged
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        merges = []

        def fake_gh(cwd, *args, **kwargs):
            if args[:2] == ("pr", "merge"):
                merges.append(args)
                return 1, GITHUB_504
            if args[0] == "api" and len(merges) > delivery.GITHUB_RETRIES:
                return 0, on_github(wt, "merged", lp.state["delivery_sha"])
            if args[0] == "api":
                return 0, on_github(wt)
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep"):
            self.assertTrue(landing(lp, lambda: run.do_merge(lp, URL, "origin/main")))
        self.assertEqual(len(merges), delivery.GITHUB_RETRIES + 1)
        state = record.read_state(run_dir)
        self.assertTrue(state["merged"])
        self.assertNotEqual(state.get("state"), "waiting")

    def test_a_merged_pr_that_is_not_the_delivery_is_not_this_runs_merge(self):
        # --match-head-commit refused, or the call failed, and the PR is MERGED: but another
        # writer replaced its head, or retargeted it and merged it elsewhere, so the reviewed
        # work never reached this run's target
        answers = ((1, "GraphQL: Head branch was modified"), (None, "timed out"), (1, GITHUB_504))
        for replaced, answer in ((r, a) for r in ("head", "target") for a in answers):
            with self.subTest(replaced=replaced, answer=answer):
                root = Path(tempfile.mkdtemp(dir=self.root))
                _, _, wt = make_repos(root)
                lp, run_dir, _ = make_loop(root, wt)
                head = "0" * 40 if replaced == "head" else lp.state["delivery_sha"]
                pr = on_github(wt, "merged", head, "release" if replaced == "target" else "main", None)

                def fake_gh(cwd, *args, **kwargs):
                    if args[:2] == ("pr", "merge"):
                        return answer
                    if args[:2] == ("pr", "view") and "-q" in args:
                        return 0, "UNKNOWN"
                    if args[0] == "api":
                        return 0, pr
                    raise AssertionError(args)

                with patch.object(gitcall, "gh", side_effect=fake_gh), patch.object(run.time, "sleep"):
                    try:
                        answered = landing(lp, lambda: run.do_merge(lp, URL, "origin/main"))
                    except run.Stopped:
                        answered = False
                self.assertFalse(answered)
                self.assertFalse(record.read_state(run_dir).get("merged"))

    def test_an_own_pr_merged_into_another_target_is_not_delivered(self):
        # retargeted and merged elsewhere before the line reached it: the target lacks the work
        _, _, wt = make_repos(self.root)
        lp, run_dir, _ = make_loop(self.root, wt)
        lp.state["own_orchestrator"] = "opus"

        def fake_gh(cwd, *args, **kwargs):
            if args[:4] == ("api", "--hostname", "github.com", "repos/fixture/repo/pulls/7"):
                return 0, json.dumps({"state": "closed", "merged": True,
                                      "head": {"sha": lp.state["delivery_sha"]},
                                      "base": {"ref": "release"}})
            raise AssertionError(args)

        with patch.object(gitcall, "gh", side_effect=fake_gh), \
                patch.object(delivery, "checks", return_value=(True, "")), \
                patch.object(delivery, "join_line", side_effect=lambda lp, _upstream, deliver:
                             landing(lp, deliver=deliver)), patch.object(delivery, "merge_lock", lambda lp, upstream: nullcontext()), \
                patch.object(run.time, "sleep"):
            self.assertFalse(run.merge_own_pr(lp, URL))
        self.assertFalse(record.read_state(run_dir).get("merged"))

    def test_an_own_pr_merge_stops_when_its_recheck_stops(self):
        for answer in ((None, "timed out"), (1, "fatal: terminal prompts disabled")):
            with self.subTest(answer=answer):
                root = Path(tempfile.mkdtemp(dir=self.root))
                _, _, wt = make_repos(root)
                lp, run_dir, _ = make_loop(root, wt)
                lp.state["own_orchestrator"] = "opus"
                merges = []

                def fake_gh(cwd, *args, **kwargs):
                    if args[:4] == ("api", "--hostname", "github.com", "repos/fixture/repo/pulls/7"):
                        return answer if merges else (0, on_github(wt))
                    if args[:2] == ("pr", "merge"):
                        merges.append(args)
                        return 1, GITHUB_504
                    raise AssertionError(args)

                with patch.object(gitcall, "gh", side_effect=fake_gh), \
                        patch.object(delivery, "checks", return_value=(True, "")), \
                        patch.object(delivery, "join_line", side_effect=lambda lp, _upstream, deliver:
                                     landing(lp, deliver=deliver)), patch.object(delivery, "merge_lock", lambda lp, upstream: nullcontext()), \
                        patch.object(run.time, "sleep"):
                    with self.assertRaises(run.Stopped):
                        run.merge_own_pr(lp, URL)
                self.assertEqual(len(merges), 1)
                state = record.read_state(run_dir)
                self.assertFalse(state["merged"])
                self.assertIn("line", state["waiting_on"])


if __name__ == "__main__":
    rerun_on_tmpfs(REPO)
    unittest.main(verbosity=2)

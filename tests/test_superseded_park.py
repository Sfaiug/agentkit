"""A parked run whose work a later run merged no longer says needs you.

An `exhausted`, `fail` or `error` run superseded by a later *merged* run -- the
same title, or relaunched `from:` its branch -- is settled: no `needs you`,
not unfinished, and the tick does not resume it. A parked run whose
replacement has not merged still needs you, exactly as before.

Entirely offline: a throwaway HOME, fake run receipts, fake usage providers,
and a fake hook on run.spawn_bg. No real adapter, model call or resume runs.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, run, status, transitions, watch
from agentkit import record

WEEK = 604800
SPENT = ("unfinished review; done-when and review are pending at round 4, but the round "
         "budget (3) is spent; split or re-scope the task")


def meter(name, used, resets_at, window=WEEK):
    return {"name": name, "used": used, "resets_at": resets_at, "window_secs": window,
            "pace": None}


class SupersededPark(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-run-superseded-park-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "TMUX_TMPDIR": str(self.root), "PYTHONDONTWRITEBYTECODE": "1",
            "AK_RUN_ROLE": "orchestrator"}))
        config.ensure_dirs()
        self.cfg = config.load()
        config.save_session(self.cfg, "seat", "fable", ["opus", "astra", "spark"])
        self.now = time.time()
        self.logs = []
        self.log = self.logs.append

    def providers(self, openai_used=10, anthropic_used=100, meta_used=100):
        """Fake usage providers: openai refilled, the rest dry, unless told otherwise."""
        return {
            "anthropic": {"meters": [meter("weekly_all", anthropic_used, self.now + WEEK),
                                     meter("weekly_scoped", anthropic_used, self.now + WEEK)]},
            "openai": {"meters": [meter("weekly", openai_used, self.now + WEEK)]},
            "meta": {"meters": [meter("weekly", meta_used, self.now + WEEK)]},
        }

    def receipt(self, name, **extra):
        run_dir = config.RUNS / name
        run_dir.mkdir(parents=True)
        wt = self.root / f"wt-{name}"
        wt.mkdir(parents=True)
        base = {"run_id": name, "title": f"Parked run ({name})", "state": "exhausted",
                "verdict": None, "executor": "astra", "reviewer": "spark",
                "rounds": 3, "round_summaries": [{}, {}, {}],
                "launched_session": "seat", "repo": str(self.root),
                "worktree": str(wt), "branch": "run-x", "base": "main",
                "base_sha": "0" * 40, "error": SPENT,
                "started_at": self.now - 3600, "finished_at": self.now - 600}
        base.update(extra)
        record.save_state(run_dir, base)
        return run_dir

    def records(self):
        return [(directory, record.read_state(directory)) for directory in config.RUNS.iterdir()]

    def test_exhausted_run_replaced_by_a_merged_retry_is_settled(self):
        parked = self.receipt("20260925-1257-parked", title="Fix the parser")
        self.receipt("20260925-1713-retry", title="Fix the parser", state="pass",
                     verdict="PASS", merged=True, branch="run-y",
                     round_summaries=[{}], error=None,
                     started_at=self.now - 300, finished_at=self.now - 60)
        index = transitions.supersession_index(self.records())
        state = record.read_state(parked)
        self.assertTrue(transitions.is_superseded(state, None, index))
        self.assertTrue(run.settled(state, index))
        self.assertFalse(transitions.unfinished(state, index=index))
        self.assertFalse(menu.v5o_needs_look(state, index=index, now=self.now))
        self.assertEqual(status.status_state_word(state, index), "done")
        # without the index supersession is not read, as with any other ending
        self.assertFalse(run.settled(state))
        self.assertTrue(transitions.unfinished(state))

    def test_a_merged_run_of_that_title_in_another_project_replaces_nothing(self):
        state = record.read_state(self.receipt("20260925-1257-parked", title="Fix the parser"))
        self.receipt("20260925-1713-other", title="Fix the parser", state="pass", merged=True,
                     repo=str(self.root / "elsewhere"), finished_at=self.now - 60)
        records = self.records()
        for index in (None, transitions.supersession_index(records)):
            self.assertIsNone(transitions.superseded_by(state, records, index))

    def test_a_retry_merged_from_the_main_checkout_clears_its_linked_worktree(self):
        main, other = config.CODE / "acme", config.CODE / "other"
        linked = self.root / "linked"
        for repo in (main, other):
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
            subprocess.run(["git", "-C", repo, "-c", "user.name=Test",
                            "-c", "user.email=t@example.org", "commit", "-qm", "init",
                            "--allow-empty"], check=True)
        subprocess.run(["git", "-C", main, "worktree", "add", "-q", "--detach", linked],
                       check=True)

        def settled(name, path, **extra):
            directory = config.RUNS / name
            directory.mkdir(parents=True)
            _, state = run.settle_checkout(directory, {}, meta={"repo": str(path)})
            return dict(state, run_id=name, title="Fix parser", base="main", **extra)

        old = settled("old", linked, state="fail", recovery_pending=True, finished_at=10)
        unrelated = settled("unrelated", other, state="pass", merged=True, finished_at=20)
        self.assertEqual((old["project"], unrelated["project"]), (str(main), str(other)))
        for index in (None, transitions.supersession_index([old, unrelated])):
            self.assertTrue(transitions.unfinished(old, [old, unrelated], index=index))

        retry = settled("retry", main, state="pass", merged=True, finished_at=20)
        self.assertEqual(retry["project"], str(main))
        # Also without a recorded project (legacy receipts or checkouts outside ~/code).
        legacy = {**old, "project": None}
        for target in (old, legacy):
            rows = [target, retry]
            index = transitions.supersession_index(rows)
            peer = transitions.supersession_index([target, record.seat_summary(retry)])
            self.assertFalse(transitions.unfinished(target, rows))
            self.assertFalse(transitions.unfinished(target, index=index))
            self.assertEqual(status.status_state_word(target, index), "done")
            self.assertEqual(status.status_state_word(target, peer), "done")

        # Once the linked worktree is gone, the recorded project still settles the run.
        shutil.rmtree(linked)
        rows = [old, retry]
        index = transitions.supersession_index(rows)
        peer = transitions.supersession_index([old, record.seat_summary(retry)])
        self.assertFalse(transitions.unfinished(old, rows))
        self.assertFalse(transitions.unfinished(old, index=index))
        self.assertEqual(status.status_state_word(old, index), "done")
        self.assertEqual(status.status_state_word(old, peer), "done")

        # A malformed project never crashes or matches an omitted repo.
        omitted = {"run_id": "omitted", "title": "Fix parser", "state": "fail", "finished_at": 10}
        corrupt = {"run_id": "corrupt", "title": "Fix parser", "project": ["acme"],
                   "state": "pass", "merged": True, "finished_at": 20}
        for index in (None, transitions.supersession_index([omitted, corrupt])):
            self.assertIsNone(transitions.superseded_by(omitted, [omitted, corrupt], index))

    def _git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org", *args],
                       check=True)

    def _settled_receipt(self, name, path, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        _, state = run.settle_checkout(directory, {}, meta={"repo": str(path)} if path else {})
        return {**state, "run_id": name, "title": "Fix parser", "base": "main", **extra}

    def _supersession_view(self, old, new):
        rows = [old, new]
        index = transitions.supersession_index(rows)
        peer = transitions.supersession_index([old, record.seat_summary(new)])
        return (transitions.unfinished(old, rows), transitions.unfinished(old, index=index),
                status.status_state_word(old, index), status.status_state_word(old, peer))

    def test_repointed_symlink_and_separate_worktree_projects_do_not_clear_each_other(self):
        api, web = self.root / "src" / "api", config.CODE / "web"
        for repo in (api, web):
            self._git("init", "-q", "-b", "main", repo)
            self._git("-C", repo, "commit", "-qm", repo.name, "--allow-empty")
        current = config.CODE / "current"
        current.symlink_to(api, target_is_directory=True)
        old = self._settled_receipt("old", current, state="fail", recovery_pending=True,
                                    finished_at=10)
        new = self._settled_receipt("new", web, state="pass", merged=True, finished_at=20)
        self.assertEqual((old["project"], new["project"]), (str(current), str(web)))
        self.assertEqual(self._supersession_view(old, new), (True, True, "needs you", "needs you"))

        current.unlink()
        current.symlink_to(web, target_is_directory=True)
        self.assertEqual(self._supersession_view(old, new), (True, True, "needs you", "needs you"))

        # Two separately listed projects under ~/code sharing a git dir outside ~/code stay apart.
        source = self.root / "products"
        self._git("init", "-q", "-b", "main", source)
        self._git("-C", source, "commit", "-qm", "init", "--allow-empty")
        store, docs = config.CODE / "store", config.CODE / "docs"
        for path in (store, docs):
            self._git("-C", source, "worktree", "add", "-q", "-b", path.name, path)
        first = self._settled_receipt("first", store, state="fail", recovery_pending=True,
                                      finished_at=10, base="store")
        second = self._settled_receipt("second", docs, state="pass", merged=True,
                                       finished_at=20, base="docs")
        self.assertEqual((first["project"], second["project"]), (str(store), str(docs)))
        self.assertEqual(self._supersession_view(first, second),
                         (True, True, "needs you", "needs you"))

    def test_from_branch_matches_only_the_clone_owning_that_ref(self):
        own, clone = self.root / "agentkit", config.CODE / "agentkit"
        self._git("init", "-q", "-b", "main", own)
        self._git("-C", own, "commit", "-qm", "init", "--allow-empty")
        self._git("clone", "-q", own, clone)
        for path in (own, clone):
            self._git("-C", path, "switch", "-qc", "ak/fix")
            (path / "work").write_text(path.parent.name)
            self._git("-C", path, "add", "work")
            self._git("-C", path, "commit", "-qm", "local work")
            self._git("-C", path, "switch", "-q", "main")
        old = self._settled_receipt("old", own, state="fail", recovery_pending=True,
                                    finished_at=10, branch="ak/fix")
        new = self._settled_receipt("new", clone, title="Finish lint", state="pass", merged=True,
                                    finished_at=20, **{"from": "ak/fix"})
        self.assertEqual(old["project"], new["project"])
        self.assertNotEqual(old["repo"], new["repo"])
        self.assertEqual(self._supersession_view(old, new), (True, True, "needs you", "needs you"))

    def test_inherited_launch_settles_with_same_checkout_and_after_launch_worktree_removal(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)

        own, clone = self.root / "agentkit", config.CODE / "agentkit"
        self._git("init", "-q", "-b", "main", own)
        self._git("-C", own, "commit", "-qm", "init", "--allow-empty")
        self._git("clone", "-q", own, clone)
        old = self._settled_receipt("old", clone, state="fail", recovery_pending=True,
                                    finished_at=10)
        os.chdir(clone)
        new = self._settled_receipt("new", None, state="pass", merged=True, finished_at=20)
        self.assertEqual(old["repo"], new["repo"])
        self.assertIsNone(new["project"])
        self.assertEqual(self._supersession_view(old, new), (False, False, "done", "done"))

        main, linked, work = config.CODE / "acme", self.root / "seat", config.WT / "first"
        self._git("init", "-q", "-b", "main", main)
        self._git("-C", main, "commit", "-qm", "init", "--allow-empty")
        self._git("-C", main, "worktree", "add", "-q", "--detach", linked)
        os.chdir(linked)
        first = self._settled_receipt("first", None, state="fail", recovery_pending=True,
                                      finished_at=10, branch="ak/fix", worktree=str(work))
        self._git("-C", linked, "worktree", "add", "-q", "-b", "ak/fix", work)
        os.chdir(cwd)
        retry = self._settled_receipt("retry", main, state="pass", merged=True, finished_at=20)
        continued = self._settled_receipt("continued", main, title="Finish fix", state="pass",
                                          merged=True, finished_at=20, **{"from": "ak/fix"})
        self.assertEqual(self._supersession_view(first, retry), (False, False, "done", "done"))
        self._git("-C", main, "worktree", "remove", linked)
        self.assertEqual(self._supersession_view(first, retry), (False, False, "done", "done"))
        self.assertEqual(self._supersession_view(first, continued), (False, False, "done", "done"))

    def test_exhausted_run_with_an_unmerged_replacement_still_needs_you(self):
        parked = self.receipt("20260925-1257-parked", title="Fix the parser")
        self.receipt("20260925-1713-retry", title="Fix the parser", state="fail",
                     verdict="FAIL", branch="run-y", round_summaries=[{}],
                     error="the done-when failed",
                     started_at=self.now - 300, finished_at=self.now - 60)
        index = transitions.supersession_index(self.records())
        state = record.read_state(parked)
        self.assertFalse(run.settled(state, index))
        self.assertTrue(transitions.unfinished(state, index=index))
        self.assertTrue(menu.v5o_needs_look(state, index=index, now=self.now))
        self.assertEqual(status.status_state_word(state, index), "needs you")

    def test_exhausted_run_with_an_unmerged_from_relaunch_still_needs_you(self):
        parked = self.receipt("20260925-1257-parked", title="Fix the parser",
                              branch="ak/parser")
        self.receipt("20260925-1713-relaunch", title="Fix the parser (continued)",
                     state="running", branch="ak/parser-2",
                     **{"from": "ak/parser", "repo": str(self.root)},
                     round_summaries=[{}], error=None,
                     started_at=self.now - 300, finished_at=None)
        records = self.records()
        index = transitions.supersession_index(records)
        state = record.read_state(parked)
        # the orchestrator took the work up again, but it has not merged
        self.assertEqual(transitions.superseded_by(state, records), "20260925-1713-relaunch")
        self.assertIsNone(transitions.superseded_by(state, records, merged_only=True))
        self.assertIsNone(transitions.superseded_by(state, None, index, merged_only=True))
        self.assertFalse(run.settled(state, index))
        self.assertTrue(transitions.unfinished(state, index=index))
        self.assertTrue(menu.v5o_needs_look(state, index=index, now=self.now))
        self.assertEqual(status.status_state_word(state, index), "needs you")

    def test_tick_does_not_resume_a_run_whose_replacement_merged(self):
        quota = self.receipt("20260925-1257-quota", title="Fix the parser",
                             quota_dry=True, error="every provider is out of budget")
        retry_at = self.now - 1
        errored = self.receipt("20260925-1258-error", title="Fix the dial",
                               state="error", error_retry_at=retry_at, error_retries=0,
                               error="executor astra died on API/transport errors")
        (errored / "task.md").write_text("# Fix the dial\n\n## Done when\n\n```bash\ntrue\n```\n")
        self.receipt("20260925-1713-retry", title="Fix the parser", state="pass",
                     verdict="PASS", merged=True, branch="run-y",
                     round_summaries=[{}], error=None,
                     started_at=self.now - 300, finished_at=self.now - 60)
        self.receipt("20260925-1714-retry", title="Fix the dial", state="pass",
                     verdict="PASS", merged=True, branch="run-z",
                     round_summaries=[{}], error=None,
                     started_at=self.now - 300, finished_at=self.now - 60)
        with patch.object(run, "spawn_bg",
                          side_effect=AssertionError("superseded: never resumed")):
            watch.resume_exhausted(self.cfg, self.providers(), log=self.log, now=self.now)
            watch.resume_errored(log=self.log, now=self.now)
        self.assertEqual(self.logs, [])
        self.assertEqual(record.read_state(quota)["state"], "exhausted")
        self.assertEqual(record.read_state(errored)["state"], "error")
        # the stand-down ends what `going` reads: the wait is over, not parked
        quota_state = record.read_state(quota)
        self.assertTrue(quota_state["replaced"])
        self.assertFalse(transitions.going(quota_state))
        errored_state = record.read_state(errored)
        self.assertNotIn("error_retry_at", errored_state)
        self.assertNotIn("error_retries", errored_state)
        self.assertFalse(transitions.going(errored_state))
        index = transitions.supersession_index(self.records())
        self.assertEqual(status.status_state_word(quota_state, index), "done")
        self.assertEqual(status.status_state_word(errored_state, index), "done")
        # ... and the seat's standing done is done, not working above it
        config.plan_path("seat").write_text("- [x] Shipped it\n")
        found = watch.session_state(
            "seat", self.now, session={"name": "seat"}, cfg=self.cfg,
            records=self.records(), live={}, harness="claude", auth_out={}, gh_out={},
            token_out={}, previous={})
        self.assertEqual((found["word"], found["reason"]), ("done", "Shipped it"))


if __name__ == "__main__":
    unittest.main()

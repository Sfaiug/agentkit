"""Admission reserves an open plan outcome in the task's own repository."""

from contextlib import chdir, nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import box, config, gate, gitcall, handback, job as jobs, orch, plan, record, run

SPAWN_BG = run.spawn_bg
SEAT, CHECK, OTHER, SUITE = "fix-api", "test -f api.txt", "test -f web.txt", "test -f suite.txt"


def line(what, project, check=CHECK):
    return plan.compose(what, f"check: `{check}`", project, "2026-12-03 09:00", None)


class ProjectMatchFixture(LiveRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: SEAT, config.RUN_DIR_ENV: "", "AK_PARENT_RUN": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "4"}))
        for obj, attr, value in (
            (box, "check", None), (gate, "seat_full", None), (run, "spawn_bg", 0),
            (run, "preset_models", ("opus", "astra")), (run, "redress_seat", None),
            (handback, "redress_seat", None), (jobs, "spawn_job_bg", 0),
            # told of a run's end, a seat is typed to, or opened again with its model's real program
            (run, "announce", None), (handback, "announce", None),
        ):
            self.stack.enter_context(patch.object(obj, attr, return_value=value))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.alpha, self.beta = self.repo, config.CODE / "beta"
        self.git(self.root, "clone", "-q", self.repo, self.beta)
        for repo, tests in ((self.alpha, "none"), (self.beta, SUITE)):
            (repo / "AGENTS.md").write_text(f"---\ntests: {tests}\nhealth: none\nusers: none\n---\n")
            self.git(repo, "add", "AGENTS.md")
            self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "-qm", "Rules")
            self.git(repo, "update-ref", config.RULES_REF, "HEAD")
        self.cfg = config.load()
        config.save_session(self.cfg, SEAT, "opus", ["opus"],
                            {"cwd": str(self.root), "reviewers": ["astra"]})
        self.plans = (line("Alpha works", plan.named(self.alpha)),
                      line("Alpha other", plan.named(self.alpha), OTHER),
                      line("Beta works", plan.named(self.beta)))
        self.a_line, self.o_line, self.b_line = self.write_plan(*self.plans)
        self.a_md = self.write_task("alpha.md", self.alpha)
        self.o_md = self.write_task("alpha-other.md", self.alpha, OTHER)
        self.b_md = self.write_task("beta.md", self.beta)
        self.folder = self.write_task("folder.md", None, folder=config.HOME / "tasks" / "beta")

    def clear(self):
        for path in (*record.run_dirs(), *jobs.job_dirs()):
            shutil.rmtree(path)

    def write_plan(self, *lines):
        self.clear()
        config.plan_path(SEAT).write_text("\n".join(lines) + "\n")
        return [plan.link(plan.LINE.match(text)) for text in lines]

    def write_task(self, name, repo, *checks, folder=None):
        path = (folder or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        front = f"---\nrepo: {repo}\n---\n" if repo is not None else ""
        body = "\n".join(checks or (CHECK,))
        path.write_text(f"{front}# {path.stem}\n\n## Goal\nShip it.\n\n"
                        f"## Done when\n```bash\n{body}\n```\n")
        return path

    def hold(self, name, plan_line, repo):
        directory = config.RUNS / name
        directory.mkdir()
        record.save_state(directory, {
            "run_id": name, "state": "running", "launched_session": SEAT,
            "plan_line": plan_line, "repo": str(repo), **record.process_owner()})
        return directory

    def capture(self, task, run_dir=None, receipt=None):
        return run.capture_launch(run_dir, {}, cfg=self.cfg, task_file=task, receipt=receipt)

    def make_job(self, *tasks, plan_lines=None):
        return jobs.job_create(self.cfg, tasks, {"--in-order": True}, None, plan_lines=plan_lines)


class DeliveryProjectMatch(ProjectMatchFixture):
    def test_single_and_job_selection(self):
        s1, s2 = self.write_task("s1.md", "none"), self.write_task("s2.md", "none", OTHER)
        for task, want in ((self.b_md, (self.b_line, str(self.beta), False)),
                           (self.folder, (self.b_line, str(self.beta), False)),
                           (s1, (self.a_line, None, True))):
            with self.subTest(single=task.name), chdir(self.alpha):
                self.clear()
                self.assertEqual(run.main([str(task), "--bg"]), 0)
                st = record.read_state(record.run_dirs()[0])
                self.assertEqual((len(record.run_dirs()), st["plan_line"], st["repo"], st["scratch"]),
                                 (1, *want))
        for argv, want in (
            ([str(self.b_md), str(self.a_md), "--in-order", "--bg"],
             [(self.b_line, str(self.beta)), (self.a_line, str(self.alpha))]),
            ([str(s1), str(s2), "--parallel", "2", "--bg"], [(self.a_line, None), (self.o_line, None)]),
        ):
            with self.subTest(job=argv[0]), chdir(self.alpha):
                self.clear()
                self.assertEqual(run.main(argv), 0)
                got = [(t["plan_line"], t["repo"]) for t in jobs.read_job(jobs.job_dirs()[0])["tasks"]]
                self.assertEqual((len(jobs.job_dirs()), got), (1, want))

    def test_job_keeps_its_reserved_check(self):
        # Both checks match the second file, but the first step already took CHECK.
        self.write_task(self.o_md.name, self.alpha, CHECK, OTHER)
        self.assertEqual(run.main([str(self.a_md), str(self.o_md), "--bg"]), 0)
        directory, = jobs.job_dirs()
        saved = jobs.read_job(directory)
        first, second = saved["tasks"]

        def start(step):
            return jobs.job_start_task(self.cfg, directory, step, saved["opts"], lambda _: None)[0]

        self.write_task(self.a_md.name, self.alpha, OTHER)
        with self.assertRaises(jobs.RefusedTask) as refused:
            start(first)
        self.assertIn(CHECK, str(refused.exception))
        self.assertIn("## Done when", str(refused.exception))
        self.assertEqual(record.run_dirs(), [])

        closed = self.plans[1].replace("[ ]", "[x]") + " · done abcdef0"
        plan.write(SEAT, [self.plans[0], closed])
        config.save_session(self.cfg, "fix-web", "opus", ["opus"], {"reviewers": ["astra"]})
        edited = self.o_md.read_text().replace("Ship it.", "Ship the page.").replace(
            f"{CHECK}\n{OTHER}", OTHER + "  # once")
        self.o_md.write_text(edited)
        with patch.dict(os.environ, {config.SESSION_ENV: "fix-web"}):
            run_dir = start(second)
        self.assertEqual((run_dir / "task.md").read_text(), edited)
        for receipt in (second, record.read_state(run_dir)):
            self.assertEqual((receipt["plan_line"], receipt["plan_check"]), (self.o_line, OTHER))

    def test_refuses_beta_when_only_alpha_matches_or_is_free(self):
        stale = {self.b_md.resolve(): self.a_line, self.o_md.resolve(): self.o_line}
        b2 = self.write_task("beta-two.md", self.beta)
        four = self.write_task("four.md", self.beta, CHECK, "test -f a.txt", "test -f b.txt", SUITE)
        for label, planned, holder, msg in (
            ("alpha-only", self.plans[:2], False, "ak plan add"),
            ("beta-taken", self.plans, True, "already serves"),
        ):
            with self.subTest(case=label):
                self.write_plan(*planned)
                if holder:
                    with self.assertRaisesRegex(config.Error, msg):
                        run.main([str(self.b_md), str(b2), "--parallel", "2", "--bg"])
                    self.hold("beta-holder", self.b_line, self.beta)
                for call in (lambda: run.main([str(self.b_md), "--bg"]),
                             lambda: run.main([str(self.a_md), str(self.b_md), "--in-order", "--bg"]),
                             lambda: self.capture(self.b_md),
                             lambda: self.make_job(self.b_md, self.o_md, plan_lines=dict(stale))):
                    with self.assertRaisesRegex(config.Error, msg):
                        call()
                self.assertEqual(([d.name for d in record.run_dirs()], jobs.job_dirs()),
                                 (["beta-holder"] if holder else [], []))
        # A fourth check matching Beta's landing suite still refuses Beta in jobs and preflight.
        self.write_plan(self.plans[0])
        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(self.a_md), str(four), "--in-order", "--bg"])
        self.assertEqual(jobs.job_dirs(), [])
        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(four), "--bg"])
        st = record.read_state(record.run_dirs()[0])
        self.assertEqual((len(record.run_dirs()), st["state"], "ak plan add" in st["error"]),
                         (1, "error", True))

    def test_locked_claim_uses_current_source_and_saved_receipt(self):
        changing = self.write_task("changing.md", self.alpha)
        alpha_other = self.o_md
        real_capture = run.capture_launch

        def switch_before_capture(*args, **kwargs):
            self.write_task("changing.md", self.beta)
            return real_capture(*args, **kwargs)

        with patch.object(run, "capture_launch", side_effect=switch_before_capture):
            self.assertEqual(run.main([str(changing), "--bg"]), 0)
        run_dir, = record.run_dirs()
        st = record.read_state(run_dir)
        self.assertEqual((st["plan_line"], st["repo"]), (self.b_line, str(self.beta)))
        self.assertIn(f"repo: {self.beta}", (run_dir / "task.md").read_text())

        # Retargeting a repo alias after the locked claim cannot split repo from plan_line.
        self.clear()
        alias, swapped = self.root / "current", self.root / "swapped"
        alias.symlink_to(self.beta, target_is_directory=True)
        aliased = self.write_task("aliased.md", alias)

        def retarget(*args, **kwargs):
            result = real_capture(*args, **kwargs)
            swapped.symlink_to(self.alpha, target_is_directory=True)
            swapped.replace(alias)
            return result

        with chdir(self.alpha), patch.object(run, "capture_launch", side_effect=retarget):
            self.assertEqual(run.main([str(aliased), "--bg"]), 0)
        run_dir, = record.run_dirs()
        st = record.read_state(run_dir)
        self.assertEqual((st["plan_line"], st["repo"]), (self.b_line, str(self.beta)))

        # Job launch: task switches Alpha -> Beta between CLI pre-check and job_create.
        self.clear()
        self.write_task("changing.md", self.alpha)
        real_create = jobs.job_create

        def switch_before_job(*args, **kwargs):
            self.write_task("changing.md", self.beta)
            return real_create(*args, **kwargs)

        with patch.object(jobs, "job_create", side_effect=switch_before_job):
            self.assertEqual(run.main([str(changing), str(alpha_other), "--in-order", "--bg"]), 0)
        step = jobs.read_job(jobs.job_dirs()[0])["tasks"][0]
        self.assertEqual((step["plan_line"], step["repo"]), (self.b_line, str(self.beta)))

        for label, src, receipt, want in (
            ("copied-dir", self.folder, None, self.b_line),
            ("saved-repo", self.a_md, {"repo": str(self.beta), "scratch": False}, self.b_line),
            ("saved-scratch", self.b_md, {"repo": None, "scratch": True}, self.a_line),
        ):
            with self.subTest(receipt=label), chdir(self.alpha):
                self.clear()
                existing = config.RUNS / label
                existing.mkdir()
                (existing / "task.md").write_text(src.read_text())
                self.capture(src, existing, receipt)
                self.assertEqual(record.read_state(existing)["plan_line"], want)

        # A nested clone whose .git disappears or turns empty after capture_launch refuses.
        nested = self.alpha / "vendor" / "beta"
        nested.parent.mkdir()
        self.git(self.root, "clone", "-q", self.beta, nested)
        self.git(nested, "update-ref", config.RULES_REF, "HEAD")
        self.write_plan(line("Legacy Beta", "beta"))
        nested_md = self.write_task("nested.md", nested)
        backup, real_preflight = self.root / "beta-git-backup", run.preflight
        for target, empty in (("capture_launch", False), ("capture_launch", True), ("preflight", True)):
            with self.subTest(stage=target, empty_git=empty):
                self.clear()
                real = real_capture if target == "capture_launch" else real_preflight

                def break_git(*args, **kwargs):
                    if target == "preflight":
                        (nested / ".git").rename(backup)
                        (nested / ".git").mkdir()
                        return real(*args, **kwargs)
                    result = real(*args, **kwargs)
                    (nested / ".git").rename(backup)
                    if empty:
                        (nested / ".git").mkdir()
                    return result

                with chdir(self.alpha), patch.object(run, target, side_effect=break_git):
                    with self.assertRaisesRegex(config.Error, "is not a git repository"):
                        run.main([str(nested_md), "--bg"])
                self.assertEqual(record.read_state(record.run_dirs()[0])["state"], "error")
                if empty:
                    (nested / ".git").rmdir()
                backup.rename(nested / ".git")

    def test_the_captured_checkout_meets_the_project_contract(self):
        # `main` checks Alpha, then the copy names Beta: seat capture refuses before a run exists,
        # seatless preflight records the refusal, and resume checks Beta's own contract (not Alpha's GIT_DIR).
        changing = self.write_task("changing.md", self.alpha)
        real_capture, real_contract, real_tool = run.capture_launch, run.require_project_contract, gitcall.tool_run
        failures, unread = [], "fatal: unable to read AGENTS.md"

        def switch_before_capture(*args, **kwargs):
            self.write_task("changing.md", self.beta)
            return real_capture(*args, **kwargs)

        def flaky(cmd, *args, **kwargs):
            if failures and cmd[3:4] == ["show"]:
                issue = failures.pop()
                if isinstance(issue, BaseException):
                    raise issue
                return issue if isinstance(issue, tuple) else (128, "", issue)
            return real_tool(cmd, *args, **kwargs)

        def contract(repo):
            """The contract read, its `git show` in Beta failing as often as `failures` holds."""
            with patch.object(gitcall, "tool_run", side_effect=flaky) if repo == self.beta else nullcontext():
                return real_contract(repo)

        def resume(version):
            """Resume `run_dir` judged on `version`: (returned/raised outcome, checkouts started)."""
            with patch.object(run, "place_here", return_value=None), patch.object(run, "started_on", return_value=version), \
                    patch.object(gitcall, "no_auto_gc", side_effect=config.Error("at work")) as work:
                try:
                    ended = run.main(["resume", run_dir.name])
                except config.Error as exc:
                    ended = str(exc)
            return ended, [call.args[0] for call in work.call_args_list]

        self.stack.enter_context(patch.object(run, "require_project_contract", side_effect=contract))
        who = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
        set_rules = lambda ref: self.git(self.beta, "update-ref", config.RULES_REF, ref)
        (self.beta / "AGENTS.md").write_text("---\nusers: none\n---\n")
        self.git(self.beta, *who, "commit", "-qam", "Rules without contract")
        set_rules("HEAD")
        missing = "is missing tests: .*; health: "
        for seat, ended in ((SEAT, []), ("", ["error"])):
            self.write_task("changing.md", self.alpha)
            with self.subTest(seat=seat), patch.dict(os.environ, {config.SESSION_ENV: seat, "GIT_DIR": str(self.alpha / ".git")}), \
                    patch.object(run, "capture_launch", side_effect=switch_before_capture), \
                    self.assertRaisesRegex(config.Error, missing):
                run.main([str(changing), "--bg"])
            self.assertEqual([record.read_state(d)["state"] for d in record.run_dirs()], ended)
        run_dir, = record.run_dirs()
        # settled before its refusal, so a resume from anywhere still works in Beta, or refuses it
        st = record.read_state(run_dir)
        self.assertEqual((st["repo"], st.get("contract")), (str(self.beta), None))
        for version in ("v1", None):    # queued judgement and skipped-judgement loop both refuse it
            ended, began = resume(version)
            self.assertEqual((ended if version else None, began), (2 if version else None, []))
            self.assertRegex(record.read_state(run_dir)["error"] if version else ended, missing)
        # a read failing while judged in line refuses nothing, excuses no other rule, and retries at work
        self.git(self.beta, *who, "revert", "--no-edit", "HEAD")
        set_rules("HEAD")
        task, saved = run_dir / "task.md", (run_dir / "task.md").read_text()
        task.write_text(saved.replace(CHECK, "\n".join((CHECK, OTHER, "test -f a.txt", "test -f b.txt"))))
        for issue in (unread, OSError("temporary spawn failure")):
            failures.append(issue)
            self.assertEqual((resume("v1"), failures), ((2, []), []))
            self.assertRegex(record.read_state(run_dir)["error"], "4 done-when checks")
        # nor is one that passed paid before the other rules pass: the tip has lost it since
        self.assertEqual(resume("v1"), (2, []))
        task.write_text(saved)
        set_rules("HEAD~1")
        ended, began = resume(None)
        self.assertEqual(began, [])
        self.assertRegex(ended, missing)
        set_rules("HEAD")
        failures.extend((unread, unread))       # in line, then as its work starts
        ended, began = resume("v1")
        self.assertEqual((unread in ended, began, failures), (True, [], []))
        failures.append(unread)
        self.assertEqual((resume("v1"), failures), (("at work", [self.beta]), []))
        # nor does one failing at launch: the checkout it settles is kept, its contract unchecked
        self.clear()
        self.write_task("changing.md", self.alpha)
        failures.append(unread)
        with patch.dict(os.environ, {config.SESSION_ENV: ""}), patch.object(run, "capture_launch", side_effect=switch_before_capture):
            self.assertEqual(run.main([str(changing), "--bg"]), 0)
        st = record.read_state(record.run_dirs()[0])
        self.assertEqual((st["repo"], st.get("contract"), failures), (str(self.beta), None, []))
        # a valid edit, in a clone that has not cached its default branch yet
        self.clear()
        tip = self.git(self.beta, "rev-parse", config.RULES_REF)
        self.git(self.beta, "update-ref", "--no-deref", "-d", config.RULES_REF)
        self.write_task("changing.md", self.alpha)
        with patch.object(run, "capture_launch", side_effect=switch_before_capture):
            self.assertEqual(run.main([str(changing), "--bg"]), 0)
        st = record.read_state(record.run_dirs()[0])
        self.assertEqual((st["repo"], st.get("contract")), (str(self.beta), "checked"))
        # an absent AGENTS.md still refuses under git pathspec, trace or timed-out show
        set_rules(self.base)
        for setting in ("GIT_ICASE_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_TRACE", "GIT_TRACE2", "GIT_TRACE2_EVENT"):
            with self.subTest(env=setting), patch.dict(os.environ, {setting: "1"}), self.assertRaisesRegex(run.Refused, missing):
                run.require_project_contract(self.beta)
        failures.append((None, "", "git show timed out"))
        with self.assertRaisesRegex(run.Refused, missing) as refused:
            run.require_project_contract(self.beta)
        # a new project's session hears here of ak's release kit, by a path that is there
        kit = config.REPO / "tools" / "release.py"
        self.assertIn(f"copy {kit}: ", str(refused.exception))
        self.assertIn("ak's release kit", kit.read_text())
        set_rules(tip)
        # A refusal before the launch saved its limits still applies at rejudgment and at startup.
        self.clear()
        self.write_task("changing.md", self.alpha)
        (self.beta / "AGENTS.md").write_text("---\ntests: none\nhealth: none\nexecutor_lines: 0\n---\n")
        self.git(self.beta, *who, "commit", "-qam", "Disable executors")
        set_rules("HEAD")
        with chdir(self.alpha), patch.dict(os.environ, {config.SESSION_ENV: "", "GIT_DIR": str(self.alpha / ".git")}):
            with patch.object(run, "capture_launch", side_effect=switch_before_capture), \
                    self.assertRaisesRegex(config.Error, "executor_lines = 0"):
                run.main([str(changing), "--bg", "--no-merge"])
            run_dir, = record.run_dirs()
            self.assertEqual(resume("v1"), (2, []))
            self.assertIn("executor_lines = 0", record.read_state(run_dir)["error"])
            ended, began = resume(None)
            self.assertEqual(began, [])
            self.assertIn("executor_lines = 0", ended)
        set_rules(tip)
        self.assertEqual(resume("v1"), ("at work", [self.beta]))
        self.assertEqual(record.read_state(run_dir)["policy"], config.policy(self.beta))
        # an inherited checkout is pinned even when policy or done-when fails in prepare/preflight
        inherited = saved.split("---\n", 2)[2]
        for bad_policy in (False, True):
            self.clear()
            self.write_task("changing.md", self.alpha)
            if bad_policy:
                (self.beta / "AGENTS.md").write_text("---\ntests: none\nhealth: none\nreview_rounds: bad\n---\n")
                self.git(self.beta, *who, "commit", "-qam", "Bad policy")
                set_rules("HEAD")
            def edit_inherited(*args, **kwargs):
                changing.write_text(inherited if bad_policy else inherited.split("## Done when")[0])
                return real_capture(*args, **kwargs)
            with self.subTest(bad_policy=bad_policy), chdir(self.beta), patch.dict(os.environ, {config.SESSION_ENV: ""}), \
                    patch.object(run, "capture_launch", side_effect=edit_inherited), \
                    self.assertRaisesRegex(config.Error, "review_rounds|Done when"):
                run.main([str(changing), "--bg"])
            run_dir, = record.run_dirs()
            st = record.read_state(run_dir)
            self.assertEqual((st["repo"], st.get("contract")), (str(self.beta), None))
            if bad_policy:
                self.git(self.beta, "reset", "-q", "--hard", tip)
                set_rules(tip)
            (run_dir / "task.md").write_text(inherited)
            with chdir(self.alpha), patch.dict(os.environ, {config.SESSION_ENV: ""}):
                self.assertEqual(resume("v1"), ("at work", [self.beta]))
        # a seat launch whose preflight failed, a legacy receipt without contract confirmation, and
        # an older repo-less job step whose source switches after read all refuse on Beta's missing contract
        for legacy in (False, True):
            self.clear()
            self.write_task("changing.md", self.beta)
            if legacy:
                run_dir, _ = real_capture(None, {"--no-merge": True, "--no-worktree": False}, cfg=self.cfg, task_file=changing)
                record.save_state(run_dir, run.interrupt({**record.read_state(run_dir), "repo": str(self.beta),
                    "scratch": False, "no_merge": True, "project": str(self.beta), "judged_on": "old"}, "fixture"))
            else:
                changing.write_text(changing.read_text().replace("\n---\n#", "\nfrom: ak/rescue\n---\n#"))
                with self.assertRaisesRegex(config.Error, "is not a local branch"):
                    run.main([str(changing), "--bg"])
                run_dir, = record.run_dirs()
                self.git(self.beta, "branch", "ak/rescue")
            initial = record.read_state(run_dir)
            set_rules(self.base)
            for version in ("v1", None):
                record.save_state(run_dir, initial)
                ended, began = resume(version)
                self.assertEqual((ended if version else None, began), (2 if version else None, []))
                self.assertRegex(record.read_state(run_dir)["error"] if version else ended, missing)
            if not legacy:
                set_rules(tip)
        real_source = jobs.job_source
        for replacement in (self.alpha, "none"):
            self.clear()
            self.write_task("changing.md", self.beta)
            def switch_source(path):
                text = real_source(path)
                self.write_task(path.name, replacement)
                return text
            with patch.dict(os.environ, {config.SESSION_ENV: ""}), patch.object(jobs, "job_source", side_effect=switch_source), \
                    self.assertRaisesRegex(run.Refused, missing):
                jobs.job_start_task(self.cfg, config.JOBS / "old-job", {"task_file": str(changing), "name": changing.name}, {}, lambda _: None)
        set_rules(tip)

    def test_failed_checkout_cannot_grant_scratch(self):
        self.write_plan(*self.plans[:2])
        loop = self.root / "loop"
        loop.symlink_to(loop)
        for task, exc, timeout in (
            (self.write_task("missing.md", self.root / "not-a-repo"), config.Error, False),
            (self.write_task("cyclic.md", loop), config.Error, False),
            (self.write_task("cwd.md", None), gitcall.Stopped, True),
        ):
            ctx = (patch.object(run, "tool_run", return_value=(None, "", "timed out"))
                   if timeout else nullcontext())
            with self.subTest(bad=task.name), chdir(self.root), ctx:
                for call in (lambda: run.main([str(task), "--bg"]), lambda: self.capture(task),
                             lambda: self.make_job(task, self.o_md, plan_lines={})):
                    with self.assertRaises(exc):
                        call()
                self.assertEqual((record.run_dirs(), jobs.job_dirs()), ([], []))

    def test_detached_resume_handoff(self):
        replaced = type("Replaced", (BaseException,), {})
        children, env = [], {}

        def start(argv, _unit, child_env, *_args, **_kw):
            children.append((argv[argv.index("run") + 1:], child_env))
            return os.getpid()

        def child(admit):
            """The last child started, at its slot: (what it raised, its waits, its setups)."""
            argv, child_env = children[-1]
            with patch.dict(os.environ, env or child_env, clear=True), \
                    patch.object(gate, "wait_for_slot", side_effect=admit) as waited, \
                    patch.object(run.jobs, "forget_owner_words", side_effect=config.Error("setup")) as setup:
                with self.assertRaises((config.Error, OSError, replaced)) as ended:
                    run.main(argv)
            return ended.exception, waited.call_count, setup.call_count

        for name in ("announce", "stop_run_tree"):
            self.stack.enter_context(patch.object(run, name))
        self.stack.enter_context(patch.object(orch, "start_in_slice", side_effect=start))
        self.stack.enter_context(patch.object(run, "spawn_bg", SPAWN_BG))
        wait = gate.wait_for_slot
        early = ("recovered", "started")    # no check to inherit: refused before any wait
        for case in ("restored", "replaced", "broken", *early):
            with self.subTest(case=case):
                self.clear()
                env.clear()
                with patch.object(run, "spawn_bg", return_value=0):
                    self.assertEqual(run.main([str(self.a_md), "--bg"]), 0)
                run_dir, = record.run_dirs()
                task = run_dir / "task.md"
                saved = task.read_text()
                state = run.interrupt(record.read_state(run_dir), "fixture")
                if case == "started":
                    state.update(worktree=str(self.alpha), branch="main", base="main",
                                 base_sha=self.base, rounds=1, round_summaries=[], findings="",
                                 executor="opus", reviewer="astra")
                record.save_state(run_dir, state)
                self.assertEqual(run.main(["resume", run_dir.name, "--bg"]), 0)
                task.unlink()

                def admit(*args, **kwargs):
                    if case == "replaced" and not env:      # a waiter's exec keeps its environment
                        env.update(os.environ)
                        raise replaced
                    task.write_text(saved.replace(CHECK, "") if case == "broken" else saved)
                    with patch.object(gate, "claim_slot", side_effect=claim):
                        return wait(*args, **kwargs)

                def claim(state, **_kw):
                    state.update(state="running", slot_waiting=False)
                    return True

                if case == "replaced":
                    self.assertIsInstance(child(admit)[0], replaced)
                if case == "recovered":
                    # The checked child died in line: the tick starts another, with no check made.
                    with patch.dict(os.environ, children[-1][1]):
                        run.spawn_bg(run_dir, ["resume", run_dir.name],
                                     expected=record.read_state(run_dir))
                error, waits, setups = child(admit)
                self.assertEqual((waits, setups), (case not in early, case in ("restored", "replaced")))
                self.assertEqual(isinstance(error, FileNotFoundError), case in early)
                self.assertEqual(record.read_state(run_dir)["state"], "error")

    def test_saved_plan_links_stay_taken(self):
        gone = self.root / "deleted-checkout"
        self.write_task("task.md", gone, folder=self.hold("prior", self.b_line, gone))
        with patch.object(run, "task_repo", wraps=run.task_repo) as lookup:
            with self.assertRaisesRegex(config.Error, "already serves"):
                self.capture(self.b_md)
        self.assertEqual({Path(call.args[1]).name for call in lookup.call_args_list}, {"beta.md"})
        for planned in ((line("Legacy works", "acme"),),
                        (line("Same outcome", plan.named(self.alpha)),
                         line("Same outcome", plan.named(self.beta)))):
            with self.subTest(planned=planned[0]):
                links = self.write_plan(*planned)
                self.assertEqual(len(set(links)), 1)
                run_dir, _ = self.capture(self.a_md)
                self.assertEqual(record.read_state(run_dir)["plan_line"], links[0])
                with self.assertRaisesRegex(config.Error, "already serves"):
                    self.capture(self.b_md)

    def test_interrupted_capture_keeps_launch_checkout_and_unsettled_recovery_refuses_cwd(self):
        interrupted = type("LaunchInterrupted", (Exception,), {})
        real_capture = run.capture_launch

        def use_slot(cfg, directory, opts, log, **_kw):
            return run.loop(cfg, directory, directory / "task.md", opts, log)

        def resume_from_alpha(directory, version):
            with chdir(self.alpha), patch.object(run, "started_on", return_value=version), \
                    patch.object(gitcall, "no_auto_gc", side_effect=config.Error("preparing")) as prep, \
                    patch.object(run, "collect_usage", side_effect=config.Error("scratch work")):
                try:
                    outcome = run.main(["resume", directory.name])
                except config.Error as exc:
                    outcome = str(exc)
            return outcome, [call.args[0] for call in prep.call_args_list]

        with patch.object(run, "drive", side_effect=use_slot), patch.object(run, "place_here", return_value=None), \
                patch.object(run.jobs, "forget_owner_words"), patch.object(run, "history_start"), \
                patch.dict(os.environ, {config.SESSION_ENV: "",
                                        "GIT_CEILING_DIRECTORIES": str(self.root.parent)}):
            # Capture interrupted before preflight pins inherited, relative and scratch launches.
            for label, launch_cwd, rewritten, want_repo in (
                ("inherited", self.beta, None, self.beta),
                ("relative", self.beta, ".", self.beta),
                ("scratch", self.root, None, None),
            ):
                for version in (None, "v1"):
                    with self.subTest(case=label, version=version):
                        self.clear()
                        task = self.write_task("fix-api.md", self.alpha)

                        def cut(*args, **kwargs):
                            self.write_task(task.name, rewritten)
                            real_capture(*args, **kwargs)
                            raise interrupted

                        with chdir(launch_cwd), patch.object(run, "capture_launch", side_effect=cut):
                            with self.assertRaises(interrupted):
                                run.main([str(task), "--bg", "--no-merge"])
                        directory, = record.run_dirs()
                        initial = record.read_state(directory)
                        self.assertEqual((initial["repo"], initial["scratch"]),
                                         (str(want_repo) if want_repo else None, want_repo is None))
                        record.save_state(directory, run.interrupt(initial, "launch exited"))
                        outcome, prepared = resume_from_alpha(directory, version)
                        if want_repo is None:
                            self.assertEqual((outcome, prepared), ("scratch work", []))
                        else:
                            self.assertEqual((outcome, prepared), ("preparing", [want_repo]))

            # A partial receipt that never recorded its checkout refuses cwd inference on recovery,
            # while explicit absolute repo, repo: none and task-folder tasks still resolve.
            for label, task_repo, task_file, want_repo in (
                ("unknown-inherited", None, None, "refused"),
                ("unknown-relative", ".", None, "refused"),
                ("explicit-beta", self.beta, None, self.beta),
                ("explicit-scratch", "none", None, None),
                ("task-folder", None, self.folder, self.beta),
            ):
                for version in (None, "v1"):
                    with self.subTest(unsettled=label, version=version):
                        self.clear()
                        directory = config.RUNS / f"unsettled-{label}"
                        directory.mkdir()
                        if task_file is not None:
                            (directory / "task.md").write_text(task_file.read_text())
                        else:
                            self.write_task("task.md", task_repo, folder=directory)
                        state = run.interrupt({
                            "run_id": directory.name, "state": "queued", "launched_session": "",
                            "launch_opts": {"--no-merge": True, "--no-worktree": False},
                            **({"task_file": str(task_file)} if task_file else {}),
                            **record.process_owner()}, "launch exited")
                        record.save_state(directory, state)
                        outcome, prepared = resume_from_alpha(directory, version)
                        if want_repo == "refused":
                            self.assertEqual(prepared, [])
                            if version:
                                self.assertEqual(outcome, 2)
                                self.assertEqual(record.read_state(directory)["state"], "error")
                            else:
                                self.assertIn("not recorded" if task_repo is None else "is relative", outcome)
                        elif want_repo is None:
                            self.assertEqual((outcome, prepared), ("scratch work", []))
                        else:
                            self.assertEqual((outcome, prepared), ("preparing", [want_repo]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

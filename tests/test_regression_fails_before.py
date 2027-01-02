"""A change's checks pass on HEAD, one fails on base, and HEAD is left clean."""

from contextlib import ExitStack, contextmanager, nullcontext
import errno
from functools import partial
import mmap
import os
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.akbin import rerun_on_tmpfs
from fixtures.clock import Clock
from fixtures.sandbox import account_home
from fixtures.hand_in import submitting
from agentkit import box, config, deliver, gate, gitcall, handback, prompts, roundloop, run, worker
from agentkit import activity, beside_review, history, host, menu, record, replay_python, retry_slot, turns


# true only on the old code: both replays are commits on base, the branch's files laid over
ON_BASE = "! grep -q 'if items' broken.py"
PROJECT_PYTHON = '"$(git rev-parse --path-format=absolute --git-common-dir)/../.venv/bin/python"'
# In a bash subshell $$ still names the check's shell. Its child must outlive it.
AFTER_SHELL = "while kill -0 $$ 2>/dev/null; do sleep .01; done"


class RegressionFailsBefore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-regression-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_NOTIFY_SINK": "dry-run"}))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        # None of these checks needs the host's /run copied into every box.
        self.stack.enter_context(patch.object(box, "_copy_run", lambda *_args, **_kw: None))
        config.ensure_dirs()
        self.cfg = config.load()
        self.wt = self.root / "acme"
        self.wt.mkdir()
        run.git(self.wt, "init", "-qb", "main")
        run.git(self.wt, "config", "user.name", "Fixture")
        run.git(self.wt, "config", "user.email", "fixture@example.invalid")
        (self.wt / "tests").mkdir()
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0]\n")
        (self.wt / "keep.txt").write_text("base\n")
        (self.wt / "tests/check.py").write_text("assert True\n")
        (self.wt / "tests/removed.py").write_text("assert True\n")
        self.commit("Existing defect")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-qb", "ak/fix-api")
        self.directory = self.root / "run files"
        (self.directory / "round-1").mkdir(parents=True)
        self.script = self.root / "check.sh"     # a check of the task's own, not a fix run's
        self.logs = []

    def commit(self, message):
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", message)

    def loop(self, cmds=None, state=None, suite=None):
        if state is None:
            workers = self.cfg["defaults"]["workers"]
            executor = workers[0]
            reviewer = next(n for n in workers if config.model(self.cfg, n)["provider"] !=
                            config.model(self.cfg, executor)["provider"])
            state = {"run_id": "regression-test", "state": "running", "base": "main",
                     "base_sha": self.base, "branch": "ak/fix-api", "rounds": 3,
                     "executor": executor, "reviewer": reviewer, "round_summaries": [],
                     "base_proof": "owed"}
            record.save_state(self.directory, state)
        cmds = cmds if cmds is not None else [f"bash {shlex.quote(str(self.script))}"]
        added = [f"{suite}  # once"] if suite else []     # as `with_suite` adds the declared one
        lp = run.Loop(self.cfg, self.directory, state, {}, self.logs.append, self.wt,
                      "# Fix empty input", cmds + added, "context")
        lp.rnd = 1
        return lp

    def checked(self, lp):
        """The gate and a passing review, after which the proof has been recorded."""
        ok, text = run.verify_work(lp)
        with patch.object(run.turns, "call_retrying", side_effect=submitting(
                (0, "VERDICT: PASS", None, False))):
            run.review(lp, "", ok, text)
        return ok, text + "\n\n" + prompts.base_proof_line(lp.state)

    def assert_restored(self, head, untracked=False):
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), head)
        self.assertEqual(run.git(self.wt, "symbolic-ref", "--short", "HEAD"), "ak/fix-api")
        self.assertEqual(run.git(self.wt, "status", "--porcelain",
                                 "--untracked-files=" + ("no" if untracked else "normal")), "")

    def test_an_unproven_round_goes_on_and_says_why(self):
        # the owner's rule (7 Oct): ak proves what it can and records why when it cannot
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Change behaviour")
        self.script.write_text("exit 0\n")
        lp = self.loop()
        head = run.git(self.wt, "rev-parse", "HEAD")
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn(f"base proof: none shown (every check passes on base {self.base[:12]}", text)
        state = record.read_state(self.directory)
        self.assertEqual(state["base_proof"], "owed")
        self.assertIn("every check passes on base", state["base_proof_note"])
        self.assertIn(prompts.base_proof_line(state), deliver.pr_body({**state, "verdict": "PASS"}))
        self.assert_restored(head)

    def test_real_regression_is_red_then_green_and_probed_once_across_resume(self):
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "tests/check [1].py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "tests/removed.py").unlink()
        self.script.write_text(
            "set -e\nexport PYTHONPATH=.\n"
            "test ! -e tests/removed.py || exit 0\n"
            "if ! git symbolic-ref -q HEAD >/dev/null; then\n"
            "  echo probe > probe-output\n  echo probe > keep.txt\nfi\n"
            "python3 tests/check.py\npython3 'tests/check [1].py'\necho 'empty input passed'\n")
        before = subprocess.run(["bash", str(self.script)], cwd=self.wt, capture_output=True, text=True)
        self.assertNotEqual(before.returncode, 0)
        self.assertIn("IndexError", before.stderr)
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop()
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        base_output = (self.directory / "base.log").read_text()
        self.assertIn(self.base, base_output)
        self.assertIn("[exit 1]", base_output)
        self.assertIn("IndexError", base_output)
        self.assertIn("[exit 0]", text)
        self.assertIn("empty input passed", text)
        self.assert_restored(head)
        lp.state["step"] = "reviewer"
        self.assertEqual(roundloop.settled_gate(lp),
                         (True, (lp.round_dir / "donewhen.log").read_text()))
        resumed = self.loop(state=record.read_state(self.directory))
        with patch.object(worker, "boxed", wraps=worker.boxed) as limited:
            self.assertTrue(self.checked(resumed)[0])
        self.assertEqual(len(limited.call_args_list), 1, "base was probed again after resume")
        self.assertEqual((self.directory / "base.log").read_text(), base_output)
        saved = record.read_state(self.directory)
        self.assertEqual(saved["base_proof_commits"], {"base_sha": self.base, "head_sha": head})
        self.assertEqual(prompts.base_proof_line(saved),
                         "base proof: a check fails on the old code and passes with this change")
        self.assert_restored(head)

    def test_base_bytecode_does_not_leak_into_done_when_on_head(self):
        module = self.wt / "same.py"
        module.write_text('value = "base"\n')
        (self.wt / ".gitignore").write_text("__pycache__/\n")
        self.commit("Add same-size fixture")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        size = module.stat().st_size
        module.write_text('value = "head"\n')
        self.assertEqual(module.stat().st_size, size)
        # Equal whole-second mtimes make the base's bytecode look valid on HEAD.
        (self.wt / "tests/check.py").write_text(
            'import os\nos.utime("same.py", (1700000000, 1700000000))\n'
            'import same\nprint("saw", same.value)\nassert same.value == "head", same.value\n')
        self.script.write_text("PYTHONPATH=. python3 tests/check.py\n")
        self.commit("Change the fixture without changing its size")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop()
        with patch.dict(os.environ, {"PYTHONDONTWRITEBYTECODE": "", "PYTHONPYCACHEPREFIX": ""}):
            self.assertEqual(roundloop.fails_on_base(lp), "")
            self.assertEqual(record.read_state(self.directory)["base_proof"], "owed")
            base_output = (self.directory / "base.log").read_text()
            self.assertIn("saw base", base_output)
            self.assertIn("[exit 1]", base_output)
            self.assert_restored(head)
            ok, text = self.checked(lp)
            self.assertTrue(ok, text)
            self.assertIn("saw head", text)
        self.assertTrue(list((self.wt / "__pycache__").glob("same.*.pyc")))
        self.assert_restored(head)

    def test_checks_that_pass_on_base_fail_the_gate_and_failing_ones_never_probe(self):
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Change behaviour")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop(["true"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn(f"every check passes on base {self.base[:12]}", text)
        (self.directory / "base.log").unlink()
        lp = self.loop(["false"])
        self.assertFalse(self.checked(lp)[0])
        self.assertFalse((self.directory / "base.log").exists())
        self.assert_restored(head)

    def test_a_run_that_owes_no_proof_is_not_probed(self):
        # a PR review, or a run launched before the rule: its record owes none
        lp = self.loop(["true"])
        del lp.state["base_proof"]
        self.assertTrue(self.checked(lp)[0])
        self.assertFalse((self.directory / "base.log").exists())

    def test_a_check_reading_a_changed_file_reads_it_as_base_has_it(self):
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop(["grep -q 'if items' broken.py"])     # names a changed file, not a test
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("[exit 1]", (self.directory / "base.log").read_text())
        self.assert_restored(head)

    def test_one_failing_check_on_base_is_enough(self):
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        lp = self.loop(["true", "PYTHONPATH=. python3 tests/check.py", "test -f keep.txt"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def fixed(self):
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")

    def test_a_check_s_own_set_e_holds_on_base(self):
        self.fixed()
        lp = self.loop(["set -e; PYTHONPATH=. python3 tests/check.py; echo check-completed"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_task_checked_only_at_landing_has_no_check_of_its_own(self):
        self.fixed()
        lp = self.loop(["PYTHONPATH=. python3 tests/check.py  # once"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("the task has no check of its own that runs each round", text)

    def test_a_suite_split_into_shards_is_no_check_of_the_task_s_own(self):
        # the gate runs it in pieces; it is the repository's suite, not this change's check
        self.fixed()
        lp = self.loop(["true", "test -n \"$AK_SHARD\" || PYTHONPATH=. python3 tests/check.py"])
        self.assertEqual(roundloop.own_checks(lp), ["true"])

    def test_only_the_single_review_proof_keeps_its_unsharded_meaning_on_resume(self):
        proof = 'test -z "$AK_SHARD"'
        suite = ': "$AK_SHARD"; sh suite.sh'
        state = self.loop().state
        state["followup"] = {"run": "source", "check": proof}
        record.save_state(self.directory, state)
        resumed = self.loop([proof], record.read_state(self.directory), suite)
        self.assertEqual(roundloop.own_checks(resumed), [proof])
        self.assertEqual(resumed.once, [suite])
        self.assertTrue(gate.names_shard(resumed.once[0]))
        self.assertEqual(roundloop.own_checks(self.loop([proof, "true"], state)), ["true"])
        self.assertEqual(roundloop.own_checks(self.loop([suite], state)), [])
        moved = self.loop([], state, suite=proof)
        self.assertEqual(roundloop.own_checks(moved), [])
        self.assertTrue(gate.names_shard(moved.once[0]))
        for job in ({"repair": {"command": proof}}, {"night": "last"}, {"split_suite": suite},
                    {"tidy_suite": suite}):
            self.assertEqual(roundloop.own_checks(self.loop([proof], {**state, **job})), [], job)

    def test_the_suite_the_loop_added_is_no_check_of_the_task_s_own(self):
        # it would fail on base; the task's own check does not, whatever the target declares
        self.fixed()
        lp = self.loop(["true"], suite="PYTHONPATH=. python3 tests/check.py")
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("every check passes on base", text)

    def test_a_task_with_no_check_of_its_own_proves_nothing(self):
        self.fixed()
        lp = self.loop([], suite="PYTHONPATH=. python3 tests/check.py")
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("the task has no check of its own that runs each round", text)

    def test_a_launch_owes_a_base_proof_and_a_pr_review_none(self):
        for opts, owed in (({}, "owed"), ({"--review-pr": "https://github.com/acme/acme/pull/1"}, None)):
            with self.subTest(opts=opts):
                directory = config.RUNS / f"launch-{len(opts)}"
                directory.mkdir(parents=True)
                run.capture_launch(directory, opts, cfg=self.cfg)
                self.assertEqual(record.read_state(directory).get("base_proof"), owed)

    def test_a_compound_check_whose_step_a_signal_ends_on_base_fails_there_as_a_proof_would(self):
        # its shell finishes with 128 + the signal, which a reviewer's proof counts as failing
        self.fixed()
        for signal_ in ("TERM", "KILL"):
            for joined in ("set -e; {step}; echo checked", "{step} && echo checked"):
                with self.subTest(signal=signal_, joined=joined):
                    step = (f"if {ON_BASE}; then sh -c 'kill -{signal_} $$'; fi")
                    lp = self.loop([joined.format(step=step)])
                    lp.state["base_proof"] = "owed"
                    ok, text = self.checked(lp)
                    self.assertTrue(ok, text)
                    self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_checks_share_one_base_checkout_as_they_share_head_s(self):
        # the second reads what the first wrote: on base as on HEAD, neither shows the change
        self.fixed()
        lp = self.loop(["printf ready > check-input.tmp",
                        "test -f check-input.tmp && rm check-input.tmp"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("every check passes on base", text)

    def test_a_failing_check_proves_the_change_under_an_inherited_set_e(self):
        self.fixed()
        (self.root / "errexit.sh").write_text("set -e\n")
        for env in ({"SHELLOPTS": "errexit"}, {"BASH_ENV": str(self.root / "errexit.sh")}):
            with self.subTest(env=env), patch.dict(os.environ, env):
                lp = self.loop(["PYTHONPATH=. python3 tests/check.py"])
                lp.state["base_proof"] = "owed"
                ok, text = self.checked(lp)
                self.assertTrue(ok, text)
                self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_check_that_fails_only_because_it_is_replayed_shows_nothing(self):
        # whatever sets a replay apart from the round's own gate sets both replays apart: a
        # check that needs the run's own checkout is left out, and with none left the round
        # goes on unproven, as before the rule
        self.fixed()
        in_gate = f"test \"$PWD\" = {shlex.quote(str(self.wt))}"
        ok, text = self.checked(self.loop([in_gate]))
        self.assertTrue(ok, text)
        self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")
        lp = self.loop([in_gate, "PYTHONPATH=. python3 tests/check.py"])
        lp.state["base_proof"] = "owed"
        ok, text = self.checked(lp)    # the other check still proves it
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_check_that_reads_the_checkout_rather_than_the_code_shows_nothing(self):
        # both replays are commits on base made alike: what a check reads of the checkout
        # itself -- its cleanliness, what is staged, its commit -- is the same on both
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        (self.wt / "tests/check.py").write_text("assert True, 'checks no changed behaviour'\n")
        self.commit("fix: change behaviour with no check of it")
        head = run.git(self.wt, "rev-parse", "HEAD")
        for check in ("git diff --quiet HEAD",
                      "git diff --quiet HEAD || ! git diff --quiet HEAD -- broken.py",
                      "git log -1 --format=%s | grep -q '^Existing defect$'",
                      "git log -1 --format=%s | grep -q '^fix:'"):
            with self.subTest(check=check):
                lp = self.loop(["python3 tests/check.py", check])
                lp.state["base_proof"] = "owed"
                self.checked(lp)
                self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")
                self.assert_restored(head)

    def test_a_proof_needs_no_git_author(self):
        self.fixed()
        run.git(self.wt, "config", "user.useConfigOnly", "true")
        run.git(self.wt, "config", "--unset", "user.name")
        run.git(self.wt, "config", "--unset", "user.email")
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop(["PYTHONPATH=. python3 tests/check.py"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")
        proof = prompts.proof_on(lp, "PYTHONPATH=. python3 tests/check.py",
                             self.directory / "review-proof.log", self.base, head)
        self.assertEqual(proof["returncode"], 1, proof)
        self.assert_restored(head)

    def test_a_check_the_replays_cannot_run_leaves_the_round_unproven_beside_one_that_passes(self):
        # the real test needs the run's own checkout (an installed dependency, say); a lint
        # beside it passes everywhere: the replays cannot tell, which never fails the round
        self.fixed()
        in_gate = f"test \"$PWD\" = {shlex.quote(str(self.wt))}"
        ok, text = self.checked(self.loop(["true", in_gate]))
        self.assertTrue(ok, text)
        self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")

    def test_a_test_in_another_language_s_layout_reaches_base(self):
        (self.wt / "spec").mkdir()
        (self.wt / "spec/old_spec.py").write_text("assert True\n")
        self.commit("An old spec")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "spec/first_spec.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        lp = self.loop(['for f in spec/*_spec.py; do PYTHONPATH=. python3 "$f" || exit 1; done'])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_the_second_replay_runs_only_once_a_check_did_not_pass_on_base(self):
        self.fixed()
        ok, text = self.checked(self.loop(["true"]))
        self.assertTrue(ok, text)
        self.assertTrue((self.directory / "base.log").exists())
        self.assertFalse((self.directory / "head.log").exists())

    def test_a_branch_changing_more_paths_than_a_command_line_holds_is_replayed(self):
        # A long prefix exceeds ARG_MAX with fewer files for git to match against each other.
        prefix = Path(*["x" * 240] * 11)
        (self.wt / prefix).mkdir(parents=True)
        for index in range(os.sysconf("SC_ARG_MAX") // len(str(prefix)) + 1):
            (self.wt / prefix / str(index)).touch()
        self.fixed()
        ok, text = self.checked(self.loop(["PYTHONPATH=. python3 tests/check.py"]))
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_test_folder_s_other_files_never_fail_the_round_nor_prove_it(self):
        # a file under tests/ not named as a test may be code its test shows (a gate script,
        # changed or added) or a helper the test needs: either way the round goes on unproven
        (self.wt / "tests/gate.py").write_text("def verdict():\n    return 'old'\n")
        (self.wt / "tests/test_gate.py").write_text("import gate\nassert gate.verdict() == 'old'\n")
        self.commit("A gate and its test")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        branches = {
            "changed code": {"tests/gate.py": "def verdict():\n    return 'new'\n",
                             "tests/test_gate.py": "import gate\nassert gate.verdict() == 'new'\n"},
            "added code": {"tests/pair.py": "def pair():\n    return 2\n",
                           "tests/test_pair.py": "import pair\nassert pair.pair() == 2\n"},
            "added helper": {"tests/helper.py": "def same(x):\n    return x\n",
                             "tests/test_first.py": "import helper\nassert helper.same(1) == 1\n"}}
        for kind, files in branches.items():
            with self.subTest(kind=kind):
                run.git(self.wt, "checkout", "-q", "-B", "ak/fix-api", self.base)
                for name, text in files.items():
                    (self.wt / name).write_text(text)
                (self.wt / "README.md").write_text(f"{kind}\n")
                self.commit(kind)
                test = next(name for name in files if "/test_" in name)
                lp = self.loop([f"PYTHONPATH=tests python3 {test}"])
                lp.state["base_proof"] = "owed"
                ok, text = self.checked(lp)
                self.assertTrue(ok, text)
                self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")

    def test_a_branch_changing_nothing_but_tests_owes_no_proof(self):
        (self.wt / "tests/test_more.py").write_text("assert True\n")
        self.commit("One more test")
        ok, text = self.checked(self.loop(["python3 tests/test_more.py"]))
        self.assertTrue(ok, text)
        self.assertFalse((self.directory / "base.log").exists())

    def test_a_folder_the_branch_turned_into_a_file_is_replayed(self):
        (self.wt / "settings").mkdir()
        (self.wt / "settings/default.txt").write_text("old\n")
        self.commit("Settings as a folder")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "rm", "-q", "-r", "settings")
        (self.wt / "settings").write_text("new\n")
        self.commit("Settings as a file")
        ok, text = self.checked(self.loop(["test -f settings"]))
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_folder_standing_where_a_removed_test_was_reaches_the_commit_a_review_judged(self):
        # no file test_runner on the head nor that commit, yet git lays the folder there over
        (self.wt / "test_runner").write_text("runner\n")
        self.commit("A runner in one file")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "test_runner").unlink()
        (self.wt / "test_runner").mkdir()
        (self.wt / "test_runner/driver.py").write_text("judged\n")
        self.commit("The runner as a folder")
        judged = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "test_runner/driver.py").write_text("head\n")
        self.commit("The runner fixed")
        head = run.git(self.wt, "rev-parse", "HEAD")
        proof = prompts.proof_on(self.loop(), "grep -qx head test_runner/driver.py",
                                 self.directory / "proof.log", judged, head)
        self.assertEqual(proof["returncode"], 0, proof)
        self.assert_restored(head)

    def test_tests_named_as_git_s_text_would_misread_them_reach_base_as_named(self):
        # a leading space on the first name, a carriage return, a byte that is not UTF-8
        names = (" leading/tests/check.py", "tests/case\r1.py", os.fsdecode(b"tests/case\xff.py"))
        for name in names:
            (self.wt / name).parent.mkdir(parents=True, exist_ok=True)
            (self.wt / name).write_text("base\n")
        self.commit("Tests under odd names")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        for name in names:
            (self.wt / name).write_text("branch\n")
        self.commit("The branch's tests")
        head = run.git(self.wt, "rev-parse", "HEAD")
        check = (r"""for f in ' leading/tests/check.py' $'tests/case\r1.py' $'tests/case\xff.py'; """
                 r"""do grep -qx branch "$f" || exit 1; done""")
        proof = prompts.proof_on(self.loop(), check, self.directory / "proof.log", self.base, head)
        self.assertEqual(proof["returncode"], 0, proof)
        self.assert_restored(head)

    def test_both_base_replays_take_the_branch_s_tests_under_their_own_names(self):
        # a removed copy whose name starts with a space beside the changed one, and a test
        # with a carriage return in its name that a folder of code replaced
        for name in (" tests/check.py", "test_entry\r.py"):
            (self.wt / name).parent.mkdir(exist_ok=True)
            (self.wt / name).write_text("base\n")
        self.commit("Tests under odd names")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / " tests/check.py").unlink()
        (self.wt / "tests/check.py").write_text("branch\n")
        (self.wt / "test_entry\r.py").unlink()
        (self.wt / "test_entry\r.py").mkdir()
        (self.wt / "test_entry\r.py/engine.py").write_text("code\n")
        self.commit("The test's code as a folder")
        ok, text = self.checked(self.loop(
            [r"grep -qx branch tests/check.py && test -f $'test_entry\r.py/engine.py'"]))
        self.assertTrue(ok, text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven", text)

    def test_a_test_git_matches_in_another_case_is_removed_as_the_branch_removed_it(self):
        run.git(self.wt, "mv", "tests/removed.py", "tests/REMOVED.py")
        self.commit("The test renamed")
        judged = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tests/REMOVED.py").unlink()
        self.commit("The test removed")
        head = run.git(self.wt, "rev-parse", "HEAD")
        with patch.dict(os.environ, {"GIT_ICASE_PATHSPECS": "1"}):
            proof = prompts.proof_on(self.loop(), "test ! -e tests/REMOVED.py",
                                     self.directory / "proof.log", judged, head)
        self.assertEqual(proof["returncode"], 0, proof)
        self.assert_restored(head)

    def test_a_replay_never_sees_what_another_replay_s_checks_wrote(self):
        # the round's own gate runs in the run's checkout, each replay in one of its own
        (self.wt / ".gitignore").write_text("ignored-ready.tmp\n")
        self.commit("Ignore generated check data")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        (self.wt / "tests/check.py").write_text("assert True\n# no behaviour assertion\n")
        self.commit("Handle empty input without testing it")
        head = run.git(self.wt, "rev-parse", "HEAD")
        in_gate = f"test \"$PWD\" = {shlex.quote(str(self.wt))}"
        for kind, checks in (
                ("ignored", [f"{in_gate} || test -f ignored-ready.tmp",
                             f"{in_gate} || touch ignored-ready.tmp"]),
                ("untracked", [f'{in_gate} || test "$(cat input.tmp)" = ready',
                               f"if {in_gate}; then printf initial > input.tmp; "
                               "else printf ready > input.tmp; fi"]),
                ("git config", [f'{in_gate} || test "$(git config --get ak.ready)" = yes',
                                f"{in_gate} || git config ak.ready yes"])):
            with self.subTest(kind=kind):
                lp = self.loop(checks)
                ok, _ = self.checked(lp)
                self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")
                self.assert_restored(head, untracked=True)
                self.assertEqual(run.git(self.wt, "config", "--get", "ak.ready", check=False), "")
                run.git(self.wt, "clean", "-qfdx")      # what this kind's gate wrote

    def test_a_check_s_background_children_finish_before_the_next_on_base_as_on_head(self):
        # the gate waits for every child of a check before the next: so does the replay
        self.fixed()
        lp = self.loop([f"({AFTER_SHELL}; printf ready > check-input.tmp) &",
                        "test -f check-input.tmp && rm check-input.tmp"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("every check passes on base", text)

    def test_a_failing_check_whose_child_outlives_the_limit_proves_nothing(self):
        self.fixed()
        lp = self.loop(["PYTHONPATH=. python3 tests/check.py || "
                        f"{{ ({AFTER_SHELL}; touch waiting; sleep 60) & exit 1; }}"])
        # Only the surviving child advances the watchdog past the ceiling.
        clock = Clock(time.sleep)
        clock.monotonic = lambda: lp.done_when_limit + 1 if any(
            self.directory.glob("*/checkout/waiting")) else 0
        with patch.object(worker, "time", clock):
            ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("[killed at the limit]", (self.directory / "base.log").read_text())
        self.assertIn("did not finish on base", text)
        self.assertNotEqual(record.read_state(self.directory).get("base_proof"), "proven")

    def test_a_check_that_cannot_start_on_base_proves_nothing(self):
        # the tool it runs is new on the branch and no test, so base has none: the shell's 127
        (self.wt / "probe-tool.sh").write_text("exit 0\n")
        (self.wt / "probe-tool.sh").chmod(0o755)
        self.fixed()
        ok, text = self.checked(self.loop(["./probe-tool.sh"]))
        self.assertTrue(ok, text)
        self.assertIn("did not finish on base", text)

    def test_what_a_check_prints_never_decides_another_s_exit(self):
        # it prints the next check's line as the log names it, and a failing mark under it
        (self.wt / "tests/spoof.py").write_text("print('$ true')\nprint('[exit 1]')\n")
        self.commit("A check that prints another's header")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        self.fixed()
        ok, text = self.checked(self.loop(["python3 tests/spoof.py", "true"]))
        self.assertTrue(ok, text)
        self.assertIn("every check passes on base", text)

    def test_a_repeated_check_line_runs_each_time_on_base_as_on_head(self):
        self.fixed()
        lp = self.loop(["rm -f twice.tmp", "printf x >> twice.tmp", "printf x >> twice.tmp",
                        'test "$(cat twice.tmp)" = xx'])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("every check passes on base", text)

    def test_interrupted_probe_leaves_the_branch_without_recording_success(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        lp = self.loop(["PYTHONPATH=. python3 tests/check.py"])
        limited = worker.boxed

        def interrupt(cmd, *args, **kwargs):
            checkout = Path(kwargs["cwd"])
            if "if items" not in (checkout / "broken.py").read_text():    # the probe, on base
                (checkout / "broken.py").write_text("probe\n")
                (checkout / "probe-output").write_text("probe\n")
                raise run.Stopped("fixture stop")
            return limited(cmd, *args, **kwargs)

        with patch.object(worker, "boxed", side_effect=interrupt):
            with self.assertRaises(run.Stopped):
                self.checked(lp)
        self.assert_restored(head)
        self.assertEqual(record.read_state(self.directory).get("base_proof"), "owed")

    def test_a_running_base_check_spans_reviewer_backoff_and_approval(self):
        self.fixed()
        lp = self.loop(["touch ready; for i in {1..600}; do test -e release && exit 0; "
                        "sleep .05; done; exit 1"])
        lp.state.update(record.process_owner(), slot_started_at=time.time(), slot_waiting=False)
        lp.save()
        lp.validation = gitcall.commit_identity(lp.wt)
        check, seen = beside_review.check, []

        def observe():
            state = record.read_state(self.directory)
            task = menu.task_projection(state, run_dir=self.directory)
            seen.append((task, task.reason, task.since))

        def reviewer(*_a, **_kw):
            nonlocal ready
            while not (ready := next(self.directory.glob("*/checkout/ready"), None)):
                self.assertTrue(beside_review.active(), "base check ended before signalling ready")
                time.sleep(.02)
            with patch.object(host, "frozen_cgroup", side_effect=lambda pid: pid != os.getpid()):
                observe()
            wait, _, _ = turns.mark_wait(self.directory, 60, during=retry_slot.backoff)
            with wait:
                observe()
            with record.record(self.directory) as state:
                state.pop("transient_wait")
            return 0, "VERDICT: PASS", None, False

        def join(finish):
            observe()
            ready.with_name("release").touch()
            return finish()

        @contextmanager
        def observe_join(*args, **kwargs):
            with check(*args, **kwargs) as start:
                try:
                    yield lambda: partial(join, start())
                finally:
                    if ready and ready.exists():
                        ready.with_name("release").touch()

        ready = None
        with patch.object(beside_review, "check", observe_join), \
                patch.object(run.turns, "call_retrying", side_effect=submitting(reviewer)):
            self.assertEqual(roundloop.review(lp, "", True, ""), "PASS")
        reviewing, backoff, joining = seen
        self.assertEqual(reviewing[:2], ((1, "moving"), "reviewing"))
        self.assertEqual(backoff[:2], ((1, "moving"), f"running tests on {history.machine_name()}"))
        self.assertGreater(backoff[2], reviewing[2])
        self.assertEqual(joining, backoff)
        self.assertEqual(activity.current(self.directory), [])

    def test_only_the_main_thread_records_the_proof_after_the_reviewer_returns(self):
        self.fixed()
        lp = self.loop(["true"])
        ok, text = run.verify_work(lp)
        reviewed = threading.Event()

        def proof(_lp, **_kw):
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            self.assertTrue(reviewed.wait(10))
            return ""

        def reviewer(*_args, **_kw):
            self.assertEqual(lp.state["base_proof"], "owed")
            reviewed.set()
            return 0, "VERDICT: PASS", None, False

        saved = lp.save

        def save():
            self.assertIs(threading.current_thread(), threading.main_thread())
            saved()

        with patch.object(roundloop, "fails_on_base", side_effect=proof), \
                patch.object(run.turns, "call_retrying", side_effect=submitting(reviewer)), \
                patch.object(lp, "save", side_effect=save):
            self.assertEqual(run.review(lp, "", ok, text), "PASS")
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_an_interrupted_review_replays_the_proof_again_on_resume(self):
        self.fixed()
        lp = self.loop(["PYTHONPATH=. python3 tests/check.py"])
        ok, text = run.verify_work(lp)
        started, stopped = threading.Event(), threading.Event()

        def proof(_lp, **_kw):
            started.set()
            stopped.wait(10)
            return ""

        def reviewer(*_args, **_kw):
            self.assertTrue(started.wait(10))
            raise KeyboardInterrupt

        def stop(marker, **_kw):
            if threading.current_thread() is threading.main_thread():
                self.assertEqual(marker, worker.run_marker(lp.state["run_id"]) + "/base-proof")
                stopped.set()

        with patch.object(run._RUN_CONTEXT, "state", lp.state, create=True), \
                patch.object(roundloop, "fails_on_base", side_effect=proof), \
                patch.object(worker, "kill_marked", side_effect=stop), \
                patch.object(run.turns, "call_retrying", side_effect=reviewer):
            with self.assertRaises(KeyboardInterrupt):
                run.review(lp, "", ok, text)
        self.assertTrue(stopped.is_set(), "review exit joined without stopping the replay")
        state = record.read_state(self.directory)
        self.assertEqual(state["base_proof"], "owed")
        self.assertTrue(state["review_pending"])
        (self.directory / "base.log").write_text("partial replay\n")
        resumed = self.loop(lp.cmds, state=state)
        with patch.object(roundloop, "fails_on_base", wraps=roundloop.fails_on_base) as replay, \
                patch.object(run.turns, "call_retrying", side_effect=submitting(
                    (0, "VERDICT: PASS", None, False))):
            self.assertEqual(roundloop.resume_review(resumed), "PASS")
        self.assertEqual(replay.call_count, 1)
        self.assertIn(self.base, (self.directory / "base.log").read_text())
        self.assertEqual(record.read_state(self.directory)["base_proof"], "proven")

    def test_a_check_a_signal_ends_on_base_is_unfinished_not_failing(self):
        self.fixed()
        # passes on HEAD; on base a signal ends it before it says anything
        lp = self.loop([f"{ON_BASE} && kill -TERM $$; true"])
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertIn("did not finish on base", text)
        self.assertEqual(record.read_state(self.directory)["base_proof"], "owed")

    def test_a_no_review_run_records_its_base_proof_outcome(self):
        self.fixed()
        cases = (
            ("test -f keep.txt", "owed",
             f"base proof: none shown (every check passes on base {self.base[:12]}"),
            ("grep -q 'if items' broken.py", "proven",
             "base proof: a check fails on the old code and passes with this change"),
        )
        for check, expected_proof, expected_line in cases:
            with self.subTest(check=check):
                lp = self.loop([check])
                lp.state["reviewers"] = []
                ok, log = run.verify_work(lp)
                self.assertTrue(ok, log)
                verdict = roundloop.review(lp, "", ok, log)
                state = record.read_state(self.directory)
                self.assertEqual(verdict, "PASS")
                self.assertTrue(state["review"]["no_review"])
                self.assertEqual(state["base_proof"], expected_proof)
                line = prompts.base_proof_line(state)
                self.assertTrue(line.startswith(expected_line), line)
                self.assertIn(line, deliver.pr_body(state))
                if expected_proof == "proven":
                    self.assertIsNone(state["base_proof_note"])
        lp = self.loop(["false"])
        lp.state["reviewers"] = []
        ok, log = run.verify_work(lp)
        self.assertFalse(ok)
        with patch.object(roundloop.gitcall, "commit_identity",
                          side_effect=AssertionError("read HEAD on failed no-review gate")):
            self.assertEqual(roundloop.review(lp, "", ok, log), "FAIL")
        self.assertIsNone(record.read_state(self.directory)["review"]["reviewed_head_sha"])

    def test_a_rejected_moved_checkout_never_records_base_proof(self):
        (self.wt / "keep.txt").write_text("update an unrelated file\n")
        self.commit("Update an unrelated file")
        check = "PYTHONPATH=. python3 -B tests/check.py"
        for no_review in (True, False):
            for move_during in (False, True):
                with self.subTest(no_review=no_review, move_during=move_during):
                    head_before = run.git(self.wt, "rev-parse", "HEAD")
                    for name in ("base.log", "head.log"):
                        (self.directory / name).unlink(missing_ok=True)
                    lp = self.loop([check])
                    if no_review:
                        lp.state["reviewers"] = []
                    ok, log = run.verify_work(lp)
                    self.assertTrue(ok, log)
                    real_fails = roundloop.fails_on_base

                    def move_and_prove(loop_obj, **kw):
                        self.fixed()
                        self.assertNotEqual(real_fails(loop_obj, **kw), "")
                        return ""

                    if not move_during:
                        self.fixed()
                    moved = run.git(self.wt, "rev-parse", "HEAD")
                    with patch.object(roundloop, "fails_on_base",
                                      side_effect=move_and_prove if move_during else real_fails), \
                            patch.object(run.turns, "call_retrying", side_effect=submitting(
                                (0, "VERDICT: PASS", None, False))):
                        verdict = roundloop.review(lp, "", ok, log)
                    self.assertEqual(verdict, "FAIL")
                    saved = record.read_state(self.directory)
                    self.assertEqual(saved["base_proof"], "owed")
                    self.assertIsNone(saved.get("base_proof_note"))
                    self.assertIsNone(saved.get("base_proof_commits"))
                    if not move_during:
                        self.assertFalse((self.directory / "base.log").exists())
                        self.assertFalse((self.directory / "head.log").exists())
                        moved_sha = moved
                    else:
                        moved_sha = run.git(self.wt, "rev-parse", "HEAD")
                    run.git(self.wt, "reset", "--hard", "-q", head_before)
                    self.assertNotEqual(moved_sha, head_before)
                    resumed = self.loop([check], state=saved)
                    resumed.rnd = 2
                    resumed.round_dir.mkdir(exist_ok=True)
                    ok, log = run.verify_work(resumed)
                    self.assertTrue(ok, log)
                    with patch.object(run.turns, "call_retrying", side_effect=submitting(
                            (0, "VERDICT: PASS", None, False))):
                        verdict = roundloop.review(resumed, "", ok, log)
                    self.assertEqual(verdict, "PASS")
                    state = record.read_state(self.directory)
                    self.assertEqual(state["base_proof"], "owed")
                    line = prompts.base_proof_line(state)
                    self.assertTrue(line.startswith(
                        f"base proof: none shown (every check passes on base {self.base[:12]}"), line)
                    self.assertIn(line, deliver.pr_body(state))

    def test_failed_review_then_fix_credits_the_earlier_commit_in_both_review_paths(self):
        proven = "base proof: a check fails on the old code and passes with this change"
        cmd = ["PYTHONPATH=. python3 tests/check.py"]
        for no_review in (False, True):
            with self.subTest(no_review=no_review):
                run.git(self.wt, "checkout", "-q", "-B", "ak/fix-api", self.base)
                self.fixed()
                head1 = run.git(self.wt, "rev-parse", "HEAD")
                lp = self.loop(cmd)
                if no_review:
                    lp.state["reviewers"] = []
                ok, log = run.verify_work(lp)
                self.assertTrue(ok, log)
                first_verdict = (0, "VERDICT: FAIL\n\n## Findings\n- tests/check.py:1 add case",
                                 None, False)
                with patch.object(run.turns, "call_retrying", side_effect=submitting(first_verdict)):
                    verdict = roundloop.review(lp, "", ok, log)
                self.assertEqual(verdict, "PASS" if no_review else "FAIL")
                state1 = record.read_state(self.directory)
                self.assertEqual(state1["base_proof"], "proven")
                self.assertEqual(state1["base_proof_commits"],
                                 {"base_sha": self.base, "head_sha": head1})
                self.assertEqual(prompts.base_proof_line(state1), proven)
                base_log = (self.directory / "base.log").read_text()
                self.assertIn(head1, base_log.splitlines()[0])

                (self.wt / "tests/check.py").write_text(
                    "from broken import first\nassert first([]) is None and first([5]) == 5\n")
                self.commit("Also check a non-empty list")
                head2 = run.git(self.wt, "rev-parse", "HEAD")
                self.assertNotEqual(head2, head1)
                lp2 = self.loop(cmd, state=state1)
                lp2.rnd = 2
                lp2.round_dir.mkdir(exist_ok=True)
                ok2, log2 = run.verify_work(lp2)
                self.assertTrue(ok2, log2)
                with patch.object(roundloop, "fails_on_base",
                                  side_effect=AssertionError("replayed twice")), \
                        patch.object(run.turns, "call_retrying", side_effect=submitting(
                            (0, "VERDICT: PASS", None, False))):
                    self.assertEqual(roundloop.review(lp2, "", ok2, log2), "PASS")
                state2 = record.read_state(self.directory)
                self.assertEqual(state2["review"]["head_sha"], head2)
                self.assertEqual(state2["base_proof_commits"],
                                 {"base_sha": self.base, "head_sha": head1})
                self.assertEqual((self.directory / "base.log").read_text(), base_log)
                line = prompts.base_proof_line(state2)
                self.assertIn(head1[:12], line)
                self.assertIn(self.base[:12], line)
                self.assertNotIn("passes with this change", line)
                self.assertIn(f"- {line}", deliver.pr_body(state2).splitlines())
                handback.write_result(self.directory, {**state2, "worktree": str(self.wt)}, cmd)
                self.assertIn(line, (self.directory / "result.md").read_text().splitlines())

                # A later checkout move rejected after verification must not credit that checkout.
                run.git(self.wt, "reset", "--hard", "-q", head1)
                lp3 = self.loop(cmd, state=state1)
                lp3.rnd = 2
                lp3.round_dir.mkdir(exist_ok=True)
                ok3, log3 = run.verify_work(lp3)
                self.assertTrue(ok3, log3)
                (self.wt / "tests/check.py").write_text(
                    "from broken import first\nassert first([]) is None and first([9]) == 9\n")
                self.commit("Move after verification")
                with patch.object(run.turns, "call_retrying", side_effect=submitting(
                        (0, "VERDICT: PASS", None, False))):
                    self.assertEqual(roundloop.review(lp3, "", ok3, log3, record=False), "FAIL")
                moved_state = record.read_state(self.directory)
                self.assertIsNone(moved_state["review"]["reviewed_head_sha"])
                moved_line = prompts.base_proof_line(moved_state)
                self.assertIn(head1[:12], moved_line)
                self.assertIn(self.base[:12], moved_line)
                self.assertNotIn("passes with this change", moved_line)
                handback.write_result(self.directory, {**moved_state, "worktree": str(self.wt)}, cmd)
                self.assertIn(moved_line, (self.directory / "result.md").read_text().splitlines())

    def test_rebased_delivery_matches_passed_head_and_keeps_earlier_credit_distinct(self):
        proven = "base proof: a check fails on the old code and passes with this change"
        check = "python3 -B -c \"from broken import first; assert first([]) is None\""
        suite = "unused-fixture-suite"
        pass_review = (0, "VERDICT: PASS", None, False)
        for mode in ("amend", "queued re-review", "checks-only"):
            with self.subTest(mode=mode):
                t = RegressionFailsBefore()
                t.setUp()
                self.addCleanup(t.doCleanups)
                git = lambda *args: run.git(t.wt, *args)
                if mode == "checks-only":
                    git("checkout", "-q", "main")
                    (t.wt / ".gitattributes").write_text(
                        "broken.py ak-checks-only\ntests/check.py ak-checks-only\n")
                    t.commit("Mark paths checks-only")
                    t.base = git("rev-parse", "HEAD")
                    git("checkout", "-q", "-B", "ak/fix-api", t.base)
                origin = t.root / "origin.git"
                run.git(t.root, "init", "--bare", "-q", str(origin))
                git("remote", "add", "origin", str(origin))
                git("push", "-q", "origin", "main")
                t.fixed()
                extra = t.wt / "notes.txt"
                if mode == "checks-only":
                    extra.write_text("Needs review.\n")
                    t.commit("Add note")
                played = git("rev-parse", "HEAD")
                lp = t.loop([check], suite=suite)
                lp.state["merge_method"] = "rebase"
                self.assertTrue(t.checked(lp)[0])
                if mode != "amend":
                    def repair(*_args):
                        if mode == "checks-only":
                            extra.unlink()
                        (t.wt / "tests/check.py").write_text(
                            "from broken import first\nassert first([]) is None and first([5]) == 5\n")
                        t.commit("Repair landing check")
                        return "Add present-input case"
                    with patch.object(roundloop, "landing_fixer", side_effect=repair), \
                            patch.object(run.turns, "call_retrying", side_effect=submitting(pass_review)):
                        self.assertTrue(roundloop.fix_final_check(lp, "origin/main", "suite failure"))
                git("checkout", "-q", "main")
                (t.wt / "keep.txt").write_text("Unrelated target change\n")
                t.commit("Move target")
                git("push", "-q", "origin", "main")
                git("checkout", "-q", "ak/fix-api")
                if mode == "queued re-review":
                    tree = git("merge-tree", "--write-tree", "main", "HEAD")
                    lp.state["waiting_on"] = {"line": deliver.turn_path(lp, "origin/main").name,
                                              "joined": 1, "land": tree, "tested": tree}
                    with patch.object(deliver, "landing_weight", side_effect=lambda *_: nullcontext()), \
                            patch.object(deliver, "merge_lock", side_effect=lambda *_: nullcontext()), \
                            patch.object(deliver.landing, "start_line"), \
                            patch.object(deliver.landing, "deliver_next"):
                        self.assertTrue(deliver.land_from_line(lp, "origin/main", lambda: True))
                else:
                    self.assertTrue(roundloop.integrate(lp, "origin/main"))
                    with patch.object(gitcall, "declared_suite", return_value=suite), \
                            patch.object(gate, "run_done_when", return_value=(True, "[exit 0]")), \
                            patch.object(roundloop.suite_times, "refusal", return_value=None):
                        self.assertTrue(roundloop.final_check(lp, "origin/main"))
                        if mode == "amend":
                            self.assertTrue(deliver.push(lp))
                line = prompts.base_proof_line(lp.state)
                self.assertIn(f"- {line}", deliver.pr_body(lp.state).splitlines())
                handback.write_result(t.directory, {**lp.state, "worktree": str(t.wt)}, [check])
                self.assertIn(line, (t.directory / "result.md").read_text().splitlines())
                if mode == "amend":
                    self.assertEqual(line, proven)
                else:
                    self.assertIn(played[:12], line)
                    self.assertIn(t.base[:12], line)
                    self.assertNotIn("passes with this change", line)

        # Fallback records without `reviewed_head_sha` still match `passed_head_sha` on rebase.
        base, head, rebased = "a" * 40, "b" * 40, "c" * 40
        for review in ({"head_sha": rebased, "passed_head_sha": head, "rebased_from": head},
                       {"head_sha": rebased, "passed_head_sha": head}):
            self.assertEqual(prompts.base_proof_line({
                "base_proof": "proven",
                "base_proof_commits": {"base_sha": base, "head_sha": head},
                "review": review}), proven)

    def test_legacy_malformed_owed_and_inapplicable_base_proof_lines(self):
        base, head = "a" * 40, "b" * 40
        review = {"verdict": "PASS", "head_sha": head, "passed_head_sha": head}
        legacy = prompts.base_proof_line({"base_proof": "proven", "review": review})
        self.assertTrue(legacy.startswith("base proof: "), legacy)
        self.assertNotIn("passes with this change", legacy)
        for bad in (None, "raw-string", [], {}, {"base_sha": base},
                    {"base_sha": base, "head_sha": "not-a-sha\n- injected"},
                    {"base_sha": "short", "head_sha": head},
                    {"base_sha": head, "head_sha": head},
                    {"base_sha": "a" * 40, "head_sha": "b" * 64}):
            with self.subTest(bad=bad):
                line = prompts.base_proof_line({"base_proof": "proven", "review": review,
                                                "base_proof_commits": bad})
                self.assertEqual(line, legacy)
                self.assertNotIn("injected", line)
                self.assertNotIn("raw-string", line)
        for bad_review in (None, {"head_sha": "bad\nline"}, {"head_sha": head, "passed_head_sha": "bad"},
                           {"head_sha": head, "rebased_from": "bad"},
                           {"head_sha": head, "reviewed_head_sha": "bad"}):
            with self.subTest(bad_review=bad_review):
                line = prompts.base_proof_line({
                    "base_proof": "proven",
                    "base_proof_commits": {"base_sha": base, "head_sha": head},
                    "review": bad_review})
                self.assertIn(head[:12], line)
                self.assertIn(base[:12], line)
                self.assertNotIn("passes with this change", line)
                self.assertNotIn("bad", line)
        self.assertEqual(prompts.base_proof_line({"base_proof": "owed"}),
                         "base proof: none shown (not tried yet)")
        self.assertEqual(prompts.base_proof_line({"base_proof": "owed", "base_proof_note": "why"}),
                         "base proof: none shown (why)")
        for value in (None, "regression.sh", "at landing"):
            self.assertEqual(prompts.base_proof_line({"base_proof": value}), "")
        self.assertEqual(prompts.base_proof_line({}), "")

    def installed(self):
        venv = self.root / ".venv"
        site = venv / "lib/python3/site-packages"
        site.mkdir(parents=True)
        (venv / "lib64").symlink_to("lib")
        (site / "data.py").write_bytes(b"abc")
        return venv, site

    def test_installed_contents_show_a_write_that_times_do_not(self):
        venv, site = self.installed()
        target = self.root / "module"
        target.write_bytes(b"def")
        (site / "linked.py").symlink_to(target)
        for path in (site / "data.py", target):
            with (self.subTest(path=path.name), path.open("r+b") as file,
                  mmap.mmap(file.fileno(), 0) as data):
                data[0] = 48
                before = replay_python.contents(venv)
                self.assertTrue(before)
                self.assertEqual(replay_python.contents(venv), before)
                data[0] = 49
                self.assertNotIn(replay_python.contents(venv), (None, before))
        for name, change in (("rename", lambda: (site / "data.py").rename(site / "b.py")),
                             ("mode", lambda: (site / "b.py").chmod(0o700)),
                             ("empty directory", lambda: (site / "empty").mkdir())):
            with self.subTest(name):
                before = replay_python.contents(venv)
                change()
                self.assertNotIn(replay_python.contents(venv), (None, before))
        before = replay_python.contents(raw_root := os.fsencode(venv))
        (site / "b.py").write_bytes(b"xyz")
        self.assertNotIn(replay_python.contents(raw_root), (None, before))

    def test_installed_contents_decline_what_they_cannot_know(self):
        venv, site = self.installed()
        odd = site / "odd"
        for target in (venv, site, self.root, "missing", "odd", "/dev/null", "/proc/self/status"):
            with self.subTest(target=target):
                odd.symlink_to(target)
                self.assertIsNone(replay_python.contents(venv))
                odd.unlink()
        os.mkfifo(odd)
        self.assertIsNone(replay_python.contents(venv))
        odd.unlink()
        self.assertTrue(replay_python.contents(venv))

        alias = self.root / "alias"
        alias.symlink_to(venv)
        self.assertIsNone(replay_python.contents(alias))
        (venv / "lib").rename(self.root / "elsewhere")
        (venv / "lib").symlink_to(self.root / "elsewhere")
        self.assertIsNone(replay_python.contents(venv))
        (venv / "lib").unlink()
        (self.root / "elsewhere").rename(venv / "lib")

        for name in ("open", "scandir"):        # root reads what its mode forbids
            with self.subTest(name), patch.object(replay_python.os, name, side_effect=PermissionError):
                self.assertIsNone(replay_python.contents(venv))

        # Deeper than a path can name: each step is made from the one above it.
        fd = os.open(site, os.O_RDONLY)
        for _ in range(20):
            os.mkdir("d" * 250, dir_fd=fd)
            below = os.open("d" * 250, os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = below
        os.close(fd)
        self.assertIsNone(replay_python.contents(venv))

    def test_installed_contents_read_each_file_once_within_a_bound(self):
        venv, site = self.installed()
        for name in ("one.py", "two.py"):
            (site / name).symlink_to("data.py")
        os.link(site / "data.py", site / "hard.py")
        # lib, lib64, python3, site-packages and four names of one file of three bytes
        for limit, value, known in (("_MAX_BYTES", 3, True), ("_MAX_BYTES", 2, False),
                                    ("_MAX_ENTRIES", 8, True), ("_MAX_ENTRIES", 7, False)):
            with self.subTest(limit=limit, value=value), patch.object(replay_python, limit, value):
                self.assertEqual(bool(replay_python.contents(venv)), known)

        real = os.fstat
        seen = []

        def grown(fd):
            seen.append(fd)
            if len(seen) == 2:      # after the read, before its last look
                with (site / "data.py").open("ab") as file:
                    file.write(b"more")
            return real(fd)

        with patch.object(replay_python.os, "fstat", grown):
            self.assertIsNone(replay_python.contents(venv))
        self.assertEqual(len(seen), 2)
        for stop in (KeyboardInterrupt, record.StopRequested):
            with (self.subTest(stop=stop), patch.object(replay_python.os, "open", side_effect=stop),
                  self.assertRaises(stop)):
                replay_python.contents(venv)

    def linked_venv(self, name=".venv", exe=None):
        venv = self.root / name
        subprocess.run([exe or sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
        site = next(venv.glob("lib/python*/site-packages"))
        (dist := site.with_name("dist-packages")).mkdir()
        (site.parent / "lib-dynload").mkdir(exist_ok=True)
        return venv, site, dist

    def linked_project(self):
        main, self.wt = self.wt, self.root / "acme copy"
        run.git(main, "worktree", "add", "--quiet", "--detach", str(self.wt), "HEAD")
        return self.linked_venv(main / ".venv")[:2]

    def test_project_python_beside_both_replays_keeps_writes_private(self):
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        (self.wt / "tests/check.py").write_text(
            "from pathlib import Path\nimport subprocess, marker, broken\n"
            "assert not (Path.cwd().parent / '.venv').exists()\n"
            "assert not subprocess.check_output(['git', 'status', '--porcelain'])\n"
            "p = Path(marker.__file__).with_name('polluted')\n"
            "assert not p.exists()\ntry: p.touch()\nexcept OSError: pass\n"
            "print(marker.value, flush=True)\nassert broken.first([]) is None\n")
        self.commit("Check empty input with an installed module")
        _, site = self.linked_project()
        (site / "marker.py").write_text("value = 'installed marker'\n")
        cmd = f"(cd tests && PYTHONPATH=.. {PROJECT_PYTHON} -B check.py)"
        lp = self.loop([cmd], suite="true")
        ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        self.assertEqual(lp.state["base_proof"], "proven", text)
        for log, code in (("base.log", 1), ("head.log", 0)):
            output = (self.directory / log).read_text()
            self.assertIn(f"$ {cmd}\n[exit {code}]", output)
            self.assertIn("installed marker", output)
        self.assertFalse((site / "polluted").exists())
        with roundloop.replay_checkout(lp) as checkout:
            self.assertEqual(gitcall.common_dir(checkout), checkout / ".git")

    def test_only_direct_python_calls_look_for_a_project_environment(self):
        check = f"PYTHONPATH=. {PROJECT_PYTHON} -B tests/check.py"
        with patch.object(gitcall, "common_dir", side_effect=AssertionError):
            for other in ("true", f"echo {check}", f"test -x {PROJECT_PYTHON}",
                          f"{check} || true", f"{check} $(date)", f"(cd ../other && {check})"):
                with self.subTest(other=other):
                    self.assertIsNone(roundloop._replay_venv(self.wt, [check, other], self.base, "HEAD"))

    def test_project_python_needs_a_linked_worktree_and_no_tracked_venv_on_either_side(self):
        venv, _ = self.linked_project()
        cmds = [PROJECT_PYTHON, f"PYTHONPATH=. {PROJECT_PYTHON} -m unittest tests.check"]
        self.assertIsNone(roundloop._replay_venv(venv.parent, cmds, self.base, "HEAD"))
        self.assertEqual(roundloop._replay_venv(self.wt, cmds, self.base, "HEAD"), venv)
        (self.wt / ".venv").mkdir()
        (self.wt / ".venv/tracked").touch()
        self.commit("Track part of the environment")
        for base, head in ((self.base, "HEAD"), ("HEAD", self.base)):
            self.assertIsNone(roundloop._replay_venv(self.wt, cmds, base, head))

    def test_project_python_must_still_match_after_each_probe(self):
        self.fixed()
        venv, site = self.linked_project()
        lp = self.loop([PROJECT_PYTHON])
        for when, path in (("base.log", site / "installed.py"), ("head.log", venv / "pyvenv.cfg")):
            def probe(selected, cwd, log, *args, marks, **_kw):
                self.assertEqual((gitcall.common_dir(cwd).parent / ".venv").resolve(), venv)
                if log.name == when:
                    path.write_text("changed\n")
                marks.append(1 if log.name == "base.log" else 0)
                return not marks[0], ""

            with self.subTest(when=when), patch.object(gate, "run_done_when", side_effect=probe) as gate_run:
                self.assertIn("environment changed", roundloop.fails_on_base(lp))
                self.assertEqual(gate_run.call_count, 1 if when == "base.log" else 2)

    def test_failed_control_only_reports_git_alone_for_an_unusable_environment(self):
        self.fixed()
        venv, _ = self.linked_project()
        lp = self.loop([f"{PROJECT_PYTHON} -B missing.py"])
        self.assertIn("project's Python environment", roundloop.fails_on_base(lp))
        (venv / "pyvenv.cfg").unlink()
        self.assertIn("made from git alone", roundloop.fails_on_base(lp))

    def test_venv_stamp_tracks_changes_and_standard_setuptools_pth_in_one_walk(self):
        venv, site, _ = self.linked_venv()
        scanned, real_scandir = [], os.scandir
        with patch.object(replay_python.os, "scandir",
                          side_effect=lambda p: (scanned.append(os.fspath(p)), real_scandir(p))[1]):
            before = replay_python.stamp(venv)
        self.assertTrue(before and len(scanned) == len(set(scanned)))
        self.assertEqual(replay_python.stamp(venv), before)

        # Exact standard setuptools hook bytes, checked independently of the implementation.
        hook = (b"import os; var = 'SETUPTOOLS_USE_DISTUTILS'; "
                b"enabled = os.environ.get(var, 'local') == 'local'; "
                b"enabled and __import__('_distutils_hack').add_shim(); \n")
        (pth := site / "distutils-precedence.pth").write_bytes(hook)
        self.assertNotIn(with_pth := replay_python.stamp(venv), (None, before))
        (pkg := site / "pkg").mkdir()
        (mod := pkg / "mod.py").write_bytes(b"x = 1\n")
        (pkg / "weights.pth").write_bytes(b"not-a-site-pth\n")
        self.assertNotIn(with_pkg := replay_python.stamp(venv), (None, with_pth))
        with mod.open("r+b") as file, mmap.mmap(file.fileno(), 0) as data:
            data[4] = ord("2")
            self.assertNotIn(replay_python.stamp(venv), (None, with_pkg))
        for bad in (f"{self.root}\n".encode(), hook + f"{self.root}\n".encode(),
                    b"import os\n", b"\xef\xbb\xbf" + hook, hook + b" " * 1024):
            pth.write_bytes(bad)
            self.assertIsNone(replay_python.stamp(venv), bad[:32])
        pth.unlink()
        (outside := self.root / "elsewhere.pth").write_bytes(hook)
        pth.symlink_to(outside)
        self.assertIsNone(replay_python.stamp(venv))
        base = Path(sys.executable).resolve()
        (alias := self.root / "prefix/bin" / base.name).parent.mkdir(parents=True)
        alias.symlink_to(base)
        (self.root / "prefix/lib").symlink_to(base.parent.parent / "lib")
        self.assertTrue(replay_python.stamp(self.linked_venv(".venv-prefix", exe=alias)[0]))

    def test_venv_stamp_declines_bad_setup_and_linked_interpreter_layout(self):
        venv, _, _ = self.linked_venv()
        cfg, content = venv / "pyvenv.cfg", (venv / "pyvenv.cfg").read_text()
        ver_line = next(l for l in content.splitlines() if l.startswith("version ="))
        for raw in (b"home = /bin\n", content.replace("false", "true").encode(),
                    (content + "include-system-site-packages = true\n").encode(), (content + "HOME = /usr/bin\n").encode(),
                    b"include-system-site-packages = false\n", (content + "not-a-setting\n").encode(),
                    (content + "= value\n").encode(), b"\xef\xbb\xbf" + content.encode(),
                    content.encode() + b"\x00", content.encode() + b"\xff\n",
                    content.encode() + b"x = " + b"a" * replay_python._CFG_MAX,
                    *(content.replace(ver_line, f"version = {v}").encode() for v in (
                        "3.10.14", "unknown", "", "3.99.0", f"{'9' * 5000}.13.5", f"3.{'9' * 5000}.5", f"3.13.{'9' * 5000}"))):
            cfg.write_bytes(raw)
            self.assertIsNone(replay_python.stamp(venv), raw[:40])
        cfg.write_text(content)
        self.assertTrue(replay_python.stamp(venv))
        for path in (cfg, venv / "bin", venv):
            saved = path.rename(self.root / "elsewhere")
            path.symlink_to(saved)
            self.assertIsNone(replay_python.stamp(venv), path.name)
            path.unlink()
            saved.rename(path)
        (venv / "bin/pyvenv.cfg").write_text(content)
        self.assertIsNone(replay_python.stamp(venv))
        (venv / "bin/pyvenv.cfg").unlink()
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--copies", str(self.root / ".venv-copy")], check=True)
        self.assertIsNone(replay_python.stamp(self.root / ".venv-copy"))

        base, host_bin = Path(sys.executable).resolve(), self.root / "host/bin"
        host_bytes = base.read_bytes()
        host_bin.mkdir(parents=True)
        (host_py := host_bin / base.name).write_bytes(host_bytes)
        host_py.chmod(0o755)
        sv = self.linked_venv(".venv-host", exe=host_py)[0]
        with patch.object(subprocess, "Popen", side_effect=AssertionError("executed")):
            self.assertTrue(replay_python.stamp(sv))
        for bad_bytes, mode in (
                (b"", 0o755), (b"#!/bin/sh\nexec python3 \"$@\"\n", 0o755), (host_bytes[:6], 0o755), (host_bytes[:64], 0o755),
                ((thin := struct.pack("<8I", 0xfeedfacf, 0x0100000c, 0, 2, 20, 1600, 0, 0)).ljust(64, b"\0"), 0o755),
                (struct.pack(">7I", 0xcafebabe, 1, 0x0100000c, 0, 16384, 32768, 14).ljust(64, b"\0"), 0o755),
                (struct.pack(">12I", 0xcafebabe, 2, 0x01000007, 3, 16384, 16384, 14, 0x0100000c, 0, 32768, 32768, 14).ljust(16384, b"\0") + thin.ljust(16384, b"\0"), 0o755),
                (host_bytes, 0o644)):
            host_py.write_bytes(bad_bytes)
            host_py.chmod(mode)
            self.assertIsNone(replay_python.stamp(sv))
        host_py.chmod(0o755)
        (host_bin / f"{base.name}._pth").write_text(".\n")
        self.assertIsNone(replay_python.stamp(sv))
        (host_bin / f"{base.name}._pth").unlink()
        scfg, valid = sv / "pyvenv.cfg", (sv / "pyvenv.cfg").read_text()
        for old, new in ((str(host_bin), str(host_py)), (str(host_bin), str(self.root)), (str(host_bin), "host/bin"),
                         (str(host_bin), str(sv / "bin")), (str(host_py), str(self.root / "other"))):
            scfg.write_text(valid.replace(old, new, 1))
            self.assertIsNone(replay_python.stamp(sv), new)
        scfg.write_text(valid)
        self.assertTrue(replay_python.stamp(sv))
        (py := sv / "bin/python").unlink()
        py.symlink_to("/usr/bin/true")
        scfg.write_text(valid.replace(f"home = {host_bin}", "home = /usr/bin").replace(f"executable = {host_py}", "executable = /usr/bin/true"))
        self.assertIsNone(replay_python.stamp(sv))
        py.unlink()
        py.touch()
        scfg.write_text(valid)
        self.assertIsNone(replay_python.stamp(sv))

    def test_venv_stamp_declines_startup_hooks_unsupported_trees_and_errors(self):
        venv, site, dist = self.linked_venv()
        for where in (venv / "bin", site, dist, site.parent, site.parent / "lib-dynload"):
            for name in ("sitecustomize.py", "usercustomize.py", "Python._pth", "plugin.start"):
                (hook := where / name).write_text("extra\n")
                self.assertIsNone(replay_python.stamp(venv), f"{where.name}/{name}")
                hook.unlink()
        for bad in (site / "custom.pth", site / "UPPER.PTH", dist / "local.pth"):
            bad.write_text("/tmp\n")
            self.assertIsNone(replay_python.stamp(venv), bad.name)
            bad.unlink()
        for setup, cleanup in ((lambda: (site / "sitecustomize").mkdir(), lambda: (site / "sitecustomize").rmdir()),
                               (lambda: os.mkfifo(site / "pipe"), lambda: (site / "pipe").unlink())):
            setup()
            self.assertIsNone(replay_python.stamp(venv))
            cleanup()
        with patch.object(replay_python, "_MAX_ENTRIES", 2):
            self.assertIsNone(replay_python.stamp(venv))
        for fail_path in (f"{(venv / 'bin/python').resolve()}._pth", str(venv / "bin/pyvenv.cfg")):
            orig = os.lstat
            with patch.object(replay_python.os, "lstat", side_effect=lambda n, *a, _p=fail_path, _o=orig, **kw:
                              (_ for _ in ()).throw(OSError(errno.EIO, "I/O", _p)) if os.fspath(n) == _p else _o(n, *a, **kw)):
                self.assertIsNone(replay_python.stamp(venv), fail_path)
        for name in ("open", "scandir"):
            with patch.object(replay_python.os, name, side_effect=PermissionError):
                self.assertIsNone(replay_python.stamp(venv))
            for stop in (KeyboardInterrupt, record.StopRequested):
                with patch.object(replay_python.os, name, side_effect=stop), self.assertRaises(stop):
                    replay_python.stamp(venv)

if __name__ == "__main__":
    REPO = rerun_on_tmpfs(REPO)
    unittest.main(verbosity=2)

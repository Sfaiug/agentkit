"""A fix's real regression passes on HEAD, fails on base, and leaves HEAD clean."""

from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from fixtures.hand_in import submitting
from agentkit import care_probe, config, gitcall, prompts, roundloop, run, turns, worker
from agentkit import record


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
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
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
        self.script = self.directory / turns.REGRESSION
        self.script.parent.mkdir()
        self.logs = []

    def commit(self, message):
        run.git(self.wt, "add", ".")
        run.git(self.wt, "commit", "-qm", message)

    def loop(self, cmds=None, state=None):
        if state is None:
            workers = self.cfg["defaults"]["workers"]
            executor = workers[0]
            reviewer = next(n for n in workers if config.model(self.cfg, n)["provider"] !=
                            config.model(self.cfg, executor)["provider"])
            state = {"run_id": "regression-test", "state": "running", "base": "main",
                     "base_sha": self.base, "branch": "ak/fix-api", "rounds": 3,
                     "executor": executor, "reviewer": reviewer, "round_summaries": []}
            record.save_state(self.directory, state)
        cmds = cmds if cmds is not None else [f"bash {shlex.quote(str(self.script))}"]
        lp = run.Loop(self.cfg, self.directory, state, {}, self.logs.append, self.wt,
                      "# Fix empty input", cmds, "context")
        lp.rnd = 1
        return lp

    def assert_restored(self, head, status=""):
        self.assertEqual(run.git(self.wt, "rev-parse", "HEAD"), head)
        self.assertEqual(run.git(self.wt, "symbolic-ref", "--short", "HEAD"), "ak/fix-api")
        self.assertEqual(run.git(self.wt, "status", "--porcelain"), status)

    def test_passing_everywhere_fails_the_gate_even_when_the_reviewer_passes(self):
        self.script.write_text("exit 0\n")
        lp = self.loop()
        head = run.git(self.wt, "rev-parse", "HEAD")
        ok, text = run.verify_work(lp)
        self.assertFalse(ok, "exit 0 passed the regression gate")
        self.assertIn(f"regression.sh passes on base {self.base}: it does not show the defect", text)
        self.assert_restored(head)
        lp.state["step"] = "reviewer"
        self.assertIsNone(roundloop.settled_gate(lp))
        with patch.object(turns, "call_retrying", side_effect=submitting((0, "VERDICT: PASS", None, False))):
            self.assertEqual(run.review(lp, "Fixture summary", ok, text), "FAIL")

    def test_a_run_started_before_the_check_had_its_folder_keeps_its_gate(self):
        legacy = self.directory / "regression.sh"
        legacy.write_text("exit 0\n")
        lp = self.loop([f"bash {shlex.quote(str(legacy))}"])
        ok, text = run.verify_work(lp)
        self.assertFalse(ok, "exit 0 passed the regression gate")
        self.assertIn(f"regression.sh passes on base {self.base}: it does not show the defect", text)
        lp.state["step"] = "reviewer"
        self.assertIsNone(roundloop.settled_gate(lp))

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
        ok, text = run.verify_work(lp)
        self.assertTrue(ok, text)
        base_output = (self.directory / "regression-base.log").read_text()
        self.assertIn(self.base, base_output)
        self.assertIn("[exit 1]", base_output)
        self.assertIn("IndexError", base_output)
        self.assertIn("[exit 0]", text)
        self.assertIn("empty input passed", text)
        self.assert_restored(head)
        lp.state["step"] = "reviewer"
        self.assertEqual(roundloop.settled_gate(lp), (True, text))
        resumed = self.loop(state=record.read_state(self.directory))
        with patch.object(worker, "limited", wraps=worker.limited) as limited:
            self.assertTrue(run.verify_work(resumed)[0])
        self.assertEqual(len(limited.call_args_list), 1, "base was probed again after resume")
        self.assertEqual((self.directory / "regression-base.log").read_text(), base_output)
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
            self.assertEqual(roundloop.regression_fails_before(lp), "")
            self.assertTrue(record.read_state(self.directory)["regression_checked"])
            base_output = (self.directory / "regression-base.log").read_text()
            self.assertIn("saw base", base_output)
            self.assertIn("[exit 1]", base_output)
            self.assert_restored(head)
            ok, text = run.verify_work(lp)
            self.assertTrue(ok, text)
            self.assertIn("saw head", text)
        self.assertTrue(list((self.wt / "__pycache__").glob("same.*.pyc")))
        self.assert_restored(head)

    def test_a_branch_changing_only_tests_is_proven_on_base_as_it_is(self):
        (self.wt / "tests/check.py").write_text("assert False, 'flaky'\n")
        self.commit("Flaky check")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tests/check.py").write_text("assert True\n")
        self.commit("Fix the flaky check")
        head = run.git(self.wt, "rev-parse", "HEAD")
        self.script.write_text("python3 tests/check.py\n")
        lp = self.loop()
        self.assertEqual(roundloop.regression_fails_before(lp), "")
        self.assertIn("flaky", (self.directory / "regression-base.log").read_text())
        self.assert_restored(head)
        ok, text = run.verify_work(self.maintenance())
        self.assertTrue(ok, text)
        self.assertIn("flaky", (self.directory / "round-1/regression-base.log").read_text())
        self.assert_restored(head)

    def test_other_runs_and_failing_done_when_do_not_probe(self):
        lp = self.loop(["true"])
        self.assertTrue(run.verify_work(lp)[0])
        self.assertFalse((self.directory / "regression-base.log").exists())
        self.script.write_text("exit 0\n")
        lp = self.loop(["false"])
        self.assertFalse(run.verify_work(lp)[0])
        self.assertFalse((self.directory / "regression-base.log").exists())
        self.assert_restored(self.base)

    def test_a_fix_run_owes_no_other_proof_than_its_regression_sh(self):
        # launched under the rule that every change's checks fail on base, a fix run still
        # proves its regression.sh in its own checkout -- one that enters it by path included
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        self.script.write_text(f"cd {shlex.quote(str(self.wt))}\nPYTHONPATH=. python3 tests/check.py\n")
        lp = self.loop()
        lp.state["base_proof"] = "regression.sh"      # as start_followups' receipt says
        ok, text = run.verify_work(lp)
        self.assertTrue(ok, text)
        state = record.read_state(self.directory)
        self.assertTrue(state["regression_checked"])
        self.assertFalse((self.directory / "base.log").exists())    # no replay of its own
        self.assertEqual(prompts.base_proof_line(state), "")             # nor a line in its PR

    def test_interrupted_probe_restores_the_branch_without_recording_success(self):
        self.script.write_text("exit 0\n")
        lp = self.loop(["true"])
        limited = worker.boxed

        def interrupt(cmd, *args, **kwargs):
            if cmd == ["bash", "-c", f"bash {shlex.quote(str(self.script))}"]:
                (self.wt / "broken.py").write_text("probe\n")
                (self.wt / "probe-output").write_text("probe\n")
                raise run.Stopped("fixture stop")
            return limited(cmd, *args, **kwargs)

        with patch.object(worker, "boxed", side_effect=interrupt):
            with self.assertRaises(run.Stopped):
                run.verify_work(lp)
        self.assert_restored(self.base)
        self.assertFalse(record.read_state(self.directory).get("regression_checked"))

    def maintenance(self):
        lp = self.loop()
        lp.state["followup"] = {"run": "parent", "care": "f" * 64, "text": "preserve coverage"}
        return lp

    def change_keep(self):
        (self.wt / "keep.txt").write_text("new\n")
        self.commit("Change keep")
        return run.git(self.wt, "rev-parse", "HEAD")

    def test_refused_proof_reset(self):
        head = self.change_keep()
        keep, draft = self.wt / "keep.txt", self.wt / "draft"
        draft.write_bytes(b"notes")
        log = self.directory / "proof.log"
        real = gitcall.tool_run

        def refuse_first_reset(cmd, *args, **kwargs):
            seen.append(cmd[3])
            if cmd[3] == "reset" and "--hard" in cmd and seen.count("reset") == 1:
                return code, "", "fixture reset failure"
            return real(cmd, *args, **kwargs)

        def assert_recovered():
            self.assertNotIn("probe_checkout", record.read_state(self.directory))
            self.assertEqual(keep.read_bytes(), b"new\n")
            self.assertEqual(draft.read_bytes(), b"notes")
            self.assert_restored(head, "?? draft")

        for code, error in ((128, config.Error), (None, run.Stopped)):
            with self.subTest(code=code):
                lp = self.loop()
                keep.write_bytes(b"local edit")
                seen = []
                worker.kill_marked.reset_mock()
                with patch.object(gitcall, "tool_run", refuse_first_reset), \
                        patch.object(worker, "boxed", wraps=worker.boxed) as boxed:
                    with self.assertRaisesRegex(error, "fixture reset failure") as raised:
                        prompts.proof_on(lp, "grep -qx 'local edit' keep.txt", log, head)
                self.assertIs(type(raised.exception), error)
                self.assertEqual(seen.count("reset"), 1)
                self.assertNotIn("checkout", seen)
                boxed.assert_not_called()
                worker.kill_marked.assert_called_once()
                self.assertEqual(keep.read_bytes(), b"local edit")
                self.assertEqual(draft.read_bytes(), b"notes")
                state = record.read_state(self.directory)
                self.assertEqual(state["probe_checkout"]["head"], head)

                self.loop(state=state)
                assert_recovered()

        keep.write_bytes(b"local edit")
        proof = prompts.proof_on(self.loop(), "grep -qx base keep.txt", log, self.base)
        self.assertEqual(proof["returncode"], 0, proof)
        assert_recovered()

    def test_maintenance_cannot_prove_a_failure_with_ignored_output_from_head(self):
        (self.wt / ".gitignore").write_text("noise/\n")
        self.commit("Ignore generated output")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        head = self.change_keep()
        noise = self.wt / "noise"
        noise.mkdir()
        (noise / "unrelated").write_bytes(b"keep")
        self.script.write_text("mkdir -p noise\n"
                               "if grep -qx new keep.txt; then touch noise/result; exit 0; fi\n"
                               "test ! -f noise/result\n")
        lp = self.maintenance()
        self.assertFalse(run.verify_work(lp)[0])
        self.assertIn("[exit 0]", (self.directory / "round-1/regression-base.log").read_text())
        self.assertNotIn("regression_checked", lp.state)
        self.assertFalse((noise / "result").exists())
        self.assertEqual((noise / "unrelated").read_bytes(), b"keep")
        self.assert_restored(head)

    def test_maintenance_repeats_both_sides_even_with_an_exact_receipt(self):
        head = self.change_keep()
        self.script.write_text("echo checking\ngrep -qx new keep.txt\n")
        lp = self.maintenance()
        lp.state["regression_checked"] = True
        receipt = {"head_sha": head, "base_sha": self.base,
                   "script_sha256": hashlib.sha256(self.script.read_bytes()).hexdigest()}
        for _ in range(2):
            with patch.object(worker, "boxed", wraps=worker.boxed) as boxed:
                ok, text = run.verify_work(lp)
            self.assertTrue(ok, text)
            self.assertIn("checking", text)
            self.assertEqual(record.read_state(self.directory)["regression_checked"], receipt)
            first, second = boxed.call_args_list
            self.assertEqual(first.args[0], second.args[0])
            self.assertEqual(len({first.kwargs["cwd"], second.kwargs["cwd"], str(self.wt)}), 3)
        with patch.object(worker, "boxed", side_effect=run.Stopped("fixture stop")):
            with self.assertRaises(run.Stopped):
                run.verify_work(lp)
        self.assertNotIn("regression_checked", record.read_state(self.directory))
        self.assert_restored(head)

    def test_replacing_the_script_after_head_neither_changes_the_base_check_nor_earns_proof(self):
        self.change_keep()
        self.script.write_text("echo original\ngrep -qx new keep.txt\n")
        lp = self.maintenance()
        boxed = worker.boxed

        def replace(*args, **kwargs):
            result = boxed(*args, **kwargs)
            self.script.write_text("exit 0\n")
            return result

        with patch.object(worker, "boxed", side_effect=replace):
            self.assertFalse(run.verify_work(lp)[0])
        self.assertIn("original", (self.directory / "round-1/regression-base.log").read_text())
        self.assertNotIn("regression_checked", record.read_state(self.directory))

    def test_maintenance_lays_changed_tests_over_base_code_only(self):
        # After the branch took them, the target drops tests/gone.py, so neither side holds it,
        # and makes tests/widget a folder, whose files only base holds below the deleted path.
        widget = self.wt / "tests/widget"
        (self.wt / "tests/gone.py").write_text("assert True\n")
        widget.write_text("assert True\n")
        self.commit("Add tests")
        run.git(self.wt, "checkout", "-qB", "main")
        (self.wt / "tests/gone.py").unlink()
        widget.unlink()
        widget.mkdir()
        (widget / "check.py").write_text("assert True\n")
        self.commit("Move the widget test")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-q", "ak/fix-api")
        (self.wt / "tests/gone.py").unlink()
        widget.unlink()
        (self.wt / "tests/added.py").write_text("assert True\n")
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "tests/removed.py").unlink()
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        # Both tips and their fork, not the fork's parent: only the clone knows where history ends.
        run.git(self.root, "clone", "-q", "--depth=2", "--no-single-branch", self.wt.as_uri(),
                str(self.root / "shallow"))
        self.wt = self.root / "shallow"
        self.script.write_text("test -e tests/added.py -a ! -e tests/removed.py || exit 2\n"
                               "test ! -e tests/widget/check.py || exit 2\n"
                               "PYTHONPATH=. python3 tests/check.py\n")
        for lp, logs in ((self.loop(), self.directory), (self.maintenance(), self.directory / "round-1")):
            ok, text = run.verify_work(lp)
            self.assertTrue(ok, text)
            self.assertIn("IndexError", (logs / "regression-base.log").read_text())

    def test_maintenance_trials_inherit_no_other_repository_nor_bash_startup(self):
        (self.wt / ".gitignore").write_text("tests/removed.py\n")
        self.commit("Ignore local notes at the old test path")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tests/removed.py").unlink()
        head = self.change_keep()
        (self.wt / "tests/removed.py").write_text("local notes\n")
        self.script.write_text("test ! -e tests/removed.py || exit 2\n"
                               "git show HEAD:keep.txt | grep -qx new\n")
        (startup := self.root / "startup.sh").write_text("exit 3\n")
        with patch.dict(os.environ, {"GIT_DIR": str(self.wt / ".git"), "GIT_WORK_TREE": str(self.wt),
                                     "BASH_ENV": str(startup)}):
            ok, text = run.verify_work(self.maintenance())
        self.assertTrue(ok, text)
        self.assertEqual((self.wt / "tests/removed.py").read_text(), "local notes\n")
        self.assert_restored(head)

    def test_inherited_git_settings_neither_change_nor_omit_a_test_laid_over_base(self):
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        (self.wt / "tests/same.sh").write_text('test "$(cat keep.txt)" = base\n')
        self.commit("Handle empty input, testing what base already does")
        self.script.write_text("test -s tests/same.sh && bash tests/same.sh\n")
        (settings := self.root / "gitconfig").write_text("[core]\n\tautocrlf = true\n")
        for env in ({"GIT_CONFIG_GLOBAL": str(settings)}, {"GIT_LITERAL_PATHSPECS": "1"}):
            with patch.dict(os.environ, env):
                self.assertFalse(run.verify_work(self.maintenance())[0], env)
            self.assertIn("[exit 0]", (self.directory / "round-1/regression-base.log").read_text())

    def test_a_replaced_base_omits_no_test_laid_over_it(self):
        # The replace ref shows base already holding head's lenient check; base stores the strict.
        check = self.wt / "tests/check.py"
        check.write_text('assert open("keep.txt").read() == "new\\n"\n')
        self.commit("Strict check")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        check.write_text('assert open("keep.txt").read() in ("base\\n", "new\\n")\n')
        self.commit("Lenient check")
        view = run.git(self.wt, "commit-tree", "-p", f"{self.base}^", "-m", "Local view",
                       run.git(self.wt, "rev-parse", "HEAD^{tree}"))
        run.git(self.wt, "replace", self.base, view)
        self.change_keep()
        self.script.write_text("python3 tests/check.py\n")
        self.assertFalse(run.verify_work(self.maintenance())[0])
        self.assertIn("[exit 0]", (self.directory / "round-1/regression-base.log").read_text())

    def test_a_grafted_history_omits_no_test_laid_over_base(self):
        # A graft (inherited or in info/grafts) puts the relaxed test commit into base's ancestry.
        check = self.wt / "tests/check.py"
        check.write_text('assert open("keep.txt").read() == "new\\n"\n')
        self.commit("Strict check at the fork")
        fork = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "switch", "-q", "-c", "fixture-target")
        (self.wt / "target.txt").write_text("target update\n")
        self.commit("Unrelated target update")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "switch", "-q", "ak/fix-api")
        check.write_text('assert open("keep.txt").read() in ("base\\n", "new\\n")\n')
        self.commit("Relax the check")
        relaxed = run.git(self.wt, "rev-parse", "HEAD")
        head = self.change_keep()
        self.script.write_text("python3 tests/check.py\n")
        entry = f"{self.base} {fork} {relaxed}\n"
        base_log = self.directory / "round-1/regression-base.log"
        (grafts := self.root / "grafts").write_text(entry)
        with patch.dict(os.environ, {"GIT_GRAFT_FILE": str(grafts)}):
            self.assertEqual(run.git(self.wt, "merge-base", self.base, head), relaxed)
            self.assertFalse(run.verify_work(self.maintenance())[0])
            self.assertIn("[exit 0]", base_log.read_text())
        base_log.unlink()
        info_grafts = self.wt / ".git/info/grafts"
        info_grafts.write_text(entry)
        self.addCleanup(info_grafts.unlink, missing_ok=True)
        self.assertEqual(run.git(self.wt, "merge-base", self.base, head), relaxed)
        self.assertFalse(run.verify_work(self.maintenance())[0])
        self.assertIn("[exit 0]", base_log.read_text())

    def test_inherited_shallow_or_git_dir_omits_no_test_laid_over_base(self):
        # Cutting the real fork off on a merged target exposes an older fork matching head's test.
        check = self.wt / "tests/check.sh"
        relaxed = "grep -Eqx 'base|new' keep.txt\n"
        check.write_text(relaxed)
        self.commit("Accept both values in the old check")
        older_fork = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "switch", "-qc", "fixture-side")
        (self.wt / "side.txt").write_text("side update\n")
        self.commit("Update the side branch")
        run.git(self.wt, "switch", "-q", "ak/fix-api")
        check.write_text("grep -qx new keep.txt\n")
        self.commit("Require the new value at the real fork")
        run.git(self.wt, "switch", "-qc", "fixture-target")
        (self.wt / "target.txt").write_text("target update\n")
        self.commit("Update the target branch")
        boundary = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "merge", "-q", "--no-ff", "-m", "Merge side update", "fixture-side")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "switch", "-q", "ak/fix-api")
        check.write_text(relaxed)
        head = self.change_keep()
        self.script.write_text("bash tests/check.sh\n")
        (shallow := self.root / "other-shallow").write_text(boundary + "\n")
        other = self.root / "other"
        run.git(self.root, "clone", "-q", "--shared", str(self.wt), str(other))
        run.git(other, "remote", "remove", "origin")
        (other_git := other / ".git").joinpath("shallow").write_text(boundary + "\n")
        base_log = self.directory / "round-1/regression-base.log"
        for env in ({"GIT_SHALLOW_FILE": str(shallow)}, {"GIT_DIR": str(other_git)},
                    {"GIT_COMMON_DIR": str(other_git)}):
            base_log.unlink(missing_ok=True)
            with patch.dict(os.environ, env):
                self.assertEqual(run.git(self.wt, "merge-base", self.base, head), older_fork, env)
                self.assertFalse(run.verify_work(self.maintenance())[0], env)
                self.assertIn("[exit 0]", base_log.read_text())

    def test_maintenance_reads_promised_fork_tree_in_a_partial_clone(self):
        # Ignoring grafts and replace refs still reads a local object cache or fetches the fork tree.
        fork_tree = run.git(self.wt, "rev-parse", f"{self.base}^{{tree}}")
        cache = self.wt / ".git/objects"
        run.git(self.wt, "config", "uploadpack.allowFilter", "true")
        run.git(self.wt, "config", "uploadpack.allowAnySHA1InWant", "true")
        run.git(self.wt, "switch", "-q", "main")
        (self.wt / "target.txt").write_text("target\n")
        self.commit("Independent target update")
        self.base = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "switch", "-q", "ak/fix-api")
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text("def first(items):\n    return items[0] if items else None\n")
        self.commit("Handle empty input")
        head = run.git(self.wt, "rev-parse", "HEAD")
        thin = self.root / "thin"
        run.git(self.root, "clone", "-q", "--filter=tree:0", "-b", "ak/fix-api",
                self.wt.as_uri(), str(thin))
        run.git(thin, "switch", "-q", "main")
        run.git(thin, "switch", "-q", "ak/fix-api")
        self.wt = thin
        absent = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
        self.assertEqual(run.git(self.wt, "cat-file", "-t", fork_tree, check=False, env=absent), "")
        self.script.write_text("PYTHONPATH=. python3 tests/check.py\n")
        base_log = self.directory / "round-1/regression-base.log"
        for key in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_OBJECT_DIRECTORY"):
            base_log.unlink(missing_ok=True)
            with patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "", key: str(cache)}):
                ok, text = run.verify_work(self.maintenance())
            self.assertTrue(ok, (key, text))
            self.assertIn("[exit 1]", base_log.read_text())
        run.git(self.wt, "replace", "--graft", self.base, head)
        self.assertEqual(run.git(self.wt, "cat-file", "-t", fork_tree, check=False, env=absent), "")
        base_log.unlink(missing_ok=True)
        ok, text = run.verify_work(self.maintenance())
        self.assertTrue(ok, text)
        self.assertIn("[exit 1]", base_log.read_text())

    def test_maintenance_needs_a_completed_zero_and_one(self):
        self.change_keep()
        lp = self.maintenance()
        self.script.write_text("grep -qx new keep.txt\n")
        self.assertTrue(run.verify_work(lp)[0])
        for code in (2, 124, 125, 126, 127, 137):
            self.script.write_text(f"grep -qx new keep.txt || exit {code}\n")
            self.assertFalse(run.verify_work(lp)[0], code)
            self.assertNotIn("regression_checked", record.read_state(self.directory))
        self.script.write_text("grep -qx new keep.txt\n")
        for killed in (0, 1):
            with patch.object(worker, "boxed", side_effect=[(n, "", n == killed) for n in (0, 1)]):
                self.assertFalse(run.verify_work(lp)[0])
        # A long failure on head keeps its middle in the head's log and counts as one failed check.
        self.script.write_text("pad() { printf '%9000s\\n' ''; }\npad\necho widget-count-3\npad\nexit 1\n")
        ok, text = run.verify_work(lp)
        self.assertFalse(ok)
        self.assertEqual(prompts.done_when_counts(text, lp.every), (0, 1))
        lp.rnd = 2      # a later round keeps that log
        lp.round_dir.mkdir()
        self.script.write_text("grep -qx new keep.txt\n")
        self.assertTrue(run.verify_work(lp)[0])
        self.assertIn("widget-count-3", (self.directory / "round-1/regression-head.log").read_text())

    def test_maintenance_refuses_missing_or_invalid_inputs_without_running_any_command(self):
        self.change_keep()
        lp = self.maintenance()
        with patch.object(worker, "boxed") as boxed:
            self.assertFalse(run.verify_work(lp)[0])
            self.script.write_bytes(b"\0")
            self.assertFalse(run.verify_work(lp)[0])
            self.script.write_text("grep -qx new keep.txt\n")
            self.assertFalse(run.verify_work(lp, ["true"])[0])
            with patch.object(config, "TMP", self.root / "missing"):
                self.assertFalse(run.verify_work(lp)[0])
            with patch.object(roundloop.gitcall, "commit_identity", return_value={}):
                self.assertFalse(run.verify_work(lp)[0])
            del lp.state["base_sha"]
            self.assertFalse(run.verify_work(lp)[0])
            boxed.assert_not_called()

    def captured(self, data, commands=None):
        self.script.write_bytes(data)
        return care_probe.capture(self.directory, self.loop().every if commands is None else commands)

    def test_a_captured_check_runs_the_bytes_it_read_whatever_replaces_its_folder(self):
        source = ("# AK_SHARD=1/2 stays the check's own word\n"
                  "printf '%s|' \"$0\" 'naïve ✓' \"it's\" 'say \"AK_SHARD\"' '$HOME' > out.txt\n"
                  "grep -qx new keep.txt\n").encode()
        command, digest = self.captured(source)
        self.assertEqual(digest, hashlib.sha256(source).hexdigest())
        self.assertNotIn("AK_SHARD", command)
        self.assertNotIn("\n", command)
        shutil.rmtree(self.script.parent)
        self.script.parent.mkdir()
        self.assertNotEqual(self.captured(b"exit 0\n")[1], digest)
        call = lambda: subprocess.run(["bash", "-c", command], cwd=self.wt).returncode
        self.assertEqual(call(), 1)
        self.assertEqual((self.wt / "out.txt").read_text(),
                         "regression.sh|naïve ✓|it's|say \"AK_SHARD\"|$HOME|")
        (self.wt / "keep.txt").write_text("new\n")
        self.assertEqual(call(), 0)

    def test_a_captured_check_bash_cannot_parse_runs_nothing(self):
        source = b"touch ran\nexit 1\necho +(fixture)\n"
        self.script.write_bytes(source)
        self.assertEqual(subprocess.run(["bash", str(self.script)], cwd=self.wt).returncode, 1)
        (self.wt / "ran").unlink()
        command, _ = self.captured(source)
        default, _ = self.captured(b"probe-result() { [[ 1x2 =~ '1.2' ]] || return 7; }\nprobe-result\n")
        (self.root / "posix").write_text("set -o posix\n")
        # whatever the environment tells bash at start, the grammar checked and run is its default
        for env in ({}, {"BASHOPTS": "extglob"}, {"SHELLOPTS": "posix"}, {"POSIXLY_CORRECT": "1"},
                    {"BASH_COMPAT": "3.1"}, {"BASH_ENV": str(self.root / "posix")}):
            call = lambda cmd: subprocess.run(["bash", "-c", cmd], cwd=self.wt, capture_output=True,
                                              env={**os.environ, **env}).returncode
            self.assertEqual((call(command), (self.wt / "ran").exists(), call(default)),
                             (125, False, 7), env)

    def test_only_a_bounded_regular_check_from_the_run_down_is_captured(self):
        every = self.loop().every
        largest = ("exit 7 #" + "é" * ((care_probe.LIMIT - 8) // 2)).encode()
        self.assertEqual(len(largest), care_probe.LIMIT)
        command, _ = self.captured(largest, every)
        self.assertEqual(subprocess.run(["bash", "-c", command]).returncode, 7)
        for data in (largest + b"\n", b"", b"exit 0\0\n", b"exit 0 # \xff\n"):
            self.assertIsNone(self.captured(data, every), data[-9:])
        legacy = f"bash {shlex.quote(str(self.directory / 'regression.sh'))}"
        for commands in ([], every * 2, [every[0] + " x"], [legacy], [f"cd / && {every[0]}"]):
            self.assertIsNone(self.captured(b"exit 0\n", commands), commands)
        self.assertIsNotNone(self.captured(b"exit 0\n", every))

        def refused(run_dir=self.directory):
            command = f"bash {shlex.quote(str(run_dir / turns.REGRESSION))}"
            self.assertIsNone(care_probe.capture(run_dir, [command]))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        refused(Path(self.directory.name))
        (self.root / "linked run").symlink_to(self.directory)
        for spelling in ("", "/", "/."):
            refused(f"{self.root / 'linked run'}{spelling}")
        refused(f"{self.directory}\0")
        refused(f"{self.directory}\ud800")
        elsewhere = self.root / "elsewhere"
        shutil.copytree(self.script.parent, elsewhere)
        self.script.unlink()
        refused()
        self.script.symlink_to(elsewhere / self.script.name)
        refused()
        self.script.unlink()
        os.mkfifo(self.script)
        refused()       # no writer: refused, never waited on
        writer = os.open(self.script, os.O_RDWR)        # Linux opens a pipe both ways at once
        self.addCleanup(os.close, writer)
        os.write(writer, b"exit 0\n")
        refused()
        self.script.unlink()
        self.script.mkdir()
        refused()
        shutil.rmtree(self.script.parent)
        self.script.parent.symlink_to(elsewhere)
        refused()


if __name__ == "__main__":
    unittest.main(verbosity=2)

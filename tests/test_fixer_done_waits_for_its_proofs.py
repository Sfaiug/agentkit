"""A fixer hears a failing earlier proof before it can close its turn."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import py_compile
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import box, config, hand_in, record, worker


def unboxed():
    """Run the commands directly where only their launch or output matters."""
    def local(argv, env, out_dir, **_kw):
        # A supervisor touches its report before launch. Even if it never finishes
        # writing it, the command's exit 1 must still count.
        Path(out_dir, box.PROCESSES).touch()
        # A box sees the check's own timeout and would let it stay silent.
        return nullcontext((argv, env, {"declared": lambda pid: True}))

    return patch.object(box, "command", local)


class FixerDoneWaitsForItsProofs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-fixer-proofs-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / "acme"
        self.workspace.mkdir()
        (self.workspace / "api.py").write_text("answer = 0\n")
        self.command = "python3 -c " + shlex.quote(
            "import api; assert api.answer == 1, 'answer is still wrong'")
        self.findings = [self.finding(self.command)]
        self.env = {**os.environ, "HOME": str(self.root), "AGENTKIT_RUN": "",
                    "AGENTKIT_RUN_DIR": "", "AGENTKIT_SESSION": "", "AK_PARENT_RUN": "",
                    "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": ""}
        self.start()

    def finding(self, command, line=1):
        return {"kind": "finding", "path": "api.py", "line": line, "what": "wrong answer",
                "why": "breaks callers", "evidence": {"run": command, "returncode": 1,
                                                        "output": "earlier failure"}}

    def start(self, role="fixer", previous=None, checks=None):
        findings = self.root / "findings.json"
        findings.write_text(json.dumps(self.findings))
        self.file = Path(hand_in.start(self.root, self.workspace, previous=previous,
                                      role=role, findings=findings, checks=checks))
        self.env[hand_in.ENV] = str(self.file)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(REPO / "bin/ak"), "hand-in", *args],
                              cwd=self.workspace, env=self.env, capture_output=True,
                              text=True, timeout=30)

    def done(self, refusal=None):
        with patch.dict(os.environ, self.env):
            if refusal:
                with self.assertRaisesRegex(config.Error, refusal) as error:
                    hand_in.main(["done"])
            else:
                self.assertEqual(hand_in.main(["done"]), 0)
        self.assertEqual(hand_in.read(self.file).done, not refusal)
        if refusal:
            return str(error.exception)

    @unboxed()
    def test_done_refuses_a_failing_proof_then_accepts_the_uncommitted_fix(self):
        before = self.file.read_bytes()
        failure = self.done("earlier findings still fail")
        for message in ("api.py:1", "wrong answer", "exit 1", "answer is still wrong",
                        "Fix the code", "ak hand-in dispute", "--run", "exits 0"):
            self.assertIn(message, failure)
        self.assertEqual(self.file.read_bytes(), before)
        (self.workspace / "api.py").write_text("answer = 1\n")
        self.done()
        self.assertEqual((self.workspace / "api.py").read_text(), "answer = 1\n")

    @unboxed()
    def test_a_dispute_must_pass_and_then_skips_every_proof_at_its_site(self):
        self.findings.append(self.finding("exit 1"))
        self.start()
        dispute = ["dispute", "api.py:1@1", "The proof uses an obsolete API.", "--run"]
        with patch.dict(os.environ, self.env), patch.object(worker, "limited", wraps=worker.limited) as run:
            with self.assertRaisesRegex(config.Error, "must exit 0"):
                hand_in.main([*dispute, "false"])
            self.done("earlier findings still fail")
            self.assertEqual([call.args[0][-1] for call in run.call_args_list], [self.command, "exit 1"])
            self.assertEqual(hand_in.main([*dispute, "true"]), 0)
            # A resumed fixer keeps the dispute that its previous turn handed in.
            self.start(previous=self.file)
            run.reset_mock()
            self.done()
            self.assertEqual(run.call_count, 0)
        self.assertEqual(len(hand_in.read(self.file).disputes), 1)

    def test_every_undisputed_proof_runs_and_reports_its_last_lines(self):
        self.findings = [self.finding("printf 'start\\n'; seq 1 30; exit 1"),
                         self.finding("echo last failure; exit 7", line=2)]
        self.start()
        failure = self.done("earlier findings still fail")
        for message in ("api.py:1", "api.py:2", "exit 1", "exit 7", "29\n30", "last failure"):
            self.assertIn(message, failure)
        self.assertNotIn("\nstart\n", failure)

    def test_a_proof_finds_timeout_inside_its_copy(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as bindir:
            Path(bindir, "timeout").symlink_to(shutil.which("timeout"))
            self.env["PATH"] = bindir + os.pathsep + self.env["PATH"]
            self.done("answer is still wrong")

    def test_a_proof_runs_in_a_copy_that_goes_with_it(self):
        def git(*args):
            return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@localhost", *args],
                                  cwd=self.workspace, check=True, capture_output=True, text=True).stdout

        def found():
            return (git("status", "--short", "--ignored"), git("branch", "-v"),
                    {path.name: path.read_text() for path in self.workspace.iterdir() if path.is_file()})
        (self.workspace / ".gitignore").write_text("local.env\n")
        git("init", "-q"), git("add", "."), git("commit", "-qm", "base")
        temp = self.workspace / ".tmp"
        temp.mkdir()
        self.env["TMPDIR"] = str(temp)
        for name in ("local.env", "new.py"):
            (self.workspace / name).write_text("mine\n")
        # It needs all the fixer has, then writes, deletes, stages and moves on to another branch.
        self.findings = [self.finding(f"cat local.env new.py && {self.command} || exit 1; "
                                      "echo 'answer = 2' | tee api.py > junk.py; rm local.env .gitignore; mkdir -m 555 "
                                      "shut; git init -q demo; git add api.py junk.py; git switch -qc probe")]
        for answer, code in ((0, 2), (1, 0)):
            with self.subTest(answer=answer):
                (self.workspace / "api.py").write_text(f"answer = {answer}\n")
                self.start()
                before = found()
                result = self.cli("done")
                self.assertEqual(result.returncode, code, result.stderr)
                if code:
                    self.assertIn("answer is still wrong", result.stderr)
                self.assertEqual(found(), before)

    @unboxed()
    def test_a_proof_reads_the_working_file_even_with_stale_bytecode(self):
        path = self.workspace / "api.py"
        cache = self.workspace / "__pycache__" / f"api.{sys.implementation.cache_tag}.pyc"
        py_compile.compile(str(path), cfile=str(cache), doraise=True)
        stamp = path.stat().st_mtime_ns
        path.write_text("answer = 1\n")
        os.utime(path, ns=(stamp, stamp))
        self.done()

    @unboxed()
    def test_replaying_a_proof_adds_nothing_to_the_working_files(self):
        self.findings = [self.finding("python3 -c " + shlex.quote(
            "from pathlib import Path; assert {p.name for p in Path('.').iterdir()} == {'api.py'}"))]
        self.start()
        self.done()

    @patch.object(worker, "limited", return_value=(0, "", False))
    def test_quotes_and_other_roles_do_not_replay_proofs(self, run):
        for role in ("executor", "executor-scratch", "reviewer", "reviewer-pr", "reviewer-scratch"):
            with self.subTest(role=role):
                self.start(role)
                self.done()
                run.assert_not_called()
        self.findings[0]["evidence"] = {"quote": "answer = 0"}
        self.start()
        self.done()
        run.assert_not_called()

    def test_unrunnable_proofs_allow_done_but_plain_exit_124_does_not(self):
        for command in ("exit 126", "exit 127", "exit 124"):
            with self.subTest(command=command):
                self.findings = [self.finding(command)]
                self.start("fixer-scratch")
                self.done("exit 124" if command == "exit 124" else None)

    def test_a_signalled_proof_allows_done(self):
        self.findings = [self.finding("kill -TERM $$")]
        self.start("fixer-scratch")
        self.done()

    def test_a_timed_out_proof_allows_done(self):
        self.findings = [self.finding("exec sleep 30")]
        self.start()
        with patch.object(record, "CEILING_HOURS", 0), patch.object(worker, "kill_marked"):
            self.done()

    def test_a_shell_that_cannot_start_allows_done(self):
        bindir = self.root / "proof-bin"
        bindir.mkdir()
        self.env["PATH"] = str(bindir)
        for missing in (True, False):
            with self.subTest(missing=missing):
                if not missing:
                    (bindir / "bash").write_text("unexecutable shell\n")
                self.start()
                self.done()

    @unboxed()
    def test_a_proof_cannot_close_the_fixer_turn(self):
        self.findings = [self.finding(
            f"{shlex.quote(sys.executable)} {shlex.quote(str(REPO / 'bin/ak'))} hand-in done")]
        self.start(checks={"limit": 30})
        self.done("needs an active worker turn")

    def test_task_checks_judge_exit_codes_and_only_work_turns(self):
        self.findings = []
        for role in ("executor", "fixer", "executor-scratch", "fixer-scratch", "reviewer", "reviewer-pr"):
            for command, fails in (("echo FAIL; exit 0", False), ("echo missing; exit 7", True),
                                   ("exit 124", True), ("exit 126", False), ("exit 127", False),
                                   ("kill -TERM $$", False)):
                with self.subTest(role=role, command=command):
                    self.start(role, checks={"commands": [command]})
                    self.done("task checks still fail" if fails and not role.startswith("reviewer") else None)

    @unboxed()
    def test_a_failed_output_write_keeps_the_turn_open(self):
        limited = worker.limited

        def broken(*args, **kwargs):
            with patch.object(kwargs["output"], "write", side_effect=OSError("disk full")):
                return limited(*args, **kwargs)

        for role in ("executor", "fixer"):
            with self.subTest(role=role), patch.object(worker, "limited", broken):
                self.start(role, checks={"commands": ["echo check; exit 7"] if role == "executor" else []})
                self.done("disk full")

    @unboxed()
    def test_a_check_stopped_at_either_recorded_limit_allows_done(self):
        command = "sleep 8; exit 1"
        self.findings = [self.finding(command)]
        for role in ("executor", "fixer"):
            for limits in ({"silence": 0.05}, {"limit": 0.05}):
                with self.subTest(role=role, limits=limits):
                    self.start(role, checks={"commands": [command] if role == "executor" else [], **limits})
                    self.done()

    def test_without_timeout_on_path_no_check_runs(self):
        bindir = self.root / "check-bin"
        bindir.mkdir()
        (bindir / "bash").symlink_to("/bin/bash")
        self.env["PATH"] = str(bindir)
        self.start("executor", checks={"commands": ["echo ran > ran-check; exit 7"]})
        self.done()
        self.assertFalse((self.workspace / "ran-check").exists())

    def test_the_list_s_ceiling_starts_no_check_after_it_is_spent(self):
        self.start("executor", checks={"commands": ["exec sleep 30", "echo ran > ran-check; exit 7"],
                                       "limit": 0.05})
        self.done()
        self.assertFalse((self.workspace / "ran-check").exists())

    def test_preparing_each_copy_spends_the_proof_lists_budget(self):
        self.findings.append(self.finding("exit 7"))
        self.start(checks={"limit": 8})

        def prepare(*args):
            clock.monotonic.return_value += 5

        with patch.object(hand_in, "time") as clock, patch.object(box, "_copy_run", prepare), \
                patch.object(worker, "limited", return_value=(0, "", False)) as run:
            clock.monotonic.return_value = 0
            self.done()
            self.assertEqual(run.call_count, 1)
            cmd, limit = run.call_args.args
            self.assertEqual((box.inside(cmd)[3], limit), ("3", 3))


if __name__ == "__main__":
    unittest.main()

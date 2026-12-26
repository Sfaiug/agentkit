"""A proof, and a check probed on the target, run in a throwaway copy of the run's checkout, so
nothing they do there reaches it."""

import os, shlex, shutil, signal, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fix_run_regression as regression
from agentkit import box, config, handback, prompts, record, roundloop, run

# Whatever a command can do to a checkout, its index, its branches and its drafts.
WRECK = """set -e
echo edit > keep.txt && git add keep.txt
git -c user.name=p -c user.email=p@example.invalid commit -qm probe && git tag probe
git checkout -q -B ak/fix-api main && git config probe.made yes
git init -q notes && git clone -q . clone
rm -r out draft.txt && echo output > out && echo output > made.log
test ! -e lib/.git || git -C lib checkout -q .
mkdir -p lib && echo output > lib/a.txt
"""


def everything(root):
    """Every path below `root`, Git's own included: its kind, mode, time and what it holds."""
    found = {}
    for folder, folders, files in os.walk(root):
        for name in folders + files:
            path, stat = Path(folder, name), Path(folder, name).lstat()
            found[path] = (stat.st_mode, stat.st_mtime_ns,
                           os.readlink(path) if path.is_symlink() else
                           path.read_bytes() if path.is_file() else sorted(os.listdir(path)))
    return found


class ProofsLeaveTheCheckout(unittest.TestCase):
    commit = regression.RegressionFailsBefore.commit
    loop = regression.RegressionFailsBefore.loop

    def setUp(self):
        regression.RegressionFailsBefore.setUp(self)
        lib = self.root / "lib"
        run.git(self.root, "init", "-qb", "main", str(lib))
        (lib / "a.txt").write_text("a\n")
        run.git(lib, "add", ".")
        run.git(lib, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "lib")
        run.git(self.wt, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(lib))
        (self.wt / ".gitignore").write_text("*.log\nbroken.py\n")
        (self.wt / "broken.py").unlink()        # base tracks the name of a local file ignored here
        (self.wt / "tests/check.py").write_text("assert open('keep.txt').read() == 'branch\\n'\n")
        (self.wt / "keep.txt").write_text("branch\n")
        self.commit("Work")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        # A run works in a linked worktree, whose Git storage lies elsewhere.
        self.main, self.wt = self.wt, self.root / "linked"
        run.git(self.main, "checkout", "-q", "main")
        run.git(self.main, "worktree", "add", "-q", str(self.wt), "ak/fix-api")
        run.git(self.wt, "-c", "protocol.file.allow=always", "submodule", "--quiet", "update", "--init")
        run.git(self.wt, "tag", "ak/fix-api", self.base)
        for name in ("notes/kept.txt", "out/a.txt", "draft.txt", "old.log", "broken.py", "lib/a.txt"):
            (self.wt / name).parent.mkdir(exist_ok=True)
            (self.wt / name).write_text("draft\n")
        self.before = everything(self.main), everything(self.wt)

    def assert_untouched(self):
        self.assertEqual((everything(self.main), everything(self.wt)), self.before)
        self.assertNotIn("probe_checkout", record.read_state(self.directory))

    def test_whatever_a_proof_does_goes_with_its_copy(self):
        log = self.directory / "proof.log"
        for revision, tests_from in ((self.head, None), (self.base, self.head)):
            with self.subTest(revision=revision):
                proof = prompts.proof_on(self.loop(), WRECK + "exit 7", log, revision, tests_from)
                self.assertEqual((proof["returncode"], proof["killed"]), (7, False), proof)
                self.assert_untouched()
        lp = self.loop()
        lp.wt = self.main       # a repository whose Git storage lies inside it, as in a private clone
        self.assertEqual(prompts.proof_on(lp, "git clone -q . clone", log, "main")["returncode"], 0)
        self.assert_untouched()

    def test_whatever_a_target_probe_does_goes_with_its_copy(self):
        (self.wt / "keep.txt").write_text("local edit\n")
        (self.wt / "staged.txt").write_text("staged\n")
        run.git(self.wt, "add", "staged.txt")
        self.before = everything(self.main), everything(self.wt)
        (self.directory / "wreck.sh").write_text(
            "grep -qx base keep.txt && test ! -e staged.txt\n" + WRECK + "exit 7")
        cmd, lp = f"bash '{self.directory}/wreck.sh'", self.loop()
        lp.state["review"] = {"verdict": "PASS", "done_when": True, "head_sha": self.head}
        with patch.object(handback, "start_followups", return_value=None):
            self.assertEqual(roundloop.target_fails(lp, "main", f"$ {cmd}\n[exit 7]\n"), f"`{cmd}`")
        self.assert_untouched()

    def test_a_proof_sees_the_commit_and_the_tests_laid_over_never_a_draft(self):
        (self.wt / "tests/check.py").write_text("raise SystemExit(9)\n")
        run.git(self.wt, "update-index", "--assume-unchanged", "tests/check.py")
        (self.wt / "keep.txt").write_text("hidden draft\n")
        (self.wt / "tests/removed.py").unlink()
        run.git(self.wt, "update-index", "--skip-worktree", "keep.txt", "tests/removed.py")
        run.git(self.wt / "lib", "update-index", "--skip-worktree", "a.txt")
        self.before = everything(self.main), everything(self.wt)
        for revision, tests_from, code in ((self.head, None, 0), (self.base, self.head, 1), (self.base, None, 0)):
            with self.subTest(revision=revision, tests_from=tests_from):
                proof = prompts.proof_on(
                    self.loop(),
                    "python3 tests/check.py && test -f tests/removed.py -a -f draft.txt"
                    " && (! git rev-parse -q --verify HEAD:lib >/dev/null || grep -qx a lib/a.txt)",
                    self.directory / "proof.log", revision, tests_from)
                self.assertEqual(proof["returncode"], code, proof)
                self.assert_untouched()
        # A linked worktree whose submodule was never initialised still runs proofs cleanly.
        uninit = self.root / "uninit"
        run.git(self.main, "worktree", "add", "-q", "--detach", str(uninit), self.head)
        lp = self.loop()
        lp.wt = uninit
        self.assertEqual(prompts.proof_on(lp, "grep -qx branch keep.txt",
                                          self.directory / "u.log", self.head)["returncode"], 0)
        # A test submodule moved on the branch is checked out at head's commit when laid over base.
        vec = self.root / "vec"
        run.git(self.root, "init", "-qb", "main", str(vec))
        (vec / "v.txt").write_text("old\n")
        run.git(vec, "add", ".")
        run.git(vec, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "old")
        run.git(self.main, "checkout", "-q", "-B", "vec-branch", self.base)
        run.git(self.main, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add",
                "--name", "vec", str(vec), "tests/vec")
        run.git(self.main, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "v1")
        vbase = run.git(self.main, "rev-parse", "HEAD")
        (self.main / "tests/vec/v.txt").write_text("new\n")
        run.git(self.main / "tests/vec", "-c", "user.name=f", "-c", "user.email=f@example.invalid",
                "commit", "-qam", "v2")
        run.git(self.main, "add", "tests/vec")
        run.git(self.main, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qm", "v2")
        vhead = run.git(self.main, "rev-parse", "HEAD")
        # So it is, and one never initialised left alone, whatever the user's submodule.recurse says.
        run.git(uninit, "checkout", "-q", "--detach", vhead)
        run.git(self.main, "config", "submodule.recurse", "true")
        lp = self.loop()
        lp.state["base_sha"] = vbase
        for lp.wt, check in ((self.main, "grep -qx new tests/vec/v.txt"), (uninit, "grep -qx base keep.txt")):
            self.assertEqual(prompts.proof_on(lp, check, self.directory / "v.log", vbase, vhead)["returncode"], 0)
        run.git(self.main, "config", "--unset", "submodule.recurse")
        run.git(self.main, "checkout", "-q", "main")
        run.git(self.main, "branch", "-qD", "vec-branch")
        run.git(self.main, "worktree", "remove", "--force", str(uninit))
        self.before = everything(self.main), everything(self.wt)
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="ak-proof-") as tmp:
            lp = self.loop()
            lp.run_dir = Path(tmp)
            self.assertEqual(prompts.proof_on(lp, "python3 tests/check.py", lp.run_dir / "p.log",
                                              self.base, self.head)["returncode"], 1)
        bindir, secret = self.root / "bare-bin", self.root / ".ssh/id_fixture"
        bindir.mkdir()
        secret.parent.mkdir(exist_ok=True)
        secret.write_text("fixture-secret\n")
        for prog in ("bash", "bwrap", "ln"):
            (bindir / prog).symlink_to(shutil.which(prog))
        cmd = (f'for d in {shlex.quote(str(self.directory))}/tmp*; do '
               f'test -f "$d/first.sh" && ln -s {shlex.quote(str(secret))} "$d/first" && exit 0; done; exit 9')
        self.assertEqual(prompts.proof_on(self.loop(), cmd, self.directory / "proof.log", self.head,
                                          env={"PATH": str(bindir)})["returncode"], 0)
        self.assert_untouched()

    def test_a_path_above_the_cited_file_is_not_laid_over_either(self):
        lib, tool = self.wt / "lib", self.wt / "tool"
        tool.write_text("true\n")
        self.commit("One file")
        base = run.git(self.wt, "rev-parse", "HEAD")
        tool.unlink()
        tool.mkdir()
        (tool / "cli").write_text("exit 7\n")
        run.git(lib, "-c", "user.name=f", "-c", "user.email=f@example.invalid", "commit", "-qam", "lib")
        self.commit("A folder in its place, and the submodule moved")
        lp = self.loop(["bash -n tool/cli", "test -s lib/a.txt"])
        lp.state["base_sha"] = base
        for cited, check in (("tool/cli", "bash tool"), ("lib/a.txt", "grep -qx a lib/a.txt")):
            for about, passes in ((cited, True), ("keep.txt", False)):
                with self.subTest(cited=cited, about=about):
                    proof = prompts.proof_on(lp, check, self.directory / "proof.log", base,
                                             run.git(self.wt, "rev-parse", "HEAD"), cited=about)
                    self.assertEqual(proof["returncode"] == 0, passes, proof)

    def test_a_commit_or_copy_that_cannot_be_made_answers_nothing(self):
        bindir, env = self.root / "no-overlay", dict(os.environ)
        bindir.mkdir()
        (bindir / "bwrap").write_text("#!/bin/sh\necho no overlay >&2; exit 1\n")
        (bindir / "bwrap").chmod(0o755)
        for rev, extra in (("1" * 40, None), (self.head, {"PATH": f"{bindir}:{env['PATH']}"})):
            with self.assertRaisesRegex(config.Error, "could not prepare a copy"):
                prompts.proof_on(self.loop(), "touch ran", self.directory / "proof.log", rev, env=extra)
        # A failed checkout is never masked by laying tests over it afterwards.
        (self.wt / run.git(self.wt, "rev-parse", "--git-path", "info/attributes")).write_text("keep.txt filter=big\n")
        for k, v in (("smudge", "grep -v '^base$'"), ("clean", "cat"), ("required", "true")):
            run.git(self.wt, "config", f"filter.big.{k}", v)
        self.before = everything(self.main), everything(self.wt)
        with self.assertRaisesRegex(config.Error, "smudge filter big failed"):
            prompts.proof_on(self.loop(), "touch ran", self.directory / "proof.log", self.base, self.head)
        self.assert_untouched()
        for exc, pat, kw in (
                (ValueError, "not thrown", dict(out_dir=self.directory, cwd=self.wt, offline=True,
                                                home_overlay=True, worktree_view=True, thrown=True)),
                (ValueError, "thrown requires cwd", dict(thrown=True)),
                (config.Error, "writable inside", dict(out_dir=self.directory, cwd=self.wt,
                                                       places=(self.wt / "out",), thrown=True))):
            with self.assertRaisesRegex(exc, pat), box.command(["true"], env, **kw):
                pass
        real_read, fake_mount = Path.read_text, f"1 1 0:1 / {self.wt / 'out'} rw - tmpfs tmpfs rw\n"
        with patch.object(Path, "read_text", lambda p, *a, **kw: fake_mount
                          if str(p) == "/proc/self/mountinfo" else real_read(p, *a, **kw)), \
                self.assertRaisesRegex(config.Error, "mounted inside it"), \
                box.command(["true"], env, self.directory, cwd=self.wt, thrown=True):
            pass
        lp = self.loop()
        lp.state["target_sha"] = "1" * 40
        self.assertEqual(roundloop.target_fails(lp, "main", "$ false\n[exit 1]\n"), "")
        self.assertIn("no probe, the fixer runs", "\n".join(self.logs))
        self.assert_untouched()

    def test_a_killed_proof_leaves_the_checkout_as_it_was(self):
        lp, log = self.loop(), self.directory / "proof.log"
        if not (child := os.fork()):
            try:
                os.setsid()
                prompts.proof_on(lp, WRECK + "echo wrecked; sleep 60", log, self.base, self.head)
            finally:
                os._exit(1)
        deadline = time.monotonic() + 30
        try:
            while "\nwrecked\n" not in (log.read_text() if log.exists() else ""):
                self.assertEqual(os.waitpid(child, os.WNOHANG), (0, 0))
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
        finally:
            os.killpg(child, signal.SIGKILL)
        os.waitpid(child, 0)
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Only a completed Bash command supplies a plan verdict."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_plan_lines import PlanCheckout
from agentkit import box, config, plan


def executable(path, script):
    path.write_text(script)
    path.chmod(0o755)


class PlanCheckLaunch(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.tree = Path(home.name) / "main"
        self.tree.mkdir()

    def test_only_bash_gives_a_verdict(self):
        self.assertFalse(plan.fails(self.tree, "echo noisy; echo error >&2; true", {}))
        self.assertTrue(plan.fails(self.tree, "false", {}))
        self.assertTrue(plan.fails(self.tree, "exit 127", {}))
        self.assertTrue(plan.fails(self.tree, "exit 143", {}))
        with self.assertRaises(config.Error):
            plan.fails(self.tree, 'kill -TERM "$$"; false', {})
        self.assertFalse(plan.fails(self.tree, "set -o pipefail; yes | head; test $? = 141", {}))

    def test_missing_or_invalid_bash_never_runs_as_sh(self):
        env = {"PATH": str(self.tree)}
        with self.assertRaises(config.Error):
            plan.fails(self.tree, "false", env)
        executable(self.tree / "bash", "echo ran > ran\nexit 1\n")
        with self.assertRaises(config.Error):
            plan.fails(self.tree, "false", env)
        self.assertFalse((self.tree / "ran").exists())

    def test_helper_dying_after_bash_started(self):
        # Never signal the test runner if Bash was started directly.
        check = f"echo started > ran; (( PPID > 1 && PPID != {os.getpid()} )) && kill -KILL $PPID"
        with self.assertRaises(config.Error):
            plan.fails(self.tree, check, {})
        self.assertTrue((self.tree / "ran").exists())

    def test_launcher_must_succeed_with_exactly_one_verdict(self):
        real = shlex.quote(box._ours("bwrap"))
        launcher = self.tree / "bwrap"
        for script in ("exit 0", "exit 1", "printf '?'", f'{real} "$@"; printf x',
                       f'{real} "$@"; exit 1'):
            with self.subTest(script=script), patch.object(box, "_ours", return_value=str(launcher)):
                executable(launcher, "#!/bin/sh\n" + script + "\n")
                with self.assertRaises(config.Error):
                    plan.fails(self.tree, "false", {})

    def test_another_waiter_collected_the_launcher_exit(self):
        popen = subprocess.Popen

        def reaped(*args, **kw):
            proc = popen(*args, **kw)
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(proc.pid, 0)[1]), 1)
            return proc

        launcher = self.tree / "bwrap"
        real = shlex.quote(box._ours("bwrap"))
        executable(launcher, f'#!/bin/sh\n{real} "$@"\nexit 1\n')
        with (patch.object(box, "_ours", return_value=str(launcher)),
              patch.object(subprocess, "Popen", reaped), self.assertRaises(config.Error)):
            plan.fails(self.tree, "true", {})

    def test_setup_errors(self):
        with self.assertRaises(config.Error):
            plan.fails(self.tree / "missing", "true", {})
        for env in ({"": "value"}, {"a=b": "c"}, {"a": "x\0b=c"}, {"a\0b": "c"}, {"a": None}):
            with self.subTest(env=env), self.assertRaises(config.Error):
                plan.fails(self.tree, "true", env)
        with patch.object(box, "_ours", return_value=None), self.assertRaises(config.Error):
            plan.fails(self.tree, "true", {})
        with patch.object(sys, "executable", "/missing/python"), self.assertRaises(config.Error):
            plan.fails(self.tree, "true", {})
        with patch.object(os, "memfd_create", side_effect=OSError), self.assertRaises(config.Error):
            plan.fails(self.tree, "true", {})

    def test_bash_gets_the_original_bytes_and_logical_directory(self):
        tree = self.tree.with_name(os.fsdecode(b"checkout \xff"))
        tree.symlink_to(self.tree)
        tools = tree.parent / "node_modules" / ".bin"
        tools.mkdir(parents=True)
        executable(tools / "acme", "#!/bin/sh\nexit 0\n")
        executable(self.tree / "bwrap", "#!/bin/sh\nexit 1\n")
        value = os.fsdecode(b"\xfe=a\nb")
        env = {"PWD": str(tree), "PATH": f"{tree}:{os.defpath}", "VALUE": value, "EMPTY": ""}
        check = f'''[[ ! -v LC_CTYPE && -v EMPTY && $VALUE = {shlex.quote(value)}
                    && $PWD = {shlex.quote(str(tree))} && -f marker ]] && acme'''
        (self.tree / "marker").touch()
        self.assertFalse(plan.fails(tree, check, env))


class PendingPlan(PlanCheckout):
    def test_launcher_exit_one_proves_nothing(self):
        line = plan.add("fix-api", "the feature exists", "test -f feature.txt")
        self.land_the_work()
        launcher = self.root / "bwrap"
        executable(launcher, "#!/bin/sh\nexit 1\n")
        with patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}"):
            with self.assertRaises(config.Error):
                plan.add("fix-api", "another feature", "false")
            with self.assertRaises(config.Error):
                plan.recheck("fix-api", 1, "false")
            plan.verify_delivered("fix-api")
            self.assertEqual(self.plan_lines(), [line])
            self.assertEqual(plan._owed("fix-api"), 1)
        self.assertEqual(plan.verify("fix-api"), [])
        self.assertEqual(plan._owed("fix-api"), 0)


if __name__ == "__main__":
    unittest.main()

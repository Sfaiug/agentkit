"""A red target's repair is told which merge broke it: the one since which the target is red, not
one whose red was mended; whatever the owner's git settings print; and after a pass cut off while
it looked, by the next pass.

Offline: a local Git history, with each check run on the commit checked out.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import behind, config, history, land

SUITE = "test ! -e broken"


class TheRepairIsToldWhichMergeBrokeIt(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.runs, self.repo = root / "runs", root / "repo"
        self.member = self.runs / "acme-member"
        self.member.mkdir(parents=True)
        self.repo.mkdir()
        for patched in (
                patch.dict(os.environ, {"HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"}),
                patch.multiple(config, RUNS=self.runs, WT=root / "worktrees"),
                patch.object(history, "blame_merge", return_value="acme-merge"),
                patch.object(land, "_check", side_effect=self.check)):
            patched.start()
            self.addCleanup(patched.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "acme")
        self.git("config", "user.email", "acme@example.invalid")
        self.commit("green")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, message, *options):
        self.git("add", "--all")
        self.git("commit", "-q", "--allow-empty", "-m", message, *options)
        return self.git("rev-parse", "HEAD")

    def check(self, _directory, _state, scratch, *_args, exits, **_kw):
        red = subprocess.run(SUITE, shell=True, cwd=scratch).returncode
        exits.append([1, 1] if red else [0])
        return not red, "", {"tests": ["test_tax.sh"]} if red else {}

    def red_tip(self, tip, turn="line.lock", state=None):
        """The task of the repair the red `tip` starts."""
        with patch.object(land, "_start_repair", return_value="acme-repair") as launch:
            land._red_tip(self.runs / turn, self.member, state or {}, self.repo, tip, "origin/main",
                          "acme-tree", SUITE, "1/2", "FAIL", ["test_tax.sh"], lambda _: None)
        return launch.call_args.args[2]["text"]

    def test_a_merge_whose_red_was_mended_since_is_not_named(self):
        (self.repo / "broken").touch()
        self.commit("the earlier red")
        self.commit("unrelated")
        (self.repo / "broken").unlink()
        self.commit("its mend")
        (self.repo / "broken").touch()
        culprit = self.commit("the red that stands")
        self.assertIn(f"first fail at commit {culprit}, merged by run acme-merge",
                      self.red_tip(self.commit("unrelated too")))

    def test_signatures_shown_by_the_owners_settings_are_no_commits(self):
        key = self.runs / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        for name, value in (("gpg.format", "ssh"), ("user.signingKey", str(key)),
                            ("log.showSignature", "true")):
            self.git("config", name, value)
        (self.repo / "broken").touch()
        tip = self.commit("red", "-S")
        self.assertIn(f"first fail at commit {tip}", self.red_tip(tip))

    def test_a_pass_cut_off_while_it_looks_leaves_the_search_to_the_next(self):
        (self.repo / "broken").touch()
        tip = self.commit("red")
        for merged in (False, True):       # a member waiting in line, or a merge owed its suite
            with self.subTest(merged=merged):
                turn = self.runs / f"merged-{merged}.lock"
                state = {"run_id": self.member.name, "repo": str(self.repo), "base": "origin/main",
                         "state": "pass" if merged else "waiting",
                         "waiting_on": {"line": turn.name, "joined": 1}}
                (self.member / "run.json").write_text(json.dumps(state))
                if merged:
                    behind.owe(turn, tip, self.member.name)
                with (patch.object(land, "_check", side_effect=SystemExit),
                      self.assertRaises(SystemExit)):
                    self.red_tip(tip, turn.name, state)
                with (patch.object(land, "line",
                                   return_value=[] if merged else [(self.member, state)]),
                      patch.object(land, "_fetch_target",
                                   return_value=(self.repo, "origin/main", tip, "acme-tree")),
                      patch.object(land, "_start_repair", return_value="acme-repair") as launch):
                    land.check_line(turn)
                launch.assert_called_once()
                self.assertIn(f"first fail at commit {tip}, merged by run acme-merge",
                              launch.call_args.args[2]["text"])


if __name__ == "__main__":
    unittest.main()

"""A stopped run whose worktree is gone keeps its full report, and its way on is the relaunch (offline)."""

import os, subprocess, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.relaunch import relaunched
from test_capacity_resume_owner import GOOD_ROUND, CapacityResumeOwner
from agentkit import config, gitcall, handback, host, record

EARLIER = "# FAILED \u2014 Fix acme\n\n## Seat notice\n\nEarlier, cut"   # a notice its writer never finished


class CapacityRetryLine(CapacityResumeOwner):
    def said(self, text):
        """The words the report's relaunch line hands `ak`, as Bash runs it with an inert `ak` first on PATH."""
        fake = config.HOME / "fake-bin" / "ak"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\"\n")
        fake.chmod(0o755)
        line = text.partition("\nrelaunch: ")[2].partition("\n")[0]
        return subprocess.run(["bash", "-c", line], env={"PATH": f"{fake.parent}{os.pathsep}{os.environ.get('PATH', os.defpath)}"},
                              capture_output=True, check=True).stdout.split(b"\0")[:-1]

    def test_a_queued_retry_whose_worktree_is_gone_keeps_its_report_and_relaunch(self):
        repo = dict(scratch=False, repo=str(config.WORK / "acme"), base="main", base_sha="0" * 40)
        for case, extra, flags, delivery in (
                ("scratch", {}, [], "workspace: "),
                ("local", {**repo, "branch": "ak/local"}, [b"--no-merge"], "branch: ak/local\npr: (none)\nmerged: no"),
                ("merging", {**repo, "branch": "ak/merging", "no_merge": False}, [], "branch: ak/merging\npr: (none)\nmerged: no")):
            for task in (True, False):
                with self.subTest(case=case, task_readable=task):
                    name = f"caf\u00e9-{case}-{task}".lower()
                    target = self.receipt(name, worktree=str(config.WORK / "gone"), round_summaries=[GOOD_ROUND], findings="Acme drops a row", **extra)
                    task or (target / "task.md").write_bytes(b"\xff\xfe")
                    (target / "result.md").write_text(EARLIER)
                    (target / "log.txt").unlink(), (target / "log.txt").mkdir()   # a log that takes nothing
                    full = ("## Round 1 (PASS, done-when passed)\n\nAdded Acme\n", "## Reviewer findings\n\nAcme drops a row\n", delivery)
                    after, text = self.run_failed([name], target, f"agentkit-run-{name}.scope", config.Error, "worktree .* is gone|decode|utf-8",
                                                  "\nrelaunch: ", "\n## Seat notice\n\nEarlier, cut", *(full if task else ("the full result could not be written",)))
                    self.assertIn(f"\n{after['error']}\n", text)
                    self.assertEqual(self.said(text), [b"run", *flags, os.fsencode(target / "task.md")], text)
                    handback.save_result(target, notices=("Later.",))   # a later notice lands after them all
                    text = (target / "result.md").read_text()
                    self.assertEqual((text.endswith("Earlier, cut\n## Seat notice\n\nLater.\n"), relaunched(text)),
                                     (True, b"" if flags else os.fsencode(target / "task.md")), text)

    def test_a_report_goes_on_from_one_look_at_its_worktree(self):
        """A run whose reviewer gave no verdict twice resumes in its worktree while that stands, or may yet once it can be
        looked at again.  One report looks once, as it goes out: gone then, however it moved while its workspace was read
        or after that look, it ends with the relaunch and its opening names no resume.  A hand-back after it went leaves
        no command in it, its line cut short or not: a report names its resume in the opening alone."""
        hidden, read, scan, opening = config.WORK / "hidden", "read the result", (gitcall, "links"), (handback, "result_opening")
        (hidden / "saved").mkdir(parents=True)
        for case, worktree, (*where, change), moves in (
                ("live", True, (*scan, None), ("resume", "resume")), ("unreadable", hidden / "saved", (*scan, None), ("resume", "resume")),
                ("gone", config.WORK / "gone", (*scan, None), (read, read)), ("went", True, (*scan, None), ("resume", read)),
                ("removed", True, (*scan, Path.rmdir), (read, read)), ("restored", config.WORK / "restored", (*scan, Path.mkdir), ("resume", "resume")),
                ("removed-after", True, (*opening, Path.rmdir), ("resume",)), ("restored-after", config.WORK / "back", (*opening, Path.mkdir), (read,))):
            with self.subTest(case=case):
                target = self.receipt(f"no-verdict-{case}", worktree=worktree, round_summaries=[GOOD_ROUND], state="exhausted",
                                      review_pending={"round": 1}, error="the reviewer gave no verdict twice. " + "It said no more. " * 30)
                state, real = record.read_state(target), getattr(*where)
                hidden.chmod(0 if case == "unreadable" else 0o700)
                try:
                    with patch.object(*where, side_effect=lambda *a, **kw: (change and change(Path(state["worktree"])), real(*a, **kw))[1]):
                        handback.record_result(target, state)
                    for n, move in enumerate(moves):   # as reported, then as a hand-back writes its opening again
                        n and (case == "went" and Path(state["worktree"]).rmdir(), handback.handback_line(state, target))
                        text = (target / "result.md").read_text()
                        self.assertEqual(("\nAdded Acme\n" in text, text.partition("\nNext: ")[2].partition("\n")[0]),
                                         (True, f"{handback.RESULT_NAMES}, `ak run resume {target.name}`" if move == "resume" else move), text)
                finally:
                    hidden.chmod(0o700)
                self.assertEqual(self.said(text), [b"run", os.fsencode(target / "task.md")]) if moves[0] == read else \
                    self.assertEqual(text.count("ak run resume"), moves[-1] == "resume", text)

    def test_a_delivered_run_whose_worktree_is_gone_has_no_relaunch(self):
        target = self.receipt("merged", state="pass", verdict="PASS", merged=True, worktree=str(config.WORK / "gone"), round_summaries=[GOOD_ROUND])
        handback.write_result(target, record.read_state(target), ["test -f done"])
        text = (target / "result.md").read_text()
        self.assertEqual(("\nAdded Acme\n" in text, "\nrelaunch: " in text), (True, False), text)


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the owner's run from their own file."""
    return unittest.TestSuite(CapacityRetryLine(n) for n in loader.getTestCaseNames(CapacityRetryLine) if n in vars(CapacityRetryLine))


if __name__ == "__main__":
    unittest.main(verbosity=2)

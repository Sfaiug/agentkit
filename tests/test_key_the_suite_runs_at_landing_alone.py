"""A `# once` check and a repository's declared suite run once, at landing, never in a round.

Rounds are where work is built and reviewed, and they run only the task's own checks.  A
done-when line ending `# once`, and the `tests:` suite a repository declares in its AGENTS.md
front matter, are the heavy checks: each runs once, at landing, on the reviewed work about to
merge, before it merges.  A task line that is the declared suite itself is that suite and runs
once with it; one the task names nowhere is tests/test_key_merge_delivery.py's.

Owner, 10 Nov 2026: no round runs a suite, on any project, and no project can opt in.  The
`tests:` suite runs once, whole, at landing, and a red found there goes to the run's fixer.
Owner, 16 Nov 2026, amending it: a round runs the `tests:` line too, handed just the tests its
change edits that the project's time record times (tests/test_key_a_round_runs_its_changes_tests.py),
never the whole suite.  This suite reports no time to ak, so its rounds run none of it.
`AK_CHANGED` is a name ak neither sets nor reads: a suite naming it runs with it unset.

Each check here, each review and asking GitHub to merge says so on the test's socket, the one
place a check reaches from whatever clone it runs in, so what it holds is the order things
happened in.  The work takes two rounds: the first review finds `retry.txt` says broken, and the
fixer's round mends it.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, against the bare origin of gitrig.py and the GitHub of fakegh.py, with
scripted harnesses from fakeadapter.py.

Owner, 11 Nov 2026: so the write-up's two rows that ran a suite in a round are not built: the
whole suite in every review round (row 39), and a tree cache kept a week and keyed by
environment, to carry a round's suite result to the landing (row 37).
"""

import json
import os
import shlex
import socket
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

CHECK = "test -f retry.txt"
# Round 1's work, which its review fails; the fixer's `work` then writes "hello".
BROKEN = {"write": {"retry.txt": "broken\n"}, "commit": "add retry.txt", "final": "wrote it",
          "hand_in": [["done"]]}
REVIEW = {"sh": "python3 note.py review", "final": "Handed in.", "hand_in": [["done"]]}
FINDING = {**REVIEW, "hand_in": [
    ["finding", "retry.txt:1", "it says broken", "the file says broken", "--run",
     "! grep -q broken retry.txt"], ["done"]]}
NOTE = """import socket, sys
socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto(sys.argv[1].encode(), {!r})
"""


def noting(word):
    """A check saying `<word> <what retry.txt holds>` on the test's socket."""
    return f'python3 note.py "{word} $(cat retry.txt)"'


SUITE = noting("suite ${AK_CHANGED-(unset)}")


class OnceAtLanding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        said = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        cls.addClassCleanup(said.close)
        said.bind(address := f"\0ak-landing-alone-{os.getpid()}")
        cls.rig = Rig(cls.home, "widgets", files={
            "AGENTS.md": f"---\nhealth: none\ntests: {SUITE}\n---\n# widgets\n",
            "note.py": NOTE.format(address)})
        GitHub(cls.home).grant(cls.rig.slug, "WRITE")
        github = cls.home.root / "github"
        (cls.home.bin / "gh").rename(github)
        cls.home.fake("gh", f'#!/bin/sh\ncase " $* " in *" pr merge "*)\n'
                            f'  python3 {shlex.quote(str(cls.rig.path))}/note.py merge ;;\nesac\n'
                            f'exec {shlex.quote(str(github))} "$@"\n')
        akconfig.write(cls.home, ["opus", "astra"])
        fakeadapter.install(cls.home, claude=[BROKEN, "work"], codex=[FINDING, REVIEW])
        task = taskfile.write(cls.home, cls.rig.path,
                              done_when=(CHECK, noting("once") + "  # once", SUITE))
        cls.done = cls.home.ak("run", str(task), timeout=300)
        cls.run_dir = taskfile.only_run(cls.home)
        cls.state = json.loads((cls.run_dir / "run.json").read_text())
        said.setblocking(False)
        cls.notes = []
        while True:
            try:
                cls.notes.append(said.recv(4096).decode())
            except BlockingIOError:
                break

    def test_the_work_passes_its_last_review_and_merges(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        self.assertEqual([summary["verdict"] for summary in self.state["round_summaries"]],
                         ["FAIL", "PASS"])
        self.assertEqual((self.state["state"], self.state["merged"]), ("pass", True))

    def test_each_round_runs_only_the_task_s_own_check(self):
        for n in (1, 2):
            with self.subTest(round=n):
                log = (self.run_dir / f"round-{n}" / "donewhen.log").read_text()
                self.assertEqual([line for line in log.splitlines() if line.startswith("$ ")],
                                 [f"$ {CHECK}"])

    def test_the_once_line_and_the_suite_run_once_each_on_the_reviewed_work_before_the_merge(self):
        self.assertEqual(self.notes, ["review", "review", "once hello", "suite (unset) hello", "merge"])
        landing = self.state["final_check"]
        self.assertEqual((landing["outcome"], landing["where"], landing["sha"]),
                         ("passed", "landing", self.state["review"]["head_sha"]))


if __name__ == "__main__":
    unittest.main()

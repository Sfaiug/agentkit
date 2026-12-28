"""A part of the declared `tests:` command is a focused check, never the whole suite.

Only the declared `tests:` line itself (edge whitespace aside) is refused by `ak plan add` as
the whole suite and moved to landing; a prefix before `|`, `2>&1`, `&&`, `||` or `;` is accepted
by `ak plan add` and runs in every round of a run that lands. So is a command in other words
that may run the same tests (`gitcall.is_suite`).
"""

import json
import os
from pathlib import Path
import shlex
import socket
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

CASES = (
    ("pipe",
     "git ls-files --error-unmatch tests/test_api.py | xargs python3",
     "git ls-files --error-unmatch tests/test_api.py",
     {}),
    ("redirect",
     "sh check.sh 2>&1 --all",
     "sh check.sh",
     {"check.sh": "exit 1\n"}),
    ("compound",
     "cd server && npm test",
     "cd server",
     {}),
    ("tee",
     "scripts/test.sh 2>&1 | tee LOG",
     "scripts/test.sh",
     {}),
    ("other words",
     "npm run ci",
     "npm test",
     {}),
)


class PartOfSuiteIsACheckInPlan(unittest.TestCase):
    def test_plan_add_accepts_a_part_of_the_suite_and_refuses_the_declared_line(self):
        for label, suite, focused, extra in CASES:
            with self.subTest(case=label):
                with Home(outside_tmp=True) as home:
                    rig = Rig(home, "acme", files={
                        "AGENTS.md": f"---\ntests: {suite}\nhealth: none\nusers: none\n---\n",
                        **extra,
                    })
                    Seat(home, "fix-api", cwd=rig.path,
                         record={"repo": str(rig.path)}, alive=False)
                    plan = home.path / ".agentkit/state/plan-fix-api.md"
                    env = {"AGENTKIT_SESSION": "fix-api"}

                    for whole in (suite, f"  {suite}  "):
                        refused = home.ak("plan", "add", "the whole suite",
                                          "--check", whole, env=env)
                        self.assertEqual(refused.code, 2, refused.out + refused.err)
                        for words in ("acme", "whole-suite", "tests:", "focused check"):
                            self.assertIn(words, refused.err)
                        self.assertFalse(plan.exists())

                    accepted = home.ak("plan", "add", "the focused check passes",
                                       "--check", focused, env=env)
                    self.assertEqual(accepted.code, 0, accepted.out + accepted.err)
                    self.assertIn(f"check: `{focused}`", plan.read_text())


class PartOfSuiteRunsInEveryRound(unittest.TestCase):
    def test_a_landing_run_runs_the_focused_check_in_its_round_and_the_suite_at_landing(self):
        suite = "sh check.sh 2>&1 --all"
        focused = "sh check.sh"
        with Home() as home, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as said:
            address = f"\0ak-part-of-suite-{os.getpid()}"
            said.bind(address)
            check_script = (
                "python3 -c "
                + shlex.quote(
                    "import socket, sys; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)"
                    f".sendto(('check:' + ' '.join(sys.argv[1:])).encode(), {address!r})"
                )
                + ' "$@"\ntest -f ready.txt\n'
            )
            rig = Rig(home, "acme", files={
                "AGENTS.md": f"---\ntests: {suite}\nhealth: none\nusers: real\n---\nSuite-Passed-Tree\n",
                "check.sh": check_script,
            })
            GitHub(home).grant(rig.slug, "WRITE")
            akconfig.write(home, ["opus", "astra"])
            review = ("import socket; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)"
                      f".sendto(b'review', {address!r})")
            fakeadapter.install(
                home,
                claude={**fakeadapter.WORK, "write": {"ready.txt": "ok\n"}},
                codex={"sh": f"python3 -c {shlex.quote(review)}", "final": "Handed in.",
                       "hand_in": [["done"]]},
            )
            task = taskfile.write(home, rig.path, "Add ready check", done_when=(focused,))
            done = home.ak("run", str(task), timeout=300)
            self.assertEqual(done.code, 0, done.out + done.err)
            run_dir = taskfile.only_run(home)
            state = json.loads((run_dir / "run.json").read_text())
            self.assertEqual((state["state"], state["merged"]), ("pass", True))

            said.setblocking(False)
            notes = []
            while True:
                try:
                    notes.append(said.recv(4096).decode())
                except BlockingIOError:
                    break
            review = notes.index("review")
            self.assertIn("check:", notes[:review], notes)
            self.assertEqual([note for note in notes if note == "check:--all"],
                             ["check:--all"], notes)
            self.assertGreater(notes.index("check:--all"), review, notes)


if __name__ == "__main__":
    unittest.main()

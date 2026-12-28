"""Spaces inside quotes name a different command for both the suite check and the plan link.

Comparing checks exact (whitespace at the two ends aside) tells `sh 'full suite.sh'` from a
declared `tests: sh 'full  suite.sh'` in both `ak plan add` and a landing run, and keeps a task
checking `test -e 'api  result.txt'` from linking to an open plan line for
`test -e 'api result.txt'`.  Black-box: runs `AK_BIN` from outside through tests/fixtures/akbin.py.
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

SUITE = "sh 'full  suite.sh'"
FOCUSED = "sh 'full suite.sh'"
PLANNED = "test -e 'api result.txt'"
OTHER = "test -e 'api  result.txt'"
READINGS = {"free_mb": 64000, "mem_total_mb": 128000, "cpus": 8, "load": 2,
            "slice_cpu_pressure": 0, "slice_memory_pressure": 0}


class SpacesInsideQuotesTellTwoChecksApart(unittest.TestCase):
    def test_plan_add_takes_a_check_differing_only_by_spaces_inside_quotes_and_refuses_the_suite(self):
        with Home(outside_tmp=True) as home:
            rig = Rig(home, "acme", files={
                "AGENTS.md": f"---\ntests: {SUITE}\nhealth: none\nusers: none\n---\n",
                "full  suite.sh": 'touch "$HOME/suite-ran"\nexit 1\n',
                "full suite.sh": "exit 1\n",
            })
            Seat(home, "fix-api", cwd=rig.path, record={"repo": str(rig.path)}, alive=False)
            plan = home.path / ".agentkit/state/plan-fix-api.md"
            env = {"AGENTKIT_SESSION": "fix-api"}

            for whole in (SUITE, f"  {SUITE}  "):
                with self.subTest(check=whole):
                    refused = home.ak("plan", "add", "the whole suite", "--check", whole, env=env)
                    self.assertEqual(refused.code, 2, refused.out + refused.err)
                    for words in ("acme", "whole-suite", "tests:", "focused check"):
                        self.assertIn(words, refused.err)
                    self.assertFalse((home.path / "suite-ran").exists())
                    self.assertFalse(plan.exists())

            accepted = home.ak("plan", "add", "the focused check passes",
                               "--check", FOCUSED, env=env)
            self.assertEqual(accepted.code, 0, accepted.out + accepted.err)
            self.assertIn(f"check: `{FOCUSED}`", plan.read_text())

    def test_a_landing_run_runs_the_check_differing_by_spaces_inside_quotes_in_its_round(self):
        with Home() as home, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as said:
            address = f"\0ak-spaces-in-quotes-{os.getpid()}"
            said.bind(address)

            def script(tag):
                return (
                    "python3 -c "
                    + shlex.quote(
                        "import socket; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)"
                        f".sendto({tag.encode()!r}, {address!r})"
                    )
                    + "\ntest -f ready.txt\n"
                )

            rig = Rig(home, "acme", files={
                "AGENTS.md": f"---\ntests: {SUITE}\nhealth: none\nusers: real\n---\nSuite-Passed-Tree\n",
                "full  suite.sh": script("suite"),
                "full suite.sh": script("focused"),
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
            task = taskfile.write(home, rig.path, "Add ready check", done_when=(FOCUSED,))
            done = home.ak("run", str(task), timeout=300)
            self.assertEqual(done.code, 0, done.out + done.err)
            state = json.loads((taskfile.only_run(home) / "run.json").read_text())
            self.assertEqual((state["state"], state["merged"]), ("pass", True))

            said.setblocking(False)
            notes = []
            while True:
                try:
                    notes.append(said.recv(4096).decode())
                except BlockingIOError:
                    break
            review_at = notes.index("review")
            self.assertIn("focused", notes[:review_at], notes)
            self.assertEqual([note for note in notes if note == "suite"], ["suite"], notes)
            self.assertGreater(notes.index("suite"), review_at, notes)

    def test_a_task_check_differing_only_by_spaces_inside_quotes_is_not_linked_to_the_plan_line(self):
        with Home(outside_tmp=True) as home:
            home.env.pop("AK_NOTIFY_SINK")
            home.env.pop("AK_MAX_RUNS")
            home.env["AK_HOST_READINGS"] = json.dumps(READINGS)
            rig = Rig(home, "acme")
            akconfig.write(home, ["opus", "astra"], settings={"max_load": 1})
            fakeadapter.install(home, claude="work", codex="pass")
            Seat(home, "fix-api", cwd=rig.path, alive=False,
                 record={"repo": str(rig.path), "workers": ["opus", "astra"]})
            env = {"AGENTKIT_SESSION": "fix-api"}

            added = home.ak("plan", "add", "api result is written", "--check", PLANNED,
                            cwd=rig.path, env=env)
            self.assertEqual(added.code, 0, added.out + added.err)

            unplanned = taskfile.write(home, rig.path, "Wrong file", done_when=(OTHER,))
            refused = home.ak("run", str(unplanned), "--no-merge", "--bg", cwd=rig.path, env=env)
            self.assertEqual(refused.code, 2, refused.out + refused.err)
            self.assertIn("ak plan add", refused.err)
            self.assertEqual(taskfile.runs(home), [])

            planned = taskfile.write(home, rig.path, "Right file", done_when=(PLANNED,))
            launched = home.ak("run", str(planned), "--no-merge", "--bg", cwd=rig.path, env=env)
            self.assertEqual(launched.code, 0, launched.out + launched.err)
            state = json.loads((taskfile.only_run(home) / "run.json").read_text())
            self.assertRegex(state["plan_line"], r"^api result is written · written ")


if __name__ == "__main__":
    unittest.main()

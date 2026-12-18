"""With the home's own `work` lacking `tests`, a suite that started here takes no more waiting
pieces while another machine has a place live on it; with none live, pieces still run here.

Black-box (`AK_BIN`, tests/fixtures/akline.py): as test_key_pieces_go_to_whoever_is_free.py
sets the suite up, this host fits two pieces and both turns are held until the suite has asked
the fake ssh, then one, so the suite starts on one turn here in four pieces.  The fake ssh joins
on one VM once a piece starts here and holds its first piece until `release-there` exists (or
drops it), while the test releases the piece here.
"""

import fcntl
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akline import Line

READINGS = json.dumps({"cpus": 64, "free_mb": 630, "mem_total_mb": 1100})
HELD = ('d="$(git rev-parse --git-common-dir)"\n'
        'until [ -e "$d/release-here" ]; do sleep 0.1; done\n'
        'echo "$AK_SHARD" >>"$d/done-here"\n')
# The words after the alias are one `bash -c <mac.sh> mac.sh <verb> ...` line.
SSH = f"""#!{sys.executable}
import os, shlex, sys, time
words = shlex.split(sys.argv[-1])
verb, *args = words[words.index("mac.sh") + 1:]
if verb == "probe":
    open({{probed!r}}, "a").close()
if os.path.exists({{gone!r}}):
    sys.exit(255)
if verb == "probe" and not os.path.exists({{here!r}}):
    sys.exit(251)
elif verb == "probe":
    print("cpus 2\\nload 0\\nroom_mb 65536")
elif verb == "prepare":
    sys.stdin.buffer.read()
elif verb == "run":
    open({{sent!r}}, "a").write(args[6] + "\\n")
    if {{drop}}:
        open({{gone!r}}, "w").close()
        sys.exit(255)
    while not os.path.exists({{release!r}}):
        time.sleep(0.1)
"""


class HomeTestsOffPiecesWaitForOtherMachines(unittest.TestCase):
    def land(self, *, work=("turns",), drop=False, helper_work=None, wait_for_home=False):
        line = Line({**{f"t/{name}.sh": HELD for name in "abcd"},
                     "tools/helper/Containerfile": "FROM docker.io/library/alpine:3.20\n"})
        self.addCleanup(line.close)
        home, storage = line.home, line.rig.path / ".git"
        settings = ({} if helper_work is not None else {"suite_helper": "acme-mac"}) | (
            {} if work is None else {"work": list(work)})
        extra = (f'[machines."acme-mac"]\nwork = {json.dumps(list(helper_work))}\n'
                 if helper_work is not None else "")
        akconfig.write(home, ["opus", "astra"], settings=settings, extra=extra)
        home.env.pop("AK_MAX_RUNS")     # heavy suite turns, which it turns off
        sent, release_there = home.root / "sent", home.root / "release-there"
        probed, runs = home.root / "probed", home.path / ".agentkit" / "runs"
        home.fake("ssh", SSH.format(gone=str(home.root / "gone"), here=str(storage / "suite.log"),
                                    sent=str(sent), drop=drop, release=str(release_there),
                                    probed=str(probed)))
        line.member({"api.txt": "x\n"})

        def until(done, what, lander):
            deadline = time.monotonic() + 300
            while not done():
                self.assertIsNone(lander.poll(), home.log("spawn-1.err").read_text())
                self.assertLess(time.monotonic(), deadline, what)
                time.sleep(0.1)

        with (runs / ".heavy-0.lock").open("a") as turn, (runs / ".heavy-1.lock").open("a") as more:
            for held in (turn, more):
                fcntl.flock(held, fcntl.LOCK_EX)
            lander = home.spawn("run", "--lander", line.line, env={"AK_HOST_READINGS": READINGS})
            if helper_work != ("turns",):    # with no machine taking tests none is asked
                until(probed.exists, "the fake ssh was never asked", lander)
            more.close()
            if helper_work == ("turns",):
                (storage / "release-here").touch()
            else:
                until(lambda: bool(sent.read_text().split() if sent.exists() else []),
                      "the helper was never sent a piece", lander)
                (storage / "release-here").touch()
                if not drop:
                    until(lambda: (storage / "done-here").exists(),
                          "the piece here never finished", lander)
                    if wait_for_home:
                        until(lambda: len(line.runs()) >= 2,
                              "this host never took a waiting piece", lander)
                    else:
                        end = time.monotonic() + 2
                        while time.monotonic() < end and len(line.runs()) < 2:
                            time.sleep(0.1)
                    release_there.touch()
            self.assertEqual(lander.wait(timeout=300), 0, home.log("spawn-1.err").read_text())
        self.assertIn("land", line.verdict(1))
        return ([share for _, share, _ in line.runs()],
                sent.read_text().split() if sent.exists() else [])

    def test_waiting_pieces_run_on_the_joined_machine_and_none_more_here(self):
        here, there = self.land(work=("turns",))
        self.assertEqual(len(here), 1)
        self.assertEqual(sorted(here + there), [f"{k}/4" for k in range(1, 5)])

    def test_no_machine_taking_tests_runs_all_pieces_here(self):
        here, there = self.land(work=("turns",), helper_work=("turns",))
        self.assertEqual((sorted(here), there), ([f"{k}/4" for k in range(1, 5)], []))

    def test_dropped_machine_leaves_remaining_pieces_to_run_here(self):
        here, there = self.land(work=("turns",), drop=True)
        self.assertEqual((sorted(here), len(there)), ([f"{k}/4" for k in range(1, 5)], 1))

    def test_default_work_still_takes_waiting_pieces_here(self):
        here, there = self.land(work=None, wait_for_home=True)
        self.assertGreater(len(here), 1)
        self.assertEqual(sorted(here + there), [f"{k}/4" for k in range(1, 5)])


if __name__ == "__main__":
    unittest.main()

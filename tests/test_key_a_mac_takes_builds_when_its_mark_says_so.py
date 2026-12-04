"""A Mac whose builds mark is on takes builds and reviews; with no `work` line it takes none.

Black-box, on the Mac of tests/fixtures/akmac.py, which has answered that it is a Mac and whose
VMs have `container=apple-container` in their environment: each harness stand-in writes that to
`where`, the executor to a commit too.
"""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, akmac, akmachine, fakeadapter, taskfile
from fixtures.akbin import Home, REAL_TMUX
from fixtures.akterm import Terminal
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

WHERE = 'echo "${container:-here}" | tee "${AK_HAND_IN%/*}/where"'


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMacTakesBuildsWhenItsMarkSaysSo(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: true\n---\n# widgets\n",
            "tools/helper/Containerfile": "FROM acme\n"})
        GitHub(home).grant(self.rig.slug, "WRITE")
        fakeadapter.install(home, claude={
            "sh": f"{WHERE} >executor.txt && git add executor.txt && git commit -qm where",
            "final": "## Summary\nedited", "hand_in": [["done"]]},
            codex={"sh": WHERE, "final": "Handed in.", "hand_in": [["done"]]})
        mac = akmac.install(home)
        for harness, version in (("claude", "1.2.3"), ("codex", "4.5.6")):
            home.fake(harness, f"#!/bin/sh\necho {version}\n")
            place = mac / "home/.agentkit-helper/harness" / harness / version
            place.mkdir(parents=True)
            (place / harness).touch(0o755)
        akconfig.write(home, ["opus", "astra"], extra="[machines.acme-mac]\n")
        at = time.time()
        home.write(".agentkit/state/machines.json", {"acme-mac": {
            "checks": [[at, True]],
            "said": {"at": at, "system": "macOS", "processor": "arm64", "cores": 8, "load": 0.5,
                     "memory_mb": 32768, "free_mb": 16384, "disk_free_mb": 102400,
                     "battery": 0, "power": 1}}})

    def placed(self):
        """Where the task's turns ran, and where the executor's commit, merged, says it ran."""
        task = taskfile.write(self.home, self.rig.path, done_when=("test -f executor.txt",))
        done = self.home.ak("run", str(task), env={"AK_HOST_READINGS": akmachine.CROWDED},
                            timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        places = [path.read_text().strip() for path in taskfile.only_run(self.home).rglob("where")]
        return sorted(places), self.rig.origin("show", "main:executor.txt")

    def test_the_mac_s_builds_mark_sends_it_turns(self):
        term = Terminal(self.home, "attach", "--overlay", size=(120, 35), env={"NO_COLOR": "1"})
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: "agentkit · config " in screen and "Machines" in screen)
        term.keys(*(["Down"] * 6))
        term.wait("› Machines")
        term.keys("Enter")
        term.wait(lambda screen: "config · machines" in screen and "acme-mac" in screen)
        term.keys("Down", "Enter")
        term.wait(lambda screen: "builds and reviews ○ off" in " ".join(screen.split()))
        term.keys("Space")
        term.wait(lambda screen: "builds and reviews ● on" in " ".join(screen.split()))
        self.assertEqual(akconfig.read(self.home)["machines"]["acme-mac"]["work"],
                         ["turns", "tests"])
        term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(term.exit_code(), 0)
        self.assertEqual(self.placed(), (["apple-container"] * 2, "apple-container"))

    def test_with_no_work_line_turns_run_here(self):
        self.assertEqual(self.placed(), (["here"] * 2, "here"))


if __name__ == "__main__":
    unittest.main()

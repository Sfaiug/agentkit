"""A `--no-merge` run never runs the declared `tests:` suite: the branch's landing does (the
owner, 28 Nov 2026).  Black-box: AK_BIN, gitrig.py, fakeadapter.py; the suite says it ran on
an abstract socket, which reaches the test from a check's box."""

import os, shlex, socket, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class NoLandingRunsNoSuite(unittest.TestCase):
    def test_a_no_merge_run_passes_on_its_focused_line_without_the_suite(self):
        with Home() as home, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as said:
            said.bind(address := f"\0ak-no-landing-suite-{os.getpid()}")
            tell = ("import socket; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)"
                    f".sendto(b'', {address!r})")
            rig = Rig(home, "acme", files={
                "AGENTS.md": "---\ntests: sh suite.sh\nhealth: none\nusers: none\n---\n",
                "suite.sh": f"python3 -c {shlex.quote(tell)}\n"})
            akconfig.write(home, ["opus", "astra"])
            fakeadapter.install(home, claude="work", codex="pass")
            task = taskfile.write(home, rig.path, done_when=("test -f retry.txt", "sh suite.sh"))
            done = home.ak("run", str(task), "--no-merge", timeout=300)
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertIn("$ test -f retry.txt\n[exit 0]",
                          (taskfile.only_run(home) / "round-1/donewhen.log").read_text())
            said.setblocking(False)
            self.assertRaises(BlockingIOError, said.recv, 1)


if __name__ == "__main__":
    unittest.main()

"""A Mac's helper with its lid closed refuses as on battery: `probe`, a piece (`run`) and a `turn`
exit 251 and start no VM, and a round says why; with the lid open the piece keeps its own exit.
Black-box, on the fake Mac of tests/fixtures/akmac.py on its charger (`lid` closes the lid)."""
import json, shlex, subprocess, sys, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from fixtures import akconfig, akmac, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig

SCRIPT = "".join((REPO / p).read_text() for p in
                 ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
IMAGE = "ak-helper-acme:0123456789ab"
READINGS = {"AK_HOST_READINGS": json.dumps({"cpus": 4, "load": 0, "free_mb": 16000})}


class AMacSHelperRefusesWorkWhileItsLidIsClosed(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home()); self.mac = akmac.install(self.home)
        self.addCleanup((self.mac / "wake").touch)    # ends the fake caffeinate's `sleep 60`
        root = self.mac / "home/.agentkit-helper"
        for p in ("k/image", "mirrors/acme", "harness/acme/1"): (root / p).mkdir(parents=True)
        (self.mac / "container/images" / IMAGE).write_text("{}")
        for p, s in (("image/name", f"{IMAGE}\n"), ("harness", "acme/1/acme\n"), ("lent", ""),
                     ("piece.sh", "exit 7\n"), ("turn.sh", "echo 0 >/in/code\n")):
            (root / "k" / p).write_text(s)

    def helper(self, *verb):    # its exit for `verb`, sent as ak sends it
        return subprocess.run([self.home.bin / "ssh", "acme-mac", shlex.join(["bash", "-c", SCRIPT,
            "mac.sh", *map(str, verb)])], capture_output=True, timeout=30).returncode

    def test_lid_closed_refuses_probe_piece_and_turn_and_lid_open_runs_the_piece(self):
        piece = ("run", "k", IMAGE, "ak-k-1", 2, 512, "acme")
        (self.mac / "lid").touch()
        for verb in (("probe",), piece, ("turn", "k", IMAGE, 512, "acme", "--")):
            with self.subTest(verb=verb[0]): self.assertEqual(self.helper(*verb), 251)
        rig = Rig(self.home, "widgets", files={"tools/helper/Containerfile": "FROM acme\n"})
        akconfig.write(self.home, ["opus", "astra"], settings={"suite_helper": "acme-mac"})
        fakeadapter.install(self.home, claude="work", codex="pass")
        task = taskfile.write(self.home, rig.path)
        done = self.home.ak("run", str(task), "--no-merge", env=READINGS)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("] done-when runs here: helper acme-mac is on battery or has its lid closed\n",
                      (taskfile.only_run(self.home) / "log.txt").read_text())    # the whole line
        self.assertFalse((self.mac / "container/runs.jsonl").exists())
        (self.mac / "lid").unlink()
        self.assertEqual(self.helper(*piece), 7)
        self.assertTrue((self.mac / "container/runs.jsonl").exists())


if __name__ == "__main__":
    unittest.main()

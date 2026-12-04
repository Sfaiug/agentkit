"""A Mac's helper asked with its lid closed refuses as on battery: `probe`, a piece (`run`) and a
`turn` each exit 251 and start no VM; with the lid open the piece runs and keeps its own exit.
Black-box, on the fake Mac of tests/fixtures/akmac.py on its charger (`lid` closes the lid).
"""
import subprocess, sys, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tests"), str(REPO)]
from agentkit import helper
from fixtures import akmac
from fixtures.akbin import Home

IMAGE = "ak-helper-acme:0123456789ab"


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

    def helper(self, *verb):
        """The helper's exit for `verb`, sent as ak sends it."""
        return subprocess.run([self.home.bin / "ssh", "acme-mac", helper._line(*verb)],
                              capture_output=True, timeout=30).returncode

    def test_lid_closed_refuses_probe_piece_and_turn_and_lid_open_runs_the_piece(self):
        piece = ("run", "k", IMAGE, "ak-k-1", 2, 512, "acme")
        (self.mac / "lid").touch()
        for verb in (("probe",), piece, ("turn", "k", IMAGE, 512, "acme", "--")):
            with self.subTest(verb=verb[0]): self.assertEqual(self.helper(*verb), 251)
        self.assertFalse((self.mac / "container/runs.jsonl").exists())
        (self.mac / "lid").unlink()
        self.assertEqual(self.helper(*piece), 7)
        self.assertTrue((self.mac / "container/runs.jsonl").exists())
        self.assertEqual(helper.failure(251), "is on battery or has its lid closed")


if __name__ == "__main__":
    unittest.main()

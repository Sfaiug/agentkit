"""A Mac whose last check said its lid is closed takes no work until a check finds it open, and
its row on `c`, Machines ends `lid closed · no work until open`.
Black-box, on the fake Mac of tests/fixtures/akmac.py (`lid` closes the lid).
"""
import json, os, socket, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, akmac, fakeadapter, taskfile
from fixtures.akbin import Home, REAL_TMUX, boxable
from fixtures.akterm import Terminal
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig

SUITE = ('import os, socket\n'
         'if os.environ.get("container"): open({mac!r}, "a").write(os.environ["container"] + "\\n")\n'
         'else: socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto(b"here", {here!r})\n')


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux or bwrap here")
class AMacWhoseLidIsClosedTakesNoWork(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        self.here = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        self.here.bind(address := f"\0ak-lid-{os.getpid()}-{id(home)}")
        self.here.setblocking(False)
        self.where = home.root / "where"
        self.rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: python3 suite.py # AK_SHARD\n---\n# widgets\n",
            "suite.py": SUITE.format(here=address, mac=str(self.where)),
            "tools/helper/Containerfile": "FROM acme\n"})
        GitHub(home).grant(self.rig.slug, "WRITE")
        akconfig.write(home, ["opus", "astra"], extra="[machines.acme-mac]\n")
        fakeadapter.install(home, claude={
            "sh": "echo x >>retry.txt && git add retry.txt && git commit -qm edit",
            "final": "## Summary\nedited", "hand_in": [["done"]]}, codex="pass")
        self.mac = akmac.install(home)

    def check(self):
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)

    def row(self):
        term = Terminal(self.home, "attach", "--overlay", size=(160, 40), env={"NO_COLOR": "1"})
        term.wait("esc leave"); term.keys("c")
        term.wait(lambda s: "agentkit · config " in s and "Machines" in s)
        term.keys(*(["Down"] * 6)); term.wait("› Machines"); term.keys("Enter")
        screen = term.wait(lambda s: "config · machines" in s and "acme-mac" in s and "+ add a machine" in s)
        term.keys("Escape", "Escape", "Escape"); self.assertEqual(term.exit_code(), 0)
        text = " ".join(screen.replace("›", "").split())
        return text[text.index("acme-mac "):text.index(" + add a machine")]

    def land(self, title):
        self.where.unlink(missing_ok=True)
        done = self.home.ak("run", str(taskfile.write(self.home, self.rig.path, title)), timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        places = set(self.where.read_text().split()) if self.where.exists() else set()
        while True:
            try: places.add(self.here.recv(64).decode())
            except BlockingIOError: return places

    def test_lid_closed_runs_suite_here_and_lid_open_runs_it_on_the_mac(self):
        (self.mac / "lid").touch(); self.check()
        self.assertTrue((row := self.row()).endswith(" · lid closed · no work until open"), row)
        self.assertEqual(self.land("Edit while lid closed"), {"here"})
        self.assertFalse((self.mac / "container/runs.jsonl").exists())

        (self.mac / "lid").unlink(); self.check()
        row = self.row()
        self.assertNotIn("lid closed", row); self.assertNotIn("no work until open", row)
        self.assertEqual(self.land("Edit while lid open"), {"apple-container"})
        self.assertTrue((self.mac / "container/runs.jsonl").exists())

        # Linux has no lid_closed; a Mac without a lid counts as open; battery + lid keeps battery's words.
        record = json.loads((self.home.path / ".agentkit/state/machines.json").read_text())
        self.assertNotIn("lid_closed", record["this one"]["said"])
        (self.mac / "bin/ioreg").write_text("#!/bin/sh\n"); self.check()
        self.assertNotIn("lid closed", self.row())
        (self.mac / "bin/ioreg").write_text('#!/bin/sh\necho \'  "AppleClamshellState" = Yes\'\n')
        (self.mac / "bin/pmset").write_text(
            "#!/bin/sh\nprintf \"%s\\n\" \"Now drawing from 'Battery Power'\" InternalBattery\n")
        self.check()
        self.assertTrue((row := self.row()).endswith(" · on battery · no work until on power"), row)


if __name__ == "__main__":
    unittest.main()

"""A Mac stays awake past `run`, `turn` (on power) and `collect` with a detached `caffeinate -is`
lasting 60s past the verb's end and no open files of the verb; on battery a piece starts none."""
import io, os, shlex, subprocess, sys, tarfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akmac
from fixtures.akbin import Home

SCRIPT = "".join((Path(__file__).resolve().parents[1] / p).read_text()
                 for p in ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
IMAGE = "ak-helper-acme:0123456789ab"

def wait_until(pred, msg):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if got := pred(): return got
        time.sleep(0.05)
    raise AssertionError(f"timed out: {msg}")

class AMacStaysAwakeUntilItsWorkIsHandedBack(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home()); self.mac = akmac.install(self.home)
        self.addCleanup((self.mac / "wake").touch); self.root = self.mac / "home/.agentkit-helper"
        for p in ("k/image", "k/out", "mirrors/acme", "harness/acme/1"): (self.root / p).mkdir(parents=True)
        for p, s in ((self.mac / "container/images" / IMAGE, "{}"), (self.root / "k/image/name", f"{IMAGE}\n"),
                     (self.root / "k/harness", "acme/1/acme\n"), (self.root / "k/lent", ""),
                     (self.root / "k/piece.sh", "echo piece-ok\n"),
                     (self.root / "k/turn.sh", "echo 0 >/in/code; : >/in/back.bundle\n")): p.write_text(s)

    def helper(self, *verb):
        r, w = os.pipe()
        try: return subprocess.run([self.home.bin / "ssh", "acme-mac", shlex.join(
            ["bash", "-c", SCRIPT, "mac.sh", *map(str, verb)])], capture_output=True, pass_fds=(w,), timeout=30)
        finally: os.close(r); os.close(w)

    def check_awake(self, *verb, vm):
        for name in ("wake", "caffeinate"): (self.mac / name).unlink(missing_ok=True)
        done = self.helper(*verb); self.assertEqual(done.returncode, 0, done.stderr)
        lines = wait_until(lambda: (p := self.mac / "caffeinate").exists()
                           and len(ls := p.read_text().splitlines()) == 1 + vm and ls, verb[0])
        parts = [line.split() for line in lines]
        if vm: self.assertTrue(any(p[1:3] == ["-is", "container"] for p in parts), parts)
        held, = [p for p in parts if p[2] != "container"]; self.assertEqual(held[1], "-is"); pid = int(held[0])
        wait_until(lambda: "sleep 60" in subprocess.run(
            ["ps", "-o", "args=", "-p", str(pid), "--ppid", str(pid)], capture_output=True, text=True).stdout, pid)
        self.assertEqual({f: os.readlink(f"/proc/{pid}/fd/{f}") for f in os.listdir(f"/proc/{pid}/fd")},
                         {"0": "/dev/null", "1": "/dev/null", "2": "/dev/null"})
        (self.mac / "wake").touch(); wait_until(lambda: not Path(f"/proc/{pid}").exists(), f"end {pid}")
        return done.stdout

    def test_piece_turn_and_collect_each_stay_awake_after_ssh_ends(self):
        self.assertEqual(self.check_awake("run", "k", IMAGE, "ak-k-1", 2, 512, "acme", vm=True), b"piece-ok\n")
        self.check_awake("turn", "k", IMAGE, 512, "acme", "--", vm=True)
        self.assertEqual((self.root / "k/code").read_text(), "0\n")
        with tarfile.open(fileobj=io.BytesIO(self.check_awake("collect", "k", ".acme", vm=False))) as tar:
            self.assertEqual(tar.extractfile("code").read(), b"0\n")

    def test_a_piece_on_battery_starts_no_caffeinate(self):
        (self.mac / "battery").touch()
        self.assertEqual((self.helper("run", "k", IMAGE, "ak-k-1", 2, 512, "acme").returncode,
                          (self.mac / "caffeinate").exists()), (251, False))

if __name__ == "__main__": unittest.main()

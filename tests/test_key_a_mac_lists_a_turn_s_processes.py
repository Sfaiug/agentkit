"""A Mac lists a turn's processes off its VM's /proc, by /bin/bash alone: each on one line, its
seconds (uptime less start tick less one, over 100, floored at 0) and its argv, every byte outside
printable ASCII as `?`; one whose directory holds nothing left out. With no turn's VM, it fails.
"""
import shlex, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akmac
from fixtures.akbin import Home

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "".join((REPO / p).read_text() for p in
                 ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
# pid: (stat's name, its start in ticks of a hundredth, argv), on a VM up 1000.00 seconds
PROCESSES = {
    "1": ("init", 5, ["/sbin/init"]),
    "42": ("acme\n) x", 98999, ["acme\na\u2028b\u0085c\u00e9d", "--flag"]),
    "43": ("timeout", 50000, ["timeout", "30", "sh", "-c", "sleep 9"]),
    "44": ("wide", 99000, ["\u00e9" * 1024, "end"]),
    "99": ("late", 100500, ["late"]),
}


class AMacListsATurnSProcesses(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.mac = akmac.install(self.home)

    def processes(self, key):
        return subprocess.run([self.home.bin / "ssh", "acme-mac", shlex.join(
            ["bash", "-c", SCRIPT, "mac.sh", "processes", key])], capture_output=True, text=True,
            timeout=30)

    def test_each_process_is_listed_on_its_own_line_with_its_age_and_argv(self):
        proc = self.mac / "container/roots/ak-k-turn/proc"
        (proc / "50").mkdir(parents=True)    # empty directory: no stat or cmdline
        (proc / "51/cmdline").mkdir(parents=True)    # opens, then read fails (EISDIR)
        (proc / "51/stat").write_text(f"51 (unreadable) S{' 0' * 18} 0{' 0' * 30}\n")
        (proc / "uptime").write_text("1000.00 3000.00\n")
        for pid, (name, start, argv) in PROCESSES.items():
            (proc / pid).mkdir()
            (proc / pid / "stat").write_text(f"{pid} ({name}) S{' 0' * 18} {start}{' 0' * 30}\n")
            (proc / pid / "cmdline").write_text("\0".join(argv) + "\0")
        (self.mac / "container/vms/ak-k-turn").write_text("2048")
        listed = self.processes("k")
        self.assertEqual((listed.returncode, sorted(listed.stdout.splitlines())), (0, [
            "0 late", "10 acme?a???b??c??d --flag", "499 timeout 30 sh -c sleep 9",
            f"9 {'?' * 2048} end", "999 /sbin/init"]), listed.stderr)

    def test_with_no_turn_s_vm_it_fails(self):
        self.assertNotEqual(self.processes("k").returncode, 0)


if __name__ == "__main__": unittest.main()

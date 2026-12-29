"""A Linux laptop off its charger refuses new helper work and stops a running container with 251,
as a Mac does, deciding by the same /sys/class/power_supply rules as tools/machine.sh.
"""

from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
BAT = {"type": "Battery", "scope": "System"}
OFF, ON = {"type": "Mains", "online": "0"}, {"type": "Mains", "online": "1"}
# Supplies, then whether the helper refuses (251): where tools/machine.sh says battery 1, power 0.
CASES = {
    "discharging, no charger": ({"BAT0": {**BAT, "status": "Discharging"}}, True),
    "unknown, charger offline": ({"BAT0": {**BAT, "status": "Unknown"}, "AC": OFF}, True),
    "one discharging, one full": ({"BAT0": {**BAT, "status": "Discharging"}, "BAT1": {**BAT, "status": "Full"}}, True),
    "discharging, charger online": ({"BAT0": {**BAT, "status": "Discharging"}, "AC": ON}, False),
    "USB programmable supply": ({"BAT0": {**BAT, "status": "Charging"}, "USB": {"type": "USB", "online": "2"}}, False),
    "held below full": ({"BAT0": {**BAT, "status": "Not charging"}}, False),
    "mouse battery only": ({"mouse": {"type": "Battery", "scope": "Device", "status": "Discharging"}}, False),
    "no battery, charger offline": ({"AC": OFF}, False),
    "no supply at all": ({}, False),
}
MACHINE = {
    "docker": ('#!/bin/bash\nstate=$(dirname "$0")/../state\ncase $1 in\n'
               'run) while [ "$1" != --name ]; do shift; done; : >"$state/up-$2"\n'
               '  while [ -e "$state/up-$2" ]; do sleep 0.1; done ;;\n'
               'inspect) [ -e "$state/up-$4" ] && echo true || echo false ;; stop) rm -f "$state/up-$4" ;;\nesac\n'),
    "nproc": "#!/bin/sh\necho 4\n",
    "free": "#!/bin/sh\nprintf '%s\\n' '  total used' 'Mem: 65536 1024'\n",
    "uptime": "#!/bin/sh\necho ' 05:00:00 up 1 day,  load average: 0.00, 0.00, 0.00'\n",
}


@unittest.skipUnless(shutil.which("bwrap"), "no bwrap to give the helper supplies of its own")
class ALinuxLaptopOffItsChargerStopsItsWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-linux-power-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for sub in ("home/.agentkit-helper/k/image", "home/.agentkit-helper/mirrors/acme", "bin", "state", "supplies"):
            (self.root / sub).mkdir(parents=True)
        (self.root / "home/.agentkit-helper/k/image/name").write_text("acme:1\n")
        for name, text in MACHINE.items():
            (path := self.root / "bin" / name).write_text(text); path.chmod(0o755)
        self.script = "".join((REPO / p).read_text() for p in ("tools/machine.sh", "tools/helper/linux.sh", "tools/helper/mac.sh"))
        self.script = self.script.replace("/proc/stat", "/dev/null")
        self.env = {"HOME": str(self.root / "home"), "PATH": f"{self.root / 'bin'}:/usr/bin:/bin"}

    def put(self, supplies):
        for old in (self.root / "supplies").iterdir():
            shutil.rmtree(old)
        for name, values in supplies.items():
            (self.root / "supplies" / name).mkdir()
            for key, value in values.items():
                (self.root / "supplies" / name / key).write_text(value + "\n")

    def box(self, *args):
        return ["bwrap", "--ro-bind", "/", "/", "--bind", str(self.root), str(self.root), "--dev", "/dev",
                "--tmpfs", "/sys", "--ro-bind", str(self.root / "supplies"), "/sys/class/power_supply", "--",
                "bash", "-c", self.script, "mac.sh", *args]

    def test_probe_refuses_with_251_exactly_off_power(self):
        for case, (supplies, off) in CASES.items():
            with self.subTest(case):
                self.put(supplies)
                done = subprocess.run(self.box("probe"), env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 251 if off else 0, done.stdout + done.stderr)
                if not off:
                    self.assertEqual(sorted(l.split()[0] for l in done.stdout.splitlines()), ["cpus", "load", "room_mb", "turns"])

    def test_run_refuses_off_power_and_stops_when_unplugged(self):
        args, marker = ("run", "k", "acme:1", "ak-k-1-1", "2", "512", "acme", "1/1", "", "", "", "true"), self.root / "state/up-ak-k-1-1"
        self.put({"BAT0": {**BAT, "status": "Discharging"}})
        self.assertEqual(subprocess.run(self.box(*args), env=self.env, capture_output=True, timeout=30).returncode, 251)
        self.assertFalse(marker.exists())
        self.put({"BAT0": {**BAT, "status": "Charging"}, "AC": ON})
        proc = subprocess.Popen(self.box(*args), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline:
            self.assertIsNone(proc.poll(), "run exited before the container came up")
            time.sleep(0.05)
        self.assertTrue(marker.exists())
        (self.root / "supplies/AC/online").write_text("0\n")
        (self.root / "supplies/BAT0/status").write_text("Discharging\n")
        out, err = proc.communicate(timeout=30)
        self.assertEqual((proc.returncode, marker.exists()), (251, False), out + err)


if __name__ == "__main__":
    unittest.main()

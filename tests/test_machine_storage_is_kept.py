"""`tools/machine.sh` prints `disk_mb` beside `disk_free_mb`, `machines.MAY` reads it while still
accepting older probes without it, and `Hour` carries `storage` and `storage_free_mb`."""

import calendar, json, socket, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, machines  # noqa: E402

H, DAY, M = 3600, 86400, calendar.timegm((2026, 11, 26, 0, 0, 0, 0, 0, 0))
BASE = {"system": "Linux", "processor": "x86_64", "cores": 4, "memory_mb": 1000, "free_mb": 500, "load": 1.0, "battery": 0, "power": 1}


class MachineStorageIsKept(unittest.TestCase):
    def test_probe_and_machines_may(self):
        with tempfile.TemporaryDirectory() as home:
            done = subprocess.run(["bash", str(REPO / "tools/machine.sh")], env={"HOME": home, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            lines = done.stdout.splitlines()
            keys = [line.partition(" ")[0] for line in lines]
            self.assertEqual(keys.index("disk_mb") + 1, keys.index("disk_free_mb"))
            said = machines._said(done.stdout)
            self.assertTrue(said and isinstance(said["disk_mb"], int) and 0 <= said["disk_free_mb"] <= said["disk_mb"] > 0)
            old_said = machines._said("\n".join(line for line in lines if not line.startswith("disk_mb ")))
            self.assertTrue(old_said is not None and "disk_mb" not in old_said)

    def test_a_guest_has_no_more_room_than_its_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            (df := Path(tmp, "df")).write_text(
                '#!/bin/sh\ncase $* in *--output*) exit 1 ;; esac\n'  # BusyBox df
                'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
                'case " $* " in *" -t virtiofs "*) [ -n "$ROOMS" ] || exit 1\n'
                '  for room in $ROOMS; do\n'
                '    echo "Acme Data $((500 << 20)) 0 $((room << 20)) 0% /mnt/Acme Data $room"; done ;;\n'
                '*) echo "/dev/vda1 $((400 << 20)) $((250 << 20)) $((100 << 20)) 72% /" ;; esac\n')
            df.chmod(0o755)
            for rooms, shown in (("", 100), ("100 37", 37), ("500", 100), ("0 100", 0)):
                said = machines._said(subprocess.run(
                    ["bash", str(REPO / "tools/machine.sh")], capture_output=True, text=True, check=True,
                    env={"HOME": tmp, "PATH": f"{tmp}:/usr/bin:/bin", "ROOMS": rooms,
                         "SHELLOPTS": "errexit:nounset:pipefail"}).stdout)
                shares = [int(room) * 1024 for room in rooms.split()]
                self.assertEqual(said.get("host_free_mb"), min(shares, default=None))
                self.assertIn(f" {shown} GB disk free", str(machines.Machine("acme", [], {**said, "at": 0})))
                # what an hour of work takes is read off the disk's own room (`readings.disk_hour`)
                self.assertEqual(said["disk_free_mb"], 100 * 1024)

    def test_hour_storage_and_free_mb(self):
        with tempfile.TemporaryDirectory(prefix="ak-storage-") as tmp, patch.object(config, "HOME", Path(tmp)), patch.object(socket, "gethostname", return_value="acme-home"):
            folder = Path(tmp) / "state/readings"
            folder.mkdir(parents=True)
            entries = ((200, {"disk_free_mb": 400}), (100, {"disk_free_mb": 600}), (H + 100, {"disk_mb": 1000, "disk_free_mb": 200}),
                       (H + 200, {"disk_mb": 1000, "disk_free_mb": 600}), (H + 300, {"disk_mb": 0, "disk_free_mb": 300}),
                       (H + 400, {"disk_mb": 100, "disk_free_mb": 250}), (H + 500, {"disk_mb": "bad", "disk_free_mb": -5}),
                       (2 * H + 10, {"disk_mb": 1000, "disk_free_mb": 0}), (3 * H + 10, {"disk_mb": 1000, "disk_free_mb": 1000}), (4 * H + 10, {}))
            (folder / "2026-11-26.jsonl").write_text("\n".join(json.dumps({**BASE, "at": M + dt, "machine": "acme-a", **ex}) for dt, ex in entries) + "\n")
            expected = ((None, 400), (0.6, 250), (1.0, 0), (0.0, 1000), (None, None), (None, None))
            for until, count in ((M + 6 * H, 6), (M + DAY + 6 * H, 30)):
                got = machines.hours("acme-a", until, count)[:6]
                for h, (es, ef) in zip(got, expected):
                    self.assertIsNone(h.storage) if es is None else self.assertAlmostEqual(h.storage, es)
                    self.assertEqual(h.storage_free_mb, ef)
                self.assertEqual(got[1].processors, 0.25)


if __name__ == "__main__":
    unittest.main()

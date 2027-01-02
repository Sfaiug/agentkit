"""`tools/machine.sh` prints `disk_mb` beside `disk_free_mb`, `machines.MAY` reads it while still
accepting older probes without it, and `Hour` carries `storage` and `storage_free_mb`."""

import calendar, json, os, signal, socket, subprocess, sys, tempfile, unittest
from contextlib import ExitStack, chdir
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, machines  # noqa: E402

H, DAY, M = 3600, 86400, calendar.timegm((2026, 11, 26, 0, 0, 0, 0, 0, 0))
BASE = {"system": "Linux", "processor": "x86_64", "cores": 4, "memory_mb": 1000, "free_mb": 500, "load": 1.0, "battery": 0, "power": 1}


class MachineStorageIsKept(unittest.TestCase):
    def test_doctor_reports_the_tighter_disk_from_the_same_reading(self):
        guest = dict(BASE, at=M, disk_free_mb=65536)
        for backing, expected in ((3072, 3), (0, 0), (131072, 64), (None, 64),
                                  (-1, 64), (True, 64), ("1", 64), (float("nan"), 64)):
            with self.subTest(backing=backing):
                said = guest.copy()
                if backing is not None:
                    said["host_free_mb"] = backing
                row = str(machines.Machine(machines.HERE, [], said))
                self.assertIn(f"{expected} GB disk free", row.split(" · "))
                self.assertEqual(said["disk_free_mb"], guest["disk_free_mb"])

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

    def test_probe_uses_the_state_volume_as_soon_as_it_exists(self):
        with tempfile.TemporaryDirectory(prefix="acme home ") as home:
            df = Path(home) / "df"
            df.write_text("""#!/bin/sh
echo header
case "$2" in
    "$HOME") echo home 65536 32768 32768 50% /home ;;
    "$HOME/.agentkit") echo state 24576 20480 4096 83% /state ;;
esac
""")
            df.chmod(0o755)
            for installed, expected in ((False, (64, 32)), (True, (24, 4))):
                if installed:
                    (Path(home) / ".agentkit").mkdir()
                env = {"HOME": home, "PATH": home + ":/usr/bin:/bin"}
                said = machines._said(subprocess.check_output(machines._probe(machines.HERE), env=env, text=True))
                self.assertEqual((said["disk_mb"], said["disk_free_mb"]), expected)

    def test_only_the_home_records_its_current_backing_space(self):
        guest = dict(BASE, disk_mb=1000, disk_free_mb=600)
        probe = ["printf", "".join(f"{key} {value}\n" for key, value in guest.items())]
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.object(config, "HOME", Path.cwd()), \
                patch.dict(os.environ, {"HOME": tmp, "PYTHONPATH": tmp}), \
                patch.object(machines, "_listed", return_value=["peer"]), \
                patch.object(machines, "_probe", return_value=probe), \
                patch.object(machines.time, "time", return_value=M):
            config.STATE.mkdir()
            Path("sitecustomize.py").write_text("raise SystemExit(1)\n")
            Path("agentkit.py").write_text("raise SystemExit(1)\n")
            bad = [False, True, -1, float("nan"), float("inf"), "2", None]

            def check(shares, want):
                os.environ["AK_HOST_READINGS"] = json.dumps({"virtiofs_free_mb": shares})
                machines.check()
                record = json.loads((config.STATE / "machines.json").read_text())
                lines = (config.STATE / "readings/2026-11-26.jsonl").read_text().splitlines()
                home, peer = map(json.loads, lines[-2:])
                self.assertEqual(home.pop("home"), socket.gethostname())
                self.assertEqual(peer.pop("machine"), "peer")
                for name, row in ((machines.HERE, home), ("peer", peer)):
                    expected = dict(guest, at=M)
                    if name == machines.HERE and want is not None:
                        expected["host_free_mb"] = want
                        self.assertIs(type(row["host_free_mb"]), int)
                    self.assertEqual(record[name]["said"], expected)
                    self.assertEqual(row, expected)
                self.assertEqual(machines.hours(machines.HERE, M + 1, 1)[0].storage_free_mb,
                                 600 if want is None else min(600, want))

            for shares, want in (([42, 0], 0), ([], None), ([*bad, 12.75, 7.9], 7),
                                 (bad, None), (17, None), ([900], 900)):
                check(shares, want)
            with patch.object(machines, "BACKING_PROBE", [Path(tmp) / "gone"]):
                check([25], None)

    def test_a_stalled_scan_outlives_the_tick_without_holding_up_the_next(self):
        class Stuck(subprocess.Popen):
            def __init__(self, _command, **kw):
                # Closing stdin releases the simulated kernel wait.
                kw["stdin"] = subprocess.PIPE
                super().__init__([sys.executable, "-ISB", "-c", "import sys; sys.stdin.read()"], **kw)
                children.enter_context(self)
                Stuck.spawned_pid = self.pid

            def communicate(self, timeout):
                clock.return_value += timeout
                raise subprocess.TimeoutExpired(self.args, timeout)

            def wait(self, timeout=None):
                if self.stdin.closed:
                    return super().wait(timeout)
                if timeout is None:
                    raise AssertionError("unbounded wait for the stalled scan")
                clock.return_value += timeout
                raise subprocess.TimeoutExpired(self.args, timeout)

        def tick(want):
            # Cron starts a fresh interpreter, with no memory of the timed-out child.
            subprocess.run([sys.executable, "-B", "-c", "from agentkit import machines; machines.check()"],
                           cwd=REPO, check=True, timeout=30)
            said = machines._record()[machines.HERE]["said"]
            self.assertIn("disk_free_mb", said)
            self.assertEqual(said.get("host_free_mb"), want)

        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "HOME", Path(tmp) / ".agentkit"), \
                patch.dict(os.environ, {"HOME": tmp, "AK_HOST_READINGS": '{"virtiofs_free_mb":[42]}'}):
            config.STATE.mkdir(parents=True)
            with ExitStack() as children:
                with patch.object(subprocess, "Popen", Stuck), patch.object(os, "killpg") as kill, \
                        patch.object(machines.time, "monotonic", return_value=0) as clock:
                    self.assertIsNone(machines._backing(machines.TIMEOUT))
                    self.assertEqual(clock.return_value, machines.TIMEOUT)
                    kill.assert_called_once_with(Stuck.spawned_pid, signal.SIGKILL)
                tick(None)
            tick(42)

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

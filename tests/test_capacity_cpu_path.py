"""The shared runs CPU budget follows the actual cgroup v2 limits on the path into the runs slice.

Offline: temporary AK_CGROUP_ROOT, fake /proc meminfo and loadavg, mocked host CPU count,
and self-contained injected snapshots.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gate, host, orch  # noqa: E402


class RunsCpuPathBudget(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-cpu-path-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cgroups, self.proc = self.root / "cgroups", self.root / "proc"
        self.cgroups.mkdir()
        self.proc.mkdir()
        self.set_host()
        self.uid = os.getuid()
        self.membership = self.root / "cgroup"
        self.service_rel = f"/user.slice/user-{self.uid}.slice/user@{self.uid}.service"
        self.membership.write_text(f"0::{self.service_rel}/agentkit.slice/agentkit-runs.slice\n")
        stack = ExitStack()
        self.addCleanup(stack.close)
        env = {k: v for k, v in os.environ.items()
               if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD")}
        env.update(AK_CGROUP_ROOT=str(self.cgroups), AK_CGROUP_FILE=str(self.membership),
                   **{orch.SOCKET_ENV: orch.SOCKET})
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(host, "PROC", self.proc))
        self.slice_dir, self.runs_dir = orch.slice_cgroup(), orch.run_slice_cgroup()
        self.service_dir = self.slice_dir.parent
        self.user_uid_dir = self.service_dir.parent
        self.user_slice_dir = self.user_uid_dir.parent
        self.runs_dir.mkdir(parents=True)

    def set_host(self, load=0.0):
        (self.proc / "meminfo").write_text("MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n")
        (self.proc / "loadavg").write_text(f"{load:.2f} 0.00 0.00 1/100 1\n")

    def write(self, directory, name, text):
        path = directory / name
        path.unlink(missing_ok=True) if text is None else path.write_text(text)

    def sample(self, cpus=16):
        with patch.object(host, "cpu_count", return_value=cpus):
            return gate._run_readings()

    def jobs(self, readings):
        return gate.derived_heavy_limit(readings, running=0, job_cpus=0.5)

    def test_hierarchy_limits_sibling_seat_missing_dir_and_changing_values(self):
        # 16-CPU host under a 2-core user service fits 4 half-core jobs, not 32.
        self.write(self.service_dir, "cpu.max", "200000 100000\n")
        r = self.sample()
        self.assertEqual((r["cpus"], r["slice_cpu_quota"], self.jobs(r)), (16, 2.0, 4))

        # Tighter sibling seats slice never constrains runs.
        seat = self.slice_dir / orch.seat_slice_name()
        seat.mkdir()
        self.write(seat, "cpu.max", "50000 100000\n")
        self.write(seat, "cpuset.cpus.effective", "0\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 2.0)

        # Tighter fractional child beats parent; lifting exposes limits above user service.
        self.write(self.runs_dir, "cpu.max", "150000 100000\n")
        r = self.sample()
        self.assertEqual((r["slice_cpu_quota"], self.jobs(r)), (1.5, 3))
        self.write(self.runs_dir, "cpu.max", "max 100000\n")
        self.write(self.user_slice_dir, "cpu.max", "100000 100000\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 1.0)
        self.write(self.cgroups, "cpu.max", "50000 100000\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 0.5)
        self.write(self.cgroups, "cpu.max", None)
        self.write(self.user_slice_dir, "cpu.max", None)

        # Runs mask of 3,7-8 alone allows 6 half-core jobs; widening to full host clears quota.
        self.write(self.service_dir, "cpu.max", None)
        self.write(self.runs_dir, "cpuset.cpus.effective", "3,7-8\n")
        r = self.sample()
        self.assertEqual((r["cpus"], r["slice_cpu_quota"], self.jobs(r)), (16, 3, 6))
        self.write(self.runs_dir, "cpuset.cpus.effective", "0-15\n")
        self.assertIsNone(self.sample()["slice_cpu_quota"])

        # Missing run directory still enforces limits higher up.
        shutil.rmtree(self.runs_dir)
        self.write(self.user_uid_dir, "cpuset.cpus.effective", "0-1,4\n")
        r = self.sample()
        self.assertEqual((r["slice_cpu_quota"], self.jobs(r)), (3, 6))

    def test_host_bound_full_host_mask_explicit_host_quota_and_missing_usage(self):
        self.set_host(load=10.0)
        # Full-host mask alone means no quota; without usage counters gate falls back to load.
        self.write(self.cgroups, "cpuset.cpus.effective", "0-15\n")
        self.write(self.runs_dir, "cpuset.cpus.effective", "0-15\n")
        r = self.sample()
        self.assertEqual((r["slice_cpu_quota"], r["slice_cpu_used"], self.jobs(r)), (None, None, 12))

        # Explicit quota equal to host capacity is preserved even without usage counters.
        self.write(self.service_dir, "cpu.max", "1600000 100000\n")
        r = self.sample()
        self.assertEqual((r["slice_cpu_quota"], r["slice_cpu_used"], self.jobs(r)), (16.0, None, 32))

        # Quota above host capacity is bounded by host CPU count without changing cpus.
        self.write(self.service_dir, "cpu.max", "3200000 100000\n")
        r = self.sample()
        self.assertEqual((r["cpus"], r["slice_cpu_quota"], self.jobs(r)), (16, 16, 32))

    def test_invalid_files_and_no_cpu_materialization(self):
        self.write(self.service_dir, "cpu.max", "400000 100000\n")
        for bad in ("", "bad", "0 100000\n", "-50000 100000\n", "100000 0\n",
                    "50000 100000 extra\n", "٢٠٠٠٠٠ ١٠٠٠٠٠\n", f"{'9' * 400} 1\n"):
            self.write(self.runs_dir, "cpu.max", bad)
            self.assertEqual(self.sample()["slice_cpu_quota"], 4.0, repr(bad))
        self.write(self.runs_dir, "cpu.max", None)
        for bad in ("", "\n", "bad", "8-7\n", "7-8,3\n", "3,3\n", "1-4,4-6\n", "0, 2\n",
                    "0-2,\n", "-1\n", "1-2-3\n", "٣,٧-٨\n", f"0-{'9' * 5000}\n",
                    "0-1000000000000000000\n"):
            self.write(self.runs_dir, "cpuset.cpus.effective", bad)
            self.assertEqual(self.sample()["slice_cpu_quota"], 4.0, repr(bad))

    def test_links_parent_components_aliases_unrelated_dirs_and_injected(self):
        self.write(self.service_dir, "cpu.max", "400000 100000\n")
        secret = self.root / "secret.max"
        secret.write_text("50000 100000\n")
        (self.runs_dir / "cpu.max").symlink_to(secret)
        self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)
        (self.runs_dir / "cpu.max").unlink()

        target = self.root / "linked-runs"
        target.mkdir()
        (target / "cpu.max").write_text("50000 100000\n")
        shutil.rmtree(self.runs_dir)
        self.runs_dir.symlink_to(target)
        self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)
        self.runs_dir.unlink()
        self.runs_dir.mkdir()

        alias = self.root / "cgroups-alias"
        alias.symlink_to(self.cgroups)
        for alt in (str(alias), os.path.relpath(self.cgroups, Path.cwd())):
            with patch.dict(os.environ, {"AK_CGROUP_ROOT": alt}):
                self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)

        escape = self.root / "escape" / f"user@{self.uid}.service" / "agentkit.slice" / "agentkit-runs.slice"
        escape.mkdir(parents=True)
        (escape / "cpu.max").write_text("50000 100000\n")
        self.membership.write_text(f"0::/../escape/user@{self.uid}.service/agentkit.slice/agentkit-runs.slice\n")
        self.assertIsNone(self.sample()["slice_cpu_quota"])
        self.membership.write_text(f"0::{self.service_rel}/agentkit.slice/agentkit-runs.slice\n")

        out_p, out_c = self.root / "ext-parent", self.root / "ext-child"
        out_p.mkdir()
        out_c.mkdir()
        (out_p / "cpu.max").write_text("300000 100000\n")
        (out_c / "cpuset.cpus.effective").write_text("0\n")
        with patch.object(host, "cpu_count", return_value=16):
            direct = host.host_readings(cgroup_file=self.root / "no-cgroup", cgroup_root=self.cgroups,
                                        slice_dir=out_p, cpu_dir=out_c)
            single = host.host_readings(cgroup_file=self.root / "no-cgroup", cgroup_root=self.cgroups,
                                        slice_dir=self.slice_dir)
        self.assertEqual((direct["slice_cpu_quota"], single["slice_cpu_quota"]), (3.0, None))

        snap = {"cpus": 16, "load": 0, "free_mb": 65536, "mem_total_mb": 65536}
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(snap)}):
            injected = gate._run_readings()
        self.assertEqual((injected, self.jobs(injected)), (snap, 32))


if __name__ == "__main__":
    unittest.main()

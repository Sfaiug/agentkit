"""The shared runs CPU budget follows actual cgroup v2 limits on the path into the runs slice.
Offline: temporary AK_CGROUP_ROOT, fake /proc, mocked cpu_count, self-contained snapshots."""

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
        self.proc.mkdir()
        self.set_host()
        self.uid = os.getuid()
        self.membership = self.root / "cgroup"
        self.membership.write_text(
            f"0::/user.slice/user-{self.uid}.slice/user@{self.uid}.service/agentkit.slice/agentkit-runs.slice\n")
        stack = ExitStack()
        self.addCleanup(stack.close)
        env = {k: v for k, v in os.environ.items()
               if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD")}
        env.update(AK_CGROUP_ROOT=str(self.cgroups), AK_CGROUP_FILE=str(self.membership),
                   **{orch.SOCKET_ENV: orch.SOCKET})
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(host, "PROC", self.proc))
        self.slice_dir, self.runs_dir = orch.slice_cgroup(), orch.run_slice_cgroup()
        self.service_dir, self.user_uid_dir, self.user_slice_dir = self.slice_dir.parents[:3]
        self.runs_dir.mkdir(parents=True)

    def set_host(self, load=0.0):
        (self.proc / "meminfo").write_text("MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n")
        (self.proc / "loadavg").write_text(f"{load:.2f} 0.00 0.00 1/100 1\n")

    def write(self, directory, name, text):
        path = directory / name
        path.unlink(missing_ok=True) if text is None else path.write_bytes(
            text if isinstance(text, bytes) else text.encode())

    def sample(self, cpus=16, **kw):
        with patch.object(host, "cpu_count", return_value=cpus):
            return host.host_readings(**kw) if kw else gate._run_readings()

    def jobs(self, readings):
        return gate.derived_heavy_limit(readings, running=0, job_cpus=0.5)

    def budget(self, **kw):
        r = self.sample(**kw)
        return r["cpus"], r["slice_cpu_quota"], self.jobs(r)

    def test_hierarchy_limits_sibling_seat_missing_dir_and_changing_values(self):
        # 16-CPU host under a 2-core user service fits 4 half-core jobs, not 32.
        self.write(self.service_dir, "cpu.max", "200000 100000\n")
        self.assertEqual(self.budget(), (16, 2.0, 4))

        # Tighter sibling seats slice never constrains runs.
        seat = self.slice_dir / orch.seat_slice_name()
        seat.mkdir()
        self.write(seat, "cpu.max", "50000 100000\n")
        self.write(seat, "cpuset.cpus.effective", "0\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 2.0)

        # Tighter fractional child beats parent; lifting exposes limits above user service.
        self.write(self.runs_dir, "cpu.max", "150000 100000\n")
        self.assertEqual(self.budget(), (16, 1.5, 3))
        self.write(self.runs_dir, "cpu.max", "max 100000\n")
        self.write(self.user_slice_dir, "cpu.max", "100000 100000\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 1.0)
        self.write(self.cgroups, "cpu.max", "50000 100000\n")
        self.assertEqual(self.sample()["slice_cpu_quota"], 0.5)
        for directory in (self.cgroups, self.user_slice_dir, self.service_dir):
            self.write(directory, "cpu.max", None)

        # Runs mask of 3,7-8 alone allows 6 half-core jobs; widening to full host clears quota.
        self.write(self.runs_dir, "cpuset.cpus.effective", "3,7-8\n")
        self.assertEqual(self.budget(), (16, 3, 6))
        self.write(self.runs_dir, "cpuset.cpus.effective", "0-15\n")
        self.assertIsNone(self.sample()["slice_cpu_quota"])

        # Missing run directory still enforces limits higher up.
        shutil.rmtree(self.runs_dir)
        self.write(self.user_uid_dir, "cpuset.cpus.effective", "0-1,4\n")
        self.assertEqual(self.budget(), (16, 3, 6))

    def test_host_bound_full_host_mask_explicit_host_quota_and_missing_usage(self):
        self.set_host(load=10.0)
        # Full-host mask means no quota; explicit host-size quota is kept; above host is bounded.
        for directory in (self.cgroups, self.runs_dir):
            self.write(directory, "cpuset.cpus.effective", "0-15\n")
        for cap, expected in ((None, (16, None, None, 12)), ("1600000 100000\n", (16, 16.0, None, 32)),
                              ("3200000 100000\n", (16, 16, None, 32))):
            self.write(self.service_dir, "cpu.max", cap)
            r = self.sample()
            self.assertEqual((r["cpus"], r["slice_cpu_quota"], r["slice_cpu_used"], self.jobs(r)), expected)

    def test_invalid_files_and_no_cpu_materialization(self):
        self.write(self.service_dir, "cpu.max", "400000 100000\n")
        for name, bads in (
            ("cpu.max", ("", "bad", "0 100000\n", "-50000 100000\n", "100000 0\n", "50000 100000 extra\n",
                         "٢٠٠٠٠٠ ١٠٠٠٠٠\n", f"{'9' * 400} 1\n", b"50000\xc2\xa0100000\n", b"50000\x1c100000\n",
                         b"50000 100000\r\n")),
            ("cpuset.cpus.effective", ("", "\n", "bad", "8-7\n", "7-8,3\n", "3,3\n", "1-4,4-6\n", "0, 2\n",
                                       "0-2,\n", "-1\n", "1-2-3\n", "٣,٧-٨\n", f"0-{'9' * 5000}\n",
                                       "0-1000000000000000000\n", b"\x1c3,7-8\n", b" 3,7-8\n", b"3,7-8\r\n")),
        ):
            for bad in bads:
                self.write(self.runs_dir, name, bad)
                self.assertEqual(self.sample()["slice_cpu_quota"], 4.0, (name, bad))
            self.write(self.runs_dir, name, None)

    def test_links_permissions_paths_unrelated_dirs_and_injected(self):
        self.write(self.service_dir, "cpu.max", "400000 100000\n")
        self.write(self.root, "secret.max", "50000 100000\n")
        (self.runs_dir / "cpu.max").symlink_to(self.root / "secret.max")
        self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)
        (self.runs_dir / "cpu.max").unlink()

        target = self.root / "linked-runs"
        target.mkdir()
        self.write(target, "cpu.max", "50000 100000\n")
        shutil.rmtree(self.runs_dir)
        self.runs_dir.symlink_to(target)
        self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)
        self.runs_dir.unlink()
        self.runs_dir.mkdir()

        # Searchable-only (0111) root, user service, and runs slice still enforce readable limits.
        self.write(self.runs_dir, "cpu.max", "200000 100000\n")
        for searchable in (self.cgroups, self.service_dir, self.runs_dir):
            mode = searchable.stat().st_mode & 0o777
            searchable.chmod(0o111)
            try:
                self.assertEqual(self.sample()["slice_cpu_quota"], 2.0)
            finally:
                searchable.chmod(mode)
        self.write(self.runs_dir, "cpu.max", None)

        alias, rel_root = self.root / "cgroups-alias", Path(os.path.relpath(self.cgroups, Path.cwd()))
        alias.symlink_to(self.cgroups)
        for alt in (str(alias), str(rel_root)):
            with patch.dict(os.environ, {"AK_CGROUP_ROOT": alt}):
                self.assertEqual(self.sample()["slice_cpu_quota"], 4.0)
        rel_s = rel_root / self.slice_dir.relative_to(self.cgroups)
        rel_r = rel_root / self.runs_dir.relative_to(self.cgroups)
        for cfg, p, c in ((rel_root, self.slice_dir, self.runs_dir), (self.cgroups, rel_s, rel_r),
                          (rel_root, rel_s, self.runs_dir), (rel_root, self.slice_dir, rel_r),
                          (rel_root.parent / ".." / rel_root, self.slice_dir, self.runs_dir)):
            self.assertEqual(self.budget(cgroup_root=cfg, slice_dir=p, cpu_dir=c), (16, 4.0, 8))

        escape = self.root / "escape" / f"user@{self.uid}.service" / "agentkit.slice" / "agentkit-runs.slice"
        escape.mkdir(parents=True)
        self.write(escape, "cpu.max", "50000 100000\n")
        self.membership.write_text(f"0::/../escape/user@{self.uid}.service/agentkit.slice/agentkit-runs.slice\n")
        self.assertIsNone(self.sample()["slice_cpu_quota"])

        out_p, out_c = self.root / "ext-parent", self.root / "ext-child"
        for d in (out_p, out_c):
            d.mkdir()
        self.write(out_c, "cpuset.cpus.effective", "0\n")
        no_cg = self.root / "no-cgroup"
        for legacy in (b"100000\t100000\n", b"100000  100000\n", b"100000 100000\r\n"):
            self.write(out_p, "cpu.max", legacy)
            direct = self.sample(cgroup_file=no_cg, cgroup_root=self.cgroups, slice_dir=out_p, cpu_dir=out_c)
            single = self.sample(cgroup_file=no_cg, cgroup_root=self.cgroups, slice_dir=out_p)
            self.assertEqual((direct["slice_cpu_quota"], single["slice_cpu_quota"]), (1.0, 1.0))
            self.write(out_c, "cpu.max", "400000 100000\n")
        self.assertIsNone(self.sample(cgroup_file=no_cg, cgroup_root=self.cgroups, slice_dir=self.slice_dir)["slice_cpu_quota"])
        snap = {"cpus": 16, "load": 0, "free_mb": 65536, "mem_total_mb": 65536}
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(snap)}):
            injected = gate._run_readings()
        self.assertEqual((injected, self.jobs(injected)), (snap, 32))


if __name__ == "__main__":
    unittest.main()

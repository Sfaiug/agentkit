"""A new run respects memory available at every shared cgroup level, through real gate.claim_slot."""

from contextlib import closing
from itertools import product
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.extend([str(REPO), str(REPO / "tests")])
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, gate, history, host, orch, record, stuck  # noqa: E402

MB, NOW, REAL_READINGS = 1024 ** 2, 10 * 86400, host.host_readings
OWNER = {"pid": 999999, "process_identity": {"boot": "test", "ticks": 1}}
PSI = "some avg10=20.00 avg60=20.00 avg300=0.00 total=0\n"
MEM = (("high", "high"), ("cap", "max"), ("current", "current"), ("swap", "swap.current"), ("stat", "stat"), ("pressure", "pressure"))


class CapacityAncestorMemory(Sandbox):
    def setUp(self):
        super().setUp()
        self.cg, self.proc, self.membership = self.root / "cg", self.root / "proc", self.root / "cgroup"
        self.proc.mkdir()
        self.now, self.samples, self.uid = NOW, 0, os.getuid()
        self.default = self.service, self.slice_dir, self.runs_dir, self.worker_dir = self.tree(f"user.slice/user-{self.uid}.slice")
        env = {k: v for k, v in os.environ.items() if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS")}
        self.stack.enter_context(patch.dict(os.environ, {**env, "AK_CGROUP_ROOT": str(self.cg), "AK_CGROUP_FILE": str(self.membership), orch.SOCKET_ENV: orch.SOCKET}, clear=True))
        for target, attr, value in ((host, "host_readings", REAL_READINGS), (host, "PROC", self.proc), (host, "cpu_count", lambda: 4),
                (host.time, "sleep", lambda _: None), (gate.time, "time", lambda: self.now), (history.time, "time", lambda: self.now),
                (gate, "SLOT_POLL", 30), (gate, "STARTING", 180), (gate, "frozen_runs", lambda *_: 0),
                (record, "process_owner", lambda: dict(OWNER)), (record, "process_active", lambda s: s.get("state") == "running")):
            self.stack.enter_context(patch.object(target, attr, value))
        (self.proc / "meminfo").write_text("MemTotal: 5120000 kB\nMemAvailable: 2560000 kB\n")
        (self.proc / "loadavg").write_text("0.10 0.00 0.00 1/100 1\n")
        self.setup()

    def tree(self, prefix):
        svc = self.cg / prefix / f"user@{self.uid}.service"
        return svc, (sl := svc / "agentkit.slice"), (runs := sl / "agentkit-runs.slice"), runs / "agentkit-run-w.scope"

    def strained(self, tree, strain, kind="high"):
        ak = {kind: 4000, "current": 2000, **({"pressure": PSI} if strain == "pressure" else {})}
        return ((tree[1], ak), *((tree[2], dict(swap=3000)),) * (strain == "swap"))

    def join(self, target):
        self.membership.unlink(missing_ok=True) if target is None else self.membership.write_text(
            f"0::/{'' if target == self.cg else target.relative_to(self.cg).as_posix()}\n" if isinstance(target, Path) else target)

    def set_group(self, directory, *, stat="active_file 0\ninactive_file 0\n", **values):
        directory.mkdir(parents=True, exist_ok=True)
        for key, name in MEM:
            val, path = (stat if key == "stat" and "stat" not in values else values.get(key)), directory / f"memory.{name}"
            path.unlink(missing_ok=True) if val is None else path.write_text(val if isinstance(val, str) else f"{int(val * MB)}\n")

    def setup(self, *groups, peak=..., at=..., trees=()):
        shutil.rmtree(self.cg, ignore_errors=True)
        for _, _, runs, w in (self.default, *trees):
            w.mkdir(parents=True, exist_ok=True)
            (runs / "cpu.stat").write_text("usage_usec 0\n")
        self.join(self.worker_dir if at is ... else at)
        for group, kw in ((self.slice_dir, dict(high=4000, current=500)), *groups):
            self.set_group(group, **kw)
        if peak is not ...:
            history.path().unlink(missing_ok=True)
            self.now += 60    # past the last scenario's admissions, which pace a cold start
            peak is not None and self.measured(peak)

    def measured(self, peak, *, run_id=None, state="pass"):
        self.samples += 1
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT OR REPLACE INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) VALUES (?, 'acme', ?, ?, ?)", (run_id or f"m{self.samples}", state, NOW - 60 if state == "pass" else None, peak))

    def claim(self, name="r", *, limit=0, finish=True, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        state = {"run_id": name, "state": "queued", "slot_waiting": True, "run_depth": 0, "queued_at": self.now, "started_at": self.now, "round_summaries": [], "scope": "agentkit-run-w", **OWNER, **extra}
        record.save_state(directory, state)
        admitted = gate.claim_slot(state, limit)
        admitted and finish and state.update(state="pass", slot_waiting=False)
        record.save_state(directory, state)
        return admitted, state

    def check(self, want, *groups, reset=False, peak=..., at=..., trees=(), during=None, msg=None, **extra):
        if reset or peak is not ... or at is not ... or trees:
            self.setup(*groups, peak=peak, at=at, trees=trees)
        else:
            for group, kw in groups:
                self.set_group(group, **kw)
        with patch.object(host.time, "sleep", (lambda _: during()) if during else (lambda _: None)):
            admitted, state = self.claim(**extra)
        self.assertEqual((admitted, state.get("slot_wait_kind")), (want, None if want else "unit memory"), msg)
        return state

    def test_shared_ancestors_container_multiple_caps_leaf_and_unrelated_branches(self):
        self.measured(500)
        for level, limits, (current, want) in product((self.runs_dir, self.slice_dir, self.service, self.cg),
                ({"cap": 2000}, {"high": 2000}, {"high": 4000, "cap": 2000}, {"high": 2000, "cap": 4000}), ((1900, False), (1501, False), (1500, True))):
            self.check(want, (level, {**limits, "current": current}), reset=True, msg=(level.name, limits))
        self.check(True, *((u, dict(high=500, cap=500, current=490)) for u in (self.worker_dir, self.slice_dir / orch.seat_slice_name(), self.runs_dir / "other.scope")), reset=True)
        other, lab, w = self.runs_dir / "other.scope", self.runs_dir / "lab.slice", self.worker_dir
        for (limited, place, scope), kind, peak in product(((other, other, "none"), (lab, lab / "a.scope", "none"), (other, other, "agentkit-run-w"),
                *((self.runs_dir / f"none.{u}",) * 2 + ("none",) for u in ("scope", "service")), (w, w, "agentkit-run-w")), ("high", "cap"), (None, 500)):
            self.check(limited == w, (limited, {kind: 2000, "current": 1900}), peak=peak, at=place if scope == "none" else ..., during=lambda p=place: self.join(p), msg=(place.name, kind, peak), scope=scope)
        app_parent, app_scope = self.service / "app.slice", self.service / "app.slice/app-terminal.scope"
        for limit, place in (("high", app_scope), ("cap", app_scope), ("high", app_parent), ("cap", None)):
            self.check(True, *([(place, dict(cap=4000, current=1000))] if place else []), (self.slice_dir, {limit: 2000, "current": 1900, "pressure": PSI}), at=app_scope, scope="none")
        deny = lambda fn: lambda p, *a, **kw: (_ for _ in ()).throw(PermissionError(p)) if p.is_relative_to(app_parent) else fn(p, *a, **kw)
        with patch.object(Path, "read_text", deny(Path.read_text)):
            self.check(False, (self.service, dict(cap=2000, current=1900)), scope="none")
        container, job = self.cg / "container", self.cg / "container/job"
        self.setup((self.slice_dir, dict(high=500, cap=500, current=490)), (self.cg / "other", dict(cap=500, current=490)), (job, dict(cap=4000, current=500)))
        for (place, target), (current, want) in product(((job, container), (self.cg, self.cg)), ((1900, False), (1500, True))):
            self.join(place)
            self.check(want, (target, dict(cap=2000, current=current)))

    def test_growth_reclaim_cold_start_moving_tree_unknown_and_reads(self):
        self.measured(500)
        self.check(True, name="h1", finish=False)
        for partial, tight, equal in ((None, 1001, 1000), (200, 1201, 1200)):
            partial and self.measured(partial, run_id="h1", state="running")
            self.assertIn("1 starting run may take", self.check(False, (self.service, dict(cap=2000, current=tight)), name="r2")["slot_wait_reason"])
            self.check(True, (self.service, dict(cap=2000, current=equal)), name="r2")
        record.save_state(config.RUNS / "h1", {"run_id": "h1", "state": "pass"})
        for kind in ("cap", "high"):
            self.check(False, (self.service, {kind: 2000, "current": 1501}), peak=None, name="cold")
            self.now += 60
            self.check(True, (self.service, {kind: 2000, "current": 1500}), name="cold")
        self.assertIn("waiting for steady readings", self.claim("cold-pace")[1]["slot_wait_reason"])
        self.now += 30
        self.check(True, name="cold-pace")
        self.setup(peak=500)
        for stat, want in ((f"active_file {200 * MB}\ninactive_file {300 * MB}\n", True), (f"anon {1900 * MB}\nfile {500 * MB}\n", False), (None, False)):
            self.check(want, (self.service, dict(cap=2000, current=1900, stat=stat)))
        for cfg in ({"cap": 2000}, {"cap": "max", "high": "max", "current": 1900}, {"cap": "bad", "high": "-1", "current": 1900}):
            self.check(True, (self.service, cfg), reset=True)
        # Moving between trees during CPU sampling refreshes both AK and runs locators in both directions.
        a, b = self.tree("a.slice"), self.tree("b.slice")
        for (src, dst, want), strain, kind, peak in product(((a, b, False), (b, a, True)), ("swap", "pressure"), ("high", "cap"), (None, 500)):
            self.check(want, (a[1], {kind: 4000, "current": 2000}), (a[3], dict(cap=500, current=490)), *self.strained(b, strain, kind),
                       peak=peak, at=src[3], trees=(a, b), during=lambda d=dst[3]: self.join(d), msg=(src[0].parent.name, strain, kind, peak))
        # One post-sample membership read drives both locators and walk: a move right after it cannot drop strain.
        reading = host._cgroup_text
        for strain in ("swap", "pressure"):
            seen = [False, 0]
            def read_mem(pid="self", *ar, _s=seen, **kw):
                out = reading(pid, *ar, **kw)
                if pid == "self" and _s[0]:
                    _s[1] += 1
                    self.join(b[3])
                return out
            with patch.object(host, "_cgroup_text", read_mem):
                self.check(False, *self.strained(a, strain), *self.strained(b, strain), peak=500, at=a[3], trees=(a, b), during=lambda _s=seen: _s.__setitem__(0, True), msg=("single-read", strain))
            self.assertEqual(seen[1], 1, strain)
        # Unknown or unusable membership (including '.', '..' or NUL before user@<uid>.service, before or during CPU) keeps default AK fallback.
        rel, tail = self.runs_dir.relative_to(self.cg).as_posix(), f"user@{self.uid}.service/agentkit.slice/agentkit-runs.slice/agentkit-run-w.scope"
        bad_prefixes = tuple(f"0::/{p}/{tail}\n" for p in ("x.slice/../b.slice", "b.slice/.", "b\x00.slice"))
        for text, peak in product((None, "", "1:cpu:/a\n", "0::\n", "0::worker.scope\n", "0::/.\n", "0::/..\n", "0::/../escape\n",
                "0::/a/./b\n", "0::/a/../b\n", "0::/a\x00b\n", f"0::/{rel}/..\n", f"0::/{rel}/./w.scope\n", f"0::/{rel}/w\x00.scope\n", *bad_prefixes), (None, 500)):
            self.check(True, (self.service, dict(cap=2000, current=1900)), (b[1], dict(high=4000, current=2000)), peak=peak, at=text, msg=("calm", text, peak))
            self.check(False, *self.strained(self.default, "swap"), msg=("swap", text, peak))
            for stalled in (None, "r"):
                with patch.object(stuck, "slot_stall", return_value=stalled):
                    self.check(False, (self.runs_dir, dict(swap=0)), (self.slice_dir, dict(high="max", cap="max", current=1000, pressure=PSI)), msg=("psi", text, peak, stalled))
        for bad, strain, want in product((None, "0::/..\n", "0::/a\x00b\n", *bad_prefixes), ("swap", "pressure"), (False, True)):
            groups = self.strained(b, strain) if want else ((b[1], dict(high=4000, current=2000)), *self.strained(self.default, strain))
            self.check(want, *groups, peak=500, at=b[3] if want else self.worker_dir, trees=(b,), during=lambda t=bad: self.join(t), msg=("during-bad", bad, strain, want))
        for before, after, want in ((1000, 1900, False), (1900, 1000, True)):
            self.check(want, (self.service, dict(cap=2000, current=before)), peak=500, during=lambda a=after: self.set_group(self.service, cap=2000, current=a))
        with patch.object(host, "_unit_memory_limits", side_effect=AssertionError("extra walk")), patch.object(host, "_read_number", wraps=host._read_number) as read:
            self.check(True, (self.worker_dir, dict(cap=500, current=490)))
        self.assertEqual(tuple([c.args[0] for c in read.call_args_list].count(d / "memory.current") for d in (self.slice_dir, self.worker_dir, self.runs_dir)), (1, 0, 0))

    def test_swap_owner_bypasses_stall_delivery_injections_and_other_readers(self):
        sib = self.slice_dir / "app.scope"
        for (target, kw, place_dir), peak in product(((self.runs_dir, dict(high=2000, current=1400, swap=800), None),
                (self.service, dict(cap=2000, current=1450), None), (sib, dict(high=1000, current=350), sib)), (None, 500)):
            self.check(True, (self.slice_dir, dict(high=4000, cap=4000, current=1450, swap=800)), (self.runs_dir, dict(current=850 if place_dir else 1400, swap=800)), (target, kw), peak=peak, at=place_dir or self.worker_dir, msg=(target.name, peak))
        for (slice_kw, service_kw, runs_kw, want), peak, place in product((
                (dict(high="max"), dict(high=4000, current=2800), dict(cap=4000, current=1400, swap=2000), False),
                (dict(high="max"), dict(high=4000, current=2800), dict(cap=2000, current=1400, swap=800), True),
                (dict(high=4000, current=2000), dict(high=4000, current=2800), dict(swap=3000), False),
                (dict(high="max"), dict(cap=4000, current=2800, swap=2000), dict(current=1400, swap=2000), False)), (None, 500), (self.worker_dir, sib, self.service / "app.slice/a.scope")):
            self.check(want, (self.slice_dir, slice_kw), (self.service, service_kw), (self.runs_dir, runs_kw), (sib, dict(high=1000, current=400)), peak=peak, at=place, msg=(runs_kw, peak, place.name), scope="agentkit-run-w" if place == self.worker_dir else "none")
        for shared, cap, peak in product((self.service, self.runs_dir), ("max", 3500), (None, 500)):
            self.assertIn("2 G in swap", self.check(False, (self.slice_dir, dict(high="max", cap=cap)), (self.runs_dir, dict(swap=2000)), (shared, dict(high=4000, current=2800, swap=2000)), peak=peak)["slot_wait_reason"])
        acme = self.service / "app.slice/acme.scope"
        for common in ({}, dict(high=8000, current=3000, swap=2048)):
            self.assertEqual(self.check(False, (self.slice_dir, dict(high="max", cap="max")), (self.service, common), (self.runs_dir, dict(current=900, swap=1024)),
                             (acme, dict(high=2000, current=1800, swap=512, stat=f"active_file 0\ninactive_file {200 * MB}\n")), peak=None, at=acme, scope="none")["slot_wait_reason"],
                             "waiting for the unit's memory · 1.6 of 2 G in use (1.8 with cache) · 0.5 G in swap")
        self.setup((self.service, dict(cap=2000, current=1900)), peak=500)
        for env, extra, want in (({"AK_MIN_FREE_MB": "0"}, {}, False), ({}, {"first": True}, False), ({"AK_MAX_RUNS": "0"}, {}, True), ({}, {"run_depth": 1}, True), ({}, {"waiting_on": {"line": "land-acme.lock", "joined": 1, "land": "tree"}}, True)):
            with patch.dict(os.environ, env):
                self.check(want, **extra)
        with patch.object(stuck, "slot_stall", return_value="r"):
            self.assertIn("waiting for the unit's memory", self.claim()[1]["slot_stall"])
            self.check(False, (self.slice_dir, dict(high=4000, current=500, pressure=PSI)))
        self.setup()
        for groups, want in (([["p", 100, 2000]], False), (13, True), ({"p": None}, True), ([["p", None, 2000], ["p", float("nan"), 2000], ["p", False, 2000], ["p", 100, -1], None, ["p", 100], 42], True)):
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps({"cpus": 4, "mem_total_mb": 5000, "free_mb": 2500, "memory_groups": groups})}), patch.object(host, "process_cgroup", side_effect=AssertionError("must not read membership")):
                self.check(want)
        self.assertFalse(any("memory_groups" in r for r in (host.host_readings(), gate._run_readings())))


if __name__ == "__main__":
    unittest.main()

"""A detached resume enters the queue with the birth it verified, and takes on only its own launch
or a dead launcher's pending one (offline)."""

import os, unittest
from pathlib import Path
from unittest.mock import patch

from test_capacity_resume_owner import BASE, ResumeSandbox
from agentkit import box, config, handback, host, land, record, run, turns


class DetachedHandoff(ResumeSandbox):
    def setUp(self):
        super().setUp()
        self.driven, self.own_id, self.cmdline, self.cmd_reads, real_read = [], self.own["process_identity"], None, None, Path.read_bytes
        # where work would begin: what the resume saved by then
        self.enterContext(patch.object(run, "drive", side_effect=lambda _c, d, *_a, **_kw: (self.driven.append(record.read_state(d)), 0)[1]))
        # this process's command line, as a detached `ak run resume ...` has it (or scripted reads/OSError)
        def read_cmd(p):
            if str(p) != f"/proc/{os.getpid()}/cmdline":
                return real_read(p)
            val = next(self.cmd_reads, self.cmdline) if self.cmd_reads is not None else self.cmdline
            if isinstance(val, Exception):
                raise val
            return ("\0".join(("python3", "/opt/ak/bin/ak", "run", "resume", *(val if isinstance(val, tuple) else (val,)))) + "\0").encode()
        self.enterContext(patch.object(Path, "read_bytes", read_cmd))

    def reads(self, *first, then):
        """This process's identity reads: `first` in turn, then `then` for every later one."""
        script, others = iter(first), host.process_identity
        return patch.object(host, "process_identity", side_effect=lambda p: next(script, then) if p == os.getpid() else others(p))

    def pending(self, name, **extra):
        """A launch its launcher died handing over: the launcher is still the receipt's owner."""
        fields = {**self.own, "queued_at": BASE - 50, "launch_pending": True, **extra}
        return self.receipt(name, **fields, launch_owner={"pid": fields["pid"], "process_identity": fields["process_identity"]})

    def handed(self, d, reads):
        """The detached `ak run resume` spawn_bg started for `d`, and the receipt its work began on."""
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(d)}), reads:
            self.assertEqual(run.cmd_resume([d.name]), 0)
        s = self.driven[-1]
        return s["state"], s["resume_from"], s["queued_at"], s["pid"], s["process_identity"], s.get("launch_pending")

    def test_verified_child_keeps_its_birth_through_the_rewrite(self):
        legacy = dict(process_identity=None, started_at=self.own_id["started_at"])
        for name, extra, cmd_miss in (("fingerprinted", {}, False), ("legacy", legacy, False), ("legacy-cmd-miss", legacy, True)):
            # sole first success or one recovered miss, then no identity to read past verification
            for first in ((dict(self.own_id),), (None, dict(self.own_id))):
                with self.subTest(receipt=name, misses=len(first) - 1):
                    self.cmdline = f"{name}-{len(first)}"
                    self.cmd_reads = iter([OSError("busy"), self.cmdline]) if cmd_miss else None
                    d = self.receipt(self.cmdline, queued_at=BASE - 10, **extra)
                    self.assertEqual(self.handed(d, self.reads(*first, then=None)),
                                     ("queued", "interrupted", BASE - 10, os.getpid(), self.own_id, None))
        # persistent failure on identity or legacy cmdline: kept as queued for recovery and no work begins
        self.driven.clear()
        self.cmd_reads = None
        for name, extra, cmd, reads in (("unreadable-id", {}, "unreadable-id", self.reads(then=None)),
                                        ("unreadable-cmd", legacy, OSError("cmdline gone"), self.reads(dict(self.own_id), then=None))):
            with self.subTest(persistent=name):
                self.cmdline, d = cmd, self.receipt(name, **extra)
                self.check_untouched([d.name], d, d, "could not verify", patches=[reads])
                self.assertEqual(self.driven, [])
        # verified child (fingerprinted or legacy after one cmdline miss) still publishes missing-worktree error if later lookups fail
        for name, extra, cmds in (("missing-wt", {}, None), ("legacy-missing-wt", legacy, (OSError("busy"), "legacy-missing-wt"))):
            with self.subTest(missing_wt=name):
                self.cmdline, self.cmd_reads = OSError("cmdline gone") if cmds else name, iter(cmds) if cmds else None
                d = self.receipt(name, worktree=self.root / "missing", scope=None, **extra)
                self.run_failed([d.name], d, None, config.Error, "worktree .* is gone", "worktree", patches=[self.reads(dict(self.own_id), then=None)])
                self.assertEqual(self.driven, [])
        # a box refusal read past one miss, and a dead launcher's pending launch taken then failing to place, publish too
        for name, extra, first, fails in (("box-refused", {}, (None, dict(self.own_id)), patch.object(box, "check", side_effect=config.Error("box failed"))),
                                          ("taken-unplaced", dict(launch_pending=True, pid=self.other_pid + 1), (dict(self.own_id),), patch.object(run, "place_here", side_effect=OSError("place failed")))):
            with self.subTest(publishes=name):
                d = self.receipt(name, scope=None, **extra)
                self.assertEqual(self.run_failed([d.name], d, None, (config.Error, OSError), "failed", patches=[self.reads(*first, then=None), fails])[0]["process_identity"], self.own_id)

    def test_child_takes_a_dead_pending_launch_only_with_a_birth_read(self):
        launcher, stops, notices = {"pid": self.other_pid + 1, "process_identity": {**self.own_id, "ticks": self.own_id["ticks"] - 5}}, [], []
        self.enterContext(patch.object(turns, "stop_run_tree", side_effect=lambda s, *_a, **_kw: stops.append(s["run_id"])))
        self.enterContext(patch.object(handback, "notify_recovery", side_effect=lambda _d, s: notices.append(s["run_id"])))
        self.enterContext(patch.object(run, "judge_queued", return_value=False))
        for tag, extra in (("queued", {}), ("running", dict(state="running", worktree=False, scope=None, process_identity=None, reservation_pending=True))):
            with self.subTest(pending=tag):
                spec = {**launcher, **extra}
                d = self.pending(f"pending-{tag}", **spec)
                self.check_untouched([d.name], d, d, "could not verify", patches=[self.reads(then=None)])
                self.assertEqual((self.driven, stops, notices), ([], [], []))
                # sole first success or recovered miss, then unreadable: its place kept, the handoff over
                for d, first in ((d, ()), (self.pending(f"pending-{tag}-missed", **spec), (None,))):
                    self.assertEqual(self.handed(d, self.reads(*first, dict(self.own_id), then=None)), ("queued", "interrupted", BASE - 50, os.getpid(), self.own_id, False))
                self.driven.clear(), stops.clear(), notices.clear()

    def test_reap_trusts_a_receipt_proven_dead_only_as_its_locked_reread(self):
        stop = self.enterContext(patch.object(turns, "stop_run_tree"))
        s = record.read_state(d := self.receipt("acme-stale", state="running", scope="none", process_identity={**self.own_id, "boot": "earlier-boot"}))
        for locked in (None, {**s, "pid": self.other_pid + 1}):     # gone, or another dead one: left, though /proc proves it dead
            with patch.object(record, "read_state", side_effect=[s, locked]), self.reads(then=dict(self.own_id)):
                self.assertIsNone(handback.reap(d, s, dead=s))
            self.assertEqual((record.read_state(d), stop.call_count), (s, 0))
        with self.reads(then=None):     # exactly it: dead, though /proc now answers nothing
            self.assertEqual((handback.reap(d, s, dead=s)["state"], stop.call_count), ("interrupted", 1))

    def test_receipt_naming_this_pid_with_another_birth_is_left_alone(self):
        own_id = self.own_id
        other_boot, other_ticks = {**own_id, "boot": "earlier-boot"}, {**own_id, "ticks": own_id["ticks"] + 1}
        for name, extra, cmd_override in (
            ("other-boot", dict(process_identity=other_boot), None), ("pending-other-ticks", dict(process_identity=other_ticks, launch_pending=True), None),
            ("fresh-other-boot", dict(process_identity=other_boot, resume_from=None), None), ("legacy-late-launch", dict(process_identity=None, started_at=own_id["started_at"] - 10), None),
            ("legacy-no-launch-time", dict(process_identity=None, started_at=None), None), ("legacy-bad-launch-time", dict(process_identity=None, started_at="yesterday"), None),
            ("legacy-other-resume", dict(process_identity=None, started_at=own_id["started_at"]), "acme-other"), ("legacy-bg-resume", dict(process_identity=None, started_at=own_id["started_at"]), "bg"),
            ("running-other-boot", dict(state="running", process_identity=other_boot), None), ("running-admitted-other-ticks", dict(state="running", ak_checkout=str(config.REPO), process_identity=other_ticks), None),
            ("running-pending-ticks", dict(state="running", launch_pending=True, process_identity=other_ticks), None), ("running-stall-order", dict(state="running", stall_resume_at=BASE, process_identity=other_boot), None),
            ("running-resume-after", dict(state="running", resume_after=BASE, process_identity=other_boot), None),
        ):
            for mode, first, then in (("transient", (None,), dict(own_id)), ("after-check", (dict(own_id),), None), ("persistent-none", (), None)):
                with self.subTest(receipt=name, reads=mode):
                    d, self.cmd_reads = self.receipt(f"{name}-{mode}", **extra), None
                    self.cmdline = (d.name, "--bg") if cmd_override == "bg" else (cmd_override or d.name)
                    self.check_untouched([d.name], d, d, "could not verify", patches=[self.reads(*first, then=then)])
                    self.assertEqual(self.driven, [])

    def test_receipt_changed_after_it_was_judged_is_left_alone(self):
        taken, judged, born = [], (record, "process_active"), (host, "process_identity")
        def race(d, write, at):     # another process writes the receipt as this resume judges its owner
            real = getattr(*at)
            def judge(*a, **kw):
                if not taken:
                    taken.append(None), write(d), taken.__setitem__(0, (d / "run.json").exists() and (d / "run.json").read_bytes())
                return real(*a, **kw)
            return patch.object(*at, side_effect=judge)
        # a live launch taking it, its removal, and any change at all once this pid's birth proved it dead, a delivery mark too
        for name, extra, env, write, at in (
            ("taken", dict(launch_pending=True, pid=self.other_pid + 1, process_identity=None), True, lambda d: record.save_state(d, {**record.read_state(d), **self.other_owner, "launch_pending": False}), judged),
            ("gone", dict(state="running", pid=self.other_pid + 1, process_identity=None), False, lambda d: (d / "run.json").unlink(), judged),
            ("ordered", dict(state="running", process_identity={**self.own_id, "boot": "earlier-boot"}), False, lambda d: record.save_state(d, {**record.read_state(d), "stall_resume_at": BASE}), born),
            ("marked", dict(process_identity={**self.own_id, "boot": "earlier-boot"}, decision_typed={"sent": False}), False, lambda d: handback.mark_delivery(d, record.read_state(d), decision_typed=None), (run, "reap")),
        ):
            with self.subTest(race=name):
                taken.clear()
                d = self.receipt(name, scope="none", **extra)
                self._invoke([d.name], d if env else config.RUNS / "caller", config.Error, "changed while choosing recovery", [race(d, write, at)])
                self.assertEqual((self.stops, self.driven, (d / "result.md").exists(), (d / "run.json").exists() and (d / "run.json").read_bytes()), ([], [], False, taken[0]))
        # a reaper recording the death meanwhile is no other owner: ordinary recovery queues the work again
        taken.clear()
        d = self.receipt("reaped", state="running", scope="none", pid=self.other_pid + 1, process_identity=None)
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(config.RUNS / "caller")}), race(d, lambda d: handback.reap(d, record.read_state(d)), judged), patch.object(turns, "stop_run_tree"):
            self.assertEqual(run.cmd_resume([d.name]), 0)
        self.assertEqual((record.read_state(d)["state"], self.driven[-1]["state"]), ("queued", "queued"))

    def test_other_receipts_naming_this_pid_keep_their_ordinary_paths(self):
        caller, stale, stops = self.receipt("caller", state="interrupted"), {**self.own_id, "boot": "earlier-boot"}, []
        self.enterContext(patch.object(turns, "stop_run_tree", side_effect=lambda s, *_a, **_kw: stops.append(s["run_id"])))
        # A same-run replacement is left alone, as from elsewhere while this birth is unread (never judged by /proc); a live legacy job keeps ordinary liveness.
        same = self.receipt("same-running-replacement", state="running", scope="none", ak_checkout=str(config.REPO), process_identity=stale)
        self.check_untouched([same.name], same, same, "could not verify", patches=[self.reads(dict(self.own_id), then=None)])
        self.check_untouched([same.name], caller, same, "still running", patches=[self.reads(then=None), patch.object(record, "process_active", side_effect=AssertionError)])
        self.cmdline, live_job = "acme-job", self.receipt("acme-work", process_identity=None, started_at=self.own_id["started_at"])
        self.check_untouched([live_job.name], caller, live_job, f"still running as pid {os.getpid()}")
        self.assertEqual((self.driven, stops), ([], []))
        # Explicit recovery: interrupted with matching dir, dead queued/running with another dir (ordinary reap and fallback reap),
        # and a dead receipt, pending or not, of another boot or start whose birth only the liveness check sees, reap missing it.
        own = dict(self.own_id)
        for name, extra, env, first, then in (
            ("dead-interrupted", dict(state="interrupted", process_identity=stale), None, (None, own), None),
            ("dead-queued", dict(process_identity=stale), caller, (None, own), None),
            ("dead-running", dict(state="running", ak_checkout=str(config.REPO), process_identity=stale), caller, (None, own), own),
            ("dead-running-sole", dict(state="running", process_identity=stale), caller, (own,), None),
            ("dead-running-late", dict(state="running", process_identity=stale), caller, (None, None, own), None),
            ("dead-pending-boot", dict(state="running", process_identity=stale), caller, (None, None, own), None),
            ("dead-pending-ticks", dict(state="running", process_identity={**own, "ticks": own["ticks"] + 1}), caller, (None, None, own), None),
        ):
            d = (self.pending if "pending" in name else self.receipt)(name, scope="none", **extra)
            with self.subTest(receipt=name), patch.dict(os.environ, {config.RUN_DIR_ENV: str(env or d)}), self.reads(*first, then=then):
                self.assertEqual(run.cmd_resume([d.name]), 0)
                s = self.driven[-1]
                self.assertEqual((s["state"], s["process_identity"], s.get("launch_pending")), ("queued", self.own_id, False if "pending" in name else None))
                "pending" in name and self.assertEqual((s["resume_from"], s["queued_at"]), ("interrupted", BASE - 50))
        self.assertEqual(stops, ["dead-running", "dead-running-sole", "dead-running-late", "dead-pending-boot", "dead-pending-ticks"])
        # Admitted running receipt: two misses refuses until verification succeeds; legacy delivery keeps its birth when requeued and respects concurrent park.
        self.driven.clear()
        admitted = self.receipt("admitted", state="running", scope="none", ak_checkout=str(config.REPO))
        self.check_untouched([admitted.name], admitted, admitted, "could not verify", patches=[self.reads(None, None, then=dict(self.own_id))])
        self.assertEqual(self.driven, [])
        for misses in (1, 0):
            with self.subTest(admitted_misses=misses), patch.dict(os.environ, {config.RUN_DIR_ENV: str(admitted)}), self.reads(*[None] * misses, dict(self.own_id), then=None):
                self.assertEqual(run.cmd_resume([admitted.name]), 0)
                self.assertEqual((self.driven[-1]["state"], self.driven[-1]["process_identity"]), ("running", self.own_id))
        with patch.object(land, "start_line"), patch.object(handback, "write_result"):
            base = dict(state="running", scope="none", ak_checkout=str(config.REPO), process_identity=None, started_at=self.own_id["started_at"],
                        waiting_on={"line": "acme-line", "land": "tested-tree", "joined": BASE})
            deliv, parked_d, real_leaves, parked = self.receipt("acme-delivery", **base), self.receipt("acme-parked", **base), run.leaves_line, []
            self.cmdline = deliv.name
            with patch.dict(os.environ, {config.RUN_DIR_ENV: str(deliv)}), self.reads(dict(self.own_id), then=None):
                self.assertEqual(run.cmd_resume([deliv.name]), 0)
            saved = record.read_state(deliv)
            self.assertEqual((saved["state"], "waiting_on" in saved, saved["process_identity"]), ("queued", False, self.own_id))
            def park_during_leave(s, c):
                out = real_leaves(s, c)
                if out and not parked:
                    with record.recovery_lock(parked_d):
                        handback.park_stalled(parked_d, record.read_state(parked_d), {"time": BASE, "round": 1, "step": "no child", "action": "parked"})
                        parked.append((parked_d / "run.json").read_bytes())
                return out
            self.driven.clear()
            self.cmdline = parked_d.name
            self._invoke([parked_d.name], parked_d, config.Error, "changed while choosing recovery",
                         [self.reads(dict(self.own_id), then=None), patch.object(run, "leaves_line", side_effect=park_during_leave)])
            self.assertEqual((record.read_state(parked_d)["state"], (parked_d / "run.json").read_bytes(), self.driven), ("stalled", parked[0], []))


if __name__ == "__main__":
    unittest.main(verbosity=2)

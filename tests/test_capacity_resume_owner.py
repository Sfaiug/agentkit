"""An old detached resume waking behind a replacement leaves the current run alone (offline)."""

from contextlib import ExitStack
import json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import box, config, gate, handback, history, host, job as jobs, orch, record, run, turns, waiter, worker

BASE, Replaced = 10000.0, type("Replaced", (BaseException,), {})
TASK = "---\nrepo: none\nrounds: 1\n---\n# Acme fix\n\n## Done when\n```bash\ntest -f done\n```\n"
GOOD_ROUND = {"round": 1, "verdict": "PASS", "done_when": True, "summary": "Added Acme"}


class ResumeSandbox(Sandbox):
    def setUp(self, **kwargs):
        super().setUp(**kwargs)
        self.addCleanup(lambda: [waiter._KEPT.popitem()[1].close() for _ in range(len(waiter._KEPT))])
        self.enterContext(patch.dict(os.environ, AK_MAX_RUNS="1", AK_MIN_FREE_MB="0", AK_MAX_LOAD="0", AK_RUN_DEPTH="0", AGENTKIT_RUN_DIR=""))
        self.stops, self.own, self.other_pid = [], record.process_owner(), os.getpid() + 100000
        other_id = {**self.own["process_identity"], "ticks": self.own["process_identity"]["ticks"] + 77, "started_at": BASE}
        self.other_owner, real_alive, real_id = {"pid": self.other_pid, "process_identity": other_id}, host.alive, host.process_identity
        for obj, attr, kw in (
            (history, "recent_peak_rss_mb", {"return_value": 100}), (box, "check", {"return_value": None}), (orch, "user_manager", {"return_value": False}),
            (orch, "stop_scope", {"side_effect": AssertionError("real stop_scope")}), (worker, "kill_marked", {"side_effect": AssertionError("real kill_marked")}),
            (turns, "stop_run_tree", {"side_effect": AssertionError("real stop_run_tree")}), (run, "stop_run_tree", {"side_effect": lambda s, *_a, **_kw: self.stops.append(s)}),
            (host, "alive", {"side_effect": lambda p: p == self.other_pid or real_alive(p)}), (host, "process_identity", {"side_effect": lambda p: dict(other_id) if p == self.other_pid else real_id(p)}),
        ):
            self.enterContext(patch.object(obj, attr, **kw))
        self.spies = [self.enterContext(patch.object(run, n)) for n in ("announce", "redress_seat", "history_finish")]

    def receipt(self, name, state="queued", *, worktree=True, write_task=True, **extra):
        d, wt = config.RUNS / name, (config.WORK / name) if worktree is True else (Path(worktree) if worktree else None)
        d.mkdir(exist_ok=True)
        (d / "log.txt").touch()
        write_task and (d / "task.md").write_text(TASK)
        worktree is True and wt.mkdir(parents=True, exist_ok=True)
        record.save_state(d, {"run_id": name, "title": f"Fix {name}", "state": state, "verdict": None, "slot_waiting": state == "queued",
                              "queued_at": BASE, "started_at": BASE, "finished_at": None, "scratch": True, "worktree": str(wt) if wt else None,
                              "rounds": 1, "round_summaries": [], "findings": "", "no_merge": True, "executor": "opus", "reviewer": "astra",
                              "scope": f"agentkit-run-{name}", **self.own, **({"resume_from": "interrupted"} if state == "queued" else {}), **extra})
        return d

    def replace(self, d):
        s = {k: v for k, v in record.read_state(d).items() if k != "resume_from"}
        record.save_state(d, {**s, "state": "running", "slot_waiting": False, "scope": f"agentkit-run-{d.name}-2", **self.other_owner})

    def _invoke(self, argv, env_dir, exc, pattern, patches=()):
        self.stops.clear()
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {config.RUN_DIR_ENV: str(env_dir)}))
            [stack.enter_context(ctx) for ctx in patches]
            with self.assertRaisesRegex(exc, pattern):
                run.cmd_resume(argv)

    def run_failed(self, argv, target, unit, exc, pattern, *snippets, patches=()):
        self._invoke(argv, target, exc, pattern, [patch.object(host, "process_cgroup", return_value=f"/agentkit.slice/{unit}" if unit else None), *patches])
        after, result = record.read_state(target), (target / "result.md").read_text()
        self.assertEqual((after["state"], after["slot_waiting"], after.get("scope"), [(s["run_id"], s.get("scope")) for s in self.stops]), ("error", False, unit, [(target.name, unit)]))
        self.assertTrue(all(text in result for text in snippets), result)
        return after, result

    def check_untouched(self, argv, env_dir, directory, pattern, *, fail_box=False, patches=(), expect=None):
        [spy.reset_mock() for spy in self.spies]
        receipt = directory / "run.json"
        expected = expect if expect is not None else (receipt.read_bytes() if receipt.exists() else None)
        self._invoke(argv, env_dir, config.Error, pattern, ([patch.object(box, "check", side_effect=config.Error("box failed"))] if fail_box else []) + list(patches))
        self.assertEqual((self.stops, [s.call_count for s in self.spies], (directory / "result.md").exists(),
                          receipt.read_bytes() if receipt.exists() else None), ([], [0, 0, 0], False, expected))

    def wait_and_promote(self, target, on_sleep):
        self.receipt("holder", state="running", queued_at=BASE - 30)
        self.receipt("ahead", state="queued", queued_at=BASE - 20)
        history.start_run(target.name, repo="acme", started_at=BASE)
        now, captured, relaunch, clock = [BASE], [], [], Clock(lambda d: now.__setitem__(0, now[0] + d))
        clock.time = clock.monotonic = lambda: now[0]
        cap = lambda out: lambda _e, l: (out.append((list(l), os.environ.get(waiter.SLOT_WAIT_ENV))), (_ for _ in ()).throw(Replaced()))
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(target)}), patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume", target.name]), \
                patch.object(gate, "time", clock), patch.object(run.os, "execv", side_effect=cap(captured)), \
                patch.object(run, "_PICKUP_START", "rev1"), patch.object(run, "installed_head", return_value="rev1"), self.assertRaises(Replaced):
            run.cmd_resume([target.name])
        waiter_argv, slot_wait = captured[0]
        with patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: slot_wait}), patch.object(waiter.os, "execv", side_effect=cap(relaunch)), \
                patch.multiple(waiter.time, sleep=lambda d: (now.__setitem__(0, now[0] + d), on_sleep(now[0])), time=lambda: now[0], monotonic=lambda: now[0]), \
                patch.object(waiter, "head", return_value="rev1"), self.assertRaises(Replaced):
            waiter.main(waiter_argv[4:])
        self.assertEqual((waiter_argv[3], relaunch[0][0][2:4]), (waiter.__file__, ["run", "resume"]))
        return relaunch[0][0][4:]


class CapacityResumeOwner(ResumeSandbox):
    def test_promoted_waiter_superseded_owner_leaves_replacement_alone(self):
        target = self.receipt("target", queued_at=BASE - 10)
        self.check_untouched(self.wait_and_promote(target, lambda now: (self.replace(target), (config.RUNS / ".slots.queue").write_text(json.dumps({"at": now, "queue": [target.name]})))), target, target, f"still running as pid {self.other_pid}")
        self.assertEqual(((cur := record.read_state(target))["state"], cur["pid"], cur["scope"], record.process_active(cur)), ("running", self.other_pid, "agentkit-run-target-2", True))

    def test_promoted_waiter_failed_replay_publishes_error_and_frees_slot_for_work(self):
        target, next_run = self.receipt("target", queued_at=BASE - 10), self.receipt("next-work", queued_at=BASE - 5)
        def promote_and_break(now):
            [record.save_state(config.RUNS / n, {**record.read_state(config.RUNS / n), "state": "pass", "slot_waiting": False}) for n in ("holder", "ahead")]
            Path(record.read_state(target)["worktree"]).rmdir()
            (config.RUNS / ".slots.queue").write_text(json.dumps({"at": now, "queue": [target.name, next_run.name]}))
        self.run_failed(self.wait_and_promote(target, promote_and_break), target, "agentkit-run-target.scope", config.Error, "worktree .* is gone", "worktree")
        do_work = lambda _c, d, _t, _o, _l, p: ((Path(p["worktree"]) / "done").write_text("ok\n"), record.save_state(d, done := {**p, "state": "pass", "verdict": "PASS", "slot_waiting": False}), done)[2]
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(next_run)}), patch.object(run, "loop", side_effect=do_work), patch.object(run, "finish", return_value=0):
            self.assertEqual(run.cmd_resume([next_run.name]), 0)
        self.assertEqual((record.read_state(next_run)["state"], (Path(record.read_state(next_run)["worktree"]) / "done").exists()), ("pass", True))

    def test_genuine_child_single_transition_scope_narrowing_reaper_and_utf8(self):
        real_save, real_lock = record.save_state, record.recovery_lock
        for tag, suffix in (("scope", ".scope"), ("service", ".service"), ("none", None)):
            with self.subTest(kind=tag):
                bare, locked, saves, reaped = f"agentkit-run-broken-{tag}-2", [], [], []
                unit, target = (f"{bare}{suffix}" if suffix else None), self.receipt(f"broken-{tag}", write_task=False, scope=bare)
                after, _ = self.run_failed([target.name, "--rounds", "2"], target, unit, OSError, "task.md", "task.md", patches=[
                    patch.object(record, "save_state", side_effect=lambda d, s, *a, **kw: (saves.append((s.get("state"), s.get("slot_waiting"), s.get("scope"))), real_save(d, s, *a, **kw))[1]),
                    patch.object(record, "recovery_lock", side_effect=lambda d, **kw: (locked.append(Path(d)), real_lock(d, **kw))[1])])
                with patch.object(record, "process_active", return_value=False), patch.object(handback, "notify_recovery"), \
                        patch.object(turns, "stop_run_tree", side_effect=lambda s, *_a, **_kw: reaped.append((s["run_id"], s.get("scope")))):
                    handback.reap(target, after)
                self.assertEqual((saves, target in locked, reaped), ([("error", False, unit)], True, [(target.name, unit)]))
        with patch.object(host, "process_cgroup", return_value=None):
            self.assertEqual(run.mark_state(self.receipt("plain-mark", scope="agentkit-run-plain-mark-2"), "error", "boom")["scope"], "agentkit-run-plain-mark-2")
        for tag, title in (("present", "Fix utf8-present"), ("missing", None)):
            with self.subTest(utf8_title=tag):
                target, unit = self.receipt(f"utf8-{tag}", write_task=False, title=title), f"agentkit-run-utf8-{tag}.scope"
                (target / "task.md").write_bytes(b"\xff\xfe")
                _, result = self.run_failed([target.name], target, unit, config.Error, "decode|utf-8", "Why this run stopped", "the full result could not be written")
                self.assertIn(title or target.name, result.splitlines()[0])
        self.run_failed([(ctrl := self.receipt("baseline-control", worktree=str(config.WORK / "gone"), round_summaries=[GOOD_ROUND], final_check={"where": "round", "outcome": "failed", "line": "check failed"}, done_when_failure={"every": [["test -f done", "file missing"]]})).name],
                        ctrl, "agentkit-run-baseline-control.scope", config.Error, "worktree .* is gone", "Added Acme", "worktree")

    def test_stopped_terminal_changed_stamp_and_reused_pid_left_alone(self):
        own_id = self.own["process_identity"]
        for name, extra, fail_box, pattern, mode in (
            ("stopped", dict(state="stopped", verdict="STOPPED"), False, "stopped", 0), ("pass", dict(state="pass", verdict="PASS", merged=True), False, "only unfinished", 0),
            ("fail", dict(state="fail", verdict="FAIL"), False, "only unfinished", 0), ("error", dict(state="error"), True, "box failed", 0),
            ("blocked", dict(state="blocked", verdict="BLOCKED"), False, "blocked", 0), ("not_needed", dict(state="not_needed", not_needed="done"), False, "not needed", 0),
            ("transferred", dict(state="queued", **self.other_owner), False, "still running", 0), ("no-id", {}, True, "box failed", 2),
            *((f"{'flaky' if f else 'changed'}-{k}", dict(process_identity={**own_id, k: v}), True, "box failed", int(f))
              for k, v in (("boot", "earlier-boot"), ("ticks", own_id["ticks"] + 1)) for f in (False, True)),
        ):
            with self.subTest(case=name):
                d, seen = self.receipt(f"case-{name}", **extra), iter([own_id])
                self.check_untouched([d.name], d, d, pattern, fail_box=fail_box, patches=[patch.object(host, "process_identity", side_effect=lambda _p, it=seen: next(it, None))] if mode == 1 else [patch.object(host, "process_identity", return_value=None)] if mode == 2 else ())
        raced, parse = self.receipt("case-raced"), run.taskfile.parse_task
        self._invoke([raced.name], raced, config.Error, "changed while choosing recovery", [patch.object(run.taskfile, "parse_task", side_effect=lambda p: (self.replace(raced), parse(p))[1])])
        self.assertEqual((self.stops, record.read_state(raced)["scope"]), ([], "agentkit-run-case-raced-2"))

    def test_collection_before_error_lock_preserves_resume_refusal(self):
        target = self.receipt("archived", state="pass", verdict="PASS", merged=True, pid=None)
        moved, real_lock = target.with_name("collected"), record.recovery_lock

        def collect_before_error_lock(directory, **kw):
            if lock.call_count == 2:
                target.rename(moved)
            return real_lock(directory, **kw)

        with patch.object(record, "recovery_lock", side_effect=collect_before_error_lock) as lock:
            self.check_untouched([target.name], target, moved, "only unfinished work", expect=(target / "run.json").read_bytes())

    def test_missing_malformed_unrelated_job_and_bg_markers_left_alone(self):
        (missing := config.RUNS / "missing").mkdir()
        self.check_untouched([missing.name], missing, missing, "no resumable run")
        seed, own_id, gone = record.read_state(self.receipt("seed")), self.own["process_identity"], str(config.WORK / "gone")
        m = lambda **kw: {**seed, **kw}
        for name, payload in (
            ("corrupt", "{bad"), ("non-dict", "[]"), ("id-str", m(process_identity="bad")), ("id-empty", m(process_identity={})), ("bad-slot", m(slot_waiting="yes")),
            ("no-ticks", m(process_identity={"boot": own_id["boot"]})), ("bad-started", m(process_identity=None, started_at="yesterday")), ("no-resume-from", {k: v for k, v in seed.items() if k != "resume_from"}),
            ("unknown-origin", m(resume_from="worktree")), ("bad-scope", m(scope=["s"])), ("other-scope", m(scope="agentkit-run-bravo")), ("wrong-run-id", m(run_id="other")),
            ("bad-followups", m(followups=[None])), ("bad-round-files", m(round_summaries=[{**GOOD_ROUND, "files": "x"}])), ("bad-worktree", m(worktree=123)), ("bad-waiting-on", m(waiting_on="line")),
        ):
            with self.subTest(malformed=name):
                (d := config.RUNS / f"bad-{name}").mkdir()
                (d / "run.json").write_text(payload if isinstance(payload, str) else json.dumps(payload if name == "wrong-run-id" else {**payload, "run_id": d.name}))
                self.check_untouched([d.name], d, d, ".", fail_box=True)
        for name, extra in (("bad-round-history", {"round_summaries": [None]}), ("pending-handoff", {"launch_pending": True})):
            with self.subTest(missing_task=name):
                d = self.receipt(name, write_task=False, scope="none", **extra)
                before, _ = (d / "run.json").read_bytes(), (self.stops.clear(), [spy.reset_mock() for spy in self.spies])
                with patch.dict(os.environ, {config.RUN_DIR_ENV: str(d)}), self.assertRaises(FileNotFoundError) as raised:
                    run.cmd_resume([d.name])
                self.assertEqual((Path(raised.exception.filename), self.stops, [s.call_count for s in self.spies],
                                  (d / "result.md").exists(), (d / "run.json").read_bytes()), (d / "task.md", [], [0, 0, 0], False, before))
        for name, extra in (
            ("null-history", dict(round_summaries=None)), ("bad-summary", dict(round_summaries=[{**GOOD_ROUND, "summary": []}])), ("missing-check", dict(round_summaries=[{k: v for k, v in GOOD_ROUND.items() if k != "done_when"}])),
            ("final-check-str", dict(final_check="failed")), ("done-when-row", dict(done_when_failure={"every": [["test -f done"]]})), ("final-check-line", dict(final_check={"where": "round", "outcome": "failed", "line": ["bad"]})),
            ("history-str", dict(done_when_failure="unreadable")), ("flat-history-row", dict(done_when_failure=[None])),
            ("flat-history-command", dict(done_when_failure=[[None, "file missing"]])),
        ):
            with self.subTest(guard=name):
                self.check_untouched([(d := self.receipt(name, worktree=gone, scope="none", **extra)).name], d, d, "worktree .* is gone")
        corrupt_pol, other = self.receipt("bad-policy-after"), self.receipt("other-queued")
        bad_bytes = json.dumps({**record.read_state(corrupt_pol), "policy": 4}).encode()
        self.check_untouched([corrupt_pol.name], corrupt_pol, corrupt_pol, "box failed", expect=bad_bytes,
                             patches=[patch.object(box, "check", side_effect=lambda: ((corrupt_pol / "run.json").write_bytes(bad_bytes), (_ for _ in ()).throw(config.Error("box failed"))))])
        for argv, pattern, extra_p in (
            (["missing"], "no resumable run", ()), (["--bad", "extra"], "usage:", ()), ([other.name, "--rounds", "0"], "usage:", ()), ([other.name, "--bg"], "box failed", ()),
            ([other.name], "box failed", [jobs.job_muted()]), ([other.name], "box failed", [patch.object(host, "process_cgroup", return_value=f"/agentkit.slice/agentkit-run-{other.name}-2.scope")]),
        ):
            with self.subTest(argv=argv, extra=bool(extra_p)):
                self.check_untouched(argv, other, other, pattern, fail_box=True, patches=extra_p)
        (job_dir := config.JOBS / "shared-id").mkdir(parents=True)
        jobs.save_job(job_dir, {"job_id": "shared-id", "tasks": [], "finished_at": None, **self.other_owner})
        colliding, job_before = self.receipt("shared-id"), jobs.receipt_path(job_dir).read_bytes()
        self.check_untouched(["shared-id"], colliding, colliding, f"still running as pid {self.other_pid}")
        self.assertEqual(jobs.receipt_path(job_dir).read_bytes(), job_before)

    def test_legacy_launch_ownership_rules_preserved(self):
        own_start, real_read = self.own["process_identity"]["started_at"], Path.read_bytes
        ak = lambda *a: b"\x00".join(x.encode() for x in ("python3", "/opt/ak/bin/ak", "run", "resume", *a)) + b"\x00"
        cmdline, fake_read = [ak("legacy-ok")], lambda p: (real_read(p) if str(p) != f"/proc/{os.getpid()}/cmdline" else (_ for _ in ()).throw(cmdline[0]) if isinstance(cmdline[0], Exception) else cmdline[0])
        self.run_failed([(ok := self.receipt("legacy-ok", worktree=str(config.WORK / "gone"), process_identity=None, started_at=own_start)).name],
                        ok, "agentkit-run-legacy-ok.scope", config.Error, "worktree .* is gone", "worktree", patches=[patch.object(Path, "read_bytes", fake_read)])
        for name, args, started in (
            ("legacy-unrelated", b"python3\x00other.py\x00", own_start), ("legacy-other-resume", ak("acme-job"), own_start), ("legacy-bg", ak("legacy-bg", "--bg"), own_start),
            ("legacy-stale-birth", ak("legacy-stale-birth"), own_start - 10), ("legacy-no-birth", ak("legacy-no-birth"), None), ("legacy-unreadable-cmd", OSError("cmdline unavailable"), own_start),
        ):
            with self.subTest(case=name):
                cmdline[0], d = args, self.receipt(name, process_identity=None, started_at=started)
                self.check_untouched([d.name], d, d, "box failed", fail_box=True, patches=[patch.object(Path, "read_bytes", fake_read)])


if __name__ == "__main__":
    unittest.main(verbosity=2)

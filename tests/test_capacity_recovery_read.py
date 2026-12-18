"""Collected or damaged receipts at resume_run's initial recovery lock refuse cleanly (offline)."""

from contextlib import ExitStack
import json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import box, config, history, host, orch, record, run, turns, worker

BASE = 10000.0
TASK = "---\nrepo: none\nrounds: 1\n---\n# Acme fix\n\n## Done when\n```bash\ntest -f done\n```\n"
GOOD_ROUND = {"round": 1, "verdict": "PASS", "done_when": True, "summary": "Added Acme"}


class CapacityRecoveryRead(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, AK_MAX_RUNS="1", AK_MIN_FREE_MB="0", AK_MAX_LOAD="0",
                                     AK_RUN_DEPTH="0", AGENTKIT_RUN_DIR="", AGENTKIT_RUN="", AK_PARENT_RUN="", AK_RUN_LOG=""))
        self.stops, self.driven, self.own, self.other_pid = [], [], record.process_owner(), os.getpid() + 100000
        other_id = {**self.own["process_identity"], "ticks": self.own["process_identity"]["ticks"] + 77, "started_at": BASE}
        self.other_owner, real_alive, real_id = {"pid": self.other_pid, "process_identity": other_id}, host.alive, host.process_identity
        for obj, attr, kw in (
            (history, "recent_peak_rss_mb", {"return_value": 100}), (box, "check", {"return_value": None}),
            (orch, "user_manager", {"return_value": False}),
            (orch, "stop_scope", {"side_effect": AssertionError("real stop_scope")}),
            (worker, "kill_marked", {"side_effect": AssertionError("real kill_marked")}),
            (turns, "stop_run_tree", {"side_effect": AssertionError("real stop_run_tree")}),
            (run, "stop_run_tree", {"side_effect": lambda s, *_a, **_kw: self.stops.append(s)}),
            (run, "drive", {"side_effect": lambda *a, **kw: (self.driven.append((a, kw)), 0)[1]}),
            (host, "alive", {"side_effect": lambda p: p == self.other_pid or real_alive(p)}),
            (host, "process_identity", {"side_effect": lambda p: dict(other_id) if p == self.other_pid else real_id(p)}),
        ):
            self.enterContext(patch.object(obj, attr, **kw))
        self.spies = [self.enterContext(patch.object(run, n)) for n in ("announce", "redress_seat", "history_finish")]

    def receipt(self, name, state="queued", *, worktree=True, raw=None, **extra):
        d, wt = config.RUNS / name, (config.WORK / name) if worktree is True else (Path(worktree) if worktree else None)
        d.mkdir(exist_ok=True)
        (d / "log.txt").touch()
        (d / "task.md").write_text(TASK)
        worktree is True and wt.mkdir(parents=True, exist_ok=True)
        payload = raw if raw is not None else {
            "run_id": name, "title": f"Fix {name}", "state": state, "verdict": None, "slot_waiting": state == "queued",
            "queued_at": BASE, "started_at": BASE, "finished_at": None, "scratch": True, "worktree": str(wt) if wt else None,
            "rounds": 1, "round_summaries": [], "findings": "", "no_merge": True, "executor": "opus", "reviewer": "astra",
            "scope": f"agentkit-run-{name}", **self.own, **({"resume_from": "interrupted"} if state == "queued" else {}), **extra}
        record.save_state(d, payload)
        return d

    def assert_untouched(self, directory, expected):
        receipt = directory / "run.json"
        actual = receipt.read_bytes() if receipt.exists() else None
        self.assertEqual((self.driven, self.stops, [s.call_count for s in self.spies],
                          (directory / "result.md").exists(), actual), ([], [], [0, 0, 0], False, expected))

    def reset_spies(self):
        self.stops.clear()
        self.driven.clear()
        [s.reset_mock() for s in self.spies]

    def test_collected_missing_unreadable_invalid_or_empty_at_lock_is_no_resumable_run(self):
        target = self.receipt("gone-at-lock")
        path, moved, original = target / "run.json", target.with_name("collected"), (target / "run.json").read_bytes()
        real_lock, real_read = record.recovery_lock, Path.read_text

        def unreadable(mode):
            seen = []
            def read(p, *a, **kw):
                if p == path:
                    seen.append(p)
                    if (mode == "transient" and len(seen) == 2) or (mode == "read" and len(seen) >= 2):
                        raise PermissionError("denied")
                return real_read(p, *a, **kw)
            return read

        for case, mutate, expected, mode in (
            ("collected", lambda: target.rename(moved), original, "lock"),
            ("removed", path.unlink, None, "box"),
            ("unreadable", None, original, "read"),
            ("transient-unreadable", None, original, "transient"),
            ("invalid-json", lambda: path.write_text("{bad"), b"{bad", "box"),
            ("non-dict-json", lambda: path.write_text("[]"), b"[]", "box"),
            ("empty-object", lambda: path.write_text("{}"), b"{}", "box"),
        ):
            for child_env in ("", str(target)):
                moved.exists() and moved.rename(target)
                path.write_bytes(original)
                self.reset_spies()
                first = iter([mutate])
                with self.subTest(case=case, child=bool(child_env)), ExitStack() as stack:
                    stack.enter_context(patch.dict(os.environ, {config.RUN_DIR_ENV: child_env}))
                    if mode == "lock":
                        stack.enter_context(patch.object(record, "recovery_lock", side_effect=lambda d, **kw: (next(first, lambda: None)(), real_lock(d, **kw))[1]))
                    elif mode in ("read", "transient"):
                        stack.enter_context(patch.object(Path, "read_text", unreadable(mode)))
                    else:
                        stack.enter_context(patch.object(box, "check", side_effect=mutate))
                    with self.assertRaisesRegex(config.Error, f"no resumable run: {target.name}"):
                        run.cmd_resume([target.name])
                moved.exists() and moved.rename(target)
                self.assert_untouched(target, expected)

    def test_corrupt_observed_shapes_at_lock_are_refused_without_side_effects(self):
        target = self.receipt("corrupt-at-lock")
        path, original = target / "run.json", (target / "run.json").read_bytes()
        base = json.loads(original)
        bad_review = {**GOOD_ROUND, "verdict": "FAIL", "finding_count": "many"}
        cases = (
            ("str-identity-own", {**base, "process_identity": "bad"}),
            ("str-identity-other", {**base, "pid": self.other_pid, "process_identity": "bad"}),
            ("missing-state", {k: v for k, v in base.items() if k != "state"}),
            ("null-state", {**base, "state": None}),
            ("int-state", {**base, "state": 123}),
            ("list-state", {**base, "state": ["queued"]}),
            ("blank-state", {**base, "state": ""}),
            ("null-round-queued", {**base, "round_summaries": [None]}),
            ("null-final-round-fail", {**base, "state": "fail", "round_summaries": [GOOD_ROUND, None]}),
            ("nonnumeric-finding-fail", {**base, "state": "fail", "round_summaries": [bad_review]}),
            ("null-finding-fail", {**base, "state": "fail", "round_summaries": [{**bad_review, "finding_count": None}]}),
            ("bool-finding-fail", {**base, "state": "fail", "round_summaries": [{**bad_review, "finding_count": True}]}),
            ("nonnumeric-finding-queued", {**base, "round_summaries": [bad_review]}),
            ("null-finding-queued", {**base, "round_summaries": [{**bad_review, "finding_count": None}]}),
        )
        for case, damaged in cases:
            raw = json.dumps(damaged).encode()
            for child_env in ("", str(target)):
                path.write_bytes(original)
                self.reset_spies()
                with self.subTest(case=case, child=bool(child_env)), patch.dict(os.environ, {config.RUN_DIR_ENV: child_env}), \
                        patch.object(box, "check", side_effect=lambda b=raw: path.write_bytes(b)):
                    with self.assertRaisesRegex(config.Error, f"no resumable run: {target.name}"):
                        run.cmd_resume([target.name])
                self.assert_untouched(target, raw)

    def test_unrelated_errors_and_ordinary_error_reporting_preserved(self):
        target = self.receipt("unrelated")
        original = (target / "run.json").read_bytes()
        with patch.object(record, "recovery_lock", side_effect=PermissionError("denied")), self.assertRaises(PermissionError):
            run.cmd_resume([target.name])
        self.assert_untouched(target, original)

        self.reset_spies()
        with patch.object(box, "check", side_effect=config.Error("box failed")), self.assertRaisesRegex(config.Error, "box failed"):
            run.cmd_resume([target.name])
        self.assert_untouched(target, original)

        # A saved review that already carries `rescope` keeps its rescope refusal without tripping on finding_count.
        self.reset_spies()
        rescoped = json.dumps({**json.loads(original), "state": "fail", "slot_waiting": False,
                               "round_summaries": [{**GOOD_ROUND, "verdict": "FAIL", "finding_count": "many",
                                                    "rescope": "The review left 6 blocking findings: rescope the task."}]}).encode()
        with patch.object(box, "check", side_effect=lambda: (target / "run.json").write_bytes(rescoped)), \
                self.assertRaisesRegex(config.Error, "rescope the task"):
            run.cmd_resume([target.name])
        self.assert_untouched(target, rescoped)

        # Ordinary error reporting on an owned queued child still marks error, writes result.md and stops its tree.
        self.reset_spies()
        owned = self.receipt("owned-missing-wt", worktree=str(config.WORK / "missing"), scope="agentkit-run-owned-missing-wt")
        unit = "agentkit-run-owned-missing-wt.scope"
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(owned)}), \
                patch.object(host, "process_cgroup", return_value=f"/agentkit.slice/{unit}"), \
                self.assertRaisesRegex(config.Error, "worktree .* is gone"):
            run.cmd_resume([owned.name])
        after = record.read_state(owned)
        self.assertEqual((after["state"], after["slot_waiting"], [(s["run_id"], s.get("scope")) for s in self.stops]),
                         ("error", False, [(owned.name, unit)]))
        self.assertIn("worktree", (owned / "result.md").read_text())

    def test_launch_pending_old_receipts_and_live_takeover_still_work(self):
        # Legitimate launch_pending queued receipt recovers cleanly.
        pending = self.receipt("pending-ok", state="queued", worktree=None, repo=None, launch_pending=True,
                               pid=self.other_pid + 1, process_identity=None, queued_at=BASE - 1000, started_at=BASE - 1000)
        self.assertEqual(run.cmd_resume([pending.name]), 0)
        self.assertEqual(len(self.driven), 1)

        # Old receipt with absent optional fields and minimal round history recovers cleanly.
        for name, extra in (("old-minimal", {}), ("old-round", {"round_summaries": [{"round": 1, "verdict": "FAIL"}]})):
            self.reset_spies()
            wt = config.WORK / name
            wt.mkdir(parents=True, exist_ok=True)
            old = self.receipt(name, worktree=False, raw={"run_id": name, "state": "interrupted", "scratch": True,
                                                          "worktree": str(wt), "rounds": 1, **extra})
            with self.subTest(old=name):
                self.assertEqual(run.cmd_resume([old.name]), 0)
                self.assertEqual(len(self.driven), 1)

        # A new live launcher taking over during box.check is respected as today.
        self.reset_spies()
        taken = self.receipt("taken-over", state="interrupted", pid=self.other_pid + 1, process_identity=None)
        takeover = {**record.read_state(taken), "state": "running", "slot_waiting": False,
                    "scope": f"agentkit-run-{taken.name}-2", **self.other_owner}
        with patch.object(box, "check", side_effect=lambda: record.save_state(taken, takeover)), \
                self.assertRaisesRegex(config.Error, f"still running as pid {self.other_pid}"):
            run.cmd_resume([taken.name])
        expected = (taken / "run.json").read_bytes()
        self.assert_untouched(taken, expected)
        self.assertEqual((record.read_state(taken)["state"], record.read_state(taken)["pid"]), ("running", self.other_pid))


if __name__ == "__main__":
    unittest.main(verbosity=2)
